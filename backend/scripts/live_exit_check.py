#!/usr/bin/env python
"""Canlı çıkış kontrolü — emir defteri likiditesi + anlık akış + duraklama.

Bir pozisyonun tutulup tutulmayacağını **şu anki** verilerle söyler:
  * EMİR DEFTERİ: ilk %1 içindeki alıcı/satıcı notional, denge, en büyük duvarlar
  * ANLIK AKIŞ  : son N dakikanın gerçek işlemleri (agresör tarafı) → alıcı oranı, CVD
  * BÜYÜK İŞLEM : defter derinliğine göre anlamlı büyüklükteki işlemler (whale)
  * DURAKLAMA   : son 5 × 1m mumda yeni tepe var mı
Çıktı: sürücü skoru (0-4) ve karar (TUT / KISMİ ÇIK / ÇIK) + seviyeler.

SÜREKLİ İZLEME: --samples 0 (varsayılan) → Ctrl+C'ye kadar döngü.
Kararlar renkli: TUT=yeşil, KISMI=sarı, ÇIK=kırmızı; karar değişince alarm satırı.

KULLANIM: python scripts/live_exit_check.py ACETRY [--entry 4.42] [--samples 0]
          python scripts/live_exit_check.py ACETRY --full        # ayrıntılı blok
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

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


def stall_state(symbol: str, bars: int = 20) -> dict:
    """1m mumlardan duraklama + ATR1m (geri çekilme eşiği için)."""
    k = api("/api/v3/klines", symbol=symbol, interval="1m", limit=bars)
    highs = [float(x[2]) for x in k]
    lows = [float(x[3]) for x in k]
    closes = [float(x[4]) for x in k]
    vols = [float(x[7]) for x in k]
    trs = [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
           for i in range(1, len(k))]
    atr = statistics.mean(trs[-14:]) if len(trs) >= 14 else statistics.mean(trs or [0])
    return {"high5": max(highs[-5:]), "high_prev": max(highs[:-5]) if len(highs) > 5 else max(highs),
            "stall": max(highs[-5:]) < max(highs[:-5]) if len(highs) > 5 else False,
            "vol_last5": statistics.mean(vols[-5:]), "vol_prev": statistics.mean(vols[:-5]) if len(vols) > 5 else statistics.mean(vols),
            "atr": atr, "high_15m": max(highs[-15:]) if len(highs) >= 15 else max(highs)}


def evaluate(symbol: str, entry: float | None, depth_thr: float = -0.10) -> dict:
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
    depth_bad = bool(d["imb"] is not None and d["imb"] < depth_thr)
    return {"price": price, "pnl": pnl, "score": score, "reasons": reasons,
            "depth_bad": depth_bad, "depth_thr": depth_thr,
            "stall": s["stall"], "vol_dry": vol_dry, "depth": d, "flow": f, "stall_d": s,
            "atr": s.get("atr") or 0.0, "dd_from_peak": None}


def verdict(r: dict) -> tuple[str, str]:
    """Karar. Duraklama (5 × 1m mum) 4-5 dakika geç geldiği için yerine
    **ölçülebilir geri çekilme** de kabul edilir:
      hızlı: tepe − 0,5×ATR(1m) · yumuşak: tepe − 0,35×ATR(1m)
    dd ve ATR aynı birimde (mutlak fiyat) karşılaştırılır.
    """
    sc = r["score"]
    stall = r["stall"]
    atr = r.get("atr") or 0.0
    dd = r.get("dd_from_peak")
    fast_drop = bool(atr and dd is not None and dd >= 0.5 * atr)
    soft_drop = bool(atr and dd is not None and dd >= 0.35 * atr)
    if sc >= 3 and (stall or fast_drop):
        why = "duraklama" if stall else "tepeden hızlı geri çekilme"
        return "ÇIK", f"3+ sürücü bozuk + {why}"
    if sc >= 2 and (stall or soft_drop):
        why = "duraklama" if stall else "geri çekilme"
        return "KISMİ ÇIK (yarısını sat)", f"2 sürücü bozuk + {why}"
    if sc >= 2:
        return "TUT (tetikte kal)", "sürücüler bozuluyor ama yeni tepe geliyor"
    if sc <= 1 and not stall:
        return "TUT", "sürücüler sağlam, trend sürüyor"
    return "TUT (izlemeye al)", "karışık sinyal"


def verdict_calibrated(r: dict) -> tuple[str, str]:
    """Sembolün KENDİ kalibrasyonuna göre karar (app/data/exit_calibration.json).

    Ölçüm özeti (ACETRY 31 tepe, CHIPTRY 33, PUMPTRY 26 · +%4/−%2):
      ACETRY  : defter < −0,10      J +0,32
      CHIPTRY : CVD < −10k          J +0,30 · alıcı < 0,45 J +0,27 · whale J +0,21
      PUMPTRY : defter < 0          J +0,19
    Fiyat geri çekilmesi ana tetik; sürücüler **doğrulama** katmanı.
    """
    atr = r.get("atr") or 0.0
    dd = r.get("dd_from_peak")
    fast_drop = bool(atr and dd is not None and dd >= 0.5 * atr)
    soft_drop = bool(atr and dd is not None and dd >= 0.25 * atr)
    broken, need, names = cal_score(r, PROFILE)
    tag = ", ".join(names) if names else "sürücü sağlam"
    if fast_drop and broken >= need:
        return "ÇIK", f"0,5×ATR geri çekilme + {broken}/{need} sürücü bozuk ({tag})"
    if fast_drop:
        return "KISMİ ÇIK (yarısını sat)", "0,5×ATR geri çekilme (sürücü doğrulamadı)"
    if soft_drop and broken >= 1:
        return "KISMİ ÇIK (yarısını sat)", f"0,25×ATR geri çekilme + {tag}"
    if r.get("stall") and broken >= need:
        return "KISMİ ÇIK (yarısını sat)", f"duraklama + {tag}"
    return "TUT", "geri çekilme yok / sürücüler sağlam"


def verdict_calibrated_OLD(r: dict) -> tuple[str, str]:
    """ACETRY kalibrasyonuna göre karar (126/56/31 tepe, Youden J).

    ÖLÇÜM: yalnız **emir defteri dengesi < -0,10** tepeleri ayırt ediyor
    (+%4/−%2 tepelerde TPR 0,48 / FPR 0,16 · J +0,323). CVD, alıcı oranı ve
    büyük işlem J≈0 → karara SOKULMAZ (bilgi olarak gösterilir).

    Karar: fiyat geri çekilmesi ana tetik; defter bunu **doğrular**.
    """
    atr = r.get("atr") or 0.0
    dd = r.get("dd_from_peak")
    fast_drop = bool(atr and dd is not None and dd >= 0.5 * atr)
    soft_drop = bool(atr and dd is not None and dd >= 0.25 * atr)
    defter = r.get("depth_bad", False)
    if fast_drop and defter:
        return "ÇIK", "tepeden 0,5×ATR geri çekilme + defter satıcıda (kalibre)"
    if fast_drop:
        return "KISMİ ÇIK (yarısını sat)", "tepeden 0,5×ATR geri çekilme (defter desteklemiyor)"
    if soft_drop and defter:
        return "KISMİ ÇIK (yarısını sat)", "geri çekilme + defter satıcıda"
    if defter and r.get("stall"):
        return "KISMİ ÇIK (yarısını sat)", "defter satıcıda + duraklama"
    return "TUT", "geri çekilme yok / defter satıcıda değil"


C = {
    "TUT": "[92m", "TETIK": "[93m", "KISMI": "[93m", "CIK": "[91m",
    "BOLD": "[1m", "DIM": "[2m", "CYAN": "[96m", "RED": "[91m",
    "GREEN": "[92m", "YELLOW": "[93m", "R": "[0m",
}


def _enable_ansi() -> None:
    """Windows konsolunda ANSI renklerini açar (PowerShell 7 zaten destekler)."""
    if os.name == "nt":
        try:
            os.system("")
        except Exception:
            pass


def _tag(karar: str) -> str:
    if karar.startswith("ÇIK"):
        return "CIK"
    if karar.startswith("KISMİ"):
        return "KISMI"
    if karar.startswith("TUT (tetikte"):
        return "TETIK"
    return "TUT"


def _color(text: str, key: str) -> str:
    return f"{C.get(key, '')}{text}{C['R']}"


MODE = "calibrated"
PROFILE: dict = {}
PROFILE_PATH = Path(__file__).resolve().parents[1] / "app" / "data" / "exit_calibration.json"


def load_profile(symbol: str) -> dict:
    """Sembolün kalibre sürücü profili (yoksa `default`)."""
    try:
        data = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"drivers": [{"name": "depth_imbalance", "threshold": -0.10, "j": 0.32}]}
    return data.get(symbol) or data.get("default") or {}


def cal_score(r: dict, profile: dict) -> tuple[int, int, list[str]]:
    """Profildeki sürücülere göre bozuk sürücü sayısı ve gereken eşik."""
    d, f = r["depth"], r["flow"]
    vals = {"depth_imbalance": d.get("imb"), "cvd": f.get("cvd"),
            "buy_ratio": f.get("ratio"), "big_net": f.get("big_buy", 0) - f.get("big_sell", 0)}
    drivers = profile.get("drivers") or []
    broken, names = 0, []
    for dr in drivers:
        v = vals.get(dr["name"])
        if v is None:
            continue
        if float(v) < float(dr["threshold"]):
            broken += 1
            names.append(f"{dr['name']}<{dr['threshold']:g}")
    # Sürücü YOK ise (EULTRY/NILTRY ölçümü): karar yalnız fiyat tabanlı olsun.
    need = 0 if not drivers else max(1, (len(drivers) + 1) // 2)
    return broken, need, names


def _decide(r: dict) -> tuple[str, str]:
    return verdict_calibrated(r) if MODE == "calibrated" else verdict(r)


def _compact(r: dict, sym: str, show_pnl: bool) -> str:
    """Tek satırlık canlı özet (renkli)."""
    d, f, s = r["depth"], r["flow"], r["stall_d"]
    karar, gerekce = _decide(r)
    tag = _tag(karar)
    pnl_txt = ""
    if show_pnl and r["pnl"] is not None:
        col = "GREEN" if r["pnl"] > 0 else "RED"
        pnl_txt = " " + _color(f"{r['pnl']:+.2f}%", col)
    score_col = "RED" if r["score"] >= 3 else ("YELLOW" if r["score"] == 2 else "GREEN")
    parts = [
        _color(time.strftime("%H:%M:%S"), "DIM"),
        f"{r['price']:.4f}{pnl_txt}",
        f"skor {_color(str(r['score']) + '/4', score_col)}",
        ("defter " + _color(f"{d['imb']:+.2f}", "RED" if r.get("depth_bad") else "GREEN")),
        f"CVD {f['cvd']:+,.0f}",
        (f"oran {f['ratio']:.2f}" if f["ratio"] is not None else "oran -"),
        f"buyuk {f['big_buy']:,.0f}/{f['big_sell']:,.0f}",
        (_color("DURAKLAMA", "YELLOW") if s["stall"] else "trend"),
    ]
    return "  ".join(parts) + "  → " + _color(karar, tag) + _color(f" ({gerekce})", "DIM")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("--entry", type=float, default=None)
    ap.add_argument("--samples", type=int, default=0, help="0 = Ctrl+C'ye kadar sürekli")
    ap.add_argument("--gap", type=int, default=15, help="örnekler arası saniye")
    ap.add_argument("--full", action="store_true", help="her turda ayrıntılı blok")
    ap.add_argument("--mode", default="calibrated", choices=["calibrated", "legacy"],
                    help="calibrated: yalnız emir defteri (ACETRY ölçümü) · legacy: 4 sürücü skoru")
    ap.add_argument("--grace", type=int, default=3, help="ilk N turda geri çekilme kararı verilmez (ısınma)")
    ap.add_argument("--depth-threshold", type=float, default=-0.10,
                    help="defter dengesi eşiği (kalibre: -0.10)")
    args = ap.parse_args()
    global MODE, PROFILE
    MODE = args.mode
    PROFILE = load_profile(args.symbol.upper())
    _enable_ansi()
    sym = args.symbol.upper()
    hist: list[int] = []
    last_tag = None
    session_peak = None
    print(_color(f"{sym} canlı çıkış takibi — çıkış için Ctrl+C", "BOLD"), flush=True)
    i = 0
    while True:
        if args.samples and i >= args.samples:
            break
        i += 1
        try:
            r = evaluate(sym, args.entry, args.depth_threshold)
        except Exception as exc:
            print(_color(f"[{time.strftime('%H:%M:%S')}] veri hatası: {exc} — tekrar deniyorum", "RED"), flush=True)
            time.sleep(args.gap)
            continue
        # Oturum tepesi: monitör yeniden başlasa da son 15 dk tepesini tohumla
        # (aksi halde geri çekilme ölçümü sıfırdan başlıyordu).
        if session_peak is None:
            session_peak = max(r["price"], r["stall_d"].get("high_15m") or r["price"])
        elif r["price"] > session_peak:
            session_peak = r["price"]
        r["dd_from_peak"] = session_peak - r["price"]
        if i <= args.grace:
            r["dd_from_peak"] = 0.0  # ısınma: geçmiş tepe karar üretmesin
        if not args.full:
            line = _compact(r, sym, args.entry is not None)
            print(line, flush=True)
            tag = _tag(_decide(r)[0])
            if last_tag is not None and tag != last_tag:
                print(_color(f"  >>> KARAR DEĞİŞTİ: {last_tag} → {tag}", "BOLD"), flush=True)
            last_tag = tag
            hist.append(r["score"])
            time.sleep(args.gap)
            continue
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
        karar, gerekce = _decide(r)
        print("SÜRÜCÜ SKORU " + str(r["score"]) + "/4 → " + _color(karar, _tag(karar)) + _color(" — " + gerekce, "DIM"))
        if r["reasons"]:
            print("  bozulan: " + ", ".join(r["reasons"]))
        hist.append(r["score"])
        time.sleep(args.gap)
    if len(hist) > 1:
        print(f"\nskor seyri: {hist} ({'kötüleşiyor' if hist[-1] > hist[0] else 'iyileşiyor' if hist[-1] < hist[0] else 'sabit'})")


if __name__ == "__main__":
    main()
