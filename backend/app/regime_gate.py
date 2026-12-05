"""Ortak piyasa rejimi kapısı (2026-12-05).

Önceden rejim kontrolü dağınıktı: Master Surge yalnız BTC paniğini sert
blokluyordu, EMA200 kalkanı yalnız rozet basıyordu; M5 squeeze, günlük
momentum ve global lead-lag yolları hiçbir rejim kontrolünden geçmiyordu.
Bu modül TÜM otonom giriş yollarının çağırdığı tek kapıdır.

Kural (env ile ayarlanır):
- BTC panik (15 dk ≤ −%1 vb.) → her zaman blok.
- BTC 1h EMA200 altında VE kısa vadeli baskı (BEARISH_PRESSURE/PANIC_DUMP)
  → blok (`REGIME_GATE_BLOCK_BEAR_PRESSURE`, varsayılan açık).
- BTC 1h EMA200 altında (tek başına) → yalnız
  `REGIME_GATE_BLOCK_BELOW_EMA200=1` ise blok (varsayılan kapalı).
- Pusula verisi yoksa/bayatsa: `REGIME_GATE_FAIL_CLOSED=1` ise blok,
  değilse geçer (varsayılan geçer; pusulayı tazeleyen döngü durursa bütün
  girişlerin sessizce kesilmemesi için).

BTC'nin kendisi (BTCTRY/BTCUSDT) muaftır.
"""

from __future__ import annotations

import os


def _flag(name: str, default: str) -> bool:
    return (os.getenv(name, default) or default).strip().lower() in {"1", "true", "yes", "on"}


def _max_age() -> float:
    try:
        return float(os.getenv("REGIME_GATE_MAX_AGE_SEC", "180") or 180)
    except ValueError:
        return 180.0


def regime_gate_enabled() -> bool:
    # 2026-12-05 (Erkan): BTC kötüyken bağımsız yükselen coinleri (ör. NEAR/TRY)
    # kaçırmamak için varsayılan KAPALI. Açmak için REGIME_GATE_ENABLED=1.
    return _flag("REGIME_GATE_ENABLED", "0")


def regime_block_reason(symbol: str | None = None, macro: dict | None = None) -> str | None:
    """Giriş engellenmeli ise neden kodunu, değilse None döner (senkron, I/O yok)."""
    if not regime_gate_enabled():
        return None
    sym = str(symbol or "").upper()
    if sym in ("BTCTRY", "BTCUSDT"):
        return None
    if macro is None:
        try:
            from app.macro_sentiment_service import get_cached_btc_compass

            macro = get_cached_btc_compass(max_age_sec=_max_age())
        except Exception:
            macro = None
    if not isinstance(macro, dict) or macro.get("fetch_error"):
        return "REGIME_DATA_MISSING" if _flag("REGIME_GATE_FAIL_CLOSED", "0") else None
    if bool(macro.get("is_btc_panic") or macro.get("is_panic_dump")):
        return "REGIME_BTC_PANIC"
    below = macro.get("is_btc_above_ema200") is False
    state = str(macro.get("btc_trend_state") or "").upper()
    if below and state in {"BEARISH_PRESSURE", "PANIC_DUMP"} and _flag("REGIME_GATE_BLOCK_BEAR_PRESSURE", "1"):
        return "REGIME_BEAR_PRESSURE"
    if below and _flag("REGIME_GATE_BLOCK_BELOW_EMA200", "0"):
        return "REGIME_BELOW_EMA200"
    return None
