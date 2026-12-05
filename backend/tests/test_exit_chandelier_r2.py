"""R2 (2026-12-05): chandelier çıkışı — matematik, ratchet, JSON yükleme,
canlı uygulama, paper_sim kısmi bacak ve kalibrasyon betiği."""
import asyncio
import csv
import json
import os
import random
import unittest
from unittest.mock import AsyncMock, patch

from app import exit_calibration_mfe as mfe
from app import paper_sim
from app.routers import auto_paper


class ChandelierMathTests(unittest.TestCase):
    def test_stop_formula(self):
        self.assertAlmostEqual(10.0 - 2.0 * 0.15, mfe.chandelier_stop(10.0, 0.15, 2.0))

    def test_invalid_inputs(self):
        self.assertIsNone(mfe.chandelier_stop(0, 0.1, 2))
        self.assertIsNone(mfe.chandelier_stop(10, 0, 2))
        self.assertIsNone(mfe.chandelier_stop(10, 6, 2))  # negatif stop
        self.assertIsNone(mfe.chandelier_stop("x", 1, 2))

    def test_ratchet_only_up(self):
        self.assertEqual(9.7, mfe.ratchet(9.5, 9.7))
        self.assertEqual(9.7, mfe.ratchet(9.7, 9.4))
        self.assertEqual(9.7, mfe.ratchet(9.7, None))
        self.assertEqual(9.1, mfe.ratchet(None, 9.1))


class CalibrationJsonTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "cal.json")
        mfe._CACHE.update(path=None, mtime=None, data=None)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))
        mfe._CACHE.update(path=None, mtime=None, data=None)

    def test_missing_file_uses_env_default(self):
        with patch.dict(os.environ, {"AUTO_PAPER_CHANDELIER_K": "2.5"}):
            self.assertEqual(2.5, mfe.k_for("XTRY", os.path.join(self.dir, "yok.json")))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTO_PAPER_CHANDELIER_K", None)
            self.assertEqual(2.0, mfe.k_for("XTRY", os.path.join(self.dir, "yok.json")))
            self.assertIsNone(mfe.tp1_atr_for("XTRY", os.path.join(self.dir, "yok.json")))

    def test_symbol_then_global(self):
        self.write({"global": {"k": 3.0, "tp1_atr": 1.5}, "symbols": {"ATRY": {"k": 1.5}}})
        self.assertEqual(1.5, mfe.k_for("atry", self.path))
        self.assertEqual(3.0, mfe.k_for("BTRY", self.path))
        self.assertEqual(1.5, mfe.tp1_atr_for("BTRY", self.path))

    def test_clamp_and_bad_json(self):
        self.write({"global": {"k": 99}})
        self.assertEqual(mfe.K_MAX, mfe.k_for("A", self.path))
        self.write("{bozuk")
        with patch.dict(os.environ, {"AUTO_PAPER_CHANDELIER_K": "2.0"}):
            self.assertEqual(2.0, mfe.k_for("A", self.path))

    def test_enabled_flag(self):
        with patch.dict(os.environ, {"AUTO_PAPER_CHANDELIER_ENABLED": "0"}):
            self.assertFalse(mfe.chandelier_enabled())
        with patch.dict(os.environ, {"AUTO_PAPER_CHANDELIER_ENABLED": "1"}):
            self.assertTrue(mfe.chandelier_enabled())


