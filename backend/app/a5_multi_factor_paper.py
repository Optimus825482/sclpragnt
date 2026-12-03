"""A5 Çoklu-Faktör (1h) + W4 Geniş Elastik Maker Otonom Paper Motoru.

Tur 5 & Tur 6 backtestlerinde doğrulanan `A5_MULTI_FACTOR_VOTE` (1h bar,
4 ortogonal faktörden >=2 oy) ve `W4_WIDE_ELASTIC_MAKER` çıkış mimarisini
tamamen izole bir paper defteri (`a5_multi_factor_paper`) üzerinde çalıştırır.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import statistics
import time
from collections import defaultdict
from datetime import date, datetime, time as day_time, timedelta, timezone

from app import database
from app.binance_tr_public import klines as fetch_klines, trading_symbols

logger = logging.getLogger("scalper.a5_paper")

ISTANBUL = timezone(timedelta(hours=3))
STARTING_CASH = 10_000.0
NOTIONAL = 1_000.0
MAX_OPEN_POSITIONS = 5
COOLDOWN_SEC = 12 * 3600
MAX_HOLD_SEC = 24 * 3600
UNIVERSE_SIZE = 40
SCAN_POLL_SEC = 60

# Binance TR Bronz + BNB indirimi varsayılan maliyetleri
FEE_TAKER = 0.0015
FEE_MAKER = 0.00075
SLIP_BUY = 0.0003
SLIP_SELL = 0.0008

Q50_DEFAULT_PCT = 2.5
Q70_DEFAULT_PCT = 4.2

FACTOR_LABELS = {
    "top5_rs_breadth": "Top5 RS + Genişlik",
    "futures_squeeze": "Vadeli OI + Akış",
    "mr_recovery": "4s Aşırı Satım Dönüş",
    "btc_lead": "BTC 1s Liderlik",
}

DEFAULT_UNIVERSE = [
    "BTCTRY",
    "ETHTRY",
    "SOLTRY",
    "XRPTRY",
    "AVAXTRY",
    "DOGETRY",
    "ADATRY",
    "LINKTRY",
    "SUITRY",
    "PEPETRY",
    "ARBITRY",
    "OPTRY",
    "NEARTRY",
    "APTTRY",
    "SOPHTRY",
    "ARKTRY",
    "BMTTRY",
    "PHATRY",
    "AMPTRY",
    "REZTRY",
    "NILTRY",
    "NOMTRY",
    "SAGATRY",
    "RADTRY",
    "ERATRY",
    "ACETRY",
    "TRUMPTRY",
    "INITTRY",
]


def is_enabled() -> bool:
    raw = os.getenv("A5_PAPER_ENABLED", "true")
    return str(raw).strip().lower() not in {"0", "false", "no", "off", ""}


def ensure_schema(conn=None) -> None:
    """`a5_multi_factor_paper` tablosunu idempotent olarak oluşturur."""
    own = conn is None
    if own:
        conn = database._get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS a5_multi_factor_paper (
                symbol TEXT NOT NULL,
                signal_bar_ts BIGINT NOT NULL,
                votes INTEGER NOT NULL,
                factors_json TEXT NOT NULL,
                breadth_pct DOUBLE PRECISION,
                btc_risk_on INTEGER,
                rs_z DOUBLE PRECISION,
                oi_delta_4h DOUBLE PRECISION,
                funding_rate DOUBLE PRECISION,
                z_vwap_4h DOUBLE PRECISION,
                status TEXT NOT NULL,
                block_reason TEXT,
                opened_at DOUBLE PRECISION,
                entry_price DOUBLE PRECISION,
                notional_try DOUBLE PRECISION,
                atr_1h_pct DOUBLE PRECISION,
                initial_stop_price DOUBLE PRECISION,
                peak_price DOUBLE PRECISION,
                peak_net_pct DOUBLE PRECISION,
                trailing_stop_price DOUBLE PRECISION,
                cusum_score DOUBLE PRECISION DEFAULT 0,
                maker_ask_price DOUBLE PRECISION,
                maker_ttl_bars INTEGER DEFAULT 0,
                mark_price DOUBLE PRECISION,
                mark_net_pct DOUBLE PRECISION,
                marked_at DOUBLE PRECISION,
                closed_at DOUBLE PRECISION,
                exit_price DOUBLE PRECISION,
                exit_reason TEXT,
                exit_exec_type TEXT,
                net_pnl_pct DOUBLE PRECISION,
                net_pnl_try DOUBLE PRECISION,
                PRIMARY KEY (symbol, signal_bar_ts)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS a5_mfp_status_ts_idx ON a5_multi_factor_paper (status, signal_bar_ts DESC)"
        )
        conn.commit()
    finally:
        if own:
            conn.close()


def _parse_klines(raw: list) -> list[dict]:
    """Binance public kline dizisini standart 1h sözlük listesine çevirir (açık son mumu hariç tutar)."""
    now_ms = int(time.time() * 1000)
    out = []
    for k in raw:
        open_ms = int(k[0])
        close_ms = int(k[6]) if len(k) > 6 else open_ms + 3_599_999
        if close_ms >= now_ms:
            continue
        qv = float(k[7] or 0.0)
        tb = float(k[10] or 0.0) if len(k) > 10 else qv * 0.5
        out.append(
            {
                "t": open_ms // 1000,
                "o": float(k[1]),
                "h": float(k[2]),
                "l": float(k[3]),
                "c": float(k[4]),
                "qv": qv,
                "tb": tb,
                "tr": (tb / qv) if qv > 0 else 0.5,
            }
        )
    return out


def compute_1h_indicators(bars: list[dict]) -> dict:
    """1h mum serisi üzerinde tamamen nedensel göstergeleri hesaplar."""
    n = len(bars)
    if n == 0:
        return {}
    atr = [0.0] * n
    ema20 = [0.0] * n
    z_vwap_4h = [0.0] * n
    ret_1h = [0.0] * n
    ret_4h = [0.0] * n
    ret_6h = [0.0] * n
    vol_6h = [1.0] * n
    vel = [0.0] * n
    acc = [0.0] * n
    wick_ratio = [0.0] * n

    trs: list[float] = []
    e20 = bars[0]["c"]
    e5 = e20
    prev_e5 = e5
    prev_v = 0.0

    for i, b in enumerate(bars):
        c = b["c"]
        if i > 0:
            pc = bars[i - 1]["c"]
            trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
            if len(trs) >= 14 and c > 0:
                atr[i] = (sum(trs[-14:]) / 14.0) / c * 100.0
        e20 = (2.0 / 21.0) * c + (1.0 - 2.0 / 21.0) * e20
        ema20[i] = e20

        prev_e5 = e5
        e5 = (2.0 / 6.0) * c + (1.0 - 2.0 / 6.0) * e5
        v_cur = ((e5 - prev_e5) / prev_e5 * 100.0) if prev_e5 > 0 else 0.0
        vel[i] = v_cur
        acc[i] = v_cur - prev_v
        prev_v = v_cur

        rng = b["h"] - b["l"]
        if rng > 0:
            wick_ratio[i] = (b["h"] - max(b["o"], c)) / rng

        if i >= 1 and bars[i - 1]["c"] > 0:
            ret_1h[i] = (c / bars[i - 1]["c"] - 1.0) * 100.0
        if i >= 4 and bars[i - 4]["c"] > 0:
            ret_4h[i] = (c / bars[i - 4]["c"] - 1.0) * 100.0
            win = bars[i - 3 : i + 1]
            vs = sum(x["qv"] for x in win)
            if vs > 0:
                tps = [(x["h"] + x["l"] + x["c"]) / 3.0 for x in win]
                vw = sum(tp * x["qv"] for tp, x in zip(tps, win)) / vs
                var = sum(x["qv"] * (tp - vw) ** 2 for tp, x in zip(tps, win)) / vs
                sd = max(math.sqrt(max(0.0, var)), c * 0.0015)
                z_vwap_4h[i] = (c - vw) / sd
        if i >= 6 and bars[i - 6]["c"] > 0:
            ret_6h[i] = (c / bars[i - 6]["c"] - 1.0) * 100.0
            rets = [
                (bars[j]["c"] / bars[j - 1]["c"] - 1.0) * 100.0 for j in range(i - 5, i + 1) if bars[j - 1]["c"] > 0
            ]
            if len(rets) >= 3:
                vol_6h[i] = max(0.3, statistics.pstdev(rets))

    return {
        "atr": atr,
        "ema20": ema20,
        "z_vwap_4h": z_vwap_4h,
        "ret_1h": ret_1h,
        "ret_4h": ret_4h,
        "ret_6h": ret_6h,
        "vol_6h": vol_6h,
        "vel": vel,
        "acc": acc,
        "wick_ratio": wick_ratio,
    }


def evaluate_a5_signals(
    bars_by_sym: dict[str, list[dict]],
    btc_bars: list[dict],
    fut_ctx: dict[str, dict] | None = None,
) -> list[dict]:
    """Son kapanmış 1h barda A5_MULTI_FACTOR_VOTE (votes >= 2) sinyallerini üretir."""
    if len(btc_bars) < 25:
        return []
    btc_ind = compute_1h_indicators(btc_bars)
    bi = len(btc_bars) - 1
    btc_t = btc_bars[bi]["t"]
    btc_risk_on = btc_bars[bi]["c"] > btc_ind["ema20"][bi]
    btc_ret6 = btc_ind["ret_6h"][bi]
    btc_lead = btc_ind["ret_1h"][bi] >= 0.70 and btc_bars[bi]["tr"] >= 0.53

    avail = []
    pos_6h = 0
    sym_data: dict[str, tuple[dict, dict, float]] = {}

    for sym, bars in bars_by_sym.items():
        if sym == "BTCTRY" or len(bars) < 25:
            continue
        # Aynı 1h bar zaman damgasında hizalı olmalı
        if bars[-1]["t"] != btc_t:
            continue
        ind = compute_1h_indicators(bars)
        si = len(bars) - 1
        r6 = ind["ret_6h"][si]
        v6 = ind["vol_6h"][si]
        if r6 > 0:
            pos_6h += 1
        rs_z = (r6 - btc_ret6) / max(0.5, v6)
        avail.append((sym, r6, rs_z))
        sym_data[sym] = (bars[si], {k: v[si] for k, v in ind.items()}, rs_z)

    if not avail:
        return []

    breadth = pos_6h / len(avail)
    top5 = {x[0] for x in sorted([x for x in avail if x[1] < 15.0], key=lambda x: x[2], reverse=True)[:5]}

    signals = []
    fut_ctx = fut_ctx or {}
    for sym, (b, feat, rs_z) in sym_data.items():
        f_top5 = breadth >= 0.55 and btc_risk_on and (sym in top5)
        f_mr = feat["z_vwap_4h"] <= -1.5 and b["c"] > b["o"]
        f_btc = btc_lead and b["c"] > b["o"]

        fc = fut_ctx.get(sym) or {}
        oi_d = fc.get("oi_delta_4h")
        fund_r = fc.get("funding_rate")
        smart_ok = bool(fc.get("smart_ok"))
        fund_ok = fund_r is not None and fund_r <= 0.0
        f_fut = (
            oi_d is not None
            and oi_d >= 2.5
            and (-3.0 <= feat["ret_4h"] <= 4.0)
            and (fund_ok or smart_ok)
            and b["c"] > b["o"]
            and b["tr"] >= 0.52
        )

        factors = []
        if f_top5:
            factors.append("top5_rs_breadth")
        if f_fut:
            factors.append("futures_squeeze")
        if f_mr:
            factors.append("mr_recovery")
        if f_btc:
            factors.append("btc_lead")

        if len(factors) >= 2:
            signals.append(
                {
                    "symbol": sym,
                    "signal_bar_ts": btc_t,
                    "votes": len(factors),
                    "factors": factors,
                    "breadth_pct": round(breadth * 100.0, 2),
                    "btc_risk_on": 1 if btc_risk_on else 0,
                    "rs_z": round(rs_z, 3),
                    "oi_delta_4h": round(oi_d, 3) if oi_d is not None else None,
                    "funding_rate": round(fund_r, 6) if fund_r is not None else None,
                    "z_vwap_4h": round(feat["z_vwap_4h"], 3),
                    "signal_price": b["c"],
                    "atr_1h_pct": max(0.60, feat["atr"] or 1.2),
                }
            )

    signals.sort(key=lambda x: (x["votes"], x["rs_z"]), reverse=True)
    return signals


def _calc_net_pct(entry: float, exit_px: float, exit_type: str) -> float:
    sell_final = exit_px if exit_type == "maker" else exit_px * (1.0 - SLIP_SELL)
    gross = (sell_final / entry - 1.0) * 100.0
    fee_out = FEE_MAKER if exit_type == "maker" else FEE_TAKER
    return gross - (FEE_TAKER + fee_out) * 100.0


def step_position_exit(
    pos: dict,
    bar_high: float,
    bar_low: float,
    bar_close: float,
    atr_1h_pct: float,
    vel: float,
    acc: float,
    wick_ratio: float,
    now_ts: float,
    is_new_1h_bar: bool,
    q50: float = Q50_DEFAULT_PCT,
    q70: float = Q70_DEFAULT_PCT,
) -> dict:
    """Açık pozisyonu W4_WIDE_ELASTIC_MAKER kuralıyla bir adım günceller."""
    entry = float(pos["entry_price"])
    notional = float(pos.get("notional_try") or NOTIONAL)
    atr = max(0.60, float(atr_1h_pct or pos.get("atr_1h_pct") or 1.2))
    stop_price = float(
        pos.get("trailing_stop_price") or pos.get("initial_stop_price") or entry * (1.0 - min(8.0, 3.0 * atr) / 100.0)
    )
    peak = max(float(pos.get("peak_price") or entry), bar_high)
    cusum = float(pos.get("cusum_score") or 0.0)
    maker_ask = pos.get("maker_ask_price")
    maker_ttl = int(pos.get("maker_ttl_bars") or 0)

    def _close(px: float, reason: str, exec_type: str) -> dict:
        net_pct = _calc_net_pct(entry, px, exec_type)
        net_try = notional * (net_pct / 100.0)
        return {
            "status": "closed",
            "closed_at": now_ts,
            "exit_price": px,
            "exit_reason": reason,
            "exit_exec_type": exec_type,
            "net_pnl_pct": round(net_pct, 4),
            "net_pnl_try": round(net_try, 2),
            "peak_price": peak,
            "peak_net_pct": round(_calc_net_pct(entry, peak, "taker"), 4),
            "trailing_stop_price": stop_price,
            "cusum_score": round(cusum, 4),
            "maker_ask_price": maker_ask,
            "maker_ttl_bars": maker_ttl,
            "mark_price": px,
            "mark_net_pct": round(net_pct, 4),
            "marked_at": now_ts,
        }

    # 1) Bekleyen Post-Only Maker emri kontrolü (önce stop, sonra dolum, sonra TTL)
    if maker_ask is not None and float(maker_ask) > 0:
        ask_px = float(maker_ask)
        if bar_low <= stop_price:
            return _close(stop_price, "maker_fail_stop", "taker")
        if bar_high > ask_px:
            return _close(ask_px, "wide_elastic_maker", "maker")
        if is_new_1h_bar:
            maker_ttl -= 1
            if maker_ttl <= 0:
                return _close(bar_close, "maker_timeout_taker", "taker")

    # 2) Sert başlangıç / elastik stop kontrolü
    if bar_low <= stop_price:
        return _close(stop_price, "wide_elastic_stop", "taker")

    # 3) Azami tutma süresi (24 saat)
    opened_at = float(pos.get("opened_at") or now_ts)
    if now_ts - opened_at >= MAX_HOLD_SEC:
        return _close(bar_close, "time_24h", "taker")

    # 4) Geniş Elastik Ratchet güncellemesi (erken net_floor yok; Q50 sonrası daralır)
    cur_mfe = (peak - entry) / entry * 100.0
    if cur_mfe >= q50:
        u_norm = cur_mfe / max(1.5, q50)
        mult = max(1.2, 2.5 / (1.0 + 0.35 * (u_norm - 1.0)))
        stop_price = max(stop_price, peak * (1.0 - mult * atr / 100.0))

    # 5) Q70+ kademesinde 1h mum kapanışında CUSUM Maker tetiklemesi
    close_pnl = (bar_close - entry) / entry * 100.0
    if is_new_1h_bar and maker_ask is None:
        kin_decel = vel > -0.05 and acc < -0.06
        wick_rej = wick_ratio >= 0.50
        z_sum = (0.8 if kin_decel else 0.0) + (0.8 if wick_rej else 0.0)
        tier_w = 1.5 if close_pnl >= q70 else 0.0
        cusum = max(0.0, 0.70 * cusum + tier_w * z_sum)
        if close_pnl >= q70 and cusum >= 1.8:
            maker_ask = bar_close * 1.0005
            maker_ttl = 2

    if bar_close <= stop_price:
        return _close(bar_close, "wide_elastic_stop", "taker")

    return {
        "status": "open",
        "peak_price": peak,
        "peak_net_pct": round(_calc_net_pct(entry, peak, "taker"), 4),
        "trailing_stop_price": stop_price,
        "cusum_score": round(cusum, 4),
        "maker_ask_price": maker_ask,
        "maker_ttl_bars": maker_ttl,
        "mark_price": bar_close,
        "mark_net_pct": round(_calc_net_pct(entry, bar_close, "taker"), 4),
        "marked_at": now_ts,
    }


def _select_universe_sync(conn) -> list[str]:
    try:
        rows = conn.execute(
            """SELECT symbol FROM auto_paper_trades
               WHERE status = 'closed' AND symbol LIKE '%%TRY'
               GROUP BY symbol ORDER BY COUNT(*) DESC LIMIT ?""",
            (UNIVERSE_SIZE,),
        ).fetchall()
        syms = [str(r[0]) for r in rows if r and r[0]]
        return syms if len(syms) >= 10 else list(DEFAULT_UNIVERSE)
    except Exception:
        return list(DEFAULT_UNIVERSE)


def _load_recent_fut_ctx_sync(conn, symbols: list[str]) -> dict[str, dict]:
    """Son 6 saat içinde DB'de mevcut olan vadeli OI ve funding verisini yükler."""
    out: dict[str, dict] = {}
    try:
        fmap = dict(
            conn.execute(
                "SELECT try_symbol, perp_symbol FROM futures_symbol_map WHERE perp_symbol IS NOT NULL"
            ).fetchall()
        )
        now_ms = int(time.time() * 1000)
        for sym in symbols:
            perp = fmap.get(sym)
            if not perp:
                continue
            oi_rows = conn.execute(
                """SELECT ts, oi_value, top_ls_pos, ls_acc FROM futures_metrics
                   WHERE fut_symbol = ? AND ts >= ? AND oi_value IS NOT NULL
                   ORDER BY ts DESC LIMIT 60""",
                (perp, now_ms - 6 * 3600 * 1000),
            ).fetchall()
            if len(oi_rows) >= 2:
                oi_now = float(oi_rows[0][1])
                oi_old = float(oi_rows[-1][1])
                doi = ((oi_now / oi_old - 1.0) * 100.0) if oi_old > 0 else None
                tlp = float(oi_rows[0][2]) if oi_rows[0][2] is not None else 1.0
                lsa = float(oi_rows[0][3]) if oi_rows[0][3] is not None else 1.0
                fund_row = conn.execute(
                    "SELECT rate FROM futures_funding WHERE fut_symbol = ? ORDER BY ts DESC LIMIT 1",
                    (perp,),
                ).fetchone()
                out[sym] = {
                    "oi_delta_4h": doi,
                    "smart_ok": tlp > lsa * 1.05,
                    "funding_rate": float(fund_row[0]) if fund_row and fund_row[0] is not None else None,
                }
    except Exception:
        logger.debug("a5_paper: fut_ctx okunamadı", exc_info=True)
    return out


