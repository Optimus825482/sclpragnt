"""Trailing ölçümü — MEVCUT kural mı, kâr arttıkça DARALAN kural mı? (hipotez değil)

Soru (Erkan, 2026-12-02): "Kârlılık arttıkça fiyata yaklaşan ama volatiliteye
de yakalanmadan maksimum kârı alabilen trailing." Canlıya bağlamadan ÖNCE ölç.

Yöntem
  * Binance TR 1m mumları (varsayılan 21 gün, 12 sembol; diske önbelleklenir).
  * Giriş: 30 dk getirisi ilk kez >= %2 olan mumun kapanışı (ileriye bakış YOK).
    Olaylar ÖRTÜŞMEZ: bir olayın ufku bitmeden aynı sembolde yenisi açılmaz.
  * Ufuk 240 dk; tetik olmazsa ufuk sonunda kapanıştan çıkılır.
  * Mum içi yol: yükselen mum O→L→H→C, düşen mum O→H→L→C. Tetik, o noktadan
    ÖNCEKİ bilgiyle hesaplanır; dolum = tetik fiyatı (boşlukla açıldıysa açılış)
    eksi kayma. Aynı varsayım TÜM kurallara uygulanır.

Kurallar
  MEVCUT  : app/trailing_guard.py — kâr %1'de silahlanır; tetik =
            max(tepe×(1−1,2×ATR15m [%2..%25]), tepe − 0,6×kazanç). Öncesinde stop YOK.
  YENİ    : mesafe% = max(taban, pay(kazanç) × kazanç)
              taban = max(F, k×ATR1m%)                 (gürültü tabanı)
              pay   = 0,60 → f_lo, kazanç tabandan g1'e çıkarken doğrusal daralır
            silahlanma: kazanç >= taban + maliyet; öncesinde S stopu
            (S = yok | %1,5 | %2,5 | 'iz' = baştan itibaren iz sür).
  Karşılaştırma: TUT (ufuk sonu), GV60 (yalnız %60 geri verme).

ÇOKLU TEST: YENİ kuralın 144 bileşimi var → en iyisi yalnız EĞİTİM diliminde
(zamanca ilk %60) seçilir, sonuç TEST diliminde raporlanır; MEVCUT'a göre
eşleştirilmiş fark için bootstrap %95 güven aralığı verilir.

Çıktı: reports/trailing_adaptive.md
"""

from __future__ import annotations

import argparse
import itertools
import json
import random
import statistics
import sys
import time
import urllib.request
from pathlib import Path

KOK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KOK))
from app import trailing_guard as tg  # noqa: E402

BASE = "https://api.binance.me/api/v3"
OUT = KOK / "reports" / "trailing_adaptive.md"
RUN_UP_PCT = 2.0
RUN_UP_BARS = 30
HORIZON = 240
F_HI = 0.60
SEMBOLLER = [
    "ACETRY",
    "TRUMPTRY",
    "BMTTRY",
    "INITTRY",
    "MMTTRY",
    "ONETRY",
    "ERATRY",
    "SENTTRY",
    "REZTRY",
    "ARKTRY",
    "WLFITRY",
    "PORTALTRY",
]


def api(path: str, **q) -> list:
    url = f"{BASE}{path}?" + "&".join(f"{k}={v}" for k, v in q.items())
    for deneme in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "scalper-measure/1.0"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.load(r)
        except Exception:
            if deneme == 3:
                raise
            time.sleep(1.2 * (deneme + 1))
    return []


def klines(symbol: str, days: int, cache_dir: Path | None) -> list[tuple]:
    """[(ms, o, h, l, c)] eskiden yeniye. Günlük önbellek dosyası kullanılır."""
    dosya = cache_dir / f"{symbol}_{days}d_{time.strftime('%Y%m%d')}.json" if cache_dir else None
    if dosya and dosya.exists():
        return [tuple(x) for x in json.loads(dosya.read_text())]
    rows: dict[int, tuple] = {}
    end = int(time.time() * 1000)
    hedef = end - days * 86400_000
    while end > hedef:
        parti = api("/klines", symbol=symbol, interval="1m", limit=1000, endTime=end)
        if not parti:
            break
        for x in parti:
            rows[int(x[0])] = (int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]))
        ilk = int(parti[0][0])
        if ilk >= end:
            break
        end = ilk - 1
    out = [rows[k] for k in sorted(rows) if k >= hedef]
    if dosya:
        dosya.parent.mkdir(parents=True, exist_ok=True)
        dosya.write_text(json.dumps(out))
    return out


