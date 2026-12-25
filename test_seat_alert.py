import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import seat_alert as app


class BotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'watches.json'
        self.bot = app.Bot(self.path, '42', 2, [])
        # 기존 테스트는 공연장을 매 확인마다 조회하는 동작을 검증한다.
        interval = patch.object(app, 'VENUE_INTERVAL', (0, 0))
        interval.start()
        self.addCleanup(interval.stop)
        venue_check = patch.object(app, 'VENUE_CHECK', True)
        venue_check.start()
        self.addCleanup(venue_check.stop)
        send = patch.object(app, 'notify')
        self.send = send.start()
        self.addCleanup(send.stop)
        ack = patch.object(app, 'ack')
        ack.start()
        self.addCleanup(ack.stop)

        inventory = patch.object(app, 'seat_rows', return_value=[
            dict(seatGradeName=name, remainCnt=0) for name in ('R석', 'S석', 'A석')])
        self.inventory = inventory.start()
        self.addCleanup(inventory.stop)
        search = patch.object(app.venues, 'search', return_value=([], []))
        self.search = search.start()
        self.addCleanup(search.stop)

    def data(self, label):
        for row in self.send.call_args.args[1]:
            for button in row:
                if label in button['text']:
                    return button['callback_data']
        self.fail(f'{label} 버튼 없음')

    def press(self, label):
        self.click(self.data(label))

    def all_grades(self):
        self.press('전체')
        self.press('완료')

    def say(self, text, chat=42):
        self.bot.handle({'message': {'chat': {'id': chat}, 'text': text}})

    def click(self, data, chat=42):
        self.bot.handle({'callback_query': {'message': {'chat': {'id': chat}},
                                           'id': 'abc', 'data': data}})

    @patch.object(app, 'details', return_value=('공연', {'001': '금'}, '가격 안내'))
    def test_rapid_grades_from_one_keyboard(self, details):
        self.say('/등록')
        self.say(app.PAGE_URL)
        taps = [self.data(name) for name in ('R석', 'S석', 'A석', 'S석', '완료')]
        for data in taps:
            self.click(data)
        self.assertEqual(self.bot.pending['step'], 'minimum')
        self.assertCountEqual(self.bot.pending['grades'], ['R석', 'A석'])
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.click(taps[0])
        self.assertFalse(self.bot.pending['selected'])

    def test_registration_links_to_ticket_home(self):
        for text in ('/등록', '/register', '잘못된 주소'):
            self.say(text)
            self.assertIn('https://nol.yanolja.com/ticket', self.send.call_args.args[0].split())

    def test_delete_and_restart(self):
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        name, keys = self.send.call_args.args
        self.assertIn(app.PAGE_URL, name)
        delete = next(b['callback_data'] for row in keys for b in row if b['text'] == '삭제')
        self.click(delete)
        self.assertEqual(len(self.bot.items), 1)
        confirm = self.send.call_args.args[1][0][0]['callback_data']
        self.click(confirm, 17)
        self.assertEqual(len(self.bot.items), 1)
        self.click(confirm)
        self.assertEqual(app.Bot(self.path, '42', 2, []).items, {})

    @patch.object(app, 'details', return_value=('공연', {}, '가격 안내'))
    def test_manual(self, details):
        self.say('/등록', 5)
        self.send.assert_not_called()
        self.say('/등록')
        self.say('https://example.org/ticket/products/12345678')
        details.assert_not_called()
        self.say('https://nol.yanolja.com/ticket/products/12345678?from=share')
        self.say('3')
        self.all_grades()
        self.say('0')
        self.assertEqual(len(self.bot.items), 1)
        self.say('4')
        item = list(app.Bot(self.path, '42', 2, []).items.values())[-1]
        self.assertEqual((item['seq'], item['need']), ('003', 4))

    @patch.object(app, 'details', return_value=('A', {'005': '금요일'}, '가격 안내'))
    def test_auto(self, details):
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.all_grades()
        self.say('2')
        self.assertEqual(list(self.bot.items.values())[-1]['seq'], '005')

    @patch.object(app.venues, 'counts', side_effect=[OSError(), {'R석': 10}, {'R석': 12}])
    @patch.object(app, 'fetch', side_effect=[{'R석': 23}, {'R석': 23}, {'R석': 25}])
    def test_restart_baseline_per_seller(self, fetch, counts):
        key = next(iter(self.bot.items))
        self.bot.items[key]['venue'] = dict(name='롯데', url='url', time_id=1)
        self.bot.save(self.bot.items)
        restarted = app.Bot(self.path, '42', 2, [])
        restarted.check(key)
        restarted.check(key)
        self.send.assert_not_called()
        restarted.check(key)
        self.send.assert_called_once()
        text = self.send.call_args.args[0]
        self.assertIn('23 → 25', text)
        self.assertIn('10 → 12', text)

    @patch.object(app, 'fetch', side_effect=[{}, {'R석': 23}])
    def test_restart_sold_out_then_available(self, fetch):
        restarted = app.Bot(self.path, '42', 2, [])
        key = next(iter(restarted.items))
        restarted.check(key)
        self.send.assert_not_called()
        restarted.check(key)
        self.assertIn('0 → 23', self.send.call_args.args[0])

    def test_sessions(self):
        raw = '<meta property="og:title" content="공연"><script type="application/json">[{"playSeq":"001","playDate":"20261217"},{"playSeq":"002","playDate":"20261218"}]</script>'
        title, shows = app.parse_page(raw)
        self.assertEqual(title, '공연')
        self.assertEqual(set(shows), {'001', '002'})

    @patch.object(app, 'fetch', side_effect=[{'R': 1, 'S': 1}, {'R': 2, 'S': 2},
                                          OSError(), {'R': 4, 'S': 1}])
    def test_delta(self, fetch):
        key = next(iter(self.bot.items))
        for _ in range(3):
            self.bot.check(key)
        self.send.assert_not_called()
        self.bot.check(key)
        self.send.assert_called_once()
        self.assertIn('R', self.send.call_args.args[0])

    @patch.object(app, 'details', return_value=('A', {'001': '수', '002': '목'}, '가격 안내'))
    def test_session_buttons_and_update(self, details):
        for minimum in ('2', '5'):
            self.say('/등록')
            self.say(app.PAGE_URL)
            select = self.send.call_args.args[1][1][0]['callback_data']
            self.click(select)
            self.all_grades()
            self.say(minimum)
        self.assertEqual(len(self.bot.items), 2)
        item = list(self.bot.items.values())[-1]
        self.assertEqual((item['seq'], item['need']), ('002', 5))

    @patch.object(app, 'fetch', side_effect=[OSError(), {'R석': 23}, {'R석': 25}])
    def test_failure_isolated(self, fetch):
        with patch.object(app, 'details', return_value=('A', {'002': '목'}, '가격 안내')):
            self.say('/등록')
            self.say(app.PAGE_URL)
            self.all_grades()
            self.say('2')
        self.send.reset_mock()
        for key in self.bot.items:
            self.bot.check(key)
        self.send.assert_not_called()
        self.bot.check(next(k for k, w in self.bot.items.items() if w['seq'] == '002'))
        self.send.assert_called_once()
        self.assertIn('23 → 25', self.send.call_args.args[0])
        self.assertIn('002', self.send.call_args.args[0])


    @patch.object(app, 'read', return_value='<h2>가격</h2><p>R석 50,000원</p><h2>할인정보</h2><p>학생 10%</p>')
    def test_prices_before_session(self, read):
        self.say('/등록')
        self.say(app.PAGE_URL)
        read.assert_called_once()
        self.assertIn('학생 10%', self.send.call_args.args[0])
        self.assertEqual(self.bot.pending['step'], 'session')

    @patch.object(app.venues, 'read', return_value='<span>가격</span><span>S석 10,000원</span>')
    @patch.object(app, 'read', side_effect=OSError())
    def test_price_fallback(self, read, venue_read):
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.say('https://www.sac.or.kr/site/main/show/show_view?SN=123')
        self.assertIn('S석 10,000원', self.send.call_args.args[0])
        self.say('001')
        self.all_grades()
        self.assertEqual(self.bot.pending['step'], 'minimum')


    @patch.object(app, 'read', return_value=(
        '<h2>가격</h2><dt>R석</dt><dd>55,000원</dd><p>S석 무료</p><p>B석 10,000원</p>'
        '<h2>할인정보</h2><p>A석 1,000원 할인</p>'
        '<script>{"playSeq":"002","playDate":"20270115"}</script>'))
    def test_grade_buttons_and_persistence(self, read):
        long_grade = '시야제한:' + '객석' * 15
        self.inventory.return_value.append(dict(seatGradeName=long_grade, remainCnt=1))
        self.say('/등록')
        self.say(app.PAGE_URL)
        rows = self.send.call_args.args[1]
        self.assertNotIn('B석', str(rows))
        self.assertNotIn('1,000원', str(rows))
        self.assertIn('무료', str(rows))
        for row in rows:
            for b in row:
                self.assertLessEqual(len(b['callback_data'].encode()), 64)
                self.assertTrue(b['callback_data'].isascii())
        old = self.data('55,000원')
        self.press('S석')
        self.press('S석')
        self.press(long_grade)
        self.press('R석')
        self.press('완료')
        self.click(old)
        self.say('2')
        item = list(app.Bot(self.path, '42', 2, []).items.values())[-1]
        self.assertCountEqual(item['grades'], ['R석', long_grade])
        self.search.assert_not_called()

    @patch.object(app, 'details', return_value=('공연', {'002': '금'}, '가격 안내'))
    def test_manual_grades_and_expired_keyboard(self, details):
        self.inventory.side_effect = OSError()
        self.say('/등록')
        self.say(app.PAGE_URL)
        done = self.data('완료')
        self.say('R석, S석')
        self.say('3')
        key = list(self.bot.items)[-1]
        self.assertCountEqual(self.bot.items[key]['grades'], ['R석', 'S석'])
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.click(done)
        self.assertIn('만료', self.send.call_args.args[0])
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.all_grades()
        self.say('1')
        self.assertEqual(self.bot.items[key]['grades'], [])

    @patch.object(app.venues, 'counts', side_effect=[
        {'R석': 1, 'S석': 6}, {'R석': 2, 'S석': 9}, {'R석': 4, 'S석': 12}])
    @patch.object(app, 'fetch', side_effect=[
        {' r 석': 1, 'S': 5}, {'R': 2, 'S': 9}, {'R': 4, 'S': 14}])
    def test_legacy_and_normalized_independent_deltas(self, fetch, counts):
        key = next(iter(self.bot.items))
        self.bot.grades = {'R석'}
        self.bot.items[key]['venue'] = dict(name='롯데', url='url', time_id=1)
        self.bot.check(key)
        self.bot.items[key]['grades'] = ['r']
        self.bot.grades = {'S석'}
        self.bot.check(key)
        self.send.assert_not_called()
        self.bot.check(key)
        self.send.assert_called_once()
        text, links = self.send.call_args.args
        self.assertEqual(len(links), 2)
        self.assertNotIn('S', text)
        self.assertEqual(text.count('2 → 4'), 1)

    @patch.object(app, 'details', return_value=('공연', {}, '가격 안내'))
    @patch.object(app, 'fetch', return_value={'R석': 3, 'S석': 5})
    def test_edit_draft_cancel_save_no_realert(self, fetch, details):
        key = next(iter(self.bot.items))
        self.bot.grades = {'R석'}
        self.bot.items[key]['venue'] = dict(name='예당', title='공연', date='금', url='url')
        self.bot.check(key)
        self.send.assert_not_called()
        fetch.return_value = {'R석': 3, 'S석': 8}
        self.bot.check(key)
        self.send.assert_not_called()
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        self.assertIn('R석', self.send.call_args.args[0])
        self.press('수정')
        self.press('최소')
        self.say('0')
        self.say('1')
        old_save = self.data('저장')
        self.assertEqual(self.bot.items[key]['need'], 2)
        fetch.return_value = {'R석': 4, 'S석': 5}
        calls = self.send.call_count
        self.bot.check(key)
        self.assertEqual(self.send.call_count, calls)
        self.press('취소')
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        self.press('수정')
        self.click(old_save)
        self.assertIn('만료', self.send.call_args.args[0])
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        self.press('수정')
        self.press('등급')
        self.all_grades()
        self.press('최소')
        self.say('3')
        self.press('저장')
        item = app.Bot(self.path, '42', 2, {'R석'}).items[key]
        self.assertEqual((item['need'], item['grades'], item['venue']['name']), (3, [], '예당'))
        self.send.reset_mock()
        self.bot.check(key)
        self.send.assert_not_called()
        fetch.return_value = {'R석': 3, 'S석': 8}
        self.bot.check(key)
        self.assertIn('S석', self.send.call_args.args[0])

    @patch.object(app, 'details', return_value=('', {'001': '2027-01-15'}, '가격'))
    def test_reregister_preserves_time_and_link_and_shows_explicit_all(self, details):
        key = next(iter(self.bot.items))
        self.bot.grades = {'R석'}
        venue = dict(name='예당', title='공연', date='2027-01-15 19:30', url='url')
        self.bot.items[key].update(venue=venue, title='공연', date=venue['date'])
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.all_grades()
        self.say('3')
        self.assertEqual(self.bot.items[key]['venue'], venue)
        self.search.assert_called_once_with('공연', venue['date'])
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        self.press('수정')
        self.press('등급')
        self.assertIn('✅ 전체', str(self.send.call_args.args[1]))

    def test_minimum_only_keeps_legacy_default_and_rejects_stale_save(self):
        key = next(iter(self.bot.items))
        self.bot.grades = {'R석'}
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        self.press('수정')
        self.press('최소')
        self.say('4')
        self.press('저장')
        saved = app.Bot(self.path, '42', 2, {'S석'}).items[key]
        self.assertNotIn('grades', saved)
        self.assertEqual(saved['need'], 4)
        self.say('/관리')
        self.click(self.send.call_args.args[1][0][0]['callback_data'])
        self.press('수정')
        save = self.data('저장')
        self.click('delete:' + key)
        self.press('삭제 확인')
        self.click(save)
        self.assertEqual(self.bot.items, {})

    @patch.object(app, 'details', return_value=('공연', {'001': '금'}, '가격'))
    def test_grade_keyboard_validation(self, details):
        self.inventory.return_value[0]['seatGradePrice'] = 45000
        self.inventory.return_value.append(dict(remainCnt=1))
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.press('완료')
        self.assertEqual(self.bot.pending['step'], 'grades')
        old_done = self.data('완료')
        self.press('45,000원')
        self.click(old_done.rsplit(':', 1)[0] + ':999')
        self.assertIn('만료', self.send.call_args.args[0])
        self.click(old_done)
        self.assertEqual(self.bot.pending['step'], 'minimum')
        self.click(old_done)
        self.assertIn('만료', self.send.call_args.args[0])
        self.say('3')
        self.assertEqual(next(iter(self.bot.items.values()))['grades'], ['R석'])

    @patch.object(app, 'details', return_value=('새 제목', {
        '001': '2027-01-01', '002': '2027-01-02', '003': '2027-01-03 1930'}, '가격'))
    @patch.object(app, 'fetch', side_effect=[OSError(), {'R석': 7}, {'R석': 9}])
    @patch.object(app.venues, 'counts', side_effect=[{'R석': 6}, {'R석': 6}, {'R석': 8}])
    def test_change_session_duplicate_rematch_and_baseline(self, counts, fetch, details):
        venue = dict(name='롯데', title='공연', url='url', date='2027-01-03 19:30', time_id=1)
        self.search.return_value = ([venue], [])
        key = next(iter(self.bot.items))
        item = self.bot.items[key]
        item['venue'] = dict(name='예당', title='공연', date='금', url='url')
        self.bot.items['second'] = dict(item, seq='002')
        self.click('edit:' + key)
        self.press('회차')
        self.press('002')
        self.assertIn('이미', self.send.call_args.args[0])
        self.say('003')
        self.all_grades()
        self.assertIn('venue', self.bot.items[key])
        self.assertEqual(self.bot.items[key]['seq'], '001')
        self.search.assert_not_called()
        self.press('저장')
        self.assertNotIn('venue', self.bot.items[key])
        self.assertEqual(self.bot.items[key]['seq'], '003')
        self.search.assert_called_once_with('새 제목', '2027-01-03 19:30')
        self.press('롯데')
        self.assertEqual(self.bot.items[key]['venue'], venue)
        self.send.reset_mock()
        self.bot.check(key)
        self.bot.check(key)
        self.send.assert_not_called()
        self.bot.check(key)
        self.assertIn('7 → 9', self.send.call_args.args[0])
        self.assertIn('6 → 8', self.send.call_args.args[0])


