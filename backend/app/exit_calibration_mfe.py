"""R2 (2026-12-05): MFE/MAE ile kalibre edilen CHANDELIER çıkışı — saf yardımcılar.

Chandelier stop (LeBeau):  stop = girişten beri en yüksek − k × ATR15 (FİYAT).
Yalnız YUKARI ratchet'lenir; mevcut daha sıkı bir stopu asla gevşetmez.

`k` kaynağı (öncelik sırası):
  0. DB'de UYGULANMIŞ kalibrasyon (Ayarlar → Kalibrasyon; `calibration_runner`
     açılışta ve "Uygula/Geri al"da bellek içi `set_active_override` ile yükler).
     Override kurulmuşsa dosya OKUNMAZ (boş override = env varsayılanı).
  1. `app/data/exit_mfe_calibration.json` → `symbols[SYMBOL].k` (opsiyonel)
  2. aynı dosyada `global.k`
  3. env `AUTO_PAPER_CHANDELIER_K` (varsayılan 2.0)
Açma/kapama: env `AUTO_PAPER_CHANDELIER_ENABLED` (varsayılan 1).

JSON'u `scripts/calibrate_exit_mfe_mae.py` üretir. Dosya mtime ile önbelleklenir;
bozuk/eksik dosya env varsayılanına düşer (fail-safe).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

CALIBRATION_PATH = Path(__file__).resolve().parent / "data" / "exit_mfe_calibration.json"
# Kalibrasyon çıktısı mantıksız bir k üretse bile canlıda bu aralığa kırpılır.
K_MIN, K_MAX = 0.5, 6.0
TP1_ATR_MIN, TP1_ATR_MAX = 0.25, 6.0

_CACHE: dict = {"path": None, "mtime": None, "data": None}
# DB-kaynaklı etkin kalibrasyon. "set"=False → dosya yedeğine düşülür.
_OVERRIDE: dict = {"set": False, "data": None}


def set_active_override(data: dict | None, *, clear: bool = False) -> None:
    """Etkin kalibrasyonu bellekte kur. `clear=True` → override kaldırılır (dosya yedeği).

    `data=None` (clear olmadan) → "uygulanmış kalibrasyon yok" = env varsayılanı.
    """
    if clear:
        _OVERRIDE.update(set=False, data=None)
        return
    _OVERRIDE.update(set=True, data=dict(data) if isinstance(data, dict) else {})


def active_source() -> str:
    """"db" | "file" | "default" — raporlarda gösterilir."""
    if _OVERRIDE["set"]:
        return "db" if _OVERRIDE["data"] else "default"
    return "file" if CALIBRATION_PATH.exists() else "default"


def _env_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def chandelier_enabled() -> bool:
    return _env_bool("AUTO_PAPER_CHANDELIER_ENABLED", "1")


def env_default_k() -> float:
    try:
        k = float(os.getenv("AUTO_PAPER_CHANDELIER_K", "2.0"))
    except ValueError:
        k = 2.0
    return min(K_MAX, max(K_MIN, k))


def chandelier_stop(highest_high: float, atr_price: float, k: float) -> float | None:
    """En yüksek − k × ATR (fiyat). Girdi geçersizse None."""
    try:
        hh, atr, kk = float(highest_high), float(atr_price), float(k)
    except (TypeError, ValueError):
        return None
    if hh <= 0 or atr <= 0 or kk <= 0:
        return None
    stop = hh - kk * atr
    return stop if stop > 0 else None


def ratchet(previous_stop: float | None, candidate: float | None) -> float | None:
    """Yalnız yukarı: yeni aday eski stoptan düşükse eski stop kalır."""
    prev = float(previous_stop) if previous_stop else 0.0
    if candidate is None:
        return prev or None
    return max(prev, float(candidate))


def load_calibration(path: Path | str | None = None) -> dict:
    """Etkin kalibrasyon: DB override (varsa) → JSON dosyası (mtime önbellekli); yoksa/bozuksa {}."""
    if path is None and _OVERRIDE["set"]:
        return _OVERRIDE["data"] or {}
    p = Path(path) if path else CALIBRATION_PATH
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["path"] == str(p) and _CACHE["mtime"] == mtime and _CACHE["data"] is not None:
        return _CACHE["data"]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError) as exc:
        logger.warning("exit_mfe kalibrasyonu okunamadı (%s): %s — env varsayılanı kullanılacak", p, exc)
        data = {}
    _CACHE.update(path=str(p), mtime=mtime, data=data)
    return data


def _num(block, key, lo, hi):
    if not isinstance(block, dict):
        return None
    try:
        v = float(block.get(key))
    except (TypeError, ValueError):
        return None
    if v != v or v <= 0:  # NaN / 0
        return None
    return min(hi, max(lo, v))


def k_for(symbol: str | None, path: Path | str | None = None) -> float:
    """Sembol k'si → global k → env varsayılanı."""
    data = load_calibration(path)
    sym = str(symbol or "").upper()
    k = _num((data.get("symbols") or {}).get(sym), "k", K_MIN, K_MAX) if sym else None
    if k is None:
        k = _num(data.get("global"), "k", K_MIN, K_MAX)
    return k if k is not None else env_default_k()


def tp1_atr_for(symbol: str | None, path: Path | str | None = None) -> float | None:
    """Kalibre TP1 (ATR katı). JSON yoksa None → canlı mevcut TP1 kuralı."""
    data = load_calibration(path)
    sym = str(symbol or "").upper()
    v = _num((data.get("symbols") or {}).get(sym), "tp1_atr", TP1_ATR_MIN, TP1_ATR_MAX) if sym else None
    if v is None:
        v = _num(data.get("global"), "tp1_atr", TP1_ATR_MIN, TP1_ATR_MAX)
    return v
