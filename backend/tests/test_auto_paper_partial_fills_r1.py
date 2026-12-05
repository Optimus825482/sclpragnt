"""R1 (2026-12-05): GERÇEK kısmi kâr al — bacak defteri, cüzdan ve mutabakat.

Gerçek `database` fonksiyonları bellek-içi sqlite üzerinde koşar
(`test_wallet_commission_parity` deseni). Kilitlenen sözleşmeler:
  1. TP1 kısmi satışı: fill satırı, kalan miktar, realize PnL, cüzdan kredisi,
     stop başabaş+maliyet.
  2. Son kapanış: toplam PnL = kısmi bacaklar + son bacak = cüzdan değişimi.
  3. Mutabakat (`reconcile_portfolio` / figürler / aday modeli) bacaklı ve
     bacaksız (eski) işlemlerde no-op.
"""
import asyncio
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

from app import database, paper_ledger
from app.config import config
from app.routers import auto_paper

_SCHEMA = """
CREATE TABLE virtual_wallet (asset TEXT PRIMARY KEY, amount REAL);
CREATE TABLE llm_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE positions (symbol TEXT PRIMARY KEY, side TEXT, entry_price REAL, stop_price REAL,
  take_profit REAL, peak_price REAL, breakeven_hit BOOLEAN, quantity REAL, entry_time REAL,
  strategy TEXT, entry_context TEXT, trade_id TEXT, entry_commission_pct REAL);
CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, strategy TEXT, side TEXT,
  entry_price REAL, exit_price REAL, quantity REAL, pnl REAL, pnl_pct REAL, entry_time REAL,
  exit_time REAL, commission REAL, reason TEXT, entry_context TEXT, max_favorable_pct REAL,
  max_adverse_pct REAL, hold_seconds REAL, trade_id TEXT,
  entry_commission_pct REAL, exit_commission_pct REAL);
CREATE TABLE auto_paper_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
  side TEXT NOT NULL DEFAULT 'LONG', status TEXT NOT NULL DEFAULT 'open', notification_id INTEGER,
  notification_key TEXT, entry_price REAL NOT NULL, quantity REAL NOT NULL,
  order_value_try REAL NOT NULL, stop_loss REAL, take_profit REAL, peak_price REAL,
  entry_time REAL NOT NULL, exit_price REAL, exit_time REAL, pnl REAL, pnl_pct REAL,
  commission REAL, exit_reason TEXT, notification_score REAL, notification_target_pct REAL,
  notification_expected_price REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  entry_volume_ratio REAL, max_adverse_pct REAL, max_favorable_pct REAL, oi_change_pct REAL,
  entry_commission_pct REAL, exit_commission_pct REAL, exit_profile TEXT, max_hold_minutes REAL,
  plan_context TEXT, breakeven_activated BOOLEAN, breakeven_stop REAL,
  trailing_activated BOOLEAN, trailing_stop REAL,
  remaining_qty REAL, realized_pnl_try REAL, entry_atr15_pct REAL);
CREATE TABLE auto_paper_fills (id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL,
  leg_no INTEGER NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL,
  fee_try REAL NOT NULL DEFAULT 0, reason TEXT, ts REAL NOT NULL, UNIQUE(trade_id, leg_no));
CREATE TABLE signals (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL, symbol TEXT,
  action TEXT, price REAL, reason TEXT, strategy TEXT, trade_id TEXT);
CREATE TABLE decision_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL, symbol TEXT,
  strategy TEXT, decision TEXT, reason TEXT, price REAL, metadata TEXT);
"""

CASH = config.CASH_ASSET
INITIAL = float(config.INITIAL_BALANCE_TRY)


class _Sqlite:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    def execute(self, sql, params=()):
        if "pg_advisory_xact_lock" in sql:
            return self.conn.execute("SELECT 1")
        return self.conn.execute(sql.replace(" FOR UPDATE", ""), params)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def cash(self) -> float:
        return float(self.conn.execute("SELECT amount FROM virtual_wallet WHERE asset=?", (CASH,)).fetchone()[0])


