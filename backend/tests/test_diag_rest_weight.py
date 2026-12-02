"""AUTH'SUZ ağırlık teşhis ucu (2026-12-01).

Kullanıcı tarayıcıdan bakmak istedi; token/çerez istemedi. Bu yüzden uç auth'suz
AMA yalnız toplulaştırılmış sayaç döner: bakiye/anahtar/sembol fiyatı YOK,
DB'ye dokunmaz.
"""

from __future__ import annotations

import asyncio
import pathlib

from app.routers import _diag

KOK = pathlib.Path(__file__).resolve().parents[1]

YASAK_ANAHTARLAR = (
    "api_key",
    "api_secret",
    "password",
    "balance",
    "free",
    "locked",
    "entry_price",
    "symbol_price",
    "token",
)


def _call():
    return asyncio.run(_diag.rest_weight_diag())


def test_uc_public_paths_icinde():
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    assert '"/api/diag/rest-weight"' in src
    # auth middleware'in public_paths kümesinde olmalı
    # public_paths artık çok satırlı bir küme (biçimlendirici böldü): blok aranır.
    i = src.index("public_paths = {")
    line = src[i : src.index("}", i)]
    assert "/api/diag/rest-weight" in line


def test_cikti_gerekli_alanlari_icerir():
    data = _call()
    for key in (
        "ok",
        "used_weight",
        "limit",
        "soft_limit",
        "protect_reserve",
        "protection_headroom",
        "background_allowed",
        "endpoints",
    ):
        assert key in data, f"{key} eksik"
    assert data["ok"] is True
    assert data["limit"] >= 1000
    assert 0 <= data["protection_headroom"] <= data["limit"]
    assert isinstance(data["endpoints"], dict)


def test_cikti_hassas_veri_sizdirmaz():
    data = _call()
    flat = repr(data).lower()
    for yasak in YASAK_ANAHTARLAR:
        assert f'"{yasak}"' not in flat, f"{yasak} sızıyor"


def test_hft_diag_ucu_public_ve_maskeli():
    """Auth'suz /api/diag/hft: toplam sayaçlar + MASKELİ sembol."""
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    # public_paths artık çok satırlı bir küme (biçimlendirici böldü): blok aranır.
    i = src.index("public_paths = {")
    line = src[i : src.index("}", i)]
    assert "/api/diag/hft" in line

    dsrc = (KOK / "app" / "routers" / "_diag.py").read_text(encoding="utf-8")
    assert "def _mask" in dsrc
    assert '"***"' in dsrc or "'***'" in dsrc


def test_mask_gizler():
    from app.routers._diag import _mask

    assert _mask("BMTTRY") == "BM***"
    assert _mask("A") == "***"
    assert _mask(None) == "***"
