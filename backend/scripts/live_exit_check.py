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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.env_num import env_num  # noqa: E402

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
    walls = sorted(
        [("ALIŞ", p, p * q) for p, q in bids[:40]] + [("SATIŞ", p, p * q) for p, q in asks[:40]], key=lambda x: -x[2]
    )[:5]
    return {
        "bid_n": bid_n,
        "ask_n": ask_n,
        "imb": imb,
        "mid": mid,
        "spread_pct": (asks[0][0] - bids[0][0]) / mid * 100,
        "walls": walls,
        "bid_top": bids[0][0],
        "ask_top": asks[0][0],
    }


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
    big_buy = sum(
        float(t["price"]) * float(t["qty"])
        for t in rows
        if not t["isBuyerMaker"] and float(t["price"]) * float(t["qty"]) >= big_thr
    )
    big_sell = sum(
        float(t["price"]) * float(t["qty"])
        for t in rows
        if t["isBuyerMaker"] and float(t["price"]) * float(t["qty"]) >= big_thr
    )
    return {
        "buy": buy,
        "sell": sell,
        "cvd": buy - sell,
        "ratio": buy / (buy + sell) if (buy + sell) else None,
        "big_buy": big_buy,
        "big_sell": big_sell,
        "n": len(rows),
        "big_thr": big_thr,
    }


def stall_state(symbol: str, bars: int = 20, vwap_bars: int = 60) -> dict:
    """1m mumlardan duraklama + ATR1m + 60 dk VWAP.

    2026-12-01 (canlı log kusuru): fonksiyon yalnız 20 mum çekiyordu ama
    etikette "vwap60" yazıyordu → ölçülen aslında **20 dakikalık** VWAP'tı ve
    gösterge sürekli işaret değiştiriyordu (log: +2.70 → +0.99 → −0.09).
    Ölçüm 60 dk VWAP ile yapıldığı için artık 60 mum çekilir; duraklama/ATR
    ise eski davranışı korumak için SON `bars` (20) mumla hesaplanır.
    """
    k = api("/api/v3/klines", symbol=symbol, interval="1m", limit=max(bars, vwap_bars))
    k_son = k[-bars:]
    highs = [float(x[2]) for x in k_son]
    lows = [float(x[3]) for x in k_son]
    closes = [float(x[4]) for x in k_son]
    vols = [float(x[7]) for x in k_son]
    trs = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(k_son))
    ]
    atr = statistics.mean(trs[-14:]) if len(trs) >= 14 else statistics.mean(trs or [0])
    # 2026-12-01 (ölçüm, 382 olay / 10 sembol): 60 dk VWAP'ın ALTINDA olmak
    # tepe riskini ayırt eden 2. en güçlü gösterge (Youden J +0.32, yarıya
    # bölmede +0.36/+0.28). CVD büyüklüğü ise J ~0.01 (işe yaramıyor).
    k_vwap = k[-vwap_bars:]
    qv = [float(x[7]) for x in k_vwap]
    qv_top = sum(qv) or 1.0
    vwap60 = sum(float(x[4]) * float(x[7]) for x in k_vwap) / qv_top
    son = closes[-1] if closes else 0.0
    vwap_dist = ((son - vwap60) / vwap60 * 100.0) if vwap60 else 0.0
    # (açılış_ms, tepe, dip) — girişten beri tepeyi ve turlar arası kaçan
    # iğneleri bulmak için (bkz. peak_since_entry / main).
    bars_hl = [(int(x[0]), float(x[2]), float(x[3])) for x in k]
    return {
        "high5": max(highs[-5:]),
        "high_prev": max(highs[:-5]) if len(highs) > 5 else max(highs),
        "vwap60": vwap60,
        "vwap_dist": vwap_dist,
        "bars": bars_hl,
        "stall": max(highs[-5:]) < max(highs[:-5]) if len(highs) > 5 else False,
        "vol_last5": statistics.mean(vols[-5:]),
        "vol_prev": statistics.mean(vols[:-5]) if len(vols) > 5 else statistics.mean(vols),
        "atr": atr,
        "high_15m": max(highs[-15:]) if len(highs) >= 15 else max(highs),
    }


