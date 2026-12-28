"""NOL 티켓 빈자리 알림 - Ubuntu 서버용 (알림만 보냄, 예매/결제는 직접).

필요: 스크립트와 같은 폴더의 .env 파일에 TG_TOKEN, TG_CHAT_ID (텔레그램 알림)
      (.env.example 참고. 이미 설정된 환경변수가 있으면 그 값이 우선)
실행:
    python3 seat_alert.py --test            # 텔레그램 테스트 메시지만 전송
    python3 seat_alert.py                   # 전체 등급, 잔여가 한 번에 2석 이상 늘면 알림 (기본)
    python3 seat_alert.py --grades R S      # R석, S석만
    python3 seat_alert.py --min 1           # 1석만 늘어도 알림
    python3 seat_alert.py --interval 60 --max-interval 90   # 60~90초 사이 랜덤 간격

텔레그램 /등록, /관리, /취소. --min은 첫 실행 시 기존 공연에 적용. --grades는 등급 설정이 없는 기존 공연에 적용.

알림 조건: 직전 확인 대비 잔여석이 공연별 설정 수량 이상 한꺼번에 늘 때
          (예: 0 -> 2, 1 -> 3, 2 -> 5). 1석씩 늘면(0 -> 1 -> 2) 알림 안 함.
API가 등급별 잔여 수만 주므로 2석이 '연석'인지는 확인 못 함 -> 좌석배치는 직접 확인.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import venues
import prices
import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError
from datetime import datetime, timedelta, timezone
import re
import uuid
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path

GOODS_CODE = "25013840"   # 공연 번호 (URL 끝 숫자)
PLAY_SEQ = "001"          # 회차 (12/17 19:30)
TICKET_HOME = "https://nol.yanolja.com/ticket"
PAGE_URL = f"{TICKET_HOME}/products/{GOODS_CODE}"
# 공연장 사이트는 놀티켓보다 차단에 민감하므로 공연마다 5~10분 간격으로만 조회한다.
VENUE_INTERVAL = (300, 600)
# 롯데콘서트홀이 이 서버를 봇 차단(Imperva)해서 공연장 잔여석 조회를 꺼둔다. 다시 켜려면 True.
VENUE_CHECK = False


def checks_seats(venue):
    """공연장 잔여석을 직접 조회하는 연결인지. 꺼져 있으면 링크만 제공한다."""
    return bool(VENUE_CHECK and venue and "time_id" in venue)
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load_env(path=ENV_FILE):
    """KEY=VALUE 형식의 .env 파일을 읽어 os.environ에 넣는다 (기존 환경변수는 덮어쓰지 않음)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            os.environ.setdefault(key, value)


def page(code):
    return f"https://nol.yanolja.com/ticket/products/{code}"


def read(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as response:
        return response.read().decode()


# All watches and registrations share the same remaining-seats endpoint.
KST = timezone(timedelta(hours=9))
seat_retry_at = 0.0
# 공연 수와 관계없이 전체 감시 요청은 이 간격(초) ± SEAT_JITTER 범위로 보낸다. 등록 조회 뒤에도 적용한다.
SEAT_GAP = 15
SEAT_JITTER = 0.2
seat_next_at = 0.0
# 공연까지 남은 일수별 우선순위 가중치 (임박할수록 더 자주 조회)
PRIORITY_TIERS = ((1, 24), (3, 16), (7, 8), (30, 4), (90, 2))
DEFAULT_WEIGHT = 4
FAR_WEIGHT = 1


class SeatRateLimit(OSError):
    pass


def seat_rows(code, seq):
    global seat_retry_at, seat_next_at
    if time.monotonic() < seat_retry_at:
        raise SeatRateLimit
    url = f"{page('api')}/remaining-seats?goodsCode={code}&playSeq={seq}"
    gap = SEAT_GAP if not SEAT_JITTER else random.uniform(SEAT_GAP * (1 - SEAT_JITTER), SEAT_GAP * (1 + SEAT_JITTER))
    seat_next_at = time.monotonic() + gap
    try:
        return json.loads(read(url))["remainSeat"]
    except HTTPError as exc:
        if exc.code != 429:
            raise
        delay = (exc.headers or {}).get("Retry-After", "")
        seconds = int(delay) if re.fullmatch("[0-9]{1,9}", delay) else 60
        seat_retry_at = time.monotonic() + max(1, seconds)
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} 놀티켓 요청 제한(429) · {code}/{seq} · "
              f"{max(1, seconds)}초 대기", flush=True)
        raise SeatRateLimit from exc


def retry_time():
    when = datetime.now(KST)
    when += timedelta(seconds=max(0, seat_retry_at - time.monotonic()))
    return f"{when:%H:%M} (한국시간)"


def show_datetime(item):
    date = known_date(menu_item(item))
    if not date:
        return None
    fmt = "%Y-%m-%d %H:%M" if len(date) > 10 else "%Y-%m-%d"
    try:
        dt = datetime.strptime(date, fmt).replace(tzinfo=KST)
    except ValueError:
        return None
    return dt if len(date) > 10 else dt.replace(hour=23, minute=59)


def watch_weight(item, now=None):
    dt = show_datetime(item)
    if dt is None:
        return DEFAULT_WEIGHT
    now = now or datetime.now(KST)
    remaining = (dt - now).total_seconds()
    if remaining <= 0:
        return FAR_WEIGHT
    days = remaining / 86400
    for limit, weight in PRIORITY_TIERS:
        if days <= limit:
            return weight
    return FAR_WEIGHT


def format_duration(seconds):
    total = max(1, round(seconds))
    if total < 60:
        return f"{total}초"
    if total < 3600:
        minutes, rem = divmod(total, 60)
        return f"{minutes}분" if rem == 0 else f"{minutes}분 {rem}초"
    hours, rem = divmod(total, 3600)
    minutes = round(rem / 60)
    if minutes == 60:
        hours += 1
        minutes = 0
    return f"{hours}시간" if minutes == 0 else f"{hours}시간 {minutes}분"


def fetch(code, seq):
    rows = seat_rows(code, seq)
    return {s["seatGradeName"]: int(s["remainCnt"]) for s in rows}


class ProductPage(HTMLParser):
    title = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("property") == "og:title":
            self.title = attrs.get("content") or ""