def atr_pct_series(rows: list[tuple], n: int = 14) -> list[float]:
    """Her mum için o ana kadarki ATR(n) / kapanış × 100 (ileriye bakış yok)."""
    out, trs = [], []
    for i, (_ms, _o, h, l, c) in enumerate(rows):
        pc = rows[i - 1][4] if i else c
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        w = trs[-n:]
        out.append((sum(w) / len(w)) / c * 100 if c else 0.0)
    return out


def atr15_pct_at(rows: list[tuple], i: int) -> float:
    """i anında 15 dk'lık mumlardan ATR(14) % — butonun açılışta yaptığı hesap."""
    bars = []
    j = i
    while j - 15 >= 0 and len(bars) < 15:
        seg = rows[j - 14 : j + 1]
        bars.append((max(x[2] for x in seg), min(x[3] for x in seg), seg[-1][4]))
        j -= 15
    bars.reverse()
    if len(bars) < 3:
        return 0.0
    trs = [
        max(bars[k][0] - bars[k][1], abs(bars[k][0] - bars[k - 1][2]), abs(bars[k][1] - bars[k - 1][2]))
        for k in range(1, len(bars))
    ]
    return (sum(trs) / len(trs)) / bars[-1][2] * 100 if bars[-1][2] else 0.0


def girisler(rows: list[tuple]) -> list[int]:
    out, serbest = [], 0
    for i in range(max(RUN_UP_BARS, 240), len(rows) - HORIZON - 1):
        if i < serbest:
            continue
        once = rows[i - RUN_UP_BARS][4]
        if once > 0 and (rows[i][4] / once - 1) * 100 >= RUN_UP_PCT:
            out.append(i)
            serbest = i + HORIZON + 1
    return out


# --------------------------------------------------------------------------- kurallar
def kural_mevcut(entry, peak, atr1, ctx, p):
    gain_pct = (peak / entry - 1) * 100
    if gain_pct < tg.ARM_PROFIT_PCT_DEFAULT:
        return None
    gb = tg.auto_giveback_pct(ctx["atr15"])
    return max(peak * (1 - gb / 100), peak - tg.GIVEBACK_LOCK_RATIO * (peak - entry))


def kural_tut(entry, peak, atr1, ctx, p):
    return None


def kural_gv60(entry, peak, atr1, ctx, p):
    if (peak / entry - 1) * 100 < 1.0:
        return None
    return peak - 0.6 * (peak - entry)


def adaptive_distance_pct(
    gain_pct: float, atr1_pct: float, F: float, k: float, f_lo: float, g1: float
) -> tuple[float, float]:
    """(mesafe %, taban %) — kâr arttıkça daralan pay, gürültü tabanıyla sınırlı."""
    taban = max(F, k * atr1_pct)
    if g1 <= taban:
        pay = f_lo
    else:
        pay = F_HI + (f_lo - F_HI) * min(1.0, max(0.0, (gain_pct - taban) / (g1 - taban)))
    return max(taban, pay * gain_pct), taban


def kural_yeni(entry, peak, atr1, ctx, p):
    F, k, f_lo, g1, S = p
    gain_pct = (peak / entry - 1) * 100
    mesafe, taban = adaptive_distance_pct(gain_pct, atr1, F, k, f_lo, g1)
    iz = peak * (1 - mesafe / 100)
    if S == "iz" or gain_pct >= taban + ctx["maliyet"]:
        return iz
    return None if S is None else entry * (1 - S / 100)


def simulate(rows, atr1, i0, kural, p, ctx, slip_pct):
    """(brüt kâr %, süre dk, tepe kazancı %, erken_mi)."""
    entry = rows[i0][4]
    peak, prev = entry, entry
    son = min(i0 + HORIZON, len(rows) - 1)
    for j in range(i0 + 1, son + 1):
        _ms, o, h, l, c = rows[j]
        for px in (o, l, h, c) if c >= o else (o, h, l, c):
            trig = kural(entry, peak, atr1[j - 1], ctx, p)
            if trig is not None and px <= trig:
                fill = trig if prev > trig else px
                # Erken çıkış: sonraki 30 dk'da fiyat çıkış anındaki tepeyi aşıyor mu?
                sonraki = rows[j + 1 : j + 31]
                erken = bool(sonraki) and max(x[2] for x in sonraki) > peak
                return (fill * (1 - slip_pct / 100) / entry - 1) * 100, j - i0, (peak / entry - 1) * 100, erken
            if px > peak:
                peak = px
            prev = px
    return (rows[son][4] * (1 - slip_pct / 100) / entry - 1) * 100, son - i0, (peak / entry - 1) * 100, False


