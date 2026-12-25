import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import seat_alert as app

SAC = 'https://www.sac.or.kr/site/main/show/show_view?SN=80592'
TITLE = 'KBS교향악단 제845회 정기연주회'
DETAIL = f'<meta property="og:title" content="{TITLE}"><meta property="og:description" content="2027-12-26 17:00 콘서트홀">'
NOL = json.dumps(dict(goodsName=TITLE, placeName='예술의전당 콘서트홀',
                      playStartDate='2027-12-26', playEndDate='2027-12-26',
                      playTimeInfo='오후 5시'), ensure_ascii=False)


class Reverse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bot = app.Bot(Path(tmp.name)/'watches.json', '42', 2, [])
        for module, name, value in [(app, 'notify', None), (app, 'read', NOL),
                                    (app.venues, 'read', DETAIL),
                                    (app, 'seat_rows', [dict(playSeq='001', seatGradeName='B석')])]:
            mock = patch.object(module, name, return_value=value)
            self.addCleanup(mock.stop)
            setattr(self, name if module is app else 'venue_read', mock.start())
        self.bot.message('/등록')

    def press(self, label):
        data = next(b['callback_data'] for row in self.bot.menu_rows for b in row if label in b['text'])
        self.bot.callback(data)

    def test_sac_registration(self):
        self.venue_read.side_effect = [DETAIL, '<a href="https://nol.yanolja.com/ticket/products/26016283">']
        self.bot.message(SAC)
        self.assertEqual(self.bot.pending['step'], 'session')
        self.press('17:00')
        self.press('B석')
        self.press('완료')
        self.press('2석')
        item = list(self.bot.items.values())[-1]
        self.assertEqual(item['venue']['url'], SAC)
        self.assertNotIn('time_id', item['venue'])
        self.assertEqual(item['grades'], ['B석'])
        self.assertEqual(item['code'], '26016283')
        self.press('완료')

    def test_mismatch_and_manual_fallback(self):
        self.venue_read.side_effect = [DETAIL, '', '']
        self.bot.message(SAC)
        for bad in (NOL.replace('845', '844'), NOL.replace('5시', '6시'),
                    NOL.replace('예술의전당','롯데콘서트홀')):
            self.read.return_value = bad
            self.bot.message(app.page('26016283'))
            self.assertEqual(self.bot.pending['step'], 'url')
        self.read.return_value = NOL
        self.bot.message(app.page('26016283'))
        self.assertEqual(self.bot.pending['step'], 'session')
        self.assertEqual(self.bot.pending['shows'], {'001':'2027-12-26 17:00'})

    def test_lotte_registration_ranks_exact_title_and_matches_time(self):
        lotte = app.venues.LOTTE + '/product/ko/performance/123'
        times = [dict(PlayTime=f'2027-12-26 {hour}:00 PM', TimeID=hour, IsSoldOut=True)
                 for hour in (3, 5)]
        raw = (f'<meta property="og:title" content="{TITLE} &gt; 롯데콘서트홀">'
               'var initialPlayTimes = ' + json.dumps(times))
        links = ''.join(f'<a href="http://ticket.interpark.com/Ticket/Goods/GoodsInfo.asp?GoodsCode=26016{n}">'
                        f'KBS교향악단 제{n}회 정기연주회</a>' for n in range(839, 846))
        self.venue_read.side_effect = [raw, links]
        self.read.return_value = NOL.replace('예술의전당 콘서트홀', '롯데콘서트홀')
        self.bot.message(lotte)
        self.read.assert_called_once_with(app.page('26016845'))
        self.press('17:00')
        self.press('전체')
        self.press('완료')
        self.press('1석')
        self.assertEqual(list(self.bot.items.values())[-1]['venue']['time_id'], 5)

    def test_shared_link_and_retry_keep_origin(self):
        self.venue_read.side_effect = [DETAIL, '<a href="https://nol.yanolja.com/ticket/products/26016283">']
        self.seat_rows.side_effect = [app.SeatRateLimit(), [dict(playSeq='001', seatGradeName='B석')]]
        self.bot.message(SAC + '&utm_source=share#detail')
        self.assertEqual(self.bot.pending['step'], 'waiting')
        self.bot.resume_registration()
        self.assertEqual(self.bot.pending['matched']['001']['url'], SAC)
        self.assertEqual(self.venue_read.call_count, 2)

    def test_multi_session_filter(self):
        self.venue_read.side_effect = [DETAIL, '<a href="https://nol.yanolja.com/ticket/products/26016283">']
        self.read.return_value = NOL + json.dumps([
            dict(playSeq='001', playDate='20271226', playTime='1500'),
            dict(playSeq='002', playDate='20271226', playTime='1700')])
        self.bot.message(SAC)
        self.assertEqual(self.bot.pending['shows'], {'002': '2027-12-26 17:00'})
        self.bot.message('1')
        self.assertEqual(self.bot.pending['step'], 'session')

    def test_multiple_products_require_selection(self):
        self.venue_read.side_effect = [DETAIL, ''.join(
            f'<a href="{app.page(code)}">{TITLE}</a>' for code in ('26016283', '26016284'))]
        self.bot.message(SAC)
        self.assertEqual(self.bot.pending['step'], 'products')
        self.press('26016284')
        self.assertEqual(self.bot.pending['code'], '26016284')
        self.press('17:00')
        self.assertEqual(self.bot.pending['step'], 'grades')