def parse_page(raw):
    parser = ProductPage()
    parser.feed(raw)
    shows = {}
    # NOL pages may embed JSON as escaped strings in script tags.
    for record in re.findall(r'\{[^{}]*"playSeq"[^{}]*\}', raw.replace('\\"', '"')):
        try:
            row = json.loads(record)
        except ValueError:
            continue
        seq = str(row.get("playSeq"))
        date = str(row.get("playDate", ""))
        if re.fullmatch('[0-9]{1,3}', seq) and int(seq) and re.fullmatch('[0-9]{8}', date):
            shows[seq.zfill(3)] = f"{date[:4]}-{date[4:6]}-{date[6:]} {str(row.get('playTime', ''))[:5]}".strip()
    return parser.title[:100], shows


def product_field(raw, field):
    match = re.search(r'"' + field + r'"\s*:\s*"([^"]*)"', raw)
    return match[1] if match else ""


def single_session(raw, code, catalog=None):
    """Only infer a session for one advertised date and one unambiguous time."""
    day = product_field(raw, "playStartDate")
    if not day or day != product_field(raw, "playEndDate"):
        return {}
    info = product_field(raw, "playTimeInfo").strip()
    # Remove only leading list markers, leaving any extra times or labels visible to fullmatch.
    info = re.sub(r"^[-‐‑–—－·•●○▪■◆▶▷※*\s]+", "", info)
    match = re.fullmatch(
        r'(?:(\d{2}|\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일\s*(?:\([월화수목금토일]\))?\s*)?'
        r'(오전|오후)?\s*(\d{1,2})(?:시(?:\s*(\d{1,2})분)?|:(\d{2}))', info)
    if not match:
        return {}
    try:
        date = datetime.strptime(day, "%Y-%m-%d")
        if match[1]:
            if match[1] not in (date.strftime("%Y"), date.strftime("%y")):
                return {}
            if (int(match[2]), int(match[3])) != (date.month, date.day):
                return {}
        hour = int(match[5])
        if match[4]:
            if not 1 <= hour <= 12:
                return {}
            hour = hour % 12 + (12 if match[4] == "오후" else 0)
        when = date.replace(hour=hour, minute=int(match[6] or match[7] or 0))
        rows = seat_rows(code, "001")
        if rows and all(row["playSeq"] == "001" for row in rows):
            if catalog is not None:
                catalog["rows"] = {"001": rows}
            return {"001": when.strftime("%Y-%m-%d %H:%M")}
    except SeatRateLimit:
        if catalog is not None:
            catalog["limited"] = True
    except venues.ERRORS:
        pass
    return {}


def details(code, catalog=None):
    try:
        raw = read(page(code))
        title, shows = parse_page(raw)
        data = raw.replace('\\"', '"')
        title = product_field(data, "goodsName")[:100] or title
        if catalog and catalog.get("source"):
            if not venues.same_product(catalog["source"], title, product_field(data, "placeName")):
                return title, {}, ""
        info, amounts = prices.nol_info(raw)
        if catalog is not None:
            catalog["amounts"] = amounts
        return title, shows or single_session(data, code, catalog), info
    except (HTTPException, OSError, ValueError):
        return "", {}, "놀티켓 페이지를 읽지 못해 좌석 가격과 할인을 확인할 수 없습니다."


def telegram(method, **params):
    url = f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/{method}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, json.dumps(params).encode(),
                                    {"Content-Type": "application/json"}), timeout=15) as r:
            result = json.load(r)
            ok = result["ok"]
            if method == "sendMessage" and ok:
                print("텔레그램 메시지 전송 성공", flush=True)
                return result["result"]["message_id"]
            return ok
    except Exception as e:
        print(method, type(e).__name__, flush=True)
        return False


def setup_menu():
    chat = os.environ["TG_CHAT_ID"]
    commands = [
        {"command": "register", "description": "등록 · 공연 빈자리 알림 추가"},
        {"command": "manage", "description": "관리 · 등록 목록 확인, 수정 및 삭제"},
        {"command": "cancel", "description": "취소 · 진행 중인 입력 중단"},
        {"command": "start", "description": "도움말 · 사용법 보기"},
    ]
    if not telegram("setMyCommands", scope={"type": "chat", "chat_id": chat},
                    commands=commands):
        return False
    if not telegram("setMyCommands", scope={"type": "chat", "chat_id": chat},
                    commands=commands, language_code="ko"):
        return False
    # Telegram only supports custom menu buttons in private chats.
    return chat.startswith("-") or telegram(
        "setChatMenuButton", chat_id=chat, menu_button={"type": "commands"})


def notify(msg, buttons=None):
    params = {"chat_id": os.environ["TG_CHAT_ID"], "text": msg}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    return telegram("sendMessage", **params)


def ack(callback_id):
    telegram("answerCallbackQuery", callback_query_id=callback_id)


def get_updates(offset, timeout):
    """텔레그램 getUpdates (long polling). 실패하면 예외를 그대로 던짐."""
    token = os.environ.get("TG_TOKEN")
    q = urllib.parse.urlencode({"offset": offset, "timeout": timeout,
                                "allowed_updates": '["message","callback_query"]'})
    url = f"https://api.telegram.org/bot{token}/getUpdates?{q}"
    with urllib.request.urlopen(url, timeout=timeout + 10) as r:
        return json.load(r).get("result", [])


def start_offset():
    """최근 10분 이내에 도착한 명령은 재시작 후에도 처리한다."""
    try:
        updates = get_updates(0, 0)
    except Exception:
        return 0
    cutoff = time.time() - 600
    for update in updates:
        if update.get("message", {}).get("date", 0) >= cutoff:
            return update["update_id"]
    return updates[-1]["update_id"] + 1 if updates else 0


def button(label, data):
    return {"text": label, "callback_data": data}


def known_date(item):
    date = re.sub(r" (\d{2})(\d{2})$", r" \1:\2", item["date"])
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?", date):
        return date
    return ""


def label(item):
    return f"{item['title']} · {item['seq']}회차 {item['date']}".strip()


def grade_id(name):
    return re.sub(r"\s+", "", name).casefold().removesuffix("석")


