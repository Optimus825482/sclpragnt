#!/usr/bin/env python
"""NIGHTTRY 'Staircase Ignition' (Merdiven Rallisi Erken Tespit) 5m IS/OOS Backtesti.

Hipotez:
  5 dakikalık grafikte yatay/düşüş tabanından sonra SMA99 ve günlük UTC VWAP üzerine
  yeni kırılım yapan, SMA7 > SMA20 > SMA99 hizalanması kuran, MACD > 0 ve histogramı
  büyüyen, hacim artışı ile merdiven şeklinde ardışık yüksek dipler oluşturan semboller
  uzun soluklu merdiven rallilerine (NIGHTTRY 16:00 örneği gibi) dönüşür.

Protokol:
  - Veri: Binance TR public REST 5m mumlar (son 30 gün, en hacimli 40 TRY sembolü + NIGHTTRY + BTCTRY)
  - Kronolojik bölme: %60 In-Sample (Train) / %40 Out-of-Sample (Test)
  - Giriş: Bar `i` kapanışında sinyal, Bar `i+1` açılışında (`o[i+1]`) giriş (sıfır look-ahead)
  - Çıkış: Önce STOP kuralı (aynı barda hem SL hem TP görülürse STOP çalışır)
  - Maliyet: Baz 30 bps (komisyon + slippage), Stres 40 bps
"""

from __future__ import annotations

import asyncio
import bisect
import math
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_staircase_ignition.md"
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
    """Binance TR public API'den son `days` günün kapanmış 5m barlarını sayfalı çeker."""
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000
    end_ms = now_ms
    chunks: list[list[dict]] = []
    seen_ts: set[int] = set()

    for _ in range(12):  # 12 * 1000 * 5m = ~41 gün kapasite
        raw = await fetch_klines(symbol, "5m", limit=1000, end_time_ms=end_ms)
        if not raw:
            break
        batch = []
        first_open_ms = None
        for k in raw:
            if not isinstance(k, (list, tuple)) or len(k) < 8:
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

    sem = asyncio.Semaphore(6)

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


