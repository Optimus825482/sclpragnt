#!/usr/bin/env python
"""NIGHTTRY 'Staircase 15m + Kaufman ER + Anti-Spike + MTF' 90 Günlük IS/OOS Backtesti.

Hipotez:
  5m gürültüsü yerine 15m zaman diliminde; tek mumda patlayıp sönen yapay pumplar yerine
  (Anti-Spike) yüksek Kaufman Verimlilik Oranı (ER >= 0.60) ile pürüzsüz merdiven gibi
  yükselen, BTC'den pozitif ayrışan (RS_2h >= %1.5), 1h MACD pozitif ve günlük VWAP
  üzerinde kalan semboller sürdürülebilir çıkış yakalar.

Protokol:
  - Veri: Binance TR Public REST 15m mumlar (son 90 gün, en aktif 40 TRY + NIGHTTRY + TRUMPTRY + BTCTRY)
  - Bölme: Kronolojik %60 In-Sample / %40 Out-of-Sample
  - Giriş: Bar `i` kapanışında karar, Bar `i+1` açılışında (`o[i+1]`) giriş (sıfır look-ahead)
  - Çıkış: Önce STOP kuralı (aynı barda hem SL hem TP görülürse STOP çalışır)
  - Maliyet: Baz 30 bps, Stres 40 bps, Maker 10 bps
"""

from __future__ import annotations

import asyncio
import bisect
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_staircase_15m_er.md"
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


async def _fetch_90d_15m(symbol: str, days: int = 90) -> list[dict]:
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000
    end_ms = now_ms
    chunks: list[list[dict]] = []
    seen_ts: set[int] = set()

    for _ in range(11):  # 11 * 1000 * 15m = ~114 gün kapasite
        raw = None
        for attempt in range(3):
            try:
                raw = await fetch_klines(symbol, "15m", limit=1000, end_time_ms=end_ms)
                break
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.6 * (attempt + 1))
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


async def _load_universe_data(days: int = 90) -> dict[str, list[dict]]:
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
                bars = await _fetch_90d_15m(sym, days=days)
                return sym, bars
            except Exception as exc:
                print(f"  [WARN] {sym} veri çekilemedi: {exc}", flush=True)
                return sym, []

    pairs = await asyncio.gather(*(load_one(s) for s in symbols))
    return {sym: bars for sym, bars in pairs if len(bars) >= 200}


def _compute_indicators(
    bars: list[dict],
    btc_ts: list[int],
    btc_closes: list[float],
    btc_1h_ret_series: list[float],
) -> dict[str, list]:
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
    sma80 = _sma_series(c, 80)  # 1h SMA20 proxy

    # Sentetik 1h MACD (15m barlar üzerinde EMA48 - EMA104, sinyal EMA36)
    ema48 = _ema_series(c, 48)
    ema104 = _ema_series(c, 104)
    macd_raw = []
    macd_idx = []
    macd_1h: list[float | None] = [None] * n
    macd_1h_hist: list[float | None] = [None] * n
    for i in range(n):
        if ema48[i] is not None and ema104[i] is not None:
            macd_raw.append(ema48[i] - ema104[i])  # type: ignore[operator]
            macd_idx.append(i)
    sig_vals = _ema_series(macd_raw, 36)
    for pos, idx in enumerate(macd_idx):
        macd_1h[idx] = macd_raw[pos]
        if sig_vals[pos] is not None:
            macd_1h_hist[idx] = macd_raw[pos] - sig_vals[pos]  # type: ignore[operator]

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

    er_8: list[float | None] = [None] * n
    max_bar_ret_8: list[float] = [0.0] * n
    max_red_8: list[float] = [0.0] * n
    ret_2h: list[float | None] = [None] * n
    rs_2h: list[float | None] = [None] * n
    btc_1h_aligned: list[float] = [0.0] * n
    vol_exp: list[float | None] = [None] * n
    tbr_4: list[float] = [0.5] * n

    for i in range(n):
        if i >= 3:
            s_qv = sum(qv[i - 3 : i + 1])
            s_tbq = sum(tbq[i - 3 : i + 1])
            tbr_4[i] = (s_tbq / s_qv) if s_qv > 0 else 0.5

        if i >= 23:
            base_qv = sum(qv[i - 23 : i - 3]) / 20.0
            cur_qv = sum(qv[i - 3 : i + 1]) / 4.0
            if base_qv > 0:
                vol_exp[i] = cur_qv / base_qv

        if i >= 8 and c[i - 8] > 0:
            net_move = c[i] - c[i - 8]
            path = sum(abs(c[j] - c[j - 1]) for j in range(i - 7, i + 1))
            er_8[i] = (net_move / path) if path > 0 else 0.0
            ret_2h[i] = net_move / c[i - 8]

            mb = 0.0
            mr = 0.0
            for j in range(i - 7, i + 1):
                if o[j] > 0:
                    r = (c[j] - o[j]) / o[j]
                    if r > mb:
                        mb = r
                    if -r > mr:
                        mr = -r
            max_bar_ret_8[i] = mb
            max_red_8[i] = mr

            idx_now = bisect.bisect_right(btc_ts, t[i]) - 1
            idx_prev = bisect.bisect_right(btc_ts, t[i - 8]) - 1
            if idx_now >= 0 and idx_prev >= 0 and btc_closes[idx_prev] > 0:
                btc_ret = (btc_closes[idx_now] - btc_closes[idx_prev]) / btc_closes[idx_prev]
                rs_2h[i] = ret_2h[i] - btc_ret  # type: ignore[operator]
                btc_1h_aligned[i] = btc_1h_ret_series[idx_now]

    return {
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "t": t,
        "sma7": sma7,
        "sma20": sma20,
        "sma80": sma80,
        "macd_1h": macd_1h,
        "macd_1h_hist": macd_1h_hist,
        "vwap": vwap,
        "er_8": er_8,
        "max_bar_ret_8": max_bar_ret_8,
        "max_red_8": max_red_8,
        "ret_2h": ret_2h,
        "rs_2h": rs_2h,
        "btc_1h": btc_1h_aligned,
        "vol_exp": vol_exp,
        "tbr_4": tbr_4,
    }


