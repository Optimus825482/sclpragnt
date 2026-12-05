"""Kalibrasyon merkezi (2026-12-05): `calibration_runs` yardımcıları, koşu kaydı,
uygula/geri al (etkin artefakt + önce/sonra), etki ölçümü ve uç yetkisi.

Gerçek `database` fonksiyonları bellek-içi sqlite üzerinde koşar
(`test_auto_paper_partial_fills_r1` deseni: `_run_db` yamalanır).
"""
import asyncio
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import calibration_runner as cr
from app import database, exit_calibration_mfe as ecm, meta_label as ml
from app.routers import calibration as calibration_routes

_SCHEMA = """
CREATE TABLE calibration_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  started_at REAL NOT NULL, finished_at REAL, status TEXT NOT NULL DEFAULT 'running',
  params TEXT, result TEXT, before_values TEXT, after_values TEXT,
  applied BOOLEAN NOT NULL DEFAULT 0, applied_at REAL, rolled_back_at REAL,
  n_samples INTEGER, note TEXT, triggered_by TEXT);
CREATE TABLE auto_paper_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, status TEXT,
  entry_price REAL, exit_price REAL, order_value_try REAL, pnl REAL, pnl_pct REAL,
  entry_time REAL, exit_time REAL, exit_reason TEXT, max_favorable_pct REAL, max_adverse_pct REAL,
  notification_score REAL, entry_atr15_pct REAL);
CREATE TABLE auto_paper_trade_diagnostics (trade_id INTEGER PRIMARY KEY, entry_evidence TEXT);
"""


class _Db:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    def add_trade(self, exit_time, pnl, *, order_value=100.0, mfe=None, score=None, entry_time=None,
                  atr=None, symbol="AAAUSDT", entry_price=1.0, exit_price=None, mae=None, evidence=None):
        cur = self.conn.execute(
            "INSERT INTO auto_paper_trades(symbol,status,entry_price,exit_price,order_value_try,pnl,pnl_pct,"
            "entry_time,exit_time,exit_reason,max_favorable_pct,max_adverse_pct,notification_score,entry_atr15_pct)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, "closed", entry_price, exit_price, order_value, pnl, pnl / order_value * 100.0,
             entry_time if entry_time is not None else exit_time - 600, exit_time, "tp", mfe, mae, score, atr),
        )
        if evidence is not None:
            self.conn.execute("INSERT INTO auto_paper_trade_diagnostics(trade_id, entry_evidence) VALUES(?,?)",
                              (cur.lastrowid, json.dumps(evidence)))
        self.conn.commit()


class _Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = _Db()
        self._orig = database._run_db

        async def runner(op):
            return op(self.db.conn)

        database._run_db = runner

    def tearDown(self):
        database._run_db = self._orig
        cr._TASKS.clear()
        self.db.conn.close()


