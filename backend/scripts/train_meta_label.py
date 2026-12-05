"""Meta-label modeli eğitimi (R7). Kullanım:
  python scripts/train_meta_label.py --csv veri.csv [--min-n 300] [--out yol.json]
  python scripts/train_meta_label.py --db        # kapanmış auto_paper işlemleri + diagnostics.scan
CSV sütunları: ts (epoch sn), net_pnl (işlem başı net PnL; % ya da TRY, tutarlı), opsiyonel label,
horizon_min, + app.meta_label.BASE_FEATURES sütunları (boş = eksik).
Model YAZILMAZ: n < min-n veya OOS seçilen net PnL <= tüm net PnL ise (nedeni basılır).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import warnings

import numpy as np

warnings.filterwarnings("ignore", message="Mean of empty slice")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import meta_label as ml  # noqa: E402


def load_csv(path: str) -> list[dict]:
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            raw = {k: ml._f(r.get(k)) for k in ml.BASE_FEATURES}
            ts, pnl = ml._f(r.get("ts")), ml._f(r.get("net_pnl"))
            if ts is None or pnl is None:
                continue
            lab = ml._f(r.get("label"))
            rows.append({"ts": ts, "pnl": pnl, "raw": raw, "horizon": (ml._f(r.get("horizon_min")) or 30) * 60,
                         "label": int(lab) if lab is not None else int(pnl > 0)})
    return rows


def load_db() -> list[dict]:
    import asyncio
    from app import database

    def op(conn):
        return conn.execute(
            """SELECT t.pnl, t.entry_time, t.exit_time, d.entry_evidence
                 FROM auto_paper_trades t JOIN auto_paper_trade_diagnostics d ON d.trade_id=t.id
                WHERE t.status='closed' AND t.pnl IS NOT NULL AND t.entry_time IS NOT NULL
                ORDER BY t.entry_time""").fetchall()

    rows = []
    for r in asyncio.run(database._run_db(op)):
        r = dict(r) if hasattr(r, "keys") else dict(zip(("pnl", "entry_time", "exit_time", "entry_evidence"), r))
        ev = r["entry_evidence"]
        ev = json.loads(ev) if isinstance(ev, str) else (ev or {})
        scan = ev.get("scan") if isinstance(ev.get("scan"), dict) else {}
        if not scan:
            continue
        et, xt = _ts(r["entry_time"]), _ts(r["exit_time"])
        raw = ml.extract_features({**ev, "scan_evidence": scan, "detected_at": et}, now_ts=et)
        rows.append({"ts": et, "pnl": float(r["pnl"]), "raw": raw, "label": int(float(r["pnl"]) > 0),
                     "horizon": max(60.0, (xt - et) if xt else 1800.0)})
    return rows


def _ts(v) -> float:
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).timestamp()
    try:
        return float(v)
    except (TypeError, ValueError):
        return datetime.fromisoformat(str(v)).replace(tzinfo=timezone.utc).timestamp() if v else 0.0


def purged_splits(ts: np.ndarray, horizon: np.ndarray, k: int = 5, embargo_frac: float = 0.01):
    """Zaman sıralı K blok; test bloğuyla [ts, ts+horizon] örtüşen eğitim örnekleri atılır,
    test bitişinden sonra embargo (toplam sürenin embargo_frac'ı) kadar örnek de atılır."""
    n = len(ts)
    order = np.argsort(ts)
    emb = (ts.max() - ts.min()) * embargo_frac
    for blk in np.array_split(order, k):
        if len(blk) == 0:
            continue
        t0, t1 = ts[blk].min(), (ts[blk] + horizon[blk]).max()
        mask = np.ones(n, bool)
        mask[blk] = False
        end = ts + horizon
        mask &= ~((end >= t0) & (ts <= t1 + emb))
        yield np.where(mask)[0], blk


def build_matrix(rows, mean=None, scale=None):
    names = ml.FEATURE_NAMES
    X = np.array([[np.nan if (ml._f(r["raw"].get(n)) is None and not n.endswith("_missing"))
                   else (ml._f(r["raw"].get(n)) if not n.endswith("_missing")
                         else (1.0 if r["raw"].get(n[:-8]) is None else 0.0))
                   for n in names] for r in rows], float)
    if mean is None:
        mean = np.nan_to_num(np.nanmean(X, axis=0) if len(X) else np.zeros(X.shape[1]), nan=0.0)
    X = np.where(np.isnan(X), mean, X)
    if scale is None:
        scale = X.std(axis=0)
        scale[scale < 1e-9] = 1.0
    return (X - mean) / scale, mean, scale


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv")
    ap.add_argument("--db", action="store_true")
    ap.add_argument("--min-n", type=int, default=300)
    ap.add_argument("--threshold", type=float, default=None)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--out", default=str(ml.MODEL_PATH))
    a = ap.parse_args(argv)
    if not a.csv and not a.db:
        ap.error("--csv veya --db gerekli")
    from sklearn.linear_model import LogisticRegression

    rows = load_csv(a.csv) if a.csv else load_db()
    n = len(rows)
    print(f"örnek sayısı: {n}")
    if n < a.min_n:
        print(f"RED: n={n} < {a.min_n}; model yazılmadı (önce shadow modda veri topla).")
        return 2
    thr = a.threshold if a.threshold is not None else ml.min_prob()
    ts = np.array([r["ts"] for r in rows]); hz = np.array([r["horizon"] for r in rows])
    y = np.array([r["label"] for r in rows]); pnl = np.array([r["pnl"] for r in rows])
    if len(set(y)) < 2:
        print("RED: tek sınıf; model yazılmadı.")
        return 2
    oof = np.full(n, np.nan)
    for tr, te in purged_splits(ts, hz, a.folds):
        if len(tr) < 20 or len(set(y[tr])) < 2:
            continue
        Xtr, mu, sd = build_matrix([rows[i] for i in tr])
        Xte, _, _ = build_matrix([rows[i] for i in te], mu, sd)
        oof[te] = LogisticRegression(C=0.5, max_iter=1000).fit(Xtr, y[tr]).predict_proba(Xte)[:, 1]
    ok = ~np.isnan(oof)
    sel = ok & (oof >= thr)
    all_net, sel_net = float(pnl[ok].sum()), float(pnl[sel].sum())
    prec = float(y[sel].mean()) if sel.any() else float("nan")
    print(f"OOS n={int(ok.sum())} seçilen={int(sel.sum())} eşik={thr}")
    print(f"precision(seçilen)={prec:.3f} taban isabet={float(y[ok].mean()):.3f}")
    print(f"net PnL tüm={all_net:.4f} seçilen={sel_net:.4f}")
    if not sel.any() or sel_net <= all_net:
        print("RED: OOS seçilen net PnL <= tüm net PnL; model yazılmadı.")
        return 3
    X, mu, sd = build_matrix(rows)
    clf = LogisticRegression(C=0.5, max_iter=1000).fit(X, y)
    ml.save_model({
        "version": 1, "feature_names": list(ml.FEATURE_NAMES), "mean": mu.tolist(), "scale": sd.tolist(),
        "coef": clf.coef_[0].tolist(), "intercept": float(clf.intercept_[0]),
        "trained_at": datetime.now(timezone.utc).isoformat(), "n": n,
        "oos": {"threshold": thr, "precision": prec, "net_all": all_net, "net_selected": sel_net},
    }, a.out)
    print(f"model yazıldı: {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