class _Case(unittest.TestCase):
    TAKER = 0.001125
    MAKER = 0.000675

    def setUp(self):
        self.db = _Sqlite()
        self.db.conn.execute("INSERT INTO virtual_wallet(asset,amount) VALUES(?,?)", (CASH, INITIAL))
        self.db.commit()

        async def run(op):
            return op(self.db)

        patches = [
            patch.object(database, "_run_db", run),
            patch.object(database, "_AUTO_PAPER_FILLS_READY", True),
            patch.object(paper_ledger, "commission_pct", lambda: self.TAKER),
            patch.object(paper_ledger, "maker_commission_pct", lambda: self.MAKER),
            patch.object(paper_ledger, "slippage_pct", lambda *a, **k: 0.0),
            patch.object(config, "PAPER_TP_MAKER_FILL", True),
            patch.object(auto_paper, "_broadcast_trade", AsyncMock()),
            patch("app.embedding_worker.worker.enqueue_persistent", AsyncMock()),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def open_auto(self, symbol="PARTTRY", price=10.0, notional=1000.0, t=100.0):
        trade = {"symbol": symbol, "entry_price": price, "quantity": notional / price,
                 "order_value_try": notional, "entry_time": t, "created_at": t, "updated_at": t,
                 "notification_target_pct": 2.0, "entry_atr15_pct": 1.5}
        row, status = asyncio.run(database.open_auto_paper_trade(trade, {}))
        self.assertEqual("opened", status)
        return dict(row)

    def open_view(self, trade_id):
        rows = asyncio.run(database.list_auto_paper_trades(status="open", include_archived=True))
        return next(r for r in rows if r["id"] == trade_id)

    def close(self, trade_id, exit_price, reason, t):
        """`auto_paper._close_trade` muhasebe zinciri: toplamlar → close_auto_paper_trade."""
        raw = asyncio.run(database.get_auto_paper_trade(trade_id))
        fills = asyncio.run(database.get_auto_paper_fills(trade_id)) if raw.get("remaining_qty") is not None else None
        settled = auto_paper._final_close_totals(raw, exit_price, reason, fills)
        ok = asyncio.run(database.close_auto_paper_trade(
            trade_id, settled["fill_price"], t, settled["pnl"], settled["pnl_pct"], settled["commission"],
            reason, exit_commission_pct=settled["exit_commission_pct"]))
        self.assertTrue(ok)
        return settled

    def assert_reconcile_noop(self):
        figures = database._portfolio_reconcile_figures(self.db, 0.0)
        self.assertAlmostEqual(self.db.cash(), figures.cash(), places=8)
        before = self.db.cash()
        res = asyncio.run(database.reconcile_portfolio())
        self.assertEqual([], res["removed_overallocated_positions"])
        self.assertAlmostEqual(before, res["after_try"], places=8)
        self.assertEqual([], database._chronological_overallocation_candidates(self.db))


class PartialSaleAccountingTests(_Case):
    def test_partial_sale_records_leg_wallet_and_stop(self):
        row = self.open_auto()
        debit = 1000.0 * (1 + self.TAKER)
        self.assertAlmostEqual(INITIAL - debit, self.db.cash(), places=9)
        trade = self.open_view(row["id"])
        ok = asyncio.run(auto_paper._execute_partial_sale(trade, "PARTTRY", row["id"], 150.0, 10.3, 0.5, {}))
        self.assertTrue(ok)
        fills = asyncio.run(database.get_auto_paper_fills(row["id"]))
        self.assertEqual(1, len(fills))
        leg = fills[0]
        self.assertEqual((1, "SELL", "tp1"), (leg["leg_no"], leg["side"], leg["reason"]))
        self.assertAlmostEqual(50.0, leg["qty"], places=9)
        self.assertAlmostEqual(10.3, leg["price"], places=9)  # kâr al = maker, kaymasız
        self.assertAlmostEqual(50.0 * 10.3 * self.MAKER, leg["fee_try"], places=9)
        # Cüzdan: satış hasılatı − satış ücreti.
        self.assertAlmostEqual(INITIAL - debit + 50 * 10.3 * (1 - self.MAKER), self.db.cash(), places=9)
        raw = asyncio.run(database.get_auto_paper_trade(row["id"]))
        self.assertAlmostEqual(50.0, raw["remaining_qty"], places=9)
        self.assertAlmostEqual(100.0, raw["quantity"], places=9, msg="quantity giriş miktarı kalır")
        exp_realized = (10.3 - 10.0) * 50 - 10.0 * 50 * self.TAKER - 10.3 * 50 * self.MAKER
        self.assertAlmostEqual(exp_realized, raw["realized_pnl_try"], places=9)
        self.assertTrue(raw["breakeven_activated"])
        self.assertGreater(raw["breakeven_stop"], 10.0 * (1 + 2 * self.TAKER) - 1e-12)
        # Görünüm: açık işlemde quantity = KALAN.
        view = self.open_view(row["id"])
        self.assertAlmostEqual(50.0, view["quantity"])
        self.assertAlmostEqual(100.0, view["initial_quantity"])
        self.assert_reconcile_noop()

    def test_final_close_total_pnl_equals_wallet_change(self):
        row = self.open_auto()
        trade = self.open_view(row["id"])
        asyncio.run(auto_paper._execute_partial_sale(trade, "PARTTRY", row["id"], 150.0, 10.3, 0.5, {}))
        settled = self.close(row["id"], 10.1, "trailing_stop", 200.0)
        self.assertAlmostEqual(settled["pnl"], self.db.cash() - INITIAL, places=9,
                               msg="toplam PnL (bacaklar + son) = cüzdan değişimi")
        leg1 = (10.3 - 10.0) * 50 - 10.0 * 50 * self.TAKER - 10.3 * 50 * self.MAKER
        leg2 = (10.1 - 10.0) * 50 - 10.0 * 50 * self.TAKER - 10.1 * 50 * self.TAKER
        self.assertAlmostEqual(leg1 + leg2, settled["pnl"], places=9)
        self.assertAlmostEqual((leg1 + leg2) / 1000.0 * 100, settled["pnl_pct"], places=9)
        fills = asyncio.run(database.get_auto_paper_fills(row["id"]))
        self.assertEqual(["tp1", "final"], [f["reason"] for f in fills])
        self.assertAlmostEqual(sum(f["fee_try"] for f in fills) + 1000.0 * self.TAKER,
                               settled["commission"], places=9)
        self.assert_reconcile_noop()

    def test_legacy_trade_without_fills_is_unchanged(self):
        row = self.open_auto("OLDTRY")
        settled = self.close(row["id"], 10.2, "max_duration", 200.0)
        ref = paper_ledger.settle_close(10.0, 10.2, 100.0, exit_kind="max_duration")
        self.assertAlmostEqual(ref["pnl"], settled["pnl"], places=12)
        self.assertAlmostEqual(ref["pnl"], self.db.cash() - INITIAL, places=9)
        self.assertEqual([], asyncio.run(database.get_auto_paper_fills(row["id"])))
        self.assert_reconcile_noop()

    def test_mixed_ledger_open_partial_and_legacy_rows(self):
        a = self.open_auto("ATRY", 10.0, 800.0, 100.0)
        b = self.open_auto("BTRY", 5.0, 500.0, 110.0)
        asyncio.run(auto_paper._execute_partial_sale(self.open_view(a["id"]), "ATRY", a["id"], 120.0, 10.4, 0.5, {}))
        self.close(b["id"], 4.9, "stop_loss", 130.0)
        self.assert_reconcile_noop()  # A açık + kısmi satılmış, B eski tek bacaklı

    def test_partial_sale_only_once_and_never_full(self):
        row = self.open_auto()
        trade = self.open_view(row["id"])
        self.assertTrue(asyncio.run(auto_paper._execute_partial_sale(trade, "PARTTRY", row["id"], 150.0, 10.3, 0.5, {})))
        self.assertTrue(auto_paper._partial_already_sold(trade))
        # Kalanın tamamını "kısmi" satmak reddedilir (tam kapanış close yolunun işi).
        self.assertIsNone(asyncio.run(database.record_auto_paper_partial_fill(
            row["id"], 50.0, 10.3, 0.0, 0.0, "tp1", 160.0)))

    def test_apply_partial_tp_real_sale_path(self):
        row = self.open_auto()
        trade = self.open_view(row["id"])
        settings = {"partial_tp_enabled": True, "partial_tp_fraction": 0.5, "partial_tp_max_pct": 3.0}
        tp1 = auto_paper._partial_tp1_price(trade, settings, 3.0)
        closed = asyncio.run(auto_paper._apply_partial_tp(trade, "PARTTRY", row["id"], 150.0, tp1 * 1.001,
                                                          settings, False))
        self.assertFalse(closed)
        self.assertEqual(1, len(asyncio.run(database.get_auto_paper_fills(row["id"]))))
        # İkinci tur: tekrar satmaz.
        asyncio.run(auto_paper._apply_partial_tp(trade, "PARTTRY", row["id"], 151.0, tp1 * 1.01, settings, False))
        self.assertEqual(1, len(asyncio.run(database.get_auto_paper_fills(row["id"]))))
        self.assert_reconcile_noop()

    def test_real_sale_flag_off_keeps_profit_lock(self):
        row = self.open_auto()
        trade = self.open_view(row["id"])
        settings = {"partial_tp_enabled": True, "partial_tp_fraction": 0.5, "partial_tp_max_pct": 3.0}
        tp1 = auto_paper._partial_tp1_price(trade, settings, 3.0)
        with patch.dict("os.environ", {"AUTO_PAPER_PARTIAL_TP_REAL_SALE": "0"}):
            asyncio.run(auto_paper._apply_partial_tp(trade, "PARTTRY", row["id"], 150.0, tp1 * 1.01, settings, False))
        self.assertEqual([], asyncio.run(database.get_auto_paper_fills(row["id"])))
        raw = asyncio.run(database.get_auto_paper_trade(row["id"]))
        self.assertIsNone(raw["remaining_qty"])
        self.assertTrue(raw["breakeven_activated"], "eski kâr kilidi yedeği çalışmalı")


class SchemaNotReadyTests(unittest.TestCase):
    def test_record_partial_returns_none_without_schema(self):
        with patch.object(database, "_AUTO_PAPER_FILLS_READY", False):
            self.assertIsNone(asyncio.run(database.record_auto_paper_partial_fill(1, 1.0, 1.0, 0.0, 0.0, "tp1", 1.0)))
            self.assertEqual([], asyncio.run(database.get_auto_paper_fills(1)))

    def test_final_close_totals_without_remaining_is_settle_close(self):
        trade = {"entry_price": 10.0, "quantity": 100.0}
        self.assertEqual(paper_ledger.settle_close(10.0, 10.5, 100.0, exit_kind="trailing_stop"),
                         auto_paper._final_close_totals(trade, 10.5, "trailing_stop", None))


if __name__ == "__main__":
    unittest.main()
