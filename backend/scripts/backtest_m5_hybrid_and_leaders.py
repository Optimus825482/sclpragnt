#!/usr/bin/env python
"""Bölüm A (M5 Squeeze + TBR/RS Hibrit & Uzun Runner) + Bölüm B (Dinamik Top %20 Lider Evren).

Sıfır Look-Ahead IS/OOS (Son 30 Gün, 5m Binance TR Public Verisi, 42 Sembol):
  - Bölüm A: Kanıtlanmış `M5 Squeeze` (V3_SQUEEZE_STOCH_CROSS) sinyaline RS_BTC / TBR filtreleri
    ve %8 / %12 uzun runner çıkışları eklendiğinde performans nasıl değişiyor?
  - Bölüm B: Her saat başında yalnızca geçmiş 24 saatlik (RS_24h * 0.65 + TBR_24h * 0.35)
    bileşik lider skoruna göre en üst %20'lik (8 sembol) dinamik evreni seçmek tüm stratejileri
    iyileştiriyor mu? NIGHTTRY zamanın % kaçında lider evrende yer alıyor?
"""

from __future__ import annotations

import asyncio
import bisect
import math
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_m5_hybrid_and_leaders.md"
ISTANBUL = timezone(timedelta(hours=3))

sys.path.insert(0, str(ROOT))
from app.binance_tr_public import klines as fetch_klines, ticker_24h as fetch_ticker_24h  # noqa: E402


