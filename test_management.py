import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import seat_alert as app


class Management(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bot = app.Bot(Path(tmp.name) / 'test.json', '42', 2, [])
        self.bot.items = {
            'later': dict(code='26015428', seq='001', title='신년 음악회', date='2027-01-15 1930', need=2),
            'early': dict(code='25013840', seq='001', title='겨울 음악회', date='2026-12-17 19:30', need=3),
        }
        api = patch.object(app, 'telegram', return_value=True)
        self.api = api.start()
        self.addCleanup(api.stop)
        env = patch.dict(app.os.environ, TG_CHAT_ID='42')
        env.start()
        self.addCleanup(env.stop)

    def click(self, text, chat=42):
        keys = self.api.call_args.kwargs['reply_markup']['inline_keyboard']
        data = next(b['callback_data'] for row in keys for b in row if text in b['text'])
        self.bot.handle({'callback_query': {'id': 'cb', 'data': data,
                         'message': {'chat': {'id': chat}, 'message_id': 88}}})

    @patch.object(app, 'read', return_value='<p>상품 상세</p><p>[출연진]</p>지휘 / 가<br>협연 / 나<br>연주단체 / 다<br>[프로그램]<br>교향곡 1번<br>가격<br>R석 10원')
    def test_navigation(self, read):
        self.bot.message('/관리')
        self.api.assert_called_once()
        args = self.api.call_args.kwargs
        rows = args['reply_markup']['inline_keyboard']
        self.assertEqual(len(rows), 2)
        self.assertIn('겨울 음악회', rows[0][0]['text'])
        self.assertIn('19:30', rows[1][0]['text'])
        self.assertNotIn('삭제', str(args))
        self.assertNotIn('증가', str(args))
        self.click('신년', chat=4)
        self.api.assert_called_once()
        self.click('신년')
        detail = self.api.call_args.kwargs
        self.assertIn('신년', detail['text'])
        self.assertNotIn('겨울', detail['text'])
        for caption in ('예매', '수정', '삭제', '다른 예매처 검색'):
            self.assertIn(caption, str(detail))
        read.assert_not_called()
        self.click('공연 정보')
        info = self.api.call_args.kwargs['text']
        for part in ('지휘 / 가', '협연 / 나', '연주단체 / 다', '교향곡 1번'):
            self.assertIn(part, info)
        self.assertNotIn('10원', info)
        self.click('상세')
        self.click('목록')
        self.assertEqual(rows, self.api.call_args.kwargs['reply_markup']['inline_keyboard'])
        edits = [c for c in self.api.call_args_list if c.args[0] != 'answerCallbackQuery'][1:]
        self.assertEqual(len(edits), 4)
        for c in edits:
            self.assertEqual(c.args, ('editMessageText',))
            self.assertEqual(c.kwargs['message_id'], 88)

    @patch.object(app, 'read', side_effect=OSError())
    def test_info_failure_and_stale(self, read):
        self.bot.manage()
        self.click('겨울')
        self.click('공연 정보')
        self.assertIn(app.PAGE_URL, str(self.api.call_args))
        del self.bot.items['early']
        self.click('상세')
        self.assertIn('신년', str(self.api.call_args))
        self.assertNotIn('겨울', str(self.api.call_args))

    def test_paging(self):
        for i in range(30):
            self.bot.items[str(i)] = dict(self.bot.items['early'], date='', title=f'음악회{i:02}')
        self.bot.manage()
        self.click('다음')
        page = self.api.call_args.kwargs['reply_markup']
        self.click('음악회')
        self.click('목록')
        self.assertEqual(page, self.api.call_args.kwargs['reply_markup'])

    def test_original_watch_and_unknown_date(self):
        self.bot.items['original'] = dict(code=app.GOODS_CODE, seq=app.PLAY_SEQ,
                                          date='12/17 19:30', title='NOL '+app.GOODS_CODE, need=2)
        self.bot.items['unknown'] = dict(self.bot.items['later'], date='', title='일정 미상')
        self.bot.manage()
        keys = self.api.call_args.kwargs['reply_markup']['inline_keyboard']
        names = [row[0]['text'] for row in keys]
        self.assertIn('서울시향', names[0])
        self.assertIn('신년', names[-2])
        self.assertIn('일정 미상', names[-1])

    def test_no_info_invented(self):
        self.assertEqual(app.performance_info('<p>상품 상세</p><img src="a"><p>가격</p>R석'), '')
        text = app.performance_info('<p>프로그램</p>협주곡<br>※ 변경 가능<br>예매 안내')
        self.assertEqual(text, '연주곡\n협주곡')
