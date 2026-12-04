"""BB_MFI_MEAN_REVERSION 90g PG 5m Backtest (60 likit sembol, IS %60 / OOS %40, 30 bps taker fee).

Ağustos 2026'da trades tablosunda N=643, WR=%71.2, +47.6 bps kazandıran yapının
son 90 günlük piyasa rejimindeki gerçek IS/OOS performansını ölçer.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import time
import psycopg

ROOT = Path(r"d:\PROJELLER\sclpragnt\backend")
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "bb_mfi_90d_backtest.md"
FEE_BPS = 30.0


def _load_db_url() -> str:
    for l in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found")


def _mfi(h: list[float], l: list[float], c: list[float], qv: list[float], p: int = 14) -> list[float]:
    n = len(c)
    out = [50.0] * n
    tp = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n)]
    pos = [0.0] * n
    neg = [0.0] * n
    for i in range(1, n):
        mf = qv[i]
        if tp[i] > tp[i - 1]:
            pos[i] = mf
        elif tp[i] < tp[i - 1]:
            neg[i] = mf
    for i in range(p, n):
        sp = sum(pos[i - p + 1 : i + 1])
        sn = sum(neg[i - p + 1 : i + 1])
        if sn <= 0:
            out[i] = 100.0 if sp > 0 else 50.0
        else:
            mr = sp / sn
            out[i] = 100.0 - (100.0 / (1.0 + mr))
    return out


def _bb(c: list[float], p: int = 20) -> tuple[list[float], list[float], list[float]]:
    n = len(c)
    mid = [c[0]] * n
    lo = [c[0]] * n
    hi = [c[0]] * n
    for i in range(p - 1, n):
        w = c[i - p + 1 : i + 1]
        m = sum(w) / p
        std = (sum((x - m) ** 2 for x in w) / p) ** 0.5
        mid[i] = m
        lo[i] = m - 2.0 * std
        hi[i] = m + 2.0 * std
    return lo, mid, hi


def _sma(vals: list[float], p: int) -> list[float]:
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= p:
            s -= vals[i - p]
        out.append(s / min(i + 1, p))
    return out


def _sim_mean_rev(
    h: list[float], l: list[float], c: list[float], mid: list[float], mfi: list[float], idx: int, max_bars: int = 48
) -> float:
    entry = c[idx]
    if entry <= 0:
        return 0.0
    sl = entry * 0.975  # -2.5% SL
    tp = entry * 1.022  # +2.2% TP
    end = min(len(c) - 1, idx + max_bars)
    for j in range(idx + 1, end + 1):
        if l[j] <= sl:
            return (sl / entry - 1.0) * 10000.0 - FEE_BPS
        if h[j] >= tp:
            return 220.0 - FEE_BPS
        if c[j] >= mid[j] or mfi[j] >= 65.0:
            return (c[j] / entry - 1.0) * 10000.0 - FEE_BPS
    return (c[end] / entry - 1.0) * 10000.0 - FEE_BPS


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
        rows = conn.execute(
            "SELECT symbol, open_time, open, high, low, close, quote_volume FROM historical_candles "
            "WHERE timeframe='5m' AND symbol=ANY(%s) AND open_time>=%s ORDER BY symbol, open_time",
            (syms, cutoff_ms),
        ).fetchall()

    by_sym = defaultdict(list)
    for r in rows:
        by_sym[r[0]].append(r[1:])

    all_ts = sorted({r[1] for r in rows})
    split_ts = all_ts[int(len(all_ts) * 0.6)] if all_ts else 0

    strats: dict[str, list[tuple[int, float]]] = defaultdict(list)

    for sym, bars in by_sym.items():
        if len(bars) < 210:
            continue
        ts = [x[0] for x in bars]
        o = [float(x[1]) for x in bars]
        h = [float(x[2]) for x in bars]
        l = [float(x[3]) for x in bars]
        c = [float(x[4]) for x in bars]
        qv = [float(x[5] or 0.0) for x in bars]
        lo, mid, _ = _bb(c, 20)
        mfi = _mfi(h, l, c, qv, 14)
        s50, s200 = _sma(c, 50), _sma(c, 200)

        cd1 = cd2 = -99
        for i in range(205, len(bars) - 20):
            oversold = (l[i] <= lo[i] or c[i] <= lo[i] * 1.002) and mfi[i] <= 25.0 and c[i] > o[i]
            if not oversold:
                continue
            if i - cd1 >= 12:
                strats["BB_MFI_ALL_SIGNAL_EXIT"].append((ts[i], _sim_mean_rev(h, l, c, mid, mfi, i)))
                strats["BB_MFI_ALL_C2_EXIT"].append((ts[i], _sim_c2(h, l, c, i)))
                cd1 = i
            if i - cd2 >= 12 and s50[i] > s200[i]:
                strats["BB_MFI_UPTREND_SIGNAL_EXIT"].append((ts[i], _sim_mean_rev(h, l, c, mid, mfi, i)))
                strats["BB_MFI_UPTREND_C2_EXIT"].append((ts[i], _sim_c2(h, l, c, i)))
                cd2 = i

    lines = [
        "# BB_MFI_MEAN_REVERSION 90g PG 5m Backtest (30 bps Taker)",
        "",
        "| Varyant | IS N | IS WR% | IS Net (bps) | IS PF | OOS N | OOS WR% | OOS Net (bps) | OOS PF | Karar |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for k in sorted(strats):
        tr = strats[k]
        a = _summ([x for x in tr if x[0] < split_ts])
        b = _summ([x for x in tr if x[0] >= split_ts])
        v = "PASS" if (a["bps"] > 0 and b["bps"] > 0 and b["pf"] >= 1.15 and b["n"] >= 30) else "FAIL"
        lines.append(
            f"| {k} | {a['n']} | {a['wr']}% | {a['bps']:+.1f} | {a['pf']} | "
            f"{b['n']} | {b['wr']}% | {b['bps']:+.1f} | {b['pf']} | **{v}** |"
        )
    lines.append("")
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH}")


if __name__ == "__main__":
    main()
