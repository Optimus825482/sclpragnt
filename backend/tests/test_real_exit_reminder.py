"""Gerçek pozisyon "çıkış zamanı geldi" hatırlatıcısı. Sahte borsa/DB/push; GERÇEK EMİR YOK, EMİR HİÇ GÖNDERİLMEZ."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app import alerting, database, real_exit_reminder as rer
from app.routers import monitoring

EXIT_AT = 1_000_000.0
FEE = 0.001


class FakeExchange:
    def __init__(self, coin_free=0.0, coin_locked=10.0, open_orders=None, price=110.0):
        self.coin_free, self.coin_locked, self.px = coin_free, coin_locked, price
        self.open_orders_ = [{"orderId": 1, "symbol": "ADA_TRY", "side": 1, "orderListId": 900, "status": 0},
                             {"orderId": 2, "symbol": "ADA_TRY", "side": 1, "orderListId": 900, "status": 0}] \
            if open_orders is None else open_orders
        self.error = None
        # Emir üreten tüm yollar: çağrılırsa test kırılır.
        self.buy = AsyncMock()
        self.sell = AsyncMock()
        self.cancel = AsyncMock()
        self.oco = AsyncMock()

    async def asset_balance(self, asset):
        if self.error:
            raise self.error
        assert asset == "ADA"
        return self.coin_free, self.coin_locked

    async def open_orders(self, symbol_u):
        if self.error:
            raise self.error
        return list(self.open_orders_)

    async def price(self, symbol_u):
        return self.px


def _row(cid="cid00001", user_id=7, grace=30, reminder=None, protection=None, exit_at=EXIT_AT):
    result = {"symbol": "ADA_TRY", "executed_qty": 10.0, "avg_price": 100.0, "plan_key": "pk1",
              "exit_at": exit_at, "grace_minutes": grace,
              "protection": protection or {"status": "placed", "order_list_id": "900", "qty": 10.0}}
    if reminder:
        result["exit_reminder"] = reminder
    return {"user_id": user_id, "client_order_id": cid, "symbol": "ADA_TRY", "result": result}


class FakeDB:
    def __init__(self, rows):
        self.rows = rows
        self.marks = []

    async def list_due(self, now):
        return [r for r in self.rows if r["result"].get("exit_at") is not None and r["result"]["exit_at"] <= now]

    async def mark(self, user_id, cid, stage):
        row = next(r for r in self.rows if r["user_id"] == user_id and r["client_order_id"] == cid)
        rem = row["result"].setdefault("exit_reminder", {})
        key = rer.STAGE_KEYS[stage]
        if rem.get(key):
            return False
        rem[key] = 1.0
        self.marks.append((user_id, cid, stage))
        return True


@pytest.fixture
def env(monkeypatch):
    ex = FakeExchange()
    db = FakeDB([_row()])
    pushes = []

    async def fake_push(message, **kw):
        pushes.append({"message": message, **kw})
        return {"ok": True}

    async def fake_exchange_for_user(user_id):
        return ex, "erkan"

    monkeypatch.setattr(database, "list_plan_order_requests_due", db.list_due)
    monkeypatch.setattr(database, "mark_exit_reminder", db.mark)
    monkeypatch.setattr(alerting, "deliver_web_push", fake_push)
    monkeypatch.setattr(rer, "_exchange_for_user", fake_exchange_for_user)
    monkeypatch.setattr(rer, "_fee_frac", lambda: FEE)
    monkeypatch.setattr(monitoring, "get_user_notification_settings",
                        AsyncMock(return_value={"enabled": True, "quiet_hours_start": None, "quiet_hours_end": None}))
    monkeypatch.setattr(monitoring, "_vapid_configured", lambda: True)
    return ex, db, pushes


def _tick(now):
    return asyncio.run(rer.reminder_tick(now))


def _net(last, entry=100.0, f=FEE):
    return (last * (1 - f) / (entry * (1 + f)) - 1) * 100


def test_stage1_push_when_open_and_due(env):
    ex, db, pushes = env
    assert _tick(EXIT_AT - 1) == 0
    assert pushes == []
    assert _tick(EXIT_AT + 5) == 1
    p = pushes[0]
    assert p["message"] == f"ADATRY çıkış zamanı geldi: şu an {_net(110.0):+.1f}% net → çık"
    assert p["url"] == "/binance-tr"
    assert p["tag"] == "exit-ADATRY-cid00001"
    assert p["usernames"] == ["erkan"]          # yalnız pozisyon sahibine
    assert db.marks == [(7, "cid00001", "stage1")]


def test_stage1_says_wait_for_stop_when_net_negative(env):
    ex, db, pushes = env
    ex.px = 99.0
    assert _tick(EXIT_AT + 5) == 1
    assert pushes[0]["message"] == f"ADATRY çıkış zamanı geldi: şu an {_net(99.0):+.1f}% net → stop'a kadar bekle"


def test_no_push_when_oco_filled(env):
    ex, db, pushes = env
    ex.open_orders_ = []                     # OCO bacakları artık açık değil (tetiklendi)
    assert _tick(EXIT_AT + 5) == 0
    assert pushes == []
    assert db.marks == [(7, "cid00001", "kapali")]
    assert _tick(EXIT_AT + 30 * 60 + 5) == 0     # kapalı: aşama 2 de gelmez
    assert pushes == []


def test_no_push_when_sold_manually(env):
    ex, db, pushes = env
    db.rows[0]["result"]["protection"] = {"status": "failed"}   # OCO yok
    ex.open_orders_ = []
    ex.coin_free, ex.coin_locked = 4.0, 0.0                      # < 10 × 0.5
    assert _tick(EXIT_AT + 5) == 0
    assert pushes == []
    assert db.marks == [(7, "cid00001", "kapali")]


def test_open_without_oco_still_reminds(env):
    ex, db, pushes = env
    db.rows[0]["result"]["protection"] = {"status": "failed"}
    ex.open_orders_ = []
    ex.coin_free, ex.coin_locked = 10.0, 0.0
    assert _tick(EXIT_AT + 5) == 1


def test_oco_without_list_id_uses_open_sell_orders(env):
    ex, db, pushes = env
    db.rows[0]["result"]["protection"] = {"status": "placed", "order_list_id": None}
    ex.open_orders_ = [{"orderId": 5, "symbol": "ADA_TRY", "side": 1, "orderListId": -1}]
    assert _tick(EXIT_AT + 5) == 1
    ex.open_orders_ = []
    assert _tick(EXIT_AT + 30 * 60 + 5) == 0
    assert db.marks[-1] == (7, "cid00001", "kapali")


def test_stage2_after_grace_says_cik(env):
    ex, db, pushes = env
    ex.px = 95.0                              # zararda bile aşama 2 "çık"
    assert _tick(EXIT_AT + 5) == 1
    assert pushes[0]["message"].endswith("→ stop'a kadar bekle")
    assert _tick(EXIT_AT + 29 * 60) == 0
    assert _tick(EXIT_AT + 30 * 60 + 1) == 1
    assert pushes[1]["message"] == f"ADATRY çıkış zamanı geldi: şu an {_net(95.0):+.1f}% net → çık"
    assert db.marks == [(7, "cid00001", "stage1"), (7, "cid00001", "stage2")]


def test_no_stage2_without_grace(env):
    ex, db, pushes = env
    db.rows[0]["result"]["grace_minutes"] = None
    assert _tick(EXIT_AT + 5) == 1
    assert _tick(EXIT_AT + 10 * 3600) == 0
    assert len(pushes) == 1


def test_late_first_tick_sends_only_stage2(env):
    ex, db, pushes = env
    assert _tick(EXIT_AT + 31 * 60) == 1      # aşama 1 kaçırıldı (ör. sessiz saat) → tek push
    assert pushes[0]["message"].endswith("→ çık")
    assert {m[2] for m in db.marks} == {"stage1", "stage2"}


def test_each_stage_once(env):
    ex, db, pushes = env
    assert _tick(EXIT_AT + 5) == 1
    assert _tick(EXIT_AT + 65) == 0
    assert _tick(EXIT_AT + 125) == 0
    assert _tick(EXIT_AT + 30 * 60 + 5) == 1
    assert _tick(EXIT_AT + 30 * 60 + 65) == 0
    assert len(pushes) == 2


def test_exchange_error_skips_without_marking(env):
    ex, db, pushes = env
    ex.error = RuntimeError("borsa yok")
    assert _tick(EXIT_AT + 5) == 0
    assert db.marks == [] and pushes == []
    ex.error = None
    assert _tick(EXIT_AT + 65) == 1


def test_quiet_hours_defers_without_marking(env, monkeypatch):
    ex, db, pushes = env
    monkeypatch.setattr(monitoring, "_in_quiet_hours", lambda s: True)
    assert _tick(EXIT_AT + 5) == 0
    assert db.marks == [] and pushes == []
    monkeypatch.setattr(monitoring, "_in_quiet_hours", lambda s: False)
    assert _tick(EXIT_AT + 65) == 1


def test_notifications_disabled_sends_nothing(env, monkeypatch):
    ex, db, pushes = env
    monkeypatch.setattr(monitoring, "get_user_notification_settings", AsyncMock(return_value={"enabled": False}))
    assert _tick(EXIT_AT + 5) == 0
    assert db.marks == [] and pushes == []


def test_multi_user_rows(env):
    ex, db, pushes = env
    db.rows.append(_row(cid="cid00002", user_id=8))
    assert _tick(EXIT_AT + 5) == 2
    assert {p["tag"] for p in pushes} == {"exit-ADATRY-cid00001", "exit-ADATRY-cid00002"}


def test_never_places_orders(env):
    ex, db, pushes = env
    for now in (EXIT_AT + 5, EXIT_AT + 30 * 60 + 5):
        _tick(now)
    ex.open_orders_ = []
    db.rows.append(_row(cid="cid00003"))
    _tick(EXIT_AT + 40 * 60)
    for m in (ex.buy, ex.sell, ex.cancel, ex.oco):
        m.assert_not_called()


class _RecConn:
    def __init__(self, rows=(), rowcount=1):
        self.sql, self.params, self._rows, self.rowcount = [], [], list(rows), rowcount

    def execute(self, sql, params=()):
        self.sql.append(sql)
        self.params.append(params)
        return self

    def fetchall(self):
        return self._rows

    def commit(self):
        pass


def test_db_helpers_sql(monkeypatch):
    conn = _RecConn(rows=[(7, "cid00001", "ADA_TRY", '{"exit_at": 5}')])

    async def run(op):
        return op(conn)

    monkeypatch.setattr(database, "_run_db", run)
    rows = asyncio.run(database.list_plan_order_requests_due(100.0))
    assert rows == [{"user_id": 7, "client_order_id": "cid00001", "symbol": "ADA_TRY", "result": {"exit_at": 5}}]
    assert "order_requests" in conn.sql[0] and "exit_reminder" in conn.sql[0]
    assert asyncio.run(database.mark_exit_reminder(7, "cid00001", "stage1")) is True
    assert "jsonb_set" in conn.sql[1] and "stage1_at" in conn.params[1]
    conn.rowcount = 0
    assert asyncio.run(database.mark_exit_reminder(7, "cid00001", "kapali")) is False
    with pytest.raises(ValueError):
        asyncio.run(database.mark_exit_reminder(7, "cid00001", "bogus"))
