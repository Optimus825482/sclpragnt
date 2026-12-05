import math
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import liquidity_universe as lu, paper_ledger as pl, binance_tr_private as btp


def _tk(sym, chg, vol, bid=None, ask=None):
    d = {"symbol": sym, "priceChangePercent": str(chg), "quoteVolume": str(vol)}
    if bid:
        d.update(bidPrice=str(bid), askPrice=str(ask))
    return d


class UniverseTests(unittest.TestCase):
    def setUp(self):
        self.t = [_tk("AAATRY", 30, 100_000), _tk("BBBTRY", 5, 50_000_000),
                  _tk("CCCTRY", 8, 20_000_000, 100, 101), _tk("DDDTRY", 1, 90_000_000),
                  _tk("EEETRY", 2, 10_000_000, 100, 100.1)]
        self.known = {"AAATRY", "BBBTRY", "CCCTRY", "DDDTRY", "EEETRY"}
        self.rows = lu.build_rows(self.t, self.known)

    def test_gainers_takes_illiquid(self):
        self.assertEqual(lu.select_universe(self.rows, 2, "gainers"), ["AAATRY", "CCCTRY"])

    def test_hybrid_excludes_illiquid_and_wide_spread(self):
        sel = lu.select_universe(self.rows, 3, "hybrid")
        self.assertNotIn("AAATRY", sel)      # hacim düşük
        self.assertNotIn("CCCTRY", sel)      # spread ~99 bps
        self.assertEqual(sel[0], "BBBTRY")   # gainer sırası

    def test_hybrid_fills_to_limit(self):
        sel = lu.select_universe(self.rows, 5, "hybrid")
        self.assertEqual(len(sel), 5)

    def test_liquidity_top_n(self):
        sel = lu.select_universe(self.rows, 2, "liquidity")
        self.assertEqual(set(sel), {"DDDTRY", "BBBTRY"})

    def test_default_mode_hybrid(self):
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("UNIVERSE_MODE", None)
            self.assertEqual(lu.universe_mode(), "hybrid")

    def test_amihud(self):
        self.assertTrue(math.isinf(lu.amihud(5, 0)))
        self.assertGreater(lu.amihud(10, 1e5), lu.amihud(10, 1e7))


class SlippageTests(unittest.TestCase):
    def test_backward_compat(self):
        base = pl.slippage_pct()
        self.assertEqual(pl.slippage_pct(None, None, None), base)
        self.assertEqual(pl.slippage_pct(1000, None), base)

    def test_sqrt_model(self):
        with patch.dict("os.environ", {"PAPER_SLIPPAGE_MODEL": "sqrt", "PAPER_SLIPPAGE_SQRT_C": "0.1"}):
            v = pl.slippage_pct(10_000, 100_000, 0.002)
            self.assertAlmostEqual(v, max(pl.slippage_pct(), 0.001 + 0.001 * math.sqrt(0.1)))
            self.assertGreaterEqual(pl.slippage_pct(1, 1e9, 0), pl.slippage_pct())
            self.assertGreater(pl.slippage_pct(100_000, 100_000, 0.002), v)

    def test_const_mode(self):
        with patch.dict("os.environ", {"PAPER_SLIPPAGE_MODEL": "const"}):
            self.assertEqual(pl.slippage_pct(10_000, 100_000, 0.01), pl.slippage_pct())


class MakerTests(unittest.TestCase):
    def test_touch_not_fill(self):
        r = pl.simulate_maker_entry(101, 100, [(0, 100), (5, 100.5)], 30)
        self.assertFalse(r["filled"])

    def test_below_bid_fills(self):
        r = pl.simulate_maker_entry(101, 100, [(1, 100.2), (7, 99.9)], 30, signal_ts=0)
        self.assertTrue(r["filled"])
        self.assertEqual((r["fill_price"], r["fill_time"]), (100.0, 7.0))

    def test_after_wait_not_fill(self):
        r = pl.simulate_maker_entry(101, 100, [(1, 100.2), (50, 99)], 30, signal_ts=0)
        self.assertFalse(r["filled"])

    def test_empty(self):
        self.assertFalse(pl.simulate_maker_entry(1, 1, [], 30)["filled"])

    def test_type_code(self):
        self.assertEqual(btp._ORDER_TYPE_CODES["LIMIT_MAKER"], 7)
        self.assertTrue(callable(btp.place_limit_maker_entry))


if __name__ == "__main__":
    unittest.main()
