"""Sıkı ATR(5m) trailing çıkış modu testleri.

Kanıt kaynağı: `scripts/exit_policy_backtest.py` (2086 gerçek giriş, 43 politika).
Kazanan `ROLL0.5x_act0.5` → +%0,473/işlem, kazanma %64,8, CI [+0,343, +0,608].
Bu testler modun **davranışını** sabitler: legacy moda dokunmadığını, shadow
modun yalnız logladığını, atr_tight modun ATR(5m)'e göre mesafe ürettiğini.
"""

from __future__ import annotations

import pytest

from app.config import config
from app.routers import auto_paper


def _params(monkeypatch, mode: str, atr5: float | None):
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", mode, raising=False)
    monkeypatch.setattr(auto_paper, "_trail_atr_pct_cached", lambda sym, px, tf="1m": atr5)
    return auto_paper._trailing_params(
        "TESTTRY", 100.0, None, {}, 3.0, 0.0, True, 1.0)


def test_legacy_modda_tight_hesaplanmaz(monkeypatch):
    assert auto_paper._tight_trailing_levels("TESTTRY", 100.0) is None
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "legacy", raising=False)
    assert auto_paper._tight_trailing_levels("TESTTRY", 100.0) is None


def test_shadow_modu_davranisi_degistirmez(monkeypatch):
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "legacy", raising=False)
    monkeypatch.setattr(auto_paper, "_trail_atr_pct_cached", lambda s, p, tf="1m": 1.2)
    legacy = auto_paper._trailing_params("TESTTRY", 100.0, None, {}, 3.0, 0.0, True, 1.0)

    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "shadow", raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})
    shadow = auto_paper._trailing_params("TESTTRY", 100.0, None, {}, 3.0, 0.0, True, 1.0)

    assert shadow == legacy  # shadow yalnız loglar


def test_atr_tight_mesafe_atr5e_gore_olceklenir(monkeypatch):
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ACTIVATE_PCT", 0.5, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ATR_MULT", 0.3, raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})

    trigger, gap = _params(monkeypatch, "atr_tight", 1.2)
    assert gap == pytest.approx(0.36, abs=0.001)  # 1,2 × 0,3
    assert trigger == pytest.approx(0.5)          # tetik tabanı

    trigger, gap = _params(monkeypatch, "atr_tight", 4.0)
    assert gap == pytest.approx(1.2, abs=0.001)   # yüksek oynaklıkta genişler
    assert trigger == pytest.approx(1.3)          # tetik daima mesafeden büyük


def test_atr_tight_dar_ve_genis_sinirlar(monkeypatch):
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ATR_MULT", 0.3, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_GAP_MIN_PCT", 0.1, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_GAP_MAX_PCT", 2.0, raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})

    _, gap = _params(monkeypatch, "atr_tight", 0.1)   # çok sakin
    assert gap == pytest.approx(0.1)
    _, gap = _params(monkeypatch, "atr_tight", 40.0)  # çok çılgın
    assert gap == pytest.approx(2.0)


def test_tetik_her_zaman_mesafeden_buyuk(monkeypatch):
    """Aktivasyon anında stop girişin altına düşmemeli (kârı zarara çevirmemeli)."""
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ACTIVATE_PCT", 0.5, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_GAP_MAX_PCT", 2.0, raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})
    trigger, gap = _params(monkeypatch, "atr_tight", 12.0)  # gap 2,0'a tavanlanır
    assert trigger > gap
    assert trigger == pytest.approx(2.1)


def test_atr_okunamazsa_guvenli_taban(monkeypatch):
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})
    trigger, gap = _params(monkeypatch, "atr_tight", None)
    assert gap == pytest.approx(0.35)
    assert trigger == pytest.approx(0.5)


def test_profilli_islem_etkilenmez(monkeypatch):
    """MA BUY H4 gibi profil işlemleri kendi seviyelerini korur."""
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "atr_tight", raising=False)
    monkeypatch.setattr(auto_paper, "_trail_atr_pct_cached", lambda s, p, tf="1m": 1.0)
    profile = {"trailing_trigger_pct": 2.0, "trailing_gap_pct": 6.0, "trailing": True}
    assert auto_paper._trailing_params("TESTTRY", 100.0, profile, {}, 3.0, 0.0, True, 1.0) == (2.0, 6.0)


# ---------------------------------------------------------------------------
# Sürücü tükenişi katmanı (exit_driver_decay.py ölçümü: +0,17 puan/işlem)
# ---------------------------------------------------------------------------
def _fake_status(**over):
    st = {"data_ready": True, "depth_imbalance": 0.05,
          "trade_flow": {"trade_imbalance": 0.6, "cvd_try": 1500.0,
                         "whale_buys": 2, "whale_sells": 0}}
    st.update(over)
    return st


def _patch_market(monkeypatch, status, highs):
    class _M:
        @staticmethod
        def liquidity_status(*a, **k):
            return status

        @staticmethod
        def get_ut_kline(*a, **k):
            return {"highs": highs}
    monkeypatch.setattr(auto_paper, "market", _M)


def test_tukenis_karsiz_pozisyonda_tetiklenmez(monkeypatch):
    _patch_market(monkeypatch, _fake_status(depth_imbalance=-0.9), [1, 2, 3, 4, 5, 6])
    fired, detail = auto_paper._decay_exit_signal("TESTTRY", 0.3, 100.0)
    assert fired is False and detail == "kâr<0.5"


def test_tukenis_saglikli_akisda_tetiklenmez(monkeypatch):
    # fiyat yükseliyor, akış alıcıda
    _patch_market(monkeypatch, _fake_status(), [1, 2, 3, 4, 5, 10])
    fired, detail = auto_paper._decay_exit_signal("TESTTRY", 2.0, 100.0)
    assert fired is False
    assert "skor=0" in detail


def test_tukenis_surucu_bozulmasi_ve_duraklama_ile_tetiklenir(monkeypatch):
    weak = _fake_status(depth_imbalance=-0.35,
                        trade_flow={"trade_imbalance": 0.2, "cvd_try": -900.0,
                                    "whale_buys": 0, "whale_sells": 3})
    # son 5 barın tepesi önceki 10 barın tepesinin altında → duraklama
    _patch_market(monkeypatch, weak, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 7, 7.5, 7.2, 7.4, 7.1, 7.2])
    fired, detail = auto_paper._decay_exit_signal("TESTTRY", 2.5, 100.0)
    assert fired is True
    assert "duraklama=True" in detail


def test_tukenis_duraklama_yoksa_bekler(monkeypatch):
    weak = _fake_status(depth_imbalance=-0.35,
                        trade_flow={"trade_imbalance": 0.2, "cvd_try": -900.0,
                                    "whale_buys": 0, "whale_sells": 3})
    # yeni tepe geliyor → trend sürüyor, çıkış yok
    _patch_market(monkeypatch, weak, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16])
    fired, _ = auto_paper._decay_exit_signal("TESTTRY", 2.5, 100.0)
    assert fired is False


def test_tukenis_veri_yoksa_guvenli(monkeypatch):
    _patch_market(monkeypatch, {"data_ready": False}, [1, 2, 3, 4, 5, 6])
    fired, detail = auto_paper._decay_exit_signal("TESTTRY", 3.0, 100.0)
    assert fired is False and detail == "veri yok"
