"""Çıkış sinyali sıklığı: 5 sn döngü + nabız + pozisyon önbelleği (2026-12-01).

Erkan: "bunları 3 sn değil 1 sn'de loglasak çok mu yüklenmiş oluruz? 5 saniyede
çok şey değişir."

ÖLÇÜM (3 pozisyon, satır ~250 bayt):
  20 sn → 12.960 satır/gün ≈  3 MB/gün
   5 sn → 51.840 satır/gün ≈ 13 MB/gün   <- seçildi
   1 sn → 259.200 satır/gün ≈ 65 MB/gün (aylık ~1.9 GB) -> önerilmez

KRİTİK: döngü 20 sn'de bir çalıştığı için log aralığını düşürmek tek başına
veri sıklığını ARTIRMIYORDU. Ayrıca `_binance_positions_uncached` her turda
borsaya gidiyordu → 1-5 sn'de REST'i boğardı. Bu yüzden pozisyon önbelleği
(vars. 5 sn) eklendi.
"""

from __future__ import annotations

import pathlib

KOK = pathlib.Path(__file__).resolve().parents[1]
MAIN = (KOK / "app" / "main.py").read_text(encoding="utf-8")
CFG = (KOK / "app" / "config.py").read_text(encoding="utf-8")


def test_varsayilan_5_sn():
    assert 'EXIT_SIGNAL_INTERVAL_SEC = env_num("EXIT_SIGNAL_INTERVAL_SEC", 5.0)' in CFG
    assert 'EXIT_SIGNAL_LOG_EVERY_SEC = env_num("EXIT_SIGNAL_LOG_EVERY_SEC", 5.0)' in CFG


def test_pozisyon_onbellegi_var():
    assert "_EXIT_SIGNAL_POS_CACHE" in MAIN
    i = MAIN.index("async def exit_signal_loop")
    blok = MAIN[i:i + 13000]
    assert "pos_ttl = float(getattr(config, \"EXIT_SIGNAL_POS_TTL_SEC\"" in blok
    assert "_EXIT_SIGNAL_POS_CACHE[uid] = (time.time(), pos)" in blok
    # önbellek tazeyse borsa çağrısı yapılmamalı
    assert "pos = onbellek[1]" in blok


def test_log_budamasi_var():
    assert 'EXIT_SIGNAL_LOG_RETENTION_DAYS = env_int("EXIT_SIGNAL_LOG_RETENTION_DAYS", 14)' in CFG
    assert "delete from exit_signal_log" in MAIN
    assert "_EXIT_SIGNAL_PRUNE_TS" in MAIN


def test_karar_degisince_hemen_loglanir():
    """Log aralığı yalnız AYNI kararın nabzı için; değişim anında yazılır."""
    i = MAIN.index("async def exit_signal_loop")
    blok = MAIN[i:i + 13000]
    assert 'if res["decision"] != last_dec or (now_ts - last_ts) >= every:' in blok


def test_1_sn_maliyeti_belgelenmis():
    """1 sn'nin neden önerilmediği kod içinde yazılı olmalı (yük hesabı)."""
    assert "65 MB/gün" in CFG or "65 MB/gün" in MAIN
