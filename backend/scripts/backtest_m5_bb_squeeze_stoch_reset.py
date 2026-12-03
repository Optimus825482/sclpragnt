#!/usr/bin/env python
"""M5 Trend-Devam Bollinger Squeeze + Stoch RSI Reset — Sıfır Look-Ahead IS/OOS Backtesti.

Hipotez:
  5 dakikalık grafikte güçlü yükseliş trendi (Close > SMA20 > SMA99, SMA7 >= SMA20) ve
  günlük VWAP üzerinde tutunan bir sembolde, önceki yükseliş genişlemesi sonrası
  Bollinger bantlarının daralması (squeeze) ve Stoch RSI (14,14,3,3) indikatörünün
  aşırı satıma soğuması (<=20) yukarı yönlü patlama üretir.

Protokol:
  - Veri: PostgreSQL `historical_candles` (timeframe='5m'), son 90 gün, en aktif 40 TRY sembolü + TRUMPTRY + BTCTRY
  - Kronolojik bölme: %60 In-Sample (Train) / %40 Out-of-Sample (Test)
  - Giriş: Sinyal barı i kapanışında karar, bar i+1 açılışında (o[i+1]) giriş (sıfır look-ahead)
  - Çıkış: Önce STOP kuralı (aynı barda hem SL hem TP görülürse STOP çalışır)
  - Maliyet: Baz 30 bps (komisyon + slippage), Stres 40 bps, Maker 10 bps
"""

from __future__ import annotations

import bisect
import math
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_m5_bb_squeeze_stoch_reset.md"

sys.path.insert(0, str(SCRIPTS))
from exit_exhaustion_backtest import connect  # noqa: E402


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


