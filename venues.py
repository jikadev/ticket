"""Public venue listings and Lotte Concert Hall's per-session inventory."""
import html
import prices
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from difflib import SequenceMatcher
from html.parser import HTMLParser
from http.client import HTTPException
from http.cookiejar import CookieJar

SAC = 'https://www.sac.or.kr'
LOTTE = 'https://www.lotteconcerthall.com'
ERRORS = (HTTPException, OSError, ValueError, KeyError, TypeError, AttributeError)


def read(url, opener=None, params=None):
    data = urllib.parse.urlencode(params).encode() if params else None
    request = urllib.request.Request(url, data, {'User-Agent': 'Mozilla/5.0'})
    with (opener or urllib.request.build_opener()).open(request, timeout=6) as response:
        return response.read().decode('utf-8-sig')


def clean(title):
    return re.sub(r'\s*[|\-–]\s*(?:NOL\s*티켓|놀티켓|인터파크 티켓).*$', '', title, flags=re.I).strip()


def similar(left, right):
    a, b = (re.sub(r'[\W_]', '', html.unescape(t).casefold()) for t in (left, right))
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= .76


def matches(date, other):
    return date[:10] == other[:10] and (len(date) == 10 or date == other)


class _VenuePage(HTMLParser):
    title = ''
    description = ''

    def __init__(self, raw):
        super().__init__()
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        if tag != 'meta':
            return
        attrs = dict(attrs)
        content = (attrs.get('content') or '').strip()
        if attrs.get('property') == 'og:title':
            self.title = content
        elif attrs.get('property') == 'og:description':
            self.description += ' ' + content


def _sac_choices(url, raw, title=None):
    page = _VenuePage(raw)
    title = title or page.title
    days = set(re.findall(r'\d{4}-\d{2}-\d{2}', page.description))
    times = re.findall(r'\d{1,2}:\d{2}', page.description)
    if not title or len(days) != 1 or len(times) != 1:
        return []
    try:
        when = datetime.strptime(days.pop() + ' ' + times[0], '%Y-%m-%d %H:%M')
    except ValueError:
        return []
    return [dict(name='예술의전당', title=title, url=url, date=when.strftime('%Y-%m-%d %H:%M'),
                 offer=prices.sac(raw))]


def _lotte_choice(url, title, when, row):
    choice = dict(name='롯데콘서트홀', title=title, url=url, date=when)
    if row.get('TimeID') is not None and (row.get('Seats') or row.get('IsSoldOut')):
        choice['time_id'] = row['TimeID']
    return choice


def source_choices(url, raw):
    """Build session choices from an already downloaded venue detail page."""
    parse_offer = prices.venue(url)
    if not parse_offer:
        return []
    if parse_offer is prices.sac:
        return _sac_choices(url, raw)

    title = re.sub(r'\s*>\s*롯데콘서트홀$', '', _VenuePage(raw).title)
    if not title:
        return []
    offer = parse_offer(raw)
    try:
        return [dict(_lotte_choice(url, title, when, row), offer=offer)
                for when, row in sessions(raw)]
    except (ValueError, TypeError, KeyError):
        return []


def sac(title, date):
    url = SAC + '/site/main/search/search?sel-category=0&range=all&pagemax=10&query='
    raw = read(url + urllib.parse.quote(title))
    links = re.findall(r'<a\b[^>]*href=["\'](/site/main/show/show_view\?SN=\d+)["\'][^>]*>(.*?)</a>', raw, re.S)
    results = []
    seen = set()
    for path, text in links:
        name = ' '.join(html.unescape(re.sub('<[^>]+>', '', text)).split())
        if path in seen or not similar(title, name):
            continue
        seen.add(path)
        for choice in _sac_choices(SAC + path, read(SAC + path), name):
            if matches(date, choice['date']):
                results.append(choice)
        if len(seen) >= 3:
            break
    return results


