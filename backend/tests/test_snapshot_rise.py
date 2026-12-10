"""Tarama snapshot "YÜKSELİR'e yeni geçiş" → kapısız otonom PAPER (2026-12-10)."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app import snapshot_rise as sr
from app.routers import auto_paper


def _klines(closes, vol_last=200.0):
    rows = []
    for i, c in enumerate(closes):
        rows.append([1_700_000_000_000 + i * 300_000, c, c * 1.001, c * 0.999, c, 100.0])
    rows[-1][5] = vol_last
    return rows


RISING = [100.0 + i * 0.1 for i in range(60)]
FALLING = [100.0 - i * 0.1 for i in range(60)]


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    sr._LAST_HIGH_AT.clear()
    sr._LAST_OPEN_AT.clear()
    monkeypatch.setattr(sr, "_WARMED", False)
    for k in list(sr.STATS["blocked"]):
        sr.STATS["blocked"].pop(k)
    for name in ("SNAPSHOT_RISE_ENABLED", "SNAPSHOT_RISE_MIN_SCORE", "SNAPSHOT_RISE_CH24_MIN",
                 "SNAPSHOT_RISE_CH24_MAX", "SNAPSHOT_RISE_GAP_MIN", "SNAPSHOT_RISE_COOLDOWN_MIN"):
        monkeypatch.delenv(name, raising=False)


def test_evaluate_subscores():
    up = sr.evaluate("XTRY", _klines(RISING), 8.0)
    assert (up["s_trend"], up["s_mom"], up["s_high"], up["s_vol"]) == (2, 2, 2, 1)
    assert up["score"] == 7 and sr.is_high(up)
    down = sr.evaluate("XTRY", _klines(FALLING, vol_last=50.0), 8.0)
    assert (down["s_trend"], down["s_mom"], down["s_vol"]) == (-1, -2, 0)
    assert not sr.is_high(down)
    assert sr.evaluate("XTRY", _klines(RISING[:30]), 8.0) is None


def test_overextended_trend_and_far_from_high():
    closes = [100.0] * 59 + [110.0]
    row = sr.evaluate("XTRY", _klines(closes), 8.0)
    assert row["s_trend"] == 1  # EMA20'den ≥ %5 uzak
    closes = [100.0] * 50 + [120.0] + [108.0] * 9
    assert sr.evaluate("XTRY", _klines(closes), 8.0)["s_high"] == -1


def test_ch24_band():
    row = sr.evaluate("XTRY", _klines(RISING), 8.0)
    assert sr.is_high(row)
    assert not sr.is_high({**row, "ch24": 4.9})
    assert not sr.is_high({**row, "ch24": 20.0})


def test_transitions_warmup_gap_and_new_symbol():
    row = sr.evaluate("ATRY", _klines(RISING), 8.0)
    low = {**row, "score": 3}
    # İlk tarama yalnız tohumlar.
    assert sr.pick_transitions([row], now=1000.0) == []
    # Kesintisiz yüksek → geçiş değil.
    assert sr.pick_transitions([row], now=1060.0) == []
    # 10 dk'dan kısa düşüş sonrası dönüş → geçiş değil.
    assert sr.pick_transitions([low], now=1120.0) == []
    assert sr.pick_transitions([row], now=1400.0) == []
    # 10 dk'dan uzun sinyalsiz kalıp dönüş → geçiş.
    assert sr.pick_transitions([low], now=1500.0) == []
    assert [r["symbol"] for r in sr.pick_transitions([row], now=2100.0)] == ["ATRY"]
    # Isınmadan sonra ilk kez görülen sembol → geçiş.
    assert [r["symbol"] for r in sr.pick_transitions([{**row, "symbol": "BTRY"}], now=2160.0)] == ["BTRY"]


@pytest.fixture
def opener(monkeypatch):
    monkeypatch.setattr(auto_paper, "_atr_pct_15m_cached", lambda s, p: 1.0)
    mock = AsyncMock(return_value={"status": "opened", "trade_id": 1})
    monkeypatch.setattr(auto_paper, "try_open_from_notification", mock)
    return mock


def test_dispatch_envelope_and_cooldown(opener):
    row = sr.evaluate("ATRY", _klines(RISING), 8.0)
    assert asyncio.run(sr.dispatch([row])) == {"ATRY"}
    notif = opener.call_args.args[0]
    assert notif["source"] == "snapshot_rise" == auto_paper.UNGATED_SOURCE
    assert notif["notification_key"].startswith("sr:ATRY:")
    assert notif["scan_evidence"]["ungated"] is True
    assert asyncio.run(sr.dispatch([row])) == set()
    assert opener.await_count == 1


def test_disabled_flag(opener, monkeypatch):
    monkeypatch.setenv("SNAPSHOT_RISE_ENABLED", "0")
    row = sr.evaluate("ATRY", _klines(RISING), 8.0)
    assert asyncio.run(sr.dispatch([row])) == set()
    assert opener.await_count == 0


def test_source_prefix():
    assert auto_paper._entry_source_of("sr:ATRY:1700000000000") == ("snapshot_rise", None)


@pytest.fixture
def ungated(monkeypatch):
    """Kapı fonksiyonları çağrılırsa test düşer; yalnız yapısal yol çalışmalı."""
    def boom(*a, **k):
        raise AssertionError("kapı çağrıldı")

    for name in ("_push_gate", "_try_open_impl", "_entry_context", "_compute_entry_gates", "_cooldown_gate",
                 "_resolve_entry_price", "_reopen_gate", "_max_open_gate", "_sizing_gate", "_dispatch_entry"):
        monkeypatch.setattr(auto_paper, name, boom)
    monkeypatch.setattr(auto_paper, "_note_scan_log", lambda n, r: None)
    monkeypatch.setattr(auto_paper, "get_auto_paper_settings",
                        AsyncMock(return_value={"enabled": True, "min_score": 99, "max_open_positions": 1}))
    monkeypatch.setattr(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value=None))
    monkeypatch.setattr(auto_paper.market, "get_ticker", lambda s: {"last_price": 12.5})
    auto_paper._PENDING_MAKER.clear()
    opened = AsyncMock(return_value={"status": "opened", "trade_id": 7, "symbol": "ATRY"})
    monkeypatch.setattr(auto_paper, "_open_new_trade", opened)
    return opened


NOTIF = {"symbol": "ATRY", "source": "snapshot_rise", "score": 10.0, "price": 12.0, "target_pct": 2.0}


def test_ungated_path_skips_all_gates(ungated):
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert res["status"] == "opened"
    args = ungated.call_args.args
    assert args[0] == "ATRY" and args[2] == 12.5
    assert args[3]["max_open_positions"] == 0  # DB içi tavan da kalkar
    assert args[1]["_paper_diagnostics"]["ungated"] is True


def test_ungated_structural_limits(ungated, monkeypatch):
    monkeypatch.setattr(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value={"id": 1}))
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert (res["status"], res["reason"]) == ("blocked", "already_open")
    monkeypatch.setattr(auto_paper, "get_auto_paper_settings", AsyncMock(return_value={"enabled": False}))
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert res["reason"] == "auto_paper_disabled"
    assert ungated.await_count == 0


def test_other_sources_still_gated(monkeypatch):
    seen = []
    monkeypatch.setattr(auto_paper, "_push_gate", AsyncMock(side_effect=lambda n: seen.append("push") or None))
    monkeypatch.setattr(auto_paper, "_try_open_impl", AsyncMock(return_value={"status": "blocked", "reason": "x"}))
    monkeypatch.setattr(auto_paper, "_note_scan_log", lambda n, r: None)
    asyncio.run(auto_paper.try_open_from_notification({**NOTIF, "source": "tarama_target"}))
    assert seen == ["push"]
