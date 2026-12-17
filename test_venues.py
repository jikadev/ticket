import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import seat_alert as app
import venues as v

TITLE = '크리스마스 지브리 탱고'
DATE = '2026-12-20 17:00'
ROW = dict(TimeID=55495, PlayTime='2026-12-20 (일) 05:00 PM', IsBookable=True,
           Seats=[dict(ClassName='R석', BookableCount=73)])
RAW = 'var initialPlayTimes = ' + json.dumps([ROW]) + ';'
VENUE = dict(name='롯데콘서트홀', url='https://www.lotteconcerthall.com/product/ko/performance/261239',
             title=TITLE, date=DATE, time_id=55495)


class SearchTests(unittest.TestCase):
    def test_lotte(self):
        result = dict(Title=TITLE, Period='2026.12.20', DetailUrl=VENUE['url'])
        with patch.object(v, 'lotte_results', return_value=[result]), patch.object(v, 'read', return_value=RAW):
            self.assertEqual(v.lotte(TITLE, DATE), [VENUE])
            self.assertFalse(v.lotte(TITLE, DATE.replace('17:', '19:')))
            self.assertFalse(v.lotte('다른 공연', DATE))
            self.assertEqual(v.counts(VENUE), {'R석': 73})
            with self.assertRaises(ValueError):
                v.counts(dict(VENUE, time_id=1))

    def test_sac(self):
        html = '<a href="/site/main/show/show_view?SN=123"><B>지브리</B> 탱고</a>'
        meta = '<meta property="og:description" content="2026-12-20(일) ~ 2026-12-20(일) 17:00 콘서트홀" />'
        with patch.object(v, 'read', side_effect=[html, meta]):
            result = v.sac('지브리 탱고', DATE)
            self.assertEqual(result[0]['name'], '예술의전당')
            self.assertNotIn('time_id', result[0])


class AlertTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'watches.json'
        self.bot = app.Bot(self.path, '42', 2, [])
        self.key = next(iter(self.bot.items))
        self.bot.items[self.key]['venue'] = VENUE
        send = patch.object(app, 'notify')
        self.send = send.start()
        self.addCleanup(send.stop)

    @patch.object(v, 'counts', side_effect=[{'R석': 2}, {'R석': 2}, {'R석': 4}])
    @patch.object(app, 'fetch', side_effect=[{'R석': 2}, {'R석': 4}, OSError()])
    def test_group_and_split(self, fetch, counts):
        for expected in (2, 1, 1):
            self.bot.check(self.key)
            self.send.assert_called_once()
            text, keys = self.send.call_args.args
            self.assertEqual(len(keys), expected)
            self.assertNotIn('+4', text)
            self.send.reset_mock()
        self.assertEqual(self.bot.stats[self.key]['fails'], 0)

    @patch.object(v, 'counts', return_value={'R석': 5})
    @patch.object(app, 'fetch', return_value={'R석': 4})
    @patch.object(v, 'search', return_value=([dict(VENUE, offer='S석 5만원')], []))
    @patch.object(app, 'details', return_value=(TITLE, {'001': DATE}, '가격 안내'))
    @patch.object(app, 'seat_rows', return_value=[dict(seatGradeName='S석', remainCnt=1)])
    def test_choice(self, rows, details, search, fetch, counts):
        self.bot.check(self.key)
        self.bot.message('/등록')
        self.bot.message(app.PAGE_URL)
        for caption in ('S석', '완료'):
            self.bot.callback(next(b['callback_data'] for row in self.send.call_args.args[1]
                                   for b in row if caption in b['text']))
        self.bot.message('2')
        buttons = self.send.call_args.args[1]
        self.bot.callback(buttons[0][0]['callback_data'])
        self.assertIn('S석 5만원', self.send.call_args.args[0])
        self.assertEqual(app.Bot(self.path, '42', 2, []).items[self.key]['venue'], VENUE)
        self.assertEqual(self.bot.stats[self.key]['other']['counts'], {'R석': 5})

    @patch.object(app, 'fetch', return_value={'R석': 3})
    def test_link_only(self, fetch):
        self.bot.items[self.key]['venue'] = dict(name='예술의전당', url='https://www.sac.or.kr', date=DATE, title=TITLE)
        self.bot.check(self.key)
        self.assertIn('링크', self.send.call_args.args[0])

    @patch.object(v, 'search', return_value=([VENUE], []))
    def test_manual_and_expired(self, search):
        self.bot.callback('search:'+self.key)
        self.bot.message(DATE+' '+TITLE)
        search.assert_called_once_with(TITLE, DATE)
        choice = self.send.call_args.args[1][0][0]['callback_data']
        self.bot.message('/취소')
        self.bot.callback('unlink:'+self.key)
        self.bot.callback(choice)
        self.assertNotIn('venue', self.bot.items[self.key])

    @patch.object(v, 'counts', return_value={'R석': 3})
    @patch.object(app, 'fetch', return_value={'R석': 3})
    def test_identical_changes(self, fetch, counts):
        self.bot.check(self.key)
        self.assertEqual(self.send.call_args.args[0].count('+3'), 1)

    @patch.object(v, 'search', return_value=([], []))
    def test_conflicting_session(self, search):
        self.bot.items[self.key]['date'] = '2026-12-20 1830'
        self.bot.callback('search:'+self.key)
        self.bot.message(DATE+' '+TITLE)
        search.assert_not_called()
        self.bot.message('2026-12-20 18:30 '+TITLE)
        search.assert_called_once_with(TITLE, '2026-12-20 18:30')
