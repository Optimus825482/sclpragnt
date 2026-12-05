"""Likidite bazlı evren seçimi (R5). Saf fonksiyonlar; ağ/DB yok.

UNIVERSE_MODE: gainers | liquidity | hybrid (varsayılan hybrid).
24s değişim (change_pct) özellik olarak satırda kalır; hybrid'de yalnız
likit küme İÇİNDEKİ sıralama ölçütüdür.
"""
from __future__ import annotations

import math
import os


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)


def universe_mode() -> str:
    mode = (os.getenv("UNIVERSE_MODE", "hybrid") or "hybrid").strip().lower()
    return mode if mode in ("gainers", "liquidity", "hybrid") else "hybrid"


def spread_bps_from_ticker(item: dict) -> float | None:
    """24s ticker satırındaki bid/ask'tan spread (bps); yoksa None."""
    try:
        bid = float(item.get("bidPrice") or 0)
        ask = float(item.get("askPrice") or 0)
    except (TypeError, ValueError):
        return None
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    return (ask - bid) / ((ask + bid) / 2) * 10_000


def amihud(change_pct: float, quote_volume: float) -> float:
    """Amihud illikitlik vekili: |24s getiri (kesir)| / TRY hacim, x1e6 ölçekli."""
    if quote_volume <= 0:
        return float("inf")
    return abs(change_pct) / 100.0 / quote_volume * 1e6


def liquidity_score(row: dict) -> float:
    """Yüksek = likit. log10(hacim) - spread cezası - Amihud cezası."""
    vol = float(row.get("quote_volume") or 0)
    if vol <= 0:
        return -1e9
    score = math.log10(vol)
    sp = row.get("spread_bps")
    if sp is not None:
        score -= 0.05 * float(sp)
    am = amihud(float(row.get("change_pct") or 0), vol)
    score -= 0.5 * math.log10(1.0 + am)
    return score


def build_rows(tickers, known: set) -> list[dict]:
    rows = []
    for item in tickers or []:
        symbol = str(item.get("symbol", "")).replace("_", "").upper()
        if symbol not in known:
            continue
        try:
            change = float(item.get("priceChangePercent", 0) or 0)
            volume = float(item.get("quoteVolume", 0) or 0)
        except (TypeError, ValueError):
            continue
        row = {"symbol": symbol, "change_pct": change, "quote_volume": volume,
               "spread_bps": spread_bps_from_ticker(item)}
        row["liquidity_score"] = liquidity_score(row)
        rows.append(row)
    return rows


def select_universe(rows: list[dict], limit: int, mode: str | None = None) -> list[str]:
    mode = mode or universe_mode()
    by_gain = sorted(rows, key=lambda r: (r["change_pct"], r["quote_volume"]), reverse=True)
    if mode == "gainers":
        return [r["symbol"] for r in by_gain[:limit]]
    by_liq = sorted(rows, key=lambda r: r["liquidity_score"], reverse=True)
    if mode == "liquidity":
        return [r["symbol"] for r in by_liq[:limit]]
    min_vol = _f("UNIVERSE_MIN_QUOTE_VOL_TRY", 5_000_000)
    max_sp = _f("UNIVERSE_MAX_SPREAD_BPS", 30)
    liquid = [r for r in by_gain if r["quote_volume"] >= min_vol
              and (r["spread_bps"] is None or r["spread_bps"] <= max_sp)]
    picked = [r["symbol"] for r in liquid[:limit]]
    if len(picked) < limit:  # kalan yeri en likit olanlarla doldur
        have = set(picked)
        for r in by_liq:
            if len(picked) >= limit:
                break
            if r["symbol"] not in have:
                picked.append(r["symbol"])
    return picked