def lotte_results(title):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    query = dict(SearchText=title, SearchAreaID=1, PageIndex=1, PageSize=20)
    key = json.loads(read(LOTTE + '/api/historyBack/create', opener, {'value': json.dumps(query, ensure_ascii=False)}))
    raw = read(LOTTE + '/home/search/area?q=' + key['Tag'], opener)
    return json.loads(raw)['SearchResults']


def sessions(raw):
    marker = re.search(r'var initialPlayTimes\s*=\s*', raw)
    if not marker:
        raise ValueError('회차 데이터 없음')
    rows, _ = json.JSONDecoder().raw_decode(raw[marker.end():])
    for row in rows or []:
        text = re.sub(r'\s*\([^)]+\)', '', row['PlayTime'])
        dt = datetime.strptime(text, '%Y-%m-%d %I:%M %p')
        yield dt.strftime('%Y-%m-%d %H:%M'), row


def lotte(title, date):
    results = []
    checked = 0
    for result in lotte_results(title):
        url = result['DetailUrl']
        if not re.fullmatch(re.escape(LOTTE) + r'/product/ko/performance/\d+', url):
            continue
        if not similar(title, result['Title']):
            continue
        days = re.findall(r'\d{4}\.\d{2}\.\d{2}', result['Period'])
        if days and not days[0] <= date[:10].replace('-', '.') <= days[-1]:
            continue
        checked += 1
        detail = read(url)
        for when, row in sessions(detail):
            if matches(date, when):
                choice = _lotte_choice(url, result['Title'], when, row)
                if '"TicketPrice"' in detail:
                    try:
                        choice['offer'] = prices.lotte(detail)
                    except ERRORS:
                        pass  # Price metadata must not prevent a session match.
                results.append(choice)
        if checked >= 3:
            break
    return results


def counts(venue):
    for when, row in sessions(read(venue['url'])):
        if row['TimeID'] != venue['time_id'] or when != venue['date']:
            continue
        if row.get('IsSoldOut'):
            return {}
        if row.get('IsBookable') and row.get('Seats'):
            return {s['ClassName']: int(s['BookableCount']) for s in row['Seats']}
    raise ValueError('해당 회차의 잔여석 확인 불가')


def search(title, date):
    found, errors = [], []
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {pool.submit(func, clean(title), date): name
                for func, name in [(sac, '예술의전당'), (lotte, '롯데콘서트홀')]}
        for job, name in jobs.items():
            try:
                found.extend(job.result())
            except ERRORS:
                errors.append(name)
    return found, errors


def nol_codes(title):
    """Use public search links only as hints. Never fetch a search-supplied URL."""
    seen = set()
    for suffix in (' 놀티켓', ' NOL 티켓'):
        query = urllib.parse.quote(title + suffix)
        try:
            raw = read('https://search.naver.com/search.naver?query=' + query)
        except ERRORS:
            continue
        links = re.finditer(
                r"""href=["']https?://(?:nol\.yanolja\.com/ticket/(?:places/\d+/)?products/|"""
                r"""tickets\.interpark\.com/goods/|ticket\.interpark\.com/Ticket/Goods/GoodsInfo\.asp\?GoodsCode=)"""
                r"""(\d{8})(?=["'&#?/])""", raw, re.I)
        # Search cards often list several editions of the same concert series.
        ranked = {}
        target = re.sub(r'[\W_]', '', title.casefold())
        for link in links:
            card = raw[link.end():link.end()+4096].partition('</a>')[0]
            label = re.sub(r'[\W_]', '', html.unescape(re.sub('<[^>]+>', '', card)).casefold())
            code = link[1]
            ranked[code] = ranked.get(code, False) or target in label
        exact = [code for code, match in ranked.items() if match]
        for code in exact or ranked:
            if code not in seen:
                seen.add(code)
                yield code
                if len(seen) >= 4:
                    return
        if ranked:
            return


def same_product(source, title, place):
    name = re.sub(r'\s+', '', place)
    if source['name'] not in name or not similar(source['title'], clean(title)):
        return False
    # Adjacent concert numbers often have almost identical titles.
    numbers = lambda text: re.findall(r'(\d+)\s*회', text)
    return numbers(source['title']) == numbers(title)
