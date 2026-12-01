#!/usr/bin/env python
"""Tükeniş eşiklerini VERİDEN kalibre eder (varsayımdan değil).

SORUN: canlı çıkış kuralındaki eşiklerin bir kısmı varsayım
(emir defteri < -0,15 · büyük satış > büyük alış · geri çekilme 0,5×ATR).
Bu script her sürücü için **AYIRT EDİCİLİĞİ en yüksek eşiği** ölçer.

YÖNTEM (etiketleme tepeye göre, yalnız teşhis için):
  POZİTİF sınıf : tepeye son 5 dakika (yükseliş bitiyor)
  NEGATİF sınıf : tepeden 15-30 dakika önce (trend sağlıklı)
  Her sürücü için eşik taranır; Youden J = TPR - FPR maksimize edilir.
  J ~0    → sürücü ayırt etmiyor (kuraldan çıkarılmalı)
  J >0,20 → kullanılabilir ayrım

GİRDİ: hft_minute_features (scripts/hft_ingest.py) + historical_candles 1m (fiyat)
ÇIKTI: reports/hft_threshold_calibration.md (+ .csv)

KULLANIM: python scripts/hft_threshold_calibrate.py --days 90
"""

from __future__ import annotations

import argparse
import csv
import os
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exit_exhaustion_backtest import connect  # noqa: E402

DRIVERS = ["depth_imbalance", "cvd", "buy_ratio", "big_net"]
# aranacak eşik aralıkları (küçükten büyüğe; "eşik altı = bozuk" mantığı)
GRID = {
    "depth_imbalance": [-0.40, -0.30, -0.25, -0.20, -0.15, -0.10, -0.05, 0.0],
    "cvd": [-50000, -20000, -10000, -5000, -1000, 0, 5000],
    "buy_ratio": [0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60],
    "big_net": [-60000, -30000, -10000, -5000, 0, 5000, 20000],
}


def labels(conn, since: float, hours: int = 3):
    """(sürücü, değer, sınıf) örnekleri üretir. sınıf: 1 = tepe öncesi, 0 = sağlıklı."""
    rows = conn.execute(
        """select t.symbol, t.entry_time, t.max_favorable_pct
           from auto_paper_trades t
           where t.status='closed' and t.entry_time >= %s and t.max_favorable_pct >= 3
           order by t.entry_time""", (since,)).fetchall()
    feats: dict[str, list[tuple]] = defaultdict(list)
    px: dict[str, dict[int, float]] = defaultdict(dict)
    cur = conn.cursor(name="cal_f"); cur.itersize = 50000
    cur.execute("""select symbol, minute_ts, depth_imbalance, cvd, buy_ratio, big_net
                   from hft_minute_features order by symbol, minute_ts""")
    for s, m, imb, cvd, br, bn in cur:
        feats[s].append((int(m), imb, cvd, br, bn))
    cur.close()
    cur = conn.cursor(name="cal_p"); cur.itersize = 50000
    cur.execute("""select symbol, open_time/60000, high from historical_candles
                   where timeframe='1m' and open_time >= %s""", (int(since * 1000),))
    for s, m, h in cur:
        px[s][int(m)] = float(h)
    cur.close()

    out = {d: [] for d in DRIVERS}
    used = 0
    for sym, et, mfe in rows:
        f = feats.get(sym)
        p = px.get(sym)
        if not f or not p:
            continue
        m0 = int(et) // 60
        seq = [r for r in f if m0 <= r[0] <= m0 + hours * 60 and p.get(r[0])]
        if len(seq) < 40:
            continue
        pk = max(range(len(seq)), key=lambda i: p[seq[i][0]])
        if pk < 31:
            continue
        used += 1
        for i in range(max(0, pk - 5), pk):                     # tepe yaklaşırken
            for j, d in enumerate(DRIVERS, start=1):
                v = seq[i][j]
                if v is not None:
                    out[d].append((float(v), 1))
        for i in range(max(0, pk - 30), max(0, pk - 15)):        # sağlıklı trend
            for j, d in enumerate(DRIVERS, start=1):
                v = seq[i][j]
                if v is not None:
                    out[d].append((float(v), 0))
    return out, used


def youden(samples: list[tuple[float, int]], thr: float) -> tuple[float, float, float]:
    """(TPR, FPR, J) — 'değer < thr' pozitif tahmini."""
    pos = [1 for v, y in samples if y == 1]
    neg = [1 for v, y in samples if y == 0]
    npos, nneg = len(pos), len(neg)
    if not npos or not nneg:
        return (0, 0, 0)
    tp = sum(1 for v, y in samples if y == 1 and v < thr)
    fp = sum(1 for v, y in samples if y == 0 and v < thr)
    tpr, fpr = tp / npos, fp / nneg
    return (tpr, fpr, tpr - fpr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--out", default="reports")
    args = ap.parse_args()
    conn = connect()
    try:
        data, used = labels(conn, time.time() - args.days * 86400)
    finally:
        conn.close()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    md = ["# Tükeniş eşiği kalibrasyonu (veriden)", "",
          f"- Kullanılan işlem: **{used}** · pencere 3 saat · 1m",
          "- Pozitif: tepeye son 5 dk · Negatif: tepeden 15-30 dk önce",
          "- Kural: `değer < eşik` → 'yükseliş bitiyor' tahmini. J = TPR − FPR.", "",
          "| Sürücü | Örnek (poz/neg) | En iyi eşik | TPR | FPR | J | Karar |",
          "|---|---:|---:|---:|---:|---:|---|"]
    rows_csv = []
    for d in DRIVERS:
        sm = data[d]
        npos = sum(1 for _, y in sm if y == 1)
        nneg = sum(1 for _, y in sm if y == 0)
        if npos < 30 or nneg < 30:
            md.append(f"| {d} | {npos}/{nneg} | — | — | — | — | **örneklem yetersiz** |")
            continue
        best = None
        for thr in GRID[d]:
            tpr, fpr, j = youden(sm, thr)
            if best is None or j > best[3]:
                best = (thr, tpr, fpr, j)
        thr, tpr, fpr, j = best
        verdict = ("güçlü ayrım" if j > 0.25 else "zayıf ama kullanılır" if j > 0.12
                   else "**ayırt etmiyor — kuraldan çıkar**")
        md.append(f"| {d} | {npos}/{nneg} | **{thr:g}** | {tpr:.2f} | {fpr:.2f} | {j:+.3f} | {verdict} |")
        rows_csv.append({"driver": d, "n_pos": npos, "n_neg": nneg, "threshold": thr,
                         "tpr": round(tpr, 3), "fpr": round(fpr, 3), "j": round(j, 3)})
    md += ["", "**Nasıl kullanılır:** J>0,12 olan sürücüler canlı kurala girer, eşiği buradaki değerle değiştirilir; J~0 olan sürücü skordan çıkarılır (skor eşiği ona göre yeniden ayarlanır)."]
    (out / "hft_threshold_calibration.md").write_text("\n".join(md), encoding="utf-8")
    with (out / "hft_threshold_calibration.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["driver", "n_pos", "n_neg", "threshold", "tpr", "fpr", "j"])
        w.writeheader()
        w.writerows(rows_csv)
    print((out / "hft_threshold_calibration.md").resolve(), f"islem={used}")


if __name__ == "__main__":
    main()