# --------------------------------------------------------------------------- özet
def ozetle(sonuclar: list[tuple], maliyet: float) -> dict:
    kar = [s[0] for s in sonuclar]
    net = [k - maliyet for k in kar]
    tepe = [s[2] for s in sonuclar]
    return {
        "n": len(kar),
        "ort": statistics.mean(kar),
        "med": statistics.median(kar),
        "net": statistics.mean(net),
        "kazanma": sum(1 for x in net if x > 0) / len(net) * 100,
        "yakalama": (statistics.mean(kar) / statistics.mean(tepe) * 100) if statistics.mean(tepe) else 0.0,
        "sure": statistics.median(s[1] for s in sonuclar),
        "erken": sum(1 for s in sonuclar if s[3]) / len(sonuclar) * 100,
        "p10": sorted(kar)[int(0.10 * len(kar))],
        "en_kotu": min(kar),
    }


def bootstrap_fark(a: list[float], b: list[float], n: int = 4000, seed: int = 7) -> tuple[float, float, float]:
    """Eşleştirilmiş ortalama fark (a − b) ve %95 güven aralığı."""
    rnd = random.Random(seed)
    d = [x - y for x, y in zip(a, b)]
    m = len(d)
    ort = sorted(statistics.fmean(d[rnd.randrange(m)] for _ in range(m)) for _ in range(n))
    return statistics.fmean(d), ort[int(0.025 * n)], ort[int(0.975 * n)]


def satir(ad: str, o: dict) -> str:
    return (
        f"| {ad} | {o['n']} | {o['ort']:+.2f}% | {o['med']:+.2f}% | {o['net']:+.2f}% | "
        f"%{o['kazanma']:.0f} | %{o['yakalama']:.0f} | %{o['erken']:.0f} | {o['p10']:+.2f}% | "
        f"{o['en_kotu']:+.2f}% | {o['sure']:.0f} dk |"
    )


