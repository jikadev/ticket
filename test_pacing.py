import io
import tempfile
import unittest
from contextlib import redirect_stdout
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

    def test_every_watch_is_checked_thirty_seconds_apart(self):
        calls = []

        def read(url):
            calls.append((self.now, url))
            return '{"remainSeat":[{"seatGradeName":"R석","remainCnt":0}]}'
        with patch.object(app, 'read', side_effect=read):
            self.run_loop(480)
        times = [t for t, _ in calls]
        self.assertTrue(all(b - a >= 30 for a, b in zip(times, times[1:])))
        self.assertEqual(len(calls), 16)
        self.assertEqual(len({url for _, url in calls[:8]}), 8)
        self.assertEqual(len({url for _, url in calls[8:]}), 8)

    def test_registration_lookup_delays_the_next_watch(self):
        with patch.object(app, 'read', return_value='{"remainSeat":[]}') as read:
            app.seat_rows('12345678', '001')
            self.run_loop(29)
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


if __name__ == '__main__':
    unittest.main()
