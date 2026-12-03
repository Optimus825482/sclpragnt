#!/usr/bin/env python
"""5m Futures BSR Ignition (NIGHTUSDT, INITUSDT, OPGUSDT Erken Tespit) IS/OOS Backtesti.

Hipotez:
  NIGHTUSDT (14:15), INITUSDT (22:15) ve OPGUSDT (22:15-22:20) hareketlerinin ortak izi
  olan 5 dakikalık Binance Futures `takerlongshortRatio` (`BSR`) patlaması, fiyat henüz
  +%0.5..+%3.5 aralığındayken (uzamadan) rallinin ilk 5-10 dakikasında tespit edilebilir.

Protokol:
  - Evren: Binance TR'de TRY karşılığı bulunan en hacimli 25 Futures USDT sembolü + NIGHT/INIT/OPG/TRUMP
  - Veri: Son ~10 gün 5m `fapi/v1/klines` + `takerlongshortRatio` (~3.000 bar/sembol)
  - Sıfır Look-Ahead: Bar `i` kapanış sinyali -> Bar `i+1` açılış girişi (`o[i+1]`), aynı barda önce STOP
  - Bölme: Kronolojik %60 IS / %40 OOS
  - Maliyet: Baz 30 bps, Stres 40 bps, Maker 10 bps
"""

from __future__ import annotations

import asyncio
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
OUT_MD = REPORTS_DIR / "backtest_futures_5m_bsr_ignition.md"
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


async def _pick_universe() -> list[str]:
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
        f_sym = f"{sym_try[:-3]}USDT"
        if f_sym in f_syms and f_sym not in selected:
            selected.append(f_sym)
            if len(selected) >= 25:
                break

    for must in ("NIGHTUSDT", "INITUSDT", "OPGUSDT", "TRUMPUSDT"):
        if must in f_syms and must not in selected:
            selected.append(must)
    return selected