def grade_options(code, seq, catalog):
    amounts = {grade_id(g): amount for g, amount in catalog.get("amounts", {}).items()}
    options = {}
    try:
        rows = catalog.get("rows", {}).get(seq) or seat_rows(code, seq)
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("seatGradeName"), str):
                continue
            name = row["seatGradeName"].strip()
            identity = grade_id(name)
            if not identity or str(row.get("playSeq", seq)).zfill(3) != seq:
                continue
            amount = amounts.get(identity, "가격 확인 불가")
            for field in ("seatGradePrice", "seatPrice", "price", "salesPrice"):
                value = str(row.get(field, "")).replace(",", "")
                if re.fullmatch("[0-9]{1,10}", value):
                    amount = f"{int(value):,}원"
                    break
            options[identity] = (name, amount)
    except venues.ERRORS:
        options.clear()
    return list(options.values())


def seat_changes(state, counts, wanted, need):
    # Missing counts means no successful lookup yet. An empty snapshot means sold out.
    if "counts" not in state:
        return {}
    previous = {grade_id(g): n for g, n in state["counts"].items()}
    changes = {}
    for grade, count in counts.items():
        identity = grade_id(grade)
        if wanted and identity not in wanted:
            continue
        before = previous.get(identity, 0)
        if count - before >= need:
            changes[grade] = (before, count)
    return changes


PAGE_SIZE = 10


def menu_item(item):
    # The original bundled watch predates stored performance names and ISO dates.
    if (item["code"], item["seq"], item["date"]) == (GOODS_CODE, PLAY_SEQ, "12/17 19:30"):
        item = dict(item, date="2026-12-17 19:30")
        if item["title"] == f"NOL {GOODS_CODE}":
            item["title"] = "2026 서울시향 얍 판 츠베덴의 베토벤 환희의 송가 ①"
    elif known_date(item):
        item = dict(item, date=known_date(item))
    return item


def performance_info(raw):
    """Use only published text, preserving role and work names as printed."""
    sections = {"출연진": [], "연주곡": []}
    active = None
    for line in prices.plain(raw).splitlines():
        heading = line.strip(" []【】<>:·▶■").replace(" ", "").casefold()
        if heading in ("가격", "할인정보", "이용안내", "예매안내", "공연소개", "상품상세"):
            active = None
        elif heading in ("출연진", "출연", "연주자", "artists", "cast"):
            active = "출연진"
        elif heading in ("프로그램", "연주곡", "연주곡목", "곡목", "program", "programme"):
            active = "연주곡"
        elif line.startswith(("※", "*", "[", "■")) or len(line) > 180:
            active = None
        else:
            if re.match(r"^(지휘자?|협연자?|연주단체|오케스트라|연주)\s*[:/|｜]", line):
                active = "출연진"
            if active and line not in sections[active]:
                sections[active].append(line)
    parts = [title + "\n" + "\n".join(lines) for title, lines in sections.items() if lines]
    return "\n\n".join(parts)


