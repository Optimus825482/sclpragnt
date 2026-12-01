"""Birim testleri: A5 Çoklu-Faktör (1h) + W4 Geniş Elastik Maker Otonom Paper Motoru."""

import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import a5_multi_factor_paper as a5  # noqa: E402
from app import database  # noqa: E402


def _make_bars(
    closes: list[float],
    *,
    start_t: int = 1_700_000_000,
    tr: float = 0.60,
    hi_bump: float = 0.004,
    lo_drop: float = 0.004,
) -> list[dict]:
    bars = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c * 0.998
        h = max(o, c) * (1.0 + hi_bump)
        l = min(o, c) * (1.0 - lo_drop)
        qv = 100_000.0
        bars.append(
            {
                "t": start_t + i * 3600,
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "qv": qv,
                "tb": qv * tr,
                "tr": tr,
            }
        )
    return bars


def test_evaluate_a5_signals_requires_at_least_two_votes():
    # 30 barlı yükselen BTC serisi; son barda %1.2 kırılım
    btc_closes = [100.0 + i * 0.1 for i in range(29)] + [104.2]
    btc_bars = _make_bars(btc_closes, tr=0.60)

    # 8 sembol: 6 tanesi pozitif (breadth >= 55%), ALT6TRY ret_4h ~+2.5% ile fut_squeeze'e uyar
    bars_by_sym = {}
    for idx in range(7):
        base = [10.0 + i * 0.02 for i in range(29)] + [10.8 + idx * 0.01]
        bars_by_sym[f"ALT{idx}TRY"] = _make_bars(base, tr=0.60)
    # ALT6TRY son 4 barda ~+2.5% yükselişle [-3%, +4%] bandında kalsın
    bars_by_sym["ALT6TRY"] = _make_bars([10.0 + i * 0.01 for i in range(29)] + [10.50], tr=0.60)

    # Zayıf sembol (yalnız 0 veya 1 oy almalı)
    weak = [10.0] * 29 + [9.95]
    bars_by_sym["WEAKTRY"] = _make_bars(weak, tr=0.45)

    fut_ctx = {
        "ALT6TRY": {"oi_delta_4h": 4.0, "smart_ok": True, "funding_rate": -0.0001},
    }
    sigs = a5.evaluate_a5_signals(bars_by_sym, btc_bars, fut_ctx=fut_ctx)
    syms = [s["symbol"] for s in sigs]
    assert "ALT6TRY" in syms
    assert "WEAKTRY" not in syms
    alt6 = next(s for s in sigs if s["symbol"] == "ALT6TRY")
    assert alt6["votes"] >= 2
    assert "futures_squeeze" in alt6["factors"]
    assert "btc_lead" in alt6["factors"]


def test_step_position_exit_initial_stop_and_wide_elastic_ratchet():
    now = 1_700_000_000.0
    pos = {
        "entry_price": 100.0,
        "notional_try": 1000.0,
        "atr_1h_pct": 1.0,
        "initial_stop_price": 97.0,
        "trailing_stop_price": 97.0,
        "peak_price": 100.0,
        "opened_at": now,
        "cusum_score": 0.0,
    }
    # 1) Fiyat +3.5% (Q50=2.5 üstü) yükselir -> elastik stop yukarı çekilir
    u1 = a5.step_position_exit(pos, 103.5, 100.2, 103.0, 1.0, 0.5, 0.1, 0.1, now + 3600, True)
    assert u1["status"] == "open"
    assert u1["trailing_stop_price"] > 97.0
    assert u1["peak_price"] == 103.5

    # 2) Elastik stop altına düşerse kapanır
    pos2 = {**pos, **u1}
    stop_lvl = pos2["trailing_stop_price"]
    u2 = a5.step_position_exit(
        pos2, stop_lvl + 0.2, stop_lvl - 0.5, stop_lvl - 0.2, 1.0, -0.2, -0.1, 0.2, now + 7200, True
    )
    assert u2["status"] == "closed"
    assert u2["exit_reason"] == "wide_elastic_stop"
    assert u2["exit_exec_type"] == "taker"


