#!/usr/bin/env python
"""DÜZELTME mi TEPE mi? — sembol bazlı, geçmişten öğrenen ayrım algoritması.

SORU (Erkan): fiyat tepeden %1-2 geri çekildiğinde bu **düzeltme** mi (devam
edecek) yoksa **tepe dönüşü** mü (çıkmalıyım)? Bunu sembolün KENDİ geçmişinden
ayırt edebilir miyiz?

YÖNTEM:
  1. 1m fiyattan "tepe" olayları bulunur (30 dk içinde +%X yükseliş, sonra
     geri çekilme başlıyor).
  2. Her tepe için ilk **%0,8'lik geri çekilme anı** yakalanır (canlıda karar
     verdiğimiz an).
  3. O andaki sürücüler okunur (YALNIZ geçmişe bakarak).
  4. Sonuç etiketi: sonraki 45 dk içinde yeni tepe gelirse **DUZELTME**,
     fiyat %2 daha düşerse **TEPE**, ikisi de yoksa belirsiz (atılır).
  5. Her sürücü için eşik taranır (Youden J) → hangi değer "tepe"yi ayırt ediyor.

ÇIKTI: reports/pullback_vs_top.md — sembol bazlı ayrım gücü ve eşikler.
KULLANIM: python scripts/hft_pullback_vs_top.py --symbols ACETRY CHIPTRY ...
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exit_exhaustion_backtest import connect  # noqa: E402

RETREAT_PCT = 0.8          # canlı kural: taban geri çekilme
LOOKBACK = 30              # tepe öncesi yükseliş penceresi (dk)
HORIZON = 45               # sonuç penceresi (dk)
REVERSAL_EXTRA_PCT = 2.0   # "tepe" sayılmak için ek düşüş

FEATURES = ["cvd_5m", "buy_ratio_5m", "depth_imb_5m", "big_net_5m",
            "vol_ratio", "run_pct", "ret_pct", "dist_ema20_pct"]
GRID = {
    "cvd_5m": [-400000, -200000, -100000, -50000, -20000, 0, 50000, 200000],
    "buy_ratio_5m": [0.30, 0.35, 0.40, 0.45, 0.50, 0.55],
    "depth_imb_5m": [-0.30, -0.20, -0.15, -0.10, -0.05, 0.0, 0.10],
    "big_net_5m": [-200000, -100000, -50000, -10000, 0, 50000],
    "vol_ratio": [0.5, 0.7, 0.9, 1.1, 1.3, 1.6],
    "run_pct": [1.5, 2.0, 3.0, 4.0, 6.0],
    "ret_pct": [0.8, 1.0, 1.3, 1.6, 2.0, 2.5],
    "dist_ema20_pct": [0.2, 0.5, 1.0, 2.0, 3.0, 5.0],
}


def load(conn, symbol: str, t0: float, t1: float):
    px: dict[int, tuple] = {}
    for m, h, l, c in conn.execute(
        """select open_time/60000, high, low, close from historical_candles
           where timeframe='1m' and symbol=%s and open_time between %s and %s
           order by open_time""", (symbol, int(t0 * 1000), int(t1 * 1000))):
        px[int(m)] = (float(h), float(l), float(c))
    ft: dict[int, tuple] = {}
    for m, imb, cvd, br, bn, qv in conn.execute(
        """select minute_ts, depth_imbalance, cvd, buy_ratio, big_net, qv
           from hft_minute_features where symbol=%s and minute_ts between %s and %s""",
        (symbol, int(t0) // 60, int(t1) // 60)):
        ft[int(m)] = (imb, cvd, br, bn, qv)
    return px, ft


def events(px: dict[int, tuple], ft: dict[int, tuple]) -> list[dict]:
    """Tepeleri ve ilk %0,8'lik geri çekilme anını bul; sonucu etiketle."""
    ms = sorted(px)
    atr_pct = {}
    out = []
    for i in range(LOOKBACK + 15, len(ms) - HORIZON, 3):
        m = ms[i]
        h = px[m][0]
        prev = [px[x] for x in ms[i - LOOKBACK:i]]
        if not prev:
            continue
        lo = min(p[1] for p in prev)
        run_pct = (h / lo - 1) * 100
        if run_pct < 2.0 or h < max(p[0] for p in prev):
            continue  # yükseliş yok ya da zirve değil
        peak_h = h
        # geri çekilme anı: %0,8 düşüş
        j = None
        for k in range(i + 1, min(i + 40, len(ms))):
            if (peak_h - px[ms[k]][1]) / peak_h * 100 >= RETREAT_PCT:
                j = k
                break
        if j is None:
            continue
        mk = ms[j]
        wins = [ft[x] for x in ms[j - 5:j] if x in ft]
        base = [ft[x] for x in ms[j - 30:j - 5] if x in ft]
        if len(wins) < 3 or len(base) < 10:
            continue
        cvd_5m = sum((w[1] or 0) for w in wins)
        br = [w[2] for w in wins if w[2] is not None]
        imb = [w[0] for w in wins if w[0] is not None]
        bn = sum((w[3] or 0) for w in wins)
        v5 = sum((w[4] or 0) for w in wins)
        vb = sum((w[4] or 0) for w in base) / max(1, len(base)) * 5
        # 20 bar EMA
        closes = [px[x][2] for x in ms[max(0, j - 20):j + 1]]
        ema = closes[0]
        for c in closes[1:]:
            ema = c * (2 / 21) + ema * (1 - 2 / 21)
        dist_ema = (px[mk][2] / ema - 1) * 100 if ema else 0.0
        # sonuç
        fut = [px[x] for x in ms[j + 1:j + 1 + HORIZON]]
        if not fut:
            continue
        new_high = max(p[0] for p in fut) > peak_h
        low_after = min(p[1] for p in fut)
        deeper = (peak_h - low_after) / peak_h * 100 >= RETREAT_PCT + REVERSAL_EXTRA_PCT
        if new_high and deeper:
            continue  # belirsiz: hem yeni tepe hem derin düşüş
        label = 1 if deeper and not new_high else (0 if new_high else None)
        if label is None:
            continue
        hold_ret = (px[ms[min(j + HORIZON, len(ms) - 1)]][2] / px[mk][2] - 1) * 100
        out.append({
            "minute": mk, "label": label, "peak": peak_h, "hold_ret": hold_ret,
            "run_pct": run_pct,
            "ret_pct": (peak_h - px[mk][2]) / peak_h * 100,
            "cvd_5m": cvd_5m,
            "buy_ratio_5m": statistics.mean(br) if br else None,
            "depth_imb_5m": statistics.mean(imb) if imb else None,
            "big_net_5m": bn,
            "vol_ratio": (v5 / vb) if vb else None,
            "dist_ema20_pct": dist_ema,
        })
    return out