def _record_signals_sync(conn, signals: list[dict], now_ts: float) -> int:
    opened_cnt = 0
    ensure_schema(conn)
    agg = conn.execute(
        """SELECT
             COALESCE(SUM(CASE WHEN status='closed' THEN net_pnl_try ELSE 0 END), 0) AS realized,
             COALESCE(SUM(CASE WHEN status='open' THEN notional_try ELSE 0 END), 0) AS locked,
             COUNT(CASE WHEN status='open' THEN 1 END) AS open_cnt
           FROM a5_multi_factor_paper"""
    ).fetchone()
    realized = float(agg[0] or 0.0)
    locked = float(agg[1] or 0.0)
    open_cnt = int(agg[2] or 0)
    avail_cash = STARTING_CASH + realized - locked

    for sig in signals:
        sym = sig["symbol"]
        bar_ts = int(sig["signal_bar_ts"])
        exists = conn.execute(
            "SELECT 1 FROM a5_multi_factor_paper WHERE symbol = ? AND signal_bar_ts = ?",
            (sym, bar_ts),
        ).fetchone()
        if exists:
            continue

        open_sym = conn.execute(
            "SELECT 1 FROM a5_multi_factor_paper WHERE symbol = ? AND status = 'open'",
            (sym,),
        ).fetchone()
        recent_sym = conn.execute(
            "SELECT MAX(opened_at) FROM a5_multi_factor_paper WHERE symbol = ? AND opened_at IS NOT NULL",
            (sym,),
        ).fetchone()
        last_open = float(recent_sym[0]) if recent_sym and recent_sym[0] else 0.0

        block_reason = None
        if open_sym:
            block_reason = "already_open"
        elif open_cnt >= MAX_OPEN_POSITIONS:
            block_reason = "max_open_positions"
        elif last_open and (now_ts - last_open) < COOLDOWN_SEC:
            block_reason = "cooldown"
        elif avail_cash < NOTIONAL:
            block_reason = "insufficient_cash"

        if block_reason:
            conn.execute(
                """INSERT INTO a5_multi_factor_paper (
                     symbol, signal_bar_ts, votes, factors_json, breadth_pct, btc_risk_on,
                     rs_z, oi_delta_4h, funding_rate, z_vwap_4h, status, block_reason
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'blocked', ?)""",
                (
                    sym,
                    bar_ts,
                    sig["votes"],
                    json.dumps(sig["factors"]),
                    sig["breadth_pct"],
                    sig["btc_risk_on"],
                    sig["rs_z"],
                    sig["oi_delta_4h"],
                    sig["funding_rate"],
                    sig["z_vwap_4h"],
                    block_reason,
                ),
            )
        else:
            entry = float(sig["signal_price"]) * (1.0 + SLIP_BUY)
            atr = float(sig["atr_1h_pct"])
            init_stop = entry * (1.0 - min(8.0, 3.0 * atr) / 100.0)
            conn.execute(
                """INSERT INTO a5_multi_factor_paper (
                     symbol, signal_bar_ts, votes, factors_json, breadth_pct, btc_risk_on,
                     rs_z, oi_delta_4h, funding_rate, z_vwap_4h, status, opened_at,
                     entry_price, notional_try, atr_1h_pct, initial_stop_price,
                     peak_price, peak_net_pct, trailing_stop_price, cusum_score,
                     mark_price, mark_net_pct, marked_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)""",
                (
                    sym,
                    bar_ts,
                    sig["votes"],
                    json.dumps(sig["factors"]),
                    sig["breadth_pct"],
                    sig["btc_risk_on"],
                    sig["rs_z"],
                    sig["oi_delta_4h"],
                    sig["funding_rate"],
                    sig["z_vwap_4h"],
                    now_ts,
                    entry,
                    NOTIONAL,
                    atr,
                    init_stop,
                    entry,
                    0.0,
                    init_stop,
                    entry,
                    round(_calc_net_pct(entry, entry, "taker"), 4),
                    now_ts,
                ),
            )
            open_cnt += 1
            avail_cash -= NOTIONAL
            opened_cnt += 1
    conn.commit()
    return opened_cnt


