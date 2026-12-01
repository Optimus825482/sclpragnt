"""CVD'yi NEYİN daha iyi desteklediğini ÖLÇER (hipotez değil, veri).

Soru (Erkan): "Düşüşler CVD miktarıyla doğru orantılı gidiyor; bunu neyle daha
iyi destekleyebiliriz?"

Yöntem — Binance TR 1m klines'tan türetilen aday göstergeler:
  kline[9] = taker ALIM hacmi (base), kline[5] = toplam hacim (base)
  → dakikalık net taker akışı (CVD proxy) = (2*alim - toplam) * close  [TRY]

Olay tanımı (üretim kuralıyla aynı):
  * tepe: son 30 dk içinde >=%2 yükseliş yapan pencerenin en yükseği
  * geri çekilme: tepeden >=%0.8 düşen İLK dakika
  * etiket (45 dk sonra):
      TEPE      = yeni zirve YOK ve >=%2 daha derin düşüş var
      DUZELTME  = yeni zirve geldi

Her aday özellik için Youden J = duyarlılık + özgüllük - 1 hesaplanır;
sonra CVD ile BİRLİKTE (oy toplamı) kombinasyonların J'si ölçülür.
Çıktı: reports/cvd_support.md
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.request
from pathlib import Path

BASE = "https://api.binance.me/api/v3"
OUT = Path(__file__).resolve().parents[1] / "reports" / "cvd_support.md"

RUN_UP_PCT = 2.0        # tepe öncesi yükseliş eşiği
RETREAT_PCT = 0.8       # geri çekilme eşiği (üretim kuralıyla aynı)
HORIZON_MIN = 45        # etiket ufku
DEEP_PCT = 2.0          # "daha derin düşüş" eşiği

FEATURES = ("cvd5", "cvd15", "cvd_accel", "taker5", "vol_dry", "wick",
            "vwap_dist", "retr_speed")
YUKARI = ("cvd5", "cvd15", "cvd_accel", "retr_speed")   # büyük değer = tepe riski


def api(path: str, **q) -> list:
    url = f"{BASE}{path}?" + "&".join(f"{k}={v}" for k, v in q.items())
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=25) as r:
                return json.load(r)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))
    return []


def klines(symbol: str, days: int) -> list[tuple]:
    """(open_ms, high, low, close, quote_volume, taker_buy_quote) listesi."""
    end = int(time.time() // 60 * 60 * 1000)
    out: list[tuple] = []
    need = days * 1440
    while len(out) < need:
        batch = api("/klines", symbol=symbol, interval="1m", limit=1000, endTime=end)
        if not batch:
            break
        out = [(int(k[0]), float(k[2]), float(k[3]), float(k[4]),
                float(k[7]), float(k[10])) for k in batch] + out
        end = int(batch[0][0]) - 1
        if len(batch) < 1000:
            break
        time.sleep(0.12)
    return out[-need:]


def feats(rows: list[tuple], i: int, peak: float) -> dict | None:
    """Geri çekilme dakikasındaki aday göstergeler (hepsi boyutsuz)."""
    if i < 65:
        return None
    win = rows[i - 60:i + 1]
    qvs = [r[4] for r in win]
    net = [(2 * r[5] - r[4]) for r in win]          # TRY net taker akışı
    avg_qv = statistics.fmean(qvs) or 1.0
    qv60 = sum(qvs) or 1.0
    vwap = sum(r[3] * r[4] for r in win) / qv60
    cvd5 = sum(net[-5:]) / avg_qv
    cvd_prev5 = sum(net[-10:-5]) / avg_qv
    wick = statistics.fmean([(r[1] - r[3]) / max(1e-12, r[1] - r[2]) for r in win[-3:]])
    return {
        "cvd5": cvd5,
        "cvd15": sum(net[-15:]) / avg_qv,
        "cvd_accel": cvd5 - cvd_prev5,
        "taker5": sum(r[5] for r in win[-5:]) / (sum(qvs[-5:]) or 1.0),
        "vol_dry": (sum(qvs[-5:]) / 5) / avg_qv,
        "wick": wick,
        "vwap_dist": (rows[i][3] - vwap) / vwap * 100 if vwap else 0.0,
        "retr_speed": (peak - rows[i][3]) / peak * 100,
    }


def events(rows: list[tuple]) -> list[tuple[dict, int]]:
    """(özellikler, etiket) listesi. etiket: 1=TEPE, 0=DUZELTME."""
    high = [r[1] for r in rows]
    low = [r[2] for r in rows]
    close = [r[3] for r in rows]
    n = len(rows)
    out: list[tuple[dict, int]] = []
    i = 30
    while i < n - HORIZON_MIN - 1:
        peak = max(high[i - 30:i + 1])
        base = min(low[i - 30:i + 1])
        if base <= 0 or (peak / base - 1) * 100 < RUN_UP_PCT:
            i += 1
            continue
        k = i + 1
        while k < n and close[k] > peak * (1 - RETREAT_PCT / 100):
            k += 1
        if k >= n - HORIZON_MIN - 1:
            break
        f = feats(rows, k, peak)
        if f is None:
            i = k
            continue
        after_h = high[k:k + HORIZON_MIN]
        after_l = low[k:k + HORIZON_MIN]
        yeni_zirve = max(after_h) >= peak
        derin = min(after_l) <= peak * (1 - DEEP_PCT / 100)
        y = 1 if (derin and not yeni_zirve) else 0
        out.append((f, y))
        i = k + HORIZON_MIN
    return out


def youden(samples: list[tuple[dict, int]], ad: str) -> tuple[float, float, float]:
    """En iyi eşik için (J, eşik, TEPE yakalama oranı)."""
    yon = ">" if ad in YUKARI else "<"
    vals = sorted({round(s[0][ad], 6) for s in samples})
    best = (-1.0, 0.0, 0.0)
    for thr in vals:
        tp = fp = fn = tn = 0
        for f, y in samples:
            v = f[ad]
            hit = v > thr if yon == ">" else v < thr
            if y:
                tp += hit
                fn += not hit
            else:
                fp += hit
                tn += not hit
        tpr = tp / (tp + fn) if tp + fn else 0.0
        fpr = fp / (fp + tn) if fp + tn else 0.0
        if tpr - fpr > best[0]:
            best = (tpr - fpr, thr, tpr)
    return best


def oy_j(samples: list[tuple[dict, int]], esikler: dict[str, float],
         en_az: int = 1) -> tuple[float, float]:
    """Verilen eşiklerle oy toplamı kuralı için (J, yakalama)."""
    tp = fp = fn = tn = 0
    for f, y in samples:
        oy = 0
        for ad, thr in esikler.items():
            oy += int(f[ad] > thr) if ad in YUKARI else int(f[ad] < thr)
        hit = oy >= en_az
        if y:
            tp += hit
            fn += not hit
        else:
            fp += hit
            tn += not hit
    tpr = tp / (tp + fn) if tp + fn else 0.0
    fpr = fp / (fp + tn) if fp + tn else 0.0
    return tpr - fpr, tpr


def rapor(semboller: dict[str, list[tuple]]) -> str:
    hepsi = [s for ev in semboller.values() for s in ev]
    n = len(hepsi)
    tepe = sum(y for _, y in hepsi)
    esikler: dict[str, float] = {}
    tek: dict[str, float] = {}
    for ad in FEATURES:
        j, thr, _cov = youden(hepsi, ad)
        esikler[ad] = thr
        tek[ad] = j

    NL = chr(10)
    L = [f"# CVD'yi ne destekler? (olcum){NL}",
         f"- Semboller: {', '.join(semboller)}",
         f"- Olay: {n} · TEPE {tepe} (%{100 * tepe / max(1, n):.1f}) · "
         f"DUZELTME {n - tepe}",
         f"- Kural: yukselis >={RUN_UP_PCT}% · geri cekilme >={RETREAT_PCT}% · "
         f"ufuk {HORIZON_MIN} dk · derin dusus >={DEEP_PCT}%{NL}",
         f"## Tek basina (Youden J · esik · TEPE yakalama){NL}",
         "| Ozellik | J | esik | yakalama |",
         "|---|---|---|---|"]
    for ad in FEATURES:
        j, thr, cov = youden(hepsi, ad)
        yon = ">" if ad in YUKARI else "<"
        L.append(f"| {ad} ({yon}) | {j:+.3f} | {thr:.3f} | %{100 * cov:.0f} |")

    L += ["", f"## Ikili kombinasyonlar (oy toplami){NL}",
          "| Kombinasyon | J | yakalama |", "|---|---|---|"]
    ikili = []
    for a in range(len(FEATURES)):
        for b in range(a + 1, len(FEATURES)):
            fa, fb = FEATURES[a], FEATURES[b]
            j, tpr = oy_j(hepsi, {fa: esikler[fa], fb: esikler[fb]})
            ikili.append((j, fa, fb, tpr))
    ikili.sort(reverse=True)
    for j, fa, fb, tpr in ikili[:10]:
        L.append(f"| {fa} + {fb} | {j:+.3f} | %{100 * tpr:.0f} |")

    L += ["", f"## En iyi uclu (ilk 10 ikiliden){NL}",
          "| Kombinasyon | J | yakalama |", "|---|---|---|"]
    uclu = []
    gorulen = set()
    for _j2, fa, fb, _t in ikili[:10]:
        for ek in FEATURES:
            if ek in (fa, fb):
                continue
            anahtar = tuple(sorted((fa, fb, ek)))
            if anahtar in gorulen:
                continue
            gorulen.add(anahtar)
            j, tpr = oy_j(hepsi, {fa: esikler[fa], fb: esikler[fb], ek: esikler[ek]})
            uclu.append((j, fa, fb, ek, tpr))
    uclu.sort(reverse=True)
    for j, fa, fb, ek, tpr in uclu[:6]:
        L.append(f"| {fa} + {fb} + {ek} | {j:+.3f} | %{100 * tpr:.0f} |")

    # VE (AND) kurallari: "geri cekilme + X" birlikte -> erken cikislar azalir mi?
    NL2 = chr(10)
    L += ["", f"## VE kurallari (geri cekilme esigi x destek){NL2}",
          "| Kural | J | TEPE yakalama | yanlis alarm (DUZELTME'de CIK) |",
          "|---|---|---|---|"]

    def ve_kural(esik_retr: float, kosullar: list[tuple[str, float, str]]) -> tuple:
        tp = fp = fn = tn = 0
        for f, y in hepsi:
            ok = f["retr_speed"] >= esik_retr
            for ad, thr, yon in kosullar:
                ok = ok and ((f[ad] > thr) if yon == ">" else (f[ad] < thr))
            if y:
                tp += ok
                fn += not ok
            else:
                fp += ok
                tn += not ok
        tpr = tp / (tp + fn) if tp + fn else 0.0
        fpr = fp / (fp + tn) if fp + tn else 0.0
        return tpr - fpr, tpr, fpr

    for esik in (0.8, 1.0, 1.2, 1.4, 1.6, 2.0):
        j, tpr, fpr = ve_kural(esik, [])
        L.append(f"| retr>={esik:.1f}% (yalniz) | {j:+.3f} | %{100 * tpr:.0f} | %{100 * fpr:.0f} |")
    for esik in (0.8, 1.0, 1.2, 1.4):
        j, tpr, fpr = ve_kural(esik, [("vwap_dist", -0.96, "<")])
        L.append(f"| retr>={esik:.1f}% VE vwap<-0.96% | {j:+.3f} | %{100 * tpr:.0f} | %{100 * fpr:.0f} |")
    for esik in (0.8, 1.2, 1.4):
        j, tpr, fpr = ve_kural(esik, [("taker5", 0.546, "<")])
        L.append(f"| retr>={esik:.1f}% VE taker<0.546 | {j:+.3f} | %{100 * tpr:.0f} | %{100 * fpr:.0f} |")
    for esik in (1.2, 1.4):
        j, tpr, fpr = ve_kural(esik, [("vwap_dist", -0.96, "<"),
                                      ("taker5", 0.546, "<")])
        L.append(f"| retr>={esik:.1f}% VE vwap<0 VE taker<0.55 | {j:+.3f} | "
                 f"%{100 * tpr:.0f} | %{100 * fpr:.0f} |")

    yarim = max(1, n // 2)
    ilk, ikinci = hepsi[:yarim], hepsi[yarim:]
    L += ["", f"## Stabilite (esik 1. yarida secildi, 2. yarida olculdu){NL}",
          "| Kural | J (1. yari) | J (2. yari) |", "|---|---|---|"]
    for ad in FEATURES:
        e = {ad: esikler[ad]}
        j1, _ = oy_j(ilk, e)
        j2, _ = oy_j(ikinci, e)
        L.append(f"| {ad} | {j1:+.3f} | {j2:+.3f} |")
    if uclu:
        jx, fa, fb, ek, _t = uclu[0]
        e = {fa: esikler[fa], fb: esikler[fb], ek: esikler[ek]}
        j1, _ = oy_j(ilk, e)
        j2, _ = oy_j(ikinci, e)
        L.append(f"| **{fa}+{fb}+{ek}** | {j1:+.3f} | {j2:+.3f} |")
    return NL.join(L) + NL


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*", default=None)
    ap.add_argument("--days", type=int, default=14)
    args = ap.parse_args()
    semboller = args.symbols or ["ACETRY", "TRUMPTRY", "BMTTRY", "INITTRY", "MMTTRY"]
    sonuc: dict[str, list[tuple]] = {}
    for sym in semboller:
        t0 = time.time()
        rows = klines(sym, args.days)
        ev = events(rows)
        sonuc[sym] = ev
        oran = 100 * sum(y for _, y in ev) / max(1, len(ev))
        print(f"{sym:10s} mum={len(rows):6d} olay={len(ev):4d} "
              f"tepe=%{oran:.0f} ({time.time() - t0:.0f} sn)", flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(rapor(sonuc), encoding="utf-8")
    print("yazildi:", OUT)


if __name__ == "__main__":
    main()
