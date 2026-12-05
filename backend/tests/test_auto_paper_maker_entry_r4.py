"""R4 (2026-12-05): otonom PAPER girişinde maker (post-only) simülasyonu.

YALNIZ PAPER — gerçek borsa emri yok. Kilitlenen sözleşmeler:
  1. live: bid'in KESİN altında baskı → bid'den maker dolumu (kayma 0, maker komisyonu).
  2. dolmadı + fallback=taker + kayma toleransta → mevcut taker yoluyla açılış (taker_fallback).
  3. dolmadı + kayma aşıldı ya da fallback=cancel → `maker_unfilled`, açılış yok.
  4. shadow: hemen taker açılır; maker sonucu teşhise birleştirilir.
  5. bekleyen giriş sembolü / notification_key / max açık yuvayı MEŞGUL sayar.
  6. maker komisyonu dolum, kayıt, cüzdan düşümü ve kapanış PnL'ine yansır.
"""
import asyncio
import os
import time
import unittest
from unittest.mock import AsyncMock, patch

from app import database, paper_ledger
from app.routers import auto_paper

from tests.test_auto_paper_partial_fills_r1 import INITIAL, _Case

TAKER = 0.001125
MAKER = 0.000675
SLIP = 0.00025


class _FakeMarket:
    def __init__(self, bid=10.0, ask=10.02, last=10.01, book_age=0.5):
        now = time.time()
        self.orderflow = {"bid_price": bid, "ask_price": ask, "updated_at": now - book_age}
        self.trade_flow: dict = {}
        # Karar anından ÖNCEKİ ticker (pencereye girmez) — testler gerekirse günceller.
        self.ticker = {"last_price": last, "exchange_event_time_ms": (now - 2.0) * 1000, "source": "ws"}

    def get_orderflow(self, symbol):
        return dict(self.orderflow)

    def get_ticker(self, symbol):
        return dict(self.ticker) if self.ticker else None

    def add_print(self, symbol, price, dt=0.2):
        tape = self.trade_flow.setdefault(symbol, {}).setdefault("_tape", [])
        tape.append({"t": int((time.time() + dt) * 1000), "p": price, "q": 1.0, "m": True})