def _get_open_positions_sync(conn) -> list[dict]:
    ensure_schema(conn)
    rows = conn.execute("SELECT * FROM a5_multi_factor_paper WHERE status = 'open' ORDER BY opened_at ASC").fetchall()
    return [dict(r) for r in rows]


def _apply_position_update_sync(conn, symbol: str, signal_bar_ts: int, upd: dict) -> None:
    cols = list(upd.keys())
    assigns = ", ".join(f"{c} = ?" for c in cols)
    vals = [upd[c] for c in cols] + [symbol, signal_bar_ts]
    conn.execute(
        f"UPDATE a5_multi_factor_paper SET {assigns} WHERE symbol = ? AND signal_bar_ts = ?",
        vals,
    )
    conn.commit()


async def _fetch_1h_bars(syms: list[str], limit: int = 36) -> dict[str, list[dict]]:
    sem = asyncio.Semaphore(6)
    out: dict[str, list[dict]] = {}

    async def _one(sym: str):
        async with sem:
            try:
                raw = await fetch_klines(sym, "1h", limit=limit)
                parsed = _parse_klines(raw)
                if parsed:
                    out[sym] = parsed
            except Exception:
                logger.debug("a5_paper: kline alınamadı (%s)", sym, exc_info=True)

    await asyncio.gather(*(_one(s) for s in syms))
    return out