class CalibrationRunsHelperTests(_Base):
    async def test_insert_finish_get_list(self):
        rid = await database.insert_calibration_run("exit_mfe", {"folds": 4}, triggered_by="admin", started_at=100.0)
        run = await database.get_calibration_run(rid)
        self.assertEqual("running", run["status"])
        self.assertEqual({"folds": 4}, run["params"])
        self.assertFalse(run["applied"])
        await database.finish_calibration_run(rid, "ok", result={"x": float("nan"), "k": 2.5}, n_samples=12,
                                              note="tamam", finished_at=101.0)
        run = await database.get_calibration_run(rid)
        self.assertEqual("ok", run["status"])
        self.assertEqual({"x": None, "k": 2.5}, run["result"])  # NaN → null
        self.assertEqual(12, run["n_samples"])
        rid2 = await database.insert_calibration_run("threshold", {}, started_at=200.0)
        self.assertEqual([rid2, rid], [r["id"] for r in await database.list_calibration_runs()])
        self.assertEqual([rid], [r["id"] for r in await database.list_calibration_runs(kind="exit_mfe")])

    async def test_invalid_kind_and_status_rejected(self):
        with self.assertRaises(ValueError):
            await database.insert_calibration_run("nope", {})
        rid = await database.insert_calibration_run("threshold", {})
        with self.assertRaises(ValueError):
            await database.finish_calibration_run(rid, "weird")

    async def test_apply_is_exclusive_per_kind(self):
        a = await database.insert_calibration_run("exit_mfe", {})
        b = await database.insert_calibration_run("exit_mfe", {})
        m = await database.insert_calibration_run("meta_label", {})
        for rid in (a, b, m):
            await database.finish_calibration_run(rid, "ok", result={})
        await database.mark_calibration_run_applied(a, "exit_mfe", {"k": 2.0}, {"k": 2.5}, applied_at=10.0)
        await database.mark_calibration_run_applied(m, "meta_label", {}, {}, applied_at=11.0)
        await database.mark_calibration_run_applied(b, "exit_mfe", {"k": 2.5}, {"k": 3.0}, applied_at=20.0)
        active = await database.list_calibration_runs(applied_only=True)
        self.assertEqual({b, m}, {r["id"] for r in active})
        ra = await database.get_calibration_run(a)
        self.assertEqual(10.0, ra["applied_at"])  # ilk uygulama anı korunur
        self.assertEqual({"k": 2.0}, ra["before_values"])

    async def test_fail_stale_running(self):
        rid = await database.insert_calibration_run("threshold", {})
        self.assertEqual(1, await database.fail_stale_calibration_runs())
        self.assertEqual("error", (await database.get_calibration_run(rid))["status"])


def _exit_rows_with_edge(n=48):
    """Erken tepe (MFE yüksek) + geri verilen çıkış → chandelier/TP1 kalibrasyonu OOS'ta kazanır."""
    rows = []
    for i in range(n):
        rows.append({"symbol": "AAAUSDT", "entry_price": 1.0, "exit_price": 0.995, "pnl_pct": -0.5,
                     "max_favorable_pct": 4.0, "max_adverse_pct": -1.0, "entry_atr15_pct": 1.0,
                     "entry_time": 1000.0 + i, "order_value_try": 100.0})
    return rows


class RunnerRecordsTests(_Base):
    async def test_exit_mfe_ok_and_rejected(self):
        with patch.object(database, "get_closed_auto_paper_trades_for_exit_calibration",
                          return_value=_exit_rows_with_edge()):
            rid = await cr.start_run("exit_mfe", {"folds": 4}, triggered_by="admin")
            await cr._TASKS["exit_mfe"]
        run = await database.get_calibration_run(rid)
        self.assertEqual("ok", run["status"])
        self.assertTrue(run["result"]["accepted"])
        self.assertEqual(48, run["n_samples"])
        self.assertEqual("admin", run["triggered_by"])

        with patch.object(database, "get_closed_auto_paper_trades_for_exit_calibration", return_value=[]):
            rid2 = await cr.start_run("exit_mfe", {})
            await cr._TASKS["exit_mfe"]
        run2 = await database.get_calibration_run(rid2)
        self.assertEqual("rejected", run2["status"])
        self.assertIn("yetersiz", run2["note"])

    async def test_error_is_recorded(self):
        async def boom(_params):
            raise RuntimeError("patladı")

        with patch.dict(cr._COMPUTE, {"threshold": boom}):
            rid = await cr.start_run("threshold", {})
            await cr._TASKS["threshold"]
        run = await database.get_calibration_run(rid)
        self.assertEqual("error", run["status"])
        self.assertIn("patladı", run["note"])

    async def test_one_run_per_kind(self):
        gate = asyncio.Event()

        async def slow(_params):
            await gate.wait()
            return "ok", {}, 0, None

        with patch.dict(cr._COMPUTE, {"threshold": slow}):
            await cr.start_run("threshold", {})
            with self.assertRaises(cr.CalibrationError) as ctx:
                await cr.start_run("threshold", {})
            self.assertEqual(409, ctx.exception.status_code)
            gate.set()
            await cr._TASKS["threshold"]

    async def test_threshold_from_db_trades(self):
        base = 1_700_000_000.0
        for i in range(120):
            score = 60 + (i % 8) * 5
            pnl = (1.5 if score >= 80 else -1.0) + 0.1 * ((i * 7) % 5 - 2)
            evidence = {"scan": {"super_score": score}} if i % 2 else None
            self.db.add_trade(base + i * 600, pnl, entry_time=base + i * 600 - 300,
                              score=None if i % 2 else score, evidence=evidence)
        rid = await cr.start_run("threshold", {"grid": "60:95:5"})
        await cr._TASKS["threshold"]
        run = await database.get_calibration_run(rid)
        self.assertEqual("ok", run["status"], run["note"])
        self.assertEqual(120, run["n_samples"])
        res = run["result"]
        self.assertGreaterEqual(res["recommended_threshold"], 80.0)
        self.assertIn("dsr", res)
        self.assertIn("pbo", res)
        with self.assertRaises(cr.CalibrationError):
            await cr.apply_run(rid)  # eşik doğrulama yalnız rapor

    async def test_bad_params_rejected(self):
        with self.assertRaises(cr.CalibrationError) as ctx:
            await cr.start_run("threshold", {"grid": "abc"})
        self.assertEqual(400, ctx.exception.status_code)
        with self.assertRaises(cr.CalibrationError):
            await cr.start_run("bogus", {})


