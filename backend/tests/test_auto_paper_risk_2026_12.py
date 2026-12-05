"""2026-12-05 risk denetimi — otonom paper defteri (routers/auto_paper.py).

1. ATR'ye ölçekli stop tavanı (`AUTO_PAPER_SL_ATR_CAP_MULT`, `AUTO_PAPER_SL_HARD_MAX_PCT`)
2. Yüksek oynaklık giriş filtresi (`AUTO_PAPER_MAX_ATR_PCT`, neden `atr_too_high`)
3. Risk bazlı boyut (`AUTO_PAPER_RISK_SIZING_ENABLED`, `AUTO_PAPER_RISK_PER_TRADE_PCT`)
4. Kademeli kâr al / TP1 (`AUTO_PAPER_PARTIAL_TP_*`)
5. Çıkış kilidi DB ayarını sessizce EZMEZ (`AUTO_PAPER_EXIT_LOCK_ENABLED/STRICT`)
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from unittest.mock import AsyncMock, patch

import pytest

from app import paper_ledger
from app.config import config
from app.routers import auto_paper as ap


def _run(coro):
    return asyncio.run(coro)


# ── 1. ATR'ye ölçekli stop tavanı ──────────────────────────────────────────


def test_sl_cap_scales_with_atr_and_respects_hard_max():
    with (
        patch.object(config, "AUTO_PAPER_SL_MAX_PCT", 2.0),
        patch.object(config, "AUTO_PAPER_SL_ATR_CAP_MULT", 1.5),
        patch.object(config, "AUTO_PAPER_SL_HARD_MAX_PCT", 4.0),
    ):
        assert ap._sl_cap_frac(None) == pytest.approx(0.02)  # ATR yok → eski sabit tavan
        assert ap._sl_cap_frac(1.0) == pytest.approx(0.02)  # 1,5 < 2 → taban
        assert ap._sl_cap_frac(2.0) == pytest.approx(0.03)  # 1,5 × 2
        assert ap._sl_cap_frac(9.0) == pytest.approx(0.04)  # sert tavan
        assert ap._clamp_sl_pct(0.05, atr15_pct=2.0) == pytest.approx(0.03)
        assert ap._clamp_sl_pct(0.05) == pytest.approx(0.02)
        assert ap._clamp_sl_pct(0.05, plan_locked=True, atr15_pct=2.0) == pytest.approx(0.05)


def test_sl_cap_can_be_disabled():
    with patch.object(config, "AUTO_PAPER_SL_MAX_PCT", 2.0), patch.object(config, "AUTO_PAPER_SL_ATR_CAP_MULT", 0.0):
        assert ap._sl_cap_frac(4.0) == pytest.approx(0.02)
    with patch.object(config, "AUTO_PAPER_SL_MAX_PCT", 0.0):
        assert ap._sl_cap_frac(4.0) == 0.0
        assert ap._clamp_sl_pct(0.05, atr15_pct=4.0) == pytest.approx(0.05)


def _plan_settings(**kw):
    s = {
        "stop_loss_pct": 2.5,
        "default_target_pct": 12.0,
        "max_target_pct": 12.0,
        "max_sl_tp_ratio": 0.40,
        "volatility_sl_enabled": False,
        "min_order_try": 50.0,
    }
    s.update(kw)
    return s


def _exit_plan(atr_pct, order_value=1000.0, balance=None, settings=None, price=100.0):
    notif = {"symbol": "CKBTRY", "source": "super_scan", "atr_pct": atr_pct, "price": price, "target_pct": 12.0}
    with (
        patch.object(ap, "_exit_apply_ppo", lambda sym, sl, tp, ov, apply, atr_pct=None: (tp, None, ov)),
        patch.object(ap, "_exit_apply_volume_breakout", lambda sym, px, tp: tp),
        patch.object(ap, "_atr_pct_15m_cached", lambda sym, px: None),
    ):
        plan, block = _run(
            ap._calc_exit_plan("CKBTRY", notif, price, settings or _plan_settings(), order_value, balance=balance)
        )
    assert block is None
    stop_frac = 1 - plan["stop_loss_price"] / plan["fill_entry"]
    return plan, stop_frac


def test_exit_plan_stop_not_crushed_to_fixed_cap_on_volatile_coin():
    """ATR15 %2,4: eski sabit tavan stopu %2,0'a kırpıyordu; yeni tavan %3,6 → %2,5 korunur."""
    with patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", False):
        with patch.object(config, "AUTO_PAPER_SL_ATR_CAP_MULT", 0.0):
            _plan, old_stop = _exit_plan(2.4)
        _plan, new_stop = _exit_plan(2.4)
    assert old_stop == pytest.approx(0.02, abs=1e-9)
    assert new_stop == pytest.approx(0.025, abs=1e-9)