class TransportTests(unittest.TestCase):
    @patch.dict(app.os.environ, TG_TOKEN='test', TG_CHAT_ID='42')
    @patch.object(app.urllib.request, 'urlopen')
    def test_send(self, request):
        response = request.return_value.__enter__.return_value
        response.read.return_value = b'{"ok":true,"result":{"message_id":88}}'
        keys = [[app.button('삭제', 'delete:id')]]
        self.assertEqual(app.notify('공연', keys), 88)
        req = request.call_args.args[0]
        body = app.json.loads(req.data)
        self.assertEqual(body['reply_markup']['inline_keyboard'], keys)
        self.assertEqual(body['chat_id'], '42')

    @patch.object(app, 'read', return_value='{"remainSeat":[{"seatGradeName":"R","remainCnt":4}]}')
    def test_api(self, read):
        self.assertEqual(app.fetch('12345678', '002'), {'R': 4})
        read.assert_called_once_with('https://nol.yanolja.com/ticket/products/api/remaining-seats?goodsCode=12345678&playSeq=002')

    def test_broken_http(self):
        from http.client import IncompleteRead
        with patch.object(app, 'read', side_effect=IncompleteRead(b'')):
            with tempfile.TemporaryDirectory() as tmp:
                bot = app.Bot(Path(tmp) / 'watches.json', '42', 2, [])
                key = next(iter(bot.items))
                bot.check(key)
                self.assertEqual(bot.stats[key]['fails'], 1)
            self.assertEqual(app.details('12345678')[:2], ('', {}))

    def test_irrelevant_json(self):
        self.assertEqual(app.parse_page('{"field":"playSeq"}'), ('', {}))

    @patch.dict(app.os.environ, TG_CHAT_ID='42')
    @patch.object(app, 'telegram', return_value=True)
    def test_menu(self, api):
        self.assertTrue(app.setup_menu())
        first, _, second = api.call_args_list
        self.assertEqual(first.args, ('setMyCommands',))
        self.assertEqual(first.kwargs['scope'], {'type': 'chat', 'chat_id': '42'})
        self.assertEqual([c['command'] for c in first.kwargs['commands']],
                         ['register', 'manage', 'cancel', 'start'])
        self.assertEqual(second.args, ('setChatMenuButton',))
        self.assertEqual(second.kwargs, {'chat_id': '42', 'menu_button': {'type': 'commands'}})

    @patch.dict(app.os.environ, TG_CHAT_ID='42')
    @patch.object(app, 'telegram', return_value=True)
    def test_korean_menu(self, api):
        app.setup_menu()
        self.assertEqual(api.call_args_list[1].kwargs.get('language_code'), 'ko')

    def test_pending_registration(self):
        with patch.object(app, 'get_updates', return_value=[{'update_id': 14, 'message': {'date': int(app.time.time()), 'text': '/register'}}]):
            self.assertLessEqual(app.start_offset(), 14)