def _sma_series(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    running = sum(values[:period])
    out[period - 1] = running / period
    for i in range(period, len(values)):
        running += values[i] - values[i - period]
        out[i] = running / period
    return out


def _ema_series(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    out[period - 1] = ema
    for i in range(period, len(values)):
        ema = values[i] * alpha + ema * (1.0 - alpha)
        out[i] = ema
    return out


def _wilder_rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        g = diff if diff > 0 else 0.0
        l = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _stoch_rsi_series(
    closes: list[float],
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_period: int = 3,
    d_period: int = 3,
) -> tuple[list[float | None], list[float | None]]:
    n = len(closes)
    rsi = _wilder_rsi_series(closes, rsi_period)
    raw_stoch: list[float | None] = [None] * n
    for i in range(n):
        if rsi[i] is None or i < rsi_period + stoch_period - 1:
            continue
        window = [rsi[j] for j in range(i - stoch_period + 1, i + 1) if rsi[j] is not None]
        if len(window) < stoch_period:
            continue
        lo = min(window)
        hi = max(window)
        raw_stoch[i] = 50.0 if hi == lo else ((rsi[i] - lo) / (hi - lo)) * 100.0

    k_line: list[float | None] = [None] * n
    for i in range(k_period - 1, n):
        win = [raw_stoch[j] for j in range(i - k_period + 1, i + 1)]
        if all(v is not None for v in win):
            k_line[i] = sum(win) / k_period  # type: ignore[arg-type]

    d_line: list[float | None] = [None] * n
    for i in range(d_period - 1, n):
        win = [k_line[j] for j in range(i - d_period + 1, i + 1)]
        if all(v is not None for v in win):
            d_line[i] = sum(win) / d_period  # type: ignore[arg-type]
    return k_line, d_line


async def _fetch_30d_5m(symbol: str, days: int = 30) -> list[dict]:
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000
    end_ms = now_ms
    chunks: list[list[dict]] = []
    seen_ts: set[int] = set()

    for _ in range(12):
        raw = None
        for attempt in range(3):
            try:
                raw = await fetch_klines(symbol, "5m", limit=1000, end_time_ms=end_ms)
                break
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.5 * (attempt + 1))
        if not raw:
            break
        batch = []
        first_open_ms = None
        for k in raw:
            if not isinstance(k, (list, tuple)) or len(k) < 11:
                continue
            open_ms = int(k[0])
            close_ms = int(k[6])
            if first_open_ms is None or open_ms < first_open_ms:
                first_open_ms = open_ms
            if close_ms > now_ms or open_ms < cutoff_ms:
                continue
            ts = open_ms // 1000
            if ts in seen_ts:
                continue
            seen_ts.add(ts)
            batch.append(
                {
                    "t": ts,
                    "o": float(k[1]),
                    "h": float(k[2]),
                    "l": float(k[3]),
                    "c": float(k[4]),
                    "qv": float(k[7] or 0.0),
                    "tbq": float(k[10] or 0.0),
                }
            )
        if batch:
            chunks.append(batch)
        if first_open_ms is None or first_open_ms <= cutoff_ms or len(raw) < 900:
            break
        end_ms = first_open_ms - 1

    bars = [b for ch in chunks for b in ch]
    bars.sort(key=lambda x: x["t"])
    return bars


async def _load_universe_data(days: int = 30) -> dict[str, list[dict]]:
    rows = await fetch_ticker_24h()
    try_rows = [r for r in (rows or []) if isinstance(r, dict) and str(r.get("symbol", "")).endswith("TRY")]
    try_rows.sort(key=lambda r: float(r.get("quoteVolume") or 0.0), reverse=True)
    exclude = {"BTCTRY", "USDTTRY", "USDCTRY", "FDUSDTRY", "TUSDTRY"}
    symbols = [str(r["symbol"]).upper() for r in try_rows if str(r["symbol"]).upper() not in exclude][:40]
    for must_have in ("NIGHTTRY", "TRUMPTRY", "BTCTRY"):
        if must_have not in symbols:
            symbols.append(must_have)

    sem = asyncio.Semaphore(5)

    async def load_one(sym: str):
        async with sem:
            try:
                bars = await _fetch_30d_5m(sym, days=days)
                return sym, bars
            except Exception as exc:
                print(f"  [WARN] {sym} veri çekilemedi: {exc}", flush=True)
                return sym, []

    pairs = await asyncio.gather(*(load_one(s) for s in symbols))
    return {sym: bars for sym, bars in pairs if len(bars) >= 200}


def _compute_all(bars: list[dict], btc_ts: list[int], btc_closes: list[float]) -> dict[str, list]:
    n = len(bars)
    o = [b["o"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    qv = [b["qv"] for b in bars]
    tbq = [b["tbq"] for b in bars]
    t = [b["t"] for b in bars]

    sma7 = _sma_series(c, 7)
    sma20 = _sma_series(c, 20)
    sma60 = _sma_series(c, 60)
    sma99 = _sma_series(c, 99)
    avg_qv20 = _sma_series(qv, 20)

    # Bollinger (20, 2)
    bb_lower: list[float | None] = [None] * n
    bb_width: list[float | None] = [None] * n
    for i in range(19, n):
        mid = sma20[i]
        if not mid or mid <= 0:
            continue
        win = c[i - 19 : i + 1]
        sd = math.sqrt(sum((x - mid) ** 2 for x in win) / 20.0)
        bb_lower[i] = mid - 2.0 * sd
        bb_width[i] = (4.0 * sd) / mid

    # Günlük UTC VWAP
    vwap: list[float] = [0.0] * n
    cur_day = -1
    cum_pv = 0.0
    cum_v = 0.0
    for i in range(n):
        day = t[i] // 86400
        if day != cur_day:
            cur_day = day
            cum_pv = 0.0
            cum_v = 0.0
        typical = (h[i] + l[i] + c[i]) / 3.0
        vol = qv[i] / c[i] if c[i] > 0 else 0.0
        cum_pv += typical * vol
        cum_v += vol
        vwap[i] = (cum_pv / cum_v) if cum_v > 0 else c[i]

    # MACD (12, 26, 9)
    ema12 = _ema_series(c, 12)
    ema26 = _ema_series(c, 26)
    macd_raw = []
    macd_idx = []
    macd_line: list[float | None] = [None] * n
    macd_hist: list[float | None] = [None] * n
    for i in range(n):
        if ema12[i] is not None and ema26[i] is not None:
            macd_raw.append(ema12[i] - ema26[i])  # type: ignore[operator]
            macd_idx.append(i)
    sig_vals = _ema_series(macd_raw, 9)
    for pos, idx in enumerate(macd_idx):
        macd_line[idx] = macd_raw[pos]
        if sig_vals[pos] is not None:
            macd_hist[idx] = macd_raw[pos] - sig_vals[pos]  # type: ignore[operator]

    sk, sd = _stoch_rsi_series(c, 14, 14, 3, 3)

    tbr_6: list[float] = [0.5] * n
    clv: list[float] = [0.5] * n
    rs_2h: list[float | None] = [None] * n
    rs_24h: list[float | None] = [None] * n
    tbr_24h: list[float] = [0.5] * n

    pref_qv = [0.0] * (n + 1)
    pref_tbq = [0.0] * (n + 1)
    for i in range(n):
        pref_qv[i + 1] = pref_qv[i] + qv[i]
        pref_tbq[i + 1] = pref_tbq[i] + tbq[i]

    for i in range(n):
        clv[i] = ((c[i] - l[i]) / (h[i] - l[i])) if h[i] > l[i] else 0.5
        if i >= 5:
            s_qv6 = pref_qv[i + 1] - pref_qv[i - 5]
            s_tbq6 = pref_tbq[i + 1] - pref_tbq[i - 5]
            tbr_6[i] = (s_tbq6 / s_qv6) if s_qv6 > 0 else 0.5
        if i >= 287:
            s_qv24 = pref_qv[i + 1] - pref_qv[i - 287]
            s_tbq24 = pref_tbq[i + 1] - pref_tbq[i - 287]
            tbr_24h[i] = (s_tbq24 / s_qv24) if s_qv24 > 0 else 0.5

        if i >= 24 and c[i - 24] > 0:
            sym_ret = (c[i] - c[i - 24]) / c[i - 24]
            idx_now = bisect.bisect_right(btc_ts, t[i]) - 1
            idx_prev = bisect.bisect_right(btc_ts, t[i - 24]) - 1
            if idx_now >= 0 and idx_prev >= 0 and btc_closes[idx_prev] > 0:
                btc_ret = (btc_closes[idx_now] - btc_closes[idx_prev]) / btc_closes[idx_prev]
                rs_2h[i] = sym_ret - btc_ret

        if i >= 288 and c[i - 288] > 0:
            sym_ret24 = (c[i] - c[i - 288]) / c[i - 288]
            idx_now = bisect.bisect_right(btc_ts, t[i]) - 1
            idx_prev = bisect.bisect_right(btc_ts, t[i - 288]) - 1
            if idx_now >= 0 and idx_prev >= 0 and btc_closes[idx_prev] > 0:
                btc_ret24 = (btc_closes[idx_now] - btc_closes[idx_prev]) / btc_closes[idx_prev]
                rs_24h[i] = sym_ret24 - btc_ret24

    return {
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "qv": qv,
        "t": t,
        "sma7": sma7,
        "sma20": sma20,
        "sma60": sma60,
        "sma99": sma99,
        "avg_qv20": avg_qv20,
        "bb_lower": bb_lower,
        "bb_width": bb_width,
        "vwap": vwap,
        "macd_line": macd_line,
        "macd_hist": macd_hist,
        "sk": sk,
        "sd": sd,
        "tbr_6": tbr_6,
        "clv": clv,
        "rs_2h": rs_2h,
        "rs_24h": rs_24h,
        "tbr_24h": tbr_24h,
    }


def _check_m5_squeeze(ind: dict, i: int) -> bool:
    if i < 110:
        return False
    c = ind["c"][i]
    sma7 = ind["sma7"][i]
    sma20 = ind["sma20"][i]
    sma99 = ind["sma99"][i]
    bbw = ind["bb_width"][i]
    ml = ind["macd_line"][i]
    sk = ind["sk"][i]
    sd = ind["sd"][i]
    sk_prev = ind["sk"][i - 1]
    sd_prev = ind["sd"][i - 1]
    if any(v is None for v in (sma7, sma20, sma99, bbw, ml, sk, sd, sk_prev, sd_prev)):
        return False
    if not (c > sma20 > sma99 and sma7 >= sma20 and c > ind["vwap"][i]):  # type: ignore[operator]
        return False
    win_bbw = [ind["bb_width"][j] for j in range(max(0, i - 35), i + 1) if ind["bb_width"][j] is not None]
    if len(win_bbw) < 20:
        return False
    max_bbw = max(win_bbw)
    if not (max_bbw >= 0.025 and bbw <= 0.65 * max_bbw and bbw <= 0.045):  # type: ignore[operator]
        return False
    if ml <= 0:  # type: ignore[operator]
        return False
    recent_sk = [ind["sk"][j] for j in range(max(0, i - 3), i + 1) if ind["sk"][j] is not None]
    return bool(recent_sk and min(recent_sk) <= 25.0 and sk > sd and sk_prev <= sd_prev)  # type: ignore[operator]


def _check_entry(variant: str, ind: dict, i: int) -> bool:
    if variant in ("H0_M5_BASE", "H1_M5_RS_POS", "H2_M5_TBR", "H3_M5_RS_TBR"):
        if not _check_m5_squeeze(ind, i):
            return False
        if variant == "H0_M5_BASE":
            return True
        if variant == "H1_M5_RS_POS":
            return ind["rs_2h"][i] is not None and ind["rs_2h"][i] > 0.0
        if variant == "H2_M5_TBR":
            return ind["tbr_6"][i] >= 0.52
        return (ind["rs_2h"][i] is not None and ind["rs_2h"][i] > 0.0) and ind["tbr_6"][i] >= 0.52

    if variant == "S3_STAIRCASE_VOL":
        if i < 110:
            return False
        c = ind["c"][i]
        sma7, sma20, sma60, sma99 = ind["sma7"][i], ind["sma20"][i], ind["sma60"][i], ind["sma99"][i]
        ml, mh, mh_prev, avg_qv = ind["macd_line"][i], ind["macd_hist"][i], ind["macd_hist"][i - 1], ind["avg_qv20"][i]
        bbw, bbw_prev, sk, sd = ind["bb_width"][i], ind["bb_width"][i - 3], ind["sk"][i], ind["sd"][i]
        if any(v is None for v in (sma7, sma20, sma60, sma99, ml, mh, mh_prev, avg_qv, bbw, bbw_prev, sk, sd)):
            return False
        if avg_qv <= 0 or sma99 <= 0:  # type: ignore[operator]
            return False
        if not (c > sma99 and c > ind["vwap"][i] and sma7 > sma20 > sma99 and c > sma60):  # type: ignore[operator]
            return False
        fresh = any(ind["sma99"][j] is not None and ind["c"][j] <= ind["sma99"][j] * 1.002 for j in range(i - 12, i))
        if not fresh or not (ml > 0 and mh > mh_prev and mh > 0):  # type: ignore[operator]
            return False
        greens = sum(1 for j in range(i - 2, i + 1) if ind["c"][j] > ind["o"][j])
        dist = (c - sma99) / sma99  # type: ignore[operator]
        stair = ind["l"][i] >= ind["l"][i - 1] * 0.998 and ind["l"][i - 1] >= ind["l"][i - 2] * 0.998
        vol_ratio = ind["qv"][i] / avg_qv  # type: ignore[operator]
        return bool(
            greens >= 2 and dist <= 0.045 and stair and vol_ratio >= 2.0 and bbw > bbw_prev and sk > 50.0 and sk > sd
        )  # type: ignore[operator]

    if variant == "M2_RS_BTC_LEADER":
        if i < 110:
            return False
        c = ind["c"][i]
        sma7, sma20, sma99, rs = ind["sma7"][i], ind["sma20"][i], ind["sma99"][i], ind["rs_2h"][i]
        if any(v is None for v in (sma7, sma20, sma99, rs)) or sma99 <= 0:  # type: ignore[operator]
            return False
        dist = (c - sma99) / sma99  # type: ignore[operator]
        if not (
            rs >= 0.025
            and ind["tbr_6"][i] >= 0.60
            and c > ind["vwap"][i]
            and sma7 >= sma20
            and c > sma99 * 0.995
            and dist <= 0.045
        ):  # type: ignore[operator]
            return False
        return sum(1 for j in range(i - 2, i + 1) if ind["clv"][j] >= 0.60) >= 2

    return False


def _simulate_exit(bars: list[dict], ind: dict, entry_i: int, policy: str) -> tuple[int, float, str]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, "bad_entry"

    sig_i = entry_i - 1
    bb_lo = float(ind["bb_lower"][sig_i] or entry * 0.985)
    sma20_ref = float(ind["sma20"][sig_i] or entry * 0.985)

    if policy in ("C0_ORIG_4PCT", "C1_RUNNER_8PCT", "C2_RUNNER_12PCT"):
        struct_sl = min(bb_lo, sma20_ref * 0.992)
        sl_pct = max(0.012, min(0.025, (entry - struct_sl) / entry))
        stop_price = entry * (1.0 - sl_pct)
        be_trigger, be_price = 0.015, entry * 1.001
        if policy == "C0_ORIG_4PCT":
            tp_price, trail_trigger, trail_keep, max_hold = entry * 1.040, 0.015, 0.990, 48
        elif policy == "C1_RUNNER_8PCT":
            tp_price, trail_trigger, trail_keep, max_hold = entry * 1.080, 0.020, 0.988, 72
        else:
            tp_price, trail_trigger, trail_keep, max_hold = entry * 1.120, 0.025, 0.985, 96
    elif policy == "E1_SMA_TRAIL":
        raw_sl = (entry - sma20_ref * 0.992) / entry
        sl_pct = max(0.015, min(0.028, raw_sl))
        stop_price = entry * (1.0 - sl_pct)
        tp_price, be_trigger, be_price, trail_trigger, trail_keep, max_hold = (
            entry * 1.080,
            0.015,
            entry * 1.002,
            0.025,
            0.985,
            72,
        )
    else:  # X2_STAIRCASE_TRAIL
        raw_sl = (entry - sma20_ref * 0.992) / entry
        sl_pct = max(0.015, min(0.025, raw_sl))
        stop_price = entry * (1.0 - sl_pct)
        tp_price, be_trigger, be_price, trail_trigger, trail_keep, max_hold = (
            entry * 1.080,
            0.015,
            entry * 1.002,
            0.025,
            0.985,
            72,
        )

    peak = entry
    trail_armed = False
    end_i = min(len(bars) - 1, entry_i + max_hold - 1)
    for j in range(entry_i, end_i + 1):
        hi, lo = bars[j]["h"], bars[j]["l"]
        if lo <= stop_price:
            return j, (stop_price - entry) / entry, ("trailing_stop" if trail_armed else "initial_stop")
        if hi >= tp_price:
            return j, (tp_price - entry) / entry, "take_profit"
        if hi > peak:
            peak = hi
        peak_ret = (peak - entry) / entry
        if peak_ret >= be_trigger:
            stop_price = max(stop_price, be_price)
        if peak_ret >= trail_trigger:
            trail_armed = True
            stop_price = max(stop_price, peak * trail_keep)
    return end_i, (bars[end_i]["c"] - entry) / entry, "time_exit"


def _build_hourly_leaders(
    bars_by_sym: dict[str, list[dict]], indicators: dict[str, dict], top_k: int = 8
) -> tuple[dict[int, set[str]], dict[str, float]]:
    """Her saat başında (3600s) geçmiş 24s (RS_24h*0.65 + TBR_24h*0.35) skoruna göre Top-K lider semboller."""
    # Zaman çizelgesi
    all_ts = sorted({b["t"] for sym, bars in bars_by_sym.items() if sym != "BTCTRY" for b in bars})
    if not all_ts:
        return {}, {}
    min_h = (all_ts[0] // 3600) * 3600
    max_h = (all_ts[-1] // 3600) * 3600

    sym_ts = {sym: indicators[sym]["t"] for sym in bars_by_sym if sym != "BTCTRY"}
    leaders_by_hour: dict[int, set[str]] = {}
    night_total_hrs = 0
    night_leader_hrs = 0
    night_pre_16 = False

    for hr in range(min_h, max_h + 3600, 3600):
        scored = []
        for sym, ts_list in sym_ts.items():
            idx = bisect.bisect_right(ts_list, hr) - 1
            if idx < 288:
                continue
            rs24 = indicators[sym]["rs_24h"][idx]
            tbr24 = indicators[sym]["tbr_24h"][idx]
            if rs24 is not None:
                scored.append((sym, float(rs24), float(tbr24)))
        if len(scored) < top_k:
            continue

        n = len(scored)
        by_rs = {s: rank / max(1, n - 1) for rank, (s, _, _) in enumerate(sorted(scored, key=lambda x: x[1]))}
        by_tbr = {s: rank / max(1, n - 1) for rank, (s, _, _) in enumerate(sorted(scored, key=lambda x: x[2]))}
        combined = sorted(
            ((s, 0.65 * by_rs[s] + 0.35 * by_tbr[s]) for s, _, _ in scored),
            key=lambda x: x[1],
            reverse=True,
        )
        top_set = {s for s, _ in combined[:top_k]}
        leaders_by_hour[hr] = top_set

        if "NIGHTTRY" in by_rs:
            night_total_hrs += 1
            if "NIGHTTRY" in top_set:
                night_leader_hrs += 1
            dt_trt = datetime.fromtimestamp(hr, tz=ISTANBUL)
            if dt_trt.strftime("%m-%d %H:%M") in ("12-03 15:00", "12-03 16:00") and "NIGHTTRY" in top_set:
                night_pre_16 = True

    night_stats = {
        "total_hrs": float(night_total_hrs),
        "leader_hrs": float(night_leader_hrs),
        "pct": (night_leader_hrs / night_total_hrs * 100.0) if night_total_hrs > 0 else 0.0,
        "pre_16_leader": 1.0 if night_pre_16 else 0.0,
    }
    return leaders_by_hour, night_stats


def _summarize(trades: list[dict], cost_bps: float) -> dict:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "net_bps": 0.0, "pf": 0.0, "max_dd_pct": 0.0}
    cost = cost_bps / 10_000.0
    net_list = [t["gross"] - cost for t in trades]
    wins = sum(1 for x in net_list if x > 0)
    pos = sum(x for x in net_list if x > 0)
    neg = -sum(x for x in net_list if x < 0)
    pf = (pos / neg) if neg > 0 else (99.0 if pos > 0 else 0.0)
    eq, peak, max_dd = 1.0, 1.0, 0.0
    for r in net_list:
        eq *= 1.0 + r
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak)
    return {
        "n": n,
        "wr": (wins / n) * 100.0,
        "net_bps": statistics.fmean(net_list) * 10_000.0,
        "pf": pf,
        "max_dd_pct": max_dd * 100.0,
    }


def _run_sim(
    bars_by_sym: dict[str, list[dict]],
    indicators: dict[str, dict],
    var: str,
    pol: str,
    split_t: int,
    leaders_by_hour: dict[int, set[str]] | None = None,
) -> tuple[list[dict], list[dict]]:
    is_trades, oos_trades = [], []
    for sym, bars in bars_by_sym.items():
        if sym == "BTCTRY" or len(bars) < 150:
            continue
        ind = indicators[sym]
        i = 110
        while i < len(bars) - 2:
            if leaders_by_hour is not None:
                hr = (bars[i]["t"] // 3600) * 3600
                allowed = leaders_by_hour.get(hr)
                if not allowed or sym not in allowed:
                    i += 1
                    continue
            if _check_entry(var, ind, i):
                entry_i = i + 1
                exit_i, gross, reason = _simulate_exit(bars, ind, entry_i, pol)
                rec = {"symbol": sym, "ts": bars[entry_i]["t"], "gross": gross, "reason": reason}
                (is_trades if bars[entry_i]["t"] < split_t else oos_trades).append(rec)
                i = exit_i + 6
            else:
                i += 1
    is_trades.sort(key=lambda x: x["ts"])
    oos_trades.sort(key=lambda x: x["ts"])
    return is_trades, oos_trades


async def main() -> None:
    print("[1/4] Binance TR public 5m mumlar (son 30 gün) çekiliyor...", flush=True)
    bars_by_sym = await _load_universe_data(days=30)
    btc_bars = bars_by_sym.get("BTCTRY") or []
    if not btc_bars:
        raise RuntimeError("BTCTRY 5m verisi çekilemedi")

    btc_ts = [b["t"] for b in btc_bars]
    btc_closes = [b["c"] for b in btc_bars]
    min_t = min(b["t"] for bars in bars_by_sym.values() for b in bars)
    max_t = max(b["t"] for bars in bars_by_sym.values() for b in bars)
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(f"[2/4] {len(bars_by_sym)} sembol için indikatörler ve 24s lider skorları hesaplanıyor...", flush=True)
    indicators = {sym: _compute_all(bars, btc_ts, btc_closes) for sym, bars in bars_by_sym.items()}
    leaders_by_hour, night_stats = _build_hourly_leaders(bars_by_sym, indicators, top_k=8)

    # Bölüm A: M5 Squeeze + TBR/RS Hibrit & Uzun Runner
    print("[3/4] Bölüm A: M5 Squeeze Hibrit × Uzun Runner test ediliyor...", flush=True)
    part_a = []
    for var in ("H0_M5_BASE", "H1_M5_RS_POS", "H2_M5_TBR", "H3_M5_RS_TBR"):
        for pol in ("C0_ORIG_4PCT", "C1_RUNNER_8PCT", "C2_RUNNER_12PCT"):
            is_t, oos_t = _run_sim(bars_by_sym, indicators, var, pol, split_t, leaders_by_hour=None)
            part_a.append(
                {
                    "var": var,
                    "pol": pol,
                    "is_30": _summarize(is_t, 30.0),
                    "oos_30": _summarize(oos_t, 30.0),
                    "oos_40": _summarize(oos_t, 40.0),
                    "oos_10": _summarize(oos_t, 10.0),
                }
            )

    # Bölüm B: Tüm Evren vs Dinamik Top %20 Lider Evren (8 sembol)
    print("[4/4] Bölüm B: Tüm Evren vs Dinamik Top %20 Lider Evren karşılaştırılıyor...", flush=True)
    part_b = []
    b_combos = [
        ("H0_M5_BASE", "C0_ORIG_4PCT"),
        ("H0_M5_BASE", "C1_RUNNER_8PCT"),
        ("S3_STAIRCASE_VOL", "E1_SMA_TRAIL"),
        ("M2_RS_BTC_LEADER", "X2_STAIRCASE_TRAIL"),
    ]
    for var, pol in b_combos:
        is_all, oos_all = _run_sim(bars_by_sym, indicators, var, pol, split_t, leaders_by_hour=None)
        is_top, oos_top = _run_sim(bars_by_sym, indicators, var, pol, split_t, leaders_by_hour=leaders_by_hour)
        part_b.append(
            {
                "label": f"{var} × {pol}",
                "all_is": _summarize(is_all, 30.0),
                "all_oos": _summarize(oos_all, 30.0),
                "top_is": _summarize(is_top, 30.0),
                "top_oos": _summarize(oos_top, 30.0),
                "top_oos_40": _summarize(oos_top, 40.0),
            }
        )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# M5 Squeeze Hibrit & Dinamik Lider Evren (Top %20) 30 Günlük IS/OOS Raporu",
        "",
        f"- **Veri:** Binance TR Public 5m, {len(bars_by_sym)} sembol, `2026-11-03 → 2026-12-03` (Split: `{datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}`)",
        "- **Sıfır Look-Ahead:** Bar `i` kapanış sinyali → Bar `i+1` açılış girişi; aynı barda önce STOP.",
        "",
        "## Bölüm A — M5 Squeeze + RS_BTC / TBR Hibriti × Uzun Runner Çıkışlar",
        "",
        "| Giriş | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(part_a, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i3, o3, o4, o1 = r["is_30"], r["oos_30"], r["oos_40"], r["oos_10"]
        lines.append(
            f"| {r['var']} | {r['pol']} | {i3['n']} | {i3['net_bps']:+.1f} | "
            f"{o3['n']} | {o3['wr']:.1f}% | {o3['net_bps']:+.1f} | {o4['net_bps']:+.1f} | "
            f"{o1['net_bps']:+.1f} | {o3['pf']:.2f} | {o3['max_dd_pct']:.1f}% |"
        )

    lines.extend(
        [
            "",
            "## Bölüm B — Tüm Evren (41 Sembol) vs Dinamik Top %20 Lider Evren (8 Sembol)",
            "",
            f"- **Lider Kuralı:** Her saat başı son 24s `rank(RS_24h)*0.65 + rank(TBR_24h)*0.35` en iyi 8 sembol.",
            f"- **NIGHTTRY Liderlik İstatistiği:** {int(night_stats.get('leader_hrs', 0))}/{int(night_stats.get('total_hrs', 0))} saat (%{night_stats.get('pct', 0):.1f}) Top %20 içinde | `12-03 15:00–16:00` öncesi lider evrende miydi? **{'EVET' if night_stats.get('pre_16_leader') else 'HAYIR'}**",
            "",
            "| Strateji × Çıkış | Evren | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS PF | MaxDD% |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for r in part_b:
        ai, ao = r["all_is"], r["all_oos"]
        ti, to, to4 = r["top_is"], r["top_oos"], r["top_oos_40"]
        lines.append(
            f"| {r['label']} | Tüm (41) | {ai['n']} | {ai['net_bps']:+.1f} | {ao['n']} | {ao['wr']:.1f}% | {ao['net_bps']:+.1f} | — | {ao['pf']:.2f} | {ao['max_dd_pct']:.1f}% |"
        )
        lines.append(
            f"| {r['label']} | Top %20 (8) | {ti['n']} | {ti['net_bps']:+.1f} | {to['n']} | {to['wr']:.1f}% | {to['net_bps']:+.1f} | {to4['net_bps']:+.1f} | {to['pf']:.2f} | {to['max_dd_pct']:.1f}% |"
        )

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    asyncio.run(main())
