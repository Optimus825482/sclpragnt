"""Binance TR REST ağırlık bütçesi — ARKA PLAN çağrıları için kabul kontrolü.

SORUN (2026-11-30 canlı log): ağırlık sürekli **1100/1200** bandında takılıyordu;
`_throttle` her isteği 15 sn bekletiyor, `exchangeInfo` 6 sn'de zaman aşımına
düşüyor ("Large-move radar scan failed"), koruma beklemeleri üst üste biniyordu.
Sebep: arka plan taramaları (radar turu ~210 kline çağrısı) + auto_paper fiyat
yedekleri aynı 1200'lük pencereyi doldurup tavanda tutuyordu.

KURAL: ağırlık `BG_REST_CEILING` (vars. 900) üstündeyse **arka plan** işleri bu
turu ATLAR. Kullanıcıya dönük işler ve ACİL pozisyon koruması etkilenmez —
kuyruğa girip yine çalışır, sadece tarama turu ertelenir.
"""

from __future__ import annotations

import os
import time

from app import binance_tr_private as priv
from app import binance_tr_public as pub

#: Arka plan işlerinin girebileceği en yüksek ağırlık (sunucu limiti 1200).
BG_REST_CEILING = int(os.getenv("BG_REST_CEILING", "900"))
#: Bildirim sayıları güncellensin diye ölçüm aralığı (sn) — yerel gürültüyü önler.
_MIN_REPORT_AGE_SEC = 55.0


def used_weight() -> int:
    """Sunucunun bildirdiği son ağırlıkların EN BÜYÜĞÜ (0 = bilinmiyor).

    Public ve private istemciler ayrı sayaç tutar; sunucu tarafında limit
    ikisinde ORTAK olduğu için maksimumu alınır.
    """
    best = 0
    now = time.time()
    try:
        ts = float(getattr(priv, "_weight_reported_at", 0) or 0)
        if ts and 0 <= now - ts < 60.0:
            best = max(best, int(getattr(priv, "_used_weight_1m", 0) or 0))
    except Exception:
        pass
    try:
        ts = float(getattr(pub, "_weight_reported_at", 0) or 0)
        if ts and 0 <= now - ts < 60.0:
            best = max(best, int((getattr(pub, "_rate_limit_used", {}) or {}).get("total") or 0))
    except Exception:
        pass
    return best


def background_allowed(cost: int = 1, ceiling: int | None = None) -> bool:
    """Arka plan işi bu turu koşabilir mi? (ağırlık tavanın altındaysa evet)."""
    limit = BG_REST_CEILING if ceiling is None else int(ceiling)
    if limit <= 0:
        return True
    used = used_weight()
    if used <= 0:
        return True
    return used + max(0, int(cost)) <= limit


def describe() -> dict:
    try:
        endpoints = priv.endpoint_report()
    except Exception:  # noqa: BLE001
        endpoints = {}
    return {"used_weight": used_weight(), "ceiling": BG_REST_CEILING,
            "allowed": background_allowed(), "endpoints": endpoints}


def protection_headroom() -> int:
    """Koruma (emir iptali/stop) için kalan ağırlık payı.

    2026-12-01 canlı log: ağırlık sürekli 1101/1200'de takılıydı ve HER istek
    15 sn bekletiliyordu — yani pozisyon koruması 15 sn gecikmeyle çalışıyordu.
    """
    limit = int(getattr(priv, "REST_MAX_WEIGHT_1M", 1200) or 1200)
    return max(0, limit - used_weight())
