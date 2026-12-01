"""exchangeInfo: yavaş/hata durumunda radar DURMAMALI (2026-12-01 canlı hata).

Canlı log:
  auto_paper CHIPTRY: fiyat yürütmeye uygun değil ... ticker yedeği deneniyor
  Large-move radar scan failed
  TimeoutError  (large_move_paper.py:1137 → binance_tr_public.py:439)

Neden: `trading_symbols()` `_get_json` (retry/backoff/semaphore) ile indiriliyor;
6 sn'lik `wait_for` `to_thread`'i İPTAL EDEMEZ → her turda TimeoutError.
Düzeltme: eski gövde varken yükleme kilidi BEKLENMEZ ve indirme hatasında
eski gövde döner.
"""

from __future__ import annotations

import threading

import pytest

from app import binance_tr_public as btp


@pytest.fixture(autouse=True)
def _temiz_cache():
    with btp._exchange_info_lock:
        btp._exchange_info_cache.update({"payload": None, "expires": 0.0})
    yield
    with btp._exchange_info_lock:
        btp._exchange_info_cache.update({"payload": None, "expires": 0.0})


def test_indirme_hatasinda_eski_govde_doner(monkeypatch):
    eski = {"symbols": [{"symbol": "ACETRY"}]}
    with btp._exchange_info_lock:
        btp._exchange_info_cache.update({"payload": eski, "expires": 0.0})  # SÜRESİ DOLMUŞ

    def patlat(*a, **k):
        raise TimeoutError("ağ yavaş")

    monkeypatch.setattr(btp, "_get_json", patlat)
    assert btp._exchange_info_payload() is eski


def test_eski_govde_yokken_hata_yukselir(monkeypatch):
    monkeypatch.setattr(btp, "_get_json", lambda *a, **k: (_ for _ in ()).throw(OSError("yok")))
    with pytest.raises(OSError):
        btp._exchange_info_payload()


def test_yukleme_surerken_kilit_beklenmez():
    """Yükleme başka thread'de sürüyorsa eski gövde ANINDA dönmeli."""
    eski = {"symbols": [{"symbol": "BMTTRY"}]}
    with btp._exchange_info_lock:
        btp._exchange_info_cache.update({"payload": eski, "expires": float("inf")})
    btp._exchange_info_load_lock.acquire()   # yükleme "sürüyor" taklidi
    try:
        sonuc = []
        t = threading.Thread(target=lambda: sonuc.append(btp._exchange_info_payload()))
        t.start(); t.join(timeout=2)
        assert not t.is_alive(), "kilitte takıldı — radar yine zaman aşımına düşer"
        assert sonuc and sonuc[0] is eski
    finally:
        btp._exchange_info_load_lock.release()


def test_radar_suresi_env_ile_ayarlanir(monkeypatch):
    import importlib
    import app.large_move_paper as lm
    monkeypatch.setenv("RADAR_SYMBOL_TIMEOUT_SEC", "20")
    importlib.reload(lm)
    assert lm._RADAR_SYMBOL_TIMEOUT_SEC == 20.0
    monkeypatch.setenv("RADAR_SYMBOL_TIMEOUT_SEC", "")   # boş → varsayılan
    importlib.reload(lm)
    assert lm._RADAR_SYMBOL_TIMEOUT_SEC == 15.0