def peak_since_entry(bars: list[tuple[int, float, float]], entry: float | None) -> float | None:
    """GİRİŞTEN BERİ görülen tepe (1m mumlardan), bulunamazsa None.

    Eski davranış: tepe körlemesine "son 15 dk'nın en yükseği" ile tohumlanıyordu.
    Geri çekilmede alım yapıldıysa bu tepe GİRİŞTEN ÖNCEKİ tepedir → pozisyon
    hiç görmediği bir tepeden "geri çekilmiş" sayılır ve erken ÇIK üretir.
    Burada sondan geriye yürünür; fiyatın giriş seviyesine SON dokunduğu muma
    kadarki en yüksek değer alınır (o mum = en geç giriş anı).
    """
    if not entry or not bars:
        return None
    peak: float | None = None
    onceki_taraf = 0
    for _ms, hi, lo in reversed(bars):
        taraf = 1 if lo > entry else (-1 if hi < entry else 0)
        if taraf and onceki_taraf and taraf != onceki_taraf:
            return peak  # mumlar arası boşlukla girişin öbür yanına geçmiş
        peak = hi if peak is None else max(peak, hi)
        if taraf == 0:
            return peak  # giriş fiyatı bu mumun içinde
        onceki_taraf = taraf
    return None  # pencere içinde girişe hiç dokunulmamış


def net_pnl_pct(bid: float, entry: float | None, fee_pct: float) -> float | None:
    """Şu an ALIŞ fiyatından (bid) satılırsa, iki bacak komisyon sonrası net %.

    Ekrandaki eski K/Z orta fiyattan (mid) ve komisyonsuzdu; geniş makaslı
    sembolde (WLFITRY: makas %0,27) gerçekte ele geçenden belirgin iyimserdi.
    """
    if not entry:
        return None
    f = fee_pct / 100.0
    return (bid * (1 - f) / (entry * (1 + f)) - 1) * 100


def breakeven_price(entry: float, fee_pct: float) -> float:
    """Komisyon dahil başabaş satış fiyatı."""
    f = fee_pct / 100.0
    return entry * (1 + f) / (1 - f)


def entry_guard(
    pnl_net: float | None, peak_net: float | None, stop_pct: float, be_after_pct: float
) -> tuple[str, str] | None:
    """GİRİŞE dayalı koruma — yalnız --stop / --be-after verilirse devreye girer.

    Tepeden geri çekilme kuralı giriş fiyatını hiç bilmez; bu iki kural onu
    tamamlar. Israr BEKLENMEZ (zarar kes gecikmemeli). Eşikler ÖLÇÜLMEDİ —
    kullanıcının kendi risk tercihidir, o yüzden varsayılan KAPALI.
    """
    if pnl_net is None:
        return None
    if stop_pct > 0 and pnl_net <= -stop_pct:
        return "ÇIK", f"ZARAR KES: net %{pnl_net:+.2f} ≤ -%{stop_pct:g}"
    if be_after_pct > 0 and peak_net is not None and peak_net >= be_after_pct and pnl_net <= 0:
        return "ÇIK", (f"BAŞABAŞ KİLİDİ: net tepe %{peak_net:+.2f} görüldü, şimdi %{pnl_net:+.2f}")
    return None


_CACHE: dict[str, tuple[float, dict]] = {}


def _cached(key: str, ttl: float, fn):
    """TTL önbellek: `ttl<=0` → her zaman taze. (yaş, değer, taze_mi) döner."""
    now = time.time()
    hit = _CACHE.get(key)
    if ttl > 0 and hit is not None and (now - hit[0]) < ttl:
        return hit[1], False
    val = fn()
    _CACHE[key] = (now, val)
    return val, True


def evaluate(
    symbol: str,
    entry: float | None,
    depth_thr: float = -0.10,
    *,
    depth: dict | None = None,
    flow: dict | None = None,
    stall_d: dict | None = None,
) -> dict:
    """Değerlendir. `depth/flow/stall_d` verilirse AĞA ÇIKILMAZ.

    2026-12-01 (kullanıcı: "kontrolü sıklaştır"): üç uç toplam ~1.3 sn sürüyor
    (defter 0.34 · akış 0.61 · mum 0.32). Türleri ayrı TTL ile önbelleğe alınca
    döngü ~0.35 sn'ye iner ve defter her turda TAZE kalır.
    """
    d = depth if depth is not None else depth_state(symbol)
    f = flow if flow is not None else flow_state(symbol)
    s = stall_d if stall_d is not None else stall_state(symbol)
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
    return {
        "price": price,
        "pnl": pnl,
        "score": score,
        "reasons": reasons,
        "depth_bad": depth_bad,
        "depth_thr": depth_thr,
        "stall": s["stall"],
        "vol_dry": vol_dry,
        "depth": d,
        "flow": f,
        "stall_d": s,
        "atr": s.get("atr") or 0.0,
        "dd_from_peak": None,
    }


def verdict_legacy(r: dict) -> tuple[str, str]:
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


