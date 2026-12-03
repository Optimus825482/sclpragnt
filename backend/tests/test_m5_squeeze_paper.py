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

        # Fiyat +%12 hedefe ulaşırsa TP ile kapanmalı
        tp_bar = [{"t": int(now), "o": 45.0, "h": 50.0, "l": 44.8, "c": 49.5, "qv": 100_000.0}]
        m5_squeeze_paper._update_open_positions(conn, None, {"TRUMPTRY": tp_bar}, now + 600)

        row = dict(
            conn.execute("SELECT * FROM m5_squeeze_paper WHERE symbol='TRUMPTRY' AND status='closed'").fetchone()
        )
        assert row["exit_reason"] == "take_profit_12pct"
        assert row["net_pnl_pct"] > 10.0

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
        assert "learning" in rep
        assert rep["learning"]["m5_evaluations"] == 0
        assert mon["summary"]["open_count"] == 0
        conn.close()


class M5SqueezePortfolioSyncTests(unittest.TestCase):
    def test_open_position_bypass_gates_and_manage_skip(self):
        from app.analyzer import ScalpAnalyzer

        market = mock.MagicMock()
        market.get_ut_kline.return_value = {}
        market.get_ticker.return_value = {"last_price": 50.0, "timestamp": time.time() * 1000}
        analyzer = ScalpAnalyzer(market)
        # Mevcut portföy doluymuş gibi 5 pozisyon koy (gate normalde max_open'a takılırdı)
        for idx in range(5):
            analyzer.positions[f"COIN{idx}TRY"] = {"symbol": f"COIN{idx}TRY", "strategy": "CHAT_PREDICTION"}

        committed = {}

        async def fake_load_positions():
            return dict(analyzer.positions)

        async def fake_wallet_balance(asset):
            return 10_000.0

        async def fake_commit_open(symbol, asset, cash_amount, asset_amount, pos, sig, *, bypass_max_open=False):
            committed["symbol"] = symbol
            committed["bypass_max_open"] = bypass_max_open
            committed["strategy"] = pos.get("strategy")

        async def run_test():
            with (
                mock.patch.object(database, "load_positions", fake_load_positions),
                mock.patch.object(database, "get_wallet_balance", fake_wallet_balance),
                mock.patch.object(database, "commit_open_position", fake_commit_open),
            ):
                res = await analyzer.open_position_bypass_gates(
                    "TRUMPTRY",
                    44.0,
                    strat_name="M5_SQUEEZE",
                    order_value=1000.0,
                    stop_price=43.0,
                    take_profit=45.8,
                )
                manage_res = await analyzer._manage_open_position("TRUMPTRY", 43.5, "M5_SQUEEZE")
                return res, manage_res

        res, manage_res = asyncio.run(run_test())
        assert res["action"] == "BUY_SIGNAL"
        assert committed["symbol"] == "TRUMPTRY"
        assert committed["bypass_max_open"] is True
        assert committed["strategy"] == "M5_SQUEEZE"
        assert "TRUMPTRY" in analyzer.positions
        assert manage_res is None

    def test_sync_with_analyzer_open_tp_and_manual_close(self):
        conn = _make_sqlite_conn()
        conn.execute(
            """CREATE TABLE positions (
                symbol TEXT PRIMARY KEY,
                stop_price DOUBLE PRECISION,
                breakeven_hit BOOLEAN,
                peak_price DOUBLE PRECISION,
                strategy TEXT
            )"""
        )
        now = time.time()

        class FakeAnalyzer:
            def __init__(self):
                self.positions = {}
                self.closed_calls = []

            async def open_position_bypass_gates(self, symbol, entry_price, **kwargs):
                self.positions[symbol] = {
                    "symbol": symbol,
                    "strategy": kwargs.get("strat_name", "M5_SQUEEZE"),
                    "stop_price": kwargs.get("stop_price"),
                    "take_profit": kwargs.get("take_profit"),
                }
                return {
                    "action": "BUY_SIGNAL",
                    "symbol": symbol,
                    "price": entry_price * 1.0003,
                    "order_value_try": kwargs.get("order_value", 1000.0),
                }

            async def close_position(self, symbol, price, reason):
                self.closed_calls.append((symbol, price, reason))
                self.positions.pop(symbol, None)
                return {"symbol": symbol, "reason": reason}

        analyzer = FakeAnalyzer()
        sig = {
            "symbol": "NIGHTTRY",
            "stage": "SIGNAL",
            "signal_bar_ts": int(now) - 300,
            "price": 2.60,
            "sma7": 2.58,
            "sma20": 2.55,
            "sma99": 2.40,
            "bb_upper": 2.65,
            "bb_lower": 2.52,
            "bb_width_pct": 2.2,
            "max_bb_width_pct": 5.0,
            "vwap": 2.45,
            "vwap_dist_pct": 6.1,
            "macd_line": 0.04,
            "macd_hist": 0.005,
            "stoch_k": 24.0,
            "stoch_d": 18.0,
        }

        async def fake_run_db(fn):
            return fn(conn)

        async def run_flow():
            with mock.patch.object(database, "_run_db", fake_run_db):
                # 1. Açılış
                await m5_squeeze_paper._sync_with_analyzer(analyzer, None, [sig], {}, now)
                assert "NIGHTTRY" in analyzer.positions
                row_open = dict(conn.execute("SELECT * FROM m5_squeeze_paper WHERE symbol='NIGHTTRY'").fetchone())
                assert row_open["status"] == "open"
                assert row_open["portfolio_synced"] == 1

                # 2. TP (+%12) ile kapanış
                tp_bar = [{"t": int(now), "o": 2.65, "h": 2.95, "l": 2.64, "c": 2.92, "qv": 50_000.0}]
                await m5_squeeze_paper._sync_with_analyzer(analyzer, None, [], {"NIGHTTRY": tp_bar}, now + 60)
                assert "NIGHTTRY" not in analyzer.positions
                assert len(analyzer.closed_calls) == 1
                assert analyzer.closed_calls[0][2] == "m5_squeeze_take_profit_12pct"

                # 3. İkinci sinyal açılıp UI'dan manuel kapatılırsa senkronlanmalı
                sig2 = {
                    **sig,
                    "symbol": "AVAXTRY",
                    "signal_bar_ts": int(now) - 600,
                    "price": 500.0,
                    "bb_lower": 490.0,
                    "sma20": 492.0,
                }
                await m5_squeeze_paper._sync_with_analyzer(analyzer, None, [sig2], {}, now + 120)
                assert "AVAXTRY" in analyzer.positions
                # Kullanıcı UI'dan kapattı -> analyzer.positions'tan silindi
                analyzer.positions.pop("AVAXTRY", None)
                await m5_squeeze_paper._sync_with_analyzer(analyzer, None, [], {}, now + 180)
                row_manual = dict(conn.execute("SELECT * FROM m5_squeeze_paper WHERE symbol='AVAXTRY'").fetchone())
                assert row_manual["status"] == "closed"
                assert row_manual["exit_reason"] == "manual_close"

        asyncio.run(run_flow())
        conn.close()
