import unittest
from unittest.mock import Mock, patch

import seat_alert as app


class MenuPaging(unittest.TestCase):
    @patch.dict(app.os.environ, TG_CHAT_ID='42')
    @patch.object(app, 'grade_options', return_value=[('R석', '10,000원')])
    @patch.object(app, 'details')
    @patch.object(app, 'telegram')
    def test_register_session_on_next_page(self, telegram, details, grade_options):
        telegram.side_effect = lambda method, **kwargs: 88 if method == 'sendMessage' else True
        shows = {f'{i:03}': f'{i}회 공연' for i in range(1, 42)}
        details.return_value = ('음악회', shows, '가격 안내')
        path = Mock()
        path.exists.return_value = True
        path.read_text.return_value = '{}'
        bot = app.Bot(path, '42', 2, [])

        def buttons():
            rows = telegram.call_args.kwargs['reply_markup']['inline_keyboard']
            return {b['text']: b['callback_data'] for row in rows for b in row}

        def click(caption):
            data = next((data for text, data in buttons().items() if caption in text), None)
            self.assertIsNotNone(data, f'Missing button: {caption}')
            bot.handle({'callback_query': {
                'id': 'cb', 'data': data,
                'message': {'chat': {'id': 42}, 'message_id': 88},
            }})

        bot.message('/등록')
        bot.message('https://nol.yanolja.com/ticket/products/26015428')
        self.assertTrue(any('001' in text for text in buttons()))
        self.assertFalse(any('041' in text for text in buttons()))
        click('다음')
        self.assertFalse(any('001' in text for text in buttons()))
        click('041')

        self.assertEqual(bot.pending['seq'], '041')
        self.assertEqual(bot.pending['date'], shows['041'])
        self.assertEqual(bot.pending['step'], 'grades')
        self.assertTrue(any('R석' in text for text in buttons()))
        grade_options.assert_called_once_with('26015428', '041', bot.pending['catalog'])

        calls = [c for c in telegram.call_args_list if c.args[0] != 'answerCallbackQuery']
        self.assertEqual(calls[0].args, ('sendMessage',))
        for call in calls[1:]:
            self.assertEqual(call.args, ('editMessageText',))
            self.assertEqual(call.kwargs['message_id'], 88)
