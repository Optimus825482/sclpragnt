"""Sunucu çıkış sinyali: ısrar SÜRESİ + kapanan pozisyon durumu (2026-12-02).

Kullanıcı: "Binance TR sayfasındaki de düzeltir misin". Bulunan kusurlar:
  * ısrar yalnız TUR sayıyordu; döngü 5 sn'ye inince 2 tur = 10 sn (ölçülen 30 sn)
  * tepe/kilit durumu pozisyon kapanınca silinmiyordu → yeni pozisyona miras
  * DB'den tepe tohumu son 12 saatteki ESKİ işlemin tepesini alabiliyordu
"""

from __future__ import annotations

import pathlib

from app import exit_signals as es

KOK = pathlib.Path(__file__).resolve().parents[1]
MAIN = (KOK / "app" / "main.py").read_text(encoding="utf-8")
CFG = (KOK / "app" / "config.py").read_text(encoding="utf-8")

CIK = {"decision": "CIK", "reason": "geri çekilme", "dd_pct": 2.0, "thr_pct": 1.2}
TUT = {"decision": "TUT", "reason": "eşik altı", "dd_pct": 0.3, "thr_pct": 1.2}


def _kos(seri, **kw):
    """(zaman, sonuç) dizisini uygula; her adımın kararını döndür."""
    st: dict = {}
    return [es.apply_persistence(res, st, 100.0, t, **kw)["decision"] for t, res in seri], st


def test_iki_tur_10_saniye_artik_yetmez():
    kararlar, st = _kos([(0, CIK), (5, CIK), (10, CIK)])
    assert kararlar == ["TUT", "TUT", "TUT"], "5 sn'lik turda 10 sn'de CIK verilmemeli"
    assert "latch" not in st


def test_otuz_saniye_surunce_cik_ve_kilit():
    seri = [(t, CIK) for t in range(0, 35, 5)]
    kararlar, st = _kos(seri)
    assert kararlar[:-1] == ["TUT"] * 6 and kararlar[-1] == "CIK"
    assert st["latch"] == 100.0


def test_tek_tur_kacirma_israri_sifirlamaz():
    seri = [(0, CIK), (5, CIK), (10, TUT), (15, CIK), (20, CIK), (25, CIK), (30, CIK)]
    kararlar, _ = _kos(seri, miss_tol_sec=7.5)
    assert kararlar[-1] == "CIK"


def test_uzun_kacirma_israri_sifirlar():
    seri = [(0, CIK), (5, CIK), (10, TUT), (15, TUT), (20, TUT), (25, CIK), (30, CIK)]
    kararlar, st = _kos(seri, miss_tol_sec=7.5)
    assert kararlar[-1] == "TUT"
    assert st["first_ts"] == 25


def test_kilit_yalniz_yeni_tepede_acilir():
    st = {"latch": 100.0}
    assert es.apply_persistence(TUT, st, 100.0, 50)["decision"] == "CIK"
    r = es.apply_persistence(TUT, st, 100.5, 55)
    assert r["decision"] == "TUT" and "kilit açıldı" in r["reason"]
    assert st == {}


def test_kilit_toparlanmada_acilir():
    """Fiyat tepeye yakın (%0.6 içi) toparlanıp 3 tur + 15sn TUT kalırsa kilit açılmalı."""
    st = {"latch": 100.0}
    assert es.apply_persistence(TUT, st, 100.0, 10)["decision"] == "CIK"
    assert es.apply_persistence(TUT, st, 100.0, 18)["decision"] == "CIK"
    r = es.apply_persistence(TUT, st, 100.0, 26)
    assert r["decision"] == "TUT" and "kilit açıldı" in r["reason"]
    assert st == {}


def test_olculen_15sn_tur_davranisi_korunur():
    """15 sn'lik turda eski kural: 2 ardışık tetik = CIK; arada kaçırma sıfırlar."""
    assert _kos([(0, CIK), (15, CIK), (30, CIK)])[0][-1] == "CIK"
    assert _kos([(0, CIK), (15, TUT), (30, CIK)])[0][-1] == "TUT"


def test_siradaki_seviye_notu():
    assert es.next_level_note(dict(TUT), 0.769) == f"eşik fiyatı {0.769 / 1.012:.6g}"
    ustu = dict(TUT, dd_pct=2.0)
    assert es.next_level_note(ustu, 0.769) == f"sert çıkış {0.769 / 1.05:.6g}"
    assert es.next_level_note(dict(CIK), 0.769) == ""
    assert es.next_level_note(dict(TUT), 0.0) == ""


def test_decide_esigi_dondurur():
    res = es.decide(es.Snapshot(price=100, peak_price=100.5), {"drivers": []})
    assert res["thr_pct"] == 1.2


def test_dongu_yeni_kurali_kullanir():
    assert "exit_signals.apply_persistence(" in MAIN
    assert 'getattr(config, "EXIT_SIGNAL_PERSIST_SEC", 30.0)' in MAIN
    assert 'EXIT_SIGNAL_PERSIST_SEC = env_num("EXIT_SIGNAL_PERSIST_SEC", 30.0)' in CFG
    assert "_EXIT_SIGNAL_STREAK" not in MAIN and "_EXIT_SIGNAL_LATCH" not in MAIN


def test_kapanan_pozisyon_durumu_silinir():
    assert "def exit_signal_forget_closed(" in MAIN
    i = MAIN.index("async def exit_signal_loop")
    blok = MAIN[i : i + 15000]
    assert "exit_signal_forget_closed(" in blok
    # Tepe tohumu yalnız AYNI pozisyonun (ortalama maliyet) kayıtlarından
    assert "abs(entry_price - %s) <= %s" in blok
