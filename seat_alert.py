"""NOL 티켓 빈자리 알림 - Ubuntu 서버용 (알림만 보냄, 예매/결제는 직접).

필요: 스크립트와 같은 폴더의 .env 파일에 TG_TOKEN, TG_CHAT_ID (텔레그램 알림)
      (.env.example 참고. 이미 설정된 환경변수가 있으면 그 값이 우선)
실행:
    python3 seat_alert.py --test            # 텔레그램 테스트 메시지만 전송
    python3 seat_alert.py                   # 전체 등급, 잔여가 한 번에 2석 이상 늘면 알림 (기본)
    python3 seat_alert.py --grades R S      # R석, S석만
    python3 seat_alert.py --min 1           # 1석만 늘어도 알림
    python3 seat_alert.py --interval 60 --max-interval 90   # 60~90초 사이 랜덤 간격

상태 확인: 텔레그램에서 봇에 아무 메시지나 보내면 현재 감시 상태를 답장 (TG_CHAT_ID 본인만).

알림 조건: 직전 확인 대비 잔여석이 --min(기본 2)석 이상 한꺼번에 늘 때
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

GOODS_CODE = "25013840"   # 공연 번호 (URL 끝 숫자)
PLAY_SEQ = "001"          # 회차 (12/17 19:30)
PAGE_URL = f"https://nol.yanolja.com/ticket/products/{GOODS_CODE}"
API = ("https://nol.yanolja.com/ticket/products/api/remaining-seats"
       f"?goodsCode={GOODS_CODE}&playSeq={PLAY_SEQ}")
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


def fetch():
    req = urllib.request.Request(API, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)
    return {s["seatGradeName"]: s["remainCnt"] for s in data["remainSeat"]}


def notify(msg):
    token, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT_ID")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat, "text": msg}).encode()
    try:
        urllib.request.urlopen(url, body, timeout=15)
        return True
    except Exception as e:
        print("텔레그램 전송 실패:", type(e).__name__)  # 토큰이 URL에 있어 상세 출력 안 함
        return False


def get_updates(offset, timeout):
    """텔레그램 getUpdates (long polling). 실패하면 예외를 그대로 던짐."""
    token = os.environ.get("TG_TOKEN")
    q = urllib.parse.urlencode({"offset": offset, "timeout": timeout,
                                "allowed_updates": '["message"]'})
    url = f"https://api.telegram.org/bot{token}/getUpdates?{q}"
    with urllib.request.urlopen(url, timeout=timeout + 10) as r:
        return json.load(r).get("result", [])


def skip_old_updates():
    """시작 전에 쌓여 있던 메시지는 무시하고, 그 다음 update_id를 offset으로 돌려줌."""
    try:
        ups = get_updates(-1, 0)
        return ups[-1]["update_id"] + 1 if ups else 0
    except Exception:
        return 0


def fmt_duration(sec):
    h, m = divmod(int(sec) // 60, 60)
    return f"{h}시간 {m}분" if h else f"{m}분"


def status_text(st):
    lines = [f"✅ 감시 중 (실행 {fmt_duration(time.time() - st['started'])}째)"]
    if st["last_check"]:
        lines.append(f"마지막 확인: {st['last_check']} ({'성공' if not st['fails'] else '실패'})")
    else:
        lines.append("마지막 확인: 아직 없음")
    if st["fails"]:
        lines.append(f"⚠️ 확인 실패 {st['fails']}회 연속 (마지막 오류: {st['last_error']})")
    if st["counts"]:
        lines.append(" · ".join(f"{g} {c}" for g, c in st["counts"].items()))
    lines.append(st["rule"])
    return "\n".join(lines)


def wait_and_reply(seconds, st):
    """seconds 동안 기다리면서, 그 사이 본인 chat에서 온 메시지에 상태를 답장."""
    chat = str(os.environ.get("TG_CHAT_ID"))
    end = time.time() + seconds
    while (left := end - time.time()) > 0:
        try:
            ups = get_updates(st["offset"], int(min(left, 25)))
        except Exception as e:
            print("텔레그램 수신 실패:", type(e).__name__, flush=True)
            time.sleep(max(0, min(end - time.time(), 10)))
            continue
        for u in ups:
            st["offset"] = u["update_id"] + 1
            m = u.get("message") or {}
            if str(m.get("chat", {}).get("id")) == chat:
                print("상태 요청 받음 -> 답장", flush=True)
                notify(status_text(st))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=45, help="최소 확인 간격(초), 기본 45, 최소 20")
    ap.add_argument("--max-interval", type=int, default=80, help="최대 확인 간격(초), 기본 80")
    ap.add_argument("--grades", nargs="*", default=[], help="감시할 등급 (예: R S), 생략 시 전체")
    ap.add_argument("--min", type=int, default=2, help="한 번에 이만큼 이상 늘면 알림 (기본 2)")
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
    gap = f"{interval}~{max_interval}초 랜덤"
    want = {g if g.endswith("석") else g + "석" for g in (args.grades or [])}
    need = max(args.min, 1)
    print(f"감시 시작: {PAGE_URL} (간격 {gap}, 등급 {sorted(want) or '전체'}, "
          f"잔여 {need}석 이상 한꺼번에 증가 시 알림)", flush=True)

    st = {"started": time.time(), "last_check": None, "fails": 0, "last_error": None,
          "counts": {}, "offset": skip_old_updates(),
          "rule": f"조건: {'·'.join(sorted(want)) or '전체'} 잔여 {need}석 이상 한꺼번에 증가 시 알림"
                  f" / 간격 {gap}"}
    prev, fails = {}, 0
    while True:
        st["last_check"] = datetime.now().strftime("%H:%M:%S")
        try:
            now = fetch()
            fails = 0
            st["counts"] = now
            print(st["last_check"], now, flush=True)
            for grade, cnt in now.items():
                if want and grade not in want:
                    continue
                before = prev.get(grade, 0)
                if cnt - before >= need:
                    msg = (f"{grade} 잔여 {before} -> {cnt}석 (+{cnt - before})! "
                           f"연석 여부는 좌석배치에서 확인하세요. 지금 예매: {PAGE_URL}")
                    print("★", msg, flush=True)
                    notify(msg)
            prev = now
        except Exception as e:
            fails += 1
            st["last_error"] = type(e).__name__
            print("확인 실패:", type(e).__name__, e, flush=True)
            if fails >= 5:
                notify("NOL 감시가 연속 실패로 종료되었습니다 (차단 가능성).")
                sys.exit("연속 5회 실패 - 종료")
        st["fails"] = fails
        wait_and_reply(random.uniform(interval, max_interval), st)


if __name__ == "__main__":
    main()