def _model(intercept=0.3):
    n = len(ml.FEATURE_NAMES)
    return {"version": 1, "feature_names": list(ml.FEATURE_NAMES), "mean": [0.0] * n, "scale": [1.0] * n,
            "coef": [0.0] * n, "intercept": intercept, "trained_at": "2026-12-05T00:00:00", "n": 400,
            "oos": {"precision": 0.6, "net_all": 1.0, "net_selected": 2.0}}


class ApplyRollbackTests(_Base):
    async def _ok_exit_run(self, k, tp1=1.5):
        rid = await database.insert_calibration_run("exit_mfe", {})
        await database.finish_calibration_run(
            rid, "ok", result={"accepted": True, "global": {"k": k, "tp1_atr": tp1}, "symbols": {}, "n_trades": 50})
        return rid

    async def test_apply_and_rollback_exit(self):
        env_k = ecm.env_default_k()
        with patch.object(ecm, "CALIBRATION_PATH", ecm.CALIBRATION_PATH.with_name("__yok__.json")):
            a = await self._ok_exit_run(3.0)
            res = await cr.apply_run(a)
            self.assertEqual(env_k, res["before"]["active_k"])
            self.assertEqual("default", res["before"]["source"])
            self.assertEqual(3.0, ecm.k_for("XUSDT"))
            self.assertEqual(1.5, ecm.tp1_atr_for("XUSDT"))
            self.assertEqual("db", ecm.active_source())
            run = await database.get_calibration_run(a)
            self.assertTrue(run["applied"])
            self.assertIsNotNone(run["applied_at"])
            self.assertEqual(3.0, run["after_values"]["k"])
            self.assertIsNone(run["before_values"]["k"])

            b = await self._ok_exit_run(2.5, tp1=1.0)
            await cr.apply_run(b)
            self.assertEqual(2.5, ecm.k_for(None))
            self.assertEqual(3.0, (await database.get_calibration_run(b))["before_values"]["active_k"])
            with self.assertRaises(cr.CalibrationError):
                await cr.apply_run(b)  # zaten etkin

            rb = await cr.rollback_run(b)
            self.assertEqual(a, rb["restored_run_id"])
            self.assertEqual(3.0, ecm.k_for(None))
            run_b = await database.get_calibration_run(b)
            self.assertFalse(run_b["applied"])
            self.assertIsNotNone(run_b["rolled_back_at"])
            self.assertTrue((await database.get_calibration_run(a))["applied"])

            rb2 = await cr.rollback_run(a)
            self.assertIsNone(rb2["restored_run_id"])
            self.assertEqual(env_k, ecm.k_for(None))  # dosya yedeği yok → env varsayılanı
            with self.assertRaises(cr.CalibrationError):
                await cr.rollback_run(a)

            # Açılışta yeniden kurulum
            await cr.apply_run(b)
            ecm.set_active_override(None, clear=True)
            loaded = await cr.load_active_artifacts()
            self.assertEqual(b, loaded["exit_mfe"])
            self.assertEqual(2.5, ecm.k_for(None))

    async def test_rejected_run_cannot_be_applied(self):
        rid = await database.insert_calibration_run("exit_mfe", {})
        await database.finish_calibration_run(rid, "rejected", result={"accepted": False})
        with self.assertRaises(cr.CalibrationError):
            await cr.apply_run(rid)

    async def test_apply_meta_label_model(self):
        with patch.object(ml, "MODEL_PATH", ml.MODEL_PATH.with_name("__yok__.json")), \
                patch.dict("os.environ", {"META_LABEL_MODEL_PATH": ""}):
            self.assertIsNone(ml.load_model())
            rid = await database.insert_calibration_run("meta_label", {})
            await database.finish_calibration_run(rid, "ok", result={"status": "ok", "model": _model()})
            res = await cr.apply_run(rid)
            self.assertFalse(res["before"]["present"])
            self.assertTrue(res["after"]["present"])
            self.assertIsNotNone(ml.load_model())
            self.assertIsNotNone(ml.predict_proba({}))
            await cr.rollback_run(rid)
            self.assertIsNone(ml.load_model())

    async def test_meta_label_runner_rejects_small_sample(self):
        async def rows():
            return []

        from scripts import train_meta_label as tml
        with patch.object(tml, "load_db_rows", rows):
            rid = await cr.start_run("meta_label", {"min_n": 50})
            await cr._TASKS["meta_label"]
        run = await database.get_calibration_run(rid)
        self.assertEqual("rejected", run["status"])
        self.assertIsNone(run["result"]["model"])


