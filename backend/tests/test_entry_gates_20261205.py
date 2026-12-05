"""2026-12-05: süper tarama fail-closed trend verisi, rejim kapısı, RR, günlük momentum kapıları."""
import asyncio
from unittest.mock import AsyncMock, patch

from app import super_scan_notify
from app.config import config
from app.routers import auto_paper, monitoring


def _run(items, monkeypatch, regime=None):
    opened = []

    async def fake_scan(limit=50, **kw):
        return {"items": items}

    async def fake_open(notif):
        opened.append(notif["symbol"])
        return {"status": "opened"}

    monkeypatch.setattr("app.regime_gate.regime_block_reason", lambda s=None, macro=None: regime)
    with patch.object(monitoring, "super_scan_for_paper", fake_scan), \
         patch.object(monitoring, "get_cached_radar_candidate", lambda s: None), \
         patch.object(auto_paper, "try_open_from_notification", fake_open), \
         patch.object(auto_paper, "get_auto_paper_settings",
                      AsyncMock(return_value={"enabled": True, "min_score": 50})), \
         patch.object(super_scan_notify, "_recently_pushed", AsyncMock(return_value=False)), \
         patch.object(super_scan_notify, "_mark_pushed", AsyncMock()):
        asyncio.run(super_scan_notify.run_once())
    return opened


def _item(**kw):
    d = {"symbol": "AAA_TRY", "super_score": 90.0, "score": 85.0, "price": 10.0, "target_pct": 3.0,
         "horizon_minutes": 15, "sources": ["velocity"], "ret3_pct": 0.5, "ret_8h_pct": 1.0}
    d.update(kw)
    return d


def test_missing_trend_data_rejected(monkeypatch):
    monkeypatch.delenv("SUPER_SCAN_REQUIRE_TREND_DATA", raising=False)
    assert _run([_item(ret_8h_pct=None)], monkeypatch) == []
    assert _run([_item(ret3_pct=None)], monkeypatch) == []


def test_trend_data_present_passes_and_flag_off(monkeypatch):
    monkeypatch.delenv("SUPER_SCAN_REQUIRE_TREND_DATA", raising=False)
    assert _run([_item()], monkeypatch) == ["AAA_TRY"]
    monkeypatch.setenv("SUPER_SCAN_REQUIRE_TREND_DATA", "0")
    assert _run([_item(ret3_pct=None, ret_8h_pct=None)], monkeypatch) == ["AAA_TRY"]


def test_regime_block_stops_entry(monkeypatch):
    monkeypatch.delenv("SUPER_SCAN_REQUIRE_TREND_DATA", raising=False)
    assert _run([_item()], monkeypatch, regime="REGIME_BTC_PANIC") == []


def test_rr_uses_capped_stop_and_cost(monkeypatch):
    monkeypatch.delenv("MONITORING_RR_REALISTIC", raising=False)
    monkeypatch.setattr(config, "MONITORING_RR_SL_PCT", 5.0, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_SL_MAX_PCT", 2.0, raising=False)
    cost = config.effective_commission_pct() * 200.0
    assert abs(monitoring._rr_ratio(2.0) - (2.0 - cost) / (2.0 + cost)) < 1e-9
    monkeypatch.setenv("MONITORING_RR_REALISTIC", "0")
    assert abs(monitoring._rr_ratio(2.0) - 0.4) < 1e-9


def test_momentum_blocks_squeeze_and_regime(monkeypatch):
    monkeypatch.setattr(monitoring, "_ticker_price", lambda s: 10.0)
    c = {"symbol": "XTRY", "strategy": "short_squeeze", "price": 10.0}
    assert asyncio.run(monitoring._momentum_process_symbol("XTRY", c, {}, 0.0)) is None
    monkeypatch.setattr("app.regime_gate.regime_block_reason", lambda s=None, macro=None: "REGIME_BTC_PANIC")
    c2 = {"symbol": "YTRY", "strategy": "daily_momentum", "price": 10.0}
    assert asyncio.run(monitoring._momentum_process_symbol("YTRY", c2, {}, 0.0)) is None