def retreat_threshold_pct(r: dict) -> float:
    """Geri çekilme eşiği (%) = max(0,5×ATR1m, ölçülmüş taban)."""
    px = r.get("price") or 0.0
    atr_pct = ((r.get("atr") or 0.0) / px * 100) if px else 0.0
    return max(0.5 * atr_pct, MIN_RETREAT_PCT)


def exit_levels(peak: float, thr_pct: float) -> tuple[float, float]:
    """(sürücü onaylı ÇIK seviyesi, SERT ÇIK seviyesi) — fiyat olarak.

    Kural geri çekilmeyi ŞİMDİKİ fiyata böler: (tepe − p)/p ≥ eşik ⇒ p ≤ tepe/(1+eşik).
    Borsaya stop emri girmek isteyen için somut seviye.
    """
    sert = peak / (1 + HARD_RETREAT_PCT / 100) if HARD_RETREAT_PCT > 0 else 0.0
    return peak / (1 + thr_pct / 100), sert


def verdict_calibrated(r: dict) -> tuple[str, str]:
    """Yalnız **TUT / ÇIK** (KISMI kaldırıldı, kullanıcı kararı 2026-12-01).

    GÜRÜLTÜ KORUMASI — ölçüldü (NILTRY son 100 dk, 1m mum):
      eski "0,5×ATR anında" kuralı → **18 karar değişimi**
      taban %0,8 + 2 tur ısrar + yeni tepeye kadar kilit → **1 karar değişimi**
    Eşik = max(0,5×ATR1m, %1,2). 2026-12-01 ÖLÇÜMÜ (382 olay / 10 sembol):
      %0,8 → Youden J 0.000 (tepe yakalama %100, YANLIŞ ALARM %100)
      %1,2 → J +0.531 (yanlış alarm %28) · %1,4 → +0.561 (alarm %20)
    %1,2 seçildi: J'yi 0.53'e çıkarır, yakalamanın %81'ini korur.
    Sürücü onayı yoksa CIK verilmez (TUT kalır);
    eşiğin 1,5 katı aşılırsa **en az 1 sürücü** yeterli (güçlü düşüş).
    """
    dd = r.get("dd_from_peak")
    px = r.get("price") or 0.0
    broken, need, names = cal_score(r, PROFILE)
    detail = ", ".join(names) if names else "sürücü sağlam"
    dd_pct = (dd / px * 100) if (dd is not None and px) else 0.0
    thr_pct = retreat_threshold_pct(r)
    strong = dd_pct >= thr_pct * 1.5
    drivers = PROFILE.get("drivers") or []

    # SERT DÜŞÜŞ: sürücü onayı aranmaz. 2026-12-01 canlı: TRUMP 54,30 → 46,95
    # (-%12,68) iken kural "TUT (sürücü sağlam)" diyordu — çıkış hiç tetiklenmedi.
    if HARD_RETREAT_PCT > 0 and dd_pct >= HARD_RETREAT_PCT:
        return "ÇIK", (f"SERT geri çekilme %{dd_pct:.2f} ≥ %{HARD_RETREAT_PCT:.1f} (sürücü onayı beklenmez · {detail})")

    if not drivers:
        if dd_pct >= thr_pct:
            return "ÇIK", f"geri çekilme %{dd_pct:.2f} ≥ eşik %{thr_pct:.2f} (yalnız fiyat)"
        return "TUT", f"geri çekilme %{dd_pct:.2f} < eşik %{thr_pct:.2f}"
    if dd_pct >= thr_pct and broken >= need:
        return "ÇIK", f"geri çekilme %{dd_pct:.2f} + {broken}/{need} sürücü bozuk ({detail})"
    if strong and broken >= 1:
        return "ÇIK", f"güçlü geri çekilme %{dd_pct:.2f} + {detail}"
    if dd_pct < thr_pct:
        return "TUT", f"eşik altı (geri çekilme %{dd_pct:.2f} / eşik %{thr_pct:.2f})"
    return "TUT", f"geri çekilme var ama sürücü onayı yok ({detail})"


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
    "TUT": "[92m",
    "TETIK": "[93m",
    "KISMI": "[93m",
    "CIK": "[91m",
    "BOLD": "[1m",
    "DIM": "[2m",
    "CYAN": "[96m",
    "RED": "[91m",
    "GREEN": "[92m",
    "YELLOW": "[93m",
    "R": "[0m",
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
        return "CIK"
    if karar.startswith("TUT (tetikte"):
        return "TETIK"
    return "TUT"


def _color(text: str, key: str) -> str:
    return f"{C.get(key, '')}{text}{C['R']}"


MODE = "calibrated"

