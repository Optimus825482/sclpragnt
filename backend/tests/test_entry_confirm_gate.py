"""1 dk teyit enforce (2026-12-06): erteleme, teyitte yeniden deneme, teyitsiz engel."""

import asyncio

from app.routers import auto_paper


def _run(coro):
    return asyncio.run(coro)


def test_confirm_passes_and_reopens(monkeypatch):
    monkeypatch.setenv("ENTRY_CONFIRM_WAIT_SEC", "5")
    calls = []

    async def fake_sleep(_):
        return None

    async def fake_price(symbol):
        return 1.05

    async def fake_try_open(notification):
        calls.append(notification)
        return {"status": "opened", "trade_id": 1}

    async def fake_set_decision(*a):
        return None

    monkeypatch.setattr(auto_paper.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(auto_paper, "_maker_fresh_last_price", fake_price)
    monkeypatch.setattr(auto_paper, "try_open_from_notification", fake_try_open)
    monkeypatch.setattr(auto_paper.entry_shadow, "set_decision", fake_set_decision)

    async def go():
        res = auto_paper._schedule_entry_confirm("XTRY", {"symbol": "XTRY", "score": 90}, 1.0)
        assert res["status"] == "pending_confirm"
        assert auto_paper._confirm_pending_gate("XTRY", {"symbol": "XTRY"})["reason"] == "confirm_pending"
        assert auto_paper._confirm_pending_gate("XTRY", {"_entry_confirmed": True}) is None
        await auto_paper._PENDING_CONFIRM["XTRY"]["task"]

    _run(go())
    assert calls and calls[0]["_entry_confirmed"] is True and calls[0]["_confirm_signal_price"] == 1.0
    assert "XTRY" not in auto_paper._PENDING_CONFIRM


def test_confirm_fails_below_signal(monkeypatch):
    calls = []
    decisions = []

    async def fake_sleep(_):
        return None

    async def fake_price(symbol):
        return 0.99

    async def fake_try_open(notification):
        calls.append(notification)

    async def fake_set_decision(sym, price, label):
        decisions.append(label)

    monkeypatch.setattr(auto_paper.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(auto_paper, "_maker_fresh_last_price", fake_price)
    monkeypatch.setattr(auto_paper, "try_open_from_notification", fake_try_open)
    monkeypatch.setattr(auto_paper.entry_shadow, "set_decision", fake_set_decision)

    async def go():
        auto_paper._schedule_entry_confirm("YTRY", {"symbol": "YTRY"}, 1.0)
        return await auto_paper._PENDING_CONFIRM["YTRY"]["task"]

    res = _run(go())
    assert res["status"] == "blocked" and res["reason"] == "entry_unconfirmed"
    assert calls == [] and decisions == ["blocked:entry_unconfirmed"]
    assert "YTRY" not in auto_paper._PENDING_CONFIRM