def _compute_indicators(bars: list[dict]) -> dict[str, list]:
    n = len(bars)
    o = [b["o"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    qv = [b["qv"] for b in bars]
    t = [b["t"] for b in bars]

    sma7 = _sma_series(c, 7)
    sma20 = _sma_series(c, 20)
    sma60 = _sma_series(c, 60)  # 15m SMA20 proxy
    sma99 = _sma_series(c, 99)
    avg_qv20 = _sma_series(qv, 20)

    # Bollinger (20, 2)
    bb_width: list[float | None] = [None] * n
    for i in range(19, n):
        mid = sma20[i]
        if not mid or mid <= 0:
            continue
        win = c[i - 19 : i + 1]
        sd = math.sqrt(sum((x - mid) ** 2 for x in win) / 20.0)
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
    for idx_pos, bar_idx in enumerate(macd_idx):
        macd_line[bar_idx] = macd_raw[idx_pos]
        if sig_vals[idx_pos] is not None:
            macd_hist[bar_idx] = macd_raw[idx_pos] - sig_vals[idx_pos]  # type: ignore[operator]

    sk, sd = _stoch_rsi_series(c, 14, 14, 3, 3)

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
        "bb_width": bb_width,
        "vwap": vwap,
        "macd_line": macd_line,
        "macd_hist": macd_hist,
        "sk": sk,
        "sd": sd,
    }


def _check_entry(variant: str, bars: list[dict], ind: dict, i: int) -> bool:
    if i < 110:
        return False
    c = ind["c"][i]
    sma7 = ind["sma7"][i]
    sma20 = ind["sma20"][i]
    sma60 = ind["sma60"][i]
    sma99 = ind["sma99"][i]
    vwap = ind["vwap"][i]
    ml = ind["macd_line"][i]
    mh = ind["macd_hist"][i]
    mh_prev = ind["macd_hist"][i - 1]
    avg_qv = ind["avg_qv20"][i]
    qv = ind["qv"][i]

    if any(v is None for v in (sma7, sma20, sma60, sma99, ml, mh, mh_prev, avg_qv)) or avg_qv <= 0 or sma99 <= 0:
        return False

    # Temel yön ve kırılım tazeliği
    if not (c > sma99 and c > vwap and sma7 > sma20 > sma99):  # type: ignore[operator]
        return False

    # Son 12 bar içinde fiyat SMA99 altından/yakınından çıkmış olmalı (fresh ignition)
    fresh_breakout = any(
        ind["sma99"][j] is not None and ind["c"][j] <= ind["sma99"][j] * 1.002 for j in range(max(0, i - 12), i)
    )
    if not fresh_breakout:
        return False

    # MACD > 0 ve histogram artıyor
    if not (ml > 0 and mh > mh_prev and mh > 0):  # type: ignore[operator]
        return False

    # Son 3 barda en az 2 yeşil mum
    greens = sum(1 for j in range(i - 2, i + 1) if ind["c"][j] > ind["o"][j])
    if greens < 2:
        return False

    vol_ratio = qv / avg_qv  # type: ignore[operator]
    if vol_ratio < 1.5:
        return False

    if variant == "S1_IGNITION_BASE":
        return True

    # Erken giriş tavanı + merdiven dipleri + 15m proxy (SMA60)
    dist_sma99 = (c - sma99) / sma99  # type: ignore[operator]
    staircase_lows = ind["l"][i] >= ind["l"][i - 1] * 0.998 and ind["l"][i - 1] >= ind["l"][i - 2] * 0.998
    if not (dist_sma99 <= 0.045 and staircase_lows and c > sma60):  # type: ignore[operator]
        return False

    if variant == "S2_STAIRCASE_EARLY":
        return True

    # S3_STAIRCASE_VOL: güçlü hacim + BB genişleme başlangıcı + Stoch RSI momentum
    bbw = ind["bb_width"][i]
    bbw_prev = ind["bb_width"][i - 3]
    sk = ind["sk"][i]
    sd = ind["sd"][i]
    if any(v is None for v in (bbw, bbw_prev, sk, sd)):
        return False
    return bool(vol_ratio >= 2.0 and bbw > bbw_prev and sk > 50.0 and sk > sd)  # type: ignore[operator]


def _simulate_exit(bars: list[dict], ind: dict, entry_i: int, policy: str) -> tuple[int, float, float, float, str, int]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, 0.0, 0.0, "bad_entry", 0

    if policy == "E1_SMA_TRAIL":
        sma20_ref = ind["sma20"][entry_i - 1] or (entry * 0.985)
        raw_sl = (entry - float(sma20_ref) * 0.992) / entry
        sl_pct = max(0.015, min(0.028, raw_sl))
        stop_price = entry * (1.0 - sl_pct)
        tp_price = entry * 1.080
        be_trigger = 0.015
        trail_trigger = 0.025
        trail_keep = 0.985
        max_hold = 72  # 6 saat
    else:  # E2_WIDE_RUNNER
        stop_price = entry * 0.975
        tp_price = entry * 1.120
        be_trigger = 0.020
        trail_trigger = 0.020
        trail_keep = 0.982
        max_hold = 96  # 8 saat

    peak = entry
    mfe = 0.0
    mae = 0.0
    trail_armed = False
    end_i = min(len(bars) - 1, entry_i + max_hold - 1)

    for j in range(entry_i, end_i + 1):
        hi = bars[j]["h"]
        lo = bars[j]["l"]
        mfe = max(mfe, (hi - entry) / entry)
        mae = min(mae, (lo - entry) / entry)

        # Önce STOP
        if lo <= stop_price:
            reason = "trailing_stop" if trail_armed else "initial_stop"
            return j, (stop_price - entry) / entry, mfe, mae, reason, (j - entry_i + 1)

        if hi >= tp_price:
            return j, (tp_price - entry) / entry, mfe, mae, "take_profit", (j - entry_i + 1)

        if hi > peak:
            peak = hi
        peak_ret = (peak - entry) / entry
        if peak_ret >= be_trigger:
            stop_price = max(stop_price, entry * 1.002)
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
            "avg_hold_min": 0.0,
            "mfe_pct": 0.0,
            "mae_pct": 0.0,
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
        "avg_hold_min": statistics.fmean(t["hold_bars"] * 5 for t in trades),
        "mfe_pct": statistics.fmean(t["mfe"] for t in trades) * 100.0,
        "mae_pct": statistics.fmean(t["mae"] for t in trades) * 100.0,
    }