class Bot:
    def __init__(self, path, chat, need, grades):
        self.path, self.chat, self.grades = path, chat, grades
        self.pending = None
        self.menu_id = None
        self.menu_rows = []
        self.stats = {}
        self.vclock = 0.0
        self.confirm = None
        if path.exists():
            self.items = json.loads(path.read_text(encoding="utf8"))
        else:
            self.save({uuid.uuid4().hex: dict(code=GOODS_CODE, seq=PLAY_SEQ,
                       title=f"NOL {GOODS_CODE}", date="12/17 19:30", need=need)})

    def save(self, items):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf8")
        tmp.replace(self.path)
        self.items = items

    def conditions(self, item):
        grades = "·".join(sorted(item.get("grades", self.grades))) or "전체 등급"
        return f"{grades} 중 같은 등급에서 {item['need']}석 이상 증가 시 알림"

    def watch_schedule(self, key, now=None):
        now = now or datetime.now(KST)
        weight = watch_weight(self.items[key], now)
        total = sum(watch_weight(item, now) for item in self.items.values())
        turns = total / weight
        rounded = round(turns, 1)
        turns_text = str(int(rounded)) if rounded.is_integer() else f"{rounded:.1f}"
        duration = format_duration(turns * SEAT_GAP)
        if turns == 1:
            return f"조회 주기 · 1회 {SEAT_GAP}초 · 1번({duration})마다 조회"
        return f"조회 주기 · 1회 {SEAT_GAP}초 · 약 {turns_text}번({duration})마다 조회"

    def reply(self, text, rows=None):
        if self.pending and self.pending["step"] not in ("edit", "venue"):
            token = self.pending.setdefault("cancel_token", uuid.uuid4().hex)
            rows = [row for row in rows or [] if row and not row[0].get("callback_data", "").startswith("cancel:")]
            rows.append([button("취소", "cancel:" + token)])
        self.menu_rows = rows or []
        if self.menu_id is None:
            sent = notify(text, rows)
            if type(sent) is int:
                self.menu_id = sent
            return sent
        return telegram("editMessageText", chat_id=self.chat, message_id=self.menu_id,
                        text=text, link_preview_options={"is_disabled": True},
                        reply_markup={"inline_keyboard": rows or []})

    def retry(self, text):
        return self.reply(text, self.menu_rows)

    def manage(self, number=0):
        if not self.items:
            return self.reply("등록된 공연이 없습니다. /등록", [])
        ordered = [(key, menu_item(item)) for key, item in self.items.items()]
        ordered.sort(key=lambda pair: (not bool(known_date(pair[1])), pair[1]["date"] or "미정",
                                       pair[1]["title"], pair[1]["seq"]))
        last = (len(ordered) - 1) // PAGE_SIZE
        number = min(number, last)
        start = number * PAGE_SIZE
        rows = []
        for key, item in ordered[start:start + PAGE_SIZE]:
            date = item["date"] or "날짜 미확인"
            rows.append([button(f"{date} · {item['title']}", f"view:{number}:{key}")])
        nav = []
        if number:
            nav.append(button("← 이전", f"list:{number-1}"))
        if number < last:
            nav.append(button("다음 →", f"list:{number+1}"))
        if nav:
            rows.append(nav)
        return self.reply(f"등록한 공연 ({len(ordered)})", rows)

    def show_watch(self, key, number, info=False):
        item = menu_item(self.items[key])
        url = page(item["code"])
        back = button("← 목록", f"list:{number}")
        if info:
            try:
                published = performance_info(read(url))
                body = published or "출연진과 연주곡을 본문에서 확인할 수 없습니다."
            except venues.ERRORS:
                body = "공연 정보를 불러오지 못했습니다."
            if len(body) > 1750:
                body = body[:1700] + "\n… 전체 내용은 원문에서 확인하세요."
            rows = [[{"text": "놀티켓 원문", "url": url}]]
            if "venue" in item:
                rows[0].append({"text": item["venue"]["name"], "url": item["venue"]["url"]})
            rows.append([button("← 상세", f"view:{number}:{key}"), back])
            return self.reply(f"🎼 {label(item)}\n\n{body}", rows)

        st = self.stats.get(key, {})
        counts = " · ".join(f"{g} {n}석" for g, n in st.get("counts", {}).items())
        rows = [[{"text": "놀티켓 예매", "url": url}, button("다른 예매처 검색", "search:"+key)],
                [button("수정", "edit:"+key), button("삭제", "delete:"+key)]]
        extra = ""
        if "venue" in item:
            v = item["venue"]
            status = st.get("other", {}).get("status", "확인 대기") if checks_seats(v) else "링크만 제공"
            extra = f"\n{v['name']} · {v['title']} · {v['date']} · {status}"
            rows.append([{"text": v["name"], "url": v["url"]}, button("연결 해제", "unlink:"+key)])
        rows.append([button("🎼 공연 정보", f"info:{number}:{key}"), back])
        limited = ""
        if time.monotonic() < seat_retry_at:
            limited = f"\n놀티켓 조회 제한 중 · {retry_time()} 이후 재시도"
        text = (f"🎭 {label(item)}\n{self.conditions(item)}\n{self.watch_schedule(key)}{limited}"
                f"\n{st.get('status', '확인 대기')} {counts}\n{url}{extra}")
        return self.reply(text, rows)

    def handle(self, update):
        cb = update.get("callback_query") or {}
        msg = cb.get("message") or update.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != self.chat:
            return
        try:
            if cb:
                ack(cb["id"])
                return self.callback(cb.get("data", ""), msg.get("message_id"))
            text = msg.get("text", "").strip()
            if not text:
                return
            command = text in ("/등록", "/register", "/관리", "/manage", "/start", "/취소", "/cancel")
            step = self.pending and self.pending["step"]
            answer = step in ("url", "lookup", "session", "grades", "minimum") and not text.startswith("/")
            self.message(text)
            if (command or answer) and msg["chat"].get("type") == "private" and msg.get("message_id"):
                telegram("deleteMessage", chat_id=self.chat, message_id=msg["message_id"])
        except OSError:
            self.retry("목록 저장 실패. 저장 공간과 권한을 확인하고 다시 시도해주세요.")

    def callback(self, data, message_id=None):
        if message_id is not None and message_id != self.menu_id:
            if self.menu_id is not None:
                return
            self.menu_id = message_id
        action, _, key = data.partition(":")
        if action in ("list", "view", "info"):
            number, _, key = key.partition(":")
            if not re.fullmatch("[0-9]{1,8}", number):
                return self.manage()
            if action == "list" or key not in self.items:
                return self.manage(int(number))
            return self.show_watch(key, int(number), info=action == "info")
        if action == "cancel":
            if self.pending and key == self.pending.get("cancel_token"):
                return self.message("/취소")
            return
        if action == "product":
            p = self.pending
            token, _, code = key.partition(":")
            if p and p["step"] == "products" and token == p["token"] and code in p["products"]:
                return self.select_product(p, code)
            return
        if action == "more":
            p = self.pending
            token, _, value = key.partition(":")
            if (not p or p["step"] not in ("session", "grades") or token != p["token"]
                    or not self.current(p) or not re.fullmatch("[0-9]{1,6}", value)):
                return
            if p["step"] == "session":
                return self.sessions(p, int(value))
            return self.grade_keyboard(p, int(value))
        if action in ("draft", "grade", "select", "need"):
            p = self.pending
            token, _, value = key.partition(":")
            step = {"draft": "edit", "grade": "grades", "select": "session", "need": "minimum"}[action]
            if not p or p["step"] != step or token != p["token"] or not self.current(p):
                return self.retry("만료된 선택입니다. /관리")
            if action == "need":
                if value == "custom":
                    p["token"] = uuid.uuid4().hex
                    return self.reply(f"{label(p)}\n최소 증가 좌석 수를 숫자로 입력하세요. 예시 5")
                if value in ("1", "2", "3", "4"):
                    return self.message(value)
                return
            if action == "draft":
                return self.edit_action(p, value)
            if action == "grade":
                return self.toggle_grade(p, value)
            if value in p["shows"]:
                return self.message(value)
            return self.retry("만료된 선택입니다. /관리")
        if action == "pick":
            p = self.pending
            token, _, index = key.partition(":")
            if not p or p["step"] != "venue" or token != p["token"] or p["key"] not in self.items:
                return self.retry("만료된 선택입니다. /관리")
            if index == "no":
                self.pending = None
                return self.reply("기존 설정을 유지합니다. /관리")
            if index.isdecimal() and int(index) < len(p["choices"]):
                return self.change_venue(p["key"], p["choices"][int(index)])
            return
        if key not in self.items:
            return self.reply("이미 삭제되었거나 변경된 항목입니다. /관리")
        if action == "venue_done":
            item = self.items[key]
            venue = item.get("venue")
            if venue and not self.pending:
                return self.reply(f"✅ {item['title']}\n{venue['date']} · {venue['name']} 연결 완료")
            return
        if action == "edit":
            self.confirm = None
            item = self.items[key]
            self.pending = dict(item, key=key, original=item)
            return self.edit_menu(self.pending)
        if action == "search":
            self.pending = {"step": "lookup", "key": key}
            return self.reply(f"{label(self.items[key])}\n날짜, 시간, 공연명을 입력하세요.\n예시 2026-12-20 17:00 크리스마스 지브리 탱고")
        if action == "unlink":
            return self.change_venue(key, None)
        if action == "delete":
            self.confirm = key
            return self.reply(f"{label(self.items[key])} 알림을 삭제할까요?",
                          [[button("삭제 확인", "yes:"+key), button("취소", "no:"+key)]])
        if self.confirm != key:
            return self.reply("만료된 요청입니다. /관리")
        if action == "yes":
            self.save({k: v for k, v in self.items.items() if k != key})
            self.stats.pop(key, None)
            if self.pending and self.pending.get("key") == key:
                self.pending = None
            self.confirm = None
            return self.reply("삭제했습니다. /관리")
        self.confirm = None
        self.reply("삭제를 취소했습니다.")

    def start_from_venue(self, url):
        self.pending = {"step": "url"}
        try:
            choices = venues.source_choices(url, venues.read(url))
        except venues.ERRORS:
            choices = []
        if not choices:
            return self.reply("공연명과 회차를 확인하지 못했습니다. 놀티켓 상세 링크를 보내주세요.")
        source = choices[0]
        self.pending["sources"] = choices
        self.reply(f"{source['title']}\n{source['name']} · 놀티켓에서 같은 공연을 찾고 있습니다.")
        return self.match_source(self.pending, venues.nol_codes(source["title"]))

    def match_source(self, p, codes):
        source = p["sources"][0]
        products = {}
        codes = list(codes)
        for code in codes:
            catalog = {"source": source}
            title, shows, info = details(code, catalog)
            if catalog.get("limited"):
                p["retry_codes"] = codes
                return self.wait_for_seats(p, code, title)
            matches = {}
            for seq, date in shows.items():
                when = re.sub(r" (\d{2})(\d{2})$", r" \1:\2", date)
                candidates = [v for v in p["sources"] if v["date"] == when]
                if len(candidates) == 1:
                    matches[seq] = candidates[0]
            if not matches:
                continue
            products[code] = dict(title=title, catalog=catalog, matched=matches,
                                  shows={seq: v["date"] for seq, v in matches.items()},
                                  price_info=f"{title}\n{source['name']}\n{page(code)}\n{info}\n\n")
        if products:
            p["products"] = products
            if len(products) == 1:
                return self.select_product(p, next(iter(products)))
            p.update(step="products", token=uuid.uuid4().hex)
            rows = []
            text = [f"{source['title']} · {source['name']}\n연결할 놀티켓 상품을 선택하세요."]
            for code, product in products.items():
                dates = list(product["shows"].values())
                text.append(f"{code} · {product['title']}\n{', '.join(dates[:3])}" +
                            (f" 외 {len(dates)-3}회" if len(dates) > 3 else ""))
                rows.append([button(code + " 선택", f"product:{p['token']}:{code}"),
                             {"text": "상품 확인", "url": page(code)}])
            return self.reply("\n\n".join(text), rows)
        return self.reply(f"{source['title']} · {source['name']}\n"
                          "일치하는 놀티켓 회차를 확인하지 못했습니다. 같은 공연의 놀티켓 상세 링크를 보내주세요.",
                          [[{"text": "놀티켓 열기", "url": TICKET_HOME}]])

    def select_product(self, p, code):
        product = p.pop("products")[code]
        p.update(code=code, **product)
        return self.sessions(p)

    def wait_for_seats(self, p, code, title):
        p.update(step="waiting", code=code)
        return self.reply(f"{title or code}\n놀티켓이 이 서버의 요청을 일시 제한했습니다. "
                          "공연 매진 여부와 무관합니다.\n"
                          f"{retry_time()} 이후 회차를 자동으로 다시 확인합니다.")

    def resume_registration(self):
        p = self.pending
        if p and p["step"] == "waiting" and time.monotonic() >= seat_retry_at:
            p["step"] = "url"
            if "retry_codes" in p:
                return self.match_source(p, p.pop("retry_codes"))
            self.message(page(p["code"]))

    def message(self, text):
        if text in ("/등록", "/register", "/관리", "/manage", "/start"):
            self.menu_id = None
        if text in ("/등록", "/register"):
            self.confirm = None
            self.pending = {"step": "url"}
            return self.reply(f"놀티켓, 예술의전당 또는 롯데콘서트홀 공연 상세 링크를 보내주세요.\n"
                          f"🔗 놀티켓 메인 {TICKET_HOME}\n\n중단하려면 /취소")
        if text in ("/취소", "/cancel", "/관리", "/manage", "/start"):
            self.pending = self.confirm = None
            if text in ("/관리", "/manage"):
                return self.manage()
            return self.reply("/등록 · 공연 추가\n/관리 · 목록, 수정 및 삭제\n/취소 · 입력 중단")
        p = self.pending
        if not p:
            self.menu_id = None
            return self.manage()
        if not self.current(p):
            self.pending = None
            return self.reply("만료된 요청입니다. /관리")
        if p["step"] == "waiting":
            return self.retry("놀티켓 조회 제한이 풀리면 자동으로 다시 확인합니다. 중단하려면 취소를 누르세요.")
        if p["step"] == "lookup":
            try:
                datetime.strptime(text[:16], "%Y-%m-%d %H:%M")
                if text[16:17] != " " or not text[17:].strip() or len(text) > 150:
                    raise ValueError
            except ValueError:
                return self.reply("예시처럼 입력하세요. 2026-12-20 17:00 크리스마스 지브리 탱고")
            if p["key"] not in self.items:
                self.pending = None
                return self.reply("삭제된 공연입니다. /관리")
            date = known_date(self.items[p["key"]])
            if date and not venues.matches(date, text[:16]):
                return self.reply(f"등록된 일시({date})와 일치하는 회차를 입력하세요.")
            return self.suggest(p["key"], text[17:].strip(), text[:16])
        if p["step"] in ("venue", "edit", "products"):
            return self.retry("위 버튼을 선택하거나 /취소 를 보내세요.")
        # Strip only sharing parameters from recognized venue URLs before fetching.
        venue_url = re.split(r"[&#]", text, 1)[0]
        if venue_url.startswith(venues.LOTTE + "/"):
            venue_url = venue_url.partition("?")[0].rstrip("/")
        parse_offer = prices.venue(venue_url)
        if parse_offer and p["step"] == "url":
            return self.start_from_venue(venue_url)
        if parse_offer and p["step"] in ("session", "grades", "minimum"):
            try:
                info = parse_offer(venues.read(venue_url))
            except venues.ERRORS:
                info = "공연장 가격과 할인을 조회하지 못했습니다."
            prompt = {"session": "회차 번호", "grades": "등급 선택", "minimum": "최소 증가 좌석 수"}
            return self.reply(f"{info}\n\n계속하려면 {prompt[p['step']]}를 입력하세요.",
                              [row for row in self.menu_rows if "callback_data" in row[0]] +
                              [[{"text": "공연장 상세 보기", "url": venue_url}]])
        if p["step"] == "url":
            match = re.fullmatch(r'https://nol\.yanolja\.com/ticket/(?:places/[0-9]+/)?products/([0-9]{8})/?(?:[?#].*)?', text)
            if not match:
                return self.reply(f"공연 상세 페이지 주소를 다시 보내주세요.\n예시 {PAGE_URL}\n🔗 놀티켓 메인 {TICKET_HOME}")
            code = match[1]
            if p.get("sources"):
                return self.match_source(p, [code])
            p["catalog"] = {}
            title, shows, info = details(code, p["catalog"])
            p["price_info"] = (f"{title or 'NOL '+code}\n{info}\n"
                               "예술의전당이나 롯데콘서트홀 상세 링크로 가격도 확인할 수 있습니다.\n"
                               f"{page(code)}\n\n")
            if p["catalog"].get("limited"):
                return self.wait_for_seats(p, code, title)
            p.update(code=code, title=title or f"NOL {code}", shows=shows)
            return self.sessions(p)
        if p["step"] == "session":
            seq = text.zfill(3)
            if not re.fullmatch('[0-9]{1,3}', text) or int(text) == 0 or (p["shows"] and seq not in p["shows"]):
                return self.retry("유효한 회차 번호를 입력하세요.")
            if "key" in p and self.find_session(p["code"], seq, p["key"]):
                return self.retry("이미 등록된 회차입니다. 다른 회차를 선택하세요.")
            if seq == p.get("seq"):
                return self.edit_menu(p)
            date = p["shows"].get(seq, "")
            if "key" in p:
                original = p["original"]
                if seq == original["seq"]:
                    date = original["date"]
                p["title"] = p.get("new_title") or original["title"]
            p.update(seq=seq, date=date)
            return self.choose_grades(p)
        if p["step"] == "grades":
            if p["options"]:
                return self.retry("위 등급 버튼을 선택하고 완료를 누르세요.")
            if text == "전체":
                return self.finish_grades(p, [])
            names = [g.strip() for g in text.split(",")]
            if len(names) > 40 or any(not grade_id(g) or len(g) > 60 or g.isdecimal()
                                      or g.startswith("/") or g == "전체" for g in names):
                return self.retry("등급명을 쉼표로 구분해 입력하세요. 예시 R석, S석")
            return self.finish_grades(p, list(dict.fromkeys(names)))
        if not re.fullmatch('[0-9]{1,6}', text) or int(text) == 0:
            return self.retry("1 이상의 정수를 입력하세요. 예시 2")
        p["need"] = int(text)
        if "key" in p:
            return self.edit_menu(p)
        return self.commit(p)

    def current(self, p):
        return "original" not in p or self.items.get(p["key"]) is p["original"]

    def find_session(self, code, seq, exclude=None):
        return next((k for k, item in self.items.items() if k != exclude and
                     (item["code"], item["seq"]) == (code, seq)), None)

    def options_page(self, p, text, rows, number=0):
        start = number * 40
        visible = rows[start:start+40]
        nav = []
        for caption, target in (("← 이전", number-1), ("다음 →", number+1)):
            if 0 <= target * 40 < len(rows):
                nav.append(button(caption, f"more:{p['token']}:{target}"))
        if nav:
            visible.append(nav)
        p["number"] = number
        self.reply(p.get("price_info", "") + text, visible)

    def sessions(self, p, number=0):
        p.update(step="session", token=uuid.uuid4().hex)
        options = sorted(p["shows"].items())
        if len(options) == 1 and "key" not in p and "matched" not in p:
            return self.message(options[0][0])
        if not options:
            return self.reply(p.get("price_info", "") +
                              "회차를 조회하지 못했습니다. 예매처 회차 번호(playSeq)를 입력하세요. 예시 001")
        rows = []
        for seq, date in options:
            caption = f"{seq} · {date}"
            if "matched" in p:
                caption += " · 잔여석 감시" if checks_seats(p["matched"][seq]) else " · 링크만 연결"
            rows.append([button(caption, f"select:{p['token']}:{seq}")])
        prompt = "같은 공연인지 확인하고 연결할 회차를 선택하세요." if "matched" in p else "회차를 선택하세요."
        self.options_page(p, prompt, rows, number)

    def edit_menu(self, p):
        p.update(step="edit", token=uuid.uuid4().hex)
        prefix = "draft:" + p["token"] + ":"
        note = ""
        if p["seq"] != p["original"]["seq"]:
            note = "\n저장하면 기존 예매처 연결을 해제하고 새 회차를 검색합니다."
        self.reply(f"✏️ {label(p)}\n{self.conditions(p)}{note}\n저장 전까지 기존 설정으로 감시합니다.",
               [[button("등급 변경", prefix+"grades"), button("최소 증가석 변경", prefix+"minimum")],
                [button("회차 변경", prefix+"session")],
                [button("저장", prefix+"save"), button("취소", prefix+"cancel")]])

    def edit_action(self, p, action):
        if action == "cancel":
            self.pending = None
            return self.reply("수정을 취소했습니다. /관리")
        if action == "save":
            return self.commit(p)
        if action == "minimum":
            return self.minimum(p)
        if action in ("session", "grades"):
            p["catalog"] = {}
            title, shows, _ = details(p["code"], p["catalog"])
            if action == "session":
                p.update(new_title=title, shows=shows)
                return self.sessions(p)
            return self.choose_grades(p)
        self.retry("만료된 선택입니다. /관리")

    def choose_grades(self, p):
        options = grade_options(p["code"], p["seq"], p["catalog"])
        selected = {grade_id(g) for g in p.get("grades", self.grades)} if "key" in p else set()
        # Keep taps from the same keyboard valid while selection updates are in flight.
        p.update(step="grades", token=uuid.uuid4().hex, options=options,
                 all_grades=p.get("grades") == [],
                 selected={i for i, (g, _) in enumerate(options) if grade_id(g) in selected})
        self.grade_keyboard(p)

    def grade_keyboard(self, p, number=0):
        prefix = "grade:" + p["token"] + ":"
        rows = []
        for i, (name, amount) in enumerate(p["options"]):
            mark = "✅ " if i in p["selected"] else ""
            rows.append([button(f"{mark}{name} · {amount}", prefix+str(i))])
        prompt = "감시할 등급을 하나 이상 선택한 뒤 완료를 누르세요. 다시 누르면 선택이 해제됩니다."
        if not rows:
            prompt = "등급을 조회하지 못했습니다. 등급명을 직접 입력하거나(예시 R석, S석) 전체를 선택한 뒤 완료를 누르세요."
        rows.append([button(("✅ " if p["all_grades"] else "")+"전체", prefix+"all"),
                     button("완료", prefix+"done")])
        self.options_page(p, f"{label(p)}\n{prompt}", rows, number)

    def toggle_grade(self, p, value):
        if value == "done":
            if p["all_grades"] or p["selected"]:
                return self.finish_grades(p, [p["options"][i][0] for i in sorted(p["selected"])])
        elif value == "all":
            p["selected"].clear()
            p["all_grades"] = True
        elif re.fullmatch("[0-9]{1,6}", value) and int(value) < len(p["options"]):
            p["all_grades"] = False
            p["selected"].symmetric_difference_update({int(value)})
        else:
            return self.retry("만료된 선택입니다. /관리")
        self.grade_keyboard(p, p.get("number", 0))

    def finish_grades(self, p, grades):
        p["grades"] = grades
        if "key" in p:
            return self.edit_menu(p)
        self.minimum(p)

    def minimum(self, p):
        p.update(step="minimum", token=uuid.uuid4().hex)
        prefix = "need:" + p["token"] + ":"
        rows = [[button(f"{n}석", prefix + str(n)) for n in range(1, 5)],
                [button("직접 입력", prefix + "custom")]]
        self.reply(f"{label(p)}\n같은 등급에서 한 번에 몇 석 이상 늘면 알려드릴까요?", rows)

    def commit(self, p):
        duplicate = self.find_session(p["code"], p["seq"], p.get("key"))
        if "key" in p and duplicate:
            return self.retry("이미 등록된 회차입니다. 다른 회차를 선택하세요. /관리")
        key = p.get("key") or duplicate or uuid.uuid4().hex
        old = self.items.get(key, {})
        changed = bool(old and old["seq"] != p["seq"])
        item = old.copy()
        for field in ("code", "title", "seq", "date", "need", "grades"):
            if field in p:
                item[field] = p[field]
        if changed:
            item.pop("venue", None)
        elif old:
            if not item["date"] or known_date(old).startswith(item["date"] + " "):
                item["date"] = old["date"]
            if item["title"].startswith("NOL "):
                item["title"] = old["title"]
        if "matched" in p:
            return self.change_venue(key, p["matched"][p["seq"]], item)
        self.save({**self.items, key: item})
        self.pending = None
        done = f"✅ {label(item)} · {self.conditions(item)} 설정 완료. /관리"
        if changed:
            self.stats.pop(key, None)
        elif "key" in p:
            return self.reply(done)
        date = known_date(item)
        if not item["title"].startswith("NOL ") and date:
            return self.suggest(key, item["title"], date, done + "\n")
        self.reply(done + "\n회차 정보가 부족합니다. 다른 예매처도 찾을까요?",
               [[button("공연명과 일시로 검색", "search:"+key)]])

    def suggest(self, key, title, date, prefix=""):
        self.reply(prefix + "예술의전당과 롯데콘서트홀에서 같은 공연을 찾고 있습니다.")
        choices, errors = venues.search(title, date)
        note = "조회 실패 · " + ", ".join(errors) + "\n" if errors else ""
        if not choices:
            self.pending = None
            return self.reply(prefix + note + "일치하는 회차를 찾지 못했습니다. /관리에서 다시 검색할 수 있습니다.")
        token = uuid.uuid4().hex
        self.pending = dict(step="venue", token=token, key=key, choices=choices)
        rows = []
        for i, choice in enumerate(choices[:8]):
            mode = "잔여석 감시" if checks_seats(choice) else "링크만 추가"
            rows.append([button(f"{choice['name']} · {mode}", f"pick:{token}:{i}"),
                         {"text": "공연 확인", "url": choice["url"]}])
            note += f"\n{i+1}. {choice['name']} · {choice['title']}\n{choice['date']} · {mode}\n"
            rows[-1][0]["text"] = f"{i+1}. " + rows[-1][0]["text"]
        rows.append([button("추가하지 않기", "pick:"+token+":no")])
        return self.reply(prefix + f"{label(self.items[key])}\n같은 공연·장소·회차인지 확인 후 선택하세요.\n{note}", rows)

    def change_venue(self, key, venue, item=None):
        if item is None:
            item = self.items[key].copy()
        previous = item.get("venue")
        offer = ""
        if venue:
            venue = venue.copy()
            offer = venue.pop("offer", "")
            item["venue"] = venue
        else:
            item.pop("venue", None)
        self.save({**self.items, key: item})
        st = self.stats.get(key, {})
        if previous != venue:
            st.pop("other", None)
        st["due"] = 0
        st.pop("pass", None)
        self.pending = None
        done = f"{label(item)} · {venue['name'] if venue else '놀티켓만'} 설정 완료. /관리"
        if offer:
            rows = [[{"text": "공연장 상세 보기", "url": venue["url"]},
                     button("완료", "venue_done:" + key)]]
            return self.reply(f"{done}\n{venue['title']}\n{offer}", rows)

        return self.reply(done)

    def next_due(self, default):
        due = min((self.stats.get(k, {}).get("due", 0) for k in self.items), default=default)
        return max(due, seat_next_at, seat_retry_at) if self.items else due

    def check_next(self, interval, max_interval):
        """우선순위가 가장 높은 조회 가능 공연 하나를 조회한다. 요청 간격이나 제한 시간이 남았으면 건너뛴다."""
        now = time.monotonic()
        if not self.items or self.next_due(now) > now:
            return
        eligible = [k for k in self.items if self.stats.get(k, {}).get("due", 0) <= now]
        if not eligible:
            return
        now_kst = datetime.now(KST)
        weights = {k: watch_weight(self.items[k], now_kst) for k in eligible}

        def priority(k):
            st = self.stats.get(k, {})
            dt = show_datetime(self.items[k])
            return (st.get("pass", self.vclock), -weights[k],
                    dt is None, dt or datetime.max.replace(tzinfo=KST))

        key = min(eligible, key=priority)
        current_pass = self.stats.get(key, {}).get("pass", self.vclock)
        self.check(key)
        st = self.stats[key]
        if time.monotonic() < seat_retry_at:
            return
        self.vclock = max(self.vclock, current_pass)
        st["pass"] = self.vclock + 1.0 / weights[key]
        if st["fails"] > 0:
            delay = random.uniform(interval, max_interval)
            st["due"] = time.monotonic() + delay * 2 ** min(st["fails"], 4)
        else:
            st["due"] = 0

    def check(self, key):
        item = self.items[key]
        st = self.stats.setdefault(key, {})
        stamp = datetime.now().strftime("%H:%M:%S")
        venue = item.get("venue")
        sources = [("놀티켓", page(item["code"]), st, lambda: fetch(item["code"], item["seq"]))]
        if checks_seats(venue):
            # 여러 공연이 같은 사이트를 동시에 조회하지 않도록 첫 조회 시각을 분산한다.
            other = st.setdefault("other", {"due": time.monotonic() + random.uniform(0, VENUE_INTERVAL[0])})
            if other.get("due", 0) <= time.monotonic():
                sources.append((venue["name"], venue["url"], other, lambda: venues.counts(venue)))

        wanted = {grade_id(g) for g in item.get("grades", self.grades)}
        lines, links, deltas = [], [], []
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            tasks = [(name, url, state, pool.submit(load)) for name, url, state, load in sources]
            for name, url, state, task in tasks:
                try:
                    counts = task.result()
                except SeatRateLimit:
                    state["status"] = f"{stamp} 놀티켓 조회 제한 · 재시도 대기"
                    continue
                except venues.ERRORS as e:
                    # Keep each seller's last successful snapshot across transient errors.
                    state["errors"] = state.get("errors", 0) + 1
                    state["status"] = f"{stamp} 조회 실패 {state['errors']}회 ({type(e).__name__})"
                    if state["errors"] == 5:
                        notify(f"{label(item)} · {name} 연속 조회 실패. 회차를 확인하세요. /관리")
                    continue
                changes = seat_changes(state, counts, wanted, item["need"])
                if changes:
                    deltas.append({grade_id(g): pair for g, pair in changes.items()})
                    lines.append(name + " · " + ", ".join(
                        f"{g} {before} → {count}석 (+{count-before})"
                        for g, (before, count) in changes.items()))
                    links.append([{"text": name + " 예매", "url": url}])
                state.update(counts=counts, errors=0, status=f"{stamp} 확인")
        if len(sources) > 1:
            # 실패가 이어지면 공연장 조회 간격을 최대 8배(80분)까지 늘린다.
            other["due"] = time.monotonic() + random.uniform(*VENUE_INTERVAL) * 2 ** min(other.get("errors", 0), 3)
        st["fails"] = min(state.get("errors", 0) for _, _, state, _ in sources)
        if lines:
            if venue and not checks_seats(venue):
                lines.append(venue["name"] + " · 링크만 제공 (잔여석 미확인)")
                links.append([{"text": venue["name"] + " 링크 · 잔여석 미확인", "url": venue["url"]}])
            if len(links) > 1 and checks_seats(venue):
                if deltas[0] == deltas[1]:
                    lines = ["놀티켓 / " + venue["name"] + " · " + lines[0].partition(" · ")[2]]
                lines.append("같은 좌석이 여러 예매처에 표시될 수 있습니다.")
            notify("\n".join([label(item), *lines, "연석 여부는 좌석배치에서 확인하세요."]), links)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=45, help="연속 실패 백오프 최소 기준(초), 기본 45, 최소 20 (정상 조회는 전체 15초 ±20%%마다 1회)")
    ap.add_argument("--max-interval", type=int, default=80, help="연속 실패 백오프 최대 기준(초), 기본 80")
    ap.add_argument("--grades", nargs="*", default=[], help="등급 미설정 공연의 기본 등급 (예: R S), 생략 시 전체")
    ap.add_argument("--min", type=int, default=2, help="첫 실행 시 기존 공연의 최소 증가 수 (기본 2)")
    ap.add_argument("--test", action="store_true", help="텔레그램 테스트 메시지만 보내고 종료")
    args = ap.parse_args()

    load_env()
    if not (os.environ.get("TG_TOKEN") and os.environ.get("TG_CHAT_ID")):
        sys.exit(f"TG_TOKEN, TG_CHAT_ID를 {ENV_FILE} 에 설정하세요 (.env.example 참고).")

    if args.test:
        print("전송 성공" if notify("NOL 알림 테스트 메시지") else "전송 실패")
        return

    interval = max(args.interval, 20)  # 서버 부담 방지
    max_interval = max(args.max_interval, interval)
    want = {g if g.endswith("석") else g + "석" for g in (args.grades or [])}
    need = max(args.min, 1)
    bot = Bot(Path(ENV_FILE).with_name("watches.json"), os.environ["TG_CHAT_ID"], need, want)
    if not setup_menu():
        print("텔레그램 메뉴 설정에 실패했습니다. 감시는 계속합니다.", flush=True)
    offset = start_offset()
    while True:
        bot.resume_registration()
        bot.check_next(interval, max_interval)
        due = bot.next_due(time.monotonic() + 25)
        if bot.pending and bot.pending["step"] == "waiting":
            due = min(due, seat_retry_at)
        try:
            updates = get_updates(offset, max(0, min(25, int(due - time.monotonic() + 1))))
        except Exception as e:
            print("텔레그램 수신 실패", type(e).__name__, flush=True)
            time.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            bot.handle(update)
            print("텔레그램 요청 처리", flush=True)


if __name__ == "__main__":
    main()
