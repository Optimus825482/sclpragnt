#!/usr/bin/env python
"""Canlı çıkış kontrolü — emir defteri likiditesi + anlık akış + duraklama.

Bir pozisyonun tutulup tutulmayacağını **şu anki** verilerle söyler:
  * EMİR DEFTERİ: ilk %1 içindeki alıcı/satıcı notional, denge, en büyük duvarlar
  * ANLIK AKIŞ  : son N dakikanın gerçek işlemleri (agresör tarafı) → alıcı oranı, CVD
  * BÜYÜK İŞLEM : defter derinliğine göre anlamlı büyüklükteki işlemler (whale)
  * DURAKLAMA   : son 5 × 1m mumda yeni tepe var mı
Çıktı: sürücü skoru (0-4) ve karar (TUT / KISMİ ÇIK / ÇIK) + seviyeler.

KULLANIM: python scripts/live_exit_check.py ACETRY [--entry 4.42] [--samples 3]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request

BASE = "https://api.binance.me"


def api(path: str, **q):
    url = f"{BASE}{path}?" + "&".join(f"{k}={v}" for k, v in q.items())
    req = urllib.request.Request(url, headers={"User-Agent": "scalper-exit/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def depth_state(symbol: str) -> dict:
    d = api("/api/v3/depth", symbol=symbol, limit=100)
    bids = [(float(p), float(q)) for p, q in d["bids"]]
    asks = [(float(p), float(q)) for p, q in d["asks"]]
    mid = (bids[0][0] + asks[0][0]) / 2
    band = mid * 0.01  # %1 bant
    bid_n = sum(p * q for p, q in bids if p >= mid - band)
    ask_n = sum(p * q for p, q in asks if p <= mid + band)
    imb = (bid_n - ask_n) / (bid_n + ask_n) if (bid_n + ask_n) else None
    walls = sorted([("ALIŞ", p, p * q) for p, q in bids[:40]] +
                   [("SATIŞ", p, p * q) for p, q in asks[:40]], key=lambda x: -x[2])[:5]
    return {"bid_n": bid_n, "ask_n": ask_n, "imb": imb, "mid": mid,
            "spread_pct": (asks[0][0] - bids[0][0]) / mid * 100, "walls": walls,
            "bid_top": bids[0][0], "ask_top": asks[0][0]}


def flow_state(symbol: str, minutes: int = 10) -> dict:
    """Son N dakikanın gerçek işlemleri: agresör tarafına göre alıcı/satıcı."""
    tr = api("/api/v3/trades", symbol=symbol, limit=1000)
    cutoff = (time.time() - minutes * 60) * 1000
    rows = [t for t in tr if float(t["time"]) >= cutoff]
    if not rows:
        rows = tr[-200:]
    buy = sum(float(t["price"]) * float(t["qty"]) for t in rows if not t["isBuyerMaker"])
    sell = sum(float(t["price"]) * float(t["qty"]) for t in rows if t["isBuyerMaker"])
    notional = [float(t["price"]) * float(t["qty"]) for t in rows]
    big_thr = statistics.median(notional) * 25 if notional else 0
    big_buy = sum(float(t["price"]) * float(t["qty"]) for t in rows
                  if not t["isBuyerMaker"] and float(t["price"]) * float(t["qty"]) >= big_thr)
    big_sell = sum(float(t["price"]) * float(t["qty"]) for t in rows
                   if t["isBuyerMaker"] and float(t["price"]) * float(t["qty"]) >= big_thr)
    return {"buy": buy, "sell": sell, "cvd": buy - sell,
            "ratio": buy / (buy + sell) if (buy + sell) else None,
            "big_buy": big_buy, "big_sell": big_sell, "n": len(rows),
            "big_thr": big_thr}


def stall_state(symbol: str, bars: int = 15) -> dict:
    k = api("/api/v3/klines", symbol=symbol, interval="1m", limit=bars)
    highs = [float(x[2]) for x in k]
    vols = [float(x[7]) for x in k]
    return {"high5": max(highs[-5:]), "high_prev": max(highs[:-5]) if len(highs) > 5 else max(highs),
            "stall": max(highs[-5:]) < max(highs[:-5]) if len(highs) > 5 else False,
            "vol_last5": statistics.mean(vols[-5:]), "vol_prev": statistics.mean(vols[:-5]) if len(vols) > 5 else statistics.mean(vols)}


def evaluate(symbol: str, entry: float | None) -> dict:
    d = depth_state(symbol)
    f = flow_state(symbol)
    s = stall_state(symbol)
    price = d["mid"]
    pnl = (price / entry - 1) * 100 if entry else None
    score = 0
    reasons = []
    if d["imb"] is not None and d["imb"] < -0.15:
        score += 1
        reasons.append(f"defter satıcıda ({d['imb']:+.2f})")
    if f["ratio"] is not None and f["ratio"] < 0.45:
        score += 1
        reasons.append(f"alıcı oranı {f['ratio']:.2f}")
    if f["cvd"] < 0:
        score += 1
        reasons.append("CVD negatif")
    if f["big_sell"] > f["big_buy"]:
        score += 1
        reasons.append("büyük satış > büyük alış")
    vol_dry = s["vol_prev"] > 0 and s["vol_last5"] < 0.7 * s["vol_prev"]
    if vol_dry:
        reasons.append("hacim kuruyor")
    return {"price": price, "pnl": pnl, "score": score, "reasons": reasons,
            "stall": s["stall"], "vol_dry": vol_dry, "depth": d, "flow": f, "stall_d": s}


def verdict(r: dict) -> tuple[str, str]:
    sc, stall = r["score"], r["stall"]
    if sc >= 3 and stall:
        return "ÇIK", "3+ sürücü bozuk + fiyat durakladı"
    if sc >= 2 and stall:
        return "KISMİ ÇIK (yarısını sat)", "2 sürücü bozuk + duraklama"
    if sc >= 2 and not stall:
        return "TUT (tetikte kal)", "sürücüler bozuluyor ama yeni tepe geliyor"
    if sc <= 1 and not stall:
        return "TUT", "sürücüler sağlam, trend sürüyor"
    return "TUT (izlemeye al)", "karışık sinyal"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("--entry", type=float, default=None)
    ap.add_argument("--samples", type=int, default=3)
    ap.add_argument("--gap", type=int, default=15)
    args = ap.parse_args()
    sym = args.symbol.upper()
    hist = []
    for i in range(args.samples):
        r = evaluate(sym, args.entry)
        d, f, s = r["depth"], r["flow"], r["stall_d"]
        print(f"\n=== {sym} örnek {i+1}/{args.samples} · fiyat {r['price']:.4f}"
              + (f" · girişe göre {r['pnl']:+.2f}%" if r["pnl"] is not None else ""))
        print(f"EMİR DEFTERİ  %1 bant: alış {d['bid_n']:,.0f}₺ / satış {d['ask_n']:,.0f}₺"
              f" → denge {d['imb']:+.2f} · spread %{d['spread_pct']:.3f}")
        print("  duvarlar: " + " | ".join(f"{w[0]} {w[1]:.4f} = {w[2]:,.0f}₺" for w in d["walls"][:4]))
        print(f"AKIŞ (son 10dk, {f['n']} işlem)  alıcı {f['buy']:,.0f}₺ / satıcı {f['sell']:,.0f}₺"
              f" → CVD {f['cvd']:+,.0f}₺ · oran {f['ratio']:.2f}")
        print(f"BÜYÜK İŞLEM  eşik {f['big_thr']:,.0f}₺ → alış {f['big_buy']:,.0f}₺ / satış {f['big_sell']:,.0f}₺")
        print(f"1m MUM  son5 tepe {s['high5']:.4f} vs önceki {s['high_prev']:.4f}"
              f" → duraklama={'EVET' if s['stall'] else 'hayır'} · hacim son5/önceki "
              f"{s['vol_last5']/s['vol_prev']:.2f}x" if s["vol_prev"] else "")
        karar, gerekce = verdict(r)
        print(f"SÜRÜCÜ SKORU {r['score']}/4 → **{karar}** — {gerekce}")
        if r["reasons"]:
            print("  bozulan: " + ", ".join(r["reasons"]))
        hist.append(r["score"])
        if i < args.samples - 1:
            time.sleep(args.gap)
    if len(hist) > 1:
        print(f"\nskor seyri: {hist} ({'kötüleşiyor' if hist[-1] > hist[0] else 'iyileşiyor' if hist[-1] < hist[0] else 'sabit'})")


if __name__ == "__main__":
    main()
