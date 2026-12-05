import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from app import validation_stats as vs


class ValidationStatsTests(unittest.TestCase):
    def test_psr_normal_zero_benchmark(self):
        self.assertAlmostEqual(vs.probabilistic_sharpe_ratio(0.0, 0.0, 0.0, 3.0, 100), 0.5)
        # sr=0.1, n=101 -> z=1.0/sqrt(1+0.005)=0.9975 -> ~0.8407
        self.assertAlmostEqual(vs.probabilistic_sharpe_ratio(0.1, 0.0, 0.0, 3.0, 101), 0.8407, places=3)

    def test_dsr_decreases_with_trials(self):
        a = vs.deflated_sharpe_ratio(0.3, 1, 0, 3, 250, 0.01)
        b = vs.deflated_sharpe_ratio(0.3, 100, 0, 3, 250, 0.01)
        self.assertGreater(a, b)

    def test_norm_ppf(self):
        self.assertAlmostEqual(vs._norm_ppf(0.975), 1.959964, places=4)

    def test_pbo_random_high_dominant_low(self):
        rng = np.random.default_rng(1)
        rnd = rng.normal(0, 1, (400, 20))
        self.assertGreater(vs.pbo_cscv(rnd, 8)["pbo"], 0.35)
        dom = rng.normal(0, 1, (400, 10))
        dom[:, 3] += 2.0
        self.assertLess(vs.pbo_cscv(dom, 8)["pbo"], 0.05)

    def test_psi(self):
        rng = np.random.default_rng(2)
        a = rng.normal(0, 1, 5000)
        self.assertLess(vs.psi(a, rng.normal(0, 1, 5000)), 0.05)
        self.assertGreater(vs.psi(a, rng.normal(1.5, 1, 5000)), 0.2)

    def test_purged_kfold_no_overlap(self):
        s = np.arange(100.0)
        e = s + 3
        for tr, te in vs.purged_kfold_indices(s, e, 5, 0.02):
            t0, t1 = s[te].min(), e[te].max()
            self.assertFalse(((s[tr] <= t1) & (e[tr] >= t0)).any())
            self.assertEqual(len(set(tr) & set(te)), 0)

    def test_walk_forward_chronological(self):
        for tr, te in vs.walk_forward_splits(100, 4, embargo=2):
            self.assertLess(tr.max() + 2, te.min() + 1)


class ThresholdScriptTests(unittest.TestCase):
    def test_synthetic_csv(self):
        from scripts import validate_thresholds as vt
        rng = np.random.default_rng(3)
        n = 600
        score = rng.uniform(50, 100, n)
        pnl = rng.normal(0, 1, n)
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write("time,score,net_pnl_pct\n")
            for i in range(n):
                f.write(f"{i},{score[i]},{pnl[i]}\n")
        try:
            r = vt.evaluate(vt.load_csv(f.name), [60, 70, 80, 90])
            self.assertEqual(r["n_trials"], 4)
            self.assertTrue(0 <= r["dsr"] <= 1)
            self.assertEqual(vt.main([f.name, "--grid", "60:90:10"]), 0)
        finally:
            os.unlink(f.name)


class PromotionStatsGateTests(unittest.TestCase):
    def _flow(self, stats):
        import app.database as database
        from app.promotion import PromotionPipeline
        b = PromotionPipeline()

        async def fset(k, v):
            pass

        async def fget(k, d=None):
            return d

        async def flow():
            await b.register("S")
            await b.promote("S", shadow_observations=500)
            return await b.promote("S", walk_forward_pass=True, stats=stats)

        with patch.object(database, "get_llm_setting", new=fget), \
             patch.object(database, "set_llm_setting", new=fset):
            return asyncio.run(flow()), b

    def test_missing_stats_keeps_behavior(self):
        r, b = self._flow(None)
        self.assertTrue(r["advanced"])
        self.assertEqual(b.status()["S"]["evidence"]["stats_gate"], "dsr_unavailable")

    def test_low_dsr_blocks(self):
        r, _ = self._flow({"dsr": 0.5, "oos_net_pnl": 1, "pbo": 0.1})
        self.assertFalse(r["advanced"])

    def test_negative_pnl_and_high_pbo_block(self):
        self.assertFalse(self._flow({"dsr": 0.99, "oos_net_pnl": -1, "pbo": 0.1})[0]["advanced"])
        self.assertFalse(self._flow({"dsr": 0.99, "oos_net_pnl": 1, "pbo": 0.8})[0]["advanced"])

    def test_good_stats_pass(self):
        self.assertTrue(self._flow({"dsr": 0.99, "oos_net_pnl": 1, "pbo": 0.2})[0]["advanced"])


class DriftTests(unittest.TestCase):
    def test_execution(self):
        from app import drift_monitor as dm
        bad = [{"notification_expected_price": 100, "entry_price": 100.2}] * 5  # 20 bps
        ok = [{"notification_expected_price": 100, "entry_price": 100.01}] * 5  # 1 bps
        self.assertTrue(dm.execution_drift(bad, 0.00025)["alert"])
        self.assertFalse(dm.execution_drift(ok, 0.00025)["alert"])
        self.assertFalse(dm.execution_drift([], 0.00025)["available"])

    def test_psi_and_perf(self):
        from app import drift_monitor as dm
        rng = np.random.default_rng(4)
        self.assertTrue(dm.score_psi(rng.normal(80, 3, 300), rng.normal(90, 3, 100))["alert"])
        self.assertFalse(dm.score_psi(rng.normal(80, 3, 300), rng.normal(80, 3, 100))["alert"])
        ref = list(rng.normal(0.2, 1, 300))
        self.assertTrue(dm.performance_drift([-3.0] * 30, ref)["alert"])
        self.assertFalse(dm.performance_drift([0.5] * 30, ref)["alert"])


if __name__ == "__main__":
    unittest.main()