class LiveChandelierTests(unittest.TestCase):
    def run_apply(self, trade, price, peak, atr_pct=1.0, k=2.0, enabled="1"):
        upd = AsyncMock(return_value=True)
        with patch.object(auto_paper, "_atr_pct_15m_cached", lambda s, p: atr_pct), \
                patch.object(mfe, "k_for", lambda s, path=None: k), \
                patch.object(auto_paper.database, "update_auto_paper_trailing", upd), \
                patch.dict(os.environ, {"AUTO_PAPER_CHANDELIER_ENABLED": enabled}):
            asyncio.run(auto_paper._apply_chandelier(trade, "XTRY", 1, price, peak, False))
        return upd

    def test_runner_after_tp1_gets_chandelier(self):
        trade = {"quantity": 50.0, "initial_quantity": 100.0, "remaining_qty": 50.0, "trailing_stop": 0}
        upd = self.run_apply(trade, price=11.0, peak=11.2)
        exp = 11.2 - 2.0 * (11.0 * 0.01)
        upd.assert_awaited_once()
        self.assertAlmostEqual(exp, trade["trailing_stop"])
        self.assertTrue(trade["trailing_activated"])

    def test_never_loosens_tighter_stop(self):
        trade = {"quantity": 50.0, "initial_quantity": 100.0, "remaining_qty": 50.0, "trailing_stop": 11.1}
        upd = self.run_apply(trade, price=11.15, peak=11.2)
        upd.assert_not_awaited()
        self.assertEqual(11.1, trade["trailing_stop"])

    def test_inactive_before_tp1_without_trailing(self):
        trade = {"quantity": 100.0, "remaining_qty": None, "trailing_stop": 0}
        self.run_apply(trade, price=11.0, peak=11.2).assert_not_awaited()

    def test_no_instant_close_on_activation(self):
        trade = {"trailing_activated": True, "trailing_stop": 0.0}
        # tepe − k×ATR fiyatın ÜSTÜNDE → yazılmaz (aktivasyonda anında kapanış yok)
        self.run_apply(trade, price=10.0, peak=10.5, atr_pct=1.0, k=2.0).assert_not_awaited()

    def test_disabled_flag(self):
        trade = {"trailing_activated": True, "trailing_stop": 0.0}
        self.run_apply(trade, price=11.0, peak=11.2, enabled="0").assert_not_awaited()


def _bars(prices, start=0.0):
    out = []
    for i, (h, l, c) in enumerate(prices):
        out.append({"open_time": start + i * 300, "high": h, "low": l, "close": c})
    return out


class PaperSimPartialTests(unittest.TestCase):
    def test_defaults_unchanged(self):
        bars = _bars([(10.1, 9.95, 10.05), (10.4, 10.0, 10.3), (10.35, 10.1, 10.2)])
        a = paper_sim.simulate_exit(bars, 10.0)
        b = paper_sim.simulate_exit(bars, 10.0, partial_tp_pct=None, chandelier_atr=None)
        self.assertEqual(a, b)
        self.assertNotIn("legs", a)

    def test_partial_leg_then_breakeven_stop(self):
        # TP1 %1 → 10.1'de yarısı satılır; sonra fiyat girişe döner → kalan BE+maliyet stopundan çıkar.
        bars = _bars([(10.15, 9.98, 10.12), (10.12, 9.9, 9.95)])
        res = paper_sim.simulate_exit(bars, 10.0, tp_pct=0, sl_pct=3, trail_trigger_pct=0,
                                      no_profit_min=0, max_hold_min=0, commission_pct=0.001,
                                      partial_tp_pct=1.0, partial_fraction=0.5)
        self.assertEqual(2, len(res["legs"]))
        self.assertEqual("partial_take_profit", res["legs"][0]["reason"])
        self.assertEqual("trailing_stop", res["reason"])
        self.assertGreater(res["legs"][1]["sim_pct"], -0.01, "kalan bacak başabaşın altında kapanmamalı")
        exp = round(0.5 * res["legs"][0]["sim_pct"] + 0.5 * res["legs"][1]["sim_pct"], 2)
        self.assertEqual(exp, res["sim_pct"])

    def test_chandelier_ratchets_runner(self):
        bars = _bars([(10.15, 9.99, 10.12), (10.6, 10.45, 10.55), (10.9, 10.75, 10.85), (10.88, 10.6, 10.62)])
        res = paper_sim.simulate_exit(bars, 10.0, tp_pct=0, sl_pct=3, trail_trigger_pct=0,
                                      no_profit_min=0, max_hold_min=0, commission_pct=0.001,
                                      partial_tp_pct=1.0, partial_fraction=0.5,
                                      chandelier_atr=0.1, chandelier_k=2.0)
        # tepe 10.9 − 0.2 = 10.7 > 4. mum dibi 10.6 → chandelier'den çıkış.
        self.assertEqual("trailing_stop", res["reason"])
        self.assertAlmostEqual(10.7, res["legs"][1]["exit_price"], places=6)


