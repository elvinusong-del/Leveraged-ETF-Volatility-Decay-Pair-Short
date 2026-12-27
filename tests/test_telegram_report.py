import io
import json
import sys
import urllib.error
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))

import dashboard
import telegram_report as tr

T0 = pd.Timestamp("2026-12-28T00:00:00Z")


def make_run(root: Path, name: str, equities: list[float]) -> None:
    """5분봉 equities 개를 T0 부터 기록한 실행 폴더."""
    d = root / name
    d.mkdir()
    (d / "run_info.json").write_text(json.dumps({
        "pair": "SOXL/SOXS", "starting_capital_usdt": 10_000, "first_entry_time": T0.isoformat(), "interval_hours": 120}))
    rows = [f"{(T0 + i * pd.Timedelta(minutes=5)).isoformat()},{e}" for i, e in enumerate(equities)]
    (d / "equity_5m.csv").write_text("\n".join(["bar_ts_event,equity", *rows]))
    (d / "fills.csv").write_text("commission,qty,px\n1.5,1,100\n")
    (d / "funding_settlements.csv").write_text("amount\n0.75\n")


@pytest.fixture
def results(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "RESULTS_DIR", tmp_path)
    return tmp_path


def test_message_uses_latest_run(results):
    make_run(results, "paper_pair_short_SOXL_20261227_000000", [9_000.0])
    make_run(results, "paper_pair_short_SOXL_20261228_000000", [10_000.0] * 11 + [10_000.0, 10_100.0])   # 65분
    text = tr.build_message(T0 + pd.Timedelta(minutes=66))
    assert "SOXL/SOXS  10,100.00 USDT  +1.00%" in text and "9,000" not in text
    assert "1시간 +1.00% · 24시간 -" in text
    assert "펀딩비 +0.75 · 수수료 -1.50" in text
    assert "다음 리밸런싱 01-02 09:00" in text   # T0 + 120시간, KST
    assert "⚠" not in text


def test_message_warns_when_stale_or_broken(results):
    make_run(results, "paper_pair_short_SOXL_20261228_000000", [10_000.0])
    make_run(results, "paper_pair_short_TQQQ_20261228_000000", [10_000.0])
    (results / "paper_pair_short_TQQQ_20261228_000000" / "run_info.json").write_text("{broken")
    text = tr.build_message(T0 + pd.Timedelta(hours=1))
    assert "15분 넘게 갱신 없음 (마지막 12-28 09:05)" in text
    assert "TQQQ  ⚠ 읽기 실패" in text


def test_no_results(results):
    assert "결과 폴더가 없음" in tr.build_message(T0)


def test_call_hides_token_and_retries_only_temporary_errors(monkeypatch):
    calls = []

    def fail(code):
        def urlopen(request, timeout):
            calls.append(code)
            raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(b"bad bot123:SECRET"))
        return urlopen

    for code, n in ((401, 1), (502, 3)):
        calls.clear()
        monkeypatch.setattr(tr.urllib.request, "urlopen", fail(code))
        with pytest.raises(tr.TelegramError) as e:
            tr.call("123:SECRET", "sendMessage", {}, wait=0)
        assert len(calls) == n and "SECRET" not in str(e.value)
