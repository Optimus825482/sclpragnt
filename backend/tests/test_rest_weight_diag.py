"""REST ağırlık teşhisi + koruma payı testleri.

CANLI SORUN (2026-12-01): ağırlık 1101/1200'de takılıydı, HER istek 15 sn
bekletiliyordu → pozisyon koruması (stop/iptal) gecikiyordu.
"""

from __future__ import annotations

from app import binance_tr_private as priv
from app import rest_budget


def test_uc_sayaci_calisir():
    priv._ENDPOINT_HITS.clear()
    for _ in range(3):
        priv.record_endpoint("/open/v1/account/spot")
    priv.record_endpoint("/open/v1/orders")
    rep = priv.endpoint_report()
    assert rep["top"][0]["path"] == "/open/v1/account/spot"
    assert rep["top"][0]["hits"] == 3


def test_koruma_uclari_taninir():
    assert priv._is_protection_path("/open/v1/orders") is True
    assert priv._is_protection_path("/open/v1/orders/cancel") is True
    assert priv._is_protection_path("/open/v1/account/spot") is True
    assert priv._is_protection_path("/open/v1/orders/trades") is True


def test_koruma_payi_pozitif_ve_env_ile_ayarlanabilir():
    assert priv.REST_PROTECT_RESERVE >= 50
    assert priv.REST_MAX_WEIGHT_1M >= 1000


def test_describe_uc_dokumu_icerir():
    d = rest_budget.describe()
    assert "used_weight" in d and "allowed" in d
    assert "endpoints" in d
    assert isinstance(rest_budget.protection_headroom(), int)
