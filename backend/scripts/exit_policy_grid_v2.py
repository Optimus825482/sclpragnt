#!/usr/bin/env python
"""ÇIKIŞ GRID v2 — "hareketsizi kes, hareket edeni taşı" + kademeli kâr alımı.

GEREKÇE (ölçüldü): MFE medyanı +%3,71 ama p80 +%10,19 → işlemlerin yarısı
neredeyse hiç hareket etmiyor, diğer yarısı büyük koşuyor. Tek tip çıkış
kuralı bu iki kitleye aynı davranıyor. Bu grid dört kaldıracı birlikte arıyor:

  1. `trail_mult`   : ATR(1m) çarpanı (sıkı/orta/geniş iz süren)
  2. `weak_min/mfe` : süre dolduğunda hâlâ MFE < eşik → **ölü işlemi kes**
  3. `partials`     : ölçülen MFE yüzdeliklerinde **kademeli satış**
  4. `widen_at/mult`: kâr büyüdükçe iz süren mesafeyi **genişlet** (koşanı bırak)

Dolum gerçekçi: sinyal/zayıflık çıkışları bar kapanışından, trail çıkışı
trail seviyesinden −%0,1 kayma ile.

KULLANIM: python scripts/exit_policy_grid_v2.py --days 90 --tf 1m
"""

from __future__ import annotations

import argparse
import csv
import itertools
import os
import random
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

FEE = float(os.getenv("EXIT_BT_FEE_PCT", "0.2"))
SLIP = 0.1  # trail dolum kayması (%)
FILL = "trail"  # trail | close (close = en kötü senaryo: bar kapanışından dolum)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exit_exhaustion_backtest import Bar, connect, atr_pct_series, signals  # noqa: E402


def run(bars: list[Bar], i0: int, price: float, atr: float, stop_pct: float,
        horizon: int, volwin: int, spec: dict) -> tuple[float, int, str]:
    peak, mfe = price, 0.0
    trail = 0.0
    activated = False
    realized, done = 0.0, 0.0
    pending = list(spec.get("partials") or [])
    weak_min = spec.get("weak_min")
    weak_mfe = spec.get("weak_mfe", 0.0)
    widen_at = spec.get("widen_at")
    for k in range(i0 + 1, min(i0 + horizon, len(bars))):
        b = bars[k]
        held = k - i0
        if (b.l - price) / price * 100 <= -stop_pct:
            return realized + (-stop_pct) * (1 - done), held, "stop"
        peak = max(peak, b.h)
        mfe = max(mfe, (peak - price) / price * 100)
        close_pct = (b.c - price) / price * 100
        high_pct = (b.h - price) / price * 100
        while pending and high_pct >= pending[0][0]:
            lvl, frac = pending.pop(0)
            realized += lvl * frac
            done += frac
        if done >= 0.999:
            return realized, held, "partials_full"
        if not activated and mfe >= spec["activate"]:
            activated = True
        mult = spec["trail_mult"]
        if widen_at is not None and mfe >= widen_at:
            mult = spec.get("widen_mult", mult)
        if activated and atr > 0:
            trail = max(trail, peak * (1 - mult * atr / 100))
        if activated and trail > 0 and b.c <= trail:
            fill = close_pct if FILL == "close" else (trail * (1 - SLIP / 100) - price) / price * 100
            return realized + fill * (1 - done), held, "trail"
        # ölü işlem kesme: süre doldu, hâlâ hareket yok
        if weak_min is not None and held * 1 >= weak_min and mfe < weak_mfe:
            return realized + close_pct * (1 - done), held, "weak_exit"
        sig = spec.get("signal")
        if sig and mfe >= spec["activate"]:
            s = signals(bars, k)
            fired = (sum(s.values()) >= 2) if sig == "ANY2" else s.get(sig, False)
            if fired:
                return realized + close_pct * (1 - done), held, f"signal_{sig}"
    last = bars[min(i0 + horizon, len(bars)) - 1].c
    return realized + (last - price) / price * 100 * (1 - done), horizon, "horizon"


