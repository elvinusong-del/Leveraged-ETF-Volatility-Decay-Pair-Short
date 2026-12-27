"""
페어 숏 페이퍼 트레이딩 결과를 텔레그램으로 보내기 (1시간마다).

    uv run python live/telegram_report.py --dry-run    # 메시지를 화면에만 출력 (토큰 필요 없음)
    uv run python live/telegram_report.py --chat-id    # 봇에게 /start 를 보낸 대화방 번호 보기
    uv run python live/telegram_report.py              # 보내기
    (서버에서는 pair-short-telegram.timer 가 매시 1분에 실행한다)

- 대시보드처럼 results/paper_pair_short_*/ 의 CSV 를 읽기만 한다. 페이퍼 트레이딩 프로그램과 따로 돈다.
- 페어별로 가장 최근 실행만 보낸다. 15분 넘게 갱신이 없으면 경고를 붙인다.

환경 변수 (서버: /etc/pair-short-telegram.env, GitHub 에 올리지 않음):
    TELEGRAM_BOT_TOKEN   @BotFather 가 준 봇 토큰
    TELEGRAM_CHAT_ID     받을 대화방 번호
"""

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import pandas as pd

from dashboard import list_runs, summarize   # 같은 live/ 폴더

KST = "Asia/Seoul"
STALE = pd.Timedelta(minutes=15)


# ============================ 파트 1: 메시지 만들기 ============================
def change_since(equity: pd.Series, ago: pd.Timedelta) -> str:
    """마지막 기록에서 ago 만큼 전과 비교한 수익률. 기록이 그만큼 없으면 '-'."""
    t = equity.index[-1] - ago
    if t < equity.index[0]:
        return "-"
    return f"{(equity.iloc[-1] / equity.asof(t) - 1) * 100:+.2f}%"


def pair_text(run: Path, now: pd.Timestamp) -> str:
    s = summarize(run)
    eq = s["equity"]
    lines = [
        f"{s['info'].get('pair', run.name)}  {s['last']:,.2f} USDT  {s['ret'] * 100:+.2f}%",
        f"  1시간 {change_since(eq, pd.Timedelta(hours=1))} · 24시간 {change_since(eq, pd.Timedelta(hours=24))}"
        f" · 최대 낙폭 {s['dd'] * 100:.2f}%",
        f"  펀딩비 {s['funding_total']:+,.2f} · 수수료 {-s['fee']:,.2f}",
    ]
    if s["next_rebalance"] != "":
        lines.append(f"  다음 리밸런싱 {s['next_rebalance'].tz_convert(KST):%m-%d %H:%M}")
    if now - s["updated"] > STALE:
        lines.append(f"  ⚠ 15분 넘게 갱신 없음 (마지막 {s['updated'].tz_convert(KST):%m-%d %H:%M})")
    return "\n".join(lines)


def build_message(now: pd.Timestamp) -> str:
    blocks = [f"페어 숏 페이퍼 · {now.tz_convert(KST):%m-%d %H:%M} KST"]
    for pair, dirs in sorted(list_runs().items()):
        try:
            blocks.append(pair_text(dirs[-1], now))
        except Exception as e:   # 한 페어를 못 읽어도 나머지는 보낸다
            blocks.append(f"{pair}  ⚠ 읽기 실패: {type(e).__name__}: {e}"[:300])
    if len(blocks) == 1:
        blocks.append("⚠ 결과 폴더가 없음")
    return "\n\n".join(blocks)


# ============================ 파트 2: 텔레그램 API ============================
class TelegramError(RuntimeError):
    pass


def call(token: str, method: str, payload: dict, retries: int = 3, wait: float = 5.0) -> dict:
    """실패하면 몇 번 다시 시도한다. 오류 문구에는 토큰(주소에 들어 있음)을 넣지 않는다."""
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"},
    )
    error = ""
    for attempt in range(retries):
        if attempt:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(request, timeout=20) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as e:
            error = f"HTTP {e.code} {e.read().decode('utf-8', 'replace')[:200]}"
            if e.code != 429 and e.code < 500:   # 토큰이나 대화방 번호가 틀림 -> 다시 해도 같다
                break
        except OSError as e:
            error = f"{type(e).__name__}: {e}"
    raise TelegramError(f"{method} 실패: {error}".replace(token, "***"))


def print_chat_ids(token: str) -> None:
    chats = {}
    for u in call(token, "getUpdates", {})["result"]:
        chat = (u.get("message") or {}).get("chat")
        if chat:
            chats[chat["id"]] = chat.get("title") or chat.get("first_name", "")
    for cid, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={cid}   ({name})")
    if not chats:
        print("대화방이 없음. 텔레그램에서 봇에게 /start 를 보낸 뒤 다시 실행")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="보내지 않고 화면에 출력")
    p.add_argument("--chat-id", action="store_true", help="대화방 번호 보기")
    args = p.parse_args()

    if args.dry_run:
        print(build_message(pd.Timestamp.now(tz="UTC")))
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN 환경 변수가 필요함")
    try:
        if args.chat_id:
            print_chat_ids(token)
            return
        chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not chat:
            raise SystemExit("TELEGRAM_CHAT_ID 환경 변수가 필요함 (--chat-id 로 확인)")
        call(token, "sendMessage", {"chat_id": chat, "text": build_message(pd.Timestamp.now(tz="UTC"))})
        print("sent")
    except TelegramError as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
