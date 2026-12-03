"""Çıkış sinyali motoru testleri (app/exit_signals.py).

Kural seti CryptoHFTData kalibrasyonundan geliyor:
  ACETRY defter −0,10 (J+0,32) · CHIPTRY CVD −10k (J+0,30) · PUMPTRY defter 0
  (J+0,19) · BERATRY CVD −10k (J+0,17) · EULTRY/NILTRY sürücü yok → yalnız fiyat.
"""

from __future__ import annotations

import pytest

from app import exit_signals as E

ACETRY = {"drivers": [{"name": "depth_imbalance", "threshold": -0.1}]}
CHIP = {
    "drivers": [
        {"name": "cvd", "threshold": -10000},
        {"name": "buy_ratio", "threshold": 0.45},
        {"name": "big_net", "threshold": -20000},
    ]
}
PRICE_ONLY = {"drivers": []}


def snap(**kw):
    base = dict(price=4.60, entry_price=4.33, peak_price=4.60, atr_pct=0.4)
    base.update(kw)
    return E.Snapshot(**base)


def test_geri_cekilme_yoksa_tut():
    r = E.decide(snap(depth_imbalance=-0.9), ACETRY)
    assert r["decision"] == "TUT"


def test_geri_cekilme_ve_defter_bozuksa_cik():
    # 2026-12-01 ölçümü: taban %0,8 → %1,2 (382 olay: J 0.000 → +0.531).
    # eşik = max(0,5×ATR %0,4 ; taban %1,2) = %1,2 → 4,75→4,67 = %1,68 geçer
    r = E.decide(snap(price=4.67, peak_price=4.75, depth_imbalance=-0.30), ACETRY)
    assert r["decision"] == "CIK"
    assert "depth_imbalance" in r["reason"]


def test_kucuk_geri_cekilme_artik_tetiklemez():
    """Ölçüm: 0,5×ATR anında kural 18 karar değişimi üretiyordu → taban %0,8."""
    r = E.decide(snap(price=4.72, peak_price=4.74, depth_imbalance=-0.90), ACETRY)
    assert r["decision"] == "TUT"
    assert "eşik" in r["reason"]


def test_geri_cekilme_var_surucu_saglam_tut():
    """KISMI kaldırıldı: onay yoksa CIK yok, TUT kalır."""
    r = E.decide(snap(price=4.67, peak_price=4.75, depth_imbalance=+0.40), ACETRY)
    assert r["decision"] == "TUT"
    assert "onay" in r["reason"]


def test_chip_uc_surucuden_ikisi_yeterli():
    r = E.decide(snap(price=1.50, peak_price=1.53, atr_pct=1.0, cvd=-20000, buy_ratio=0.60, big_net=-50000), CHIP)
    assert r["decision"] == "CIK"
    assert r["need"] == 2


def test_chip_tek_surucu_gucle_tetikler():
    """Güçlü geri çekilme (>= 1,5×eşik) + en az 1 sürücü bozuk → CIK."""
    r = E.decide(snap(price=1.50, peak_price=1.53, atr_pct=1.0, cvd=-20000, buy_ratio=0.60, big_net=+5000), CHIP)
    assert r["decision"] == "CIK"
    assert r["score"] == 1


def test_chip_tek_surucu_zayif_geri_cekilme_tut():
    r = E.decide(snap(price=1.51, peak_price=1.52, atr_pct=1.0, cvd=-20000, buy_ratio=0.60, big_net=+5000), CHIP)
    assert r["decision"] == "TUT"


def test_surucusuz_profil_yalniz_fiyat():
    """EULTRY/NILTRY: J≈0 → sürücü karara girmez, fiyat tek başına CIK der."""
    r = E.decide(snap(price=2.30, peak_price=2.35, atr_pct=1.0, depth_imbalance=-0.9), PRICE_ONLY)
    assert r["decision"] == "CIK"
    assert r["need"] == 0


def test_atr_yoksa_taban_esik_korur():
    """ATR okunamazsa taban %0,8 yürürlükte: %0,4'lük çekilme tetiklemez."""
    r = E.decide(snap(price=4.70, peak_price=4.72, atr_pct=0.0, depth_imbalance=-0.9), ACETRY)
    assert r["decision"] == "TUT"