# SERT düşüş: bu seviyede sürücü onayı ARANMAZ (2026-12-01 canlı: TRUMP -%12,68
# iken 'TUT (sürücü sağlam)' diyordu).
MIN_RETREAT_PCT = 1.2  # taban geri çekilme (ölçülmüş: gürültü filtresi)
HARD_RETREAT_PCT = env_num("EXIT_SIGNAL_HARD_RETREAT_PCT", 5.0)
PERSIST_TURNS = 2  # kaç tur üst üste tetiklenirse karar verilir
# 2026-12-01 (kullanıcı: "kontrolü sıklaştır"): ısrar filtresi TUR sayıyordu.
# Ölçüm 15 sn'lik turla yapıldı → 2 tur = 30 sn. Tur aralığı 5 sn'ye inince
# 2 tur = 10 sn olur ve kural küçük dalgalanmada döner (gürültü filtresi
# bozulur). Artık ISRAR SÜRESİ de aranır: tetik en az PERSIST_SEC saniye
# sürmedikçe karar verilmez (varsayılan 30 sn = eski ölçümün karşılığı).
PERSIST_SEC = 30.0
# Israr ölçümü 15 sn'lik turla yapıldı (2 örnek). --turbo'da tur 2 sn → eski kod
# 30 sn boyunca ~13 turun TAMAMINDA tetik istiyor, tek bir turluk defter
# sıçraması sayacı sıfırlıyordu (ölçülenden çok daha katı; ÇIK gecikir).
# Artık tetik MISS_TOL_SEC'ten KISA süre kaybolursa ısrar sıfırlanmaz.
# 15 sn'lik turda tek kaçırma (15 sn > 6 sn) yine sıfırlar = ölçülen davranış.
MISS_TOL_SEC = 6.0
_LATCH: dict[str, float] = {}  # CIK kilitliyken OTURUM TEPESİ (kilit yeni tepede açılır)
_STREAK: dict[str, int] = {}  # ısrar penceresindeki tetik sayısı
_FIRST_CIK: dict[str, float] = {}  # ısrarın başladığı an (zaman tabanlı filtre)
_LAST_HIT: dict[str, float] = {}  # son tetiklenen turun zamanı
PROFILE: dict = {}
PROFILE_SOURCE = "default"
PROFILE_PATH = Path(__file__).resolve().parents[1] / "app" / "data" / "exit_calibration.json"


def load_profile(symbol: str) -> dict:
    """Sembolün kalibre sürücü profili (yoksa `default`)."""
    global PROFILE_SOURCE
    try:
        data = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception:
        PROFILE_SOURCE = "dosya okunamadı → yerleşik varsayılan"
        return {"drivers": [{"name": "depth_imbalance", "threshold": -0.10, "j": 0.32}]}
    PROFILE_SOURCE = "sembole özel" if data.get(symbol) else "default (bu sembol KALİBRE EDİLMEMİŞ)"
    return data.get(symbol) or data.get("default") or {}


def _alarm() -> None:
    """Sesli uyarı (--alarm). Windows: winsound; diğer: terminal zili."""
    try:
        import winsound

        for _ in range(3):
            winsound.Beep(1400, 250)
    except Exception:
        print("\a", end="", flush=True)


def cal_score(r: dict, profile: dict) -> tuple[int, int, list[str]]:
    """Profildeki sürücülere göre bozuk sürücü sayısı ve gereken eşik."""
    d, f = r["depth"], r["flow"]
    vals = {
        "depth_imbalance": d.get("imb"),
        "cvd": f.get("cvd"),
        "buy_ratio": f.get("ratio"),
        "big_net": f.get("big_buy", 0) - f.get("big_sell", 0),
    }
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
    forced = r.get("_force")
    if forced:
        return forced
    return verdict_calibrated(r) if MODE == "calibrated" else verdict_legacy(r)


