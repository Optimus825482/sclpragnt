"""İki canlı kusur (2026-12-01, ATTRY sinyal günlüğü).

1) TEPE BELLEKTE: fiyat 2.914 → 2.80 (−%3.9) düşerken `dd_pct` **0.00** yazdı.
   Sebep: `_EXIT_SIGNAL_PEAK` yalnız süreç belleğindeydi; deploy/restart sonrası
   tepe = o anki fiyat oluyor, geri çekilme sıfırlanıyor → çıkış kuralı hiç
   tetiklenemiyor (sinyaller sürekli "eşik altı (geri çekilme %0.00)").
   Düzeltme: ilk görülüşte tepe, DB'deki son 12 saatin en yüksek fiyatından
   tohumlanır.

2) SÜRÜCÜLER NULL: `depth_imbalance/cvd/buy_ratio` hep null → skor 0 →
   karar yalnız fiyat. Sebep: WS ısınmamış/sembol akışta yok. Düzeltme: son
   GEÇERLİ değer EXIT_SIGNAL_DRIVERS_TTL_SEC (vars. 90 sn) boyunca kullanılır ve
   `stale`/`stale_sec` ile işaretlenir.
"""

from __future__ import annotations

import pathlib

KOK = pathlib.Path(__file__).resolve().parents[1]
MAIN = (KOK / "app" / "main.py").read_text(encoding="utf-8")
CFG = (KOK / "app" / "config.py").read_text(encoding="utf-8")


def test_tepe_db_den_tohumlanir():
    i = MAIN.index("async def exit_signal_loop")
    blok = MAIN[i:i + 15000]
    assert "if key not in _EXIT_SIGNAL_PEAK:" in blok
    assert "select max(price) from exit_signal_log" in blok
    assert "interval '12 hours'" in blok


def test_surucu_son_deger_kullanilir():
    assert "_EXIT_SIGNAL_DRV_CACHE" in MAIN
    i = MAIN.index("async def _exit_signal_drivers")
    blok = MAIN[i:i + 3200]
    assert "EXIT_SIGNAL_DRIVERS_TTL_SEC" in blok
    assert 'out["stale"] = True' in blok
    assert 'out["stale_sec"]' in blok


def test_surucu_ttl_env_ile_ayarlanir():
    assert 'EXIT_SIGNAL_DRIVERS_TTL_SEC = env_num("EXIT_SIGNAL_DRIVERS_TTL_SEC", 90.0)' in CFG


def test_surucu_onbellegi_saf_mantik(monkeypatch):
    """Boş gelen sürücü, son geçerli değerle doldurulur; tazeyse dokunulmaz."""
    import asyncio
    from app import main as M

    M._EXIT_SIGNAL_DRV_CACHE.clear()

    class _Bos:
        def liquidity_status(self, *a, **k):
            return {"data_ready": False}

        def get_ut_kline(self, *a, **k):
            return {}

    class _Dolu:
        def liquidity_status(self, *a, **k):
            return {"data_ready": True, "depth_imbalance": -0.31,
                    "trade_flow": {"cvd_try": -50000, "buy_notional_try": 40,
                                   "sell_notional_try": 60}}

        def get_ut_kline(self, *a, **k):
            return {}

    eski = M.market
    try:
        M.market = _Dolu()
        ilk = asyncio.run(M._exit_signal_drivers("TESTTRY", 10.0))
        assert ilk["depth_imbalance"] == -0.31 and ilk["cvd"] == -50000
        M.market = _Bos()
        ikinci = asyncio.run(M._exit_signal_drivers("TESTTRY", 10.0))
        assert ikinci["depth_imbalance"] == -0.31, "son geçerli değer kullanılmalı"
        assert ikinci["stale"] is True
    finally:
        M.market = eski
        M._EXIT_SIGNAL_DRV_CACHE.clear()
