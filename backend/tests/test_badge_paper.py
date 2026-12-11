"""Rozet (snapshot_rise) paper işlemlerinin çıkış kuralları — masaüstü main.rs V3.6 ile aynı."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.routers import auto_paper as ap

T = {"id": 7, "symbol": "ATRY", "entry_price": 100.0, "stop_loss": 98.0, "take_profit": 103.0, "peak_price": 100.0,
     "entry_time": 0.0, "quantity": 10.0, "entry_commission_pct": 0.0015, "exit_profile": ap.BADGE_EXIT_PROFILE,
     "notification_key": "sr:ATRY:V4.2.TEMIZ:1", "status": "open"}


def test_only_new_badge_trades_are_managed():
    assert ap._badge_managed(T)
    assert not ap._badge_managed({**T, "exit_profile": None})  # eski rozet işlemi eski kurallarla sürer
    assert not ap._badge_managed({"notification_key": "tt:ATRY:1", "exit_profile": "ma_buy_h4"})


def test_stop_ratchets_to_breakeven_then_trailing():
    assert ap.badge_stop(100.0, 98.0, 101.49) == (98.0, False, False)
    assert ap.badge_stop(100.0, 98.0, 101.5) == (pytest.approx(100.5), True, False)
    sl, be, trail = ap.badge_stop(100.0, 98.0, 104.0)
    assert sl == pytest.approx(104.0 * 0.9915) and be and trail


def test_exit_order_tp_then_stop_then_timeout():
    assert ap.badge_exit_decision(T, 103.2, 10.0) == ("take_profit", 103.2)
    reason, fill = ap.badge_exit_decision(T, 97.0, 10.0)
    assert reason == "stop_loss" and fill == pytest.approx(98.0 * 0.9992)  # tek tick boşluğu sınırlı
    assert ap.badge_exit_decision(T, 98.01, 10.0) is None
    assert ap.badge_exit_decision(T, 100.2, 3599.0) is None
    assert ap.badge_exit_decision(T, 100.2, 3600.0) == ("max_duration", 100.2)
    assert ap.badge_exit_decision(T, 103.2, 9999.0)[0] == "take_profit"  # süre dolsa da önce TP/SL


def test_stop_label_follows_net_pnl():
    reason, fill = ap.badge_exit_decision({**T, "peak_price": 101.6}, 99.0, 10.0)
    assert reason == "breakeven_stop" and fill == pytest.approx(100.5 * 0.9992)
    reason, fill = ap.badge_exit_decision({**T, "take_profit": 110.0, "peak_price": 104.0}, 103.0, 10.0)
    assert reason == "trailing_stop" and fill == pytest.approx(104.0 * 0.9915 * 0.9992)


def test_close_uses_vip1_fees_without_slippage():
    tp = ap._final_close_totals(T, 103.0, "take_profit")
    assert tp["fill_price"] == 103.0 and tp["exit_commission_pct"] == 0.0009
    assert tp["pnl"] == pytest.approx(30.0 - 100.0 * 10 * 0.0015 - 103.0 * 10 * 0.0009)
    sl = ap._final_close_totals(T, 98.0, "stop_loss")
    assert sl["fill_price"] == 98.0 and sl["exit_commission_pct"] == 0.0015
    assert sl["pnl"] == pytest.approx(-20.0 - 100.0 * 10 * 0.0015 - 98.0 * 10 * 0.0015)


def test_price_exit_closes_and_updates_peak(monkeypatch):
    close = AsyncMock()
    monkeypatch.setattr(ap, "_close_trade", close)
    monkeypatch.setattr(ap.database, "update_auto_paper_peak", AsyncMock(return_value=True))
    monkeypatch.setattr(ap.database, "update_auto_paper_breakeven", AsyncMock(return_value=True))
    asyncio.run(ap._badge_price_exit(T, "ATRY", 7, 10.0, 101.0))
    close.assert_not_awaited()
    ap.database.update_auto_paper_peak.assert_awaited_with(7, 101.0)
    asyncio.run(ap._badge_price_exit(T, "ATRY", 7, 10.0, 103.5))
    assert close.await_args.args == (7, "ATRY", 103.5, 10.0, "take_profit")
