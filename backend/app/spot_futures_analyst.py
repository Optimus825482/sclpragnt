"""Binance TR Spot + Binance Global Spot + Binance Futures 5dk analiz & karşılaştırma modülü.

Kullanıcı bir veya daha fazla coin sorduğunda LLM aracılığıyla canlı 4 katmanlı
(TR emir defteri/mumlar + Global spot alım % + Futures 5dk BSR + açık pozisyon
kâr takip planı) veriyi döndürür. Salt okunur; emir açmaz.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request

logger = logging.getLogger("scalper.spot_futures_analyst")


def _http_get_json(url: str, timeout: float = 4.5):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _compute_ema(values: list[float], period: int = 20) -> float | None:
    if not values:
        return None
    k = 2.0 / (period + 1)
    ema = float(values[0])
    for v in values[1:]:
        ema = float(v) * k + ema * (1.0 - k)
    return ema


def _compute_sma(values: list[float], period: int) -> float | None:
    if not values:
        return None
    window = values[-period:]
    return sum(window) / len(window)


def _normalize_try_symbol(symbol: str) -> str:
    sym = str(symbol or "").replace("_", "").replace("-", "").replace("/", "").strip().upper()
    if not sym:
        return ""
    if sym.endswith("USDT") and len(sym) > 4:
        return f"{sym[:-4]}TRY"
    if not sym.endswith("TRY"):
        return f"{sym}TRY"
    return sym


def classify_spot_futures_signals(metrics: dict) -> list[str]:
    """4 katmanlı metriklerden deterministik uyumsuzluk / risk / güç bayrakları üretir."""
    flags: list[str] = []
    bsr_list = metrics.get("futures_bsr_5m_last5") or []
    tbr_list = metrics.get("global_5m_tbr_last4") or []
    bsr = float(bsr_list[-1]) if bsr_list and bsr_list[-1] is not None else None
    tbr = float(tbr_list[-1]) if tbr_list and tbr_list[-1] is not None else None
    vol_m = metrics.get("global_vol_usdt_m")
    dist_ema = metrics.get("dist_ema20_pct")
    wick_curr = float(metrics.get("wick_5m_curr_pct") or 0.0)
    wick_prev = float(metrics.get("wick_5m_prev_pct") or 0.0)

    if bsr is not None and tbr is not None:
        if bsr >= 1.25 and tbr >= 55.0:
            flags.append("SPOT_FUTURES_ALIGNED")
        if bsr >= 1.60 and tbr < 42.0:
            flags.append("FUTURES_ONLY_DIVERGENCE")
    if vol_m is not None and float(vol_m) < 5.0:
        flags.append("THIN_LIQUIDITY")
    if dist_ema is not None and float(dist_ema) > 3.5:
        flags.append("OVEREXTENDED")
    if wick_curr >= 55.0 or wick_prev >= 55.0:
        flags.append("UPPER_WICK_REJECTION")
    if (bsr is not None and bsr < 0.80) or (tbr is not None and tbr < 38.0):
        flags.append("BUYER_EXHAUSTION")
    return flags


def compute_position_plan(price: float, peak: float, entry_price: float | None) -> dict | None:
    """Açık pozisyon için C2_RUNNER_12PCT kâr koruma ve trailing stop seviyeleri."""
    if entry_price is None or entry_price <= 0 or price <= 0:
        return None
    eff_peak = max(float(peak or 0.0), price)
    pnl_pct = (price / entry_price - 1.0) * 100.0
    peak_ret_pct = (eff_peak / entry_price - 1.0) * 100.0

    breakeven_stop = round(entry_price * 1.0015, 6) if peak_ret_pct >= 1.5 else None
    trailing_stop = round(eff_peak * 0.985, 6) if peak_ret_pct >= 2.5 else None

    if peak_ret_pct >= 2.5:
        stage_note = f"Kâr takip aktif: tepe +%{peak_ret_pct:.2f}, stop ₺{trailing_stop:.4g} (tepenin %1.5 altı)"
    elif peak_ret_pct >= 1.5:
        stage_note = f"Başabaş koruması aktif: tepe +%{peak_ret_pct:.2f}, stop maliyet üstü ₺{breakeven_stop:.4g}"
    else:
        stage_note = f"Henüz erken aşama (tepe +%{peak_ret_pct:.2f}); +%1.5 görülünce stop maliyete çekilir"

    return {
        "entry_price": entry_price,
        "pnl_pct": round(pnl_pct, 2),
        "peak_price": eff_peak,
        "peak_ret_pct": round(peak_ret_pct, 2),
        "breakeven_stop_try": breakeven_stop,
        "trailing_stop_try": trailing_stop,
        "stage_note": stage_note,
    }


def _fetch_global_and_futures_sync(usdt_sym: str) -> dict:
    out: dict = {}
    try:
        t24 = _http_get_json(f"https://api.binance.com/api/v3/ticker/24hr?symbol={usdt_sym}", timeout=4.5)
        out["chg_24h_pct"] = round(float(t24["priceChangePercent"]), 2)
        out["global_vol_usdt_m"] = round(float(t24["quoteVolume"]) / 1e6, 2)
    except Exception:
        pass
    try:
        gk5 = _http_get_json(
            f"https://api.binance.com/api/v3/klines?symbol={usdt_sym}&interval=5m&limit=6", timeout=4.5
        )
        out["global_5m_tbr_last4"] = [
            round(float(x[10]) / float(x[7]) * 100.0, 1) if float(x[7]) > 0 else None for x in gk5[-4:]
        ]
        out["global_price_usdt"] = float(gk5[-1][4])
    except Exception:
        pass
    try:
        gk1 = _http_get_json(
            f"https://api.binance.com/api/v3/klines?symbol={usdt_sym}&interval=1m&limit=3", timeout=4.5
        )
        out["global_1m_tbr_last3"] = [
            round(float(x[10]) / float(x[7]) * 100.0, 1) if float(x[7]) > 0 else None for x in gk1
        ]
    except Exception:
        pass
    try:
        bsr = _http_get_json(
            f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={usdt_sym}&period=5m&limit=5",
            timeout=4.5,
        )
        if isinstance(bsr, list):
            out["futures_bsr_5m_last5"] = [round(float(x["buySellRatio"]), 2) for x in bsr]
    except Exception:
        pass
    return out


async def analyze_symbol_spot_futures(symbol: str, entry_price: float | None = None) -> dict:
    """Tek sembol için 4 katmanlı Binance TR + Global Spot + Futures 5dk snapshot."""
    from app import binance_tr_public as tr
    from app.futures_ignition import _compute_bar_metrics

    sym = _normalize_try_symbol(symbol)
    if not sym or len(sym) <= 3:
        return {"symbol": symbol, "error": "Geçersiz sembol"}
    usdt_sym = f"{sym[:-3]}USDT"

    try:
        ob, k5, k15, gf = await asyncio.gather(
            tr.orderbook(sym, limit=10),
            tr.klines(sym, "5m", limit=105),
            tr.klines(sym, "15m", limit=40),
            asyncio.to_thread(_fetch_global_and_futures_sync, usdt_sym),
        )
    except Exception as exc:  # noqa: BLE001
        return {"symbol": sym, "usdt_symbol": usdt_sym, "error": str(exc)}

    if not k5 or len(k5) < 6 or not ob or not ob.get("bids") or not ob.get("asks"):
        return {"symbol": sym, "usdt_symbol": usdt_sym, "error": "Yetersiz TR piyasa verisi"}

    bb, ba = float(ob["bids"][0][0]), float(ob["asks"][0][0])
    bids = sum(float(p) * float(q) for p, q in ob["bids"][:10])
    asks = sum(float(p) * float(q) for p, q in ob["asks"][:10])
    imbalance = round((bids - asks) / (bids + asks), 2) if (bids + asks) > 0 else 0.0

    c5 = [float(x[4]) for x in k5]
    h5 = [float(x[2]) for x in k5]
    l5 = [float(x[3]) for x in k5]
    o5 = [float(x[1]) for x in k5]
    bar_metrics = _compute_bar_metrics(k5) or {}

    rng_curr = h5[-1] - l5[-1]
    wick_curr = ((h5[-1] - max(o5[-1], c5[-1])) / rng_curr * 100.0) if rng_curr > 0 else 0.0
    rng_prev = h5[-2] - l5[-2]
    wick_prev = ((h5[-2] - max(o5[-2], c5[-2])) / rng_prev * 100.0) if rng_prev > 0 else 0.0

    ema20 = _compute_ema(c5, 20)
    sma99 = _compute_sma(c5, 99) if len(c5) >= 99 else None
    high_20 = max(h5[-20:])

    c15 = [float(x[4]) for x in k15] if k15 else []
    ret_4h = round((c15[-1] / c15[-17] - 1.0) * 100.0, 2) if len(c15) >= 17 and c15[-17] > 0 else None

    result = {
        "symbol": sym,
        "usdt_symbol": usdt_sym,
        "bid": bb,
        "ask": ba,
        "spread_bps": round((ba / bb - 1.0) * 10000.0, 1) if bb > 0 else None,
        "bid_try_top10": round(bids, 0),
        "ask_try_top10": round(asks, 0),
        "imbalance": imbalance,
        "ret_15m_pct": round((c5[-1] / c5[-4] - 1.0) * 100.0, 2) if len(c5) >= 4 and c5[-4] > 0 else None,
        "ret_1h_pct": round((c5[-1] / c5[-13] - 1.0) * 100.0, 2) if len(c5) >= 13 and c5[-13] > 0 else None,
        "ret_4h_pct": ret_4h,
        "high_20_5m": high_20,
        "dd_from_high_pct": round((1.0 - bb / high_20) * 100.0, 2) if high_20 > 0 else None,
        "ema20_5m": round(ema20, 4) if ema20 else None,
        "dist_ema20_pct": round((c5[-1] / ema20 - 1.0) * 100.0, 2) if ema20 and ema20 > 0 else None,
        "sma99_5m": round(sma99, 4) if sma99 else None,
        "vol_ratio_5m": round(float(bar_metrics["vol_ratio_5m"]), 2)
        if bar_metrics.get("vol_ratio_5m") is not None
        else None,
        "wick_5m_prev_pct": round(wick_prev, 1),
        "wick_5m_curr_pct": round(wick_curr, 1),
        **gf,
    }
    result["signals"] = classify_spot_futures_signals(result)
    if entry_price is not None:
        result["position_plan"] = compute_position_plan(bb, high_20, entry_price)
    return result


async def compare_symbols_spot_futures(
    symbols: list[str],
    entry_prices: dict[str, float] | None = None,
) -> dict:
    """En fazla 4 sembolü paralel olarak 4 katmanlı Spot-Vadeli analiziyle kıyaslar."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in symbols or []:
        norm = _normalize_try_symbol(raw)
        if norm and norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
        if len(cleaned) >= 4:
            break

    if not cleaned:
        return {"paper_only": True, "symbols": [], "comparison": [], "error": "En az 1 sembol gerekli"}

    entries_norm = {_normalize_try_symbol(k): float(v) for k, v in (entry_prices or {}).items() if v is not None}
    rows = await asyncio.gather(
        *(analyze_symbol_spot_futures(sym, entry_price=entries_norm.get(sym)) for sym in cleaned)
    )
    return {
        "paper_only": True,
        "generated_at": time.time(),
        "symbols": cleaned,
        "comparison": list(rows),
    }