async def run(market) -> None:
    """Arka planda çalışan izole A5 çoklu-faktör 1h paper döngüsü."""
    if not is_enabled():
        logger.info("A5 multi-factor paper disabled via A5_PAPER_ENABLED")
        return
    await database._run_db(ensure_schema)
    last_eval_bar_ts = 0
    last_1h_mark_ts: dict[str, int] = {}

    while True:
        try:
            now_ts = time.time()
            # 1) Açık pozisyonları güncelle
            open_rows = await database._run_db(_get_open_positions_sync)
            if open_rows:
                open_syms = sorted({r["symbol"] for r in open_rows})
                bars_map = await _fetch_1h_bars(open_syms, limit=30)
                for pos in open_rows:
                    sym = pos["symbol"]
                    bars = bars_map.get(sym) or []
                    ticker = market.get_ticker(sym) if market else None
                    t_px = float((ticker or {}).get("price") or (ticker or {}).get("lastPrice") or 0.0)
                    is_new_bar = bool(bars) and bars[-1]["t"] > last_1h_mark_ts.get(sym, 0)
                    if is_new_bar:
                        last_1h_mark_ts[sym] = bars[-1]["t"]
                        ind = compute_1h_indicators(bars)
                        b_hi, b_lo, b_cl = bars[-1]["h"], bars[-1]["l"], bars[-1]["c"]
                        atr_v = ind["atr"][-1] or pos.get("atr_1h_pct") or 1.2
                        vel_v, acc_v, wick_v = ind["vel"][-1], ind["acc"][-1], ind["wick_ratio"][-1]
                    elif t_px > 0:
                        b_hi = b_lo = b_cl = t_px
                        atr_v = pos.get("atr_1h_pct") or 1.2
                        vel_v = acc_v = wick_v = 0.0
                    else:
                        continue
                    upd = step_position_exit(pos, b_hi, b_lo, b_cl, atr_v, vel_v, acc_v, wick_v, now_ts, is_new_bar)
                    await database._run_db(
                        lambda conn, _s=sym, _ts=int(pos["signal_bar_ts"]), _u=upd: _apply_position_update_sync(
                            conn, _s, _ts, _u
                        )
                    )

            # 2) Yeni kapanmış 1h bar varsa A5 sinyallerini tara
            btc_raw = await fetch_klines("BTCTRY", "1h", limit=36)
            btc_bars = _parse_klines(btc_raw)
            if len(btc_bars) >= 25 and btc_bars[-1]["t"] > last_eval_bar_ts:
                last_eval_bar_ts = btc_bars[-1]["t"]
                syms = await database._run_db(_select_universe_sync)
                valid_syms = await trading_symbols()
                if valid_syms:
                    syms = [s for s in syms if s in valid_syms]
                bars_by_sym = await _fetch_1h_bars(syms, limit=36)
                fut_ctx = await database._run_db(
                    lambda conn, _syms=list(bars_by_sym.keys()): _load_recent_fut_ctx_sync(conn, _syms)
                )
                sigs = evaluate_a5_signals(bars_by_sym, btc_bars, fut_ctx=fut_ctx)
                if sigs:
                    opened = await database._run_db(
                        lambda conn, _sigs=sigs, _now=now_ts: _record_signals_sync(conn, _sigs, _now)
                    )
                    logger.info("A5 1h tarama (bar=%s): %d sinyal, %d açıldı", last_eval_bar_ts, len(sigs), opened)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("A5 multi-factor paper loop error")
        await asyncio.sleep(SCAN_POLL_SEC)