def test_exit_plan_widens_to_atr_noise_floor_within_cap():
    """ATR15 %2,9 → gürültü tabanı 0,75×2,9=%2,175 > ayar stopu %2,0; tavan %4,35→%4 içinde."""
    with patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", False):
        _plan, stop = _exit_plan(2.9, settings=_plan_settings(stop_loss_pct=2.0))
    assert stop == pytest.approx(0.02175, abs=1e-9)


def test_exit_plan_low_atr_unchanged():
    """Düşük oynaklıkta (ATR15 %1) davranış eskisiyle aynı: tavan %2."""
    with patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", False):
        _plan, stop = _exit_plan(1.0)
    assert stop == pytest.approx(0.02, abs=1e-9)


# ── 2. Yüksek oynaklık giriş filtresi ──────────────────────────────────────


def _gate(monkeypatch, atr_pct, max_atr=3.0, source="velocity"):
    async def _settings():
        s = await ap.get_default_settings()
        s["min_score"] = 0.0
        s["allowed_modes"] = []
        s["max_atr_pct"] = max_atr
        return s

    monkeypatch.setattr(ap, "get_auto_paper_settings", _settings)
    monkeypatch.setattr(config, "SUPER_SCAN_ONLY", False, raising=False)
    notif = {"symbol": "CKBTRY", "score": 90.0, "mode": "trend_devam", "source": source, "atr_pct": atr_pct}
    _s, block, _sym, _rule = _run(ap._entry_context(notif))
    return block


def test_default_max_atr_is_three():
    assert config.AUTO_PAPER_MAX_ATR_PCT == 3.0
    assert _run(ap.get_default_settings())["max_atr_pct"] == 3.0


def test_high_atr_entry_blocked_with_reason(monkeypatch):
    block = _gate(monkeypatch, 4.5)
    assert block is not None and block["reason"] == "atr_too_high"
    assert block["atr_pct"] == 4.5 and block["max_atr_pct"] == 3.0
    assert '"atr_too_high": f"Volatilite çok yüksek' in inspect.getsource(ap)  # panelde okunur neden metni


def test_atr_within_limit_passes(monkeypatch):
    assert _gate(monkeypatch, 2.5) is None


def test_max_atr_disabled_or_unknown_passes(monkeypatch):
    assert _gate(monkeypatch, 9.0, max_atr=0.0) is None
    assert _gate(monkeypatch, None) is None  # fail-open


# ── 3. Risk bazlı boyut ────────────────────────────────────────────────────


def test_risk_sized_order_value_formula():
    with (
        patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", True),
        patch.object(config, "AUTO_PAPER_RISK_PER_TRADE_PCT", 0.5),
    ):
        # 10.000 × %0,5 / %2,5 = 2.000 → mevcut 3.000 küçülür
        assert ap._risk_sized_order_value(3000.0, 10000.0, 0.025, 50.0) == pytest.approx(2000.0)
        # yalnız KÜÇÜLTÜR
        assert ap._risk_sized_order_value(1000.0, 10000.0, 0.025, 50.0) == pytest.approx(1000.0)
        # min emir korunur: 200 × %0,5 / %2,5 = 40 < 50 → 50
        assert ap._risk_sized_order_value(100.0, 200.0, 0.025, 50.0) == pytest.approx(50.0)
        # bakiye/stop bilinmiyorsa dokunulmaz
        assert ap._risk_sized_order_value(1000.0, None, 0.025, 50.0) == pytest.approx(1000.0)
    with patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", False):
        assert ap._risk_sized_order_value(3000.0, 10000.0, 0.025, 50.0) == pytest.approx(3000.0)


