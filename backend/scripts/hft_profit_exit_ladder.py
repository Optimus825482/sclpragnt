"""Kârı MAKSİMİZE eden çıkış merdiveni — ölçüm (hipotez değil).

Soru (Erkan): "Hedef en az zararla çıkmak değil, MAKSİMUM kârı alıp çıkmak.
Tepeyi tam tutturamayabiliriz ama belirli bir noktadan sonra 'artık dönebilir'
kararı oluşturmalıyız. Bunu destekleyen metrikler varsa kullanmalıyız."

Yöntem:
  * Binance TR 1m klines (varsayılan 14 gün, 10 sembol).
  * Hareket: son 30 dk içinde >= %2 yükseliş yapan tepe.
  * Pozisyon: tepeden itibaren ELDE TUTULAN varsayılır (giriş = tepe).
    Böylece "tepe sonrası elde kalan kâr" objektif ölçülür.
  * Ufuk: 120 dk (tepe sonrası fiyat yolu).

Ölçülen politikalar (her olay için "elde edilen kâr %"):
   1) SABİT TP        : +1,+2,+3,+5,+8 % (değmezse ufuk sonunda çık)
   2) GERİ VERME      : tepe kârının %20/30/40/50'si geri verilince çık
                        (aktivasyon: en az +1% kâr görülmüş olmalı)
   3) ATR İZ          : zirveden 0.5/1.0/1.5 × ATR(1m) düşünce çık
   4) MERDİVEN        : +2% görülünce kârın %50'si kilit; sonra %30 geri verme
   5) ZAMAN           : 15/30/60 dk sonra çık
   6) KOMBİNE         : merdiven + CVD ıraksaması (fiyat yeni zirve, CVD yapmıyor)

Ayrıca "artık dönebilir" için aday metriklerin ayırt ediciliği (Youden J):
   retr_speed, vwap_dist, taker5, cvd5, cvd_accel, YENİ: cvd_divergence, mfe_giveback

Çıktı: reports/profit_exit_ladder.md
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request
from pathlib import Path

BASE = "https://api.binance.me/api/v3"
OUT = Path(__file__).resolve().parents[1] / "reports" / "profit_exit_ladder.md"
RUN_UP_PCT = 2.0
HORIZON = 120          # tepe sonrası incelenen dakika
Varsayilan = ["ACETRY", "TRUMPTRY", "BMTTRY", "INITTRY", "MMTTRY",
              "ONETRY", "ERATRY", "SENTTRY", "REZTRY", "ARKTRY"]


def api(path: str, **q) -> list:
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


def klines(symbol: str, days: int = 14) -> list[dict]:
    """1m mumlar + dakikalık net taker akışı (CVD proxy)."""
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
    return [{"t": int(k[0]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
             "qv": float(k[7]), "tb": float(k[10]), "tbq": float(k[10])} for k in ham]


def tepeler(rows: list[dict]) -> list[int]:
    """KIRILIM (giriş) dakikaları: kapanış, son 30 dk dibinden >= %2 yukarıda.

    2026-12-01 (ölçüm düzeltmesi): ilk sürüm tepe DAKİKASINI döndürüyordu ve
    "giriş = tepe" gibi gerçekçi olmayan bir varsayım üretiyordu (tepeye satmak
    imkânsız). Artık giriş, hareketin FARK EDİLDİĞİ dakikadır — işlem yapılabilir
    an. Çıkış politikaları bu andan sonra 120 dk boyunca ölçülür.
    """
    c = [r["c"] for r in rows]
    l = [r["l"] for r in rows]
    n = len(rows)
    idx: list[int] = []
    i = 30
    while i < n - HORIZON - 1:
        dip = min(l[i - 30:i + 1])
        if dip > 0 and (c[i] / dip - 1) * 100 >= RUN_UP_PCT:
            idx.append(i)
            i += HORIZON
        else:
            i += 1
    return idx


def net_akis(rows: list[dict], i: int) -> float:
    """i. dakikada TRY cinsinden net taker akışı (CVD proxy)."""
    r = rows[i]
    return (2 * r["tb"] - r["qv"]) if r["qv"] else 0.0


def karlar(rows: list[dict], t: int) -> dict:
    """GERÇEK işlem: giriş = kırılım anı (c[t]), çıkış politikaları 120 dk içinde.

    Neden bu çerçeve: "tepeye satmak" imkânsız (önceki ölçümde giriş=tepe
    varsayımı tüm politikaları negatife düşürüyordu). Doğru soru şu: hareket
    yakalandıktan sonra hangi çıkış kuralı TOPLAM kârı maksimize ediyor?
    """
    giris = rows[t]["c"]
    yol = rows[t + 1:t + 1 + HORIZON]
    if len(yol) < 30 or giris <= 0:
        return {}
    atr_pen = []
    for k in range(t - 14, t):
        if k > 0:
            atr_pen.append(max(rows[k]["h"] - rows[k]["l"],
                               abs(rows[k]["h"] - rows[k - 1]["c"]),
                               abs(rows[k]["l"] - rows[k - 1]["c"])))
    atr = statistics.mean(atr_pen) if atr_pen else giris * 0.005

    def k(x: float) -> float:
        return (x / giris - 1) * 100

    def stop_kes(y: list[dict], sl: float) -> list[dict]:
        """Sert stop: mum içinde low, stop seviyesini deliyorsa stop İLK tetiklenir.

        Muhafazakâr sıralama: aynı mumda hem TP hem stop görülürse stop varsayılır
        (Fonseca 2026 'stop-exit sequencing violation' uyarısı). Stop mumu yola
        -sl kapanışıyla eklenir; böylece hangi politika olursa olsun o fiyattan çıkar.
        """
        alt = giris * (1 - sl / 100.0)
        for i, r in enumerate(y):
            if k(r["l"]) <= -sl:
                return y[:i] + [{"h": alt, "l": alt, "c": alt}]
        return y

    def sabit_tp(hedef: float, y: list[dict] | None = None) -> float:
        y = yol if y is None else y
        for r in y:
            if k(r["h"]) >= hedef:
                return hedef
        return k(y[-1]["c"])

    def canli_kural(esik: float = 1.2, y: list[dict] | None = None) -> float:
        """Mevcut canlı kural: zirveden %esik geri çekilme (yalnız fiyat)."""
        y = yol if y is None else y
        zirve = giris
        for r in y:
            zirve = max(zirve, r["h"])
            if (zirve - r["c"]) / r["c"] * 100 >= esik:
                return k(r["c"])
        return k(y[-1]["c"])

    def atr_iz(kat: float, y: list[dict] | None = None) -> float:
        y = yol if y is None else y
        zirve = giris
        for r in y:
            zirve = max(zirve, r["h"])
            if r["c"] <= zirve - kat * atr:
                return k(r["c"])
        return k(y[-1]["c"])

    def geri_verme(oran: float, aktivasyon: float = 1.0,
                   y: list[dict] | None = None) -> float:
        y = yol if y is None else y
        tepe_k = 0.0
        for r in y:
            tepe_k = max(tepe_k, k(r["h"]))
            if tepe_k < aktivasyon:
                continue
            if k(r["c"]) <= tepe_k * (1 - oran):
                return k(r["c"])
        return k(y[-1]["c"])

    def merdiven(kilit_esik: float = 2.0, kilit_oran: float = 0.5,
                 geri: float = 0.30, y: list[dict] | None = None) -> float:
        y = yol if y is None else y
        tepe_k = 0.0
        for r in y:
            tepe_k = max(tepe_k, k(r["h"]))
            kk = k(r["c"])
            if tepe_k >= kilit_esik:
                kilitli = tepe_k * kilit_oran
                if kk <= max(kilitli * (1 - geri), kilitli - 3.0):
                    return kk
        return k(y[-1]["c"])

    def zaman(dk: int, y: list[dict] | None = None) -> float:
        y = yol if y is None else y
        return k(y[min(dk, len(y)) - 1]["c"])

    cikti = {
        "MFE": max(k(r["h"]) for r in yol),
        "TP+1": sabit_tp(1), "TP+2": sabit_tp(2), "TP+3": sabit_tp(3),
        "TP+5": sabit_tp(5), "TP+8": sabit_tp(8),
        "CANLI1.2": canli_kural(1.2), "CANLI0.8": canli_kural(0.8),
        "ATRx0.5": atr_iz(0.5), "ATRx1.0": atr_iz(1.0), "ATRx1.5": atr_iz(1.5),
        "GV30": geri_verme(0.30), "GV40": geri_verme(0.40), "GV50": geri_verme(0.50),
        "MERDIVEN": merdiven(), "ZAMAN15": zaman(15), "ZAMAN30": zaman(30),
        "ZAMAN60": zaman(60), "TUT120": k(yol[-1]["c"]),
    }
    # STOP-LOSS BOYUTU: politika tek başına değil, sert stop ile birlikte ölçülür.
    # Tabloda stopsuz politikaların ortalaması kuyruk kayıplarıyla sıfırlanıyordu
    # (TP+1: kazanan +1.00%, kaybeden ort. -2.76%).
    for sl in (0.5, 1.0, 1.5):
        ys = stop_kes(yol, sl)
        cikti[f"SL{sl}-TP1"] = sabit_tp(1, ys)
        cikti[f"SL{sl}-TP3"] = sabit_tp(3, ys)
        cikti[f"SL{sl}-GV30"] = geri_verme(0.30, y=ys)
        cikti[f"SL{sl}-CANLI"] = canli_kural(1.2, ys)
        cikti[f"SL{sl}-ATR1"] = atr_iz(1.0, ys)
    return cikti


def metrikler(rows: list[dict], t: int) -> dict:
    """'Artık dönebilir' için aday göstergeler (tepe anında)."""
    i = t
    win = rows[max(0, i - 60):i + 1]
    qv = [r["qv"] for r in win] or [1.0]
    ort = statistics.fmean(qv) or 1.0
    net = [net_akis(rows, max(0, i - 59) + k) for k in range(len(win))]
    vwap = sum(r["c"] * r["qv"] for r in win) / (sum(qv) or 1.0)
    # CVD ıraksaması: son 15 dk fiyat zirvesi ile CVD zirvesi aynı yerde mi?
    fiyat_zirve_k = max(range(len(win)), key=lambda k: win[k]["h"])
    kum = 0.0
    cvd_dizi = []
    for k, r in enumerate(win):
        kum += net[k]
        cvd_dizi.append(kum)
    cvd_zirve_k = max(range(len(cvd_dizi)), key=lambda k: cvd_dizi[k])
    return {
        "cvd5": sum(net[-5:]) / ort,
        "cvd15": sum(net[-15:]) / ort,
        "taker5": sum(r["tb"] for r in win[-5:]) / (sum(r["qv"] for r in win[-5:]) or 1),
        "vwap_dist": (rows[i]["c"] - vwap) / vwap * 100 if vwap else 0.0,
        # ıraksama: fiyat zirvesi CVD zirvesinden ÖNCE ise CVD zayıflığı (pozitif)
        "cvd_div": float(fiyat_zirve_k - cvd_zirve_k),
    }


def ozet(olaylar: list[tuple[dict, dict]]) -> str:
    if not olaylar:
        return "# veri yok\n"
    yol = [k for k, _ in olaylar]
    mfe = [y["MFE"] for y in yol]
    L = [f"# Kâr merdiveni — ölçüm ({len(yol)} işlem)\n",
         f"- MFE (tepe sonrası en yüksek): ort **%{statistics.fmean(mfe):.2f}** · "
         f"medyan %{statistics.median(mfe):.2f} · en iyi %{max(mfe):.1f} · "
         f"en kötü %{min(mfe):.1f}",
         f"- Ufuk {HORIZON} dk · giriş = tepe fiyatı (kâr = çıkış/tepe − 1)\n",
         "## Politikalar (tepeye göre elde edilen kâr, %)\n",
         "| Politika | Ortalama | Medyan | Kazanma | MFE'nin %'si |",
         "|---|---|---|---|---|"]
    for ad in yol[0]:
        if ad == "MFE":
            continue
        v = [y[ad] for y in yol]
        ort = statistics.fmean(v)
        oran = (ort / statistics.fmean(mfe) * 100) if statistics.fmean(mfe) else 0.0
        kaz = 100 * sum(1 for x in v if x > 0) / len(v)
        L.append(f"| {ad} | {ort:+.2f}% | {statistics.median(v):+.2f}% | "
                 f"%{kaz:.0f} | %{oran:.0f} |")

    # metriklerin ayırt ediciliği: MFE'nin yarısından fazlasını veren vs vermeyen
    mt = [m for _, m in olaylar]
    kalan = [1 if y["GV40"] > 0.4 * y["MFE"] else 0 for y, _ in olaylar]
    L += ["", "## 'Artık dönebilir' göstergeleri (Youden J)\n",
          "Hedef: MFE'nin %40'ından fazlasını koruyabilmek.", "",
          "| Gösterge | J | eşik |", "|---|---|---|"]
    for ad in mt[0]:
        vals = sorted({round(m[ad], 4) for m in mt})
        en_iyi = (-1.0, 0.0)
        for thr in vals:
            tp = fp = fn = tn = 0
            for m, y in zip(mt, kalan):
                hit = m[ad] <= thr
                if y:
                    tp += hit
                    fn += not hit
                else:
                    fp += hit
                    tn += not hit
            tpr = tp / (tp + fn) if tp + fn else 0.0
            fpr = fp / (fp + tn) if fp + tn else 0.0
            if tpr - fpr > en_iyi[0]:
                en_iyi = (tpr - fpr, thr)
        L.append(f"| {ad} | {en_iyi[0]:+.3f} | {en_iyi[1]:.3f} |")
    # FİLTRE ÖLÇÜMÜ: hangi GİRİŞ koşulu pozitif beklenti veriyor?
    # Çıkış sabit GV30 (kârın %30'u geri verilince çık) — en sık kazanan politika.
    # FILTRE + KOMISYON: giris filtresinin NET katkisi.
    # Gercek Binance TR Bronz tarifesi: maker %0.10 / taker %0.20 (tek yon).
    CIKIS = "SL1.0-CANLI"
    MALIYET = {"taker+taker": 0.40, "taker/maker": 0.30,
               "maker+maker": 0.20, "maker+maker+BNB": 0.15}
    L += ["", "## Giris filtresi + komisyon (cikis = " + CIKIS + ")",
          "",
          "| Gosterge | alt yari brut | ust yari brut | net maker+BNB | net taker+taker |",
          "|---|---|---|---|---|"]
    for ad in mt[0]:
        degerler = sorted(m[ad] for m in mt)
        med = statistics.median(degerler)
        alt = [kar[CIKIS] for kar, m in olaylar if m[ad] <= med]
        ust = [kar[CIKIS] for kar, m in olaylar if m[ad] > med]
        o_ust = statistics.fmean(ust) if ust else 0.0
        L.append(f"| {ad} | {statistics.fmean(alt) if alt else 0:+.2f}% | {o_ust:+.2f}% | "
                 f"{o_ust - MALIYET['maker+maker+BNB']:+.2f}% | "
                 f"{o_ust - MALIYET['taker+taker']:+.2f}% |")
    L += ["", "Komisyon (gidis-donus): taker+taker %0.40 · taker/maker %0.30 · "
          "maker+maker %0.20 · maker+maker+BNB %0.15 — Bronz, 0-10M TRY/30 gun."]
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*", default=None)
    ap.add_argument("--days", type=int, default=14)
    args = ap.parse_args()
    semboller = args.symbols or Varsayilan
    olaylar: list[tuple[dict, dict]] = []
    for sym in semboller:
        t0 = time.time()
        rows = klines(sym, args.days)
        say = 0
        for t in tepeler(rows):
            k = karlar(rows, t)
            if k:
                olaylar.append((k, metrikler(rows, t)))
                say += 1
        print(f"{sym:10s} mum={len(rows):6d} tepe={say:4d} ({time.time() - t0:.0f} sn)",
              flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(ozet(olaylar), encoding="utf-8")
    print("yazildi:", OUT)


if __name__ == "__main__":
    sys.exit(main())