def _compact(r: dict, sym: str, show_pnl: bool) -> str:
    """Tek satırlık canlı özet (renkli)."""
    d, f, s = r["depth"], r["flow"], r["stall_d"]
    karar, gerekce = _decide(r)
    tag = _tag(karar)
    pnl_txt = ""
    if show_pnl and r["pnl"] is not None:
        # Renk NET'e göre: brüt artıda görünüp komisyon+makas sonrası ekside olunabilir.
        net = r.get("pnl_net")
        col = "GREEN" if (net if net is not None else r["pnl"]) > 0 else "RED"
        pnl_txt = " " + _color(f"{r['pnl']:+.2f}%", col)
        if net is not None:
            pnl_txt += _color(f" net {net:+.2f}%", col)
    if MODE == "calibrated":
        # Kalibre kararda 4'lük skor KULLANILMAZ; kırmızı "3/4" yanında TUT
        # görmek yanıltıyordu. Kararda sayılan sürücüler gösterilir.
        broken, need, _ = cal_score(r, PROFILE)
        skor_txt = "sürücü " + _color(f"{broken}/{need}", "RED" if need and broken >= need else "GREEN")
    else:
        score_col = "RED" if r["score"] >= 3 else ("YELLOW" if r["score"] == 2 else "GREEN")
        skor_txt = f"skor {_color(str(r['score']) + '/4', score_col)}"
    tepe_txt = ""
    peak = r.get("peak")
    if peak and r["price"]:
        thr = retreat_threshold_pct(r)
        dd_pct = (r.get("dd_from_peak") or 0.0) / r["price"] * 100
        lvl, sert = exit_levels(peak, thr)
        col = "RED" if dd_pct >= thr else ("YELLOW" if dd_pct >= 0.6 * thr else "GREEN")
        tepe_txt = f"tepe {peak:.4f} " + _color(f"↓%{dd_pct:.2f}/{thr:.2f}", col) + f" ÇIK≤{lvl:.4f} sert≤{sert:.4f}"
    parts = [
        _color(time.strftime("%H:%M:%S"), "DIM"),
        f"{r['price']:.4f}{pnl_txt}",
        tepe_txt,
        skor_txt,
        ("defter " + _color(f"{d['imb']:+.2f}", "RED" if r.get("depth_bad") else "GREEN")),
        f"CVD {f['cvd']:+,.0f}",
        (f"oran {f['ratio']:.2f}" if f["ratio"] is not None else "oran -"),
        f"buyuk {f['big_buy']:,.0f}/{f['big_sell']:,.0f}",
        (_color("DURAKLAMA", "YELLOW") if s["stall"] else "trend"),
        # VWAP60 mesafesi: negatif = fiyat 60 dk ortalamasının ALTINDA (yapı bozuk)
        ("vwap60 " + _color(f"{s.get('vwap_dist', 0.0):+.2f}%", "RED" if s.get("vwap_dist", 0.0) < -0.96 else "GREEN")),
    ]
    return "  ".join(p for p in parts if p) + "  → " + _color(karar, tag) + _color(f" ({gerekce})", "DIM")


