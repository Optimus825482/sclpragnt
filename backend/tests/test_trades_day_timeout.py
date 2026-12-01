"""Günlük K/Z: tek yavaş sembol tüm isteği kilitlememeli.

CANLI (2026-12-01): panelde "GÜNLÜK NET K/Z" sonsuza kadar "yükleniyor…"de
kalıyordu; istek havuzdaki tüm semboller için işlem geçmişi çekiyor.
"""

from __future__ import annotations

import pathlib

KAYNAK = (pathlib.Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")


def test_sembol_zaman_asimi_tanimli():
    assert "BINANCE_TRADES_SYMBOL_TIMEOUT" in KAYNAK
    assert "asyncio.wait_for(" in KAYNAK


def test_zaman_asimi_kismi_sonuc_isaretler():
    assert '"partial": bool(slow_symbols)' in KAYNAK
    assert "slow_symbols" in KAYNAK


def test_zaman_asimi_makul_aralikta():
    import re

    m = re.search(r'BINANCE_TRADES_SYMBOL_TIMEOUT = float\(os\.getenv\(\s*"BINANCE_TRADES_SYMBOL_TIMEOUT", "([\d.]+)"', KAYNAK)
    assert m, "env tanımı bulunamadı"
    assert 1 <= float(m.group(1)) <= 20


def test_sembol_siniri_dusuruldu():
    """90 sembol × yavaş yanıt = 15+ sn; sınır 40'a indirildi."""
    import re

    m = re.search(r'BINANCE_TRADES_SYMBOL_MAX = int\(os\.getenv\("BINANCE_TRADES_SYMBOL_MAX", "(\d+)"\)\)', KAYNAK)
    assert m and int(m.group(1)) <= 45
