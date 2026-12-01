#!/usr/bin/env python
"""Tek sembolün KENDİ tepelerinden tükeniş eşiği kalibrasyonu.

FARK: paper işlem beklemez. Sembolün 1m fiyat geçmişinden **yüzlerce tepe**
bulur (yükseliş → dönüş), her tepe için son 5 dakikayı "pozitif", tepeden
15-30 dk öncesini "negatif" etiketler ve her sürücünün ayırt ediciliğini ölçer.

  pozitif  : tepeye son 5 dakika       (yükseliş bitiyor)
  negatif  : tepeden 15-30 dakika önce (trend sağlıklı)

Sürücüler (hft_minute_features): derinlik dengesi, CVD, alıcı oranı, büyük işlem
net akışı. Her biri için eşik taranır, Youden J = TPR − FPR maksimize edilir.

KULLANIM:
  python scripts/hft_calibrate_symbol.py --symbol ACETRY --start 2026-09-01 --end 2026-10-28
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exit_exhaustion_backtest import connect  # noqa: E402

DRIVERS = ["depth_imbalance", "cvd", "buy_ratio", "big_net"]
GRID = {
    "depth_imbalance": [-0.50, -0.40, -0.35, -0.30, -0.25, -0.20, -0.15, -0.10, -0.05, 0.0, 0.10],
    "cvd": [-100000, -50000, -20000, -10000, -5000, -2000, 0, 2000, 5000],
    "buy_ratio": [0.25, 0.30, 0.35, 0.40, 0.45, 0.48, 0.50, 0.55, 0.60],
    "big_net": [-200000, -100000, -50000, -20000, -5000, 0, 5000, 20000],
}


def load(conn, symbol: str, t0: float, t1: float):
    px: dict[int, tuple[float, float, float]] = {}
    for m, h, l, c in conn.execute(
        """select open_time/60000, high, low, close from historical_candles
           where timeframe='1m' and symbol=%s and open_time between %s and %s
           order by open_time""", (symbol, int(t0 * 1000), int(t1 * 1000))):
        px[int(m)] = (float(h), float(l), float(c))
    ft: dict[int, tuple] = {}
    for m, imb, cvd, br, bn in conn.execute(
        """select minute_ts, depth_imbalance, cvd, buy_ratio, big_net
           from hft_minute_features where symbol=%s and minute_ts between %s and %s""",
        (symbol, int(t0) // 60, int(t1) // 60)):
        ft[int(m)] = (imb, cvd, br, bn)
    return px, ft


def find_tops(px: dict[int, tuple], rise_pct=2.0, drop_pct=1.0, look=30, after=15):
    """Yerel tepeler: son 30 dk içinde %rise yükselmiş, sonraki 15 dk'da %drop düşmüş."""
    ms = sorted(px)
    tops = []
    for i in range(look, len(ms) - after, 5):  # 5 dakikalık adım (örtüşmeyi azaltır)
        m = ms[i]
        h = px[m][0]
        prev = [px[x] for x in ms[i - look:i]]
        if not prev:
            continue
        lo = min(p[1] for p in prev)
        if (h / lo - 1) * 100 < rise_pct:
            continue
        if h < max(p[0] for p in prev):
            continue  # zirve değil
        nxt = [px[x] for x in ms[i + 1:i + 1 + after]]
        if not nxt:
            continue
        low_after = min(p[1] for p in nxt)
        if (h - low_after) / h * 100 < drop_pct:
            continue
        tops.append((m, h, (low_after - h) / h * 100))
    return tops


