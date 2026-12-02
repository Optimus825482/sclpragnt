#!/usr/bin/env python3
"""vanatry-watch — VANATRY rüzgârı tersine dönerse Erkan'a haber verir.

Neden bu kurallar: çıkış sinyali üzerine yaptığımız ölçümler (backend/reports/
two_stage_exit.md, maker_fill.md, entry_edge.md) şunu gösterdi — fiyatın zirveden
%X geri çekilmesi tek başına yön bilgisi taşımıyor (tetik sonrası dönüş ~%50).
Ölçümde işe yarayan sıra şu:

  1) ERKEN UYARI: tepe denemesi başarısız (yeni zirve görülüp zirvenin altına
     kapanış) VE alım gücü zayıflamış (birim alımın ilerletme gücü, son 60 mumun
     en yüksek gücünün %50'sinin altına düşmüş) AMA alıcılar hâlâ alıyor
     (alım hacmi zirvenin ≥%60'ı). -> satıcılar talebi karşılıyor olabilir.
  2) TERS DÖNÜŞ: fiyat son yükselen dibin (nedensel zigzag) altında kapanış VE
     satış baskısı hakim (15 dk satıcı-başlatmalı oran ≥ %55) VE zirveden geri
     çekilme ≥ 1 ATR(5m) ve ≥ %1,2. -> kalan pozisyon için çıkış gerekçesi.
  3) İPTAL: fiyat uyarı zirvesinin üstünde tutunursa uyarı kalkar ve haber verilir.

Veri: Binance TR kamu API'si (api.binance.me), 1m mumlar + taker akışı.
Bildirim: yerel COSMO push ucu (127.0.0.1:7681/api/push/send).

Kullanım:
  vanatry-watch.py --symbol VANATRY --once        # tek tur, ekrana yaz
  vanatry-watch.py --symbol VANATRY --loop 30     # 30 sn'de bir
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import time
import urllib.request
from pathlib import Path

BASE = "https://api.binance.me/api/v3"
PUSH = os.environ.get("COSMO_PUSH", "http://127.0.0.1:7681/api/push/send")
DURUM_YOL = Path(os.environ.get("WATCH_STATE", "/var/lib/vanatry-watch/state.json"))

# Eşikler — hepsi env ile değiştirilebilir (ölçüm raporlarındaki değerler)
GUC_ORAN = float(os.environ.get("WATCH_GUC_ORAN", "0.50"))
ALIM_MIN = float(os.environ.get("WATCH_ALIM_MIN", "0.60"))
SATIS_ORAN = float(os.environ.get("WATCH_SATIS_ORAN", "0.55"))
MIN_GERI_ATR = float(os.environ.get("WATCH_MIN_GERI_ATR", "1.0"))
MIN_GERI_PCT = float(os.environ.get("WATCH_MIN_GERI_PCT", "1.2"))
UYARI_TEKRAR_SN = int(os.environ.get("WATCH_UYARI_TEKRAR_SN", "1800"))
DONUS_TEKRAR_SN = int(os.environ.get("WATCH_DONUS_TEKRAR_SN", "3600"))


def api(path: str, **q):
    url = f"{BASE}{path}?" + "&".join(f"{k}={v}" for k, v in q.items())
    for i in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                return json.load(r)
        except Exception:
            if i == 2:
                raise
            time.sleep(1.0 * (i + 1))
    return []


def mumlar(sym: str, limit: int = 500) -> list[dict]:
    ham = api("/klines", symbol=sym, interval="1m", limit=limit)
    return [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]),
             "c": float(k[4]), "qv": float(k[7]), "tb": float(k[10])} for k in ham]


def atr(rows: list[dict], bar: int = 5, per: int = 14) -> float:
    """5 dakikalık mumlardan ATR (1m gürültüsünden kaçınmak için)."""
    trs: list[float] = []
    for i in range(len(rows) - 1, 0, -bar):
        blok = rows[max(0, i - bar + 1):i + 1]
        if len(blok) < 2:
            break
        h = max(r["h"] for r in blok)
        l = min(r["l"] for r in blok)
        onceki_c = rows[max(0, i - bar)]["c"]
        trs.append(max(h - l, abs(h - onceki_c), abs(l - onceki_c)))
        if len(trs) >= per:
            break
    return statistics.fmean(trs) if trs else 0.0


def zigzag_dip(rows: list[dict], esik: float) -> float | None:
    """Son ONAYLI yükselen dip (nedensel: yalnız geçmiş veri)."""
    yon, tepe, dip = 1, rows[0]["h"], rows[0]["l"]
    son_dip: float | None = None
    for r in rows[1:]:
        if yon == 1:
            if r["h"] > tepe:
                tepe = r["h"]
            if r["c"] < tepe - esik:
                yon, dip = -1, r["l"]
        else:
            if r["l"] < dip:
                dip = r["l"]
            if r["c"] > dip + esik:
                son_dip = dip
                yon, tepe = 1, r["h"]
    return son_dip


def olcum(rows: list[dict], sym: str, durum: dict) -> dict:
    c = rows[-1]["c"]
    w5, w15, w60 = rows[-5:], rows[-15:], rows[-61:]

    def taker_oran(grup: list[dict]) -> float:
        qv = sum(r["qv"] for r in grup)
        tb = sum(r["tb"] for r in grup)
        return tb / qv if qv > 0 else 0.5

    tb5 = sum(r["tb"] for r in w5)
    ilerleme5 = (w5[-1]["c"] / w5[0]["o"] - 1) * 100 if w5[0]["o"] else 0.0
    guc = (ilerleme5 / tb5 * 1000.0) if tb5 > 0 else 0.0

    # pencere serisi (son 60 mum) — güç ve alım hacminin zirvesi
    guc_seri, alim_seri = [], []
    for i in range(len(w60) - 5 + 1):
        blok = w60[i:i + 5]
        tb = sum(r["tb"] for r in blok)
        il = (blok[-1]["c"] / blok[0]["o"] - 1) * 100 if blok[0]["o"] else 0.0
        alim_seri.append(tb)
        guc_seri.append(il / tb * 1000.0 if tb > 0 else 0.0)
    guc_zirve = max(guc_seri) if guc_seri else 0.0
    alim_zirve = max(alim_seri) if alim_seri else 0.0

    a = atr(rows)
    vwap60 = 0.0
    hacim60 = 0.0
    for r in w60:
        vwap60 += (r["h"] + r["l"] + r["c"]) / 3 * r["qv"]
        hacim60 += r["qv"]
    vwap = vwap60 / hacim60 if hacim60 else c

    zirve = max(durum.get("zirve", 0.0), max(r["h"] for r in rows[-120:]))
    durum["zirve"] = zirve
    geri_pct = (1 - c / zirve) * 100 if zirve > 0 else 0.0

    # tepe denemesi: son 3 mumda yeni zirve görülüp zirvenin altına kapanış?
    onceki_zirve = max(r["h"] for r in rows[-30:-1])
    deneme_basarisiz = any(r["h"] > onceki_zirve and r["c"] < onceki_zirve
                           for r in rows[-3:])
    dip = zigzag_dip(rows[-240:], max(a, c * 0.0005))
    return {
        "symbol": sym, "fiyat": c, "vwap60": vwap, "atr5": a,
        "taker5": taker_oran(w5), "taker15": taker_oran(w15),
        "satis_oran15": 1 - taker_oran(w15),
        "guc": guc, "guc_zirve": guc_zirve, "alim5": tb5, "alim_zirve": alim_zirve,
        "ilerleme5": ilerleme5, "zirve": zirve, "geri_pct": geri_pct,
        "geri_atr": (geri_pct / 100 * c / a) if a > 0 else 0.0,
        "son_dip": dip, "vwap_ustunde": c > vwap, "deneme_basarisiz": deneme_basarisiz,
        "zaman": int(time.time()),
    }


def karar(o: dict) -> tuple[str, str]:
    """Durum makinesi — rüzgârın YÖNÜ ve dönüş anı.

    YUKARI : fiyat VWAP60 üstünde, son yükselen dip kırılmamış, geri çekilme <1,5 ATR
    ERKEN_UYARI : hâlâ yukarı ama zayıflıyor (başarısız tepe denemesi + alım gücü
                  düşüşü + alıcılar hâlâ alıyor) veya dip kırıldı + satış hakim
    TERS_DONUS : fiyat VWAP60 altında VE (dip kırıldı VEYA zirveden ≥1 ATR geri
                  çekilme) VE en az bir teyit (satış hakim veya ≥2 ATR)
    NOTR : belirsiz
    Not: bildirim yalnız DURUM DEĞİŞİMİNDE gider (tur() içinde).
    """
    guc_zayif = o["guc_zirve"] > 0 and o["guc"] < GUC_ORAN * o["guc_zirve"]
    alim_var = o["alim_zirve"] > 0 and o["alim5"] >= ALIM_MIN * o["alim_zirve"]
    guclu_geri = o["geri_atr"] >= 2.0 or o["geri_pct"] >= MIN_GERI_PCT
    dip_kirik = o["son_dip"] is not None and o["fiyat"] < o["son_dip"]
    satis_hakim = o["satis_oran15"] >= SATIS_ORAN
    olcum = (f"fiyat {o['fiyat']:.6g} · zirveden −%{o['geri_pct']:.2f} "
             f"({o['geri_atr']:.1f} ATR) · satış %{o['satis_oran15'] * 100:.0f} · "
             f"VWAP60 {'üstünde' if o['vwap_ustunde'] else 'altında'} · "
             f"alım gücü zirvenin %{100 * max(o['guc'], 0.0) / o['guc_zirve'] if o['guc_zirve'] else 0:.0f}'inde")

    asagi = (not o["vwap_ustunde"]) and (dip_kirik or o["geri_atr"] >= MIN_GERI_ATR)
    if asagi and (satis_hakim or guclu_geri):
        return "TERS_DONUS", olcum
    if (o["deneme_basarisiz"] and guc_zayif and alim_var) or (dip_kirik and satis_hakim):
        return "ERKEN_UYARI", olcum
    if asagi:
        return "ZAYIF_ASAGI", olcum
    if o["vwap_ustunde"] and o["taker15"] >= 0.5:
        return "YUKARI", olcum
    return "NOTR", olcum


def bildir(baslik: str, govde: str) -> None:
    """Bildirim: önce konteyner içindeki cosmo-notify (loopback), sonra HTTP.

    Neden: host'tan 127.0.0.1:7681'e gelen istek docker port yönlendirmesi
    yüzünden loopback sayılmıyor (401). Konteyner içinden çalıştırmak doğru yol.
    """
    mod = os.environ.get("WATCH_NOTIFY", "auto")
    if mod in ("auto", "docker") and shutil.which("docker"):
        try:
            r = subprocess.run(
                ["docker", "exec", "freepi-assistant", "node",
                 "/app/scripts/cosmo-notify", baslik, govde],
                capture_output=True, text=True, timeout=40)
            if r.returncode == 0:
                print("push: docker/cosmo-notify ok", flush=True)
                return
            print("push docker hata:", (r.stderr or r.stdout)[:200], flush=True)
        except Exception as e:
            print("push docker istisna:", e, flush=True)
        if mod == "docker":
            return
    veri = json.dumps({"title": baslik, "body": govde}).encode()
    istek = urllib.request.Request(PUSH, data=veri,
                                   headers={"content-type": "application/json"})
    with urllib.request.urlopen(istek, timeout=15) as r:
        print("push:", r.status, flush=True)


def durum_oku() -> dict:
    try:
        return json.loads(DURUM_YOL.read_text())
    except Exception:
        return {}


def durum_yaz(d: dict) -> None:
    DURUM_YOL.parent.mkdir(parents=True, exist_ok=True)
    gecici = DURUM_YOL.with_suffix(".tmp")
    gecici.write_text(json.dumps(d, indent=1))
    gecici.replace(DURUM_YOL)


def tur(sym: str, sessiz: bool = False) -> dict:
    d = durum_oku()
    s = d.get(sym, {})
    rows = mumlar(sym)
    if len(rows) < 130:
        print(f"{sym}: yetersiz veri ({len(rows)} mum)", flush=True)
        return {}
    o = olcum(rows, sym, s)
    durum, gerekce = karar(o)
    simdi = int(time.time())
    onceki = s.get("durum", "NOTR")
    mesaj = gerekce
    yolla = False
    if durum in ("TERS_DONUS", "ERKEN_UYARI") and durum != onceki:
        bekleme = DONUS_TEKRAR_SN if durum == "TERS_DONUS" else UYARI_TEKRAR_SN
        if simdi - int(s.get(f"son_{durum}", 0)) >= bekleme:
            yolla = True
            s[f"son_{durum}"] = simdi
    elif durum in ("YUKARI",) and onceki in ("TERS_DONUS", "ERKEN_UYARI", "ZAYIF_ASAGI"):
        yolla = True
        mesaj = (f"uyarı iptal: rüzgâr tekrar yukarı. fiyat {o['fiyat']:.6g} · "
                 f"zirveden −%{o['geri_pct']:.2f} · alıcı %{o['taker15'] * 100:.0f}")
    s["durum"] = durum
    s["son_olcum"] = o
    d[sym] = s
    durum_yaz(d)
    ilk = "durum" not in s
    if ilk and not sessiz:
        bildir(f"{sym}: izleme başladı",
               f"durum {durum} · fiyat {o['fiyat']:.6g} · zirveden −%{o['geri_pct']:.2f} "
               f"({o['geri_atr']:.1f} ATR) · satış %{o['satis_oran15'] * 100:.0f} · "
               f"VWAP60 {'üstünde' if o['vwap_ustunde'] else 'altında'}")
    if yolla and not sessiz:
        baslik = {"TERS_DONUS": f"{sym}: RÜZGÂR TERSİNE DÖNDÜ",
                  "ERKEN_UYARI": f"{sym}: erken uyarı"}.get(durum, f"{sym}: rüzgâr yukarı döndü")
        bildir(baslik, mesaj)
    print(f"[{time.strftime('%H:%M:%S')}] {sym} {durum:11s} {mesaj}", flush=True)
    return o


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default=os.environ.get("WATCH_SYMBOL", "VANATRY"))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, default=0, help="saniye cinsinden tur aralığı")
    ap.add_argument("--sessiz", action="store_true", help="push gönderme (test)")
    a = ap.parse_args()
    if a.loop:
        while True:
            try:
                tur(a.symbol, a.sessiz)
            except Exception as e:
                print("hata:", e, flush=True)
            time.sleep(a.loop)
    else:
        tur(a.symbol, a.sessiz)
        if not a.once:
            print("(tek tur bitti — sürekli izleme için --loop 30)")


if __name__ == "__main__":
    main()
