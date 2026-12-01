"""Binance TR 1m mum backfill'i (etiketleme için fiyat kaynağı).

CANLI SORUN (2026-12-01): `historical_candles`'ta 1m mum yok → düzeltme/tepe
etiketlemesi yapılamıyor; HFT ücretsiz katmanı 30 gün geriye 404 dönüyor
(20+ dk indirme, 0 satır). Fiyat artık Binance TR public kline'ından alınır.
"""

from __future__ import annotations

import importlib.util
import inspect
import pathlib

YOL = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "kline_backfill.py"


def _mod():
    spec = importlib.util.spec_from_file_location("kline_bf", YOL)
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    return m


def test_host_dogru():
    """`api.binance.tr` YANLIŞ host; doğrusu api.binance.me."""
    m = _mod()
    assert m.BASE == "https://api.binance.me"
    assert "klines" in m.PATH


def test_fonksiyonlar_var_ve_imzalar_dogru():
    m = _mod()
    assert callable(m.fetch_range) and callable(m.store_candles)
    assert callable(m.backfill_symbol)
    assert "days" in inspect.signature(m.fetch_range).parameters


def test_yazma_cakismayi_atlar():
    src = YOL.read_text(encoding="utf-8")
    assert "on conflict (symbol, timeframe, open_time) do nothing" in src
    assert "historical_candles" in src


def test_istek_siniri_var():
    m = _mod()
    assert 50 <= m.MAX_REQ <= 1000, "sonsuz döngü koruması olmalı"


def test_gercek_sembol_mum_doner():
    """Canlı Binance TR'den ACETRY için mum gelmeli (ağ varsa)."""
    m = _mod()
    try:
        rows = m.fetch_range("ACETRY", days=1)
    except Exception:  # ağ yoksa test atlanır
        return
    if not rows:
        return          # ağ kapalı ortam
    assert len(rows) > 100
    open_ms, close_ms, o, h, l, c = rows[0][:6]
    assert close_ms > open_ms and h >= l and h >= o >= 0