def test_kuyruk_kurali():
    assert E.should_enqueue(coverage_minutes=10, window_minutes=180, already_active=False) is True
    assert E.should_enqueue(coverage_minutes=170, window_minutes=180, already_active=False) is False
    assert E.should_enqueue(coverage_minutes=10, window_minutes=180, already_active=True) is False


def test_kuyruk_penceresi():
    start, end = E.queue_window(entry_ts=1_000_000, now_ts=1_007_200, pre_hours=2)
    assert end == 1_007_200
    assert start == 1_000_000 - 7200


def test_isabet_olcumu():
    assert E.score_outcome("CIK", 4.70, 4.60) == "dogru"  # satıştan sonra düştü
    assert E.score_outcome("CIK", 4.70, 4.85) == "erken"  # erken çıktık
    assert E.score_outcome("CIK", 4.70, 4.705) == "notr"
    assert E.score_outcome("TUT", 4.70, 4.75) == "tut_dogru"
    assert E.score_outcome("TUT", 4.70, 4.60) == "tut_gec"
    assert E.score_outcome("CIK", 4.70, None) == "-"


def test_profil_dosyadan_okunur():
    prof = E.profile_from_file("ACETRY")
    assert prof["drivers"], "ACETRY profili dosyada olmalı"
    assert any(d["name"] == "depth_imbalance" for d in prof["drivers"])
    # olmayan sembol → default
    prof2 = E.profile_from_file("ZZZTRY")
    assert prof2["drivers"] == E.DEFAULT_PROFILE["drivers"] or prof2["drivers"] == []


def test_profil_ezme_korumasi():
    """Kısa pencere kalibrasyonu iyi profili ezmemeli (canlı testte görülen risk)."""
    iyi = {"drivers": [{"name": "depth_imbalance", "threshold": -0.1}], "n_tops": 31}
    zayif = {"drivers": [], "n_tops": 12}
    assert E.should_replace_profile(iyi, zayif) is False
    assert E.should_replace_profile(None, zayif) is True
    # belirgin daha fazla örnek → değiştir
    assert E.should_replace_profile(iyi, {"drivers": [], "n_tops": 60}) is True
    # mevcut sürücüsüz, yeni sürücülü → değiştir
    assert E.should_replace_profile({"drivers": [], "n_tops": 40}, iyi) is True


def test_sert_dususte_surucu_onayi_beklenmez():
    """CANLI HATA (2026-12-01, TRUMP): fiyat 54,30 → 46,95 (-%12,68) iken kural
    'TUT (sürücü sağlam)' diyordu; sürücü bozuk olmadığı için çıkış hiç
    tetiklenmiyordu. Sert düşüşte sürücü onayı ARANMAZ."""
    from app.exit_signals import EXIT_SIGNAL_HARD_RETREAT_PCT, Snapshot, decide

    assert EXIT_SIGNAL_HARD_RETREAT_PCT == 5.0
    prof = {"drivers": [{"name": "depth_imbalance", "threshold": -0.10}]}
    # -%12,68 ve sürücü SAĞLAM (defter +0,29 → bozuk değil)
    snap = Snapshot(price=46.95, peak_price=53.76, atr_pct=0.5, depth_imbalance=0.29)
    out = decide(snap, prof)
    assert out["decision"] == "CIK", "sert düşüşte çıkış zorunlu"
    assert "SERT" in out["reason"]


def test_sert_esik_altinda_surucu_kurali_gecerli():
    from app.exit_signals import Snapshot, decide

    prof = {"drivers": [{"name": "depth_imbalance", "threshold": -0.10}]}
    snap = Snapshot(price=53.76, peak_price=54.30, atr_pct=0.5, depth_imbalance=0.29)
    assert decide(snap, prof)["decision"] == "TUT"  # -%1,0, sürücü sağlam


