"""TARAMA hedef modeli (pT) → otonom PAPER (2026-12-08)."""
import asyncio
import math
import random
from unittest.mock import AsyncMock

import pytest

from app import tarama_target as tt
from app.routers import auto_paper

# TARAMA'nın TypeScript `predictTarget` çıktısı (aynı vektörler, node ile üretildi).
TS_CASES = [
    ([-3.6391815295473724, -14.516752527813859, 9.590846461732559, -8.887803018608485, 3.6093505602562788,
      -18.138408628195094, 0.9356444315873055, 2.965539083727815, 1.6653506712035329, 86.6369900589568,
      -0.0006459850687740784, 55.35658121992165, 1.5244367793576465, -60, 24.540270740325955,
      -0.9698944533199858, 25.442688598016975, 40.202406630608095, 0, 1, 0, 0, 0],
     0.7524271844660194, 0.42656242912824804, True),
    ([0, 0, 2.5703085417298195, 0.10829704094409277, 3.718439551582541, 0, 0.593174690831401,
      0.26008847918568323, 0, 65.92644296364007, -0.013756840562259287, 58.34539632074329,
      -0.7990868520735737, 0, 7.990700148242976e-14, 0, 0, 36.30515590240458, 1, 0, 0, 0, 0],
     0.1470660446845077, -0.4088299494031574, False),
]


@pytest.mark.parametrize("vec,p,net_ev,qualified", TS_CASES)
def test_prediction_matches_typescript(vec, p, net_ev, qualified):
    out = tt.predict_target(vec)
    assert out["p"] == pytest.approx(p, abs=1e-12)
    assert out["net_ev"] == pytest.approx(net_ev, abs=1e-12)
    assert out["qualified"] is qualified


def _klines(n=240, seed=3, last_live=None):
    rnd = random.Random(seed)
    p, t0, rows = 10.0, 1_700_000_000_000, []
    for i in range(n):
        o = p
        p = p * math.exp(rnd.gauss(0.0005, 0.01))
        qv = rnd.uniform(1e4, 1e5)
        rows.append([t0 + i * 300_000, o, max(o, p) * 1.002, min(o, p) * 0.998, p, qv / p,
                     t0 + i * 300_000 + 299_999, qv, 10, 0, qv * 0.6, 0])
    if last_live is not None:  # açık mum
        rows[-1][1] = rows[-2][4]
        rows[-1][4] = last_live
    return rows


def test_evaluate_uses_closed_bars_and_flags_falling():
    kl = _klines()
    now_ms = kl[-1][6] - 1  # son mum açık
    prev_close = kl[-2][4]
    kl[-1][1] = prev_close
    kl[-1][4] = prev_close * 0.997  # -%0,3
    row = tt.evaluate("SOLTRY", kl, 0.01, now_ms)
    assert row is not None and row["falling"] is True
    assert row["bar_ms"] == kl[-2][0]
    kl[-1][4] = prev_close * 1.002
    assert tt.evaluate("SOLTRY", kl, 0.01, now_ms)["falling"] is False
    assert tt.evaluate("SOLTRY", kl[:90], 0.01, now_ms) is None


def test_is_signal_rule(monkeypatch):
    monkeypatch.delenv("TARAMA_TARGET_MIN_P", raising=False)
    base = {"qualified": True, "p": 0.55, "falling": False}
    assert tt.is_signal(base)
    assert not tt.is_signal({**base, "p": 0.45})
    assert not tt.is_signal({**base, "qualified": False})
    assert not tt.is_signal({**base, "falling": True})


@pytest.fixture
def opener(monkeypatch):
    tt._LAST_OPEN_AT.clear()
    monkeypatch.delenv("TARAMA_TARGET_ENABLED", raising=False)
    monkeypatch.setattr(auto_paper, "_atr_pct_15m_cached", lambda s, p: 1.0)
    mock = AsyncMock(return_value={"status": "opened", "trade_id": 1})
    monkeypatch.setattr(auto_paper, "try_open_from_notification", mock)
    return mock


ROW = {"symbol": "SOLTRY", "price": 100.0, "p": 0.62, "net_ev": 0.4, "eta": 15.0, "qualified": True,
       "falling": False, "bar_ms": 1_700_000_000_000}


def test_dispatch_opens_with_own_source_and_cooldown(opener):
    assert asyncio.run(tt.dispatch([ROW])) == {"SOLTRY"}
    notif = opener.call_args.args[0]
    assert notif["source"] == "tarama_target"
    assert notif["notification_key"] == "tt:SOLTRY:1700000000000"
    assert notif["target_pct"] == pytest.approx(1.65)
    assert 80.0 <= notif["score"] <= 100.0
    # 60 dk soğuma: ikinci deneme auto_paper'a gitmez.
    assert asyncio.run(tt.dispatch([ROW])) == set()
    assert opener.await_count == 1


def test_disabled_flag(opener, monkeypatch):
    monkeypatch.setenv("TARAMA_TARGET_ENABLED", "0")
    assert asyncio.run(tt.dispatch([ROW])) == set()
    assert opener.await_count == 0


def test_auto_paper_accepts_source():
    assert "tarama_target" in auto_paper._SUPER_SCAN_ONLY_ALLOWED_SOURCES
    assert "tarama_target" in auto_paper._MODE_GATE_EXEMPT_SOURCES
    assert auto_paper._entry_source_of("tt:SOLTRY:1700000000000") == ("tarama_target", None)
