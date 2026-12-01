"""Ortam değişkenlerinden SAYI okuma — boş/bozuk değerde varsayılana döner.

NEDEN (2026-12-01 canlı kesinti): Coolify, compose'da tanımlı bir değişkeni
**boş string** olarak geçiriyor (`HFT_INLINE_INTERVAL_SEC=''`). `os.getenv(name,
"45")` varsayılanı YALNIZ değişken hiç yoksa kullanır; değişken boşsa `""` döner
ve `int("")` → `ValueError: invalid literal for int()` ile backend hiç açılmadı
(deploy "unhealthy").

KURAL: bu projede sayısal env okumaları `env_num`/`env_bool` ile yapılır.
"""

from __future__ import annotations

import os


def env_num(name: str, default: float, cast=float):
    """Boş/geçersiz değerde `default` döndür (asla exception fırlatma)."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


def env_int(name: str, default: int) -> int:
    return int(env_num(name, float(default), int))


def env_bool(name: str, default: bool = True) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}