def _is_staircase_setup(ind: dict, j: int, *, min_er: float = 0.60, max_spike: float = 0.028) -> bool:
    c = ind["c"][j]
    sma20 = ind["sma20"][j]
    sma80 = ind["sma80"][j]
    ret_2h = ind["ret_2h"][j]
    er_8 = ind["er_8"][j]
    vol_exp = ind["vol_exp"][j]
    if any(v is None for v in (sma20, sma80, ret_2h, er_8, vol_exp)):
        return False
    return bool(
        c > sma20 > sma80  # type: ignore[operator]
        and 0.015 <= ret_2h <= 0.055  # type: ignore[operator]
        and vol_exp >= 1.3  # type: ignore[operator]
        and er_8 >= min_er  # type: ignore[operator]
        and ind["max_bar_ret_8"][j] <= max_spike
        and ind["max_red_8"][j] <= 0.015
    )


def _check_entry(variant: str, ind: dict, i: int) -> bool:
    if i < 150:
        return False
    c = ind["c"][i]
    sma7 = ind["sma7"][i]
    sma20 = ind["sma20"][i]
    sma80 = ind["sma80"][i]
    ret_2h = ind["ret_2h"][i]
    vol_exp = ind["vol_exp"][i]
    if any(v is None for v in (sma7, sma20, sma80, ret_2h, vol_exp)):
        return False

    if variant == "B0_15M_TREND_BASE":
        return bool(c > sma20 > sma80 and 0.015 <= ret_2h <= 0.055 and vol_exp >= 1.3)  # type: ignore[operator]

    if variant == "E1_SMOOTH_ER":
        return _is_staircase_setup(ind, i, min_er=0.60, max_spike=0.028)

    if variant == "E2_SMOOTH_ER_RS":
        rs = ind["rs_2h"][i]
        return bool(_is_staircase_setup(ind, i) and rs is not None and rs >= 0.015)

    if variant == "E3_SMOOTH_ER_1H_MACD":
        m1h = ind["macd_1h"][i]
        mh1h = ind["macd_1h_hist"][i]
        return bool(
            _is_staircase_setup(ind, i)
            and m1h is not None
            and mh1h is not None
            and m1h > 0
            and mh1h > 0
            and c > ind["vwap"][i]
        )

    if variant == "E4_FULL_STAIRCASE":
        rs = ind["rs_2h"][i]
        m1h = ind["macd_1h"][i]
        return bool(
            _is_staircase_setup(ind, i)
            and rs is not None
            and rs >= 0.015
            and m1h is not None
            and m1h > 0
            and c > ind["vwap"][i]
            and ind["btc_1h"][i] >= -0.005
        )

    if variant == "E5_STAIRCASE_STEP_DIP":
        # Son 3 bar içinde (i-3..i-1) pürüzsüz merdiven koşulu oluşmuş ve şimdi bar i'de küçük nefeslenme
        had_setup = any(
            _is_staircase_setup(ind, j, min_er=0.55, max_spike=0.030)
            and (ind["rs_2h"][j] is not None and ind["rs_2h"][j] >= 0.015)
            and ind["c"][j] > ind["vwap"][j]
            for j in range(max(0, i - 3), i)
        )
        if not had_setup:
            return False
        breather = c <= ind["o"][i] or c <= ind["c"][i - 1]
        return bool(breather and c >= sma7 * 0.996 and ind["l"][i] > sma20 and c > ind["vwap"][i])  # type: ignore[operator]

    return False