async def run_backtest() -> None:
    print("[1/3] Binance TR public 5m mumlar (son 30 gün) çekiliyor...", flush=True)
    bars_by_sym = await _load_universe_data(days=30)
    btc_bars = bars_by_sym.get("BTCTRY") or []
    if not btc_bars:
        raise RuntimeError("BTCTRY 5m verisi çekilemedi")

    btc_ts = [b["t"] for b in btc_bars]
    btc_1h_ret = [
        (btc_bars[i]["c"] - btc_bars[i - 12]["c"]) / btc_bars[i - 12]["c"] if i >= 12 else 0.0
        for i in range(len(btc_bars))
    ]

    min_t = min(b["t"] for bars in bars_by_sym.values() for b in bars)
    max_t = max(b["t"] for bars in bars_by_sym.values() for b in bars)
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(bars_by_sym)} sembol için indikatörler hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        flush=True,
    )
    indicators = {sym: _compute_indicators(bars) for sym, bars in bars_by_sym.items()}

    variants = ["S1_IGNITION_BASE", "S2_STAIRCASE_EARLY", "S3_STAIRCASE_VOL"]
    policies = ["E1_SMA_TRAIL", "E2_WIDE_RUNNER"]

    results: list[dict] = []
    night_trades: dict[str, list[dict]] = {}

    print("[3/3] Staircase Ignition × Çıkış simülasyonları çalıştırılıyor...", flush=True)
    for var in variants:
        for pol in policies:
            is_trades: list[dict] = []
            oos_trades: list[dict] = []
            reason_counts: Counter[str] = Counter()
            for sym, bars in bars_by_sym.items():
                if sym == "BTCTRY" or len(bars) < 150:
                    continue
                ind = indicators[sym]
                i = 110
                while i < len(bars) - 2:
                    if _check_entry(var, bars, ind, i):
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
                        i = exit_i + 6  # 30 dk cooldown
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
                    "oos_btc_up": _summarize([t for t in oos_trades if t["regime"] == "BTC_UP"], 30.0),
                    "oos_btc_dn": _summarize([t for t in oos_trades if t["regime"] == "BTC_DOWN"], 30.0),
                    "reasons": dict(reason_counts),
                }
            )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# NIGHTTRY 'Staircase Ignition' (Merdiven Rallisi Erken Tespit) 5m IS/OOS Backtest Raporu",
        "",
        f"- **Veri Kaynağı:** Binance TR Public REST 5m mumlar, {len(bars_by_sym)} sembol (en aktif 40 TRY + NIGHTTRY + TRUMPTRY + BTCTRY)",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')} → {datetime.fromtimestamp(max_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        f"- **IS / OOS Bölümü (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        "- **Giriş:** Bar `i` kapanış sinyali → Bar `i+1` açılışı (`o[i+1]`), sıfır look-ahead",
        "- **Maliyet:** Baz Taker = 30 bps (komisyon + slippage), Stres = 40 bps",
        "",
        "## In-Sample (%60) & Out-of-Sample (%40) Karşılaştırması",
        "",
        "| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS PF | MaxDD% | Ort. Tutma |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i30, o30, o40 = r["is_30"], r["oos_30"], r["oos_40"]
        lines.append(
            f"| {r['variant']} | {r['policy']} | {i30['n']} | {i30['net_bps']:+.1f} | "
            f"{o30['n']} | {o30['wr']:.1f}% | {o30['net_bps']:+.1f} | {o40['net_bps']:+.1f} | "
            f"{o30['pf']:.2f} | {o30['max_dd_pct']:.1f}% | {o30['avg_hold_min']:.0f} dk |"
        )

    lines.extend(
        [
            "",
            "## OOS BTC Rejim Kırılımı ve Çıkış Nedenleri (30 bps)",
            "",
            "| Varyant | Çıkış | BTC_UP N | BTC_UP Net | BTC_DOWN N | BTC_DOWN Net | Çıkış Dağılımı |",
            "|---|---|---:|---:|---:|---:|---|",
        ]
    )
    for r in results:
        bu, bd = r["oos_btc_up"], r["oos_btc_dn"]
        reason_str = ", ".join(f"{k}:{v}" for k, v in sorted(r["reasons"].items())) or "—"
        lines.append(
            f"| {r['variant']} | {r['policy']} | {bu['n']} | {bu['net_bps']:+.1f} | "
            f"{bd['n']} | {bd['net_bps']:+.1f} | {reason_str} |"
        )

    lines.extend(["", "## NIGHTTRY Özel İşlem Geçmişi (Son 30 Gün)", ""])
    if not night_trades:
        lines.append("NIGHTTRY üzerinde son 30 günde eşleşen sinyal bulunamadı.")
    else:
        for key, n_list in night_trades.items():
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
                    f"{net_pct:+.2f}% | {t['hold_bars'] * 5} dk | {t['reason']} |"
                )
            lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines[:28]))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    asyncio.run(run_backtest())