def boot(xs, iters=1200):
    if len(xs) < 30:
        return (float("nan"), float("nan"))
    rnd = random.Random(11); n = len(xs)
    m = sorted(sum(xs[rnd.randrange(n)] for _ in range(n)) / n for _ in range(iters))
    return m[int(0.025 * iters)], m[int(0.975 * iters)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--tf", default="1m", choices=["1m", "5m"])
    ap.add_argument("--out", default="reports")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--fill", default="trail", choices=["trail", "close"])
    ap.add_argument("--simple", action="store_true", help="yalnız trail çarpanı + sinyal (hızlı)")
    args = ap.parse_args()
    global FILL
    FILL = args.fill
    bar_sec = 60 if args.tf == "1m" else 300
    horizon = 240 if args.tf == "1m" else 48
    volwin = 30 if args.tf == "1m" else 12
    since = time.time() - args.days * 86400

    conn = connect()
    rows = conn.execute(
        """select symbol, entry_time, entry_price, stop_loss from auto_paper_trades
           where status='closed' and entry_time >= %s and entry_price > 0
           order by symbol, entry_time""", (since,)).fetchall()
    trades = [{"s": r[0], "t": float(r[1]), "p": float(r[2]),
               "sl": abs((float(r[3]) / float(r[2]) - 1) * 100) if r[3] else 3.0} for r in rows]
    syms = sorted({t["s"] for t in trades})
    bars: dict[str, list[Bar]] = defaultdict(list)
    cur = conn.cursor(name="g2"); cur.itersize = 40000
    cur.execute(
        """select symbol, open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
           from historical_candles where timeframe=%s and symbol = any(%s) and open_time >= %s
           order by symbol, open_time""", (args.tf, syms, int(since * 1000)))
    for s, ot, o, h, l, c, qv, tbq in cur:
        qv = float(qv or 0)
        bars[s].append(Bar(ot / 1000.0, float(o), float(h), float(l), float(c), qv,
                           (float(tbq) / qv) if qv > 0 and tbq is not None else 0.5))
    cur.close(); conn.close()

    atrs = {s: atr_pct_series(b) for s, b in bars.items()}
    idx = {s: {int(r.t) // bar_sec * bar_sec: i for i, r in enumerate(b)} for s, b in bars.items()}

    specs = []
    weaks = (None,) if args.simple else (None, (30, 1.0), (45, 1.5))
    parts = (None,) if args.simple else (None, "p50", "p30_30")
    widens = (None,) if args.simple else (None, (5.0, 1.2))
    sigs = (None, "VOL") if args.simple else (None, "VOL", "ANY2")
    for tm, weak, part, widen, sig in itertools.product((0.3, 0.5, 0.8), weaks, parts, widens, sigs):
        sp = {"trail_mult": tm, "activate": 0.5, "signal": sig,
              "weak_min": weak[0] * 60 // bar_sec if weak else None,
              "weak_mfe": weak[1] if weak else 0.0}
        if widen:
            sp["widen_at"], sp["widen_mult"] = widen
        if part == "p50":
            sp["partials"] = [(3.7, 0.5)]
        elif part == "p30_30":
            sp["partials"] = [(2.0, 0.3), (4.0, 0.3)]
        name = (f"trail{tm}" + (f"_weak{weak[0]}dk<{weak[1]}" if weak else "")
                + (f"_{part}" if part else "") + (f"_widen{widen[0]}" if widen else "")
                + (f"_{sig}" if sig else ""))
        specs.append((name, sp))

    res: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for tr in trades:
        b = bars.get(tr["s"]); t = idx.get(tr["s"])
        if not b or not t:
            continue
        i0 = None
        for sh in (-bar_sec, 0, bar_sec):
            i0 = t.get(int(tr["t"]) // bar_sec * bar_sec + sh)
            if i0 is not None:
                break
        if i0 is None or i0 + 5 >= len(b):
            continue
        atr = atrs[tr["s"]][i0] or 0.3
        for name, sp in specs:
            net, held, reason = run(b, i0, tr["p"], atr, tr["sl"], horizon, volwin, sp)
            res[name].append((tr["t"], net - FEE))

    cut = sorted(ts for rs in res.values() for ts, _ in rs)
    cut = cut[int(len(cut) * 0.66)]
    rows_out = []
    for name, rs in res.items():
        nets = [n for _, n in rs]
        lo, hi = boot(nets)
        rows_out.append({"policy": name, "n": len(nets), "exp": statistics.mean(nets),
                         "ci_lo": lo, "ci_hi": hi,
                         "train": statistics.mean([n for t, n in rs if t <= cut]),
                         "test": statistics.mean([n for t, n in rs if t > cut]),
                         "win": sum(1 for n in nets if n > 0) / len(nets) * 100})
    rows_out.sort(key=lambda r: -r["exp"])
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    md = ["# Çıkış Grid v2 — ölü işlem kesme + kademeli kâr + genişleyen iz",
          "",
          f"- İşlem: {rows_out[0]['n']} · {args.tf} bar · ufuk {horizon} bar · komisyon %{FEE} · trail kayması %{SLIP}",
          "- Aynı gerçek girişler; yalnız çıkış kuralı değişiyor.",
          "", "| Politika | n | Beklenti | %95 CI | Train | Test | Kazanma |", "|---|---:|---:|---|---:|---:|---:|"]
    for r in rows_out[: args.top]:
        md.append(f"| {r['policy']} | {r['n']} | **{r['exp']:+.3f}%** | [{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}] | "
                  f"{r['train']:+.3f}% | {r['test']:+.3f}% | {r['win']:.1f}% |")
    (out / f"exit_grid_v2_{args.tf}_{FILL}.md").write_text("\n".join(md), encoding="utf-8")
    with (out / f"exit_grid_v2_{args.tf}_{FILL}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows_out[0].keys())); w.writeheader(); w.writerows(rows_out)
    print((out / f"exit_grid_v2_{args.tf}.md").resolve(), len(specs), "politika")


if __name__ == "__main__":
    main()
