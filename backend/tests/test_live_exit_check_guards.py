"""live_exit_check.py — girişe dayalı tepe/K-Z/koruma ve kilit düzeltmesi (2026-12-02).

Kullanıcı: "işlemlerden ne zaman çıkmam gerektiğini tespit etmeye çalışıyorum,
daha iyi nasıl olabilir". Bulunan kusurlar:
  * kilit ÇIK anındaki FİYATA kuruluyordu → tek kademe yukarı = "yeni tepe" (zıplama)
  * tepe, girişten ÖNCEKİ 15 dk tepesiyle tohumlanıyordu
  * K/Z orta fiyattan ve komisyonsuzdu
  * --turbo'da tek turluk sıçrama 30 sn'lik ısrarı sıfırlıyordu
"""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

KAYNAK = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "live_exit_check.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("lec_guards", KAYNAK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_tepe_giristen_onceki_tepeyi_saymaz(mod):
    # (ms, tepe, dip): eski tepe 0.760 → 0.735'e düşüş → 0.738'den giriş → 0.741
    bars = [(1, 0.760, 0.750), (2, 0.752, 0.736), (3, 0.739, 0.735), (4, 0.741, 0.739), (5, 0.740, 0.739)]
    assert mod.peak_since_entry(bars, 0.738) == 0.741


def test_tepe_fiyat_girisin_altindayken(mod):
    bars = [(1, 0.760, 0.750), (2, 0.741, 0.737), (3, 0.737, 0.734), (4, 0.736, 0.734)]
    assert mod.peak_since_entry(bars, 0.738) == 0.741


def test_tepe_bosluklu_gecis_ve_bulunamama(mod):
    # Hiçbir mum girişi içermiyor ama taraf değişiyor → yalnız yeni taraf sayılır
    assert mod.peak_since_entry([(1, 0.730, 0.720), (2, 0.745, 0.740)], 0.738) == 0.745
    # Pencerede girişe hiç dokunulmamış → None (çağıran 15 dk tepesine düşer)
    assert mod.peak_since_entry([(1, 0.80, 0.79), (2, 0.81, 0.80)], 0.738) is None
    assert mod.peak_since_entry([], 0.738) is None
    assert mod.peak_since_entry([(1, 1.0, 0.9)], None) is None


def test_net_kz_bid_ve_komisyon(mod):
    # Giriş fiyatından satış: iki bacak komisyon kadar ekside
    assert mod.net_pnl_pct(0.738, 0.738, 0.1125) == pytest.approx(-0.2247, abs=1e-3)
    assert mod.net_pnl_pct(0.738, None, 0.1125) is None
    be = mod.breakeven_price(0.738, 0.1125)
    assert mod.net_pnl_pct(be, 0.738, 0.1125) == pytest.approx(0.0, abs=1e-9)


def test_giris_korumasi(mod):
    g = mod.entry_guard
    assert g(-0.5, 0.2, 0.0, 0.0) is None  # varsayılan: kapalı
    assert g(None, None, 1.0, 1.0) is None  # giriş yok
    assert g(-1.01, 0.0, 1.0, 0.0)[0] == "ÇIK"  # zarar kes
    assert g(-0.99, 0.0, 1.0, 0.0) is None
    assert g(-0.01, 1.5, 0.0, 1.0)[0] == "ÇIK"  # başabaş kilidi
    assert g(-0.01, 0.9, 0.0, 1.0) is None  # tepe eşiği hiç görmedi
    assert g(0.30, 1.5, 0.0, 1.0) is None  # hâlâ kârda


def test_cikis_seviyesi_kuralla_tutarli(mod):
    r = {"price": 0.735, "atr": 0.0}
    thr = mod.retreat_threshold_pct(r)
    assert thr == mod.MIN_RETREAT_PCT
    lvl, sert = mod.exit_levels(0.741, thr)
    # Seviyede kuralın kendi ölçüsü (tepe−p)/p tam eşiğe eşit olmalı
    assert (0.741 - lvl) / lvl * 100 == pytest.approx(thr)
    assert (0.741 - sert) / sert * 100 == pytest.approx(mod.HARD_RETREAT_PCT)


def test_kilit_oturum_tepesine_kurulur():
    m = KAYNAK.read_text(encoding="utf-8")
    assert '_LATCH[sym] = r["price"]' not in m, "kilit ÇIK anındaki fiyata kurulmamalı"
    assert "_LATCH[sym] = session_peak" in m


def test_tek_turluk_sicrama_israri_sifirlamaz():
    m = KAYNAK.read_text(encoding="utf-8")
    assert "MISS_TOL_SEC = 6.0" in m
    assert "simdi - _LAST_HIT.get(sym, 0.0) <= MISS_TOL_SEC" in m
