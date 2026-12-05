"""Eşik doğrulama (R8): CSV (time, score, net_pnl_pct) + eşik ızgarası -> purged walk-forward OOS,
n_trials, en iyinin DSR'ı ve eşikler arası PBO.

Kullanım: python scripts/validate_thresholds.py trades.csv --grid 60:95:5 [--hold-sec 3600]
"""
import argparse
import csv
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app import validation_stats as vs  # noqa: E402


def load_csv(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                rows.append((float(r["time"]), float(r["score"]), float(r["net_pnl_pct"])))
            except (KeyError, ValueError):
                continue
    rows.sort()
    return np.array(rows, dtype=float).reshape(-1, 3)


def rows_to_array(rows):
    """[(time, score, net_pnl_pct), ...] → zaman sıralı (n, 3) dizi; eksik/NaN satırlar atılır."""
    clean = []
    for r in rows:
        try:
            t, sc, p = float(r[0]), float(r[1]), float(r[2])
        except (TypeError, ValueError, IndexError):
            continue
        if t == t and sc == sc and p == p:
            clean.append((t, sc, p))
    clean.sort()
    return np.array(clean, dtype=float).reshape(-1, 3)


def parse_grid(grid: str = "60:95:5"):
    lo, hi, st = (float(x) for x in str(grid).split(":"))
    if st <= 0 or hi < lo:
        raise ValueError("geçersiz ızgara (başla:bitiş:adım)")
    return [float(x) for x in np.arange(lo, hi + 1e-9, st)]


def validate(data, thresholds, min_rows: int = 50) -> dict:
    """Uygulama içi giriş noktası (Kalibrasyon sekmesi): yalnız RAPOR üretir, hiçbir şeyi uygulamaz.

    Dönüş: {"status": "ok"|"rejected", "reason", "n_rows", + evaluate() alanları}.
    """
    n = int(len(data))
    if n < min_rows:
        return {"status": "rejected", "n_rows": n, "reason": f"Yetersiz veri (<{min_rows} satır)"}
    r = evaluate(data, thresholds)
    r.update(status="ok", n_rows=n, reason=None, recommended_threshold=float(r["best"]["threshold"]))
    return r


def evaluate(data, thresholds, n_splits=5, embargo=2, n_partitions=8):
    """Her eşik için işlem yapılan (score>=th) örneklerin getirisi; seri = score<th ise 0."""
    scores, pnl = data[:, 1], data[:, 2]
    n = len(pnl)
    splits = vs.walk_forward_splits(n, n_splits=n_splits, embargo=embargo)
    test_idx = np.concatenate([te for _, te in splits])
    perf = np.column_stack([np.where(scores >= th, pnl, 0.0) for th in thresholds])
    oos = perf[test_idx]
    per = []
    for j, th in enumerate(thresholds):
        taken = oos[:, j][scores[test_idx] >= th]
        sr, sk, ku, nobs = vs.sharpe_stats(taken)
        per.append({"threshold": th, "n_oos_trades": int(nobs), "oos_net_pnl": float(taken.sum()),
                    "sharpe": sr, "skew": sk, "kurt": ku})
    srs = np.array([p["sharpe"] for p in per])
    best = int(np.argmax(srs))
    b = per[best]
    dsr = vs.deflated_sharpe_ratio(b["sharpe"], len(thresholds), b["skew"], b["kurt"],
                                   max(b["n_oos_trades"], 2),
                                   float(srs.var(ddof=1)) if len(srs) > 1 else None)
    pbo = vs.pbo_cscv(oos, n_partitions=n_partitions)
    return {"per_threshold": per, "n_trials": len(thresholds), "best": b, "dsr": dsr, "pbo": pbo["pbo"]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--grid", default="60:95:5", help="başla:bitiş:adım")
    args = ap.parse_args(argv)
    ths = parse_grid(args.grid)
    data = load_csv(args.csv)
    if len(data) < 50:
        print("Yetersiz veri (<50 satır)")
        return 1
    r = evaluate(data, ths)
    print(f"{'esik':>6} {'n':>5} {'netPnL':>10} {'sharpe':>8}")
    for p in r["per_threshold"]:
        print(f"{p['threshold']:6.1f} {p['n_oos_trades']:5d} {p['oos_net_pnl']:10.3f} {p['sharpe']:8.3f}")
    b = r["best"]
    print(f"n_trials={r['n_trials']} en_iyi={b['threshold']} DSR={r['dsr']:.3f} PBO={r['pbo']:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
