"""İşlem geçmişi önbelleği (2026-12-01 ölçümü).

CANLI ÖLÇÜM: `/open/v1/orders/trades` 5 dakikada **409** çağrı (82/dk) →
ağırlık 1101/1200 → pozisyon koruması 15 sn bekliyor.
Bu önbellek aynı sembol için tekrar eden istekleri birleştirir.
"""

from __future__ import annotations

import time

import pytest

from app import binance_tr_private as btp


@pytest.fixture(autouse=True)
def _temiz():
    btp.clear_history_cache()
    yield
    btp.clear_history_cache()


def test_ayni_sorgu_ikinci_kez_agi_cikmaz(monkeypatch):
    calls = []

    def fake_signed(method, path, params, api_key, api_secret, **kw):
        calls.append(path)
        return {"list": [{"price": "1", "qty": "2", "time": 1, "isBuyer": True}]}

    monkeypatch.setattr(btp, "_signed_request", fake_signed)
    ilk = btp.get_trade_history("k", "s", "ACETRY", None, None, 1000, 0)
    ikinci = btp.get_trade_history("k", "s", "ACETRY", None, None, 1000, 0)
    assert len(calls) == 1, "tekrar eden çağrı önbellekten gelmeliydi"
    assert ilk == ikinci


def test_farkli_sembol_ayri_onbellek(monkeypatch):
    calls = []

    def fake_signed(method, path, params, api_key, api_secret, **kw):
        calls.append(params.get("symbol"))
        return {"list": []}

    monkeypatch.setattr(btp, "_signed_request", fake_signed)
    btp.get_trade_history("k", "s", "ACETRY")
    btp.get_trade_history("k", "s", "NILTRY")
    assert calls == ["ACE_TRY", "NIL_TRY"]


def test_ttl_dolunca_yeniden_cikar(monkeypatch):
    calls = []
    monkeypatch.setattr(btp, "_signed_request",
                        lambda *a, **k: (calls.append(1), {"list": []})[1])
    monkeypatch.setattr(btp, "REST_TRADES_CACHE_SEC", 0.05)
    btp.get_trade_history("k", "s", "ACETRY")
    time.sleep(0.08)
    btp.get_trade_history("k", "s", "ACETRY")
    assert len(calls) == 2


def test_cagiran_alan_ekleyince_onbellek_kirlenmez(monkeypatch):
    monkeypatch.setattr(btp, "_signed_request",
                        lambda *a, **k: {"list": [{"price": "1", "qty": "1", "time": 1, "isBuyer": True}]})
    a = btp.get_trade_history("k", "s", "ACETRY")
    a[0]["_query_symbol"] = "KIRLET"
    b = btp.get_trade_history("k", "s", "ACETRY")
    assert "_query_symbol" not in b[0], "önbellek kopya dönmeli"


def test_onbellek_kapatilabilir(monkeypatch):
    calls = []
    monkeypatch.setattr(btp, "_signed_request",
                        lambda *a, **k: (calls.append(1), {"list": []})[1])
    monkeypatch.setattr(btp, "REST_TRADES_CACHE_SEC", 0)
    btp.get_trade_history("k", "s", "ACETRY")
    btp.get_trade_history("k", "s", "ACETRY")
    assert len(calls) == 2
