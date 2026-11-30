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
    monkeypatch.setattr(auto_paper, "_atr_pct_5m_cached", lambda sym, px: atr5)
    return auto_paper._trailing_params(
        "TESTTRY", 100.0, None, {}, 3.0, 0.0, True, 1.0)


def test_legacy_modda_tight_hesaplanmaz(monkeypatch):
    assert auto_paper._tight_trailing_levels("TESTTRY", 100.0) is None
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "legacy", raising=False)
    assert auto_paper._tight_trailing_levels("TESTTRY", 100.0) is None


def test_shadow_modu_davranisi_degistirmez(monkeypatch):
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "legacy", raising=False)
    monkeypatch.setattr(auto_paper, "_atr_pct_5m_cached", lambda s, p: 1.2)
    legacy = auto_paper._trailing_params("TESTTRY", 100.0, None, {}, 3.0, 0.0, True, 1.0)

    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "shadow", raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})
    shadow = auto_paper._trailing_params("TESTTRY", 100.0, None, {}, 3.0, 0.0, True, 1.0)

    assert shadow == legacy  # shadow yalnız loglar


def test_atr_tight_mesafe_atr5e_gore_olceklenir(monkeypatch):
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ACTIVATE_PCT", 0.5, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ATR_MULT", 0.5, raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})

    trigger, gap = _params(monkeypatch, "atr_tight", 1.2)
    assert gap == pytest.approx(0.6, abs=0.001)  # 1,2 × 0,5
    assert trigger == pytest.approx(0.7)         # max(0,5 ; gap+0,1)

    trigger, gap = _params(monkeypatch, "atr_tight", 4.0)
    assert gap == pytest.approx(2.0, abs=0.001)  # yüksek oynaklıkta genişler
    assert trigger == pytest.approx(2.1)         # tetik daima mesafeden büyük


def test_atr_tight_dar_ve_genis_sinirlar(monkeypatch):
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ATR_MULT", 0.5, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_GAP_MIN_PCT", 0.15, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_GAP_MAX_PCT", 3.0, raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})

    _, gap = _params(monkeypatch, "atr_tight", 0.1)   # çok sakin
    assert gap == pytest.approx(0.15)
    _, gap = _params(monkeypatch, "atr_tight", 40.0)  # çok çılgın
    assert gap == pytest.approx(3.0)


def test_tetik_her_zaman_mesafeden_buyuk(monkeypatch):
    """Aktivasyon anında stop girişin altına düşmemeli (kârı zarara çevirmemeli)."""
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_ACTIVATE_PCT", 0.5, raising=False)
    monkeypatch.setattr(config, "AUTO_PAPER_TIGHT_TRAIL_GAP_MAX_PCT", 3.0, raising=False)
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})
    trigger, gap = _params(monkeypatch, "atr_tight", 12.0)  # gap 3,0'a tavanlanır
    assert trigger > gap
    assert trigger == pytest.approx(3.1)


def test_atr_okunamazsa_guvenli_taban(monkeypatch):
    monkeypatch.setattr(auto_paper, "_SHADOW_LOG_TS", {})
    trigger, gap = _params(monkeypatch, "atr_tight", None)
    assert gap == pytest.approx(0.35)
    assert trigger == pytest.approx(0.5)


def test_profilli_islem_etkilenmez(monkeypatch):
    """MA BUY H4 gibi profil işlemleri kendi seviyelerini korur."""
    monkeypatch.setattr(config, "AUTO_PAPER_EXIT_MODE", "atr_tight", raising=False)
    monkeypatch.setattr(auto_paper, "_atr_pct_5m_cached", lambda s, p: 1.0)
    profile = {"trailing_trigger_pct": 2.0, "trailing_gap_pct": 6.0, "trailing": True}
    assert auto_paper._trailing_params("TESTTRY", 100.0, profile, {}, 3.0, 0.0, True, 1.0) == (2.0, 6.0)
