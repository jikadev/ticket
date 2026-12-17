"""NOL 티켓 빈자리 알림 - Ubuntu 서버용 (알림만 보냄, 예매/결제는 직접).

필요: 스크립트와 같은 폴더의 .env 파일에 TG_TOKEN, TG_CHAT_ID (텔레그램 알림)
      (.env.example 참고. 이미 설정된 환경변수가 있으면 그 값이 우선)
실행:
    python3 seat_alert.py --test            # 텔레그램 테스트 메시지만 전송
    python3 seat_alert.py                   # 전체 등급, 잔여가 한 번에 2석 이상 늘면 알림 (기본)
    python3 seat_alert.py --grades R S      # R석, S석만
    python3 seat_alert.py --min 1           # 1석만 늘어도 알림
    python3 seat_alert.py --interval 60 --max-interval 90   # 60~90초 사이 랜덤 간격

텔레그램 /등록, /관리, /취소. --min은 첫 실행 시 기존 공연에 적용. --grades는 전체 공통.

알림 조건: 직전 확인 대비 잔여석이 공연별 설정 수량 이상 한꺼번에 늘 때
          (예: 0 -> 2, 1 -> 3, 2 -> 5). 1석씩 늘면(0 -> 1 -> 2) 알림 안 함.
API가 등급별 잔여 수만 주므로 2석이 '연석'인지는 확인 못 함 -> 좌석배치는 직접 확인.
"""
import argparse
import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
import re
import uuid
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path

GOODS_CODE = "25013840"   # 공연 번호 (URL 끝 숫자)
PLAY_SEQ = "001"          # 회차 (12/17 19:30)
TICKET_HOME = "https://nol.yanolja.com/ticket"
PAGE_URL = f"{TICKET_HOME}/products/{GOODS_CODE}"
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


def fetch(code, seq):
    url = f"{page('api')}/remaining-seats?goodsCode={code}&playSeq={seq}"
    rows = json.loads(read(url))["remainSeat"]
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


def details(code):
    try:
        return parse_page(read(page(code)))
    except (HTTPException, OSError, ValueError):
        return "", {}


def telegram(method, **params):
    url = f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/{method}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, json.dumps(params).encode(),
                                    {"Content-Type": "application/json"}), timeout=15) as r:
            ok = json.load(r)["ok"]
            if method == "sendMessage" and ok:
                print("텔레그램 메시지 전송 성공", flush=True)
            return ok
    except Exception as e:
        print(method, type(e).__name__, flush=True)
        return False


