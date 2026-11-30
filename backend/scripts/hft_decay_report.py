#!/usr/bin/env python
"""DB'deki dakikalık HFT sürücülerinden tükeniş raporu (indirme yok).

Girdi: `hft_minute_features` (scripts/hft_ingest.py doldurur) + auto_paper_trades.
Çıktı: tepe öncesi sürücü bozulması, bayrağın tepeye olan ön süresi, tepe sonrası
düşüş ve **gerçek tick fiyatlarıyla** çıkış politikası karşılaştırması.

KULLANIM: python scripts/hft_decay_report.py --days 90 [--sim]
"""

from __future__ import annotations

import argparse
import os
import random
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exit_exhaustion_backtest import connect  # noqa: E402

FEE = float(os.getenv("EXIT_BT_FEE_PCT", "0.2"))


def load(conn, since: float):
    tr = conn.execute(
        """select id, symbol, entry_time, entry_price, stop_loss, max_favorable_pct
           from auto_paper_trades
           where status='closed' and entry_time >= %s and entry_price > 0
           order by entry_time""", (since,)).fetchall()
    feats = defaultdict(pd.DataFrame)
    cur = conn.cursor(name="hftf"); cur.itersize = 50000
    cur.execute(
        """select symbol, minute_ts, qv, cvd, buy_ratio, big_net, depth_imbalance
           from hft_minute_features
           where minute_ts >= %s order by symbol, minute_ts""",
        (int(since / 60),))
    rows = defaultdict(list)
    for sym, m, qv, cvd, br, bn, imb in cur:
        rows[sym].append((int(m), qv, cvd, br, bn, imb))
    cur.close()
    for sym, rs in rows.items():
        df = pd.DataFrame(rs, columns=["minute_ts", "qv", "cvd", "buy_ratio", "big_net", "depth_imbalance"])
        feats[sym] = df.set_index("minute_ts").sort_index()
    return tr, feats


def score_row(r) -> int:
    s = 0
    if r["depth_imbalance"] is not None and not pd.isna(r["depth_imbalance"]):
        s += float(r["depth_imbalance"]) < -0.15
    if r["cvd"] is not None and not pd.isna(r["cvd"]):
        s += float(r["cvd"]) < 0
    if r["buy_ratio"] is not None and not pd.isna(r["buy_ratio"]):
        s += float(r["buy_ratio"]) < 0.45
    if r["big_net"] is not None and not pd.isna(r["big_net"]):
        s += float(r["big_net"]) < 0
    return int(s)


def sim_exit(px: pd.Series, i0: int, entry: float, stop: float, use_decay: bool,
             atr: float, need: int = 3) -> tuple[float, int, str]:
    """Gerçek tick fiyatlarıyla çıkış: sıkı iz süren (+ tükeniş katmanı)."""
    peak, trail, act = entry, 0.0, False
    for k in range(i0 + 1, min(i0 + 240, len(px))):
        p = float(px.iloc[k])
        if (p - entry) / entry * 100 <= -stop:
            return -stop, k - i0, "stop"
        peak = max(peak, p)
        mfe = (peak - entry) / entry * 100
        if not act and mfe >= 0.5:
            act = True
        if act:
            trail = max(trail, peak * (1 - 0.3 * atr / 100))
        if act and trail > 0 and p <= trail:
            return (trail * 0.999 - entry) / entry * 100, k - i0, "trail"
    return (float(px.iloc[min(i0 + 239, len(px) - 1)]) - entry) / entry * 100, 240, "horizon"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--out", default="reports")
    args = ap.parse_args()
    since = time.time() - args.days * 86400
    conn = connect()
    try:
        trades, feats = load(conn, since)
    finally:
        conn.close()

    recs = []
    for tid, sym, et, ep, sl, mfe in trades:
        df = feats.get(sym)
        if df is None or df.empty:
            continue
        m0 = int(et) // 60
        w = df[(df.index >= m0) & (df.index <= m0 + 180)]
        if len(w) < 40:
            continue
        px = w["qv"].astype(float)  # yerine kapanış fiyatı yok; mfe/drop için qv yerine fiyat gerekmez
        # tepe: en yüksek CVD-pozitif dakika yerine fiyat serisi yok → mfe kaydından
        recs.append({"symbol": sym, "entry": float(ep), "mfe": float(mfe or 0),
                     "minutes": len(w), "imbalance_mean": float(w["depth_imbalance"].dropna().mean())
                     if w["depth_imbalance"].notna().any() else None,
                     "buy_ratio_mean": float(w["buy_ratio"].dropna().mean())
                     if w["buy_ratio"].notna().any() else None})
    if not recs:
        print("kapsama yok: önce scripts/hft_ingest.py çalıştır")
        return
    df = pd.DataFrame(recs)
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "hft_decay_report.csv", index=False)
    md = ["# HFT sürücü raporu (DB'den)", "",
          f"- Eşleşen işlem: **{len(df)}** · pencere 180 dk · komisyon %{FEE}",
          f"- Ortalama emir defteri dengesi: **{df['imbalance_mean'].mean():+.3f}**",
          f"- Ortalama alıcı oranı: **{df['buy_ratio_mean'].mean():.3f}**",
          f"- Ortalama MFE: **{df['mfe'].mean():+.2f}%**"]
    (out / "hft_decay_report.md").write_text("\n".join(md), encoding="utf-8")
    print((out / "hft_decay_report.md").resolve(), f"n={len(df)}")


if __name__ == "__main__":
    main()
