"""Büyük Hareket konsensüsü (Nabız + BH tohumu + Kıvılcım/Ateşleme) → otonom PAPER (2026-12-06)."""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from app import futures_ignition as fi
from app import large_move_confluence as lmc
from app.routers import auto_paper


def _row(symbol="SOLTRY", stage="BUILDING"):
    return {"symbol": symbol, "usdt_symbol": symbol[:-3] + "USDT", "stage": stage, "price_try": 104.0,
            "bsr_now": 1.7, "bsr_prev": 1.5, "global_tbr_pct": 61.0, "vol_ratio_5m": 2.2,
            "ret_5m_pct": 0.4, "ret_15m_pct": 1.1, "above_ema20": True, "upper_wick_ratio": 0.1,
            "bar_ts": 1_700_000_000_000}


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    for d in (lmc._PULSE_SEEN, lmc._SEEDS, lmc._FIRED, fi._LAST_STAGE, fi._LAST_AUTO_OPEN_AT):
        d.clear()
    lmc.STATS.update({"attempted": 0, "opened": 0, "blocked": {}, "last": None})
    for k in ("LARGE_MOVE_CONFLUENCE_ENABLED", "LARGE_MOVE_CONFLUENCE_MAX_CHASE_PCT", "FUTURES_IGNITION_AUTO_PAPER_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(auto_paper, "_atr_pct_15m_cached", lambda s, p: 1.2)
    monkeypatch.setattr(fi, "_is_try_market", lambda s: True)
    yield


@pytest.fixture
def opener(monkeypatch):
    mock = AsyncMock(return_value={"status": "opened", "trade_id": 1})
    monkeypatch.setattr(auto_paper, "try_open_from_notification", mock)
    return mock


def _dispatch(rows):
    return asyncio.run(lmc.dispatch(rows, fi._build_auto_paper_envelope))


def test_three_way_confluence_opens_with_own_source(opener):
    lmc.note_pulse(["SOL_TRY"])
    lmc.note_seed("SOLTRY", 1_700_000_000_000, 100.0)
    opened = _dispatch([_row()])
    assert opened == {"SOLTRY"}
    notif = opener.call_args.args[0]
    assert notif["source"] == "large_move_confluence"
    assert notif["notification_key"].startswith("lmc:SOLTRY:BUILDING:")
    assert notif["scan_evidence"]["confluence"]["rise_from_base_pct"] == pytest.approx(4.0)
    # Aynı tohum için ikinci giriş yok.
    assert _dispatch([_row()]) == set()
    assert opener.await_count == 1


@pytest.mark.parametrize("pulse,seed,stage", [(False, True, "BUILDING"), (True, False, "BUILDING"), (True, True, "WATCH")])
def test_missing_leg_does_not_open(opener, pulse, seed, stage):
    if pulse:
        lmc.note_pulse(["SOLTRY"])
    if seed:
        lmc.note_seed("SOLTRY", 1, 100.0)
    assert _dispatch([_row(stage=stage)]) == set()
    opener.assert_not_awaited()


def test_chase_cap_blocks_entries_far_above_base(opener):
    lmc.note_pulse(["SOLTRY"])
    lmc.note_seed("SOLTRY", 1, 90.0)  # 104 / 90 → +%15,6
    assert _dispatch([_row()]) == set()
    opener.assert_not_awaited()
    assert lmc.STATS["blocked"]["chase_cap"] == 1


def test_stale_pulse_expires(opener):
    lmc.note_pulse(["SOLTRY"], now=time.time() - 3600)
    lmc.note_seed("SOLTRY", 1, 100.0)
    assert _dispatch([_row()]) == set()


def test_flag_off(opener, monkeypatch):
    monkeypatch.setenv("LARGE_MOVE_CONFLUENCE_ENABLED", "0")
    lmc.note_pulse(["SOLTRY"])
    lmc.note_seed("SOLTRY", 1, 100.0)
    assert _dispatch([_row()]) == set()


def test_futures_dispatch_skips_symbol_opened_by_confluence(opener):
    lmc.note_pulse(["SOLTRY"])
    lmc.note_seed("SOLTRY", 1, 100.0)
    asyncio.run(fi._dispatch_auto_paper([_row()]))
    assert opener.await_count == 1
    assert opener.call_args.args[0]["source"] == "large_move_confluence"


def test_entry_source_of_confluence_key():
    assert auto_paper._entry_source_of("lmc:SOLTRY:IGNITION:1") == ("large_move_confluence", "IGNITION")
    assert "large_move_confluence" in auto_paper._SUPER_SCAN_ONLY_ALLOWED_SOURCES