def test_exit_plan_applies_risk_sizing_after_stop():
    with (
        patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", True),
        patch.object(config, "AUTO_PAPER_RISK_PER_TRADE_PCT", 0.5),
    ):
        plan, stop = _exit_plan(2.4, order_value=2000.0, balance=10000.0)
    # stop %2,5 → 10.000 × %0,5 / %2,5 = 2.000 → değişmez; ATR yüksekken daha geniş stop → daha küçük
    assert stop == pytest.approx(0.025, abs=1e-9)
    assert plan["order_value"] == pytest.approx(2000.0)
    with (
        patch.object(config, "AUTO_PAPER_RISK_SIZING_ENABLED", True),
        patch.object(config, "AUTO_PAPER_RISK_PER_TRADE_PCT", 0.25),
    ):
        plan, _stop = _exit_plan(2.4, order_value=2000.0, balance=10000.0)
    assert plan["order_value"] == pytest.approx(1000.0)
    # Kayıp stopta ≈ bakiye × %0,25 (= 25 TL) — komisyon hariç
    assert plan["net_order_value"] * 0.025 == pytest.approx(25.0, rel=0.01)


def test_sizing_order_stop_before_size():
    src = inspect.getsource(ap._calc_exit_plan)
    assert -1 < src.find("_clamp_sl_pct(") < src.find("_risk_sized_order_value(")
    assert "balance=balance" in inspect.getsource(ap._open_new_trade)


# ── 4. Kademeli kâr al (TP1) ───────────────────────────────────────────────


def _trade(target_pct=12.0, entry=100.0, be=None):
    return {
        "id": 7,
        "symbol": "CKBTRY",
        "entry_price": entry,
        "notification_target_pct": target_pct,
        "take_profit": 0.0,
        "breakeven_stop": be,
        "breakeven_activated": be is not None,
    }


def _tp1(entry=100.0, pct=3.0):
    return entry * (1 + pct / 100 + paper_ledger.round_trip_markup(exit_kind="take_profit"))


def test_partial_tp1_capped_to_reachable_level():
    assert ap._partial_tp1_price(_trade(12.0), {}, 3.0) == pytest.approx(_tp1(pct=3.0))
    assert ap._partial_tp1_price(_trade(1.5), {}, 3.0) == pytest.approx(_tp1(pct=1.5))


def test_partial_tp_full_close_when_fraction_one():
    close = AsyncMock()
    settings = {"partial_tp_enabled": True, "partial_tp_fraction": 1.0, "partial_tp_max_pct": 3.0}
    with patch.object(ap, "_close_trade", close):
        closed = _run(ap._apply_partial_tp(_trade(), "CKBTRY", 7, 0.0, _tp1() + 0.1, settings, False))
    assert closed is True
    args = close.await_args.args
    assert args[4] == "take_profit"
    assert args[2] == pytest.approx(_tp1())  # dolum TP1 tetiğinden (gap'te iyimser değil)


def test_partial_tp_fraction_locks_profit_stop():
    upd = AsyncMock(return_value=True)
    close = AsyncMock()
    settings = {
        "partial_tp_enabled": True,
        "partial_tp_fraction": 0.5,
        "partial_tp_max_pct": 3.0,
        "breakeven_buffer_pct": 0.1,
    }
    trade = _trade()
    with patch.object(ap.database, "update_auto_paper_breakeven", upd), patch.object(ap, "_close_trade", close):
        closed = _run(ap._apply_partial_tp(trade, "CKBTRY", 7, 0.0, _tp1() + 0.01, settings, False))
    assert closed is False
    close.assert_not_awaited()
    stop = upd.await_args.args[2]
    net_floor = 100.0 * (
        1 + paper_ledger.round_trip_markup(paper_ledger.commission_pct(), paper_ledger.slippage_pct()) + 0.001
    )
    assert stop >= net_floor  # en az başabaş + maliyet
    assert stop == pytest.approx(net_floor + 100.0 * 0.5 * 0.03)  # yarım TP1'in asgari kârı
    assert stop < _tp1()
    assert trade["breakeven_stop"] == pytest.approx(stop)


def test_partial_tp_noop_below_tp1_or_disabled_or_profile():
    upd = AsyncMock(return_value=True)
    close = AsyncMock()
    on = {"partial_tp_enabled": True, "partial_tp_fraction": 1.0, "partial_tp_max_pct": 3.0}
    with patch.object(ap.database, "update_auto_paper_breakeven", upd), patch.object(ap, "_close_trade", close):
        assert _run(ap._apply_partial_tp(_trade(), "X", 7, 0.0, _tp1() - 0.5, on, False)) is False
        assert (
            _run(ap._apply_partial_tp(_trade(), "X", 7, 0.0, _tp1() + 1, {**on, "partial_tp_enabled": False}, False))
            is False
        )
        assert _run(ap._apply_partial_tp(_trade(), "X", 7, 0.0, _tp1() + 1, on, True)) is False
    upd.assert_not_awaited()
    close.assert_not_awaited()


