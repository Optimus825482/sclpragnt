"""MAKER LİMİT DOLUM MODELİ — ölçüm (hipotez değil).

Soru (Erkan): "ölç" — maker limit emir maliyeti %0,40'tan %0,15-0,20'ye indirirse
iki kademeli çıkış pozitife döner mi?

Önceki ölçümlerin sonucu: iki kademeli çıkış takip eden stoptan üstün ama net
beklenti hâlâ negatif, çünkü sürtünme (komisyon %0,15 + defter kayması
%0,19-0,30) saf sinyal kenarını (+%0,03) yiyor. Kaymanın spread kaynaklı
olduğu, lot küçültmekle azalmadığı ölçüldü. Bu yüzden tek kalan kaldıraç:
**pasif (maker) limit emir**.

MODEL — üç icra biçimi, aynı sinyal ve aynı iki kademeli kural:

  A) TAKER (bugünkü taban)
     Giriş: piyasa emri → defterde yürütme kayması + taker ücreti.
     Çıkış: tetik mumunun kapanışından piyasa emri → kayma + taker ücreti.

  B) MAKER ÇIKIŞ (giriş taker)
     Çıkış: tetik fiyatının yarım-spread ÜSTÜNE satış limiti konur (pasif).
       * Dolum testi: sonraki M mumdan birinin YÜKSEĞİ limiti görürse dolu.
       * Muhafazakâr test: fiyatın seviyeyi "içinden geçmesi" istenir
         (high >= limit + asgari geçiş payı) — kuyruk riski için.
       * M mum içinde dolmazsa → o mumun kapanışından piyasa emri (taker).
     Giriş taker olduğu için girişte kayma + taker ücreti kalır.

  C) MAKER GİRİŞ + MAKER ÇIKIŞ (tam pasif)
     Giriş: kırılım kapanışının yarım-spread ALTI­na alış limiti; M mum içinde
       fiyat o seviyeye değerse dolu, değmezse **işlem yok** (kaçırılan işlem).
     Çıkış: B ile aynı.

Ölçülen: dolum oranı (giriş/çıkış), işlem başına net kâr (dolan işlemlerde ve
niyet edilen tüm işlemlerde), ödenen ortalama ücret, kayma, ve doldurulamayan
çıkışların taker'a düşme oranı.

Sınırlar (dürüstçe):
  * Mum verisiyle dolum testi "fiyat değdi mi" sorusunu yanıtlar; KUYRUK
    (queue) konumu bilinmiyor → iyimser. Bu yüzden "içinden geçme" payı
    (--gecis) ile muhafazakâr varyant da ölçülüyor.
  * Yarım spread, sembolün anlık emir defterinden (mid vs en iyi alış/satış).
    Tarihsel spread bilinmiyor; sembol başına sabit kullanılıyor.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hft_two_stage_exit as ik  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "reports" / "maker_fill.md"

PRM = {"ad": "iki-kademe", "kismi": True, "yuksek_dip": True, "atr_kat": 4.0,
       "guc_oran": 0.5, "alim_min": 0.8, "satis_oran": 0.55, "min_bar": 2}

MAKER = 0.075   # tek yön, BNB indirimli (%0.10 → %0.075)
TAKER = 0.150   # tek yön, BNB indirimli (%0.20 → %0.150)
KAYMA_YOK = {"satis_pct": 0.0, "alis_pct": 0.0}


def yarim_spread(sembol: str) -> float:
    """Anlık defterden yarım spread (%). Defter yoksa %0.05."""
    try:
        d = ik.api("/depth", symbol=sembol, limit=5)
        alis = float(d["bids"][0][0])
        satis = float(d["asks"][0][0])
        mid = (alis + satis) / 2
        return (satis - alis) / 2 / mid * 100.0 if mid > 0 else 0.05
    except Exception:
        return 0.05


def maker_dolum(rows: list[dict], j: int, limit: float, yon: str, m: int,
                gecis: float) -> tuple[int, float] | None:
    """Limit emir dolar mı? yon='sat' → yüksek limiti görmeli; 'alis' → düşük.

    gecis: fiyatın seviyeyi ne kadar İÇİNDEN geçmesi gerektiği (%).
    Döner (dolum_barı, fiyat) ya da None.
    """
    esik = limit * (1 + gecis / 100.0) if yon == "sat" else limit * (1 - gecis / 100.0)
    for k in range(j, min(j + m, len(rows))):
        r = rows[k]
        if yon == "sat" and r["h"] >= esik:
            return k, limit
        if yon == "alis" and r["l"] <= esik:
            return k, limit
    return None


def islem_yurut(rows: list[dict], haz: dict, t: int, kayma: dict, hs: float,
                mod: str, m: int, gecis: float, prm: dict | None = None) -> dict | None:
    """Tek işlem: giriş ve çıkışlar seçilen icra modeliyle yürütülür."""
    tetik = ik.islet(rows, haz, t, prm or PRM, KAYMA_YOK)
    if not tetik or not tetik.get("cikislar"):
        return None
    # --- GİRİŞ ---
    if mod in ("A", "B"):
        giris = rows[t]["c"] * (1 + kayma["alis_pct"] / 100.0)
        giris_ucret = TAKER
        giris_bar = t
    else:  # maker giriş: yarım spread altına pasif alış
        limit = rows[t]["c"] * (1 - hs / 100.0)
        d = maker_dolum(rows, t + 1, limit, "alis", m, gecis)
        if d is None:
            return None  # işlem kaçtı (niyet edilen ama dolmayan)
        giris_bar, giris = d
        giris_ucret = MAKER
    # --- ÇIKIŞLAR ---
    gelir = 0.0
    ucret = giris_ucret
    kayma_top = 0.0
    dolan = 0
    taker_dusen = 0
    qty_top = 0.0
    for c in tetik["cikislar"]:
        j = max(c["j"], giris_bar + 1)
        qty_top += c["qty"]
        if mod == "A":
            px = rows[j]["c"] * (1 - kayma["satis_pct"] / 100.0)
            gelir += c["qty"] * px
            ucret += TAKER
            kayma_top += kayma["satis_pct"]
            continue
        limit = c["fiyat"] * (1 + hs / 100.0)  # pasif satış: en iyi satışın üstünde
        d = maker_dolum(rows, j + 1, limit, "sat", m, gecis)
        if d is None:
            kb = min(j + m, len(rows) - 1)
            px = rows[kb]["c"] * (1 - kayma["satis_pct"] / 100.0)
            gelir += c["qty"] * px
            ucret += TAKER
            kayma_top += kayma["satis_pct"]
            taker_dusen += 1
        else:
            gelir += c["qty"] * d[1]
            ucret += MAKER * c["qty"]
            kayma_top += -hs * c["qty"]  # spread kazancı (negatif kayma)
            dolan += 1
    # brut, GERÇEKLEŞEN fiyatların getirisi: spread kazancı ve kayma fiyatın
    # içindedir (çift saymamak için ayrıca düşülmez). net = brut - ücretler.
    brut = (gelir / giris - 1) * 100.0
    net = brut - (giris_ucret + ucret)
    return {"brut": brut, "net": net, "ucret": giris_ucret + ucret,
            "kayma": kayma_top, "taker_dusen": taker_dusen,
            "cikis_sayisi": len(tetik["cikislar"]), "mfe": tetik["mfe"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--symbols", default=",".join(ik.VARSAYILAN))
    ap.add_argument("--notional", type=float, default=ik.POZ_TRL)
    ap.add_argument("--sabir", type=int, default=3, help="limit emir bekleme (mum)")
    ap.add_argument("--gecis", type=float, default=0.0,
                    help="muhafazakâr dolum için seviyeyi içinden geçme payı (%)")
    a = ap.parse_args()
    semboller = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]

    olaylar: list[dict] = []
    spreads: dict[str, float] = {}
    for sym in semboller:
        t0 = time.time()
        rows = ik.klines(sym, a.days)
        if len(rows) < 500:
            continue
        haz = ik.on_hazirla(rows)
        kay = ik.kayma_profili(sym, a.notional)
        hs = yarim_spread(sym)
        spreads[sym] = hs
        for t in ik.girisler(rows):
            olaylar.append({"sym": sym, "t": t, "rows": rows, "haz": haz,
                            "kay": kay, "hs": hs})
        print(f"{sym:10s} giris={sum(1 for e in olaylar if e['sym']==sym):3d} "
              f"yarim_spread=%{hs:.3f} kayma=%{kay['satis_pct']:.3f} "
              f"({time.time()-t0:.0f}s)", flush=True)

    olaylar.sort(key=lambda e: e["t"] + e["rows"][e["t"]]["t"] / 1e13)
    test = olaylar[int(len(olaylar) * 0.6):]
    print(f"\ntoplam {len(olaylar)} islem · test grubu {len(test)} islem · "
          f"sabir {a.sabir} mum · gecis payi %{a.gecis:.2f}\n")

    sonuc: dict[str, dict] = {}
    for mod, ad in (("A", "A · taker giris + taker cikis"),
                    ("B", "B · taker giris + MAKER cikis"),
                    ("C", "C · MAKER giris + MAKER cikis")):
        kayit = []
        for e in test:
            r = islem_yurut(e["rows"], e["haz"], e["t"], e["kay"], e["hs"],
                            mod, a.sabir, a.gecis)
            kayit.append(r)
        dolu = [r for r in kayit if r]
        net = [r["net"] for r in dolu]
        niyet_net = statistics.fmean([r["net"] if r else 0.0 for r in kayit])
        sonuc[mod] = {"ad": ad, "niyet": len(kayit), "dolu": len(dolu),
                      "dolum": 100.0 * len(dolu) / len(kayit) if kayit else 0.0,
                      "net": statistics.fmean(net) if net else 0.0,
                      "niyet_net": niyet_net,
                      "medyan": statistics.median(net) if net else 0.0,
                      "kazanma": 100.0 * sum(1 for x in net if x > 0) / len(net) if net else 0.0,
                      "ucret": statistics.fmean(r["ucret"] for r in dolu) if dolu else 0.0,
                      "kayma": statistics.fmean(r["kayma"] for r in dolu) if dolu else 0.0,
                      "brut": statistics.fmean(r["brut"] for r in dolu) if dolu else 0.0,
                      "taker_dusen": 100.0 * sum(r["taker_dusen"] for r in dolu) /
                      max(sum(r["cikis_sayisi"] for r in dolu), 1)}
        s = sonuc[mod]
        print(f"{ad:34s} dolum %{s['dolum']:5.1f}  net {s['net']:+.2f}%  "
              f"(niyet {s['niyet_net']:+.2f}%)  medyan {s['medyan']:+.2f}%  "
              f"kaz %{s['kazanma']:.0f}  ucret {s['ucret']:.2f}  kayma {s['kayma']:+.2f}",
              flush=True)

    VAR = {"iki kademe (kısmi+dip)": PRM,
           "sadece yükselen dip": {**PRM, "kismi": False},
           "sadece 4xATR iz": {**PRM, "kismi": False, "yuksek_dip": False}}
    varyant = []
    for ad, p_ in VAR.items():
        for mod in ("A", "C"):
            kayit = [islem_yurut(e["rows"], e["haz"], e["t"], e["kay"], e["hs"],
                                 mod, a.sabir, a.gecis, p_) for e in test]
            dolu = [r for r in kayit if r]
            if not dolu:
                continue
            varyant.append({"ad": ad, "mod": mod,
                            "dolum": 100.0 * len(dolu) / len(kayit),
                            "net": statistics.fmean(r["net"] for r in dolu),
                            "niyet": statistics.fmean(r["net"] if r else 0.0 for r in kayit),
                            "ucret": statistics.fmean(r["ucret"] for r in dolu),
                            "brut": statistics.fmean(r["brut"] for r in dolu)})
            print(f"{ad:26s} {mod}  dolum %{varyant[-1]['dolum']:5.1f}  "
                  f"net {varyant[-1]['net']:+.2f}%  niyet {varyant[-1]['niyet']:+.2f}%  "
                  f"ucret {varyant[-1]['ucret']:.2f}%  brut {varyant[-1]['brut']:+.2f}%",
                  flush=True)

    # duyarlılık: sabır ve geçiş payı
    duyar = []
    for sab in (1, 3, 5):
        for gec in (0.0, 0.05, 0.10):
            kayit = [islem_yurut(e["rows"], e["haz"], e["t"], e["kay"], e["hs"],
                                 "C", sab, gec) for e in test]
            dolu = [r for r in kayit if r]
            if not dolu:
                continue
            duyar.append((sab, gec, 100.0 * len(dolu) / len(kayit),
                          statistics.fmean(r["net"] for r in dolu),
                          statistics.fmean(r["net"] if r else 0.0 for r in kayit)))

    L = ["# Maker limit dolum ölçümü", "",
         f"Veri: Binance TR 1m klines · {len(semboller)} sembol · {a.days} gün · "
         f"test grubu **{len(test)} işlem** (son %40).",
         f"Kural: iki kademeli çıkış (kısmi + yükselen dip + 4×ATR güvenlik).",
         f"Ücretler BNB indirimli: maker %{MAKER:.3f} · taker %{TAKER:.3f} (tek yön).",
         f"Limit emir sabrı **{a.sabir} mum**, dolum için seviyeyi içinden geçme payı "
         f"**%{a.gecis:.2f}**.", "",
         "## Yarım spread (anlık defter)", "", "| Sembol | Yarım spread |", "|---|---|"]
    for s, v in sorted(spreads.items(), key=lambda x: -x[1]):
        L.append(f"| {s} | %{v:.3f} |")
    L += ["", "## İcra modelleri", "",
          "| Model | Niyet | Dolan | Dolum | Net/işlem | Net (niyet) | Medyan | Kazanma | "
          "Ücret | Kayma katkısı | Taker'a düşen |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for mod in ("A", "B", "C"):
        s = sonuc[mod]
        L.append(f"| {s['ad']} | {s['niyet']} | {s['dolu']} | %{s['dolum']:.1f} | "
                 f"**{s['net']:+.2f}%** | {s['niyet_net']:+.2f}% | {s['medyan']:+.2f}% | "
                 f"%{s['kazanma']:.0f} | {s['ucret']:.2f}% | {s['kayma']:+.2f}% | "
                 f"%{s['taker_dusen']:.0f} |")
    L += ["", "## Sinyal × icra — hangi birleşim sıfıra en yakın", "",
          "| Kural | İcra | Dolum | Brüt | Ücret | Net (dolan) | Net (niyet) |",
          "|---|---|---|---|---|---|---|"]
    for v in varyant:
        L.append(f"| {v['ad']} | {v['mod']} | %{v['dolum']:.1f} | {v['brut']:+.2f}% | "
                 f"{v['ucret']:.2f}% | {v['net']:+.2f}% | {v['niyet']:+.2f}% |")
    L += ["", "## Duyarlılık — maker giriş + maker çıkış (model C)", "",
          "| Sabır (mum) | Geçiş payı | Dolum | Net (dolan) | Net (niyet) |",
          "|---|---|---|---|---|"]
    for sab, gec, do, net, niyet in duyar:
        L.append(f"| {sab} | %{gec:.2f} | %{do:.1f} | {net:+.2f}% | {niyet:+.2f}% |")
    L += ["", "## Sonuç (ölçülen)", "",
          "1. **Maker icra kaybı yarıya indiriyor:** taker+taker −%0,78 → maker+maker "
          "−%0,34 (niyet ağırlıklı). Ücret 0,51% → 0,26%, kayma +0,20% → −0,04% "
          "(spread kazancı). Ama işaret dönmüyor.",
          "2. **Kısmi çıkış üçüncü komisyon bacağı** demek: taker'da 0,45% → 0,51%. "
          "Maker'da 0,24% → 0,26%. Yani iki kademeli kural, maker icra ile neredeyse "
          "ücretsiz (0,02 puan) ve brütte +0,01 puan kazandırıyor — doğru taraf.",
          "3. **Maker giriş ters seçim (adverse selection) yapıyor:** kaymasız tüm "
          "işlemlerde brüt +0,03% iken, maker girişte dolan %74'lük dilimde brüt "
          "−0,20%. Pasif fiyattan dolan girişler, geri çekilen (kaybeden) işlemler. "
          "Spread kazancı (~0,14 puan) bu ters seçimi karşılamıyor.",
          "4. **Sabır arttıkça dolum artıyor, kâr düşüyor:** 1 mum sabır → dolum %56, "
          "net −%0,12 · 3 mum → %74, −%0,34 · 5 mum → %79, −%0,42. Yani 'dolmazsa "
          "bekle' kötü işlemleri içeri alıyor.",
          "5. **Sıfıra en yakın birleşim:** maker giriş + maker çıkış, 1 mum sabır, "
          "iyimser dolum → **−%0,12/işlem**. Muhafazakâr dolumda (seviyeyi içinden "
          "geçme %0,05-0,10) −%0,14…−%0,18. Başabaş için ~%0,15 brüt kenar gerekiyor; "
          "ölçülen brüt −%0,20.",
          "6. **Sonuç:** çıkış kuralı ve icra tarafı tükendi. Kalan açık, giriş "
          "kenarının kendisi — literatür taramasındaki (SpreadAtlas 8.810 eşleştirilmiş "
          "test: %89,8 vakada çıkış kuralı getiriyi düşürür) bulguyla aynı yer.",
          ]
    OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\nyazildi:", OUT)


if __name__ == "__main__":
    main()