def _compute_indicators(bars: list[dict]) -> dict[str, list]:
    n = len(bars)
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    qv = [b["qv"] for b in bars]
    t = [b["t"] for b in bars]

    sma7 = _sma_series(c, 7)
    sma20 = _sma_series(c, 20)
    sma99 = _sma_series(c, 99)
    avg_qv20 = _sma_series(qv, 20)

    # Bollinger (20, 2)
    bb_upper: list[float | None] = [None] * n
    bb_lower: list[float | None] = [None] * n
    bb_width: list[float | None] = [None] * n
    for i in range(19, n):
        mid = sma20[i]
        if not mid or mid <= 0:
            continue
        win = c[i - 19 : i + 1]
        var = sum((x - mid) ** 2 for x in win) / 20.0
        sd = math.sqrt(var)
        up = mid + 2.0 * sd
        lo = mid - 2.0 * sd
        bb_upper[i] = up
        bb_lower[i] = lo
        bb_width[i] = (up - lo) / mid

    # Daily UTC session VWAP
    vwap: list[float | None] = [None] * n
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
    macd_raw: list[float] = []
    macd_idx: list[int] = []
    macd_line: list[float | None] = [None] * n
    macd_signal: list[float | None] = [None] * n
    macd_hist: list[float | None] = [None] * n
    for i in range(n):
        if ema12[i] is not None and ema26[i] is not None:
            val = ema12[i] - ema26[i]  # type: ignore[operator]
            macd_line[i] = val
            macd_raw.append(val)
            macd_idx.append(i)
    sig_vals = _ema_series(macd_raw, 9)
    for idx_pos, bar_i in enumerate(macd_idx):
        if sig_vals[idx_pos] is not None and macd_line[bar_i] is not None:
            macd_signal[bar_i] = sig_vals[idx_pos]
            macd_hist[bar_i] = macd_line[bar_i] - sig_vals[idx_pos]  # type: ignore[operator]

    stoch_k, stoch_d = _stoch_rsi_series(c, 14, 14, 3, 3)

    # ATR 14 (Wilder)
    atr14: list[float | None] = [None] * n
    if n > 14:
        trs = [0.0] * n
        trs[0] = h[0] - l[0]
        for i in range(1, n):
            trs[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        atr = sum(trs[1:15]) / 14.0
        atr14[14] = atr
        for i in range(15, n):
            atr = (atr * 13.0 + trs[i]) / 14.0
            atr14[i] = atr

    return {
        "sma7": sma7,
        "sma20": sma20,
        "sma99": sma99,
        "bb_upper": bb_upper,
        "bb_lower": bb_lower,
        "bb_width": bb_width,
        "vwap": vwap,
        "macd_line": macd_line,
        "macd_signal": macd_signal,
        "macd_hist": macd_hist,
        "stoch_k": stoch_k,
        "stoch_d": stoch_d,
        "atr14": atr14,
        "avg_qv20": avg_qv20,
    }


def _load_5m_data() -> tuple[dict[str, list[dict]], list[int], list[float]]:
    conn = connect()
    try:
        top_syms = [
            r[0]
            for r in conn.execute(
                """select symbol from auto_paper_trades
                   where status='closed' and symbol like '%TRY'
                   group by symbol order by count(*) desc limit 40"""
            ).fetchall()
        ]
        all_syms = sorted(set(top_syms) | {"BTCTRY", "TRUMPTRY"})
        max_ms = conn.execute(
            "select max(open_time) from historical_candles where timeframe='5m' and symbol='BTCTRY'"
        ).fetchone()[0]
        min_ms = int(max_ms) - 90 * 86400 * 1000

        bars_by_sym: dict[str, list[dict]] = defaultdict(list)
        cur = conn.cursor(name="m5_bb_squeeze")
        cur.itersize = 30000
        cur.execute(
            """select symbol, open_time, open, high, low, close, quote_volume
               from historical_candles
               where timeframe='5m' and symbol = ANY(%s) and open_time >= %s and open_time <= %s
               order by symbol, open_time""",
            (all_syms, min_ms, int(max_ms)),
        )
        for sym, ot, o, h, l, c, qv in cur:
            bars_by_sym[sym].append(
                {
                    "t": int(ot) // 1000,
                    "o": float(o),
                    "h": float(h),
                    "l": float(l),
                    "c": float(c),
                    "qv": float(qv or 0.0),
                }
            )
        cur.close()
    finally:
        conn.close()

    btc_bars = bars_by_sym.get("BTCTRY", [])
    btc_ts = [b["t"] for b in btc_bars]
    btc_1h_ret: list[float] = [0.0] * len(btc_bars)
    for i in range(12, len(btc_bars)):
        prev = btc_bars[i - 12]["c"]
        btc_1h_ret[i] = ((btc_bars[i]["c"] - prev) / prev) if prev > 0 else 0.0
    return bars_by_sym, btc_ts, btc_1h_ret


def _btc_regime(ts: int, btc_ts: list[int], btc_1h_ret: list[float]) -> str:
    idx = bisect.bisect_right(btc_ts, ts) - 1
    if idx < 0:
        return "UNKNOWN"
    return "BTC_UP" if btc_1h_ret[idx] > 0 else "BTC_DOWN"


def _simulate_exit(
    bars: list[dict], ind: dict[str, list], entry_i: int, policy: str
) -> tuple[int, float, float, float, str]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, 0.0, 0.0, "INVALID"

    sig_i = entry_i - 1
    atr = ind["atr14"][sig_i] or (entry * 0.01)
    sma20_sig = ind["sma20"][sig_i] or entry
    bb_lo_sig = ind["bb_lower"][sig_i] or (entry * 0.985)

    if policy == "E1_FIXED_1.5_3.0":
        sl_price = entry * (1.0 - 0.015)
        tp_price = entry * (1.0 + 0.030)
        max_bars = 36
        trail_pct = None
    elif policy == "E2_STRUCTURAL_TRAIL":
        struct_sl = min(bb_lo_sig, sma20_sig * 0.992)
        sl_pct = max(0.012, min(0.025, (entry - struct_sl) / entry))
        sl_price = entry * (1.0 - sl_pct)
        tp_price = entry * (1.0 + 0.040)
        max_bars = 48
        trail_pct = 0.010
    else:  # E3_ATR_1.5_3.0
        atr_pct = max(0.008, min(0.020, (atr * 1.5) / entry))
        sl_price = entry * (1.0 - atr_pct)
        tp_price = entry * (1.0 + 2.0 * atr_pct)
        max_bars = 36
        trail_pct = None

    last_i = min(len(bars) - 1, entry_i + max_bars - 1)
    peak = entry
    mfe = 0.0
    mae = 0.0
    be_armed = False

    for j in range(entry_i, last_i + 1):
        bar = bars[j]
        hi = bar["h"]
        lo = bar["l"]
        mfe = max(mfe, (hi - entry) / entry)
        mae = min(mae, (lo - entry) / entry)

        # Önce STOP kuralı (aynı barda hem SL hem TP görülürse STOP çalışır)
        if lo <= sl_price:
            gross = (sl_price - entry) / entry
            return j, gross, mfe, mae, "TRAIL_STOP" if be_armed else "STOP"

        if hi >= tp_price:
            gross = (tp_price - entry) / entry
            return j, gross, mfe, mae, "TP"

        if trail_pct is not None:
            if hi > peak:
                peak = hi
            if (peak - entry) / entry >= 0.015:
                be_armed = True
                sl_price = max(sl_price, entry * 1.001, peak * (1.0 - trail_pct))

    exit_price = bars[last_i]["c"]
    gross = (exit_price - entry) / entry
    return last_i, gross, mfe, mae, "TIMEOUT"


def _check_entry(variant: str, bars: list[dict], ind: dict[str, list], i: int) -> bool:
    if i < 110:
        return False
    sma7 = ind["sma7"][i]
    sma20 = ind["sma20"][i]
    sma99 = ind["sma99"][i]
    vwap = ind["vwap"][i]
    bbw = ind["bb_width"][i]
    macd_l = ind["macd_line"][i]
    sk = ind["stoch_k"][i]
    sd = ind["stoch_d"][i]
    sk_prev = ind["stoch_k"][i - 1]
    sd_prev = ind["stoch_d"][i - 1]
    avg_qv = ind["avg_qv20"][i]
    c = bars[i]["c"]

    if any(v is None for v in (sma7, sma20, sma99, vwap, bbw)):
        return False

    trend_ok = c > sma20 > sma99 and c > vwap
    if variant == "B0_TREND_ONLY":
        return trend_ok

    if not (trend_ok and sma7 >= sma20):
        return False

    # Önce bir genişleme (expansion) olmuş, şimdi daralma (squeeze) içinde
    win_bbw = [ind["bb_width"][j] for j in range(i - 35, i + 1) if ind["bb_width"][j] is not None]
    if len(win_bbw) < 20:
        return False
    max_bbw = max(win_bbw)
    squeeze_ok = max_bbw >= 0.025 and bbw <= 0.65 * max_bbw and bbw <= 0.045
    if not squeeze_ok:
        return False

    if variant == "V1_SQUEEZE_STOCH":
        return sk is not None and sk <= 20.0

    if macd_l is None or macd_l <= 0:
        return False

    if variant == "V2_SQUEEZE_STOCH_MACD_POS":
        return sk is not None and sk <= 20.0

    if variant == "V3_SQUEEZE_STOCH_CROSS":
        if any(v is None for v in (sk, sd, sk_prev, sd_prev)):
            return False
        recent_sk = [ind["stoch_k"][j] for j in range(i - 3, i + 1) if ind["stoch_k"][j] is not None]
        return bool(recent_sk) and min(recent_sk) <= 25.0 and sk > sd and sk_prev <= sd_prev

    if variant == "V4_SQUEEZE_BREAKOUT":
        recent_sk = [ind["stoch_k"][j] for j in range(i - 6, i + 1) if ind["stoch_k"][j] is not None]
        if not recent_sk or min(recent_sk) > 25.0 or not avg_qv or avg_qv <= 0:
            return False
        prev_hi = max(bars[j]["h"] for j in range(i - 6, i))
        return c > prev_hi and bars[i]["qv"] >= 1.3 * avg_qv

    return False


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
        "mfe_pct": statistics.fmean(t["mfe"] for t in trades) * 100.0,
        "mae_pct": statistics.fmean(t["mae"] for t in trades) * 100.0,
    }