def _simulate_exit(bars: list[dict], ind: dict, entry_i: int, policy: str) -> tuple[int, float, float, float, str, int]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, 0.0, 0.0, "bad_entry", 0

    if policy == "P1_TRAIL_2_6":
        stop_price = entry * 0.980
        tp_price = entry * 1.060
        be_trigger = 0.015
        be_price = entry * 1.0015
        trail_trigger = 0.025
        trail_keep = 0.985
        max_hold = 32  # 8 saat
        sma20_exit = False
    elif policy == "P2_WIDE_RUNNER":
        stop_price = entry * 0.975
        tp_price = entry * 1.100
        be_trigger = 0.020
        be_price = entry * 1.002
        trail_trigger = 0.030
        trail_keep = 0.980
        max_hold = 48  # 12 saat
        sma20_exit = False
    else:  # P3_SMA20_EXIT
        stop_price = entry * 0.975
        tp_price = entry * 1.150
        be_trigger = 0.020
        be_price = entry * 1.002
        trail_trigger = 9.99  # trailing yerine SMA20 kapanış altı çıkış
        trail_keep = 1.0
        max_hold = 64  # 16 saat
        sma20_exit = True

    peak = entry
    mfe = 0.0
    mae = 0.0
    trail_armed = False
    end_i = min(len(bars) - 1, entry_i + max_hold - 1)

    for j in range(entry_i, end_i + 1):
        hi = bars[j]["h"]
        lo = bars[j]["l"]
        cl = bars[j]["c"]
        mfe = max(mfe, (hi - entry) / entry)
        mae = min(mae, (lo - entry) / entry)

        if lo <= stop_price:
            reason = "trailing_stop" if trail_armed else "initial_stop"
            return j, (stop_price - entry) / entry, mfe, mae, reason, (j - entry_i + 1)

        if hi >= tp_price:
            return j, (tp_price - entry) / entry, mfe, mae, "take_profit", (j - entry_i + 1)

        if sma20_exit and j > entry_i and ind["sma20"][j] is not None and cl < ind["sma20"][j]:
            return j, (cl - entry) / entry, mfe, mae, "sma20_break", (j - entry_i + 1)

        if hi > peak:
            peak = hi
        peak_ret = (peak - entry) / entry
        if peak_ret >= be_trigger:
            stop_price = max(stop_price, be_price)
        if peak_ret >= trail_trigger:
            trail_armed = True
            stop_price = max(stop_price, peak * trail_keep)

    exit_price = bars[end_i]["c"]
    return end_i, (exit_price - entry) / entry, mfe, mae, "time_exit", (end_i - entry_i + 1)


def _btc_regime(ts: int, btc_ts: list[int], btc_1h_ret: list[float]) -> str:
    idx = bisect.bisect_right(btc_ts, ts) - 1
    if idx < 0:
        return "UNKNOWN"
    return "BTC_UP" if btc_1h_ret[idx] >= 0 else "BTC_DOWN"


