import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import seat_alert as app


class PacingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 1000.0
        for target, name, value in ((app, 'seat_retry_at', 0.0), (app, 'seat_next_at', 0.0),
                                    (app, 'SEAT_JITTER', 0.0),
                                    (app.time, 'monotonic', lambda: self.now)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.bot = app.Bot(Path(tmp.name) / 'watches.json', '42', 2, [])
        self.bot.items = {str(i): dict(code=str(10000000 + i), title=f'공연{i}', seq='001',
                                       date='', need=2) for i in range(8)}

    def run_loop(self, seconds):
        end = self.now + seconds
        while self.now < end:
            self.bot.check_next(45, 80)
            self.now += 1

    def test_every_watch_is_checked_fifteen_seconds_apart(self):
        calls = []

        def read(url):
            calls.append((self.now, url))
            return '{"remainSeat":[{"seatGradeName":"R석","remainCnt":0}]}'
        with patch.object(app, 'read', side_effect=read):
            self.run_loop(240)
        times = [t for t, _ in calls]
        self.assertTrue(all(b - a >= 15 for a, b in zip(times, times[1:])))
        self.assertEqual(len(calls), 16)
        self.assertEqual(len({url for _, url in calls[:8]}), 8)
        self.assertEqual(len({url for _, url in calls[8:]}), 8)

    def test_registration_lookup_delays_the_next_watch(self):
        with patch.object(app, 'read', return_value='{"remainSeat":[]}') as read:
            app.seat_rows('12345678', '001')
            self.run_loop(14)
            self.assertEqual(read.call_count, 1)
            self.run_loop(2)
            self.assertEqual(read.call_count, 2)

    def test_rate_limit_is_logged_and_pauses_watches(self):
        out = io.StringIO()
        error = HTTPError('url', 429, 'limit', {'Retry-After': '199'}, None)
        with patch.object(app, 'read', side_effect=error) as read, redirect_stdout(out):
            self.run_loop(198)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(out.getvalue().count('429'), 1)
        self.assertIn('199초', out.getvalue())
        with patch.object(self.bot, 'reply') as reply:
            self.bot.show_watch('5', 0)
        self.assertIn('조회 제한', reply.call_args.args[0])

    def test_wait_message_explains_limit_and_retry_time(self):
        app.seat_retry_at = self.now + 199
        with patch.object(self.bot, 'reply') as reply:
            self.bot.wait_for_seats({}, '12345678', '공연')
        text = reply.call_args.args[0]
        self.assertIn('매진 여부와 무관', text)
        self.assertRegex(text, r'\d{2}:\d{2} \(한국시간\)')

    def test_watch_weight_by_remaining_time(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=app.KST)

        def item(date):
            return dict(code='26000001', title='공연', seq='001', date=date, need=2)

        self.assertEqual(app.watch_weight(item('2026-12-29 10:00'), now), 24)
        self.assertEqual(app.watch_weight(item('2026-12-30 19:30'), now), 16)
        self.assertEqual(app.watch_weight(item('2027-01-03 19:30'), now), 8)
        self.assertEqual(app.watch_weight(item('2027-01-15 19:30'), now), 4)
        self.assertEqual(app.watch_weight(item('2027-03-01 19:30'), now), 2)
        self.assertEqual(app.watch_weight(item('2027-06-01 19:30'), now), 1)
        self.assertEqual(app.watch_weight(item('2026-12-28 11:00'), now), 1)
        self.assertEqual(app.watch_weight(item('2026-12-28'), now), 24)
        self.assertEqual(app.watch_weight(item(''), now), app.DEFAULT_WEIGHT)

    def test_imminent_watch_is_prioritized_every_fifteen_seconds(self):
        fixed_now = datetime(2026, 12, 28, 12, 0, tzinfo=app.KST)

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        self.bot.items = {
            'soon': dict(code='10000001', title='임박', seq='001', date='2026-12-30 19:30', need=2),
            'far1': dict(code='10000002', title='먼공연1', seq='001', date='2027-06-01 19:30', need=2),
            'far2': dict(code='10000003', title='먼공연2', seq='001', date='2027-07-01 19:30', need=2),
            'far3': dict(code='10000004', title='먼공연3', seq='001', date='2027-08-01 19:30', need=2),
            'far4': dict(code='10000005', title='먼공연4', seq='001', date='2027-09-01 19:30', need=2),
        }
        calls = []

        def read(url):
            calls.append((self.now, url))
            return '{"remainSeat":[{"seatGradeName":"R석","remainCnt":0}]}'

        with patch.object(app, 'datetime', FixedDateTime), patch.object(app, 'read', side_effect=read):
            self.run_loop(600)  # 40 slots = 2 full weight cycles (16 + 4 = 20)

        times = [t for t, _ in calls]
        self.assertEqual(len(calls), 40)
        self.assertTrue(all(b - a >= 15 for a, b in zip(times, times[1:])))
        self.assertIn('10000001', calls[0][1])
        counts = {code: sum(code in url for _, url in calls)
                  for code in ('10000001', '10000002', '10000003', '10000004', '10000005')}
        self.assertEqual(counts['10000001'], 32)
        for code in ('10000002', '10000003', '10000004', '10000005'):
            self.assertEqual(counts[code], 2)

    def test_newly_added_watch_joins_without_monopolizing(self):
        fixed_now = datetime(2026, 12, 28, 12, 0, tzinfo=app.KST)

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        self.bot.items = {
            'a': dict(code='10000001', title='공연A', seq='001', date='2027-06-01 19:30', need=2),
            'b': dict(code='10000002', title='공연B', seq='001', date='2027-07-01 19:30', need=2),
        }
        calls = []

        def read(url):
            calls.append(url)
            return '{"remainSeat":[]}'

        with patch.object(app, 'datetime', FixedDateTime), patch.object(app, 'read', side_effect=read):
            self.run_loop(150)  # advance vclock well past 0
            calls.clear()
            self.bot.items['new'] = dict(code='10000003', title='신규', seq='001',
                                         date='2027-08-01 19:30', need=2)
            self.run_loop(90)  # 6 slots across 3 equal-weight watches

        self.assertIn('10000003', calls[0])
        self.assertEqual(sum('10000003' in url for url in calls), 2)
        self.assertEqual(sum('10000001' in url for url in calls), 2)
        self.assertEqual(sum('10000002' in url for url in calls), 2)

    def test_rate_limit_preserves_turn_and_error_backoff_lets_others_run(self):
        self.bot.items = {
            'bad': dict(code='10000001', title='오류공연', seq='001', date='', need=2),
            'ok': dict(code='10000002', title='정상공연', seq='001', date='', need=2),
        }
        calls = []

        def read(url):
            calls.append(url)
            if '10000001' in url:
                raise HTTPError(url, 500, 'err', {}, None)
            return '{"remainSeat":[]}'

        with patch.object(app, 'read', side_effect=read), patch.object(app.random, 'uniform', return_value=60):
            self.run_loop(60)  # 4 slots: bad fails (120s backoff), ok runs on remaining 3 slots
        self.assertEqual(len(calls), 4)
        self.assertIn('10000001', calls[0])
        self.assertTrue(all('10000002' in url for url in calls[1:]))

        # 429 rate limit must not advance the watch's pass.
        calls.clear()
        self.bot.stats.clear()
        self.bot.vclock = 0.0
        app.seat_next_at = 0.0
        app.seat_retry_at = 0.0
        first = True

        def read_429(url):
            nonlocal first
            calls.append(url)
            if first:
                first = False
                raise HTTPError(url, 429, 'limit', {'Retry-After': '60'}, None)
            return '{"remainSeat":[]}'

        with patch.object(app, 'read', side_effect=read_429), redirect_stdout(io.StringIO()):
            self.run_loop(65)
        self.assertEqual(len(calls), 2)
        self.assertIn('10000001', calls[0])
        self.assertIn('10000001', calls[1])

    def test_show_watch_displays_polling_schedule(self):
        fixed_now = datetime(2026, 12, 28, 12, 0, tzinfo=app.KST)

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        self.bot.items = {
            'soon': dict(code='10000001', title='임박', seq='001', date='2027-01-01 19:30', need=2),
            'mid': dict(code='10000002', title='중기', seq='001', date='2027-01-15 19:30', need=2),
            'far': dict(code='10000003', title='장기', seq='001', date='2027-08-01 19:30', need=2),
        }
        # weights: soon=8, mid=4, far=1 -> total=13 -> soon=1.6x(24초), far=13x(3분 15초)
        with patch.object(app, 'datetime', FixedDateTime), patch.object(self.bot, 'reply') as reply:
            self.bot.show_watch('soon', 0)
            soon_text = reply.call_args.args[0]
            self.bot.show_watch('far', 0)
            far_text = reply.call_args.args[0]

        self.assertIn('조회 주기 · 1회 15초 · 약 1.6번(24초)마다 조회', soon_text)
        self.assertIn('조회 주기 · 1회 15초 · 약 13번(3분 15초)마다 조회', far_text)

        # Single watch
        self.bot.items = {'only': self.bot.items['soon']}
        with patch.object(app, 'datetime', FixedDateTime), patch.object(self.bot, 'reply') as reply:
            self.bot.show_watch('only', 0)
        self.assertIn('조회 주기 · 1회 15초 · 1번(15초)마다 조회', reply.call_args.args[0])

        # Duration formatting across units
        self.assertEqual(app.format_duration(30), '30초')
        self.assertEqual(app.format_duration(75), '1분 15초')
        self.assertEqual(app.format_duration(300), '5분')
        self.assertEqual(app.format_duration(4200), '1시간 10분')
        self.assertEqual(app.format_duration(7200), '2시간')

    def test_seat_gap_applies_twenty_percent_jitter(self):
        with patch.object(app, 'SEAT_JITTER', 0.2), \
                patch.object(app, 'read', return_value='{"remainSeat":[]}'):
            gaps = []
            for _ in range(30):
                app.seat_rows('12345678', '001')
                gaps.append(app.seat_next_at - self.now)
        self.assertTrue(all(12.0 <= g <= 18.0 for g in gaps))
        self.assertGreater(len(set(gaps)), 1)


if __name__ == '__main__':
    unittest.main()
