"""Squeeze Varyantları Backtest (90g PG 5m + 15m, IS %60 / OOS %40, 30 bps taker fee):
1. M5_SQUEEZE_BASE      : M5 Squeeze (SMA7>=SMA20>SMA99, BB daralması, StochRSI<=25 K>D) x C2_RUNNER_12PCT
2. M5_SQUEEZE_15M_TREND : M5 Squeeze + 15m ana trend (15m EMA20 > SMA99 veya SMA7>=SMA20>SMA99)
3. M15_SQUEEZE_STOCH    : 15m Bollinger Squeeze + Stoch RSI <= 25 K>D x C2_RUNNER_12PCT
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import time
import psycopg

ROOT = Path(r"d:\PROJELLER\sclpragnt\backend")
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "squeeze_variants_backtest.md"
FEE_BPS = 30.0


def _load_db_url() -> str:
    for l in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found")


def _sma(vals: list[float], p: int) -> list[float]:
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= p:
            s -= vals[i - p]
        out.append(s / min(i + 1, p))
    return out


def _bb_width_pct(vals: list[float], p: int = 20) -> list[float]:
    out = [0.0] * len(vals)
    for i in range(p - 1, len(vals)):
        w = vals[i - p + 1 : i + 1]
        m = sum(w) / p
        if m <= 0:
            continue
        var = sum((x - m) ** 2 for x in w) / p
        std = var**0.5
        out[i] = (4.0 * std / m) * 100.0
    return out


def _stoch_rsi(closes: list[float], rsi_p: int = 14, stoch_p: int = 14) -> tuple[list[float], list[float]]:
    n = len(closes)
    rsi = [50.0] * n
    gains, losses = [0.0] * n, [0.0] * n
    for i in range(1, n):
        d = closes[i] - closes[i - 1]
        gains[i] = max(0.0, d)
        losses[i] = max(0.0, -d)
    avg_g = sum(gains[1 : rsi_p + 1]) / rsi_p if n > rsi_p else 0.0
    avg_l = sum(losses[1 : rsi_p + 1]) / rsi_p if n > rsi_p else 0.0
    for i in range(rsi_p + 1, n):
        avg_g = (avg_g * (rsi_p - 1) + gains[i]) / rsi_p
        avg_l = (avg_l * (rsi_p - 1) + losses[i]) / rsi_p
        if avg_l == 0:
            rsi[i] = 100.0
        else:
            rs = avg_g / avg_l
            rsi[i] = 100.0 - (100.0 / (1.0 + rs))

    raw_k = [50.0] * n
    for i in range(rsi_p + stoch_p, n):
        w = rsi[i - stoch_p + 1 : i + 1]
        lo, hi = min(w), max(w)
        raw_k[i] = ((rsi[i] - lo) / (hi - lo) * 100.0) if hi > lo else 50.0
    k = _sma(raw_k, 3)
    d = _sma(k, 3)
    return k, d


def _sim_c2(h: list[float], l: list[float], c: list[float], idx: int, max_bars: int = 96) -> float:
    entry = c[idx]
    if entry <= 0:
        return 0.0
    sl = entry * 0.975
    tp = entry * 1.12
    peak = entry
    be = trail = False
    end = min(len(c) - 1, idx + max_bars)
    for j in range(idx + 1, end + 1):
        if l[j] <= sl:
            return (sl / entry - 1.0) * 10000.0 - FEE_BPS
        if h[j] >= tp:
            return 1200.0 - FEE_BPS
        if h[j] > peak:
            peak = h[j]
        pr = peak / entry - 1.0
        if not be and pr >= 0.015:
            be = True
            sl = max(sl, entry * 1.001)
        if not trail and pr >= 0.025:
            trail = True
        if trail:
            sl = max(sl, peak * 0.985)
    return (c[end] / entry - 1.0) * 10000.0 - FEE_BPS


def _summ(tr: list[tuple[int, float]]) -> dict:
    if not tr:
        return {"n": 0, "wr": 0.0, "bps": 0.0, "pf": 0.0}
    rets = [x[1] for x in tr]
    n = len(rets)
    pos = sum(r for r in rets if r > 0)
    neg = abs(sum(r for r in rets if r < 0))
    return {
        "n": n,
        "wr": round(sum(1 for r in rets if r > 0) / n * 100.0, 1),
        "bps": round(sum(rets) / n, 1),
        "pf": round((pos / neg) if neg > 0 else 99.0, 2),
    }


def main() -> None:
    db_url = _load_db_url()
    cutoff_ms = int((time.time() - 90 * 86400) * 1000)
    with psycopg.connect(db_url, connect_timeout=20) as conn:
        syms = [
            r[0]
            for r in conn.execute(
                """
                SELECT symbol FROM historical_candles
                WHERE timeframe='5m' AND open_time >= %s
                GROUP BY symbol HAVING COUNT(*) >= 1000
                ORDER BY COUNT(*) DESC LIMIT 60
                """,
                (cutoff_ms,),
            ).fetchall()
        ]
        r5 = conn.execute(
            "SELECT symbol, open_time, high, low, close FROM historical_candles "
            "WHERE timeframe='5m' AND symbol=ANY(%s) AND open_time>=%s ORDER BY symbol, open_time",
            (syms, cutoff_ms),
        ).fetchall()
        r15 = conn.execute(
            "SELECT symbol, open_time, high, low, close FROM historical_candles "
            "WHERE timeframe='15m' AND symbol=ANY(%s) AND open_time>=%s ORDER BY symbol, open_time",
            (syms, cutoff_ms),
        ).fetchall()

    b5 = defaultdict(list)
    for r in r5:
        b5[r[0]].append(r[1:])
    b15 = defaultdict(list)
    for r in r15:
        b15[r[0]].append(r[1:])

    all_ts = sorted({r[1] for r in r5})
    split_ts = all_ts[int(len(all_ts) * 0.6)] if all_ts else 0

    strats: dict[str, list[tuple[int, float]]] = defaultdict(list)

    for sym in syms:
        bars15 = b15.get(sym, [])
        trend15_ok: dict[int, bool] = {}
        if len(bars15) >= 110:
            t15 = [x[0] for x in bars15]
            h15 = [float(x[1]) for x in bars15]
            l15 = [float(x[2]) for x in bars15]
            c15 = [float(x[3]) for x in bars15]
            s7_15, s20_15, s99_15 = _sma(c15, 7), _sma(c15, 20), _sma(c15, 99)
            bb15 = _bb_width_pct(c15, 20)
            k15, d15 = _stoch_rsi(c15)
            cd15 = -99
            for i in range(105, len(bars15) - 20):
                trend15_ok[t15[i]] = s7_15[i] >= s20_15[i] > s99_15[i]
                sq15 = bb15[i] <= 2.2 and bb15[i] > 0
                cross15 = k15[i - 1] <= d15[i - 1] and k15[i] > d15[i] and k15[i - 1] <= 25.0
                if i - cd15 >= 8 and trend15_ok[t15[i]] and sq15 and cross15:
                    strats["M15_SQUEEZE_STOCH"].append((t15[i], _sim_c2(h15, l15, c15, i, max_bars=48)))
                    cd15 = i

        bars5 = b5.get(sym, [])
        if len(bars5) >= 120:
            t5 = [x[0] for x in bars5]
            h5 = [float(x[1]) for x in bars5]
            l5 = [float(x[2]) for x in bars5]
            c5 = [float(x[3]) for x in bars5]
            s7, s20, s99 = _sma(c5, 7), _sma(c5, 20), _sma(c5, 99)
            bb5 = _bb_width_pct(c5, 20)
            k5, d5 = _stoch_rsi(c5)
            cd5 = -99
            for i in range(105, len(bars5) - 20):
                if i - cd5 < 12:
                    continue
                if not (s7[i] >= s20[i] > s99[i]):
                    continue
                if not (0 < bb5[i] <= 1.8):
                    continue
                if not (k5[i - 1] <= d5[i - 1] and k5[i] > d5[i] and k5[i - 1] <= 25.0):
                    continue
                net = _sim_c2(h5, l5, c5, i, max_bars=96)
                strats["M5_SQUEEZE_BASE"].append((t5[i], net))
                # En yakın kapanmış 15m barını bul
                t15_key = (t5[i] // 900_000) * 900_000 - 900_000
                if trend15_ok.get(t15_key):
                    strats["M5_SQUEEZE_15M_TREND"].append((t5[i], net))
                cd5 = i

    lines = [
        "# Squeeze Varyantları Backtest (90g PG 5m + 15m, 30 bps Taker)",
        "",
        "| Strateji | IS N | IS WR% | IS Net (bps) | IS PF | OOS N | OOS WR% | OOS Net (bps) | OOS PF | Karar |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for name in ("M5_SQUEEZE_BASE", "M5_SQUEEZE_15M_TREND", "M15_SQUEEZE_STOCH"):
        tr = strats.get(name, [])
        a = _summ([x for x in tr if x[0] < split_ts])
        b = _summ([x for x in tr if x[0] >= split_ts])
        verdict = "PASS" if (a["bps"] > 0 and b["bps"] > 0 and b["pf"] >= 1.15 and b["n"] >= 30) else "FAIL"
        lines.append(
            f"| {name} | {a['n']} | {a['wr']}% | {a['bps']:+.1f} | {a['pf']} | "
            f"{b['n']} | {b['wr']}% | {b['bps']:+.1f} | {b['pf']} | **{verdict}** |"
        )
    lines.append("")
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH}")


if __name__ == "__main__":
    main()