def _summarize(trades: list[dict], cost_bps: float) -> dict:
    n = len(trades)
    if n == 0:
        return {
            "n": 0,
            "wr": 0.0,
            "gross_bps": 0.0,
            "net_bps": 0.0,
            "pf": 0.0,
            "max_dd_pct": 0.0,
            "avg_hold_hr": 0.0,
        }
    cost = cost_bps / 10_000.0
    gross_list = [t["gross"] for t in trades]
    net_list = [t["gross"] - cost for t in trades]
    wins = sum(1 for x in net_list if x > 0)
    pos_sum = sum(x for x in net_list if x > 0)
    neg_sum = -sum(x for x in net_list if x < 0)
    pf = (pos_sum / neg_sum) if neg_sum > 0 else (99.0 if pos_sum > 0 else 0.0)

    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in net_list:
        eq *= 1.0 + r
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak
        if dd > max_dd:
            max_dd = dd

    return {
        "n": n,
        "wr": (wins / n) * 100.0,
        "gross_bps": statistics.fmean(gross_list) * 10_000.0,
        "net_bps": statistics.fmean(net_list) * 10_000.0,
        "pf": pf,
        "max_dd_pct": max_dd * 100.0,
        "avg_hold_hr": statistics.fmean(t["hold_bars"] * 0.25 for t in trades),
    }


