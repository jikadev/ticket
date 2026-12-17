import unittest
import json
from unittest.mock import patch

import prices

class Prices(unittest.TestCase):
    def test_nol(self):
        raw = '<nav>가격 할인정보</nav><h2>가격</h2><dt>VIP석</dt><dd>100,000원</dd><dt>A석</dt><dd>30,000원</dd><p>NOL 머니 1% 적립</p><h2>할인정보</h2><p>학생 30% (본인 1매)</p><p>학생증 필수</p><h2>이용안내</h2>취소 수수료 10%'
        result = prices.nol(raw)
        for text in ['VIP석 100,000원', 'A석 30,000원', '학생 30%', '학생증 필수']:
            self.assertIn(text, result)
        self.assertNotIn('수수료', result)
        self.assertNotIn('적립', result)

    def test_keep_multiple_published_prices_for_same_grade(self):
        text, amounts = prices.nol_info('<h2>가격</h2><p>R석 70,000원</p><p>R석 80,000원</p>')
        for amount in ('70,000원', '80,000원'):
            self.assertIn(amount, text)
            self.assertIn(amount, amounts['R석'])

    def test_lotte(self):
        data = dict(PerformanceID=1, TicketPrice='S석 5만원', Details=[dict(Name='할인안내', Value='<p>청소년 20%</p>')])
        result = prices.lotte('data: '+json.dumps(data))
        self.assertIn('S석 5만원', result)
        self.assertIn('청소년 20%', result)

    def test_sac(self):
        result = prices.sac('<span>가격</span><span>R석 10,000원</span><div id="discountTab">학생 10%<br>증빙 필수</div>')
        self.assertIn('R석 10,000원', result)
        self.assertIn('증빙 필수', result)

    def test_missing(self):
        self.assertIn('확인 불가', prices.nol('<script>가격 50,000원</script>'))
        self.assertIsNone(prices.venue('https://example.com/product/ko/performance/123'))