async def report(day: date | None = None, include_archived: bool = False) -> dict:
    """Raporlama Merkezi için A5 Çoklu-Faktör 1h Paper özet ve satır dökümünü döndürür."""

    def _read(conn):
        ensure_schema(conn)
        lower = 0.0 if include_archived else float(database._get_reports_baseline_sync(conn) or 0.0)
        upper = 9_999_999_999.0
        if day:
            start = datetime.combine(day, day_time.min, ISTANBUL).timestamp()
            lower = max(lower, start)
            upper = start + 86_400.0
        rows = [
            dict(r)
            for r in conn.execute(
                """SELECT * FROM a5_multi_factor_paper
                   WHERE signal_bar_ts >= ? AND signal_bar_ts < ?
                   ORDER BY (status = 'open') DESC, signal_bar_ts DESC LIMIT 300""",
                (int(lower), int(upper)),
            ).fetchall()
        ]
        closed = [r for r in rows if r["status"] == "closed" and r.get("net_pnl_pct") is not None]
        wins = [r for r in closed if float(r["net_pnl_pct"]) > 0]
        sum_win = sum(float(r["net_pnl_pct"]) for r in closed if float(r["net_pnl_pct"]) > 0)
        sum_loss = abs(sum(float(r["net_pnl_pct"]) for r in closed if float(r["net_pnl_pct"]) < 0))
        pf = (sum_win / sum_loss) if sum_loss > 0 else (99.9 if sum_win > 0 else 0.0)

        by_factor_tmp: dict[str, dict] = defaultdict(lambda: {"signals": 0, "closed": 0, "wins": 0, "pnls": []})
        for r in rows:
            try:
                flist = json.loads(r.get("factors_json") or "[]")
            except Exception:
                flist = []
            r["factors"] = flist
            for fname in flist:
                st = by_factor_tmp[fname]
                st["signals"] += 1
                if r["status"] == "closed" and r.get("net_pnl_pct") is not None:
                    p = float(r["net_pnl_pct"])
                    st["closed"] += 1
                    st["pnls"].append(p)
                    if p > 0:
                        st["wins"] += 1

        by_factor = [
            {
                "factor": k,
                "label": FACTOR_LABELS.get(k, k),
                "signals": v["signals"],
                "closed": v["closed"],
                "win_rate_pct": round(v["wins"] / v["closed"] * 100.0, 1) if v["closed"] else None,
                "avg_net_pct": round(statistics.fmean(v["pnls"]), 3) if v["pnls"] else None,
            }
            for k, v in by_factor_tmp.items()
        ]

        return {
            "paper_only": True,
            "enabled": is_enabled(),
            "day": day.isoformat() if day else None,
            "initial_cash": STARTING_CASH,
            "notional": NOTIONAL,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "hold_hours": MAX_HOLD_SEC // 3600,
            "fee_taker_pct": FEE_TAKER * 100.0,
            "fee_maker_pct": FEE_MAKER * 100.0,
            "summary": {
                "signals": len(rows),
                "opened": sum(1 for r in rows if r["status"] == "open"),
                "closed": len(closed),
                "blocked": sum(1 for r in rows if r["status"] == "blocked"),
                "wins": len(wins),
                "win_rate_pct": round(len(wins) / len(closed) * 100.0, 1) if closed else 0.0,
                "avg_net_pct": round(statistics.fmean(float(r["net_pnl_pct"]) for r in closed), 3) if closed else 0.0,
                "net_try": round(sum(float(r.get("net_pnl_try") or 0.0) for r in closed), 2),
                "maker_exits": sum(1 for r in closed if r.get("exit_exec_type") == "maker"),
                "profit_factor": round(pf, 2),
            },
            "by_factor": by_factor,
            "rows": rows,
        }

    return await database._run_db(_read)