class SingleSessionTests(unittest.TestCase):
    raw = r'''<script>self.__next_f.push([1,"{\"goodsName\":\"KBS교향악단 제834회 정기연주회\",\"playStartDate\":\"2027-01-15\",\"playEndDate\":\"2027-01-15\",\"playTimeInfo\":\"2027년 1월 15일(금) 오후 7시 30분\"}"])</script>'''

    @patch.object(app, 'read')
    def test_short_year_matches_product_date(self, read):
        raw = self.raw.replace('2027-01-15', '2027-06-18').replace(
            '2027년 1월 15일(금) 오후 7시 30분', '27년 6월 18일 (금) 19:30')
        read.side_effect = [raw, '{"remainSeat":[{"playSeq":"001"}]}',
                            raw.replace('27년', '28년')]
        self.assertEqual(app.details('26016323')[1], {'001': '2027-06-18 19:30'})
        self.assertEqual(app.details('26016323')[1], {})

    @patch.object(app, 'notify')
    @patch.object(app, 'read')
    def test_single_sold_out(self, read, send):
        read.side_effect = [self.raw, '{"remainSeat":[{"playSeq":"001","remainCnt":0,"seatGradeName":"R석"}]}']
        with tempfile.TemporaryDirectory() as tmp:
            bot = app.Bot(Path(tmp) / 'watches.json', '42', 2, [])
            bot.message('/등록')
            bot.message(app.page('26015428'))
            self.assertEqual(bot.pending['step'], 'grades')
            self.assertIn('R석', send.call_args.args[1][0][0]['text'])
            self.assertEqual(read.call_count, 2)
            self.assertEqual(bot.pending['date'], '2027-01-15 19:30')
            self.assertEqual(bot.pending['seq'], '001')
            self.assertEqual(bot.pending['title'], 'KBS교향악단 제834회 정기연주회')

    @patch.object(app, 'read')
    def test_no_guessing(self, read):
        for raw in (self.raw.replace('오후 7시', '오후 2시, 오후 7시'),
                    self.raw.replace('2027-01-15', '2027-01-14', 1)):
            read.return_value = raw
            self.assertFalse(app.details('26015428')[1])
        self.assertEqual(read.call_count, 2)

    @patch.object(app, 'read')
    def test_unconfirmed(self, read):
        for other in ('{"remainSeat":[{"playSeq":"002"}]}', '{"remainSeat":[]}', OSError()):
            read.side_effect = [self.raw, other]
            title, shows, _ = app.details('26015428')
            self.assertFalse(shows)
            self.assertIn('KBS', title)

    @patch.object(app, 'seat_rows', return_value=[{'playSeq': '001'}])
    def test_single_session_list_markers(self, seats):
        def parse(info):
            raw = app.json.dumps(dict(playStartDate='2027-10-29', playEndDate='2027-10-29',
                                      playTimeInfo=info), ensure_ascii=False)
            return app.single_session(raw, '26016262')

        date = '2027년 10월 29일(금) 오후 7시 30분'
        for info in ('- ' + date, '　• ' + date + '　', '※ 27년 10월 29일 (금) 19:30',
                     '—' + date, '▶ ' + date):
            with self.subTest(info=info):
                self.assertEqual(parse(info), {'001': '2027-10-29 19:30'})

        seats.reset_mock()
        for info in ('- ' + date + ', 오후 9시', '• ' + date.replace('29일', '28일'),
                     '예매 시작 - ' + date, '- 19:30 ~ 21:30', '- 1시 / 2시'):
            with self.subTest(info=info):
                self.assertEqual(parse(info), {})
        seats.assert_not_called()