def youden(samples, thr, direction="lt"):
    pos = [v for v, y in samples if y == 1]
    neg = [v for v, y in samples if y == 0]
    if not pos or not neg:
        return 0.0, 0.0, 0.0
    if direction == "lt":
        tp = sum(1 for v, y in samples if y == 1 and v < thr) / len(pos)
        fp = sum(1 for v, y in samples if y == 0 and v < thr) / len(neg)
    else:
        tp = sum(1 for v, y in samples if y == 1 and v > thr) / len(pos)
        fp = sum(1 for v, y in samples if y == 0 and v > thr) / len(neg)
    return tp, fp, tp - fp


def analyse(symbol: str, rows: list[dict]) -> dict:
    tops = [r for r in rows if r["label"] == 1]
    corr = [r for r in rows if r["label"] == 0]
    res = {"symbol": symbol, "tepe": len(tops), "duzeltme": len(corr), "features": []}
    for f in FEATURES:
        sm = []
        for r in rows:
            v = r.get(f)
            if v is not None:
                sm.append((float(v), r["label"]))
        if len(sm) < 40:
            continue
        best = None
        for direction in ("lt", "gt"):
            for thr in GRID[f]:
                tpr, fpr, j = youden(sm, thr, direction)
                if best is None or j > best[3]:
                    best = (tpr, fpr, j, thr, direction)
        if best:
            tpr, fpr, j, thr, direction = best
            res["features"].append({"feature": f, "threshold": thr, "dir": direction,
                                    "tpr": round(tpr, 3), "fpr": round(fpr, 3), "j": round(j, 3)})
    res["features"].sort(key=lambda x: -x["j"])
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*", default=["ACETRY", "CHIPTRY", "PUMPTRY", "BERATRY", "NILTRY", "EULTRY"])
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--out", default="reports")
    args = ap.parse_args()
    t1 = time.time() - 86400
    t0 = t1 - args.days * 86400
    conn = connect()
    md = ["# Düzeltme mi, tepe mi? — sembol bazlı geçmiş ayrımı", "",
          f"- Kural: tepeden **%{RETREAT_PCT}** geri çekilme anı; sonuç {HORIZON} dk içinde",
          f"- **DUZELTME** = yeni tepe geldi · **TEPE** = %{REVERSAL_EXTRA_PCT} daha düştü ve yeni tepe yok",
          f"- Pencere: son {args.days} gün · eşik: Youden J (TPR − FPR)", ""]
    all_rows = {}
    policy_md = []
    policy_md.append("## Politika karşılaştırması — çekilme anında ÇIKMAK mı, TUTMAK mı?")
    policy_md.append("")
    policy_md.append("`tut_getiri` = çekilme anından " + str(HORIZON) + " dk sonraki fiyat değişimi (%).")
    policy_md.append("")
    policy_md.append("| Sembol | Çekilme | Taban tepe oranı | TÜMÜNDE tut getirisi | Sinyalli tut getirisi | Sinyalsiz tut getirisi |")
    policy_md.append("|---|---:|---:|---:|---:|---:|---:|")
    for sym in args.symbols:
        try:
            px, ft = load(conn, sym, t0, t1)
        except Exception as exc:
            md.append(f"## {sym}\n- veri hatası: {exc}\n")
            continue
        if not px or not ft:
            md.append(f"## {sym}\n- veri yok (mum {len(px)}, hft {len(ft)})\n")
            continue
        rows = events(px, ft)
        all_rows[sym] = rows
        r = analyse(sym, rows)
        top_share = r["tepe"] / max(1, r["tepe"] + r["duzeltme"]) * 100
        holds = [x["hold_ret"] for x in rows if x.get("hold_ret") is not None]
        sig_holds, rest_holds = [], []
        if r["features"]:
            f0 = r["features"][0]
            for x in rows:
                v = x.get(f0["feature"])
                if v is None:
                    continue
                hit = (float(v) < f0["threshold"]) if f0["dir"] == "lt" else (float(v) > f0["threshold"])
                (sig_holds if hit else rest_holds).append(x["hold_ret"])
        policy_md.append(
            f"| {sym} | {len(rows)} | %{top_share:.0f} | "
            f"{statistics.mean(holds):+.2f}% | "
            f"{(statistics.mean(sig_holds) if sig_holds else float('nan')):+.2f}% | "
            f"{(statistics.mean(rest_holds) if rest_holds else float('nan')):+.2f}% |")
        md.append(f"## {sym} — tepe {r['tepe']} · düzeltme {r['duzeltme']} (taban tepe oranı %{top_share:.0f})")
        if not r["features"]:
            md.append("- örneklem yetersiz\n")
            continue
        md.append("")
        md.append("| Sürücü | Eşik | Yön | TEPE yakalama | Yanlış alarm | J |")
        md.append("|---|---:|---|---:|---:|---:|")
        for f in r["features"][:6]:
            yon = "değer < eşik" if f["dir"] == "lt" else "değer > eşik"
            md.append(f"| {f['feature']} | {f['threshold']:g} | {yon} | {f['tpr']:.2f} | {f['fpr']:.2f} | {f['j']:+.3f} |")
        md.append("")
    conn.close()
    md[5:5] = policy_md + [""]
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    (out / "pullback_vs_top.md").write_text("\n".join(md), encoding="utf-8")
    print((out / "pullback_vs_top.md").resolve())


if __name__ == "__main__":
    main()
