#!/usr/bin/env python
"""SÜRÜCÜ TÜKENİŞİ ANALİZİ — "yükselişi besleyen etkenler önce mi azalıyor?"

SORU (Erkan): yükseliş için hacim + para girişi + likidite gerekir. Bunlar
azalınca yükseliş önce yavaşlar, sonra sürünür, sonra döner. Fiyat düşmeden
ÖNCE bunu görebilir miyiz? Kaç dakika önce?

YÖNTEM: her gerçek işlem için 1m mumlarda **tepe barı** bulunur (geleceği
bildiğimizi varsayarak, yalnız teşhis için), sonra tepe ÖNCESİNDEKİ barlarda
sürücülerin zaten bozulup bozulmadığına bakılır:
  * HACİM      : son 5 bar ort. hacim / önceki 10 bar ort. hacim
  * PARA GİRİŞİ: taker alıcı oranı (taker_buy_quote / quote_volume) trendi
  * LİKİDİTE   : işlem sayısı (trade_count) trendi
  * BÜYÜK SATIŞ: ortalama işlem büyüklüğü (quote_volume / trade_count) artışı
                 + satıcı lehine akış (büyük emirlerin satışa dönmesi)
  * FİYAT DURAKLAMASI: son 5 barda yeni tepe gelmemesi

Ayrıca **canlı** kural olarak test edilir: tükeniş bayrağı (3 sürücüden 2'si
bozuk + fiyat durakladı) tetiklendiğinde çıkış, iz süren ile kıyaslanır.

KULLANIM: python scripts/exit_driver_decay.py --days 90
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exit_exhaustion_backtest import Bar, connect  # noqa: E402

FEE = float(os.getenv("EXIT_BT_FEE_PCT", "0.2"))
BAR = 60  # 1m
HORIZON = 240  # 4 saat


def load(conn, since: float):
    rows = conn.execute(
        """select symbol, entry_time, entry_price, stop_loss from auto_paper_trades
           where status='closed' and entry_time >= %s and entry_price > 0
           order by symbol, entry_time""", (since,)).fetchall()
    trades = [{"s": r[0], "t": float(r[1]), "p": float(r[2]),
               "sl": abs((float(r[3]) / float(r[2]) - 1) * 100) if r[3] else 3.0} for r in rows]
    syms = sorted({t["s"] for t in trades})
    bars: dict[str, list[Bar]] = defaultdict(list)
    counts: dict[str, list[int]] = defaultdict(list)
    cur = conn.cursor(name="dv"); cur.itersize = 40000
    cur.execute(
        """select symbol, open_time, open, high, low, close, quote_volume,
                  taker_buy_quote_volume, trade_count
           from historical_candles where timeframe='1m' and symbol = any(%s) and open_time >= %s
           order by symbol, open_time""", (syms, int(since * 1000)))
    for s, ot, o, h, l, c, qv, tbq, tc in cur:
        qv = float(qv or 0)
        bars[s].append(Bar(ot / 1000.0, float(o), float(h), float(l), float(c), qv,
                           (float(tbq) / qv) if qv > 0 and tbq is not None else 0.5))
        counts[s].append(int(tc or 0))
    cur.close()
    return trades, bars, counts


def mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else 0.0


def driver_state(bars: list[Bar], counts: list[int], k: int) -> dict[str, float]:
    """k barında sürücülerin son 5 bar vs önceki 10 bar oranı (1.0 = değişmedi)."""
    vol_recent = mean([b.qv for b in bars[k - 5:k]])
    vol_base = mean([b.qv for b in bars[k - 15:k - 5]]) or 1.0
    flow_recent = mean([b.taker_ratio for b in bars[k - 5:k]])
    flow_base = mean([b.taker_ratio for b in bars[k - 15:k - 5]]) or 0.5
    cnt_recent = mean([counts[k - 5:k][i] for i in range(5)])
    cnt_base = mean([counts[k - 15:k - 5][i] for i in range(10)]) or 1.0
    size_recent = mean([bars[j].qv / max(1, counts[j]) for j in range(k - 5, k)])
    size_base = mean([bars[j].qv / max(1, counts[j]) for j in range(k - 15, k - 5)]) or 1.0
    return {
        "vol_ratio": vol_recent / vol_base,
        "flow_delta": flow_recent - flow_base,
        "count_ratio": cnt_recent / cnt_base,
        "size_ratio": size_recent / size_base,
        "stall": 0.0 if max(b.h for b in bars[k - 5:k]) >= max(b.h for b in bars[k - 15:k - 5]) else 1.0,
    }


def decay_flags(st: dict[str, float]) -> int:
    """Kaç sürücü bozuk? (hacim kurudu, para girişi zayıfladı, likidite azaldı,
    büyük satış arttı) + fiyat durakladı."""
    n = 0
    n += st["vol_ratio"] < 0.80
    n += st["flow_delta"] < -0.03
    n += st["count_ratio"] < 0.85
    n += st["size_ratio"] > 1.25 and st["flow_delta"] < 0
    return n


def run_trail(bars, i0, price, stop, mult=0.3, activate=0.5, atr=None):
    peak = price
    trail = 0.0
    act = False
    for k in range(i0 + 1, min(i0 + HORIZON, len(bars))):
        b = bars[k]
        if (b.l - price) / price * 100 <= -stop:
            return -stop, k - i0, "stop"
        peak = max(peak, b.h)
        mfe = (peak - price) / price * 100
        if not act and mfe >= activate:
            act = True
        if act and atr and atr > 0:
            trail = max(trail, peak * (1 - mult * atr / 100))
        if act and trail > 0 and b.c <= trail:
            return (trail * 0.999 - price) / price * 100, k - i0, "trail"
    last = bars[min(i0 + HORIZON, len(bars)) - 1].c
    return (last - price) / price * 100, HORIZON, "horizon"


def run_decay(bars, counts, i0, price, stop, atr, need=2, stall=True, mult=0.3, min_mfe=0.0):
    peak = price
    trail = 0.0
    act = False
    for k in range(i0 + 1, min(i0 + HORIZON, len(bars))):
        b = bars[k]
        if (b.l - price) / price * 100 <= -stop:
            return -stop, k - i0, "stop"
        peak = max(peak, b.h)
        mfe = (peak - price) / price * 100
        if not act and mfe >= 0.5:
            act = True
        if act and b.c <= trail and trail > 0:
            return (trail * 0.999 - price) / price * 100, k - i0, "trail"
        if act and k - 15 > i0 and mfe >= min_mfe:
            st = driver_state(bars, counts, k)
            flags = decay_flags(st)
            if flags >= need and (not stall or st["stall"] > 0):
                return (b.c - price) / price * 100, k - i0, f"decay{flags}"
        # yedek güvenlik: aynı taban iz süren (0,3 × ATR1m)
        if act and atr > 0:
            trail = max(trail, peak * (1 - mult * atr / 100))
    last = bars[min(i0 + HORIZON, len(bars)) - 1].c
    return (last - price) / price * 100, HORIZON, "horizon"


def atr_series(bars, n=14):
    out = [0.0] * len(bars)
    trs = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        trs.append(max(b.h - b.l, abs(b.h - p.c), abs(b.l - p.c)))
        if len(trs) >= n:
            out[i] = (sum(trs[-n:]) / n) / b.c * 100
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--out", default="reports")
    args = ap.parse_args()
    since = time.time() - args.days * 86400
    conn = connect()
    try:
        trades, bars, counts = load(conn, since)
    finally:
        conn.close()
    atrs = {s: atr_series(b) for s, b in bars.items()}
    idx = {s: {int(r.t) // BAR * BAR: i for i, r in enumerate(b)} for s, b in bars.items()}

    diag = {"vol": [], "flow": [], "count": [], "size": [], "all": []}
    lead = defaultdict(list)
    dd_with, dd_without = [], []
    trail_res, decay2_res, decay3_res, decay2p_res, decay2_nostall = [], [], [], [], []

    for tr in trades:
        b = bars.get(tr["s"]); c = counts.get(tr["s"]); t = idx.get(tr["s"])
        if not b or not c or not t:
            continue
        i0 = None
        for sh in (-BAR, 0, BAR):
            i0 = t.get(int(tr["t"]) // BAR * BAR + sh)
            if i0 is not None:
                break
        if i0 is None or i0 + 20 >= len(b):
            continue
        atr = atrs[tr["s"]][i0] or 0.3
        window = b[i0 + 1:i0 + HORIZON]
        if len(window) < 20:
            continue
        pk = max(range(len(window)), key=lambda j: window[j].h)
        if pk < 16:
            continue  # tepe çok erken: geriye bakacak yer yok
        kb = i0 + 1 + pk
        st_pre = driver_state(b, counts[tr["s"]], kb)
        for name, cond in (
            ("vol", st_pre["vol_ratio"] < 0.80),
            ("flow", st_pre["flow_delta"] < -0.03),
            ("count", st_pre["count_ratio"] < 0.85),
            ("size", st_pre["size_ratio"] > 1.25 and st_pre["flow_delta"] < 0),
        ):
            diag[name].append(1 if cond else 0)
        diag["all"].append(1 if decay_flags(st_pre) >= 2 else 0)
        # canlı bayrağın ilk tetiklendiği an → tepeye kadarki süre (dakika)
        first = None
        for k in range(i0 + 16, kb + 1):
            if decay_flags(driver_state(b, counts[tr["s"]], k)) >= 2:
                first = k
                break
        if first:
            lead["any"].append(kb - first)
            for nm, key, thr in (("vol", "vol_ratio", lambda v: v < 0.80),
                                 ("flow", "flow_delta", lambda v: v < -0.03),
                                 ("count", "count_ratio", lambda v: v < 0.85)):
                pass
        # tepe sonrası geri çekilme
        if pk + 15 < len(window):
            post = (window[pk].h - min(x.l for x in window[pk + 1:pk + 16])) / window[pk].h * 100
            (dd_with if decay_flags(st_pre) >= 2 else dd_without).append(post)
        trail_res.append(run_trail(b, i0, tr["p"], tr["sl"], atr=atr)[0] - FEE)
        decay2_res.append(run_decay(b, c, i0, tr["p"], tr["sl"], atr, need=2)[0] - FEE)
        decay3_res.append(run_decay(b, c, i0, tr["p"], tr["sl"], atr, need=3)[0] - FEE)
        decay2p_res.append(run_decay(b, c, i0, tr["p"], tr["sl"], atr, need=2, min_mfe=2.0)[0] - FEE)
        decay2_nostall.append(run_decay(b, c, i0, tr["p"], tr["sl"], atr, need=2, stall=False)[0] - FEE)

    def boot(xs, it=1200):
        if len(xs) < 30:
            return (float("nan"), float("nan"))
        rnd = random.Random(11); n = len(xs)
        m = sorted(sum(xs[rnd.randrange(n)] for _ in range(n)) / n for _ in range(it))
        return m[int(0.025 * it)], m[int(0.975) if False else int(0.975 * it)]

    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    n = len(diag["all"])
    md = ["# Sürücü Tükenişi Analizi — yükseliş ölmeden önce görünüyor mu?", "",
          f"- İşlem: {n} · 1m mum · tepe barı tespit edilip **öncesindeki** sürücüler incelendi", "",
          "## 1) Tepe ÖNCESİNDE (son 5 bar) sürücü bozulması", "",
          "| Sürücü | Bozulma oranı |", "|---|---:|"]
    for nm, label in (("vol", "Hacim kuruması (son5 / önceki10 < 0,80)"),
                      ("flow", "Para girişi zayıflaması (taker alıcı oranı -0,03)"),
                      ("count", "Likidite azalması (işlem sayısı < 0,85)"),
                      ("size", "Büyük satış artışı (ortalama emir ≥ 1,25× + akış satıcıda)")):
        md.append(f"| {label} | **%{sum(diag[nm]) / len(diag[nm]) * 100:.0f}** |")
    md.append(f"| **En az 2 sürücü birden** | **%{sum(diag['all']) / n * 100:.0f}** |")

    leads = lead["any"]
    md += ["", "## 2) Tükeniş bayrağı tepeye kaç dakika ÖNCE yanıyor?", ""]
    if leads:
        s = sorted(leads)
        md += [f"- Sinyal veren işlem: **{len(s)}/{n}** (%{len(s) / n * 100:.0f})",
               f"- Medyan ön süre: **{s[len(s) // 2]} dk** · ortalama {statistics.mean(s):.0f} dk",
               f"- %25 dilim {s[len(s) // 4]} dk · %75 dilim {s[3 * len(s) // 4]} dk"]
    md += ["", "## 3) Tükeniş görülen vs görülmeyen işlemde tepe sonrası düşüş (puan)", ""]
    if dd_with and dd_without:
        md += [f"- Tükeniş VAR  : medyan **{statistics.median(dd_with):.2f}** puan (n={len(dd_with)})",
               f"- Tükeniş YOK  : medyan **{statistics.median(dd_without):.2f}** puan (n={len(dd_without)})"]
    md += ["", "## 4) Politikaya dönüşünce (1m, komisyon %0,2)", "",
           "| Politika | Beklenti | %95 CI |", "|---|---:|---|"]
    for nm, xs in (("iz süren 0,3×ATR1m (taban)", trail_res),
                   ("tükeniş ≥2 sürücü + duraklama → çık", decay2_res),
                   ("tükeniş ≥3 sürücü + duraklama → çık", decay3_res),
                   ("tükeniş ≥2 + duraklama + kâr ≥%2", decay2p_res),
                   ("tükeniş ≥2 (duraklama aranmadan)", decay2_nostall)):
        lo, hi = boot(xs)
        md.append(f"| {nm} | **{statistics.mean(xs):+.3f}%** | [{lo:+.3f}, {hi:+.3f}] |")
    (out / "exit_driver_decay.md").write_text("\n".join(md), encoding="utf-8")
    print((out / "exit_driver_decay.md").resolve(), "n=", n)


if __name__ == "__main__":
    main()
