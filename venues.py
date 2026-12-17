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
        detail = read(SAC + path)
        meta = re.search(r'property="og:description" content="([^"]+)"', detail)
        desc = meta[1] if meta else ''
        days = set(re.findall(r'\d{4}-\d{2}-\d{2}', desc))
        times = re.findall(r'\d{2}:\d{2}', desc)
        if days == {date[:10]} and len(times) == 1:
            when = date[:10] + ' ' + times[0]
            if matches(date, when):
                results.append(dict(name='예술의전당', title=name, date=when, url=SAC + path,
                                    offer=prices.sac(detail)))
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
                choice = dict(name='롯데콘서트홀', title=result['Title'], url=url, date=when)
                if row.get('Seats') or row.get('IsSoldOut'):
                    choice['time_id'] = row['TimeID']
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
