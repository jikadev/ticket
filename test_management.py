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
        screen = next(c for c in reversed(self.api.call_args_list) if 'reply_markup' in c.kwargs)
        keys = screen.kwargs['reply_markup']['inline_keyboard']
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
        screen = next(c for c in reversed(self.api.call_args_list) if 'reply_markup' in c.kwargs)
        keys = screen.kwargs['reply_markup']['inline_keyboard']
        names = [row[0]['text'] for row in keys]
        self.assertIn('서울시향', names[0])
        self.assertIn('신년', names[-2])
        self.assertIn('일정 미상', names[-1])

    def test_no_info_invented(self):
        self.assertEqual(app.performance_info('<p>상품 상세</p><img src="a"><p>가격</p>R석'), '')
        text = app.performance_info('<p>프로그램</p>협주곡<br>※ 변경 가능<br>예매 안내')
        self.assertEqual(text, '연주곡\n협주곡')

    def test_one_message_per_flow(self):
        self.api.side_effect = lambda method, **kw: 88 if method == 'sendMessage' else True
        self.bot.message('/등록')
        self.bot.message('bad')
        self.bot.message('/취소')
        self.bot.message('/관리')
        self.click('신년')
        self.click('수정')
        self.click('최소')
        self.bot.message('3')
        self.click('저장')
        calls = [c for c in self.api.call_args_list if c.args[0] != 'answerCallbackQuery']
        self.assertEqual([c.kwargs.get('message_id') for c in calls],
                         [None, 88, 88, None, 88, 88, 88, 88, 88])

    def test_edit_failure_does_not_send_again(self):
        self.api.side_effect = [88, False]
        self.bot.message('/register')
        self.bot.message('bad')
        self.assertEqual(self.api.call_args.args[0], 'editMessageText')

    def test_invalid_input_keeps_edit_buttons(self):
        self.bot.message('/manage')
        self.click('신년')
        self.click('수정')
        self.bot.message('잘못된 입력')
        self.click('최소')
        self.assertEqual(self.bot.pending['step'], 'minimum')

    def incoming(self, text, mid=77, kind='private'):
        self.bot.handle({'message': {'chat': {'id': 42, 'type': kind},
                                     'message_id': mid, 'text': text}})

    def test_delete_only_private_menu_input(self):
        self.api.side_effect = lambda method, **kw: 88 if method == 'sendMessage' else method != 'deleteMessage'
        self.incoming('메모', 70)
        self.incoming('/관리', 71, 'group')
        self.incoming('/등록', 72)
        self.incoming('/unknown', 73)
        self.incoming('주소 오류', 74)
        self.incoming('/cancel', 75)
        deleted = [c.kwargs for c in self.api.call_args_list if c.args[0] == 'deleteMessage']
        self.assertEqual(deleted, [dict(chat_id='42', message_id=i) for i in (72, 74, 75)])
        self.assertIsNone(self.bot.pending)

    def test_minimum_preset_and_manual(self):
        self.bot.message('/관리')
        self.click('신년')
        self.click('수정')
        self.click('최소')
        for n in range(1, 5):
            self.assertIn(f'{n}석', str(self.api.call_args.kwargs['reply_markup']))
        self.click('4석')
        self.assertEqual(self.bot.pending['need'], 4)
        self.click('최소')
        self.click('직접 입력')
        self.bot.message('8')
        self.click('저장')
        self.assertEqual(self.bot.items['later']['need'], 8)
        self.assertNotIn('deleteMessage', [c.args[0] for c in self.api.call_args_list])

    def test_cancel_registration_by_button(self):
        self.bot.message('/등록')
        self.click('취소')
        self.assertIsNone(self.bot.pending)

    @patch.object(app, 'grade_options', return_value=[('R석', '10,000원')])
    @patch.object(app, 'details', return_value=('공연', {'001': ''}, '가격'))
    def test_register_private_url_then_preset(self, details, options):
        self.api.side_effect = lambda method, **kw: 88 if method == 'sendMessage' else True
        self.incoming('/register', 31)
        self.incoming(app.page('12345678'), 32)
        self.click('R석')
        self.click('완료')
        self.click('2석')
        item, = [w for w in self.bot.items.values() if w['code'] == '12345678']
        self.assertEqual(item['need'], 2)
        self.assertEqual([c.kwargs['message_id'] for c in self.api.call_args_list
                          if c.args[0] == 'deleteMessage'], [31, 32])
        self.assertEqual(sum(c.args[0] == 'sendMessage' for c in self.api.call_args_list), 1)

    def test_old_buttons_and_invalid_minimum(self):
        self.bot.message('/관리')
        self.click('신년')
        self.click('수정')
        self.click('최소')
        rows = self.bot.menu_rows
        self.bot.message('0')
        self.assertEqual(self.bot.menu_rows, rows)
        self.click('직접 입력')
        self.bot.callback(rows[0][0]['callback_data'], 88)
        self.assertEqual(self.bot.pending['step'], 'minimum')
        self.bot.message('/등록')
        self.bot.callback(rows[-1][0]['callback_data'], 88)
        self.assertEqual(self.bot.pending['step'], 'url')

    @patch.object(app, 'seat_retry_at', 0, create=True)
    @patch.object(app.time, 'monotonic')
    @patch.object(app, 'read')
    def test_single_session_waits_for_rate_limit(self, read, clock):
        from urllib.error import HTTPError
        clock.return_value = 100
        raw = app.json.dumps(dict(goodsName='제845회', playStartDate='2027-12-26',
                                  playEndDate='2027-12-26', playTimeInfo='2027년 12월 26일(일) 오후 5시'),
                             ensure_ascii=False)
        read.side_effect = [raw, HTTPError('url', 429, 'limit', {'Retry-After': '73'}, None),
                            raw, '{"remainSeat":[{"playSeq":"001","seatGradeName":"A석"}]}']
        self.api.side_effect = lambda method, **kw: 88 if method == 'sendMessage' else True
        self.bot.message('/등록')
        self.bot.message(app.page('26016283'))
        self.assertEqual(self.bot.pending['step'], 'waiting')
        self.bot.check('early')
        self.assertEqual(read.call_count, 2)
        clock.return_value = 172
        self.bot.resume_registration()
        self.assertEqual(read.call_count, 2)
        clock.return_value = 174
        self.bot.resume_registration()
        self.assertEqual(self.bot.pending['step'], 'grades')
        self.assertEqual(self.bot.pending['date'], '2027-12-26 17:00')
        self.assertEqual(self.api.call_args.kwargs['message_id'], 88)

    @patch.object(app, 'seat_retry_at', 200)
    @patch.object(app.time, 'monotonic', return_value=100)
    @patch.object(app, 'read')
    def test_cancel_rate_limited_registration(self, read, clock):
        read.return_value = '{"playStartDate":"2027-12-26","playEndDate":"2027-12-26","playTimeInfo":"17:00"}'
        self.bot.message('/등록')
        self.bot.message(app.page('26016283'))
        self.click('취소')
        clock.return_value = 201
        self.bot.resume_registration()
        self.assertIsNone(self.bot.pending)
        read.assert_called_once()

    def test_collapse_venue_details(self):
        self.bot.menu_id = 88
        for name in ('롯데콘서트홀', '예술의전당'):
            with self.subTest(venue=name):
                venue = dict(name=name, title='신년 음악회', date='2027-01-15 19:30',
                             url='https://example.org', offer='학생 20% 할인')
                if name == '롯데콘서트홀':
                    venue['time_id'] = 1
                self.bot.change_venue('later', venue)
                detail = self.api.call_args.kwargs
                self.assertIn('학생 20%', detail['text'])
                self.assertIn('공연장 상세 보기', str(detail['reply_markup']))
                self.assertIn('완료', str(detail['reply_markup']))
                saved = self.bot.path.read_bytes()
                self.click('완료')
                self.assertEqual(self.api.call_args.args, ('editMessageText',))
                summary = self.api.call_args.kwargs
                self.assertEqual(summary['message_id'], 88)
                self.assertEqual(summary['reply_markup']['inline_keyboard'], [])
                for part in ('신년 음악회', '2027-01-15 19:30', name):
                    self.assertIn(part, summary['text'])
                self.assertNotIn('학생', summary['text'])
                self.assertLess(len(summary['text']), len(detail['text']))
                self.assertEqual(self.bot.path.read_bytes(), saved)