def test_eski_esik_0_8_artik_tetiklemez():
    """ÖLÇÜM (2026-12-01): %0,8 eşiğinin ayrım gücü SIFIR (yanlış alarm %100).

    4,75 → 4,70 = %1,06 geri çekilme: eski tabanla CIK, yeni tabanla (%1,2) TUT.
    """
    r = E.decide(snap(price=4.70, peak_price=4.75, depth_imbalance=-0.90), ACETRY)
    assert r["decision"] == "TUT"
    assert "%1.20" in r["reason"] or "1.20" in r["reason"]


def test_sembolun_olculmus_esigi_acik_parametreyi_EZMEZ():
    """Kusur: canlı döngü 0.8 gönderince `exit_edge=False → 2.5` hiç uygulanmıyordu.

    Artık açık parametre TABAN'dır; sembolün ölçümü daha yüksekse o kullanılır.
    """
    kenarsiz = {
        "drivers": [{"name": "depth_imbalance", "threshold": -0.10}],
        "min_retreat_pct": 0.8,
        "behavior": {"exit_edge": False, "best_retreat_pct": 0.8},
    }
    r = E.decide(snap(price=4.70, peak_price=4.75, depth_imbalance=-0.30), kenarsiz, min_retreat_pct=1.2)
    assert r["decision"] == "TUT"  # 2.5 tabanı uygulanır
    assert "2.5" in r["reason"] or "eşik" in r["reason"]


def test_taban_ile_olculen_esik_birlikte():
    """Ölçülen eşik tabandan BÜYÜKSE o kullanılır (ör. 3.0)."""
    profil = {"drivers": [{"name": "depth_imbalance", "threshold": -0.10}], "min_retreat_pct": 3.0, "behavior": {}}
    r = E.decide(snap(price=4.70, peak_price=4.75, depth_imbalance=-0.90), profil, min_retreat_pct=1.2)
    assert r["decision"] == "TUT"


def test_global_alici_gucluyken_tr_geri_cekilmesini_frenler():
    """TR'de lokal kâr satışı varken Global Spot TBR >= 0.60 ise sahte CIK yerine TUT dönmeli."""
    r = E.decide(
        snap(price=4.67, peak_price=4.75, depth_imbalance=-0.30, global_tbr=0.72),
        ACETRY,
    )
    assert r["decision"] == "TUT"
    assert "erken çıkış engellendi" in r["reason"]


def test_vadeli_tukenisi_kardayken_cikis_verir():
    """Tepe +%1.5+ kâr sonrası dd >= %1.2 iken futures_bsr < 0.80 ve global zayıfsa CIK vermeli."""
    r = E.decide(
        snap(price=5.08, entry_price=4.80, peak_price=5.15, depth_imbalance=0.20, futures_bsr=0.65, global_tbr=0.40),
        ACETRY,
    )
    assert r["decision"] == "CIK"
    assert "alıcı bitti" in r["reason"]

    # Global alıcı güçlüyken (%58) ve ufak nefes almada (%0.97) erken CIK vermemeli
    r_hold = E.decide(
        snap(price=5.10, entry_price=4.80, peak_price=5.15, depth_imbalance=0.20, futures_bsr=0.65, global_tbr=0.58),
        ACETRY,
    )
    assert r_hold["decision"] == "TUT"


def test_basabas_kar_korumasi_c2_runner():
    """Tepe +%1.5+ kâr gördükten sonra fiyat maliyete dönerse başabaş koruması CIK vermeli."""
    r = E.decide(
        snap(price=5.005, entry_price=5.00, peak_price=5.10, depth_imbalance=0.30),
        ACETRY,
    )
    assert r["decision"] == "CIK"
    assert "başabaş" in r["reason"]


def test_ust_fitil_reddi_ek_surucu_olur():
    """Çift tepe uzun üst fitil reddi (upper_wick_ratio >= 0.55) geri çekilmede sürücü olarak sayılır."""
    r = E.decide(
        snap(price=4.67, peak_price=4.75, depth_imbalance=0.20, upper_wick_ratio=0.68),
        ACETRY,
    )
    assert r["decision"] == "CIK"
    assert "üstten satış fitili" in r["reason"]
