#!/usr/bin/env python
"""Vadeli Short-Squeeze Ignition (Negatif Funding + Taker Buy/Sell Ratio + OI) 30 Günlük 1h Backtesti.

NIGHTUSDT 12-03 analizinden keşfedilen mekanizma:
  - 11:00 TRT'de Funding -%0.0176 ile aşırı short birikimi
  - 14:15–15:15 arası Futures buySellRatio'nun 1.34–2.02'ye fırlaması
  - Kısa pozisyonların kapanmasıyla (OI düşüşü + fiyat yükselişi = short squeeze) saatler süren ralli
  - 19:30–20:00'da buySellRatio'nun 0.60'a düşmesiyle tükeniş

Protokol:
  - Evren: Binance TR'de TRY karşılığı olan ve Binance Futures üzerinde TRADING olan 30 likit sembol (+ NIGHTUSDT, TRUMPUSDT)
  - Veri: Son 30 gün `1h` fapi klines, openInterestHist, takerlongshortRatio, fundingRate
  - Sıfır Look-Ahead: Bar `i` kapanış sinyali -> Bar `i+1` açılışı (`o[i+1]`), aynı barda önce STOP
  - Bölme: Kronolojik %60 IS / %40 OOS
  - Maliyet: Baz 30 bps, Stres 40 bps, Maker 10 bps
"""

from __future__ import annotations

import asyncio
import bisect
import json
import statistics
import sys
import time
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_futures_short_squeeze.md"
ISTANBUL = timezone(timedelta(hours=3))

sys.path.insert(0, str(ROOT))
from app.binance_tr_public import ticker_24h as tr_ticker_24h  # noqa: E402


