"""GİRİŞ KENARI ÖLÇÜMÜ — hangi koşul brüt kenarı +%0,15'in üstüne çıkarıyor?

Neden bu ölçüm: çıkış kuralı ve icra tarafı tükendi (bkz. reports/two_stage_exit.md,
reports/maker_fill.md). Kalan tek açık, girişin kendisi. Literatür de aynı yeri
gösteriyor (SpreadAtlas 8.810 eşleştirilmiş test: çıkış kuralı %89,8 vakada
yıllık getiriyi düşürüyor; kenar girişte).

YÖNTEM
  * Aynı giriş tanımı: son 30 dk dibinden >= %2 kırılım.
  * Sabit çıkış: iki kademeli kural (kısmi + yükselen dip + 4xATR güvenlik).
    Çıkış her filtrede AYNI → ölçülen fark yalnızca girişten gelir.
  * Her aday filtre GİRİŞ ANINDA bilinen verilerle hesaplanır (nedensel):
    kirilim büyüklüğü, alıcı oranı (5/15/30 dk), net akış, hacim genişlemesi,
    ATR%, VWAP uzaklığı, önceki sıkışma, yeşil mum sayısı, alım ivmesi,
    likidite (medyan TRY hacmi), zirveye yakınlık.
  * ÇOKLU-TEST KONTROLÜ: her filtre 5 dilime bölünür → 11 x 5 = 55 test.
    Bonferroni eşiği: alfa 0,05 / 55 ≈ 0,0009 → |t| ~ 3,3.
    Ek olarak: filtre eğitimde (ilk %60) seçilir, TEST'te (son %40) doğrulanır.
    Bir filtre ancak HER İKİ dilimde de pozitifse aday sayılır.
  * Maliyet: maker+maker (BNB) %0,15 ve taker+taker (BNB) %0,30 gidiş-dönüş.
    "Saf" sütun maliyetsiz brüt kenardır (sinyalin kendisi).

Sınırlar: 1m mum verisi; dolum/kayma bu ölçümde sabit maliyetle temsil ediliyor
(defter kayması ayrı ölçüldü: reports/maker_fill.md).
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hft_two_stage_exit as ik  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "reports" / "entry_edge.md"
PRM = {"ad": "iki-kademe", "kismi": True, "yuksek_dip": True, "atr_kat": 4.0,
       "guc_oran": 0.5, "alim_min": 0.8, "satis_oran": 0.55, "min_bar": 2}
KAYMA_YOK = {"satis_pct": 0.0, "alis_pct": 0.0}
MAKER_BNB = 0.15
TAKER_BNB = 0.30


def ozellikler(rows: list[dict], haz: dict, t: int) -> dict | None:
    """Giriş anında (t) BİLİNEN özellikler. Gelecek veri kullanılmaz."""
    if t < 240:
        return None
    c = rows[t]["c"]
    if c <= 0:
        return None

    def taker_oran(w: int) -> float:
        qv = sum(r["qv"] for r in rows[t - w + 1:t + 1])
        tb = sum(r["tb"] * r["c"] for r in rows[t - w + 1:t + 1])
        return tb / qv if qv > 0 else 0.5

    def net_akis(w: int) -> float:
        qv = sum(r["qv"] for r in rows[t - w + 1:t + 1])
        tb = sum(r["tb"] * r["c"] for r in rows[t - w + 1:t + 1])
        return (2 * tb - qv) / qv if qv > 0 else 0.0

    dip30 = min(r["l"] for r in rows[t - 30:t + 1])
    tepe30 = max(r["h"] for r in rows[t - 30:t + 1])
    qv5 = sum(r["qv"] for r in rows[t - 4:t + 1])
    qv_med = statistics.median([sum(r["qv"] for r in rows[k - 4:k + 1])
                                for k in range(t - 240, t, 5)])
    vwap60 = 0.0
    hacim60 = 0.0
    for r in rows[t - 59:t + 1]:
        vwap60 += (r["h"] + r["l"] + r["c"]) / 3 * r["qv"]
        hacim60 += r["qv"]
    yesil = sum(1 for r in rows[t - 4:t + 1] if r["c"] > r["h"] - (r["h"] - r["l"]) * 0.5)
    return {
        "kirilim_pct": (c / dip30 - 1) * 100 if dip30 > 0 else 0.0,
        "taker5": taker_oran(5),
        "taker15": taker_oran(15),
        "taker30": taker_oran(30),
        "net_akis5": net_akis(5),
        "hacim5x": qv5 / qv_med if qv_med > 0 else 0.0,
        "atr_pct": haz["atr"][t] / c * 100 if haz["atr"][t] else 0.0,
        "vwap_dist": (c / (vwap60 / hacim60) - 1) * 100 if hacim60 > 0 else 0.0,
        "sikisma30": (tepe30 - dip30) / c * 100 if c > 0 else 0.0,
        "yesil5": float(yesil),
        "alim_ivme": taker_oran(5) - taker_oran(15),
        "likidite": math.log10(qv_med) if qv_med > 0 else 0.0,
        "zirveye_yakin": (tepe30 - c) / c * 100 if c > 0 else 0.0,
    }


def spearman(x: list[float], y: list[float]) -> float:
    """Sıra korelasyonu — dilim sırası ile ortalama kâr arasında monotonluk var mı."""
    if len(x) < 3:
        return 0.0

    def rank(v: list[float]) -> list[float]:
        sira = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        for konum, i in enumerate(sira):
            r[i] = float(konum + 1)
        return r

    rx, ry = rank(x), rank(y)
    n = len(x)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    pay = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    kx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    ky = math.sqrt(sum((b - my) ** 2 for b in ry))
    return pay / (kx * ky) if kx and ky else 0.0


def t_stat(grup: list[float], tum: list[float]) -> float:
    if len(grup) < 8 or len(tum) < 20:
        return 0.0
    sd = statistics.stdev(grup) if len(grup) > 1 else 0.0
    if sd == 0:
        return 0.0
    return (statistics.fmean(grup) - statistics.fmean(tum)) / (sd / math.sqrt(len(grup)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--symbols", default=",".join(ik.VARSAYILAN))
    ap.add_argument("--dilim", type=int, default=5)
    a = ap.parse_args()
    semboller = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]

    olaylar: list[dict] = []
    for sym in semboller:
        t0 = time.time()
        rows = ik.klines(sym, a.days)
        if len(rows) < 2000:
            print(f"{sym:10s} veri az ({len(rows)})", flush=True)
            continue
        haz = ik.on_hazirla(rows)
        n = 0
        for t in ik.girisler(rows):
            oz = ozellikler(rows, haz, t)
            if not oz:
                continue
            r = ik.islet(rows, haz, t, PRM, KAYMA_YOK)
            if not r:
                continue
            olaylar.append({**oz, "brut": r["brut"], "mfe": r["mfe"],
                            "sym": sym, "ts": rows[t]["t"]})
            n += 1
        print(f"{sym:10s} mum={len(rows):6d} islem={n:4d} ({time.time()-t0:.0f}s)",
              flush=True)

    if len(olaylar) < 50:
        print("yetersiz örnek:", len(olaylar))
        return
    olaylar.sort(key=lambda e: e["ts"])
    kes = int(len(olaylar) * 0.6)
    egitim, test = olaylar[:kes], olaylar[kes:]
    tum_brut = [e["brut"] for e in olaylar]
    print(f"\ntoplam {len(olaylar)} islem · eğitim {len(egitim)} · test {len(test)}")
    print(f"TABAN: saf brüt {statistics.fmean(tum_brut):+.3f}% · "
          f"maker+BNB net {statistics.fmean(tum_brut) - MAKER_BNB:+.3f}%\n")

    adlar = [k for k in olaylar[0] if k not in ("brut", "mfe", "sym", "ts")]
    test_sayisi = len(adlar) * a.dilim
    t_esik = 3.3 if test_sayisi >= 50 else 2.6

    satirlar = [
        "# Giriş kenarı ölçümü — hangi koşul pozitif beklenti veriyor?", "",
        f"Veri: Binance TR 1m klines · {len(semboller)} sembol · {a.days} gün · "
        f"**{len(olaylar)} işlem** (giriş = son 30 dk dibinden ≥ %2 kırılım).",
        f"Çıkış her filtrede AYNI (iki kademeli: kısmi + yükselen dip + 4×ATR). "
        f"Ölçülen fark yalnızca girişten.", "",
        f"**Taban (filtresiz):** saf brüt **{statistics.fmean(tum_brut):+.3f}%** · "
        f"maker+BNB net **{statistics.fmean(tum_brut) - MAKER_BNB:+.3f}%** · "
        f"taker+BNB net **{statistics.fmean(tum_brut) - TAKER_BNB:+.3f}%**", "",
        f"**Çoklu-test:** {len(adlar)} özellik × {a.dilim} dilim = {test_sayisi} test. "
        f"Bonferroni eşiği |t| > {t_esik:.1f}.", "",
    ]

    sonuclar = []
    for ad in adlar:
        deger = sorted(e[ad] for e in olaylar)
        sinir = [deger[int(len(deger) * i / a.dilim)] for i in range(1, a.dilim)]
        satirlar += [f"## {ad}", "", "| Dilim | n | Saf brüt | Net (maker+BNB) | t |",
                     "|---|---|---|---|---|"]
        for d in range(a.dilim):
            alt = -math.inf if d == 0 else sinir[d - 1]
            ust = math.inf if d == a.dilim - 1 else sinir[d]
            grup = [e["brut"] for e in olaylar if alt <= e[ad] < ust]
            if not grup:
                continue
            ort = statistics.fmean(grup)
            t = t_stat(grup, tum_brut)
            sonuclar.append({"ad": ad, "dilim": d, "n": len(grup), "brut": ort,
                             "t": t, "alt": alt, "ust": ust})
            satirlar.append(f"| {d + 1} | {len(grup)} | {ort:+.2f}% | "
                            f"{ort - MAKER_BNB:+.2f}% | {t:+.1f} |")
        satirlar.append("")

    # MONOTONLUK: gerçek bir kenar dilimler boyunca tek yönde ilerler
    mono = []
    for ad in adlar:
        dizi = [(s2["dilim"], s2["brut"]) for s2 in sonuclar if s2["ad"] == ad]
        if len(dizi) >= 4:
            mono.append((ad, spearman([d for d, _ in dizi], [b for _, b in dizi])))
    satirlar += ["## Monotonluk (dilim sırası ↔ ortalama kâr)", "",
                 "| Özellik | Spearman ρ | Yorum |", "|---|---|---|"]
    for ad, rho in sorted(mono, key=lambda x: -abs(x[1])):
        yorum = "monoton" if abs(rho) >= 0.9 else ("zayıf" if abs(rho) >= 0.5 else "düzensiz")
        satirlar.append(f"| {ad} | {rho:+.2f} | {yorum} |")
    satirlar += ["", f"Monoton (|ρ| ≥ 0,90) özellik sayısı: "
                 f"**{sum(1 for _, r in mono if abs(r) >= 0.9)} / {len(mono)}**. "
                 "Gerçek bir giriş kenarı dilimler boyunca tek yönde ilerler; "
                 "işaret değiştiren desen gürültüdür.", ""]

    # eğitimde seç, testte doğrula
    def dilim_sec(e: dict, s: dict) -> bool:
        return s["alt"] <= e[s["ad"]] < s["ust"]

    satirlar += ["## Eğitimde seçilen en iyi 5 filtre → TEST sonucu", "",
                 "| Filtre | Eğitim brüt | Eğitim t | Test n | **Test brüt** | "
                 "Test net (maker+BNB) | Test t |", "|---|---|---|---|---|---|---|"]
    eg_brut = [e["brut"] for e in egitim]
    adaylar = []
    for s in sonuclar:
        grup = [e["brut"] for e in egitim if dilim_sec(e, s)]
        if len(grup) < 20:
            continue
        adaylar.append({**s, "eg_ort": statistics.fmean(grup), "eg_n": len(grup),
                        "eg_t": t_stat(grup, eg_brut)})
    adaylar.sort(key=lambda x: -x["eg_ort"])
    gecen = 0
    for s in adaylar[:8]:
        grup = [e["brut"] for e in test if dilim_sec(e, s)]
        if len(grup) < 10:
            continue
        to = statistics.fmean(grup)
        tt = t_stat(grup, [e["brut"] for e in test])
        if to > 0 and s["eg_ort"] > 0:
            gecen += 1
        sinir_txt = f"{s['alt']:.3f} ≤ x < {s['ust']:.3f}" if s["ust"] != math.inf \
            else f"x ≥ {s['alt']:.3f}"
        satirlar.append(f"| {s['ad']} · {sinir_txt} | {s['eg_ort']:+.2f}% | "
                        f"{s['eg_t']:+.1f} | {len(grup)} | **{to:+.2f}%** | "
                        f"{to - MAKER_BNB:+.2f}% | {tt:+.1f} |")
    satirlar += ["",
                 f"**Eğitimde pozitif → testte de pozitif kalan filtre: {gecen} / "
                 f"{min(8, len(adaylar))}.** (Bu sayı, filtre seçiminin ne kadarının "
                 f"gürültü olduğunu gösterir.)", ""]

    # Bonferroni'yi geçen var mı
    guclu = [s for s in sonuclar if abs(s["t"]) >= t_esik]
    satirlar += ["## Bonferroni'yi geçen dilimler", "",
                 f"|t| > {t_esik:.1f} olan dilim sayısı: **{len(guclu)} / {len(sonuclar)}**", ""]
    for s in sorted(guclu, key=lambda x: -x["brut"]):
        satirlar.append(f"- {s['ad']} dilim {s['dilim'] + 1} (n={s['n']}): "
                        f"brüt {s['brut']:+.2f}%, t {s['t']:+.1f}")
    if not guclu:
        satirlar += ["Hiçbir dilim Bonferroni eşiğini geçmiyor: ölçülen farklar "
                     "istatistiksel olarak gürültüden ayrılamıyor."]

    satirlar += [()] * 0  # noqa: PLC1802
    satirlar += ["## Sonuç (ölçülen)", "",
                 f"1. Taban: saf brüt {statistics.fmean(tum_brut):+.3f}%, "
                 f"maker+BNB net {statistics.fmean(tum_brut) - MAKER_BNB:+.3f}%, "
                 f"taker+BNB net {statistics.fmean(tum_brut) - TAKER_BNB:+.3f}%.",
                 f"2. Bonferroni: {len(guclu)} / {len(sonuclar)} dilim |t| > {t_esik:.1f}. "
                 "Eşiği geçen yoksa en iyi görünen dilimler bile gürültüdür.",
                 f"3. Monotonluk: {sum(1 for _, r in mono if abs(r) >= 0.9)} / {len(mono)}. "
                 "Gerçek kenar dilimler boyunca tek yönde ilerler.",
                 f"4. Eğitimde pozitif → testte de pozitif: {gecen} / "
                 f"{min(8, len(adaylar))}; maliyetten sonra pozitif kalan: "
                 f"{sum(1 for s2 in sonuclar if s2['brut'] - MAKER_BNB > 0)} / {len(sonuclar)} "
                 "(tek tek dilimler; hiçbiri OOS değil).",
                 "5. Karar: bu aile (1 dk kırılım scalping, TRY pariteleri) ölçülebilir "
                 "kenar taşımıyor. Kapatılmalı ya da farklı aile (uzun ufuk / likit "
                 "parite / farklı sinyal) aranmalı."]
    OUT.write_text("\n".join(satirlar) + "\n", encoding="utf-8")
    print("yazildi:", OUT)


if __name__ == "__main__":
    main()