class ImpactTests(_Base):
    def test_metrics_and_drawdown(self):
        trades = [{"pnl": 2.0, "order_value_try": 100.0, "max_favorable_pct": 4.0},
                  {"pnl": -3.0, "order_value_try": 100.0, "max_favorable_pct": 1.0},
                  {"pnl": 1.0, "order_value_try": 100.0, "max_favorable_pct": None}]
        m = cr.trade_metrics(trades)
        self.assertEqual(3, m["n"])
        self.assertAlmostEqual(66.67, m["win_rate_pct"], places=2)
        self.assertAlmostEqual(0.0, m["avg_net_pnl_pct"], places=6)
        self.assertEqual(0.0, m["total_net_pnl_try"])
        self.assertEqual(3.0, m["max_drawdown_try"])
        # capture: 2/4=0.5, -3/1 → -2 (kırpılır) → ort -0.75
        self.assertAlmostEqual(-75.0, m["avg_mfe_capture_pct"], places=2)
        self.assertTrue(m["insufficient"])

    def test_significance(self):
        import numpy as np
        rng = np.random.default_rng(1)
        before = list(rng.normal(-0.5, 0.5, 60))
        after = list(rng.normal(0.5, 0.5, 60))
        s = cr.significance(before, after)
        self.assertEqual("anlamlı iyileşme", s["verdict"])
        self.assertLess(s["p_value"], 0.05)
        self.assertGreater(s["ci_low"], 0)
        small = cr.significance(before[:5], after[:5])
        self.assertEqual("örneklem yetersiz", small["verdict"])
        self.assertTrue(small["insufficient"])

    async def test_impact_before_after_windows(self):
        t0 = 1_800_000_000.0
        day = 86400.0
        for i in range(40):  # önce: kayıplar
            self.db.add_trade(t0 - day * 6 + i * 3600, -1.0, mfe=2.0)
        for i in range(40):  # sonra: kazançlar
            self.db.add_trade(t0 + 60 + i * 3600, 1.0, mfe=2.0)
        self.db.add_trade(t0 - day * 10, 50.0)  # pencere dışı
        rid = await database.insert_calibration_run("exit_mfe", {})
        await database.finish_calibration_run(rid, "ok", result={"accepted": True, "global": {"k": 3.0}})
        await database.mark_calibration_run_applied(rid, "exit_mfe", {"k": 2.0}, {"k": 3.0}, applied_at=t0)
        out = await cr.compute_impact(window_days=7, now=t0 + 8 * day)
        self.assertEqual(1, len(out["runs"]))
        item = out["runs"][0]
        self.assertEqual(40, item["before"]["n"])
        self.assertEqual(40, item["after"]["n"])
        self.assertEqual(0.0, item["before"]["win_rate_pct"])
        self.assertEqual(100.0, item["after"]["win_rate_pct"])
        self.assertEqual(80.0, item["diff"]["total_net_pnl_try"])
        self.assertTrue(item["window"]["after_complete"])
        self.assertEqual("anlamlı iyileşme", item["significance"]["verdict"])

        # N işlem modu + pencere henüz dolmamış
        out2 = await cr.compute_impact(n_trades=10, now=t0 + day)
        it2 = out2["runs"][0]
        self.assertEqual(10, it2["before"]["n"])
        self.assertEqual(10, it2["after"]["n"])
        self.assertTrue(it2["before"]["insufficient"])
        self.assertEqual("örneklem yetersiz", it2["significance"]["verdict"])

    async def test_after_window_capped_by_rollback(self):
        t0 = 1_800_000_000.0
        for i in range(10):
            self.db.add_trade(t0 + 60 + i * 3600, 1.0)
        rid = await database.insert_calibration_run("exit_mfe", {})
        await database.finish_calibration_run(rid, "ok", result={"accepted": True, "global": {"k": 3.0}})
        await database.mark_calibration_run_applied(rid, "exit_mfe", {}, {}, applied_at=t0)
        await database.mark_calibration_run_rolled_back(rid, rolled_back_at=t0 + 3 * 3600)
        out = await cr.compute_impact(window_days=7, now=t0 + 30 * 86400)
        item = out["runs"][0]
        self.assertEqual(3, item["after"]["n"])
        self.assertFalse(item["window"]["after_complete"])


class EndpointAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_admin_rejected_everywhere(self):
        deny = HTTPException(status_code=403, detail="Yönetici gerekli")
        with patch("app.api_common.require_admin", side_effect=deny):
            calls = [
                calibration_routes.start_calibration_run(object(), calibration_routes.CalibrationRunPayload(kind="threshold")),
                calibration_routes.list_calibration_runs(object()),
                calibration_routes.apply_calibration_run(object(), 1),
                calibration_routes.rollback_calibration_run(object(), 1),
                calibration_routes.get_calibration_impact(object()),
            ]
            for coro in calls:
                with self.assertRaises(HTTPException) as ctx:
                    await coro
                self.assertEqual(403, ctx.exception.status_code)

    async def test_admin_errors_map_to_http(self):
        with patch("app.api_common.require_admin", return_value={"username": "admin", "role": "admin"}), \
                patch.object(database, "get_calibration_run", return_value=None):
            with self.assertRaises(HTTPException) as ctx:
                await calibration_routes.apply_calibration_run(object(), 99)
            self.assertEqual(404, ctx.exception.status_code)
            with self.assertRaises(HTTPException) as ctx:
                await calibration_routes.start_calibration_run(
                    object(), calibration_routes.CalibrationRunPayload(kind="bogus"))
            self.assertEqual(400, ctx.exception.status_code)

    async def test_list_strips_model_coefficients(self):
        run = {"id": 1, "kind": "meta_label", "status": "ok", "applied": False,
               "result": {"status": "ok", "model": _model()}}
        with patch("app.api_common.require_admin", return_value={"role": "admin"}), \
                patch.object(database, "list_calibration_runs", return_value=[run]):
            body = await calibration_routes.list_calibration_runs(object())
        self.assertNotIn("coef", body["runs"][0]["result"]["model"])
        self.assertIn("exit_mfe", body["current"])
        self.assertEqual([], body["running"])


if __name__ == "__main__":
    unittest.main()
