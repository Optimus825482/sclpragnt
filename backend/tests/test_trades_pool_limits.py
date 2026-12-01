"""Gün işlemleri varlık havuzu sınırları (2026-12-01 ölçümü).

CANLI ÖLÇÜM: `/open/v1/orders/trades` 5 dakikada 692 çağrı; cache `keys: 229`
→ "görülmüş varlık" havuzu kırpılmıyordu ve HER istekte tüm havuz için işlem
geçmişi çekiliyordu.
"""

from __future__ import annotations

import pathlib

import app.main as M


KAYNAK = (pathlib.Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")


def test_sinirlar_tanimli():
    assert M.BINANCE_SEEN_ASSETS_MAX > 0
    assert M.BINANCE_TRADES_SYMBOL_MAX > 0
    assert M.BINANCE_TRADES_TODAY_TTL >= 120


def test_havuz_kirpilir_mevcut_bakiyeler_kalir():
    tutulan = {"VANA", "NIL"}
    havuz = tutulan | {f"COIN{i}" for i in range(200)}
    kirpik = M._trim_seen_assets(havuz, tutulan)
    assert len(kirpik) == M.BINANCE_SEEN_ASSETS_MAX
    assert tutulan <= kirpik, "elde tutulan varlıklar asla düşmemeli"


def test_kucuk_havuz_kirpilmaz():
    kucuk = {"VANA", "NIL", "ACETRY"}
    assert M._trim_seen_assets(kucuk, {"VANA"}) == kucuk


def test_sinirlar_env_ile_ayarlanabilir():
    for env in ("BINANCE_SEEN_ASSETS_MAX", "BINANCE_TRADES_SYMBOL_MAX",
                "BINANCE_TRADES_TODAY_TTL"):
        assert env in KAYNAK, f"{env} okunmuyor"


def test_sifir_sinir_sinirsiz_davranir():
    """Sınır <= 0 → kırpma yok (eski davranışa satır satır dönüş)."""
    eski = M.BINANCE_SEEN_ASSETS_MAX
    try:
        M.BINANCE_SEEN_ASSETS_MAX = 0
        havuz = {f"COIN{i}" for i in range(50)}
        assert M._trim_seen_assets(havuz, {"COIN1"}) == havuz
    finally:
        M.BINANCE_SEEN_ASSETS_MAX = eski


def test_sembol_sirasi_mevcut_bakiyeleri_one_alir():
    assert "sirali = sorted(assets, key=lambda a: (a not in current_assets, a))" in KAYNAK
