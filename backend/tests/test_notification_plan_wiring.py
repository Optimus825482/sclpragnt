import asyncio
from unittest.mock import AsyncMock, patch

from app import notification_plan

PLAN = {"symbol": "XTRY", "bucket": "radar", "entry_ref_price": 1.0, "max_amount_try": 12345.0,
        "max_amount_binding": "slip", "target_net_pct": 3.0, "target_gross_pct": 3.5,
        "target_price": 1.035, "stop_pct": 2.0, "stop_price": 0.98, "eta_minutes": 20,
        "exit_at": None, "grace_minutes": None, "hit_rate": 0.6, "sample_n": 30,
        "profile_exit": False, "warnings": [], "created_at": 1000.0}
PLAN2 = {**PLAN, "max_amount_try": 99999.0}


def _run(coro):
    return asyncio.run(coro)


def _notif(**kw):
    return {"symbol": "XTRY", "message": "m", "price": 1.0, "target_pct": 3.0, **kw}


def test_attach_plan_appends_text_and_freezes():
    store = AsyncMock(return_value=PLAN)
    with patch.object(notification_plan, "build_plan", AsyncMock(return_value=PLAN)), \
            patch("app.database.save_trade_plan", store):
        n = _run(notification_plan.attach_plan(_notif(notification_key="k1"), "radar"))
    assert n["trade_plan"] == PLAN and "Maks:" in n["message"] and n["plan_key"] == "k1"
    assert store.await_args.args[0] == "k1"


def test_second_attach_keeps_first_plan():
    store = AsyncMock(return_value=PLAN)  # DB ilk planı döndürür
    with patch.object(notification_plan, "build_plan", AsyncMock(return_value=PLAN2)), \
            patch("app.database.save_trade_plan", store):
        n = _run(notification_plan.attach_plan(_notif(notification_key="k1"), "radar"))
    assert n["trade_plan"] == PLAN


def test_attach_plan_none_keeps_message():
    with patch.object(notification_plan, "build_plan", AsyncMock(return_value=None)):
        n = _run(notification_plan.attach_plan(_notif(notification_key="k2"), "radar"))
    assert n["message"] == "m" and n["trade_plan"] is None and n["plan_key"] == "k2"


def test_key_falls_back_to_tag_detected_at():
    with patch.object(notification_plan, "build_plan", AsyncMock(return_value=None)):
        n = _run(notification_plan.attach_plan(
            _notif(tag="monitoring-XTRY", detected_at=1234.9), "radar"))
    assert n["plan_key"] == "monitoring-XTRY-1234"


def test_db_failure_still_returns_plan():
    with patch.object(notification_plan, "build_plan", AsyncMock(return_value=PLAN)), \
            patch("app.database.save_trade_plan", AsyncMock(side_effect=RuntimeError("db"))):
        n = _run(notification_plan.attach_plan(_notif(notification_key="k3"), "radar"))
    assert n["trade_plan"] == PLAN and "Maks:" in n["message"]


def test_profile_passed_to_build_plan():
    bp = AsyncMock(return_value=None)
    prof = {"stop_loss_pct": 3, "max_hold_minutes": 240}
    with patch.object(notification_plan, "build_plan", bp):
        _run(notification_plan.attach_plan(_notif(notification_key="k4"), "ma_buy:4h", profile=prof))
    assert bp.await_args.kwargs["profile"] == prof
    assert bp.await_args.args[2] == 1.0 and bp.await_args.args[3] == 3.0


def test_trade_plan_endpoint():
    from fastapi import HTTPException
    from app.routers import monitoring
    with patch("app.database.get_trade_plan", AsyncMock(return_value=PLAN)):
        assert _run(monitoring.get_trade_plan(key="k1")) == {"plan": PLAN}
    with patch("app.database.get_trade_plan", AsyncMock(return_value=None)):
        try:
            _run(monitoring.get_trade_plan(key="zz"))
            assert False
        except HTTPException as e:
            assert e.status_code == 404


def test_send_push_payload_has_plan_key():
    from app.routers import monitoring
    dwp = AsyncMock(return_value={"ok": True})
    notif = {"symbol": "XTRY", "message": "m", "title": "t", "url": "/u", "tag": "tg", "plan_key": "k9"}
    with patch.object(monitoring, "deliver_web_push", dwp):
        _run(monitoring._send_push(notif))
    assert dwp.await_args.kwargs["extra"]["plan_key"] == "k9"


def test_save_timeout_keeps_plan():
    async def slow(*a, **k):
        await asyncio.sleep(5)
    with patch.object(notification_plan, "SAVE_TIMEOUT_SEC", 0.05), \
            patch.object(notification_plan, "build_plan", AsyncMock(return_value=PLAN)), \
            patch("app.database.save_trade_plan", slow):
        n = _run(notification_plan.attach_plan(_notif(notification_key="k5"), "radar"))
    assert n["trade_plan"] == PLAN and "Maks:" in n["message"]