BASLIK = (
    "| Kural | n | Brüt ort | Brüt medyan | Net ort | Net kazanma | Tepe yakalama | "
    "Erken çıkış | %10'luk | En kötü | Medyan süre |\n|---|---|---|---|---|---|---|---|---|---|---|"
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*", default=None)
    ap.add_argument("--days", type=int, default=21)
    ap.add_argument("--cost", type=float, default=0.30, help="gidiş-dönüş komisyon %% (net için)")
    ap.add_argument("--slip", type=float, default=0.15, help="market satış kayması %% (yarım makas + gecikme)")
    ap.add_argument("--cache", default=None, help="mum önbellek klasörü")
    args = ap.parse_args()
    semboller = [s.upper() for s in (args.symbols or SEMBOLLER)]
    cache = Path(args.cache) if args.cache else None

    olaylar = []  # (giriş_ms, sembol, rows, atr1, i0, ctx)
    for s in semboller:
        try:
            rows = klines(s, args.days, cache)
        except Exception as exc:
            print(f"{s}: veri alınamadı ({exc})", flush=True)
            continue
        atr1 = atr_pct_series(rows)
        gir = girisler(rows)
        print(f"{s}: {len(rows)} mum · {len(gir)} giriş", flush=True)
        for i0 in gir:
            olaylar.append((rows[i0][0], s, rows, atr1, i0, {"atr15": atr15_pct_at(rows, i0), "maliyet": args.cost}))
    olaylar.sort(key=lambda x: x[0])
    if len(olaylar) < 40:
        sys.exit(f"yetersiz olay: {len(olaylar)}")
    kes = int(len(olaylar) * 0.6)
    egitim, test = olaylar[:kes], olaylar[kes:]

    def kos(kume, kural, p=None):
        return [simulate(rows, atr1, i0, kural, p, ctx, args.slip) for _ms, _s, rows, atr1, i0, ctx in kume]

    izgara = list(itertools.product([0.8, 1.2, 1.6], [0.0, 2.0, 3.0], [0.25, 0.35], [4.0, 8.0], [None, 1.5, 2.5, "iz"]))
    egitim_skor = sorted(
        ((statistics.fmean(r[0] for r in kos(egitim, kural_yeni, p)), p) for p in izgara), key=lambda x: -x[0]
    )
    en_iyi = egitim_skor[0][1]
    # Tek bir "şanslı" bileşime güvenmemek için: eğitimde ilk 10'un TEST ortalaması da raporlanır.
    ilk10_test = [statistics.fmean(r[0] for r in kos(test, kural_yeni, p)) for _sk, p in egitim_skor[:10]]
    tum_test = [statistics.fmean(r[0] for r in kos(test, kural_yeni, p)) for p in izgara]

    sabitler = [
        ("MEVCUT (canlıdaki)", kural_mevcut, None),
        ("TUT (ufuk sonu)", kural_tut, None),
        ("GV60 (yalnız %60 geri verme)", kural_gv60, None),
        (f"YENİ eğitimde en iyi {en_iyi}", kural_yeni, en_iyi),
        ("YENİ önerilen (1.2, 2, 0.25, 8, 2.5)", kural_yeni, (1.2, 2.0, 0.25, 8.0, 2.5)),
    ]
    L = [
        f"# Trailing ölçümü — mevcut kural vs daralan kural ({len(olaylar)} olay)",
        "",
        f"- {len(semboller)} sembol · {args.days} gün · giriş: 30 dk'da >= %{RUN_UP_PCT:g} yükselişin kapanışı · ufuk {HORIZON} dk",
        f"- Kayma %{args.slip:g} (brüt kârın içinde) · net = brüt − %{args.cost:g} komisyon",
        f"- Eğitim {len(egitim)} olay (zamanca ilk %60) · test {len(test)} olay",
        "- Tepe yakalama = ort. kâr / ort. tepe kazancı · Erken çıkış = çıkıştan sonraki 30 dk'da tepe aşıldı",
        "",
    ]
    for ad, kume in (("TEST dilimi (karar buna göre)", test), ("Eğitim dilimi", egitim)):
        L += [f"## {ad}", "", BASLIK]
        for isim, kural, p in sabitler:
            L.append(satir(isim, ozetle(kos(kume, kural, p), args.cost)))
        L.append("")
    mevcut_test = [r[0] for r in kos(test, kural_mevcut)]
    L += [
        "## MEVCUT'a göre eşleştirilmiş fark (TEST, brüt puan, bootstrap %95)",
        "",
        "| Kural | Fark | Alt | Üst | Anlamlı mı |",
        "|---|---|---|---|---|",
    ]
    for isim, kural, p in sabitler[1:]:
        f, lo, hi = bootstrap_fark([r[0] for r in kos(test, kural, p)], mevcut_test)
        L.append(f"| {isim} | {f:+.2f} | {lo:+.2f} | {hi:+.2f} | {'EVET' if lo > 0 or hi < 0 else 'hayır'} |")
    mt = statistics.fmean(mevcut_test)
    L += [
        "",
        "## Çoklu test kontrolü (YENİ kuralın 144 bileşimi, TEST brüt ortalaması)",
        "",
        f"- MEVCUT: {mt:+.2f}%",
        f"- Tüm 144 bileşim: ort {statistics.fmean(tum_test):+.2f}% · en kötü {min(tum_test):+.2f}% · "
        f"en iyi {max(tum_test):+.2f}% · MEVCUT'u geçen {sum(1 for x in tum_test if x > mt)}/144",
        f"- Eğitimde ilk 10 bileşimin TEST ortalaması: {statistics.fmean(ilk10_test):+.2f}% "
        f"(aralık {min(ilk10_test):+.2f}% .. {max(ilk10_test):+.2f}%)",
        "",
        "## Eğitimde ilk 10 bileşim (F, k, f_lo, g1, S) → eğitim / test brüt ort",
        "",
    ]
    for (sk, p), tt in zip(egitim_skor[:10], ilk10_test):
        L.append(f"- {p}: {sk:+.2f}% / {tt:+.2f}%")
    # Parametre duyarlılığı: her parametre değerinin TÜM veri üzerindeki marjinal ortalaması
    L += ["", "## Parametre duyarlılığı (tüm olaylar, o değeri içeren bileşimlerin brüt ort.)", ""]
    tum = {p: statistics.fmean(r[0] for r in kos(olaylar, kural_yeni, p)) for p in izgara}
    for idx, ad in enumerate(
        [
            "F taban %",
            "k × ATR1m",
            "f_lo (büyük kârda geri verme payı)",
            "g1 (daralmanın bittiği kazanç %)",
            "S silahlanma öncesi stop",
        ]
    ):
        deg = sorted({p[idx] for p in izgara}, key=str)
        L.append(
            f"- {ad}: "
            + " · ".join(f"{d} → {statistics.fmean(v for p, v in tum.items() if p[idx] == d):+.2f}%" for d in deg)
        )
    OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