def main() -> None:
    print("[1/3] 5m mumlar PostgreSQL'den yükleniyor...", flush=True)
    bars_by_sym, btc_ts, btc_1h_ret = _load_5m_data()
    if not btc_ts:
        raise RuntimeError("BTCTRY 5m verisi bulunamadı")

    min_t = min(b["t"] for bars in bars_by_sym.values() for b in bars)
    max_t = max(b["t"] for bars in bars_by_sym.values() for b in bars)
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(bars_by_sym)} sembol için indikatörler hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        flush=True,
    )
    indicators = {sym: _compute_indicators(bars) for sym, bars in bars_by_sym.items()}

    variants = [
        "B0_TREND_ONLY",
        "V1_SQUEEZE_STOCH",
        "V2_SQUEEZE_STOCH_MACD_POS",
        "V3_SQUEEZE_STOCH_CROSS",
        "V4_SQUEEZE_BREAKOUT",
    ]
    policies = ["E1_FIXED_1.5_3.0", "E2_STRUCTURAL_TRAIL", "E3_ATR_1.5_3.0"]

    results: list[dict] = []
    trump_oos_trades: list[dict] = []

    print("[3/3] Strateji × Çıkış simülasyonları çalıştırılıyor...", flush=True)
    for var in variants:
        cooldown = 24 if var == "B0_TREND_ONLY" else 6
        for pol in policies:
            is_trades: list[dict] = []
            oos_trades: list[dict] = []
            for sym, bars in bars_by_sym.items():
                if sym == "BTCTRY" or len(bars) < 150:
                    continue
                ind = indicators[sym]
                i = 110
                while i < len(bars) - 2:
                    if _check_entry(var, bars, ind, i):
                        entry_i = i + 1
                        exit_i, gross, mfe, mae, reason = _simulate_exit(bars, ind, entry_i, pol)
                        rec = {
                            "symbol": sym,
                            "ts": bars[entry_i]["t"],
                            "gross": gross,
                            "mfe": mfe,
                            "mae": mae,
                            "reason": reason,
                            "regime": _btc_regime(bars[entry_i]["t"], btc_ts, btc_1h_ret),
                        }
                        if bars[entry_i]["t"] < split_t:
                            is_trades.append(rec)
                        else:
                            oos_trades.append(rec)
                            if (
                                sym == "TRUMPTRY"
                                and var == "V2_SQUEEZE_STOCH_MACD_POS"
                                and pol == "E2_STRUCTURAL_TRAIL"
                            ):
                                trump_oos_trades.append(rec)
                        i = exit_i + cooldown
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
                }
            )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# M5 Trend-Devam Bollinger Squeeze + Stoch RSI Reset Backtest Raporu",
        "",
        f"- **Veri Kaynağı:** PostgreSQL `historical_candles` (`timeframe='5m'`), {len(bars_by_sym)} sembol (en aktif 40 TRY + TRUMPTRY + BTCTRY)",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} → {datetime.fromtimestamp(max_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- **IS / OOS Bölümü (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "- **Giriş:** Bar `i` kapanışı sinyali → Bar `i+1` açılışı (`o[i+1]`), sıfır look-ahead",
        "- **Maliyet:** Baz Taker = 30 bps (komisyon + slippage), Stres = 40 bps, Maker = 10 bps",
        "",
        "## OOS (%40 Test) Özet Tablosu",
        "",
        "| Varyant | Çıkış | N (OOS) | WR% (30bps) | Brüt (bps) | Net 30bps | Net 40bps | Net 10bps (Maker) | PF (30bps) | MaxDD% | Avg MFE% | Avg MAE% |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        o30, o40, o10 = r["oos_30"], r["oos_40"], r["oos_10"]
        lines.append(
            f"| {r['variant']} | {r['policy']} | {o30['n']} | {o30['wr']:.1f}% | "
            f"{o30['gross_bps']:+.1f} | {o30['net_bps']:+.1f} | {o40['net_bps']:+.1f} | "
            f"{o10['net_bps']:+.1f} | {o30['pf']:.2f} | {o30['max_dd_pct']:.1f}% | "
            f"+{o30['mfe_pct']:.2f}% | {o30['mae_pct']:.2f}% |"
        )

    lines.extend(
        [
            "",
            "## OOS BTC Rejim Kırılımı (30 bps)",
            "",
            "| Varyant | Çıkış | BTC_UP N | BTC_UP Net (bps) | BTC_DOWN N | BTC_DOWN Net (bps) |",
            "|---|---|---:|---:|---:|---:|",
        ]
    )
    for r in results:
        bu, bd = r["oos_btc_up"], r["oos_btc_dn"]
        lines.append(
            f"| {r['variant']} | {r['policy']} | {bu['n']} | {bu['net_bps']:+.1f} | {bd['n']} | {bd['net_bps']:+.1f} |"
        )

    if trump_oos_trades:
        tsum = _summarize(trump_oos_trades, 30.0)
        lines.extend(
            [
                "",
                f"## TRUMPTRY OOS Örnekleri (`V2_SQUEEZE_STOCH_MACD_POS` × `E2_STRUCTURAL_TRAIL`): N={tsum['n']}, WR={tsum['wr']:.1f}%, Net(30bps)={tsum['net_bps']:+.1f} bps",
                "",
            ]
        )

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines[:25]))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    main()
