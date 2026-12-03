"""Unit tests for M5 Bollinger Squeeze + Stoch RSI Reset autonomous paper engine."""

import asyncio
import os
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import database, m5_squeeze_paper  # noqa: E402


def _make_sqlite_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    m5_squeeze_paper.ensure_schema(conn)
    return conn


def _make_synthetic_squeeze_bars() -> list[dict]:
    """Önce yatay, sonra sert ralli (BB genişleme), sonra yatay daralma ve hafif geri çekilme + dönüş."""
    base_t = 1_700_000_000 - (1_700_000_000 % 86400) + 3600
    closes = []
    # 90 bar yatay taban (~100)
    for i in range(90):
        closes.append(100.0 + ((i % 4) - 1.5) * 0.1)
    # 15 bar sert ralli (100 -> 112) => BB genişler, MACD > 0, SMA7 > SMA20 > SMA99
    for i in range(15):
        closes.append(100.0 + (i + 1) * 0.8)
    # 20 bar dar yatay-hafif yukarı sıkışma (112.0 -> 112.2) => BB daralır, SMA7 >= SMA20 > SMA99 korunur
    for i in range(20):
        closes.append(112.0 + (0.05 if i % 2 == 0 else -0.02) + i * 0.01)
    # Son 3 barda hafif toparlanma
    closes.extend([112.25, 112.30, 112.40])

    bars = []
    for idx, c in enumerate(closes):
        bars.append(
            {
                "t": base_t + idx * 300,
                "o": c - 0.05,
                "h": c + 0.15,
                "l": c - 0.15,
                "c": c,
                "qv": 50_000.0 if idx >= 90 else 10_000.0,
            }
        )
    return bars


class M5SqueezeEvaluatorTests(unittest.TestCase):
    def test_evaluate_detects_squeeze_and_signal_or_watch(self):
        bars = _make_synthetic_squeeze_bars()
        # Son 10 barda en az birinde SIGNAL veya WATCH/SQUEEZE yakalamalı
        stages = []
        for end in range(len(bars) - 8, len(bars) + 1):
            ev = m5_squeeze_paper.evaluate_m5_squeeze(bars[:end])
            if ev:
                stages.append(ev["stage"])
        assert len(stages) >= 1
        assert any(s in ("SIGNAL", "WATCH", "SQUEEZE") for s in stages)


class M5SqueezePaperLifecycleTests(unittest.TestCase):
    def test_record_signal_update_and_report(self):
        conn = _make_sqlite_conn()
        now = time.time()
        ev = {
            "stage": "SIGNAL",
            "signal_bar_ts": int(now) - 300,
            "price": 44.0,
            "sma7": 43.7,
            "sma20": 43.3,
            "sma99": 40.2,
            "bb_upper": 44.5,
            "bb_lower": 42.4,
            "bb_width_pct": 2.1,
            "max_bb_width_pct": 5.2,
            "vwap": 41.0,
            "vwap_dist_pct": 7.3,
            "macd_line": 0.75,
            "macd_hist": 0.05,
            "stoch_k": 28.0,
            "stoch_d": 21.0,
        }

        status = m5_squeeze_paper._record_signal(conn, "TRUMPTRY", ev, now)
        assert status == "opened"

        # Aynı sinyal tekrar gelirse duplicate
        assert m5_squeeze_paper._record_signal(conn, "TRUMPTRY", ev, now) == "duplicate"

        # Farklı bar'da aynı sembol gelirse already_open bloklanır
        ev2 = {**ev, "signal_bar_ts": ev["signal_bar_ts"] + 300}
        assert m5_squeeze_paper._record_signal(conn, "TRUMPTRY", ev2, now + 300) == "blocked:already_open"

        # Fiyat +%4 hedefe ulaşırsa TP ile kapanmalı
        tp_bar = [{"t": int(now), "o": 45.0, "h": 46.5, "l": 44.8, "c": 46.2, "qv": 100_000.0}]
        m5_squeeze_paper._update_open_positions(conn, None, {"TRUMPTRY": tp_bar}, now + 600)

        row = dict(
            conn.execute("SELECT * FROM m5_squeeze_paper WHERE symbol='TRUMPTRY' AND status='closed'").fetchone()
        )
        assert row["exit_reason"] == "take_profit_4pct"
        assert row["net_pnl_pct"] > 3.0

        async def run_report():
            async def fake_run_db(fn):
                return fn(conn)

            with (
                mock.patch.object(database, "_run_db", fake_run_db),
                mock.patch.object(database, "_get_reports_baseline_sync", return_value=0.0),
            ):
                rep = await m5_squeeze_paper.report()
                mon = await m5_squeeze_paper.monitor_snapshot(None)
                return rep, mon

        rep, mon = asyncio.run(run_report())
        assert rep["summary"]["opened"] == 1
        assert rep["summary"]["closed"] == 1
        assert rep["summary"]["blocked"] == 1
        assert rep["summary"]["wins"] == 1
        assert mon["summary"]["open_count"] == 0
        conn.close()