def _compact_short(r: dict, show_pnl: bool) -> str:
    """SADE canlı satır (~95 sütun, tek satıra sığar). Ayrıntı için --wide.

    Kullanıcı (2026-12-02): "karışık görünüyor" — eski satır ~230 sütundu,
    terminalde ikiye bölünüyordu ve kararda KULLANILMAYAN alanlarla doluydu
    (CVD, oran, büyük işlem, süreler). Burada yalnız kararı belirleyenler var:
      saat · fiyat · net K/Z · tepe ve geri çekilme/eşik · sürücü · KARAR · sıradaki seviye
    """
    d = r["depth"]
    karar, gerekce = _decide(r)
    tag = _tag(karar)
    px = r["price"]
    kz = ""
    if show_pnl:
        net = r.get("pnl_net")
        v = net if net is not None else r.get("pnl")
        if v is not None:
            kz = _color(f"{'net ' if net is not None else ''}{v:+.2f}%".ljust(11), "GREEN" if v > 0 else "RED")
    peak = r.get("peak") or px
    thr = retreat_threshold_pct(r)
    dd_pct = ((r.get("dd_from_peak") or 0.0) / px * 100) if px else 0.0
    lvl, sert = exit_levels(peak, thr)
    dd_col = "RED" if dd_pct >= thr else ("YELLOW" if dd_pct >= 0.6 * thr else "GREEN")
    broken, need, _ = cal_score(r, PROFILE)
    bozuk = bool(need and broken >= need)
    # Sıradaki seviye: eşik altındaysak eşik fiyatı; eşik aşıldı ama sürücü
    # onaylamıyorsa beklenen şey SERT seviye (eski satır ikisini de hep basıyordu,
    # fiyat "ÇIK≤" seviyesinin altındayken TUT görmek kafa karıştırıyordu).
    if r.get("_force"):
        not_txt = gerekce
    elif tag == "CIK":
        not_txt = gerekce
    elif dd_pct < thr:
        not_txt = f"eşik fiyatı {lvl:.4f}"
    else:
        not_txt = f"defter onaylamıyor · sert çıkış {sert:.4f}"
    parts = [
        _color(time.strftime("%H:%M:%S"), "DIM"),
        f"{px:.4f}",
        kz,
        f"tepe {peak:.4f} " + _color(f"↓{dd_pct:.2f}/{thr:.2f}%", dd_col),
        "defter " + _color(f"{d['imb']:+.2f}", "RED" if bozuk else "GREEN"),
        _color(("ÇIK" if tag == "CIK" else "TUT").ljust(3), tag),
        _color(not_txt, "DIM"),
    ]
    return "  ".join(p for p in parts if p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("--entry", type=float, default=None)
    ap.add_argument("--samples", type=int, default=0, help="0 = Ctrl+C'ye kadar sürekli")
    ap.add_argument("--gap", type=float, default=5.0, help="örnekler arası bekleme (sn, ondalık olabilir)")
    ap.add_argument(
        "--flow-refresh", type=float, default=10.0, help="akış (CVD/alıcı oranı) kaç saniyede bir yenilensin"
    )
    ap.add_argument("--stall-refresh", type=float, default=15.0, help="1m mum/duraklama kaç saniyede bir yenilensin")
    ap.add_argument("--turbo", action="store_true", help="en sık: gap 2 sn, defter her tur, akış 20 sn, mum 30 sn")
    ap.add_argument("--full", action="store_true", help="her turda ayrıntılı blok")
    ap.add_argument(
        "--mode",
        default="calibrated",
        choices=["calibrated", "legacy"],
        help="calibrated: yalnız emir defteri (ACETRY ölçümü) · legacy: 4 sürücü skoru",
    )
    ap.add_argument("--grace", type=int, default=1, help="ilk N turda karar verilmez (oturum tepesi tohumlanır)")
    ap.add_argument("--depth-threshold", type=float, default=-0.10, help="defter dengesi eşiği (kalibre: -0.10)")
    ap.add_argument(
        "--persist-sec",
        type=float,
        default=None,
        help="ısrar için gereken ASGARİ süre (sn). Tur aralığı küçültülünce "
        "gürültü filtresi bozulmasın diye tur değil SÜRE aranır.",
    )
    ap.add_argument(
        "--fee-pct",
        type=float,
        default=0.1125,
        help="bacak başı komisyon %% (net K/Z ve başabaş için; varsayılan = paper_ledger efektif oranı)",
    )
    ap.add_argument(
        "--stop",
        type=float,
        default=0.0,
        help="ZARAR KES: net K/Z -%%N'e inerse hemen ÇIK (0 = kapalı; --entry gerekir)",
    )
    ap.add_argument(
        "--be-after",
        type=float,
        default=0.0,
        help="BAŞABAŞ KİLİDİ: net K/Z bir kez +%%N'i gördükten sonra "
        "sıfırın altına inerse ÇIK (0 = kapalı; --entry gerekir)",
    )
    ap.add_argument("--alarm", action="store_true", help="karar ÇIK'a dönünce sesli uyarı")
    ap.add_argument("--wide", action="store_true", help="eski geniş satır (CVD, oran, büyük işlem, vwap60, süreler)")
    args = ap.parse_args()
    if (args.stop or args.be_after) and args.entry is None:
        ap.error("--stop / --be-after için --entry gerekli")
    if args.turbo:
        args.gap = min(args.gap, 2.0)
        args.flow_refresh = max(args.flow_refresh, 20.0)
        args.stall_refresh = max(args.stall_refresh, 30.0)
    global MODE, PROFILE, PERSIST_SEC
    # Boş/geçersiz değerde varsayılana döner (bkz. app/env_num.py).
    PERSIST_SEC = env_num("EXIT_SIGNAL_PERSIST_SEC", 30.0)
    if args.persist_sec is not None and args.persist_sec >= 0:
        PERSIST_SEC = float(args.persist_sec)
    MODE = args.mode
    PROFILE = load_profile(args.symbol.upper())
    _enable_ansi()
    sym = args.symbol.upper()
    hist: list[int] = []
    last_tag = None
    session_peak = None
    print(_color(f"{sym} canlı çıkış takibi — çıkış için Ctrl+C", "BOLD"), flush=True)
    if MODE == "calibrated":
        suruculer = (
            ", ".join(f"{d['name']}<{d['threshold']:g}" for d in (PROFILE.get("drivers") or [])) or "yok (yalnız fiyat)"
        )
        print(
            _color(
                f"  profil: {PROFILE_SOURCE} · sürücüler: {suruculer} · eşik "
                f"max(0,5×ATR, %{MIN_RETREAT_PCT:g}) · sert %{HARD_RETREAT_PCT:g} · "
                f"ısrar {PERSIST_SEC:.0f} sn",
                "DIM",
            ),
            flush=True,
        )
    if args.entry:
        ek = "".join(
            [
                f" · zarar kes -%{args.stop:g}" if args.stop else "",
                f" · başabaş kilidi +%{args.be_after:g} sonrası" if args.be_after else "",
            ]
        )
        print(
            _color(
                f"  giriş {args.entry:g} · komisyon dahil başabaş {breakeven_price(args.entry, args.fee_pct):.4f}{ek}",
                "DIM",
            ),
            flush=True,
        )
    start_ms = time.time() * 1000
    peak_net = None
    i = 0
    while True:
        if args.samples and i >= args.samples:
            break
        i += 1
        t0 = time.time()
        try:
            # Defter HER turda taze (0.34 sn); akış/mum TTL ile seyrek.
            dep = depth_state(sym)
            flw, _flw_yeni = _cached(f"{sym}:flow", args.flow_refresh, lambda: flow_state(sym))
            stl, _stl_yeni = _cached(f"{sym}:stall", args.stall_refresh, lambda: stall_state(sym))
            r = evaluate(sym, args.entry, args.depth_threshold, depth=dep, flow=flw, stall_d=stl)
        except Exception as exc:
            print(_color(f"[{time.strftime('%H:%M:%S')}] veri hatası: {exc} — tekrar deniyorum", "RED"), flush=True)
            time.sleep(args.gap)
            continue
        # Oturum tepesi: monitör yeniden başlasa da son 15 dk tepesini tohumla
        # (aksi halde geri çekilme ölçümü sıfırdan başlıyordu).
        bars = r["stall_d"].get("bars") or []
        if session_peak is None:
            # --entry varsa GİRİŞTEN BERİ tepe; bulunamazsa eski davranış (15 dk).
            tohum = peak_since_entry(bars, args.entry)
            kaynak = "girişten beri" if tohum else "son 15 dk"
            if tohum is None:
                tohum = r["stall_d"].get("high_15m") or r["price"]
            session_peak = max(r["price"], tohum)
            print(_color(f"  tepe tohumu ({kaynak}): {session_peak:.4f}", "DIM"), flush=True)
        elif r["price"] > session_peak:
            session_peak = r["price"]
        if _stl_yeni:
            # Turlar arasında kaçan iğneler: izleme başladıktan SONRA açılan
            # mumların tepesi de sayılır (orta fiyat örneklemesi bunları kaçırır).
            yeni_tepe = max((hi for ms, hi, _lo in bars if ms >= start_ms), default=0.0)
            session_peak = max(session_peak, yeni_tepe)
        r["peak"] = session_peak
        r["dd_from_peak"] = max(0.0, session_peak - r["price"])
        r["pnl_net"] = net_pnl_pct(dep["bid_top"], args.entry, args.fee_pct)
        if r["pnl_net"] is not None:
            tepe_net = net_pnl_pct(session_peak, args.entry, args.fee_pct)
            peak_net = tepe_net if peak_net is None else max(peak_net, tepe_net)
        if i <= args.grace:
            r["dd_from_peak"] = 0.0  # ısınma: geçmiş tepe karar üretmesin
        if not args.full:
            koruma = entry_guard(r["pnl_net"], peak_net, args.stop, args.be_after)
            # ısrar + kilit: gürültüde ÇIK/TUT zıplamasını engeller
            if koruma and sym not in _LATCH:
                # Girişe dayalı koruma: ısrar beklenmez, doğrudan kilitlenir.
                _LATCH[sym] = session_peak
                r["_force"] = koruma
            elif sym in _LATCH:
                if r["price"] > _LATCH[sym]:
                    _LATCH.pop(sym, None)
                    _STREAK[sym] = 0
                    _FIRST_CIK.pop(sym, None)
                    _LAST_HIT.pop(sym, None)
                    r["_force"] = ("TUT", "yeni tepe geldi, kilit açıldı")
                else:
                    r["_force"] = ("ÇIK", f"kilitli (tepe {_LATCH[sym]:.4f} aşılmadı)")
            else:
                karar0, _ = _decide(r)
                simdi = time.time()
                if karar0.startswith("ÇIK"):
                    _STREAK[sym] = _STREAK.get(sym, 0) + 1
                    _FIRST_CIK.setdefault(sym, simdi)
                    _LAST_HIT[sym] = simdi
                    sure = simdi - _FIRST_CIK[sym]
                    if _STREAK[sym] >= PERSIST_TURNS and sure >= PERSIST_SEC:
                        # KUSUR DÜZELTMESİ: eskiden kilit ÇIK ANINDAKİ fiyata
                        # kuruluyordu → fiyat tek kademe yukarı oynayınca "yeni
                        # tepe geldi" diye TUT'a dönüyor, 30 sn sonra yine ÇIK
                        # oluyordu (zıplama). Kilit artık gerçek oturum tepesine.
                        _LATCH[sym] = session_peak
                    else:
                        r["_force"] = (
                            "TUT",
                            f"ısrar bekleniyor "
                            f"({min(_STREAK[sym], PERSIST_TURNS)}/"
                            f"{PERSIST_TURNS} tur · "
                            f"{sure:.0f}/{PERSIST_SEC:.0f} sn)",
                        )
                elif sym in _FIRST_CIK and simdi - _LAST_HIT.get(sym, 0.0) <= MISS_TOL_SEC:
                    # Tek turluk sıçrama: ısrar penceresi korunur (bkz. MISS_TOL_SEC).
                    sure = simdi - _FIRST_CIK[sym]
                    r["_force"] = ("TUT", f"ısrar sürüyor, tetik bu tur yok ({sure:.0f}/{PERSIST_SEC:.0f} sn)")
                else:
                    _STREAK[sym] = 0
                    _FIRST_CIK.pop(sym, None)
                    _LAST_HIT.pop(sym, None)
            sade = MODE == "calibrated" and not args.wide
            line = _compact_short(r, args.entry is not None) if sade else _compact(r, sym, args.entry is not None)
            gecen = time.time() - t0
            yas = ""
            if sade:
                print(line, flush=True)
                tag = _tag(_decide(r)[0])
                if last_tag is not None and tag != last_tag:
                    print(_color(f"  >>> KARAR DEĞİŞTİ: {last_tag} → {tag}", "BOLD"), flush=True)
                if tag == "CIK" and last_tag != "CIK" and args.alarm:
                    _alarm()
                last_tag = tag
                hist.append(r["score"])
                time.sleep(args.gap)
                continue
            hit = _CACHE.get(f"{sym}:flow")
            if hit:
                yas = f" · akış {time.time() - hit[0]:.0f}sn"
            print(f"{line} · {gecen:.2f}sn{yas}", flush=True)
            tag = _tag(_decide(r)[0])
            if last_tag is not None and tag != last_tag:
                print(_color(f"  >>> KARAR DEĞİŞTİ: {last_tag} → {tag}", "BOLD"), flush=True)
            if tag == "CIK" and last_tag != "CIK" and args.alarm:
                _alarm()
            last_tag = tag
            hist.append(r["score"])
            time.sleep(args.gap)
            continue
        d, f, s = r["depth"], r["flow"], r["stall_d"]
        print(
            f"\n=== {sym} örnek {i}/{args.samples or '∞'} · fiyat {r['price']:.4f}"
            + (f" · girişe göre {r['pnl']:+.2f}%" if r["pnl"] is not None else "")
        )
        print(
            f"EMİR DEFTERİ  %1 bant: alış {d['bid_n']:,.0f}₺ / satış {d['ask_n']:,.0f}₺"
            f" → denge {d['imb']:+.2f} · spread %{d['spread_pct']:.3f}"
        )
        print("  duvarlar: " + " | ".join(f"{w[0]} {w[1]:.4f} = {w[2]:,.0f}₺" for w in d["walls"][:4]))
        print(
            f"AKIŞ (son 10dk, {f['n']} işlem)  alıcı {f['buy']:,.0f}₺ / satıcı {f['sell']:,.0f}₺"
            f" → CVD {f['cvd']:+,.0f}₺ · oran {f['ratio']:.2f}"
        )
        print(f"BÜYÜK İŞLEM  eşik {f['big_thr']:,.0f}₺ → alış {f['big_buy']:,.0f}₺ / satış {f['big_sell']:,.0f}₺")
        print(
            f"1m MUM  son5 tepe {s['high5']:.4f} vs önceki {s['high_prev']:.4f}"
            f" → duraklama={'EVET' if s['stall'] else 'hayır'} · hacim son5/önceki "
            f"{s['vol_last5'] / s['vol_prev']:.2f}x"
            if s["vol_prev"]
            else ""
        )
        karar, gerekce = _decide(r)
        print("SÜRÜCÜ SKORU " + str(r["score"]) + "/4 → " + _color(karar, _tag(karar)) + _color(" — " + gerekce, "DIM"))
        if r["reasons"]:
            print("  bozulan: " + ", ".join(r["reasons"]))
        hist.append(r["score"])
        time.sleep(args.gap)
    if len(hist) > 1:
        print(
            f"\nskor seyri: {hist} ({'kötüleşiyor' if hist[-1] > hist[0] else 'iyileşiyor' if hist[-1] < hist[0] else 'sabit'})"
        )


if __name__ == "__main__":
    main()