def test_step_position_exit_maker_fill_and_timeout_fallback():
    now = 1_700_000_000.0
    pos = {
        "entry_price": 100.0,
        "notional_try": 1000.0,
        "atr_1h_pct": 1.0,
        "initial_stop_price": 97.0,
        "trailing_stop_price": 102.0,
        "peak_price": 105.0,
        "opened_at": now,
        "cusum_score": 1.5,
    }
    # Q70 (4.2%) üstünde yavaşlama + üst fitil -> CUSUM >= 1.8 -> Maker emri kurulur
    u1 = a5.step_position_exit(pos, 105.5, 104.0, 104.5, 1.0, 0.1, -0.10, 0.60, now + 3600, True)
    assert u1["status"] == "open"
    assert u1["maker_ask_price"] == pytest.approx(104.5 * 1.0005)
    assert u1["maker_ttl_bars"] == 2

    # Senaryo A: Sonraki barda high > maker_ask -> Maker dolum
    pos_a = {**pos, **u1}
    u_fill = a5.step_position_exit(pos_a, 104.7, 104.1, 104.3, 1.0, 0.0, 0.0, 0.2, now + 7200, True)
    assert u_fill["status"] == "closed"
    assert u_fill["exit_reason"] == "wide_elastic_maker"
    assert u_fill["exit_exec_type"] == "maker"

    # Senaryo B: 2 bar dolmazsa (stop kırılmadan) Taker fallback
    pos_b = {**pos, **u1}
    u_wait = a5.step_position_exit(pos_b, 104.4, 103.8, 104.0, 1.0, 0.0, 0.0, 0.2, now + 7200, True)
    assert u_wait["status"] == "open"
    assert u_wait["maker_ttl_bars"] == 1
    pos_b2 = {**pos_b, **u_wait}
    u_to = a5.step_position_exit(pos_b2, 104.2, 103.8, 104.0, 1.0, 0.0, 0.0, 0.2, now + 10800, True)
    assert u_to["status"] == "closed"
    assert u_to["exit_reason"] == "maker_timeout_taker"
    assert u_to["exit_exec_type"] == "taker"


@pytest.mark.asyncio
async def test_db_persistence_and_report_summary(tmp_path, monkeypatch):
    db_file = tmp_path / "a5_test.sqlite"

    def _fake_run_db(op, *args, **kwargs):
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            return op(conn, *args, **kwargs)
        finally:
            conn.close()

    async def _fake_run_db_async(op, *args, **kwargs):
        return _fake_run_db(op, *args, **kwargs)

    monkeypatch.setattr(database, "_run_db", _fake_run_db_async)
    monkeypatch.setattr(database, "_get_reports_baseline_sync", lambda _conn: 0.0)

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    a5.ensure_schema(conn)
    now_ts = time.time()
    sig = {
        "symbol": "TESTTRY",
        "signal_bar_ts": int(now_ts // 3600 * 3600),
        "votes": 2,
        "factors": ["top5_rs_breadth", "btc_lead"],
        "breadth_pct": 65.0,
        "btc_risk_on": 1,
        "rs_z": 1.85,
        "oi_delta_4h": None,
        "funding_rate": None,
        "z_vwap_4h": -0.2,
        "signal_price": 100.0,
        "atr_1h_pct": 1.2,
    }
    opened = a5._record_signals_sync(conn, [sig], now_ts)
    assert opened == 1

    rows_open = a5._get_open_positions_sync(conn)
    assert len(rows_open) == 1
    pos = rows_open[0]
    a5._apply_position_update_sync(
        conn,
        "TESTTRY",
        int(pos["signal_bar_ts"]),
        {
            "status": "closed",
            "closed_at": now_ts + 3600,
            "exit_price": 103.0,
            "exit_reason": "wide_elastic_maker",
            "exit_exec_type": "maker",
            "net_pnl_pct": 2.74,
            "net_pnl_try": 27.4,
        },
    )
    conn.close()

    rep = await a5.report(include_archived=True)
    assert rep["summary"]["signals"] == 1
    assert rep["summary"]["closed"] == 1
    assert rep["summary"]["wins"] == 1
    assert rep["summary"]["maker_exits"] == 1
    assert rep["summary"]["net_try"] == pytest.approx(27.4)
    assert len(rep["by_factor"]) == 2
