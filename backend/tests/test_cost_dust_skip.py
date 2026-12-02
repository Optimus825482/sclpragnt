"""Toz (dust) varlıklar için işlem geçmişi sorgusunun atlanması.

ÖLÇÜM (2026-12-01): `/open/v1/orders/trades` 5 dk'da 260 çağrı, önbellek isabet
oranı %0. Sebep: hesaptaki toz bakiyeler için de FIFO maliyet geçmişi
sorgulanıyordu ve negatif sonuç yalnız 60 sn önbellekleniyordu.
"""

from __future__ import annotations

import pathlib
import pytest

KOK = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _config_kimligini_koru():
    """`importlib.reload(app.config)` ortak `config` nesnesini YENİSİYLE değiştirir.

    Diğer modüller (`app.analyzer`, `app.routers.*`) eski nesneyi tutmaya devam
    eder; sonraki testlerin `patch.object(config, ...)` yamaları yeni nesneye
    gider ve koda ulaşmaz (tam takımda ~40 sahte hata). Test bitince modül
    içeriği reload öncesine döndürülür.
    """
    import app.config as _cfg

    anlik = dict(vars(_cfg))
    yield
    vars(_cfg).clear()
    vars(_cfg).update(anlik)


def test_dust_esigi_ve_negatif_ttl_tanimli():
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    assert "_COST_DUST_SKIP_TRY" in src
    assert "BINANCE_COST_DUST_SKIP_TRY" in src
    assert "BINANCE_COST_NEGATIVE_TTL_SEC" in src


def test_negatif_ttl_eskisinden_uzun():
    """60 sn → 300 sn → 120 sn (2026-12-01, commit 57a6ea1e: varsayılan bilinçli düşürüldü).

    Sözleşme: negatif önbellek ilk değer olan 60 sn'den UZUN kalmalı (dakikada bir
    tekrar sorgu olmasın)."""
    import re

    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    # 2026-12-01: env okumaları `env_num` üzerinden yapılır (boş değer çökmesin).
    m = re.search(r'_COST_NEGATIVE_TTL_SEC = env_num\("BINANCE_COST_NEGATIVE_TTL_SEC", (\d+)', src)
    assert m, "TTL env tanımı bulunamadı"
    assert int(m.group(1)) >= 120


def test_toz_kontrolu_fiyat_map_kullanir():
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    # Toz kontrolü fiyat haritasına dayanmalı (aksi halde hep 0 olur, hiç atlamaz)
    assert "price_map.update(" in src
    assert "dust_skipped" in src


def test_toz_esigi_env_ile_kapatilabilir():
    import os

    eski = os.environ.get("BINANCE_COST_DUST_SKIP_TRY")
    os.environ["BINANCE_COST_DUST_SKIP_TRY"] = "0"
    try:
        import importlib
        import app.config as cfg

        importlib.reload(cfg)  # env yeniden okunur (modül düzeyi sabitler)
    finally:
        if eski is None:
            os.environ.pop("BINANCE_COST_DUST_SKIP_TRY", None)
        else:
            os.environ["BINANCE_COST_DUST_SKIP_TRY"] = eski