class CalibrationScriptTests(unittest.TestCase):
    def _synthetic(self, n=200, seed=7):
        rng = random.Random(seed)
        rows = []
        for i in range(n):
            atr = rng.uniform(1.0, 2.0)
            mfe_atr = rng.uniform(0.0, 4.0)
            give_back = rng.uniform(0.5, 3.5)  # tepeden geri verilen (ATR)
            exit_atr = mfe_atr - give_back
            rows.append({"symbol": "ATRY" if i % 2 else "BTRY", "entry_price": 10.0,
                         "exit_price": 10.0 * (1 + exit_atr * atr / 100.0), "pnl_pct": "",
                         "max_favorable_pct": mfe_atr * atr, "max_adverse_pct": -rng.uniform(0, 1) * atr,
                         "entry_atr15_pct": atr, "entry_time": 1000 + i, "order_value_try": 1000})
        return rows

    def test_normalize_to_atr_units(self):
        from scripts import calibrate_exit_mfe_mae as cal

        t = cal.normalize([{"symbol": "x", "entry_price": 10, "exit_price": 10.2, "max_favorable_pct": 3.0,
                            "max_adverse_pct": -1.0, "entry_atr15_pct": 2.0, "entry_time": 1}])[0]
        self.assertAlmostEqual(1.5, t["mfe_atr"])
        self.assertAlmostEqual(0.5, t["mae_atr"])
        self.assertAlmostEqual(1.0, t["exit_atr"])
        self.assertEqual([], cal.normalize([{"entry_price": 10, "max_favorable_pct": 1}]))  # ATR yok

    def test_approx_trade_math(self):
        from scripts import calibrate_exit_mfe_mae as cal

        t = {"atr_pct": 1.0, "mfe_atr": 3.0, "exit_atr": 0.0, "bars": None}
        # TP1=1 ATR yarı; geri çekilme 3 ≥ k=2 → kalan 3−2=1 ATR. brüt=0.5+0.5=1.0 ATR=%1
        self.assertAlmostEqual(1.0 - 0.25, cal.trade_net_pct(t, 2.0, 1.0, 0.5, 0.25))
        self.assertAlmostEqual(-0.25, cal.trade_net_pct(t, None, None, 0.5, 0.25))

    def test_walk_forward_writes_json(self):
        import tempfile

        from scripts import calibrate_exit_mfe_mae as cal

        d = tempfile.mkdtemp()
        csv_path, out = os.path.join(d, "t.csv"), os.path.join(d, "cal.json")
        rows = self._synthetic()
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        with patch("builtins.print"):
            self.assertEqual(0, cal.main(["--csv", csv_path, "--out", out, "--per-symbol",
                                          "--min-symbol-trades", "50"]))
        data = json.load(open(out, encoding="utf-8"))
        self.assertEqual(200, data["n_trades"])
        self.assertIn(data["global"]["k"], cal.K_GRID + (2.0,))
        self.assertEqual(3, len(data["walk_forward"]["steps"]))
        # Sentetik veride MFE'nin çoğu geri veriliyor → kısmi + chandelier OOS'ta tabanı geçmeli.
        self.assertTrue(data["accepted"])
        self.assertIn(data["global"]["tp1_atr"], cal.TP1_GRID)
        mfe._CACHE.update(path=None, mtime=None, data=None)
        self.assertEqual(data["global"]["k"], mfe.k_for("ZZTRY", out))

    def test_too_few_trades(self):
        from scripts import calibrate_exit_mfe_mae as cal

        res = cal.calibrate(self._synthetic(5))
        self.assertFalse(res["accepted"])
        self.assertEqual({"k": 2.0}, res["global"])


if __name__ == "__main__":
    unittest.main()
