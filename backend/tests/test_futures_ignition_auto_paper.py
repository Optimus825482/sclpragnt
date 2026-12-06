"""Vadeli Ateşleme → otonom PAPER girişi (2026-12-06, kullanıcı).

KIVILCIM (BUILDING) ve ATEŞLEME (IGNITION) aşamasına YENİ geçen TRY sembolleri
`auto_paper.try_open_from_notification`'a source="futures_ignition" zarfıyla
verilir; WATCH, bayrak kapalı, cooldown ve TRY pazarı olmayan semboller açmaz.
"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app import futures_ignition as fi
from app.config import config
from app.routers import auto_paper


def _row(symbol="SOLTRY", stage="BUILDING", bsr=1.7):
    return {
        "symbol": symbol,
        "usdt_symbol": symbol[:-3] + "USDT" if symbol.endswith("TRY") else symbol,
        "stage": stage,
        "price_try": 100.0,
        "bsr_now": bsr,
        "bsr_prev": 1.5,
        "global_tbr_pct": 61.0,
        "vol_ratio_5m": 2.2,
        "ret_5m_pct": 0.4,
        "ret_15m_pct": 1.1,
        "above_ema20": True,
        "upper_wick_ratio": 0.1,
        "bar_ts": 1_700_000_000_000,
    }


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    fi._LAST_STAGE.clear()
    fi._LAST_AUTO_OPEN_AT.clear()
    monkeypatch.delenv("FUTURES_IGNITION_AUTO_PAPER_ENABLED", raising=False)
    monkeypatch.delenv("FUTURES_IGNITION_AUTO_PAPER_STAGES", raising=False)
    monkeypatch.delenv("FUTURES_IGNITION_AUTO_PAPER_COOLDOWN_MIN", raising=False)
    # ATR okuması bellekteki mumlara gider; testte sabitle.
    monkeypatch.setattr(auto_paper, "_atr_pct_15m_cached", lambda s, p: 1.2)
    yield
    fi._LAST_STAGE.clear()
    fi._LAST_AUTO_OPEN_AT.clear()


@pytest.fixture
def opener(monkeypatch):
    mock = AsyncMock(return_value={"status": "opened", "trade_id": 1})
    monkeypatch.setattr(auto_paper, "try_open_from_notification", mock)
    return mock


def _run(rows):
    return asyncio.run(fi._dispatch_auto_paper(rows))


def test_stage_labels_match_ui():
    assert fi.STAGE_LABELS["IGNITION"] == "ATEŞLEME"
    assert fi.STAGE_LABELS["BUILDING"] == "KIVILCIM"
    assert fi.auto_paper_stages() == {"IGNITION", "BUILDING"}


def test_transition_triggers_exactly_one_open(opener):
    out = _run([_row(stage="BUILDING")])
    assert out["opened"] == 1
    assert opener.await_count == 1
    notif = opener.await_args.args[0]
    assert notif["source"] == "futures_ignition"
    assert notif["stage"] == "BUILDING"
    assert notif["mode"] == "futures_ignition"
    assert notif["symbol"] == "SOLTRY"
    assert notif["price"] == 100.0
    assert notif["atr_pct"] == 1.2
    assert notif["target_pct"] == 2.0
    assert notif["notification_key"].startswith("fi:SOLTRY:BUILDING:")
    assert notif["scan_evidence"]["stage_label"] == "KIVILCIM"
    assert notif["score"] >= 72.0


def test_same_stage_repeated_does_not_reopen(opener):
    _run([_row(stage="IGNITION")])
    _run([_row(stage="IGNITION")])
    assert opener.await_count == 1


def test_cooldown_blocks_reentry_after_open(opener):
    _run([_row(stage="BUILDING")])
    _run([])  # aşamadan düştü
    out = _run([_row(stage="BUILDING")])  # yeniden geçiş ama cooldown içinde
    assert opener.await_count == 1
    assert out["skipped"].get("cooldown") == 1


def test_watch_does_not_open(opener):
    _run([_row(stage="WATCH")])
    assert opener.await_count == 0


def test_flag_off_does_not_open(opener, monkeypatch):
    monkeypatch.setenv("FUTURES_IGNITION_AUTO_PAPER_ENABLED", "0")
    _run([_row(stage="IGNITION")])
    assert opener.await_count == 0


def test_non_try_symbol_skipped(opener):
    out = _run([_row(symbol="SOLUSDT", stage="IGNITION"), _row(symbol="USDTTRY", stage="BUILDING")])
    assert opener.await_count == 0
    assert out["skipped"].get("no_try_market") == 2


def test_auto_paper_accepts_futures_ignition_under_super_scan_only(monkeypatch):
    monkeypatch.setattr(config, "SUPER_SCAN_ONLY", True, raising=False)
    monkeypatch.setattr(
        auto_paper,
        "get_auto_paper_settings",
        AsyncMock(return_value={"enabled": True, "min_score": 50, "allowed_modes": ["trend_devam"]}),
    )
    notif = fi._build_auto_paper_envelope(_row(stage="IGNITION"))
    _s, block, sym, _rule = asyncio.run(auto_paper._entry_context(notif))
    assert block is None and sym == "SOLTRY"

    _s, block, _sym, _rule = asyncio.run(
        auto_paper._entry_context({"symbol": "SOLTRY", "source": "velocity", "score": 95, "mode": "trend_devam"})
    )
    assert block is not None and block["reason"] == "not_super_scan"


def test_auto_paper_still_applies_atr_too_high_to_futures_ignition(monkeypatch):
    monkeypatch.setattr(config, "SUPER_SCAN_ONLY", True, raising=False)
    monkeypatch.setattr(
        auto_paper,
        "get_auto_paper_settings",
        AsyncMock(return_value={"enabled": True, "min_score": 50, "max_atr_pct": 3.0}),
    )
    notif = fi._build_auto_paper_envelope(_row(stage="IGNITION"))
    notif["atr_pct"] = 4.5
    _s, block, _sym, _rule = asyncio.run(auto_paper._entry_context(notif))
    assert block is not None and block["reason"] == "atr_too_high"


def test_entry_source_of_key():
    assert auto_paper._entry_source_of("fi:SOLTRY:IGNITION:123") == ("futures_ignition", "IGNITION")
    assert auto_paper._entry_source_of("super:SOLTRY:1") == ("super_scan", None)
    assert auto_paper._entry_source_of(None) == (None, None)
