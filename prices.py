"""Display published prices and terms without inferring eligibility."""
import json
import re
from html.parser import HTMLParser


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'nav', 'noscript'):
            self.hidden += 1
        elif tag in ('p', 'li', 'div', 'br', 'dt', 'dd', 'tr', 'h2', 'h3', 'h4'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'nav', 'noscript'):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ('h2', 'h3', 'h4', 'p', 'div', 'li', 'dt', 'dd'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data + ' ')


def plain(raw):
    parser = VisibleText()
    parser.feed(raw)
    lines = (' '.join(line.split()) for line in ''.join(parser.parts).splitlines())
    return '\n'.join(line for line in lines if line)


def summary(source, price, discount):
    unknown = '확인 불가 · 예매 페이지에서 확인해 주세요.'
    if len(discount) > 2100:
        discount = discount[:2100].rsplit('\n', 1)[0] + '\n… 일부 생략, 전체 조건은 상세 페이지 참조'
    return (f'🎟 {source} 좌석 가격\n{price[:1100] or unknown}\n\n'
            f'🏷 할인 안내\n{discount or unknown}\n\n'
            '예매처·회차별로 다를 수 있습니다. 적용 기간과 증빙 조건을 확인하세요.')


def nol_info(raw):
    text = plain(raw)
    sections = re.split(r'(?m)^(가격|할인\s*정보|할인\s*안내|이용\s*안내|취소 및 환불규정|장소|리뷰)$', text)
    amounts = {}
    discount = ''
    for heading, body in zip(sections[1::2], sections[2::2]):
        if heading == '가격':
            body = re.split(r'NOL\s*머니|특정 기간|가격 전체 보기', body)[0]
            rows = re.findall(r'([^\n]{1,45}?)\s*([0-9][0-9,]*\s*원|무료)', body)
            for grade, amount in rows:
                if grade.strip():
                    amounts.setdefault(grade.strip(), []).append(amount)
        elif heading.startswith('할인') and body.strip():
            discount = body.strip()
    amounts = {grade: ' / '.join(dict.fromkeys(values)) for grade, values in amounts.items()}
    price = '\n'.join(f'{grade} {amount}' for grade, amount in amounts.items())
    return summary('놀티켓', price, discount), amounts


def nol(raw):
    return nol_info(raw)[0]


def sac(raw):
    price = re.search(r'>가격</span>\s*<span[^>]*>(.*?)</span>', raw, re.S)
    terms = re.search(r'id="discountTab"[^>]*>(.*?)</div>', raw, re.S)
    return summary('예술의전당', plain(price[1]) if price else '', plain(terms[1]) if terms else '')


def lotte(raw):
    for m in re.finditer(r'data:\s*(?=\{"PerformanceID")', raw):
        data, _ = json.JSONDecoder().raw_decode(raw[m.end():])
        if 'TicketPrice' in data:
            terms = [plain(row['Value']) for row in data.get('Details') or []
                     if '할인' in row['Name'] and row.get('Value')]
            return summary('롯데콘서트홀', plain(data['TicketPrice'] or ''), '\n'.join(terms))
    return summary('롯데콘서트홀', '', '')


def venue(url):
    if re.fullmatch(r'https://www\.sac\.or\.kr/site/main/show/show_view\?SN=\d+', url):
        return sac
    if re.fullmatch(r'https://www\.lotteconcerthall\.com/(?:product/(?:ko/)?performance|kor/Performance/ConcertDetails)/\d+', url):
        return lotte
