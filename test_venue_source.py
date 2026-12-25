import json
import unittest
from unittest.mock import patch

import prices
import venues


SAC_URL = venues.SAC + '/site/main/show/show_view?SN=123'
LOTTE_URL = venues.LOTTE + '/product/ko/performance/123'
TITLE = '<meta property="og:title" content="겨울 &amp; 음악">'
DAY = '2027-12-26(일)'
DESCRIPTION = f'{DAY} ~ {DAY} 17:00 콘서트홀'


class VenueSourceTests(unittest.TestCase):
    def setUp(self):
        read = patch.object(venues, 'read', side_effect=AssertionError('unexpected network request'))
        read.start()
        self.addCleanup(read.stop)

    def test_lotte_sessions_share_offer_and_only_track_available_inventory(self):
        rows = [
            dict(PlayTime='2027-12-26 (일) 01:00 PM', TimeID=1, Seats=[dict(ClassName='R석')]),
            dict(PlayTime='2027-12-26 (일) 03:00 PM', TimeID=2, IsSoldOut=True),
            dict(PlayTime='2027-12-26 (일) 05:00 PM', TimeID=3, Seats=[]),
            dict(PlayTime='2027-12-26 (일) 07:00 PM', IsSoldOut=True),
        ]
        raw = ('<meta content="겨울 &amp; 음악 &gt; 롯데콘서트홀" property="og:title">'
               '<script>var initialPlayTimes = ' + json.dumps(rows) + ';'
               'data: {"PerformanceID":123,"TicketPrice":"R석 5만원"}</script>')
        for path in ('/product/ko/performance/123', '/product/performance/123',
                     '/kor/Performance/ConcertDetails/123'):
            with self.subTest(path=path):
                url = venues.LOTTE + path
                show = dict(name='롯데콘서트홀', title='겨울 & 음악', url=url, offer=prices.lotte(raw))
                self.assertEqual(venues.source_choices(url, raw), [
                    dict(show, date='2027-12-26 13:00', time_id=1),
                    dict(show, date='2027-12-26 15:00', time_id=2),
                    dict(show, date='2027-12-26 17:00'),
                    dict(show, date='2027-12-26 19:00'),
                ])

    def test_sac_single_session(self):
        raw = (TITLE + f'<meta property="og:description" content="{DESCRIPTION}">'
               '<span>가격</span><span>R석 10,000원</span>')
        self.assertEqual(venues.source_choices(SAC_URL, raw), [
            dict(name='예술의전당', title='겨울 & 음악', date='2027-12-26 17:00',
                 url=SAC_URL, offer=prices.sac(raw))])

    def test_sac_rejects_conflicting_descriptions(self):
        raw = (TITLE + '<meta property="og:description" content="2027-12-25(토) 17:00 콘서트홀">'
               f'<meta property="og:description" content="{DESCRIPTION}">')
        self.assertEqual(venues.source_choices(SAC_URL, raw), [])

    def test_sac_rejects_ambiguous_or_invalid_dates_and_times(self):
        for desc in (f'2027-12-25(토) ~ {DAY} 17:00 콘서트홀', DESCRIPTION + ' 19:30',
                     f'{DAY} ~ {DAY} 콘서트홀', DESCRIPTION.replace('17:00', '25:00'),
                     DESCRIPTION.replace('12-26', '12-32')):
            with self.subTest(desc=desc):
                raw = TITLE + f'<meta property="og:description" content="{desc}">'
                self.assertEqual(venues.source_choices(SAC_URL, raw), [])

    def test_requires_valid_url_title_and_session(self):
        meta = f'<meta property="og:description" content="{DESCRIPTION}">'
        self.assertEqual(venues.source_choices(SAC_URL + '&extra=1', TITLE + meta), [])
        self.assertEqual(venues.source_choices(SAC_URL, meta), [])
        self.assertEqual(venues.source_choices(LOTTE_URL, TITLE), [])
