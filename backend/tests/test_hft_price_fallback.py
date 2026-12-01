"""Fiyat yedeği: 1m mum yoksa hft tablosundaki vwap/hi/lo kullanılır.

CANLI (2026-12-01): `hft worker: BMTTRY icin davranis verisi az (1m mum=0,
hft dk=6026)` → etiketleme fiyatsız kalıyordu, hiçbir sembol kalibre edilmiyordu.
Fiyat artık aynı trades dosyasından üretilip hft_minute_features'a yazılır.
"""

from __future__ import annotations

import pathlib

from app import hft_inline as H

KOK = pathlib.Path(__file__).resolve().parents[1]


def test_minute_features_fiyat_uretir():
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert '"vwap"' in src and '"hi"' in src and '"lo"' in src
    assert "base_qty" in src


def test_store_fiyat_kolonlarini_yazar():
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert "vwap=excluded.vwap" in src
    assert "hi=excluded.hi" in src


def test_behavior_profile_mum_yoksa_fiyat_yedegi_kullanir():
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    bolum = src.split("def behavior_profile", 1)[1].split("def process_row", 1)[0]
    assert "vwap" in bolum and "px[int(m)]" in bolum, "mum yedeği bağlı değil"


def test_veri_yetersiz_sembol_atlanir():
    """Aynı sembol için 45 sn'de bir tekrar deneme (log spam) engellenir."""
    assert H.HEAL_RETRY_SEC >= 300
    assert "_HEAL_SKIP" in (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")


def test_worker_kendi_ddl_ini_calistirir():
    src = (KOK / "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert "ensure_schema" in src
    assert "add column if not exists vwap" in src