def setup_menu():
    chat = os.environ["TG_CHAT_ID"]
    commands = [
        {"command": "register", "description": "등록 · 공연 빈자리 알림 추가"},
        {"command": "manage", "description": "관리 · 등록 목록 확인 및 삭제"},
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


def label(item):
    return f"{item['title']} · {item['seq']}회차 {item['date']}".strip()


class Bot:
    def __init__(self, path, chat, need, grades):
        self.path, self.chat, self.grades = path, chat, grades
        self.pending = None
        self.stats = {}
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

    def manage(self):
        if not self.items:
            return notify("등록된 공연이 없습니다. /등록")
        for key, item in self.items.items():
            url = page(item['code'])
            st = self.stats.get(key, {})
            counts = " · ".join(f"{g} {n}석" for g, n in st.get('counts', {}).items())
            grades = "·".join(sorted(self.grades)) or "전체 등급"
            notify(f"🎭 {label(item)}\n{grades} 중 같은 등급에서 {item['need']}석 이상 증가 시 알림"
                   f"\n{st.get('status', '확인 대기')} {counts}\n{url}",
                   [[{"text": "예매 페이지", "url": url}, button("삭제", "delete:"+key)]])

    def handle(self, update):
        cb = update.get("callback_query") or {}
        msg = cb.get("message") or update.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != self.chat:
            return
        try:
            if cb:
                ack(cb["id"])
                return self.callback(cb.get("data", ""))
            self.message(msg.get("text", "").strip())
        except OSError:
            notify("목록 저장 실패. 저장 공간과 권한을 확인하고 다시 시도해주세요.")

    def callback(self, data):
        action, _, key = data.partition(":")
        if action == "select":
            if self.pending and self.pending["step"] == "session":
                token, _, seq = key.partition(":")
                if token == self.pending["token"] and seq in self.pending["shows"]:
                    return self.message(seq)
            return notify("만료된 선택입니다. /등록")
        if key not in self.items:
            return notify("이미 삭제되었거나 변경된 항목입니다. /관리")
        if action == "delete":
            self.confirm = key
            return notify(f"{label(self.items[key])} 알림을 삭제할까요?",
                          [[button("삭제 확인", "yes:"+key), button("취소", "no:"+key)]])
        if self.confirm != key:
            return notify("만료된 요청입니다. /관리")
        if action == "yes":
            self.save({k: v for k, v in self.items.items() if k != key})
            self.stats.pop(key, None)
            self.confirm = None
            return notify("삭제했습니다. /관리")
        self.confirm = None
        notify("삭제를 취소했습니다.")

    def message(self, text):
        if text in ("/등록", "/register"):
            self.pending = {"step": "url", "token": uuid.uuid4().hex}
            return notify(f"놀티켓에서 공연을 찾은 뒤 상세 페이지 주소를 보내주세요.\n"
                          f"🔗 놀티켓 메인 {TICKET_HOME}\n\n중단하려면 /취소")
        if text in ("/취소", "/cancel", "/관리", "/manage", "/start"):
            self.pending = self.confirm = None
            if text in ("/관리", "/manage"):
                return self.manage()
            return notify("/등록 · 공연 추가\n/관리 · 목록 및 삭제\n/취소 · 입력 중단")
        p = self.pending
        if not p:
            return self.manage()
        if p["step"] == "url":
            match = re.fullmatch(r'https://nol\.yanolja\.com/ticket/products/([0-9]{8})/?(?:[?#].*)?', text)
            if not match:
                return notify(f"공연 상세 페이지 주소를 다시 보내주세요.\n예시 {PAGE_URL}\n🔗 놀티켓 메인 {TICKET_HOME}")
            code = match[1]
            title, shows = details(code)
            p.update(code=code, title=title or f"NOL {code}", shows=shows, step="session")
            if len(shows) == 1:
                return self.message(next(iter(shows)))
            if not shows:
                return notify("회차를 조회하지 못했습니다. 예매처 회차 번호(playSeq)를 입력하세요. 예시 001")
            options = list(sorted(shows.items()))
            for i in range(0, len(options), 40):
                notify("회차를 선택하세요.", [[button(f"{s} · {d}", f"select:{p['token']}:{s}")]
                                      for s, d in options[i:i+40]])
            return
        if p["step"] == "session":
            seq = text.zfill(3)
            if not re.fullmatch('[0-9]{1,3}', text) or int(text) == 0 or (p["shows"] and seq not in p["shows"]):
                return notify("유효한 회차 번호를 입력하세요.")
            p.update(seq=seq, date=p["shows"].get(seq, ""), step="minimum")
            return notify(f"{label(p)}\n같은 등급에서 한 번에 몇 석 이상 늘면 알려드릴까요?")
        if not re.fullmatch('[0-9]{1,6}', text) or int(text) == 0:
            return notify("1 이상의 정수를 입력하세요. 예시 2")
        item = {field: p[field] for field in ("code", "title", "seq", "date")}
        item["need"] = int(text)
        key = next((k for k, v in self.items.items() if
                    (v["code"], v["seq"]) == (p["code"], p["seq"])), uuid.uuid4().hex)
        self.save({**self.items, key: item})
        self.pending = None
        notify(f"✅ {label(item)} · {item['need']}석 이상 증가 알림 설정 완료. /관리")

    def check(self, key):
        item = self.items[key]
        st = self.stats.setdefault(key, {"fails": 0, "counts": {}})
        stamp = datetime.now().strftime("%H:%M:%S")
        try:
            counts = fetch(item["code"], item["seq"])
        except (HTTPException, OSError, ValueError, KeyError, TypeError) as e:
            st["fails"] += 1
            st["status"] = f"{stamp} 조회 실패 {st['fails']}회 ({type(e).__name__})"
            if st["fails"] == 5:
                notify(f"{label(item)} 연속 조회 실패. 회차를 확인하세요. /관리")
            return
        for grade, count in counts.items():
            if self.grades and grade not in self.grades:
                continue
            before = st["counts"].get(grade, 0)
            if count - before >= item["need"]:
                notify(f"{label(item)}\n{grade} 잔여 {before} → {count}석 (+{count-before})! "
                       f"연석 여부는 좌석배치에서 확인하세요.\n{page(item['code'])}")
        st.update(counts=counts, fails=0, status=f"{stamp} 확인")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=45, help="최소 확인 간격(초), 기본 45, 최소 20")
    ap.add_argument("--max-interval", type=int, default=80, help="최대 확인 간격(초), 기본 80")
    ap.add_argument("--grades", nargs="*", default=[], help="감시할 등급 (예: R S), 생략 시 전체")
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
        now = time.monotonic()
        for key in bot.items:
            if bot.stats.get(key, {}).get("due", 0) <= now:
                bot.check(key)
                st = bot.stats[key]
                delay = random.uniform(interval, max_interval)
                st["due"] = time.monotonic() + delay * 2 ** min(st["fails"], 4)
                break
        due = min((bot.stats.get(k, {}).get("due", 0) for k in bot.items), default=now+25)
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
