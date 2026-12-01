"""Çıkış motoru pozisyon alanlarını YANLIŞ okuyordu (2026-12-01, KRİTİK).

Canlı diag: {"holdings": 84, "candidates": 0, "dust": 84,
             "max_value_try": 73608.38}
Yani gerçek hesapta 73.608 TRY'lik pozisyon vardı ama çıkış sinyali HİÇ
üretilmedi. Sebep: `/api/binance-tr` pozisyonları `price_try` / `value_try` /
`avg_cost_try` adlarıyla döner; döngü `price` / `avg_cost` okuyordu → fiyat 0
→ `price <= 0` → "toz/fiyatsız" sayılıp atlanıyordu.
"""

from __future__ import annotations

from app.main import exit_position_fields


def test_price_try_okunur():
    sym, price, value, entry = exit_position_fields(
        {"asset": "TRUMP", "price_try": 47.1, "value_try": 73608.38,
         "avg_cost_try": 44.2, "total": 1562.8})
    assert sym == "TRUMPTRY"
    assert price == 47.1
    assert value == 73608.38
    assert entry == 44.2


def test_eski_alan_adlari_da_calisir():
    sym, price, value, entry = exit_position_fields(
        {"symbol": "ACETRY", "price": 4.5, "value": 900.0,
         "cost_price": 4.457})
    assert sym == "ACETRY"
    assert price == 4.5 and value == 900.0 and entry == 4.457


def test_toz_gercekten_sifir_fiyatli():
    """Toz: fiyat 0 ise aday olmamalı (bu durum korunur)."""
    sym, price, value, entry = exit_position_fields({"asset": "XYZ", "total": 5})
    assert sym == "XYZTRY"
    assert price == 0.0 and value == 0.0 and entry is None


def test_dongu_yardimciyi_kullaniyor():
    import inspect
    from app import main as M
    src = inspect.getsource(M)
    assert "exit_position_fields(_poz)" in src
    # eski yanlış okuma kalmamalı
    assert '_poz.get("price") or 0' not in src
    assert '_poz.get("avg_cost") or _poz.get("cost_price")' not in src
