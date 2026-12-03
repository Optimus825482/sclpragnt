#!/usr/bin/env python
"""NIGHTTRY Mikro-Yapı ('Gizli Emilim + BTC Pozitif Ayrışma + Taker Buy + CLV') 5m IS/OOS Backtesti.

NIGHTTRY 12-03 analizinden keşfedilen 4 mikro-yapı metriği:
  1. Gizli Emilim (Absorption): Yüksek hacimli barlarda (>=2.5x/3.0x) Taker Buy Ratio (TBR >= %65)
     yüksek ama fiyat hareketi küçük (|ret| <= %1.5-%2.0) ise büyük alıcı satıcıyı emiyor.
  2. BTC'ye göre Pozitif Ayrışma (RS_2h): Son 2 saatte (24 bar) sembol getirisi - BTCTRY getirisi >= +%2.0..+%2.5.
  3. Taker Buy Akışı (TBR_3, TBR_6) + CLV (Close Location Value): Kapanışın barın tepe bölgesine yakınlığı.
  4. Panik Satış Sonrası Taban + VWAP Geri Kazanımı: Son 6 saatte >= %3.5 düşüş + emilim + VWAP/SMA20 reclaim.

Protokol:
  - Veri: Binance TR Public REST 5m mumlar (son 30 gün, en aktif 40 TRY sembolü + NIGHTTRY + TRUMPTRY + BTCTRY)
  - Kronolojik bölme: %60 In-Sample (Train) / %40 Out-of-Sample (Test)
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
OUT_MD = REPORTS_DIR / "backtest_nighttry_microstructure.md"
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


async def _fetch_30d_5m(symbol: str, days: int = 30) -> list[dict]:
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000
    end_ms = now_ms
    chunks: list[list[dict]] = []
    seen_ts: set[int] = set()

    for _ in range(12):
        raw = await fetch_klines(symbol, "5m", limit=1000, end_time_ms=end_ms)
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
                    "cnt": int(k[8] or 0),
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


def _compute_microstructure(bars: list[dict], btc_ts: list[int], btc_closes: list[float]) -> dict[str, list]:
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
    sma99 = _sma_series(c, 99)
    avg_qv20 = _sma_series(qv, 20)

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

    tbr: list[float] = [0.5] * n
    clv: list[float] = [0.5] * n
    tbr_3: list[float] = [0.5] * n
    tbr_6: list[float] = [0.5] * n
    rs_2h: list[float | None] = [None] * n
    absorb_25: list[bool] = [False] * n
    absorb_30: list[bool] = [False] * n

    for i in range(n):
        tbr[i] = (tbq[i] / qv[i]) if qv[i] > 0 else 0.5
        clv[i] = ((c[i] - l[i]) / (h[i] - l[i])) if h[i] > l[i] else 0.5

        if i >= 2:
            s_qv3 = sum(qv[i - 2 : i + 1])
            s_tbq3 = sum(tbq[i - 2 : i + 1])
            tbr_3[i] = (s_tbq3 / s_qv3) if s_qv3 > 0 else 0.5
        if i >= 5:
            s_qv6 = sum(qv[i - 5 : i + 1])
            s_tbq6 = sum(tbq[i - 5 : i + 1])
            tbr_6[i] = (s_tbq6 / s_qv6) if s_qv6 > 0 else 0.5

        avg_v = avg_qv20[i]
        if avg_v and avg_v > 0 and o[i] > 0:
            bar_ret = abs((c[i] - o[i]) / o[i])
            if qv[i] >= 2.5 * avg_v and tbr[i] >= 0.65 and bar_ret <= 0.020:
                absorb_25[i] = True
            if qv[i] >= 3.0 * avg_v and tbr[i] >= 0.65 and bar_ret <= 0.015:
                absorb_30[i] = True

        if i >= 24 and c[i - 24] > 0:
            sym_ret = (c[i] - c[i - 24]) / c[i - 24]
            idx_now = bisect.bisect_right(btc_ts, t[i]) - 1
            idx_prev = bisect.bisect_right(btc_ts, t[i - 24]) - 1
            if idx_now >= 0 and idx_prev >= 0 and btc_closes[idx_prev] > 0:
                btc_ret = (btc_closes[idx_now] - btc_closes[idx_prev]) / btc_closes[idx_prev]
                rs_2h[i] = sym_ret - btc_ret

    return {
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "qv": qv,
        "t": t,
        "sma7": sma7,
        "sma20": sma20,
        "sma99": sma99,
        "vwap": vwap,
        "tbr": tbr,
        "tbr_3": tbr_3,
        "tbr_6": tbr_6,
        "clv": clv,
        "rs_2h": rs_2h,
        "absorb_25": absorb_25,
        "absorb_30": absorb_30,
    }


def _check_entry(variant: str, ind: dict, i: int) -> bool:
    if i < 110:
        return False
    c = ind["c"][i]
    sma7 = ind["sma7"][i]
    sma20 = ind["sma20"][i]
    sma99 = ind["sma99"][i]
    vwap = ind["vwap"][i]
    rs = ind["rs_2h"][i]
    if any(v is None for v in (sma7, sma20, sma99, rs)) or sma99 <= 0:  # type: ignore[operator]
        return False

    dist_sma99 = (c - sma99) / sma99  # type: ignore[operator]

    if variant == "M1_CVD_ABSORPTION":
        if not (c > vwap and c > sma20 and sma7 >= sma20 and dist_sma99 <= 0.04):  # type: ignore[operator]
            return False
        abs_idx = [j for j in range(max(0, i - 18), i + 1) if ind["absorb_30"][j]]
        if not abs_idx:
            return False
        return c > ind["c"][abs_idx[-1]]

    if variant == "M2_RS_BTC_LEADER":
        if not (
            rs >= 0.025  # type: ignore[operator]
            and ind["tbr_6"][i] >= 0.60
            and c > vwap
            and sma7 >= sma20  # type: ignore[operator]
            and c > sma99 * 0.995  # type: ignore[operator]
            and dist_sma99 <= 0.045
        ):
            return False
        high_clv = sum(1 for j in range(i - 2, i + 1) if ind["clv"][j] >= 0.60)
        return high_clv >= 2

    if variant == "M3_ABSORPTION_PLUS_RS":
        has_abs_or_tbr = any(ind["absorb_25"][j] for j in range(max(0, i - 24), i + 1)) or ind["tbr_6"][i] >= 0.60
        avg_clv2 = (ind["clv"][i] + ind["clv"][i - 1]) / 2.0
        return bool(
            has_abs_or_tbr
            and rs >= 0.020  # type: ignore[operator]
            and -0.005 <= dist_sma99 <= 0.035
            and c > vwap
            and c > sma20  # type: ignore[operator]
            and ind["tbr_3"][i] >= 0.58
            and avg_clv2 >= 0.55
        )

    if variant == "M4_DIP_ABSORB_RECLAIM":
        hi72 = max(ind["h"][max(0, i - 72) : i + 1])
        lo72 = min(ind["l"][max(0, i - 72) : i + 1])
        if hi72 <= 0 or (hi72 - lo72) / hi72 < 0.035:
            return False
        has_abs = any(ind["absorb_25"][j] for j in range(max(0, i - 36), i + 1))
        return bool(
            has_abs
            and c > vwap
            and c > sma20  # type: ignore[operator]
            and rs >= 0.015  # type: ignore[operator]
            and ind["tbr_3"][i] >= 0.58
        )

    return False


def _simulate_exit(bars: list[dict], ind: dict, entry_i: int, policy: str) -> tuple[int, float, float, float, str, int]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, 0.0, 0.0, "bad_entry", 0

    if policy == "X1_TIGHT_TRAIL":
        stop_price = entry * 0.980
        tp_price = entry * 1.060
        be_trigger = 0.015
        be_price = entry * 1.0015
        trail_trigger = 0.022
        trail_keep = 0.988
        max_hold = 48  # 4 saat
    else:  # X2_STAIRCASE_TRAIL
        sma20_ref = ind["sma20"][entry_i - 1] or (entry * 0.985)
        raw_sl = (entry - float(sma20_ref) * 0.992) / entry
        sl_pct = max(0.015, min(0.025, raw_sl))
        stop_price = entry * (1.0 - sl_pct)
        tp_price = entry * 1.080
        be_trigger = 0.015
        be_price = entry * 1.002
        trail_trigger = 0.025
        trail_keep = 0.985
        max_hold = 72  # 6 saat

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

        if lo <= stop_price:
            reason = "trailing_stop" if trail_armed else "initial_stop"
            return j, (stop_price - entry) / entry, mfe, mae, reason, (j - entry_i + 1)

        if hi >= tp_price:
            return j, (tp_price - entry) / entry, mfe, mae, "take_profit", (j - entry_i + 1)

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
    print("[1/3] Binance TR public 5m mumlar (son 30 gün, TBR+cnt dahil) çekiliyor...", flush=True)
    bars_by_sym = await _load_universe_data(days=30)
    btc_bars = bars_by_sym.get("BTCTRY") or []
    if not btc_bars:
        raise RuntimeError("BTCTRY 5m verisi çekilemedi")

    btc_ts = [b["t"] for b in btc_bars]
    btc_closes = [b["c"] for b in btc_bars]
    btc_1h_ret = [
        (btc_bars[i]["c"] - btc_bars[i - 12]["c"]) / btc_bars[i - 12]["c"] if i >= 12 else 0.0
        for i in range(len(btc_bars))
    ]

    min_t = min(b["t"] for bars in bars_by_sym.values() for b in bars)
    max_t = max(b["t"] for bars in bars_by_sym.values() for b in bars)
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(bars_by_sym)} sembol için mikro-yapı metrikleri hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        flush=True,
    )
    indicators = {sym: _compute_microstructure(bars, btc_ts, btc_closes) for sym, bars in bars_by_sym.items()}

    variants = [
        "M1_CVD_ABSORPTION",
        "M2_RS_BTC_LEADER",
        "M3_ABSORPTION_PLUS_RS",
        "M4_DIP_ABSORB_RECLAIM",
    ]
    policies = ["X1_TIGHT_TRAIL", "X2_STAIRCASE_TRAIL"]

    results: list[dict] = []
    night_trades: dict[str, list[dict]] = {}

    print("[3/3] Mikro-yapı stratejileri simüle ediliyor...", flush=True)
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
                        i = exit_i + 6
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
        "# NIGHTTRY Mikro-Yapı ('Gizli Emilim + BTC Ayrışması + TBR + CLV') 5m IS/OOS Backtest Raporu",
        "",
        f"- **Veri Kaynağı:** Binance TR Public REST 5m mumlar, {len(bars_by_sym)} sembol (en aktif 40 TRY + NIGHTTRY + TRUMPTRY + BTCTRY)",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')} → {datetime.fromtimestamp(max_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        f"- **IS / OOS (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        "- **Giriş:** Bar `i` kapanışı sinyali → Bar `i+1` açılışı (`o[i+1]`), sıfır look-ahead",
        "- **Maliyet:** Baz Taker = 30 bps, Stres = 40 bps, Maker = 10 bps",
        "",
        "## In-Sample (%60) & Out-of-Sample (%40) Karşılaştırması",
        "",
        "| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i30, o30, o40, o10 = r["is_30"], r["oos_30"], r["oos_40"], r["oos_10"]
        lines.append(
            f"| {r['variant']} | {r['policy']} | {i30['n']} | {i30['net_bps']:+.1f} | "
            f"{o30['n']} | {o30['wr']:.1f}% | {o30['net_bps']:+.1f} | {o40['net_bps']:+.1f} | "
            f"{o10['net_bps']:+.1f} | {o30['pf']:.2f} | {o30['max_dd_pct']:.1f}% |"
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