def youden(samples, thr):
    pos = [v for v, y in samples if y == 1]
    neg = [v for v, y in samples if y == 0]
    if not pos or not neg:
        return 0.0, 0.0, 0.0
    tp = sum(1 for v, y in samples if y == 1 and v < thr) / len(pos)
    fp = sum(1 for v, y in samples if y == 0 and v < thr) / len(neg)
    return tp, fp, tp - fp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--rise", type=float, default=2.0)
    ap.add_argument("--drop", type=float, default=1.0)
    ap.add_argument("--out", default="reports")
    args = ap.parse_args()
    sym = args.symbol.upper()
    if args.start:
        from datetime import datetime, timezone
        t0 = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        t1 = (datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
              if args.end else time.time())
    else:
        t1 = time.time() - 7200
        t0 = t1 - args.days * 86400

    conn = connect()
    try:
        px, ft = load(conn, sym, t0, t1)
    finally:
        conn.close()
    if not px or not ft:
        print(f"veri yok: mum={len(px)} hft={len(ft)} — once hft_ingest_symbol.py")
        return
    tops = find_tops(px, args.rise, args.drop)
    samples = {d: [] for d in DRIVERS}
    used = 0
    for m, h, dd in tops:
        if not all(x in ft for x in (m - 5, m - 20, m - 30)):
            continue
        ok = True
        pre, base = [], []
        for k in range(m - 5, m):
            if k in ft:
                pre.append(ft[k])
        for k in range(m - 30, m - 15):
            if k in ft:
                base.append(ft[k])
        if len(pre) < 3 or len(base) < 8:
            continue
        used += 1
        for j, d in enumerate(DRIVERS):
            pv = [x[j] for x in pre if x[j] is not None]
            bv = [x[j] for x in base if x[j] is not None]
            if not pv or not bv:
                ok = False
                continue
            samples[d].append((float(statistics.mean(pv)), 1))
            samples[d].append((float(statistics.mean(bv)), 0))
        if not ok:
            continue

    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    md = [f"# {sym} — kendi tepelerinden eşik kalibrasyonu", "",
          f"- Tepe bulundu: **{len(tops)}** · kalibrasyona giren: **{used}**",
          f"- Tepe tanımı: 30 dk içinde +%{args.rise:g} yükselmiş, sonraki 15 dk'da −%{args.drop:g} düşmüş",
          f"- Aralık: 1m fiyat + dakikalık emir defteri/CVD", "",
          "| Sürücü | poz/neg örnek | En iyi eşik | TPR | FPR | J | Karar |",
          "|---|---:|---:|---:|---:|---:|---|"]
    rows = []
    for d in DRIVERS:
        sm = samples[d]
        npos = sum(1 for _, y in sm if y == 1)
        nneg = sum(1 for _, y in sm if y == 0)
        if npos < 20 or nneg < 20:
            md.append(f"| {d} | {npos}/{nneg} | — | — | — | — | örneklem yetersiz |")
            continue
        # (tpr, fpr, J, eşik) — J'ye göre en iyi (önceki hata: eşiğe göre sıralıyordu)
        best = max((youden(sm, thr) + (thr,) for thr in GRID[d]), key=lambda t: t[2])
        tpr, fpr, j, thr = best
        karar = ("güçlü ayrım" if j > 0.25 else "kullanılabilir" if j > 0.12
                 else "**ayırt etmiyor — çıkar**")
        md.append(f"| {d} | {npos}/{nneg} | **{thr:g}** | {tpr:.2f} | {fpr:.2f} | {j:+.3f} | {karar} |")
        rows.append({"driver": d, "n_pos": npos, "n_neg": nneg, "threshold": thr,
                     "tpr": round(tpr, 3), "fpr": round(fpr, 3), "j": round(j, 3)})
    # tepe başına ortalama düşüş (ölçüm)
    if tops:
        md += ["", f"- Tepe sonrası ortalama düşüş: **{statistics.mean([t[2] for t in tops]):.2f}%**"]
    md += ["", "**Kural:** J>0,12 → canlı skora gir, eşiği bu değerle değiştir. J~0 → sürücüyü çıkar."]
    (out / f"hft_calibration_{sym}.md").write_text("\n".join(md), encoding="utf-8")
    with (out / f"hft_calibration_{sym}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["driver", "n_pos", "n_neg", "threshold", "tpr", "fpr", "j"])
        w.writeheader(); w.writerows(rows)
    print((out / f"hft_calibration_{sym}.md").resolve(), f"tepe={len(tops)} kullanilan={used}")


if __name__ == "__main__":
    main()
