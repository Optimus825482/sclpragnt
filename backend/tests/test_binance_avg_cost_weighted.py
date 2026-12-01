"""Ağırlıklı ortalama maliyet + 50 TRY altı toz (2026-12-01, Erkan).

Şikâyet: aynı sembolden iki kez farklı fiyattan alınca K/Z **SON ALIŞA** göre
çıkıyordu. Sebep: `_avg_buy_cost` içindeki fallback en YENİ alışlardan başlayıp
bakiye dolunca DURUYORDU → bakiye tek lotla karşılanınca maliyet = son alış.

Ayrıca 50 TRY altındaki bakiyeler için maliyet/K-Z/fiyat hesabı hiç yapılmamalı.

DOĞRULANAN API GERÇEĞİ (binance.tr/apidocs): Binance TR spot-only;
`/open/v1/account/spot` + `/open/v1/orders/trades` var, **pozisyon/K-Z uç
noktası yok** → K/Z geçmişten hesaplanmak zorunda.
"""

from __future__ import annotations

import pytest

from app import main as M


def _trade(price: float, qty: float, buyer: bool, t: int, symbol: str) -> dict:
    return {"price": str(price), "qty": str(qty), "isBuyer": buyer,
            "time": t, "id": t, "_query_symbol": symbol}


@pytest.fixture(autouse=True)
def _temiz(monkeypatch):
    M._binance_cost_cache.clear()
    yield
    M._binance_cost_cache.clear()


def _kur(monkeypatch, trades):
    monkeypatch.setattr(M, "get_trade_history",
                        lambda *a, **k: list(trades), raising=True)


def test_iki_alis_agirlikli_ortalama(monkeypatch):
    """100@10 + 100@12, satış yok, bakiye 200 → maliyet 11 (12 DEĞİL)."""
    _kur(monkeypatch, [_trade(10, 100, True, 1, "ABC_TRY"),
                       _trade(12, 100, True, 2, "ABC_TRY")])
    r = M._avg_buy_cost(1, "k", "s", "ABC", "ABCTRY", 1_000_000.0, 200.0, 0.0)
    assert r and abs(r["avg_price"] - 11.0) < 1e-9


def test_fallback_da_agirlikli_ortalama(monkeypatch):
    """FIFO güvenilmezse (bakiye >> geçmiş) fallback TÜM alışların VWAP'ı olmalı.

    Eski davranış: en yeni alış (12) → kullanıcının gördüğü "son alışa göre" hata.
    """
    _kur(monkeypatch, [_trade(10, 100, True, 1, "ABC_TRY"),
                       _trade(12, 100, True, 2, "ABC_TRY")])
    # bakiye 2000 → held_qty(200) < total*0.2(400) → 1. adım atlanır
    r = M._avg_buy_cost(2, "k", "s", "ABC", "ABCTRY", 1_000_000.0, 2000.0, 0.0)
    assert r and abs(r["avg_price"] - 11.0) < 1e-9, "son alış (12) kullanılmamalı"
    assert r.get("cost_mode") == "vwap_all"


def test_kismi_satis_fifo_kalani(monkeypatch):
    """100@10 + 100@12, 100 satış → kalan 100'ün maliyeti 12 (FIFO)."""
    _kur(monkeypatch, [_trade(10, 100, True, 1, "ABC_TRY"),
                       _trade(12, 100, True, 2, "ABC_TRY"),
                       _trade(20, 100, False, 3, "ABC_TRY")])
    r = M._avg_buy_cost(3, "k", "s", "ABC", "ABCTRY", 1_000_000.0, 100.0, 0.0)
    assert r and abs(r["avg_price"] - 12.0) < 1e-9


def test_toz_esigi_50_try():
    """Eşik 50 TRY; env ile geri alınabilir."""
    assert M._COST_DUST_SKIP_TRY == 50.0


def test_toz_satirinda_hesap_yapilmaz():
    """Toz satırı: maliyet sorgusu ve K/Z döngüsü ATLANIR (uç nokta kodu)."""
    import inspect
    kaynak = inspect.getsource(M)
    assert 'h["dust"] = toz' in kaynak
    assert 'if h.get("dust"):' in kaynak, "maliyet sorgusu tozda dönmeli"
    i = kaynak.index('for h, cost in zip(held, costs):')
    blok = kaynak[i:i + 900]
    assert 'if h.get("dust"):' in blok, "K/Z döngüsü tozu atlamalı"
    assert 'h["pnl_try"] = None' in blok
    # tozda değer/fiyat da hesaplanmaz
    assert 'h["value_try"] = None' in kaynak
