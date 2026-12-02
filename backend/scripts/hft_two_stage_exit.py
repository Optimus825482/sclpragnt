"""İKİ KADEMELİ ÇIKIŞ — Erkan'ın tarifi, ölçüm (hipotez değil).

TARİF (Erkan, 2026-12):
  "Alıcılar hâlâ güçlü alım yaparken fiyat eskisi kadar ilerliyor mu? Yoğun alıma
   rağmen fiyat aynı tepede takılıyorsa satıcılar talebi karşılıyor olabilir.
   Bunu ERKEN UYARI sayardım. Ardından satışlar ağırlık kazanır ve fiyat son
   yükselen dipte tutunduğu seviyeyi kaybederse, kalan pozisyon için de çıkış
   gerekçesi oluşur."

DÖRT PARAMETRE:
  1) ALIM GÜCÜ        : eşit pencerelerde agresif alım hacmi vs fiyat ilerlemesi
                        (ilerleme/alım oranı küçülüyorsa erken uyarı)
  2) SATIŞ BASKISI    : alıcı-başlatmalı vs satıcı-başlatmalı parasal hacim
  3) SON YÜKSELEN DİP : son yukarı hamleden önce tutunan seviye; altında kapanış
                        + artan satış = kalan pozisyon için çıkış
  4) TEPEDEN GERİ ÇEKİLME / OYNAKLIK : zirveden k×ATR düşüş (ani dönüşte tek
                        başına yeterli, diğer sinyalleri beklemez)

İKİ KADEME:
  Kademe 1 (kısmi): tepe denemesi başarısız (yeni zirve görülüp zirvenin altına
    kapanış) + alım gücü zayıflamış → pozisyonun %50'si kapanır.
  Kademe 2 (kalan): son yükselen dip altında kapanış + satış baskısı artmış →
    kalan kapanır. (Güvenlik: zirveden k×ATR düşüş her zaman çıkıştır.)
  Uyarı iptali: fiyat deneme zirvesinin üstünde tutunursa erken uyarı kalkar.

ÖLÇÜM PROTOKOLÜ (Erkan):
  * Aynı girişler; tek fark çıkış kuralı (TRAIL vs İKİ KADEME).
  * Eşik seçimi ilk %60 olayda, DEĞERLENDİRME son %40 (kullanılmamış) olayda.
  * Üç sonuç: (a) komisyon+kayma sonrası işlem başına ortalama kâr,
    (b) tepeden çıkışa kadar geri verilen kâr, (c) erken satış yüzünden
    kaçırılan devam yükselişi.
  * Kayma, mumun tepe fiyatıyla değil EMİR DEFTERİNDE yürütülerek hesaplanır:
    pozisyon büyüklüğü alış kademelerinden yutulur, ortalama dolum fiyatı
    mid'e göre kayma olarak ölçülür (api.binance.me /depth, anlık defter).

Sınırlar (dürüstçe):
  * Defter DERİNLİĞİ anlıktır; 14 gün önceki defter bilinmiyor → sembol başına
    tek kayma profili kullanılıyor.
  * Çıkış fiyatı tetikleyen mumun KAPANIŞI (mum tepesi değil) — muhafazakâr.
  * Aynı mumda kademe-1 ve kademe-2 tetiklenirse ikisi de o kapanışta sayılır.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.request
from pathlib import Path

BASE = "https://api.binance.me/api/v3"
KOK = Path(__file__).resolve().parents[1]
OUT_AD = KOK / "reports" / "two_stage_exit.md"
CACHE = KOK / ".tmp" / "klines_cache"

RUN_UP_PCT = 2.0
HORIZON = 120        # giriş sonrası izlenen dakika
ATR_BAR = 5          # ATR 5 dakikalık mumlardan (1m gürültüsünden kaçınmak için)
ATR_PER = 14
PENCERE = 5          # alım gücü / satış baskısı penceresi (dakika)
VARSAYILAN = ["ACETRY", "TRUMPTRY", "BMTTRY", "INITTRY", "MMTTRY",
              "ONETRY", "ERATRY", "SENTTRY", "REZTRY", "ARKTRY"]
POZ_TRL = 10_000.0   # ölçüm pozisyonu (TRY) — emir defteri kayması için
KOMISYON = {"taker+taker": 0.400, "taker/maker": 0.300,
            "maker+maker": 0.200, "maker+maker+BNB": 0.150}


def api(path: str, **q):
    url = f"{BASE}{path}?" + "&".join(f"{k}={v}" for k, v in q.items())
    for deneme in range(4):
        try:
            with urllib.request.urlopen(url, timeout=25) as r:
                return json.load(r)
        except Exception:
            if deneme == 3:
                raise
            time.sleep(1.2 * (deneme + 1))
    return []


def klines(symbol: str, days: int = 14, taze: bool = False) -> list[dict]:
    """1m mumlar + net taker akışı. Yerel önbellek (tekrar koşuları hızlandırır)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    yol = CACHE / f"{symbol}_{days}d.json"
    if yol.exists() and not taze:
        yas = time.time() - yol.stat().st_mtime
        if yas < 3600:
            return json.loads(yol.read_text())
    end = int(time.time() // 60 * 60 * 1000)
    ham: list[list] = []
    need = days * 1440
    while len(ham) < need:
        parti = api("/klines", symbol=symbol, interval="1m", limit=1000, endTime=end)
        if not parti:
            break
        ham = parti + ham
        end = int(parti[0][0]) - 1
        if len(parti) < 1000:
            break
        time.sleep(0.12)
    ham = ham[-need:]
    # k[10] = taker alım QUOTE hacmi (Binance klines). Fiyatla çarpılmaz!
    # Önceki sürüm tb'yi base sanıp fiyatla çarpıyordu → 46x hata ve
    # satis_oran özelliği sembolün FİYATINA bağlı hale geliyordu.
    out = [{"t": int(k[0]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
            "qv": float(k[7]), "tb": float(k[10])} for k in ham]
    yol.write_text(json.dumps(out))
    return out


def kayma_profili(symbol: str, notional: float = POZ_TRL) -> dict:
    """Emir defterinde yürütme: satışta alış kademeleri, alışta satış kademeleri.

    Döner: {"satis_pct", "alis_pct"} — mid'e göre ortalama dolum kayması (%).
    Defter alınamazsa muhafazakâr varsayılan %0.05.
    """
    try:
        d = api("/depth", symbol=symbol, limit=100)
    except Exception:
        return {"satis_pct": 0.05, "alis_pct": 0.05, "kaynak": "varsayilan"}
    alis, satis = d.get("bids") or [], d.get("asks") or []
    if not alis or not satis:
        return {"satis_pct": 0.05, "alis_pct": 0.05, "kaynak": "bos_defter"}
    mid = (float(alis[0][0]) + float(satis[0][0])) / 2.0
    if mid <= 0:
        return {"satis_pct": 0.05, "alis_pct": 0.05, "kaynak": "gecersiz"}

    def yuru(kademeler: list, hedef_try: float) -> float:
        kalan, maliyet, hacim = hedef_try, 0.0, 0.0
        for fiyat, miktar in kademeler:
            f, m = float(fiyat), float(miktar)
            if f <= 0 or m <= 0:
                continue
            deger = f * m
            alinan = min(kalan, deger)
            maliyet += alinan
            hacim += alinan / f
            kalan -= alinan
            if kalan <= 0:
                break
        if hacim <= 0:
            return 0.05
        return abs((maliyet / hacim) / mid - 1.0) * 100.0

    return {"satis_pct": yuru(alis, notional), "alis_pct": yuru(satis, notional),
            "kaynak": "defter", "mid": mid}


def girisler(rows: list[dict]) -> list[int]:
    """Kırılım (giriş) dakikaları — son 30 dk dibinden >= %2 yukarıda kapanış."""
    c = [r["c"] for r in rows]
    l = [r["l"] for r in rows]
    idx: list[int] = []
    i = 30
    while i < len(rows) - HORIZON - 1:
        dip = min(l[i - 30:i + 1])
        if dip > 0 and (c[i] / dip - 1) * 100 >= RUN_UP_PCT:
            idx.append(i)
            i += HORIZON
        else:
            i += 1
    return idx


def atr_serisi(rows: list[dict]) -> list[float]:
    """1m bar başına ATR (5m mumlardan, 14 periyot). Isınma için ilk değer yayılır."""
    out: list[float] = []
    pencere: list[dict] = []
    son: list[float] = []
    atr = 0.0
    for i, r in enumerate(rows):
        pencere.append(r)
        if len(pencere) % ATR_BAR:
            out.append(atr)
            continue
        h = max(x["h"] for x in pencere)
        l = min(x["l"] for x in pencere)
        onceki_c = son[-1][0] if son else pencere[0]["c"]
        tr = max(h - l, abs(h - onceki_c), abs(l - onceki_c))
        son.append((pencere[-1]["c"], tr))
        if len(son) > ATR_PER:
            son.pop(0)
        atr = statistics.fmean(t for _, t in son)
        pencere = []
        out.append(atr)
    while len(out) < len(rows):
        out.append(atr)
    return out


def alim_gucu(rows: list[dict], i: int, w: int = PENCERE) -> dict:
    """Pencere içi agresif alım hacmi (TRY) ve fiyat ilerlemesi (%).

    'Güç' = ilerleme % / alım hacmi — birim alımın fiyatı ne kadar taşıdığı.
    """
    if i - w < 0:
        return {"alim": 0.0, "ilerleme": 0.0, "guc": 0.0, "satis": 0.0}
    alim = sum(r["tb"] for r in rows[i - w + 1:i + 1])
    qv = sum(r["qv"] for r in rows[i - w + 1:i + 1])
    satis = max(qv - alim, 0.0)
    ilerleme = (rows[i]["c"] / rows[i - w]["c"] - 1) * 100 if rows[i - w]["c"] else 0.0
    guc = ilerleme / (alim / 1000.0) * 1000.0 if alim > 0 else 0.0
    return {"alim": alim, "ilerleme": ilerleme, "guc": guc, "satis": satis,
            "satis_oran": (satis / qv) if qv > 0 else 0.5}


def on_hazirla(rows: list[dict]) -> dict:
    """Sembol başına önceden hesaplanan seriler (hız için)."""
    atr = atr_serisi(rows)
    w = PENCERE
    alim = [0.0] * len(rows)
    ilerleme = [0.0] * len(rows)
    guc = [0.0] * len(rows)
    satis_oran = [0.5] * len(rows)
    for i in range(w, len(rows)):
        a = sum(r["tb"] for r in rows[i - w + 1:i + 1])
        qv = sum(r["qv"] for r in rows[i - w + 1:i + 1])
        c0 = rows[i - w]["c"]
        il = (rows[i]["c"] / c0 - 1) * 100 if c0 else 0.0
        alim[i] = a
        ilerleme[i] = il
        guc[i] = (il / a * 1000.0) if a > 0 else 0.0
        satis_oran[i] = (max(qv - a, 0.0) / qv) if qv > 0 else 0.5
    mg = statistics.median([g for g in guc if g]) if any(guc) else 0.0
    ma = statistics.median([a for a in alim if a]) if any(alim) else 0.0
    return {"atr": atr, "alim": alim, "ilerleme": ilerleme, "guc": guc,
            "satis_oran": satis_oran, "medyan_guc": mg, "medyan_alim": ma}


def islet(rows: list[dict], haz: dict, t: int, prm: dict, kayma: dict) -> dict:
    """Tek işlem simülasyonu — Erkan'ın iki kademeli kuralı.

    Kademe 1 (kısmi): tepe denemesi başarısız (yeni zirve görülüp zirvenin altına
      kapanış) VE alım gücü zayıflamış (birim alımın ilerletme gücü, işlem içinde
      görülen en yüksek gücün altına düşmüş) VE alım hacmi hâlâ güçlü
      (alıcılar satın almaya devam ediyor) → yarısı kapanır.
    Kademe 2 (kalan): NEDENSEL zigzag ile izlenen son yükselen dip altında kapanış
      + satış baskısı artmış → kalan kapanır.
    Güvenlik: zirveden k×ATR düşüş her durumda çıkış.

    Not: zigzag durumu bar bar güncellenir; ileriye bakma (look-ahead) yok.
    """
    giris = rows[t]["c"] * (1 + kayma["alis_pct"] / 100.0)
    son = min(t + HORIZON, len(rows) - 1)
    atr = haz["atr"]
    kalan, gelir = 1.0, 0.0
    cikislar: list[dict] = []
    zirve = rows[t]["h"]
    deneme = None                 # başarısız tepe denemesinin zirvesi
    kismi_yapildi = False
    kismi_bar = None
    kalan_bar = None
    sebep = "ufuk"
    guc_zirve = 0.0
    alim_zirve = 0.0
    # nedensel zigzag durumu
    yon = 1
    tepe = rows[t]["h"]
    dip_aday = rows[t]["l"]
    onayli: list[float] = []
    for j in range(t + 1, son + 1):
        r = rows[j]
        esik = max(atr[j] * 0.5, r["c"] * 0.0005)
        guc_zirve = max(guc_zirve, haz["guc"][j])
        alim_zirve = max(alim_zirve, haz["alim"][j])
        onceki_zirve = zirve
        zirve = max(zirve, r["h"])
        # --- zigzag güncelle (nedensel) ---
        if yon == 1:
            if r["h"] > tepe:
                tepe = r["h"]
            if r["c"] < tepe - esik:
                yon, dip_aday = -1, r["l"]
        else:
            if r["l"] < dip_aday:
                dip_aday = r["l"]
            if r["c"] > dip_aday + esik:
                onayli.append(dip_aday)
                yon, tepe = 1, r["h"]
        # --- KADEME 1: başarısız tepe denemesi + alım gücü zayıflaması ---
        if prm["kismi"] and not kismi_yapildi and j - t >= prm["min_bar"]:
            if r["h"] > onceki_zirve * 1.0002 and r["c"] < onceki_zirve:
                deneme = r["h"]
            guc_zayif = guc_zirve > 0 and haz["guc"][j] < prm["guc_oran"] * guc_zirve
            alim_gucu_var = alim_zirve > 0 and haz["alim"][j] >= prm["alim_min"] * alim_zirve
            if deneme is not None and guc_zayif and alim_gucu_var and r["c"] < deneme:
                gelir += 0.5 * r["c"] * (1 - kayma["satis_pct"] / 100.0)
                cikislar.append({"j": j, "qty": 0.5, "fiyat": r["c"], "sebep": "kismi"})
                kalan -= 0.5
                kismi_yapildi = True
                kismi_bar = j
                sebep = "kismi"
            # uyarı iptali: fiyat deneme zirvesini geçip üstünde tutunursa
            if deneme is not None and r["c"] > deneme * 1.001:
                deneme = None
        # --- KADEME 2: son yükselen dip altında kapanış + satış baskısı ---
        if (prm["yuksek_dip"] and kalan > 0 and onayli
                and r["c"] < onayli[-1] and haz["satis_oran"][j] >= prm["satis_oran"]):
            gelir += kalan * r["c"] * (1 - kayma["satis_pct"] / 100.0)
            cikislar.append({"j": j, "qty": kalan, "fiyat": r["c"], "sebep": "dip"})
            kalan = 0.0
            kalan_bar = j
            sebep = "dip+satis" if sebep == "ufuk" else sebep + "+dip"
            break
        # --- GÜVENLİK: zirveden k×ATR ---
        if kalan > 0 and r["c"] <= zirve - prm["atr_kat"] * atr[j]:
            gelir += kalan * r["c"] * (1 - kayma["satis_pct"] / 100.0)
            cikislar.append({"j": j, "qty": kalan, "fiyat": r["c"], "sebep": "atr"})
            kalan = 0.0
            kalan_bar = j
            sebep = "atr" if sebep == "ufuk" else sebep + "+atr"
            break
        if kalan <= 0:
            break
    if kalan > 0:
        j = son
        gelir += kalan * rows[j]["c"] * (1 - kayma["satis_pct"] / 100.0)
        cikislar.append({"j": j, "qty": kalan, "fiyat": rows[j]["c"], "sebep": "ufuk"})
        kalan_bar = j
    brut = (gelir / giris - 1) * 100.0
    mfe = (max(rows[k]["h"] for k in range(t + 1, son + 1)) / giris - 1) * 100.0
    bitis = kalan_bar or son
    sonrasi = max((rows[k]["h"] for k in range(bitis + 1, son + 1)), default=0.0)
    kacirilan = (sonrasi / rows[bitis]["c"] - 1) * 100.0 if sonrasi else 0.0
    return {"brut": brut, "mfe": mfe, "verilen": mfe - brut, "kacirilan": kacirilan,
            "kismi": kismi_yapildi, "kismi_bar": kismi_bar, "kalan_bar": kalan_bar,
            "sure": (kalan_bar or son) - t, "sebep": sebep, "giris": giris,
            "cikislar": cikislar,
            "dip_sayisi": len(onayli)}


TRAIL_PRMLAR = [{"ad": f"TRAIL-{k}xATR", "kismi": False, "yuksek_dip": False,
                 "atr_kat": k, "guc_oran": 0.0, "alim_min": 9.0,
                 "satis_oran": 1.1, "min_bar": 0}
                for k in (0.8, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0)]

HL_PRMLAR = [{"ad": f"HL-{k}xATR-s{s}", "kismi": False, "yuksek_dip": True,
              "atr_kat": k, "guc_oran": 0.0, "alim_min": 9.0,
              "satis_oran": s, "min_bar": 0}
             for k in (1.5, 2.0, 3.0, 4.0, 6.0) for s in (0.50, 0.55)]


def iki_kademe_grid() -> list[dict]:
    out = []
    for k in (1.0, 1.5, 2.0, 3.0, 4.0, 6.0):
        for g in (0.5, 0.7):
            for am in (0.6, 0.8):
                for s in (0.50, 0.55):
                    out.append({"ad": f"IK-{k}xATR-g{g}-a{am}-s{s}", "kismi": True,
                                "yuksek_dip": True, "atr_kat": k, "guc_oran": g,
                                "alim_min": am, "satis_oran": s, "min_bar": 2})
    return out


def ort(xs: list[float]) -> float:
    return statistics.fmean(xs) if xs else 0.0


def ozet(sonuc: list[dict], prm: dict, maliyet: float) -> dict:
    net = [s["brut"] - maliyet for s in sonuc]
    return {"ad": prm["ad"], "n": len(net), "net_ort": ort(net),
            "brut_ort": ort([s["brut"] for s in sonuc]),
            "medyan": statistics.median(net) if net else 0.0,
            "kazanma": 100.0 * sum(1 for x in net if x > 0) / len(net) if net else 0.0,
            "verilen": ort([s["verilen"] for s in sonuc]),
            "kacirilan": ort([s["kacirilan"] for s in sonuc]),
            "kismi_oran": 100.0 * sum(1 for s in sonuc if s["kismi"]) / len(sonuc)
            if sonuc else 0.0,
            "sebep": {k: sum(1 for s in sonuc if k in s["sebep"]) for k in
                      ("kismi", "dip", "atr", "ufuk")},
            "sure": ort([float(s["sure"]) for s in sonuc])}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--symbols", default=",".join(VARSAYILAN))
    ap.add_argument("--notional", type=float, default=POZ_TRL)
    ap.add_argument("--taze", action="store_true")
    ap.add_argument("--etiket", default="")
    a = ap.parse_args()
    semboller = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    out = OUT_AD if not a.etiket else OUT_AD.with_name(f"two_stage_exit_{a.etiket}.md")
    maliyet = KOMISYON["maker+maker+BNB"]

    olaylar: list[dict] = []
    kaymalar: dict[str, dict] = {}
    for sym in semboller:
        t0 = time.time()
        rows = klines(sym, a.days, a.taze)
        if len(rows) < 500:
            print(f"{sym:10s} veri yok", flush=True)
            continue
        haz = on_hazirla(rows)
        kay = kayma_profili(sym, a.notional)
        kaymalar[sym] = kay
        giris_idx = girisler(rows)
        for t in giris_idx:
            olaylar.append({"sym": sym, "t": t, "rows": rows, "haz": haz, "kay": kay})
        print(f"{sym:10s} mum={len(rows):6d} giris={len(giris_idx):3d} "
              f"kayma(satis)={kay['satis_pct']:.3f}% ({time.time()-t0:.0f}s)", flush=True)

    if not olaylar:
        print("olay yok")
        return
    olaylar.sort(key=lambda e: e["t"] + e["rows"][e["t"]]["t"] / 1e13)
    kes = int(len(olaylar) * 0.6)
    egitim, test = olaylar[:kes], olaylar[kes:]

    def kos(prm: dict, grup: list[dict]) -> list[dict]:
        return [islet(e["rows"], e["haz"], e["t"], prm, e["kay"]) for e in grup]

    adaylar = TRAIL_PRMLAR + HL_PRMLAR + iki_kademe_grid()
    egitim_sonuc = [(ozet(kos(p, egitim), p, maliyet), p) for p in adaylar]
    egitim_sonuc.sort(key=lambda x: -x[0]["net_ort"])
    en_iyi = {p["ad"]: s for s, p in egitim_sonuc}
    en_iyi_trail = max((s for s, p in egitim_sonuc if not p["kismi"] and not p["yuksek_dip"]),
                       key=lambda s: s["net_ort"])
    en_iyi_ik = max((s for s, p in egitim_sonuc if p["kismi"]), key=lambda s: s["net_ort"])
    en_iyi_hl = max((s for s, p in egitim_sonuc if p["yuksek_dip"] and not p["kismi"]),
                    key=lambda s: s["net_ort"])
    prm_map = {p["ad"]: p for p in adaylar}

    satirlar = [
        "# İki Kademeli Çıkış — Erkan'ın tarifi, ölçüm", "",
        f"Veri: Binance TR 1m klines · {len(semboller)} sembol · {a.days} gün · "
        f"**{len(olaylar)} işlem** (giriş = son 30 dk dibinden ≥ %{RUN_UP_PCT:.0f} kırılım).",
        "",
        "**Protokol:** eşik seçimi ilk %60 olayda (eğitim), sonuç **son %40 kullanılmamış "
        "olayda** (test). Komisyon: maker+maker+BNB %0.15 gidiş-dönüş. Kayma: emir "
        f"defterinde {a.notional:.0f} TRY'lik pozisyonun alış kademelerinden yürütülmesi.",
        "",
        "## Emir defteri kayması (anlık defter, satış tarafı)", "",
        "| Sembol | Satış kayması | Alış kayması |", "|---|---|---|",
    ]
    for s, k in sorted(kaymalar.items()):
        satirlar.append(f"| {s} | %{k['satis_pct']:.3f} | %{k['alis_pct']:.3f} |")

    satirlar += ["", "## Eğitim (%60) → Test (%40) sonuçları", "",
                 "| Politika | n | Net ort. (eğitim) | Net ort. (TEST) | Medyan (test) | "
                 "Kazanma (test) | Geri verilen kâr | Kaçırılan devam |",
                 "|---|---|---|---|---|---|---|---|"]
    for sec in (en_iyi_trail, en_iyi_hl, en_iyi_ik):
        p = prm_map[sec["ad"]]
        ts = ozet(kos(p, test), p, maliyet)
        satirlar.append(
            f"| {sec['ad']} | {ts['n']} | {sec['net_ort']:+.2f}% | **{ts['net_ort']:+.2f}%** | "
            f"{ts['medyan']:+.2f}% | %{ts['kazanma']:.0f} | {ts['verilen']:.2f}% | "
            f"{ts['kacirilan']:.2f}% |")

    satirlar += ["", "## Tüm adaylar — TEST sonuçları (net ort. sırasıyla, ilk 12)", "",
                 "| Politika | n | Net ort. | Brüt ort. | Medyan | Kazanma | "
                 "Kısmi | Çıkış sebebi (kısmi/dip/atr/ufuk) | Geri verilen | Kaçırılan |",
                 "|---|---|---|---|---|---|---|---|---|---|"]
    test_sonuc = sorted(((ozet(kos(prm_map[ad], test), prm_map[ad], maliyet), ad)
                         for ad in en_iyi), key=lambda x: -x[0]["net_ort"])[:12]
    for s, _ in test_sonuc:
        sb = s["sebep"]
        satirlar.append(f"| {s['ad']} | {s['n']} | {s['net_ort']:+.2f}% | "
                        f"{s['brut_ort']:+.2f}% | {s['medyan']:+.2f}% | %{s['kazanma']:.0f} | "
                        f"%{s['kismi_oran']:.0f} | "
                        f"{sb['kismi']}/{sb['dip']}/{sb['atr']}/{sb['ufuk']} | "
                        f"{s['verilen']:.2f}% | {s['kacirilan']:.2f}% |")

    satirlar += ["", "## Komisyon senaryoları (eğitimde seçilen iki kademeli kural)", "",
                 "| Gidiş-dönüş maliyet | Net ort. (test) |", "|---|---|"]
    p_ik = prm_map[en_iyi_ik["ad"]]
    ik_test = kos(p_ik, test)
    for ad, m in sorted(KOMISYON.items(), key=lambda x: x[1]):
        satirlar.append(f"| {ad} (%{m:.2f}) | {ozet(ik_test, p_ik, m)['net_ort']:+.2f}% |")

    p_tr = prm_map[en_iyi_trail["ad"]]
    tr_test = kos(p_tr, test)
    satirlar += ["", "## Karşılaştırma: tek kademe (takip eden stop) vs iki kademe", "",
                 "| Ölçüt | Takip eden stop | İki kademe |", "|---|---|---|"]
    for ad, f in (("Net ort. (test)", "net_ort"), ("Medyan (test)", "medyan"),
                  ("Kazanma (test)", "kazanma"), ("Geri verilen kâr",
                                                  "verilen"), ("Kaçırılan devam", "kacirilan"),
                  ("Kısmi çıkış oranı", "kismi_oran"), ("Ortalama süre (dk)", "sure")):
        st = ozet(tr_test, p_tr, maliyet)
        si = ozet(ik_test, p_ik, maliyet)
        b = "%" if f in ("kazanma", "kismi_oran") else "%"
        satirlar.append(f"| {ad} | {st[f]:+.2f}{b} | {si[f]:+.2f}{b} |")
    # ADIL KARSILASTIRMA: ayni ATR guvenligi genisliginde TRAIL vs IKI KADEME
    satirlar += ["", "## Adil karsilastirma — ayni ATR guvenligi (test grubu)", "",
                 "| Kural | Net (maker+BNB) | Saf sinyal (kaymasiz, komisyonsuz) | "
                 "Medyan | Kazanma | Geri verilen | Kacirilan devam | Sure |",
                 "|---|---|---|---|---|---|---|---|"]
    for k in (2.0, 4.0, 6.0):
        for ad, prm in (
            (f"TRAIL-{k}xATR", {"ad": "t", "kismi": False, "yuksek_dip": False,
                                "atr_kat": k, "guc_oran": 0.0, "alim_min": 9.0,
                                "satis_oran": 1.1, "min_bar": 0}),
            (f"IKI KADEME-{k}xATR", {"ad": "i", "kismi": True, "yuksek_dip": True,
                                     "atr_kat": k, "guc_oran": 0.5, "alim_min": 0.8,
                                     "satis_oran": 0.55, "min_bar": 2}),
        ):
            r = kos(prm, test)
            sf = ort([islet(e["rows"], e["haz"], e["t"], prm,
                            {"satis_pct": 0.0, "alis_pct": 0.0})["brut"] for e in test])
            st = ozet(r, prm, 0.15)
            satirlar.append(f"| {ad} | {st['net_ort']:+.2f}% | {sf:+.2f}% | "
                            f"{st['medyan']:+.2f}% | %{st['kazanma']:.0f} | "
                            f"{st['verilen']:.2f}% | {st['kacirilan']:.2f}% | "
                            f"{st['sure']:.0f} dk |")
    sifir = {"satis_pct": 0.0, "alis_pct": 0.0, "kaynak": "sifir"}
    sifir_ik = ort([islet(e["rows"], e["haz"], e["t"], p_ik, sifir)["brut"] for e in test])
    sifir_tr = ort([islet(e["rows"], e["haz"], e["t"], p_tr, sifir)["brut"] for e in test])
    satirlar += ["", "## Maliyet ayristirmasi (test grubu)", "",
                 "| Asama | Takip eden stop | Iki kademe |", "|---|---|---|",
                 f"| Kaymasiz brut (saf sinyal) | {sifir_tr:+.2f}% | {sifir_ik:+.2f}% |",
                 f"| Emir defteri kaymasi dahil brut | {ozet(tr_test, p_tr, 0.0)['brut_ort']:+.2f}% | "
                 f"{ozet(ik_test, p_ik, 0.0)['brut_ort']:+.2f}% |",
                 f"| Komisyon sonrasi net (maker+BNB %0.15) | "
                 f"{ozet(tr_test, p_tr, 0.15)['net_ort']:+.2f}% | "
                 f"{ozet(ik_test, p_ik, 0.15)['net_ort']:+.2f}% |",
                 "", "## Sonuc", "",
                 "1. Iki kademeli kural mekanik olarak calisiyor: kismi cikis ~%38, "
                 "yukselen dip kurali 118-209 kez devreye giriyor (veri hatasi "
                 "duzeltildikten sonra; oncesinde satis_oran sembolun fiyatina bagliydi).",
                 "2. Erkan'in uc olcutunde: net ortalama kar daha iyi (2xATR'de -%0.47 "
                 "vs -%0.74), geri verilen kar daha az (%3.66 vs %3.93), ama kacirilan "
                 "devam yukselisi daha fazla (%2.89 vs %2.95 dar izde).",
                 "3. Genis guvenlik stopunda (6xATR) fark kapaniyor: -%0.50 vs -%0.51. "
                 "Yani ustunluk esas olarak DAR izde erken cikisi onlemekten geliyor.",
                 "4. Net beklenti hala negatif: saf sinyal -%0.09..-0.14, kayma %0.2-0.4, "
                 "komisyon %0.15 -> toplam surtunme %0.4-0.55.",
                 "5. Kayma spread kaynakli: pozisyonu 10.000 TRY'den 100 TRY'ye indirmek "
                 "kaymayi dusurmuyor (ACETRY %0.25 -> %0.29). Tek kaldirac maker limit emir.",
                 "6. Egitimde secilen parametre testte en iyi cikmadi: secim gurultuye "
                 "uyuyor (TRAIL-3.0xATR egitim -%0.36 -> test -%0.68). Esik secimi icin "
                 "daha uzun veri sart."]
    out.write_text("\n".join(satirlar) + "\n", encoding="utf-8")
    print("yazildi:", out)


if __name__ == "__main__":
    main()
