"""/api/reports/meta-label-status — sinyal filtre modeli hazırlık raporu (2026-12-05).

Sahte sqlite bağlantısıyla `database._run_db` yamalanır; admin kapısı repodaki
yerleşik desenle (`app.api_common.require_admin`) taklit edilir.
"""
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import database
from app import meta_label
from app.routers import reports


def _make_conn(rows):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE auto_paper_trades (id INTEGER PRIMARY KEY, status TEXT, pnl REAL,"
        " entry_time REAL, exit_time REAL)"
    )
    conn.execute("CREATE TABLE auto_paper_trade_diagnostics (trade_id INTEGER PRIMARY KEY, entry_evidence TEXT)")
    for i, (status, pnl, exit_time, evidence) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO auto_paper_trades(id,status,pnl,entry_time,exit_time) VALUES(?,?,?,?,?)",
            (i, status, pnl, exit_time - 600, exit_time),
        )
        if evidence is not None:
            conn.execute(
                "INSERT INTO auto_paper_trade_diagnostics(trade_id, entry_evidence) VALUES(?,?)",
                (i, json.dumps(evidence)),
            )
    conn.commit()
    return conn


class MetaLabelStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        now = time.time()
        old = now - 30 * 86400
        scan = {"scan": {"super_score": 85, "family_count": 3}}
        scored = {"scan": {"super_score": 90, "meta_prob": 0.61}}
        self.conn = _make_conn([
            ("closed", 12.5, now - 3600, scan),       # son 7 gün, kullanılabilir, kazanç
            ("closed", -4.0, now - 7200, scored),     # son 7 gün, kullanılabilir + shadow skorlu
            ("closed", -1.0, old, scan),              # eski, kullanılabilir
            ("closed", 3.0, now - 1800, None),        # diagnostics yok → kullanılamaz
            ("closed", 2.0, now - 1800, {"scan": {}}),  # boş scan → kullanılamaz
            ("open", None, now, scan),                # açık → sayılmaz
        ])
        self._orig = database._run_db

        async def runner(op):
            return op(self.conn)

        database._run_db = runner
        self._admin = patch("app.api_common.require_admin", return_value={"role": "admin"})
        self._admin.start()

    def tearDown(self):
        self._admin.stop()
        database._run_db = self._orig
        self.conn.close()

    async def test_counts_progress_and_eta(self):
        with patch.dict("os.environ", {"META_LABEL_MIN_TRAIN": "10", "META_LABEL_MODE": "shadow"}), \
                patch.object(meta_label, "load_model", return_value=None):
            body = await reports.get_meta_label_status(object())
        self.assertEqual(5, body["closed_trades"])
        self.assertEqual(3, body["usable_trades"])
        self.assertEqual(10, body["target"])
        self.assertEqual(7, body["remaining"])
        self.assertEqual(30.0, body["progress_pct"])
        self.assertFalse(body["ready"])
        self.assertEqual(3, body["wins"])
        self.assertEqual(2, body["losses"])
        self.assertAlmostEqual((12.5 - 4.0 - 1.0 + 3.0 + 2.0) / 5, body["avg_net_pnl"], places=4)
        self.assertEqual(1, body["shadow_scored"])
        self.assertEqual(2, body["usable_last_7d"])
        self.assertEqual(4, body["closed_last_7d"])
        # 2 kullanılabilir / 7 gün → 7 kalan için 24.5 gün
        self.assertEqual(24.5, body["eta_days"])
        self.assertEqual("shadow", body["mode"])
        self.assertFalse(body["model_present"])
        self.assertIsNone(body["model"])
        self.assertIn("exit_calibration", body)

    async def test_default_target_is_300_and_model_metadata(self):
        model = {"version": 1, "feature_names": ["a", "b"], "trained_at": "2026-12-01", "n": 320,
                 "oos": {"precision": 0.6}, "coef": [0, 0], "mean": [0, 0], "scale": [1, 1], "intercept": 0}
        with patch.dict("os.environ", {}, clear=False), patch.object(meta_label, "load_model", return_value=model):
            import os
            os.environ.pop("META_LABEL_MIN_TRAIN", None)
            body = await reports.get_meta_label_status(object())
        self.assertEqual(300, body["target"])
        self.assertTrue(body["model_present"])
        self.assertEqual(320, body["model"]["n"])
        self.assertEqual(2, body["model"]["feature_count"])

    async def test_ready_when_target_reached(self):
        with patch.dict("os.environ", {"META_LABEL_MIN_TRAIN": "3"}), \
                patch.object(meta_label, "load_model", return_value=None):
            body = await reports.get_meta_label_status(object())
        self.assertTrue(body["ready"])
        self.assertEqual(0, body["remaining"])
        self.assertEqual(0.0, body["eta_days"])
        self.assertEqual(100.0, body["progress_pct"])


class MetaLabelStatusAdminGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_admin_is_rejected(self):
        with patch("app.api_common.require_admin",
                   side_effect=HTTPException(status_code=403, detail="Yönetici gerekli")):
            with self.assertRaises(HTTPException) as ctx:
                await reports.get_meta_label_status(object())
        self.assertEqual(403, ctx.exception.status_code)


if __name__ == "__main__":
    unittest.main()