def test_partial_tp_wired_into_manage_step():
    src = inspect.getsource(ap._manage_trade_step)
    assert -1 < src.find("_check_tp_sl_exit(") < src.find("_apply_partial_tp(") < src.find("_apply_breakeven(")


# ── 5. Çıkış kilidi DB ayarını sessizce ezmez ─────────────────────────────


def _settings_with(saved: dict, **cfg):
    patches = [patch.object(ap.database, "get_llm_setting", AsyncMock(return_value=json.dumps(saved)))]
    patches += [patch.object(config, k, v) for k, v in cfg.items()]
    for p in patches:
        p.start()
    try:
        return _run(ap.get_auto_paper_settings())
    finally:
        for p in reversed(patches):
            p.stop()


def test_lock_is_baseline_when_db_empty():
    s = _settings_with({}, AUTO_PAPER_EXIT_LOCK_ENABLED=True, AUTO_PAPER_EXIT_LOCK_STRICT=False)
    for k, v in ap.RUNNER_12PCT_EXIT_LOCK.items():
        assert s[k] == v
    assert {"partial_tp_enabled", "partial_tp_fraction", "partial_tp_max_pct"} <= set(ap.RUNNER_12PCT_EXIT_LOCK)


def test_saved_db_setting_overrides_lock_and_logs_once(caplog):
    ap._EXIT_LOCK_OVERRIDE_LOGGED.clear()
    saved = {"stop_loss_pct": 3.0, "tp_primary_exit_enabled": True}
    with caplog.at_level(logging.INFO, logger=ap.logger.name):
        s = _settings_with(saved, AUTO_PAPER_EXIT_LOCK_ENABLED=True, AUTO_PAPER_EXIT_LOCK_STRICT=False)
        _settings_with(saved, AUTO_PAPER_EXIT_LOCK_ENABLED=True, AUTO_PAPER_EXIT_LOCK_STRICT=False)
    assert s["stop_loss_pct"] == 3.0
    assert s["tp_primary_exit_enabled"] is True
    assert s["trailing_gap_pct"] == ap.RUNNER_12PCT_EXIT_LOCK["trailing_gap_pct"]  # DB'de yok → kilit
    msgs = [r.getMessage() for r in caplog.records if "çıkış kilidi DB ayarıyla ezildi" in r.getMessage()]
    assert len(msgs) == 1 and "stop_loss_pct" in msgs[0]


def test_strict_lock_restores_old_behavior():
    s = _settings_with({"stop_loss_pct": 3.0}, AUTO_PAPER_EXIT_LOCK_ENABLED=True, AUTO_PAPER_EXIT_LOCK_STRICT=True)
    assert s["stop_loss_pct"] == ap.RUNNER_12PCT_EXIT_LOCK["stop_loss_pct"]


def test_lock_disabled_uses_defaults_and_db():
    s = _settings_with({}, AUTO_PAPER_EXIT_LOCK_ENABLED=False, AUTO_PAPER_EXIT_LOCK_STRICT=False)
    assert s["exit_profile"] != "runner_12pct"
    assert "partial_tp_enabled" in s  # varsayılanlarda da var


def test_update_endpoint_does_not_persist_lock_copies():
    """Kilit kopyası DB'ye yazılırsa kilidin (env) sonraki değişikliklerini gölgeler."""
    stored = {}

    async def _set(key, value):
        stored[key] = json.loads(value)

    async def _get(key, default=None):
        return json.dumps(stored.get(key, {}))

    with (
        patch("app.api_common.require_admin", lambda req: None),
        patch.object(ap.database, "set_llm_setting", _set),
        patch.object(ap.database, "get_llm_setting", _get),
        patch.object(ap, "log_user_action", AsyncMock()),
        patch.object(config, "AUTO_PAPER_EXIT_LOCK_ENABLED", True),
        patch.object(config, "AUTO_PAPER_EXIT_LOCK_STRICT", False),
    ):
        res = _run(ap.update_settings_endpoint({"min_score": 70}, None))
    saved = stored["auto_paper_settings"]
    assert saved["min_score"] == 70
    for k, v in ap.RUNNER_12PCT_EXIT_LOCK.items():
        assert saved.get(k, object()) != v, f"{k} kilit kopyası olarak saklandı"
    assert res["settings"]["stop_loss_pct"] == ap.RUNNER_12PCT_EXIT_LOCK["stop_loss_pct"]
