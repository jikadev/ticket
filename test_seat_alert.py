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
        send = patch.object(app, 'notify')
        self.send = send.start()
        self.addCleanup(send.stop)
        ack = patch.object(app, 'ack')
        ack.start()
        self.addCleanup(ack.stop)

    def say(self, text, chat=42):
        self.bot.handle({'message': {'chat': {'id': chat}, 'text': text}})

    def click(self, data, chat=42):
        self.bot.handle({'callback_query': {'message': {'chat': {'id': chat}},
                                           'id': 'abc', 'data': data}})

    def test_registration_links_to_ticket_home(self):
        for text in ('/등록', '/register', '잘못된 주소'):
            self.say(text)
            self.assertIn('https://nol.yanolja.com/ticket', self.send.call_args.args[0].split())

    def test_delete_and_restart(self):
        self.say('/관리')
        name, keys = self.send.call_args.args
        self.assertIn(app.PAGE_URL, name)
        delete = next(b['callback_data'] for row in keys for b in row if 'callback_data' in b)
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
        self.say('0')
        self.assertEqual(len(self.bot.items), 1)
        self.say('4')
        item = list(app.Bot(self.path, '42', 2, []).items.values())[-1]
        self.assertEqual((item['seq'], item['need']), ('003', 4))

    @patch.object(app, 'details', return_value=('A', {'005': '금요일'}, '가격 안내'))
    def test_auto(self, details):
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.say('2')
        self.assertEqual(list(self.bot.items.values())[-1]['seq'], '005')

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
            self.say(minimum)
        self.assertEqual(len(self.bot.items), 2)
        item = list(self.bot.items.values())[-1]
        self.assertEqual((item['seq'], item['need']), ('002', 5))

    @patch.object(app, 'fetch', side_effect=[OSError(), {'R석': 2}])
    def test_failure_isolated(self, fetch):
        with patch.object(app, 'details', return_value=('A', {'002': '목'}, '가격 안내')):
            self.say('/등록')
            self.say(app.PAGE_URL)
            self.say('2')
        self.send.reset_mock()
        for key in self.bot.items:
            self.bot.check(key)
        self.send.assert_called_once()
        self.assertIn('002', self.send.call_args.args[0])


    @patch.object(app, 'read', return_value='<h2>가격</h2><p>R석 50,000원</p><h2>할인정보</h2><p>학생 10%</p>')
    def test_prices_before_session(self, read):
        self.say('/등록')
        self.say(app.PAGE_URL)
        read.assert_called_once()
        self.assertIn('학생 10%', self.send.call_args_list[-2].args[0])
        self.assertEqual(self.bot.pending['step'], 'session')

    @patch.object(app.venues, 'read', return_value='<span>가격</span><span>S석 10,000원</span>')
    @patch.object(app, 'read', side_effect=OSError())
    def test_price_fallback(self, read, venue_read):
        self.say('/등록')
        self.say(app.PAGE_URL)
        self.say('https://www.sac.or.kr/site/main/show/show_view?SN=123')
        self.assertIn('S석 10,000원', self.send.call_args.args[0])
        self.say('001')
        self.assertEqual(self.bot.pending['step'], 'minimum')


class TransportTests(unittest.TestCase):
    @patch.dict(app.os.environ, TG_TOKEN='test', TG_CHAT_ID='42')
    @patch.object(app.urllib.request, 'urlopen')
    def test_send(self, request):
        response = request.return_value.__enter__.return_value
        response.read.return_value = b'{"ok":true}'
        keys = [[app.button('삭제', 'delete:id')]]
        self.assertTrue(app.notify('공연', keys))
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

    @patch.object(app, 'notify')
    @patch.object(app, 'read')
    def test_single_sold_out(self, read, send):
        read.side_effect = [self.raw, '{"remainSeat":[{"playSeq":"001","remainCnt":0,"seatGradeName":"R석"}]}']
        with tempfile.TemporaryDirectory() as tmp:
            bot = app.Bot(Path(tmp) / 'watches.json', '42', 2, [])
            bot.message('/등록')
            bot.message(app.page('26015428'))
            self.assertEqual(bot.pending['step'], 'minimum')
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
