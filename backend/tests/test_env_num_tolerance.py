"""Boş env değeri crash'i (2026-12-01 canlı kesinti).

Coolify, compose'da tanımlı değişkeni **boş string** olarak geçiriyor:
  HFT_INLINE_INTERVAL_SEC=''
`os.getenv(name, "45")` bu durumda "" döner → `int("")` → ValueError →
backend hiç açılmadı (deploy: unhealthy).
"""

from __future__ import annotations

import importlib
import os
import pathlib

import pytest

KOK = pathlib.Path(__file__).resolve().parents[1]

SAYISAL_ENVLER = (
    "HFT_INLINE_INTERVAL_SEC",
    "HFT_INLINE_WORKER",
    "REST_MAX_WEIGHT_1M",
    "REST_WEIGHT_SOFT_LIMIT",
    "REST_PROTECT_RESERVE",
    "REST_TRADES_CACHE_SEC",
    "BINANCE_SEEN_ASSETS_MAX",
    "BINANCE_TRADES_SYMBOL_MAX",
    "BINANCE_TRADES_TODAY_TTL",
    "BINANCE_TRADES_SYMBOL_TIMEOUT",
    "BINANCE_COST_NEGATIVE_TTL_SEC",
    "BINANCE_COST_DUST_SKIP_TRY",
    "EXIT_SIGNAL_HARD_RETREAT_PCT",
    "HFT_PRICE_BACKFILL_DAYS",
)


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


@pytest.mark.parametrize("ad", SAYISAL_ENVLER)
def test_bos_env_cokme_yaratmaz(ad, monkeypatch):
    monkeypatch.setenv(ad, "")
    import app.config as cfg

    importlib.reload(cfg)
    # config yeniden yüklendi mi ve sayısal alan geçerli mi?
    assert isinstance(cfg.config.HFT_INLINE_INTERVAL_SEC, int)
    assert cfg.config.HFT_INLINE_INTERVAL_SEC >= 5


def test_env_num_saglam(monkeypatch):
    from app.env_num import env_bool, env_int, env_num

    monkeypatch.setenv("X_NUM", "")
    assert env_num("X_NUM", 7.5) == 7.5
    monkeypatch.setenv("X_NUM", "abc")
    assert env_num("X_NUM", 7.5) == 7.5
    monkeypatch.setenv("X_NUM", "12")
    assert env_int("X_NUM", 1) == 12
    monkeypatch.setenv("X_BOOL", "")
    assert env_bool("X_BOOL", True) is True
    monkeypatch.setenv("X_BOOL", "false")
    assert env_bool("X_BOOL", True) is False


def test_yeni_env_okumalari_toleransli():
    """Compose'da tanımlı YENİ değişkenler boş gelebilir → çiğ int()/float() YASAK.

    (Eski `int(os.getenv(...))` çağrıları bu kesintiye dahil değildi; onların
    env'i hiç tanımlı olmadığı için varsayılan kullanılıyordu.)
    """
    yeni = [ad for ad in SAYISAL_ENVLER]
    ihlal = []
    for dosya in list((KOK / "app").glob("*.py")):
        metin = dosya.read_text(encoding="utf-8")
        for ad in yeni:
            if f'int(os.getenv("{ad}"' in metin or f'float(os.getenv("{ad}"' in metin:
                ihlal.append(f"{dosya.name}:{ad}")
    assert not ihlal, f"toleranssız okuma: {ihlal[:5]}"