async def run_backtest() -> None:
    print("[1/3] Binance TR public 15m mumlar (son 90 gün) çekiliyor...", flush=True)
    bars_by_sym = await _load_universe_data(days=90)
    btc_bars = bars_by_sym.get("BTCTRY") or []
    if not btc_bars:
        raise RuntimeError("BTCTRY 15m verisi çekilemedi")

    btc_ts = [b["t"] for b in btc_bars]
    btc_closes = [b["c"] for b in btc_bars]
    btc_1h_ret = [
        (btc_bars[i]["c"] - btc_bars[i - 4]["c"]) / btc_bars[i - 4]["c"] if i >= 4 else 0.0
        for i in range(len(btc_bars))
    ]

    min_t = min(b["t"] for bars in bars_by_sym.values() for b in bars)
    max_t = max(b["t"] for bars in bars_by_sym.values() for b in bars)
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(bars_by_sym)} sembol için 15m ER + MTF indikatörleri hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        flush=True,
    )
    indicators = {sym: _compute_indicators(bars, btc_ts, btc_closes, btc_1h_ret) for sym, bars in bars_by_sym.items()}

    variants = [
        "B0_15M_TREND_BASE",
        "E1_SMOOTH_ER",
        "E2_SMOOTH_ER_RS",
        "E3_SMOOTH_ER_1H_MACD",
        "E4_FULL_STAIRCASE",
        "E5_STAIRCASE_STEP_DIP",
    ]
    policies = ["P1_TRAIL_2_6", "P2_WIDE_RUNNER", "P3_SMA20_EXIT"]

    results: list[dict] = []
    night_trades: dict[str, list[dict]] = {}

    print("[3/3] 15m Staircase ER × Çıkış simülasyonları çalıştırılıyor...", flush=True)
    for var in variants:
        for pol in policies:
            is_trades: list[dict] = []
            oos_trades: list[dict] = []
            reason_counts: Counter[str] = Counter()
            for sym, bars in bars_by_sym.items():
                if sym == "BTCTRY" or len(bars) < 200:
                    continue
                ind = indicators[sym]
                i = 150
                while i < len(bars) - 2:
                    if _check_entry(var, ind, i):
                        entry_i = i + 1
                        exit_i, gross, mfe, mae, reason, hold_bars = _simulate_exit(bars, ind, entry_i, pol)
                        rec = {
                            "symbol": sym,
                            "ts": bars[entry_i]["t"],
                            "exit_ts": bars[exit_i]["t"],
                            "entry_price": bars[entry_i]["o"],
                            "exit_price": bars[entry_i]["o"] * (1.0 + gross),
                            "gross": gross,
                            "mfe": mfe,
                            "mae": mae,
                            "reason": reason,
                            "hold_bars": hold_bars,
                            "regime": _btc_regime(bars[entry_i]["t"], btc_ts, btc_1h_ret),
                        }
                        if bars[entry_i]["t"] < split_t:
                            is_trades.append(rec)
                        else:
                            oos_trades.append(rec)
                            reason_counts[reason] += 1
                        if sym == "NIGHTTRY":
                            night_trades.setdefault(f"{var} × {pol}", []).append(rec)
                        i = exit_i + 2  # 30 dk cooldown
                    else:
                        i += 1

            is_trades.sort(key=lambda x: x["ts"])
            oos_trades.sort(key=lambda x: x["ts"])
            results.append(
                {
                    "variant": var,
                    "policy": pol,
                    "is_30": _summarize(is_trades, 30.0),
                    "oos_30": _summarize(oos_trades, 30.0),
                    "oos_40": _summarize(oos_trades, 40.0),
                    "oos_10": _summarize(oos_trades, 10.0),
                    "oos_btc_up": _summarize([t for t in oos_trades if t["regime"] == "BTC_UP"], 30.0),
                    "oos_btc_dn": _summarize([t for t in oos_trades if t["regime"] == "BTC_DOWN"], 30.0),
                    "reasons": dict(reason_counts),
                }
            )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# NIGHTTRY 'Staircase 15m + Kaufman ER + Anti-Spike + MTF' 90 Günlük IS/OOS Backtest Raporu",
        "",
        f"- **Veri Kaynağı:** Binance TR Public REST 15m mumlar, {len(bars_by_sym)} sembol (en aktif 40 TRY + NIGHTTRY + TRUMPTRY + BTCTRY)",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')} → {datetime.fromtimestamp(max_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        f"- **IS / OOS (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        "- **Giriş:** Bar `i` kapanışı sinyali → Bar `i+1` açılışı (`o[i+1]`), sıfır look-ahead",
        "- **Maliyet:** Baz Taker = 30 bps, Stres = 40 bps, Maker = 10 bps",
        "",
        "## In-Sample (%60) & Out-of-Sample (%40) Karşılaştırması",
        "",
        "| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% | Ort. Tutma |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i30, o30, o40, o10 = r["is_30"], r["oos_30"], r["oos_40"], r["oos_10"]
        lines.append(
            f"| {r['variant']} | {r['policy']} | {i30['n']} | {i30['net_bps']:+.1f} | "
            f"{o30['n']} | {o30['wr']:.1f}% | {o30['net_bps']:+.1f} | {o40['net_bps']:+.1f} | "
            f"{o10['net_bps']:+.1f} | {o30['pf']:.2f} | {o30['max_dd_pct']:.1f}% | {o30['avg_hold_hr']:.1f}s |"
        )

    lines.extend(
        [
            "",
            "## OOS BTC Rejim Kırılımı (En İyi 8 Kombinasyon · 30 bps)",
            "",
            "| Varyant | Çıkış | BTC_UP N | BTC_UP Net | BTC_DOWN N | BTC_DOWN Net | Çıkış Dağılımı |",
            "|---|---|---:|---:|---:|---:|---|",
        ]
    )
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True)[:8]:
        bu, bd = r["oos_btc_up"], r["oos_btc_dn"]
        reason_str = ", ".join(f"{k}:{v}" for k, v in sorted(r["reasons"].items())) or "—"
        lines.append(
            f"| {r['variant']} | {r['policy']} | {bu['n']} | {bu['net_bps']:+.1f} | "
            f"{bd['n']} | {bd['net_bps']:+.1f} | {reason_str} |"
        )

    lines.extend(["", "## NIGHTTRY Özel İşlem Geçmişi (E4 / E5 / E2)", ""])
    focus_keys = [
        k for k in night_trades if k.startswith(("E4_FULL_STAIRCASE", "E5_STAIRCASE_STEP_DIP", "E2_SMOOTH_ER_RS"))
    ]
    if not focus_keys:
        lines.append("NIGHTTRY üzerinde eşleşen sinyal bulunamadı.")
    else:
        for key in sorted(focus_keys):
            n_list = night_trades[key]
            nsum = _summarize(n_list, 30.0)
            lines.append(f"### {key} (N={nsum['n']}, WR={nsum['wr']:.1f}%, Net 30bps={nsum['net_bps']:+.1f} bps)")
            lines.append("")
            lines.append("| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |")
            lines.append("|---|---|---:|---:|---:|---:|---|")
            for t in n_list:
                t_in = datetime.fromtimestamp(t["ts"], tz=ISTANBUL).strftime("%m-%d %H:%M")
                t_out = datetime.fromtimestamp(t["exit_ts"], tz=ISTANBUL).strftime("%m-%d %H:%M")
                net_pct = (t["gross"] - 0.0030) * 100.0
                lines.append(
                    f"| {t_in} | {t_out} | {t['entry_price']:.4f} | {t['exit_price']:.4f} | "
                    f"{net_pct:+.2f}% | {t['hold_bars'] * 0.25:.1f}s | {t['reason']} |"
                )
            lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines[:30]))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    asyncio.run(run_backtest())
