#!/usr/bin/env python
"""TÜKENİŞ SİNYALİ ÇIKIŞ BACKTEST'İ — "hareket bitti mi?" erken uyarısı.

SORUN (ölçüldü, `exit_mfe_profile`): 2086 gerçek işlemde
  * MFE medyanı +%3,71 · p70 +%7,31 · p80 +%10,19
  * tepeye ulaşma medyanı **45 dk** (yalnız %44'ü ilk 30 dk'da)
  * tepeden sonraki **15 dk'da medyan 4,76 puan** geri veriliyor
Yani tepe önceden bilinemez ama tepe sonrası düşüş hızlı ve büyük → erken
çıkış sinyalinin değeri yüksek.

TEST EDİLEN SİNYALLER (5m bar, giriş sonrası):
  VOL   : hacim son 12 barın medyanının <0,55'i VE bar kırmızı (alıcı çekildi)
  FLOW  : taker alıcı oranı <0,45 (satıcı taraf agresif) — 2 bar üst üste
  WICK  : yeni tepede üst fitil baskın (high-close)/(high-low) >= 0,55 (reddetme)
  LH    : 2 bar üst üste alçalan tepe + alçalan kapanış (momentum bozulması)
  ANY2  : yukarıdakilerden son 2 barda en az 2 tanesi

POLİTİKALAR: trail tek başına (ROLL0.5x_act0.5 — önceki turun kazananı),
trail + her sinyal, ölçülen MFE yüzdeliklerine göre KADEMELİ çıkış.

KULLANIM: python scripts/exit_exhaustion_backtest.py --days 90
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

FILL = "close"
FEE = float(os.getenv("EXIT_BT_FEE_PCT", "0.2"))
TF = "5m"
HORIZON = 48  # TF bar sayısı (5m×48 = 1m×240 = 4 saat)


def connect():
    url = os.getenv("DATABASE_URL")
    if not url:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from dotenv import load_dotenv
            load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        except Exception:
            pass
        url = os.getenv("DATABASE_URL")
    import psycopg
    return psycopg.connect(url)


class Bar:
    __slots__ = ("t", "o", "h", "l", "c", "qv", "taker_ratio")

    def __init__(self, t, o, h, l, c, qv, taker_ratio):
        self.t, self.o, self.h, self.l, self.c = t, o, h, l, c
        self.qv, self.taker_ratio = qv, taker_ratio


def load(conn, since: float):
    rows = conn.execute(
        """select symbol, entry_time, entry_price, stop_loss, take_profit
           from auto_paper_trades
           where status='closed' and entry_time >= %s and entry_price > 0
           order by symbol, entry_time""", (since,)).fetchall()
    trades = []
    for sym, et, ep, sl, tp in rows:
        ep = float(ep)
        trades.append({"symbol": sym, "t": float(et), "price": ep,
                       "stop": abs((float(sl) / ep - 1) * 100) if sl else 3.0,
                       "tp": abs((float(tp) / ep - 1) * 100) if tp else None})
    syms = sorted({t["symbol"] for t in trades})
    bars: dict[str, list[Bar]] = defaultdict(list)
    cur = conn.cursor(name="exh")
    cur.itersize = 20000
    cur.execute(
        """select symbol, open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
           from historical_candles
           where timeframe=%s and symbol = any(%s) and open_time >= %s
           order by symbol, open_time""",
        (TF, syms, int(since * 1000)))
    for sym, ot, o, h, l, c, qv, tbq in cur:
        qv = float(qv or 0)
        ratio = (float(tbq) / qv) if qv > 0 and tbq is not None else 0.5
        bars[sym].append(Bar(ot / 1000.0, float(o), float(h), float(l), float(c), qv, ratio))
    cur.close()
    return trades, bars


def atr_pct_series(bars: list[Bar], n: int = 14) -> list[float]:
    out = [0.0] * len(bars)
    trs: list[float] = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        trs.append(max(b.h - b.l, abs(b.h - p.c), abs(b.l - p.c)))
        if len(trs) >= n:
            out[i] = (sum(trs[-n:]) / n) / b.c * 100
    return out


VOLWIN = 12  # sinyalde hacim medyanı penceresi (bar sayısı)


def signals(bars: list[Bar], k: int) -> dict[str, bool]:
    """k barında tükeniş sinyalleri (yalnız geçmişe bakar)."""
    b = bars[k]
    window = bars[max(0, k - VOLWIN):k]
    vols = sorted(x.qv for x in window) or [1.0]
    med = vols[len(vols) // 2] or 1.0
    vol_fade = b.qv < 0.55 * med and b.c < b.o
    flow = (b.taker_ratio < 0.45 and b.c < b.o
            and bars[k - 1].taker_ratio < 0.50)
    rng = b.h - b.l
    wick = rng > 0 and (b.h - b.c) / rng >= 0.55 and b.h >= max(x.h for x in bars[max(0, k - 5):k])
    lh = (k >= 2 and b.h < bars[k - 1].h and b.c < bars[k - 1].c
          and bars[k - 1].h < bars[k - 2].h)
    return {"VOL": vol_fade, "FLOW": flow, "WICK": wick, "LH": lh}


def run_policy(bars: list[Bar], i0: int, price: float, atr: float, stop_pct: float,
               kind: str, partials: list[tuple[float, float]] | None = None) -> tuple[float, int, str]:
    """kind: trail | trail+<SIG> | trail+ANY2 | sig_only_<SIG> | ladder
    partials: [(kâr %, satış oranı)] — kademeli çıkış."""
    peak = price
    mfe = 0.0
    trail_stop = 0.0
    activated = False
    realized = 0.0
    done = 0.0
    pending = list(partials or [])
    for k in range(i0 + 1, min(i0 + HORIZON, len(bars))):
        b = bars[k]
        held = k - i0
        if (b.l - price) / price * 100 <= -stop_pct:
            gross = -stop_pct
            rest = (realized + gross * (1 - done)) if done else gross
            return rest, held, "stop"
        peak = max(peak, b.h)
        mfe = max(mfe, (peak - price) / price * 100)
        close_pct = (b.c - price) / price * 100
        high_pct = (b.h - price) / price * 100
        # kademeli kâr alımı (sinyalden bağımsız)
        while pending and high_pct >= pending[0][0]:
            lvl, frac = pending.pop(0)
            realized += lvl * frac
            done += frac
        if partials and done >= 0.999:
            return realized, held, "ladder_full"
        # trailing aktivasyonu
        if not activated and mfe >= 0.5:
            activated = True
        if activated and atr > 0:
            cand = peak * (1 - 0.5 * atr / 100)
            trail_stop = max(trail_stop, cand)
        if kind.startswith("sig_only"):
            sig = kind.split("_", 2)[2]
            s = signals(bars, k)
            fired = s[sig] if sig in s else (sum(s.values()) >= 2)
            if fired and mfe >= 0.5:
                return realized + close_pct * (1 - done), held, f"signal_{sig}"
            continue
        if activated and trail_stop > 0 and b.c <= trail_stop:
            if FILL == "trail":
                fill_pct = (trail_stop * (1 - 0.001) - price) / price * 100
                return realized + fill_pct * (1 - done), held, "trail"
            return realized + close_pct * (1 - done), held, "trail"
        if kind != "trail" and mfe >= 0.5:
            s = signals(bars, k)
            sig = kind.split("+", 1)[1]
            fired = (sum(s.values()) >= 2) if sig == "ANY2" else s.get(sig, False)
            if fired:
                return realized + close_pct * (1 - done), held, f"signal_{sig}"
    last = bars[min(i0 + HORIZON, len(bars)) - 1].c
    return realized + (last - price) / price * 100 * (1 - done), HORIZON, "horizon"


def boot(xs: list[float], iters: int = 1500) -> tuple[float, float]:
    if len(xs) < 30:
        return (float("nan"), float("nan"))
    rnd = random.Random(11)
    n = len(xs)
    m = sorted(sum(xs[rnd.randrange(n)] for _ in range(n)) / n for _ in range(iters))
    return m[int(0.025 * iters)], m[int(0.975 * iters)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--out", default="reports")
    ap.add_argument("--tf", default="5m", choices=["1m", "5m"])
    ap.add_argument("--fill", default="close", choices=["close", "trail"], help="trail: dolum trail seviyesinde (-%0,1 kayma)")
    args = ap.parse_args()
    global TF, HORIZON, VOLWIN, FILL
    FILL = args.fill
    TF = args.tf
    HORIZON = 240 if TF == "1m" else 48
    VOLWIN = 30 if TF == "1m" else 12
    since = time.time() - args.days * 86400

    conn = connect()
    try:
        trades, bars = load(conn, since)
    finally:
        conn.close()
    atrs = {s: atr_pct_series(b) for s, b in bars.items()}
    idx = {s: {int(r.t) // 300 * 300: i for i, r in enumerate(b)} for s, b in bars.items()}

    policies = {
        "trail": ("trail", None),
        "trail+VOL": ("trail+VOL", None),
        "trail+FLOW": ("trail+FLOW", None),
        "trail+WICK": ("trail+WICK", None),
        "trail+LH": ("trail+LH", None),
        "trail+ANY2": ("trail+ANY2", None),
        "sig_only_VOL": ("sig_only_VOL", None),
        "sig_only_ANY2": ("sig_only_ANY2", None),
        "ladder_50@p3.7": ("trail", [(3.7, 0.5)]),
        "ladder_50@p5": ("trail", [(5.0, 0.5)]),
        "ladder_2x30@p3.7_p7.3": ("trail", [(3.7, 0.3), (7.3, 0.3)]),
        "ladder_50@p3.7+ANY2": ("trail+ANY2", [(3.7, 0.5)]),
    }
    res: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
    for tr in trades:
        sym = tr["symbol"]; b = bars.get(sym); t = idx.get(sym)
        if not b or not t:
            continue
        i0 = None
        for sh in (-300, 0, 300):
            i0 = t.get(int(tr["t"]) // 300 * 300 + sh)
            if i0 is not None:
                break
        if i0 is None or i0 + 5 >= len(b):
            continue
        atr = atrs[sym][i0] or 0.5
        for name, (kind, partials) in policies.items():
            net, held, reason = run_policy(b, i0, tr["price"], atr, tr["stop"], kind, partials)
            res[name].append((tr["t"], net - FEE, reason))

    cut = sorted(ts for rs in res.values() for ts, _, _ in rs)
    cut = cut[int(len(cut) * 0.66)]
    rows = []
    for name, rs in res.items():
        nets = [n for _, n, _ in rs]
        lo, hi = boot(nets)
        rows.append({
            "policy": name, "n": len(nets),
            "exp": statistics.mean(nets), "ci_lo": lo, "ci_hi": hi,
            "train": statistics.mean([n for t, n, _ in rs if t <= cut]),
            "test": statistics.mean([n for t, n in [(t, n) for t, n, _ in rs] if t > cut]),
            "win": sum(1 for n in nets if n > 0) / len(nets) * 100,
        })
    rows.sort(key=lambda r: -r["exp"])

    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    md = [
        "# Tükeniş Sinyali Çıkış Backtest'i",
        "",
        f"- İşlem: {rows[0]['n'] if rows else 0} · ufuk {HORIZON} bar (5m = 4 saat) · komisyon %{FEE}",
        "- Trail tabanı: aktivasyon +%0,5, mesafe 0,5×ATR(5m) (önceki turun kazananı)",
        "- Kademeli seviyeler **ölçülen** MFE dağılımından: p50 +%3,71 · p70 +%7,31",
        "",
        "| Politika | n | Beklenti | %95 CI | Train | Test | Kazanma |",
        "|---|---:|---:|---|---:|---:|---:|",
    ]
    for r in rows:
        md.append(f"| {r['policy']} | {r['n']} | **{r['exp']:+.3f}%** | [{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}] | "
                  f"{r['train']:+.3f}% | {r['test']:+.3f}% | {r['win']:.1f}% |")
    (out / "exit_exhaustion.md").write_text("\n".join(md), encoding="utf-8")
    (out / f"exit_exhaustion_{TF}_{FILL}.md").write_text("\n".join(md), encoding="utf-8")
    with (out / "exit_exhaustion.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    print((out / "exit_exhaustion.md").resolve())


if __name__ == "__main__":
    main()
