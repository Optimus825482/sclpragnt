"""LOG_LEVEL toleransı (2026-12-01 canlı hata: 'warn' → ValueError).

İşçi, `LOG_LEVEL=warn` ile daha ilk satırda ölüyordu:
  ValueError: Unknown level: 'warn'
Python logging yalnızca tam adları kabul eder; compose'daki değer ne olursa
olsun işçi ayağa kalkmalı.
"""

from __future__ import annotations

import importlib.util
import logging
import pathlib

import pytest

YOL = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "hft_inline_worker.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("hft_worker_test", YOL)
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("raw,beklenen", [
    ("warn", logging.WARNING),
    ("WARNING", logging.WARNING),
    ("info", logging.INFO),
    ("debug", logging.DEBUG),
    ("error", logging.ERROR),
    ("critical", logging.CRITICAL),
    ("trace", logging.DEBUG),
    ("", logging.INFO),
    ("saçma-değer", logging.INFO),
])
def test_log_level_toleransli(mod, monkeypatch, raw, beklenen):
    monkeypatch.setenv("LOG_LEVEL", raw)
    assert mod.log_level() == beklenen


def test_log_level_tanimsizsa_info(mod, monkeypatch):
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    assert mod.log_level() == logging.INFO


def test_basic_config_warn_ile_patlamaz(mod, monkeypatch):
    """Gerçek hata yolu: basicConfig(level=log_level()) hata vermemeli."""
    monkeypatch.setenv("LOG_LEVEL", "warn")
    logging.basicConfig(level=mod.log_level())  # ValueError fırlatmamalı


def test_yapilandirma_eksikse_cikmaz_bekler():
    """2026-12-01 canlı: konteyner `Restarting (0)` döngüsündeydi.

    Sebep: yapılandırma eksikliğinde `return` → konteyner kapanıyor, Docker
    yeniden başlatıyor, loglar kayboluyor. Artık bekler, hata görünür kalır.
    """
    src = YOL.read_text(encoding="utf-8")
    govde = src.split("def _bekle_kapali", 1)[1].split("def main", 1)[0]
    assert "while True" in govde and "sleep" in govde
    # Eksik yapılandırma yolları artık `return` DEĞİL, bekleme çağırmalı.
    main_govde = src.split("def main", 1)[1]
    # pyarrow yok / HFT_WORKER_ENABLED=false → bekle (2026-12-01: api_key artık
    # engel değil, ücretsiz katmanla devam edilir)
    assert main_govde.count("_bekle_kapali()") >= 2


def test_bekle_kapali_fonksiyonu_var(mod):
    assert callable(mod._bekle_kapali)