class _Base(unittest.IsolatedAsyncioTestCase):
    ENV = {"AUTO_PAPER_MAKER_ENTRY_MODE": "live", "AUTO_PAPER_MAKER_WAIT_SEC": "1",
           "AUTO_PAPER_MAKER_POLL_SEC": "0.05", "AUTO_PAPER_MAKER_FALLBACK": "taker"}

    def setUp(self):
        auto_paper._PENDING_MAKER.clear()
        self.market = _FakeMarket()
        self.calls = []

        async def fake_open(symbol, notification, current_price, settings, order_value=None, balance=None):
            self.calls.append({
                "symbol": symbol, "notification": notification, "price": current_price,
                "override": auto_paper._entry_fill_override.get(),
                "pending_during_open": symbol in auto_paper._PENDING_MAKER,
            })
            return {"status": "opened", "trade_id": 7, "symbol": symbol}

        patches = [
            patch.dict(os.environ, self.ENV),
            patch.object(auto_paper, "market", self.market),
            patch.object(auto_paper, "_open_new_trade", fake_open),
            patch.object(auto_paper, "_fresh_public_price", AsyncMock(return_value=(None, None))),
            patch.object(auto_paper, "_log_blocked_decision", AsyncMock()),
            patch.object(paper_ledger, "commission_pct", lambda: TAKER),
            patch.object(paper_ledger, "maker_commission_pct", lambda: MAKER),
            patch.object(paper_ledger, "slippage_pct", lambda *a, **k: SLIP),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(auto_paper._PENDING_MAKER.clear)

    def notif(self, key="k1"):
        return {"symbol": "MKRTRY", "notification_key": key, "price": 10.01, "score": 90.0}

    async def dispatch(self, price=10.01):
        return await auto_paper._dispatch_entry("MKRTRY", self.notif(), price, {}, 1000.0, 10000.0)

    async def finish(self, symbol="MKRTRY"):
        pending = auto_paper._PENDING_MAKER.get(symbol)
        self.assertIsNotNone(pending, "bekleyen maker girişi kaydedilmeli")
        return await asyncio.wait_for(pending["task"], timeout=5)

    def set_fresh_ticker(self, last):
        self.market.ticker = {"last_price": last, "exchange_event_time_ms": time.time() * 1000, "source": "ws"}


class MakerLiveTests(_Base):
    async def test_print_below_bid_fills_at_bid_with_maker_commission(self):
        self.market.add_print("MKRTRY", 9.99)  # bid 10.0'ın KESİN altı
        res = await self.dispatch()
        self.assertEqual("pending_maker", res["status"])
        self.assertEqual(10.0, res["bid"])
        self.assertEqual([], self.calls, "pencere bitmeden/dolmadan açılış olmaz")
        out = await self.finish()
        self.assertEqual("opened", out["status"])
        self.assertEqual(1, len(self.calls))
        call = self.calls[0]
        self.assertEqual(10.0, call["price"], "dolum fiyatı = bid")
        self.assertEqual({"slippage": 0.0, "commission_pct": MAKER}, call["override"])
        self.assertTrue(call["pending_during_open"], "açılış bitene dek sembol meşgul")
        ev = call["notification"]["_paper_diagnostics"]["maker_entry"]
        self.assertEqual("maker", ev["entry_mode"])
        self.assertTrue(ev["filled"])
        self.assertEqual(MAKER, ev["entry_commission_pct"])
        self.assertGreater(ev["saved_cost_bps"], 0)
        self.assertLess(ev["waited_sec"], 1.0, "dolum pencere sonunu beklemez")
        self.assertNotIn("MKRTRY", auto_paper._PENDING_MAKER, "görev bitince meşguliyet kalkar")

    async def test_touch_at_bid_is_not_a_fill(self):
        self.market.add_print("MKRTRY", 10.0)  # yalnız dokunma
        self.set_fresh_ticker(10.01)
        await self.dispatch()
        await self.finish()
        self.assertIsNone(self.calls[0]["override"])
        self.assertEqual("taker_fallback",
                         self.calls[0]["notification"]["_paper_diagnostics"]["maker_entry"]["entry_mode"])

    async def test_no_fill_falls_back_to_taker_when_signal_still_valid(self):
        self.set_fresh_ticker(10.03)  # karar 10.01 → +%0,2 < %0,5
        await self.dispatch()
        out = await self.finish()
        self.assertEqual("opened", out["status"])
        call = self.calls[0]
        self.assertIsNone(call["override"], "taker geri dönüşünde maker override yok")
        self.assertEqual(10.03, call["price"])
        ev = call["notification"]["_paper_diagnostics"]["maker_entry"]
        self.assertEqual("taker_fallback", ev["entry_mode"])
        self.assertFalse(ev["filled"])
        self.assertEqual(TAKER, ev["entry_commission_pct"])
        self.assertGreaterEqual(ev["waited_sec"], 0.9)
        self.assertLess(ev["saved_cost_bps"], 0, "yukarı kayma maliyettir")

    async def test_no_fill_cancels_when_price_ran_away(self):
        self.set_fresh_ticker(10.20)  # +%1,9 > %0,5
        await self.dispatch()
        out = await self.finish()
        self.assertEqual([], self.calls)
        self.assertEqual("blocked", out["status"])
        self.assertEqual("maker_unfilled", out["reason"])
        self.assertEqual("drift_exceeded", out["detail"])
        self.assertNotIn("MKRTRY", auto_paper._PENDING_MAKER)

    async def test_no_fill_with_cancel_fallback_records_maker_unfilled(self):
        self.set_fresh_ticker(10.01)
        with patch.dict(os.environ, {"AUTO_PAPER_MAKER_FALLBACK": "cancel"}):
            res = await self.dispatch()
            self.assertEqual("cancel", res["fallback"])
            out = await self.finish()
        self.assertEqual([], self.calls)
        self.assertEqual("maker_unfilled", out["reason"])
        self.assertEqual("fallback_cancel", out["detail"])
        self.assertFalse(out["maker_entry"]["filled"])

    async def test_missing_or_stale_bid_opens_taker_immediately(self):
        self.market.orderflow["updated_at"] = time.time() - 60
        res = await self.dispatch()
        self.assertEqual("opened", res["status"])
        self.assertNotIn("MKRTRY", auto_paper._PENDING_MAKER)
        ev = self.calls[0]["notification"]["_paper_diagnostics"]["maker_entry"]
        self.assertEqual(("taker", "stale_orderbook"), (ev["entry_mode"], ev["maker_skipped"]))

    async def test_mode_off_and_invalid_mode_keep_legacy_taker(self):
        for mode in ("off", "bogus"):
            self.calls.clear()
            with patch.dict(os.environ, {"AUTO_PAPER_MAKER_ENTRY_MODE": mode}):
                res = await self.dispatch()
            self.assertEqual("opened", res["status"])
            self.assertIsNone(self.calls[0]["override"])
            self.assertNotIn("_paper_diagnostics", self.calls[0]["notification"])

    def test_default_mode_is_live(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual("live", auto_paper._maker_entry_mode())
            self.assertEqual(30.0, auto_paper._maker_wait_sec())
            self.assertEqual("taker", auto_paper._maker_fallback())


class MakerShadowTests(_Base):
    async def test_shadow_opens_taker_and_records_maker_outcome(self):
        self.market.add_print("MKRTRY", 9.98)
        merge = AsyncMock()
        with patch.dict(os.environ, {"AUTO_PAPER_MAKER_ENTRY_MODE": "shadow"}), \
                patch.object(database, "merge_auto_paper_entry_evidence", merge, create=True):
            res = await self.dispatch()
            self.assertEqual("opened", res["status"], "shadow beklemeden taker açar")
            self.assertNotIn("MKRTRY", auto_paper._PENDING_MAKER, "shadow sembolü meşgul etmez")
            call = self.calls[0]
            self.assertIsNone(call["override"])
            self.assertEqual(10.01, call["price"])
            diag = call["notification"]["_paper_diagnostics"]
            self.assertEqual("taker", diag["maker_entry"]["entry_mode"])
            self.assertEqual("observing", diag["maker_shadow"]["status"])
            tasks = list(auto_paper._MAKER_SHADOW_TASKS)
            self.assertEqual(1, len(tasks))
            result = await asyncio.wait_for(tasks[0], timeout=5)
        self.assertTrue(result["would_fill"])
        self.assertEqual(10.0, result["fill_price"])
        self.assertGreater(result["would_save_bps"], 0)
        merge.assert_awaited_once()
        trade_id, patch_doc = merge.await_args.args
        self.assertEqual(7, trade_id)
        self.assertTrue(patch_doc["maker_shadow"]["would_fill"])
        self.assertEqual(1, len(self.calls), "shadow ikinci açılış yapmaz")


class MakerOccupancyTests(_Base):
    async def test_pending_blocks_same_symbol_and_same_key(self):
        await self.dispatch()
        self.assertEqual("maker_pending", auto_paper._maker_pending_gate("MKRTRY", {})["reason"])
        other = auto_paper._maker_pending_gate("OTHERTRY", {"notification_key": "k1"})
        self.assertEqual("maker_pending", other["reason"])
        self.assertIsNone(auto_paper._maker_pending_gate("OTHERTRY", {"notification_key": "k2"}))
        auto_paper._cancel_maker_tasks()
        self.assertEqual({}, auto_paper._PENDING_MAKER)

    async def test_try_open_impl_blocks_while_pending(self):
        await self.dispatch()
        ctx = AsyncMock(return_value=({}, None, "MKRTRY", False))
        get_open = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_entry_context", ctx), \
                patch.object(auto_paper.database, "get_open_auto_paper_trade", get_open):
            res = await auto_paper._try_open_impl(self.notif(key="k9"))
        self.assertEqual("maker_pending", res["reason"])
        get_open.assert_not_awaited()
        auto_paper._cancel_maker_tasks()

    async def test_pending_counts_toward_max_open(self):
        await self.dispatch()
        with patch.object(auto_paper.database, "list_auto_paper_trades", AsyncMock(return_value=[{"id": 1}])):
            blocked = await auto_paper._max_open_gate("XTRY", {"max_open_positions": 2}, 1.0)
            free = await auto_paper._max_open_gate("XTRY", {"max_open_positions": 3}, 1.0)
        self.assertEqual("max_open", blocked["reason"])
        self.assertEqual(2, blocked["open_count"])
        self.assertIsNone(free)
        auto_paper._cancel_maker_tasks()


class MakerCommissionPlanTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(paper_ledger, "commission_pct", lambda: TAKER),
                  patch.object(paper_ledger, "maker_commission_pct", lambda: MAKER),
                  patch.object(paper_ledger, "slippage_pct", lambda *a, **k: SLIP)):
            p.start()
            self.addCleanup(p.stop)

    def test_fill_and_quantity_use_maker_override(self):
        fill, qty, _net = auto_paper._exit_fill_and_quantity(10.0, 1000.0)
        self.assertAlmostEqual(10.0 * (1 + SLIP), fill)
        token = auto_paper._entry_fill_override.set({"slippage": 0.0, "commission_pct": MAKER})
        try:
            m_fill, m_qty, m_net = auto_paper._exit_fill_and_quantity(10.0, 1000.0)
        finally:
            auto_paper._entry_fill_override.reset(token)
        self.assertEqual(10.0, m_fill)
        self.assertAlmostEqual(1000.0 / (1 + MAKER) / 10.0, m_qty)
        self.assertGreater(m_qty, qty)
        self.assertAlmostEqual(1000.0 / (1 + MAKER), m_net)

    def test_trade_record_carries_maker_entry_commission(self):
        plan = {"now": 1.0, "fill_entry": 10.0, "quantity": 1.0, "net_order_value": 10.0,
                "stop_loss_price": 9.5, "take_profit_price": 10.5, "target_pct": 2.0,
                "tp1_scalp_val": None, "tp2_runner_val": None, "trade_exit_profile": None,
                "trade_max_hold": None, "plan_context": None}
        with patch("app.state.analyzer", None), \
                patch.object(auto_paper.derivatives_service, "get_cached_squeeze_confirmation", lambda s: {}):
            taker_rec, _ = auto_paper._build_trade_record("MKRTRY", {"symbol": "MKRTRY"}, plan, {})
            token = auto_paper._entry_fill_override.set({"slippage": 0.0, "commission_pct": MAKER})
            try:
                maker_rec, _ = auto_paper._build_trade_record("MKRTRY", {"symbol": "MKRTRY"}, plan, {})
            finally:
                auto_paper._entry_fill_override.reset(token)
        self.assertNotIn("entry_commission_pct", taker_rec)
        self.assertEqual(MAKER, maker_rec["entry_commission_pct"])


class MakerWalletParityTests(_Case):
    """Gerçek DB yolu (bellek-içi sqlite): maker girişi cüzdana maker oranıyla düşer, PnL = cüzdan değişimi."""

    def test_maker_entry_debit_and_close_parity(self):
        t = 100.0
        trade = {"symbol": "MKRTRY", "entry_price": 10.0, "quantity": 100.0, "order_value_try": 1000.0,
                 "entry_time": t, "created_at": t, "updated_at": t, "notification_target_pct": 2.0,
                 "entry_commission_pct": self.MAKER}
        row, status = asyncio.run(database.open_auto_paper_trade(trade, {}))
        self.assertEqual("opened", status)
        self.assertAlmostEqual(self.MAKER, row["entry_commission_pct"])
        self.assertAlmostEqual(INITIAL - 1000.0 * (1 + self.MAKER), self.db.cash(), places=9)
        settled = self.close(row["id"], 10.2, "max_duration", 200.0)
        exp = (10.2 - 10.0) * 100 - 1000.0 * self.MAKER - 10.2 * 100 * self.TAKER  # çıkış taker
        self.assertAlmostEqual(exp, settled["pnl"], places=9)
        self.assertAlmostEqual(settled["pnl"], self.db.cash() - INITIAL, places=9)
        self.assert_reconcile_noop()

    def test_taker_entry_unchanged(self):
        row = self.open_auto("TKRTRY")
        self.assertAlmostEqual(self.TAKER, row["entry_commission_pct"])
        settled = self.close(row["id"], 10.2, "max_duration", 200.0)
        ref = paper_ledger.settle_close(10.0, 10.2, 100.0, exit_kind="max_duration")
        self.assertAlmostEqual(ref["pnl"], settled["pnl"], places=12)


if __name__ == "__main__":
    unittest.main()