async def _fetch_symbol_5m(symbol: str, days: int = 10) -> dict | None:
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000

    # 1) 5m Klines (2 sayfa * 1500 = 3000 bar = ~10.4 gün)
    seen_t: set[int] = set()
    bars: list[dict] = []
    end_ms = now_ms
    for _ in range(2):
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=5m&limit=1500&endTime={end_ms}"
        raw = await _fetch_json_retry(url)
        if not isinstance(raw, list) or not raw:
            break
        first_ms = None
        for k in raw:
            if not isinstance(k, list) or len(k) < 11:
                continue
            open_ms = int(k[0])
            close_ms = int(k[6])
            if first_ms is None or open_ms < first_ms:
                first_ms = open_ms
            if close_ms > now_ms or open_ms < cutoff_ms:
                continue
            ts = open_ms // 1000
            if ts in seen_t:
                continue
            seen_t.add(ts)
            bars.append(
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
        if first_ms is None or first_ms <= cutoff_ms or len(raw) < 1400:
            break
        end_ms = first_ms - 1

    bars.sort(key=lambda x: x["t"])
    if len(bars) < 300:
        return None

    # 2) 5m Taker Long/Short Ratio (6 sayfa * 500 = 3000 bar)
    bsr_map: dict[int, float] = {}
    end_ms = now_ms
    for _ in range(6):
        url = f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={symbol}&period=5m&limit=500&endTime={end_ms}"
        raw_tl = await _fetch_json_retry(url)
        if not isinstance(raw_tl, list) or not raw_tl:
            break
        min_ms = None
        for row in raw_tl:
            ts_ms = int(row["timestamp"])
            if min_ms is None or ts_ms < min_ms:
                min_ms = ts_ms
            bsr_map[ts_ms // 1000] = float(row["buySellRatio"])
        if min_ms is None or min_ms <= cutoff_ms or len(raw_tl) < 400:
            break
        end_ms = min_ms - 1

    return {"bars": bars, "bsr_map": bsr_map}


def _compute_features(data: dict) -> dict[str, list]:
    bars = data["bars"]
    bsr_map = data["bsr_map"]
    n = len(bars)
    o = [b["o"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    qv = [b["qv"] for b in bars]
    tbq = [b["tbq"] for b in bars]
    t = [b["t"] for b in bars]

    ema20 = _ema_series(c, 20)
    sma99 = _sma_series(c, 99)
    avg_qv20 = _sma_series(qv, 20)

    bsr: list[float | None] = [bsr_map.get(ts) for ts in t]
    tbr: list[float] = [(tbq[i] / qv[i]) if qv[i] > 0 else 0.5 for i in range(n)]
    ret_15m: list[float | None] = [
        ((c[i] - c[i - 3]) / c[i - 3]) if i >= 3 and c[i - 3] > 0 else None for i in range(n)
    ]
    vol_ratio: list[float | None] = [
        (qv[i] / avg_qv20[i]) if (avg_qv20[i] and avg_qv20[i] > 0) else None
        for i in range(n)  # type: ignore[operator]
    ]

    return {
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "t": t,
        "ema20": ema20,
        "sma99": sma99,
        "bsr": bsr,
        "tbr": tbr,
        "ret_15m": ret_15m,
        "vol_ratio": vol_ratio,
    }


def _check_entry(var: str, f: dict, i: int) -> bool:
    if i < 100:
        return False
    c, ema20, sma99 = f["c"][i], f["ema20"][i], f["sma99"][i]
    b0, b1 = f["bsr"][i], f["bsr"][i - 1]
    r15, vr, tbr = f["ret_15m"][i], f["vol_ratio"][i], f["tbr"][i]
    if any(v is None for v in (ema20, sma99, b0, b1, r15)):
        return False
    if not (0.005 <= r15 <= 0.035 and c > ema20):  # type: ignore[operator]
        return False

    if var == "B1_BSR_2BAR":
        return bool(b0 >= 1.40 and b1 >= 1.40)  # type: ignore[operator]

    if var == "B2_BSR_STRONG":
        bsr_ok = (b0 >= 1.50 and b1 >= 1.50) or (b0 >= 2.00 and b1 >= 1.20)  # type: ignore[operator]
        return bool(bsr_ok and vr is not None and vr >= 1.5)

    if var == "B3_BSR_TBR_FRESH":
        return bool(b0 >= 1.40 and b1 >= 1.40 and tbr >= 0.58 and vr is not None and vr >= 1.5 and c > sma99)  # type: ignore[operator]

    if var == "B4_BSR_SUPER":
        return bool(b0 >= 1.60 and b1 >= 1.60 and tbr >= 0.60 and vr is not None and vr >= 2.0)  # type: ignore[operator]

    return False


def _simulate_exit(bars: list[dict], f: dict, entry_i: int, policy: str) -> tuple[int, float, str]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, "bad_entry"

    stop_price = entry * 0.975
    tp_price = entry * 1.120
    max_hold = 96  # 8 saat (5m)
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

        if policy == "BSR_EXHAUST" and j > entry_i + 1:
            cur_ret = (cl - entry) / entry
            b0, b1 = f["bsr"][j], f["bsr"][j - 1]
            if cur_ret >= 0.015 and b0 is not None and b1 is not None and b0 < 0.75 and b1 < 0.75:
                return j, cur_ret, "bsr_exhaust"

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
    print("[1/3] Binance Futures 5m Kline + BSR (son 10 gün) çekiliyor...", flush=True)
    symbols = await _pick_universe()
    sem = asyncio.Semaphore(3)

    async def load_one(sym: str):
        async with sem:
            try:
                return sym, await _fetch_symbol_5m(sym, days=10)
            except Exception as exc:
                print(f"  [WARN] {sym}: {exc}", flush=True)
                return sym, None

    pairs = await asyncio.gather(*(load_one(s) for s in symbols))
    data_by_sym = {s: d for s, d in pairs if d is not None}
    if not data_by_sym:
        raise RuntimeError("5m veri çekilemedi")

    min_t = min(b["t"] for d in data_by_sym.values() for b in d["bars"])
    max_t = max(b["t"] for d in data_by_sym.values() for b in d["bars"])
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(data_by_sym)} sembol için 5m özellikler hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        flush=True,
    )
    feats = {sym: _compute_features(d) for sym, d in data_by_sym.items()}

    variants = ["B1_BSR_2BAR", "B2_BSR_STRONG", "B3_BSR_TBR_FRESH", "B4_BSR_SUPER"]
    policies = ["C2_RUNNER_12PCT", "BSR_EXHAUST"]

    results = []
    today_focus: list[dict] = []
    focus_syms = {"NIGHTUSDT", "INITUSDT", "OPGUSDT"}
    today_start = int(datetime(2026, 12, 3, 0, 0, tzinfo=ISTANBUL).timestamp())

    print("[3/3] 5m Futures BSR Ignition simülasyonları çalıştırılıyor...", flush=True)
    for var in variants:
        for pol in policies:
            is_t, oos_t = [], []
            reasons: Counter[str] = Counter()
            for sym, d in data_by_sym.items():
                bars = d["bars"]
                f = feats[sym]
                i = 100
                while i < len(bars) - 2:
                    if _check_entry(var, f, i):
                        entry_i = i + 1
                        exit_i, gross, reason = _simulate_exit(bars, f, entry_i, pol)
                        rec = {
                            "var": var,
                            "pol": pol,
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
                        if sym in focus_syms and pol == "C2_RUNNER_12PCT" and bars[entry_i]["t"] >= today_start:
                            today_focus.append(rec)
                        i = exit_i + 6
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
        "# 5m Vadeli BSR Ignition (NIGHTUSDT, INITUSDT, OPGUSDT Erken Tespit) IS/OOS Raporu",
        "",
        f"- **Veri:** Binance Futures `fapi` 5m (Kline + Taker L/S Ratio), {len(data_by_sym)} sembol",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')} → {datetime.fromtimestamp(max_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        f"- **IS / OOS (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=ISTANBUL).strftime('%Y-%m-%d %H:%M TRT')}",
        "- **Sıfır Look-Ahead:** Bar `i` kapanış sinyali → Bar `i+1` açılışı (`o[i+1]`), aynı barda önce STOP.",
        "",
        "## IS & OOS Karşılaştırma Tablosu",
        "",
        "| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i3, o3, o4, o1 = r["is_30"], r["oos_30"], r["oos_40"], r["oos_10"]
        lines.append(
            f"| {r['var']} | {r['pol']} | {i3['n']} | {i3['net_bps']:+.1f} | {o3['n']} | {o3['wr']:.1f}% | "
            f"{o3['net_bps']:+.1f} | {o4['net_bps']:+.1f} | {o1['net_bps']:+.1f} | {o3['pf']:.2f} | {o3['max_dd_pct']:.1f}% |"
        )

    lines.extend(["", "## 12-03 Canlı Örnekler (`NIGHTUSDT`, `INITUSDT`, `OPGUSDT` · `C2_RUNNER_12PCT`)", ""])
    if not today_focus:
        lines.append("12-03 tarihinde bu 3 sembolde eşleşen sinyal bulunamadı.")
    else:
        lines.append("| Sembol | Varyant | Giriş (TRT) | Çıkış (TRT) | Giriş ($) | Çıkış ($) | Net % (30bps) | Neden |")
        lines.append("|---|---|---|---|---:|---:|---:|---|")
        for t in sorted(today_focus, key=lambda x: (x["symbol"], x["ts"])):
            t_in = datetime.fromtimestamp(t["ts"], tz=ISTANBUL).strftime("%m-%d %H:%M")
            t_out = datetime.fromtimestamp(t["exit_ts"], tz=ISTANBUL).strftime("%m-%d %H:%M")
            net_pct = (t["gross"] - 0.0030) * 100.0
            lines.append(
                f"| {t['symbol']} | {t['var']} | {t_in} | {t_out} | {t['entry']:.5f} | {t['exit']:.5f} | {net_pct:+.2f}% | {t['reason']} |"
            )

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    asyncio.run(main())