def _http_json(url: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


async def _fetch_json_retry(url: str) -> object:
    for attempt in range(4):
        try:
            return await asyncio.to_thread(_http_json, url)
        except Exception:
            if attempt == 3:
                raise
            await asyncio.sleep(0.7 * (attempt + 1))
    return None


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


async def _pick_futures_universe() -> list[str]:
    tr_rows = await tr_ticker_24h()
    tr_try = [r for r in (tr_rows or []) if isinstance(r, dict) and str(r.get("symbol", "")).endswith("TRY")]
    tr_try.sort(key=lambda r: float(r.get("quoteVolume") or 0.0), reverse=True)

    finfo = await _fetch_json_retry("https://fapi.binance.com/fapi/v1/exchangeInfo")
    f_syms = {
        str(s.get("symbol", "")).upper()
        for s in ((finfo or {}).get("symbols") or [])  # type: ignore[union-attr]
        if s.get("status") == "TRADING" and s.get("quoteAsset") == "USDT"
    }

    exclude = {"BTCTRY", "USDTTRY", "USDCTRY", "FDUSDTRY", "TUSDTRY"}
    selected: list[str] = []
    for r in tr_try:
        sym_try = str(r["symbol"]).upper()
        if sym_try in exclude:
            continue
        base = sym_try[:-3]
        f_sym = f"{base}USDT"
        if f_sym in f_syms and f_sym not in selected:
            selected.append(f_sym)
            if len(selected) >= 30:
                break

    for must in ("NIGHTUSDT", "TRUMPUSDT"):
        if must in f_syms and must not in selected:
            selected.append(must)
    return selected


async def _fetch_symbol_futures_1h(symbol: str) -> dict | None:
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - 30 * 86400 * 1000

    k_url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=1h&limit=720"
    fr_url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={symbol}&limit=120"

    raw_k = await _fetch_json_retry(k_url)
    if not isinstance(raw_k, list) or len(raw_k) < 200:
        return None

    bars = []
    for k in raw_k:
        if not isinstance(k, list) or len(k) < 8:
            continue
        open_ms = int(k[0])
        close_ms = int(k[6])
        if close_ms > now_ms or open_ms < cutoff_ms:
            continue
        bars.append(
            {
                "t": open_ms // 1000,
                "o": float(k[1]),
                "h": float(k[2]),
                "l": float(k[3]),
                "c": float(k[4]),
                "qv": float(k[7] or 0.0),
            }
        )
    if len(bars) < 200:
        return None

    # Open Interest (1h, 2 sayfa ile 30 gün)
    oi_map: dict[int, float] = {}
    end_ms = now_ms
    for _ in range(2):
        oi_url = f"https://fapi.binance.com/futures/data/openInterestHist?symbol={symbol}&period=1h&limit=500&endTime={end_ms}"
        raw_oi = await _fetch_json_retry(oi_url)
        if not isinstance(raw_oi, list) or not raw_oi:
            break
        min_ts = None
        for row in raw_oi:
            ts_ms = int(row["timestamp"])
            if min_ts is None or ts_ms < min_ts:
                min_ts = ts_ms
            oi_map[ts_ms // 1000] = float(row["sumOpenInterest"])
        if min_ts is None or min_ts <= cutoff_ms or len(raw_oi) < 400:
            break
        end_ms = min_ts - 1

    # Taker Buy/Sell Ratio (1h, 2 sayfa ile 30 gün)
    bsr_map: dict[int, float] = {}
    end_ms = now_ms
    for _ in range(2):
        tl_url = f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={symbol}&period=1h&limit=500&endTime={end_ms}"
        raw_tl = await _fetch_json_retry(tl_url)
        if not isinstance(raw_tl, list) or not raw_tl:
            break
        min_ts = None
        for row in raw_tl:
            ts_ms = int(row["timestamp"])
            if min_ts is None or ts_ms < min_ts:
                min_ts = ts_ms
            bsr_map[ts_ms // 1000] = float(row["buySellRatio"])
        if min_ts is None or min_ts <= cutoff_ms or len(raw_tl) < 400:
            break
        end_ms = min_ts - 1

    raw_fr = await _fetch_json_retry(fr_url)
    fr_list = []
    for row in raw_fr or []:
        if isinstance(row, dict):
            fr_list.append((int(row["fundingTime"]) // 1000, float(row["fundingRate"])))
    fr_list.sort(key=lambda x: x[0])

    return {"bars": bars, "oi_map": oi_map, "bsr_map": bsr_map, "fr_list": fr_list}


def _compute_features(data: dict) -> dict[str, list]:
    bars = data["bars"]
    oi_map = data["oi_map"]
    bsr_map = data["bsr_map"]
    fr_list = data["fr_list"]
    fr_ts = [x[0] for x in fr_list]
    fr_vals = [x[1] for x in fr_list]

    n = len(bars)
    o = [b["o"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    t = [b["t"] for b in bars]
    ema12 = _ema_series(c, 12)

    oi: list[float | None] = [oi_map.get(ts) for ts in t]
    bsr: list[float | None] = [bsr_map.get(ts) for ts in t]
    avg_bsr_2h: list[float | None] = [None] * n
    oi_chg_4h: list[float | None] = [None] * n
    ret_3h: list[float | None] = [None] * n
    funding_last: list[float | None] = [None] * n
    funding_prev: list[float | None] = [None] * n
    funding_min_12h: list[float | None] = [None] * n

    for i in range(n):
        if i >= 1 and bsr[i] is not None and bsr[i - 1] is not None:
            avg_bsr_2h[i] = (bsr[i] + bsr[i - 1]) / 2.0  # type: ignore[operator]
        if i >= 4 and oi[i] is not None and oi[i - 4] is not None and oi[i - 4] > 0:  # type: ignore[operator]
            oi_chg_4h[i] = (oi[i] - oi[i - 4]) / oi[i - 4]  # type: ignore[operator]
        if i >= 3 and c[i - 3] > 0:
            ret_3h[i] = (c[i] - c[i - 3]) / c[i - 3]

        # Bar i kapanışı = t[i] + 3600 (sıfır look-ahead)
        bar_close_ts = t[i] + 3600
        idx = bisect.bisect_right(fr_ts, bar_close_ts) - 1
        if idx >= 0:
            funding_last[i] = fr_vals[idx]
            if idx >= 1:
                funding_prev[i] = fr_vals[idx - 1]
            # Son 12 saat (t[i] - 12*3600 .. bar_close_ts) en düşük funding
            lo_idx = bisect.bisect_left(fr_ts, bar_close_ts - 12 * 3600)
            win = fr_vals[lo_idx : idx + 1]
            if win:
                funding_min_12h[i] = min(win)

    return {
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "t": t,
        "ema12": ema12,
        "oi": oi,
        "bsr": bsr,
        "avg_bsr_2h": avg_bsr_2h,
        "oi_chg_4h": oi_chg_4h,
        "ret_3h": ret_3h,
        "funding_last": funding_last,
        "funding_prev": funding_prev,
        "funding_min_12h": funding_min_12h,
    }


def _check_entry(var: str, f: dict, i: int) -> bool:
    if i < 24:
        return False
    c, o, ema12 = f["c"][i], f["o"][i], f["ema12"][i]
    bsr, avg_bsr = f["bsr"][i], f["avg_bsr_2h"][i]
    f_last, f_prev, f_min12 = f["funding_last"][i], f["funding_prev"][i], f["funding_min_12h"][i]
    oi_chg, ret3 = f["oi_chg_4h"][i], f["ret_3h"][i]
    if ema12 is None or avg_bsr is None or bsr is None:
        return False

    if var == "F1_NEG_FUNDING_TAKER":
        return bool(
            f_min12 is not None and f_min12 <= -0.00005 and avg_bsr >= 1.20 and bsr >= 1.20 and c > o and c > ema12
        )

    if var == "F2_FUNDING_FLIP_SQUEEZE":
        return bool(
            f_min12 is not None
            and f_min12 <= -0.00005
            and f_last is not None
            and f_prev is not None
            and f_last > f_prev
            and avg_bsr >= 1.15
            and c > ema12
        )

    if var == "F3_OI_BUILD_PLUS_TAKER":
        return bool(
            oi_chg is not None
            and oi_chg >= 0.015
            and avg_bsr >= 1.25
            and (f_last is None or f_last <= 0.0001)
            and c > o
            and c > ema12
        )

    if var == "F4_SQUEEZE_COMBO":
        has_fuel = (f_min12 is not None and f_min12 <= -0.00005) or (oi_chg is not None and oi_chg >= 0.020)
        return bool(has_fuel and avg_bsr >= 1.25 and ret3 is not None and 0.005 <= ret3 <= 0.050 and c > ema12)

    return False


def _simulate_exit(bars: list[dict], f: dict, entry_i: int, policy: str) -> tuple[int, float, str]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, "bad_entry"

    stop_price = entry * 0.975
    tp_price = entry * 1.120
    max_hold = 8 if policy == "C2_RUNNER_12PCT" else 12
    peak = entry
    trail_armed = False
    end_i = min(len(bars) - 1, entry_i + max_hold - 1)

    for j in range(entry_i, end_i + 1):
        hi, lo, cl = bars[j]["h"], bars[j]["l"], bars[j]["c"]
        if lo <= stop_price:
            return j, (stop_price - entry) / entry, ("trailing_stop" if trail_armed else "initial_stop")
        if hi >= tp_price:
            return j, (tp_price - entry) / entry, "take_profit"
        if hi > peak:
            peak = hi
        peak_ret = (peak - entry) / entry
        if peak_ret >= 0.015:
            stop_price = max(stop_price, entry * 1.001)
        if peak_ret >= 0.025:
            trail_armed = True
            stop_price = max(stop_price, peak * 0.985)

        if policy == "SQUEEZE_EXHAUST" and j > entry_i:
            cur_ret = (cl - entry) / entry
            bsr_j = f["bsr"][j]
            if cur_ret >= 0.015 and bsr_j is not None and bsr_j < 0.80:
                return j, cur_ret, "taker_exhaust"

    return end_i, (bars[end_i]["c"] - entry) / entry, "time_exit"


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


async def main() -> None:
    print("[1/3] Binance Futures evreni ve 30 günlük 1h (Kline+OI+TakerLS+Funding) çekiliyor...", flush=True)
    symbols = await _pick_futures_universe()
    sem = asyncio.Semaphore(3)

    async def load_one(sym: str):
        async with sem:
            try:
                return sym, await _fetch_symbol_futures_1h(sym)
            except Exception as exc:
                print(f"  [WARN] {sym}: {exc}", flush=True)
                return sym, None

    pairs = await asyncio.gather(*(load_one(s) for s in symbols))
    data_by_sym = {s: d for s, d in pairs if d is not None}
    if not data_by_sym:
        raise RuntimeError("Vadeli veri çekilemedi")

    min_t = min(b["t"] for d in data_by_sym.values() for b in d["bars"])
    max_t = max(b["t"] for d in data_by_sym.values() for b in d["bars"])
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(data_by_sym)} vadeli sembol için özellikler hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        flush=True,
    )
    feats = {sym: _compute_features(d) for sym, d in data_by_sym.items()}

    variants = ["F1_NEG_FUNDING_TAKER", "F2_FUNDING_FLIP_SQUEEZE", "F3_OI_BUILD_PLUS_TAKER", "F4_SQUEEZE_COMBO"]
    policies = ["C2_RUNNER_12PCT", "SQUEEZE_EXHAUST"]

    results = []
    night_trades: dict[str, list[dict]] = {}

    print("[3/3] Vadeli Short-Squeeze simülasyonları çalıştırılıyor...", flush=True)
    for var in variants:
        for pol in policies:
            is_t, oos_t = [], []
            reasons: Counter[str] = Counter()
            for sym, d in data_by_sym.items():
                bars = d["bars"]
                f = feats[sym]
                i = 24
                while i < len(bars) - 2:
                    if _check_entry(var, f, i):
                        entry_i = i + 1
                        exit_i, gross, reason = _simulate_exit(bars, f, entry_i, pol)
                        rec = {
                            "symbol": sym,
                            "ts": bars[entry_i]["t"],
                            "exit_ts": bars[exit_i]["t"],
                            "entry": bars[entry_i]["o"],
                            "exit": bars[entry_i]["o"] * (1.0 + gross),
                            "gross": gross,
                            "reason": reason,
                        }
                        if bars[entry_i]["t"] < split_t:
                            is_t.append(rec)
                        else:
                            oos_t.append(rec)
                            reasons[reason] += 1
                        if sym == "NIGHTUSDT":
                            night_trades.setdefault(f"{var} × {pol}", []).append(rec)
                        i = exit_i + 2
                    else:
                        i += 1
            is_t.sort(key=lambda x: x["ts"])
            oos_t.sort(key=lambda x: x["ts"])
            results.append(
                {
                    "var": var,
                    "pol": pol,
                    "is_30": _summarize(is_t, 30.0),
                    "oos_30": _summarize(oos_t, 30.0),
                    "oos_40": _summarize(oos_t, 40.0),
                    "oos_10": _summarize(oos_t, 10.0),
                    "reasons": dict(reasons),
                }
            )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Vadeli Short-Squeeze Ignition (Negatif Funding + Taker L/S + OI) 30 Günlük 1h Backtest Raporu",
        "",
        f"- **Veri Kaynağı:** Binance Futures `fapi` 1h (Kline + OI + Taker L/S + Funding), {len(data_by_sym)} sembol",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')} → {datetime.fromtimestamp(max_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        f"- **IS / OOS (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        "- **Sıfır Look-Ahead:** Bar `i` kapanış sinyali → Bar `i+1` açılışı (`o[i+1]`), aynı barda önce STOP.",
        "",
        "## IS & OOS Karşılaştırma Tablosu",
        "",
        "| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% | Çıkışlar |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i3, o3, o4, o1 = r["is_30"], r["oos_30"], r["oos_40"], r["oos_10"]
        r_str = ", ".join(f"{k}:{v}" for k, v in sorted(r["reasons"].items())) or "—"
        lines.append(
            f"| {r['var']} | {r['pol']} | {i3['n']} | {i3['net_bps']:+.1f} | {o3['n']} | {o3['wr']:.1f}% | "
            f"{o3['net_bps']:+.1f} | {o4['net_bps']:+.1f} | {o1['net_bps']:+.1f} | {o3['pf']:.2f} | {o3['max_dd_pct']:.1f}% | {r_str} |"
        )

    lines.extend(["", "## NIGHTUSDT Özel İşlem Geçmişi (Son 30 Gün)", ""])
    if not night_trades:
        lines.append("NIGHTUSDT üzerinde eşleşen sinyal bulunamadı.")
    else:
        for key in sorted(night_trades):
            n_list = night_trades[key]
            nsum = _summarize(n_list, 30.0)
            lines.append(f"### {key} (N={nsum['n']}, WR={nsum['wr']:.1f}%, Net 30bps={nsum['net_bps']:+.1f} bps)")
            lines.append("")
            lines.append("| Giriş (TRT) | Çıkış (TRT) | Giriş ($) | Çıkış ($) | Net % (30bps) | Neden |")
            lines.append("|---|---|---:|---:|---:|---|")
            for t in n_list:
                t_in = datetime.fromtimestamp(t["ts"], tz=ISTANBUL).strftime("%m-%d %H:%M")
                t_out = datetime.fromtimestamp(t["exit_ts"], tz=ISTANBUL).strftime("%m-%d %H:%M")
                net_pct = (t["gross"] - 0.0030) * 100.0
                lines.append(
                    f"| {t_in} | {t_out} | {t['entry']:.5f} | {t['exit']:.5f} | {net_pct:+.2f}% | {t['reason']} |"
                )
            lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines[:25]))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    asyncio.run(main())
