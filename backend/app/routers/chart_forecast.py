"""Chart-page ML price forecasts (no LLM).

Grafik üst paneli için sembolün güncel teknik snapshot'ından ML özellikleri
toplanır, ml_forecast.predict_target çağrılır (5/15 dk ufukları) ve sonuç
chart_forecasts tablosuna kaydedilir. Ufuk (5/15 dk) dolunca
chart_forecast_evaluation_loop kapanmış M1 mumlarla ölçüp status='evaluated'
yapar; değerlendirilen satırlar ML eğitimine journal olarak girer.

LLM yok: yalnız model çıktısı (target_pct -> hedef fiyat, hit_probability).
"""
from __future__ import annotations

import asyncio
import time
import logging

from fastapi import APIRouter, HTTPException

from app.config import config
from app import database
from app import ml_forecast
from app.binance_tr_public import klines as fetch_klines
from app.routers.velocity import _velocity_ml_feature_dict

logger = logging.getLogger("scalper.chart_forecast")

router = APIRouter(prefix="/api/chart")

# Aynı 5dklik pencere -> paylaşılan/cache'li tahmin (plan: within_sec).
CACHE_WINDOW_SEC = 300
# 2026-10-18: güncel tahmin üretilemezse en çok bu kadar eski kayıt "bayat" etiketiyle döner.
STALE_FALLBACK_SEC = 6 * 3600
HORIZONS = (5, 15)
EVAL_INTERVAL_SEC = int(getattr(config, "CHART_FORECAST_EVAL_INTERVAL_SEC", 15))
# Ufuk kapanışı sonrası hedef dokunuşu için ek gözlem penceresi (dk).
HIT_GRACE_MINUTES = int(getattr(config, "LLM_FORECAST_HIT_GRACE_MINUTES", 0))

# Cikarim serisi 5m KAPANMIS bar (ML-01/W3: model 5m kapanis barlarla egitildi).
INFERENCE_BAR_MS = 300_000
# Tazelik payi: son KAPANMIS 5m barin yasi DOGAL OLARAK 0..300 sn arasinda
# degisir. Bu kapinin amaci "olu sembol" yakalamak oldugu icin tolerans
# bir bar araligi + pay kadar olmalidir. Sabit 180 sn kullanilirken 5
# dakikalik pencerenin ~2 dakikasinda (olculdu: ~%40) yas > 180 olusuyor ve
# canli sembolde bile 503 donuyordu (D-04 sonrasi tazelik hatasi).
FRESHNESS_GRACE_SEC = 600  # Düşük hacimli spot tahtalarda (ör. TRY) geçici mum boşlukları için tolerans 10 dk artırıldı


# 2026-12-10: son kapanmış 5m mumu bundan eskiyse sembol "ölü" (borsadan kalkmış /
# işlem durmuş) sayılır. Bu KALICI durumdur: 503 (geçici) yerine 404 döner ki
# istemci yeniden denemesin (EOSTRY: son mum aylar önce → sonsuz 503 döngüsü).
DEAD_SYMBOL_SEC = 24 * 3600


async def collect_forecast_features_with_reason(symbol: str) -> tuple[dict | None, str | None]:
    """Özellikleri toplar; üretilemezse (None, neden) döner.

    neden: "fetch" (borsa yanıt vermedi, geçici) | "insufficient" (yeterli mum yok) |
    "stale" (son mum biraz eski, geçici boşluk) | "dead" (son mum DEAD_SYMBOL_SEC'ten
    eski, kalıcı) | "price" (geçersiz fiyat).
    """
    now_ms = int(time.time() * 1000)
    try:
        rows = await fetch_klines(symbol, "5m", 40)
    except Exception:
        return None, "fetch"
    rows = list(rows or [])
    # D-04: oluşmakta olan 5m mumunu düşür (kalibrasyon kapanmış mum).
    if rows and int(rows[-1][0]) + INFERENCE_BAR_MS > now_ms:
        rows = rows[:-1]
    if rows:
        # Güncel mum şartı: ölü/sembol dışı sembollerde tahmin üretme.
        last_age_sec = (now_ms - (int(rows[-1][0]) + INFERENCE_BAR_MS - 1)) / 1000
        if last_age_sec > DEAD_SYMBOL_SEC:
            return None, "dead"
        if last_age_sec > (INFERENCE_BAR_MS // 1000) + FRESHNESS_GRACE_SEC:
            return None, "stale"
    if len(rows) < 30:
        return None, "insufficient"
    closes = [float(r[4]) for r in rows]
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    vols = [float(r[5]) for r in rows]
    price = closes[-1]
    if price <= 0:
        return None, "price"
    feats = _velocity_ml_feature_dict(closes, highs, lows, vols)
    feats["price"] = price
    feats["timestamp"] = int(rows[-1][0])
    return feats, None


async def collect_forecast_features(symbol: str) -> dict | None:
    """Sembolün güncel 5m kapanış serisinden ML tahmin özelliklerini toplar.

    ML-01 (2026-09-12): model 5m kapanış barlarla eğitildiği için çıkarım da
    5m kapanış barlardan üretilir (velocity taramasıyla aynı `_velocity_ml_feature_dict`
    dayanağı). Eski davranış 1m barlardı → aynı özellik adı farklı anlama geliyordu.
    Veri yetersiz/çok eski -> None (tahmin yapılamaz).
    """
    feats, _reason = await collect_forecast_features_with_reason(symbol)
    return feats


def _run_predict(symbol: str, features: dict, horizon: int) -> dict | None:
    # ML-08 (2026-09-12): özellik sözlüğü SEÇİLEREK değil TAMAMEN geçirilir.
    # Eski kod yalnız 8 anahtarı kopyalıyordu; `ret1_pct`/`ret5_pct`/`vol_z`
    # düşüyor ve model çıkarımda üç kolonu hep NaN görüyordu.
    return ml_forecast.predict_target(symbol, dict(features or {}), horizon)


@router.post("/{symbol}/forecast")
async def create_chart_forecast(symbol: str, payload: dict | None = None):
    """Tahmin üret (cache'li): fresh=1 -> yeni tahmin + yeni kayıt."""
    fresh = bool((payload or {}).get("fresh") or (payload or {}).get("fresh") == 1)
    timeframe = (payload or {}).get("timeframe") or "5m"
    sym = str(symbol).upper()
    forecast_rows = []
    cache = {"hit": False, "age_sec": None}

    if not fresh:
        cached = await database.get_recent_chart_forecast(sym, timeframe, within_sec=CACHE_WINDOW_SEC)
        if cached:
            age_sec = int(time.time() - float(cached["created_at"]))
            # 5/15 dk ufuklarının ikisi de aynı pencere içinde üretilmişse cache dön
            cache = {"hit": True, "age_sec": age_sec}
            row = {"horizon_minutes": cached["horizon_minutes"], "target_pct": cached["target_pct"],
                   "target_price": cached["target_price"], "hit_probability": cached["hit_probability"]}
            return {"symbol": sym, "timeframe": timeframe,
                    "generated_at": cached["created_at"], "forecasts": [row], "cache": cache}

    features, why = await collect_forecast_features_with_reason(sym)
    if why == "dead":
        # Kalıcı durum: yeniden deneme / bayat kayıt anlamsız → 404 (istemci tekrar denemez).
        raise HTTPException(
            status_code=404,
            detail="sembol işlem görmüyor (son mum 24 saatten eski; borsadan kalkmış olabilir) — tahmin üretilmez")
    stale_reason: str | None = None
    if not features:
        # 2026-10-18: dağıtım sonrası ısınma/429 döneminde public kline alınamıyor → eskiden 503.
        # Bir kez kısa gecikmeyle yeniden dene; yine yoksa son kayıtlı tahmini "bayat" etiketiyle döndür.
        await asyncio.sleep(1.5)
        features, why = await collect_forecast_features_with_reason(sym)
    if not features:
        stale_reason = "sembol için güncel mum alınamadı (veri ısınıyor / borsa yanıt vermedi)"
    else:
        entry_price = float(features["price"])
        for horizon in HORIZONS:
            ml = _run_predict(sym, features, horizon)
            if not ml:
                continue
            target_pct = float(ml["target_pct"])
            target_price = round(entry_price * (1 + target_pct / 100), 8)
            saved = await database.save_chart_forecast(
                sym, timeframe, horizon, entry_price, target_pct, target_price,
                hit_probability=ml.get("hit_probability"), model=ml.get("trained_at"))
            if saved:
                forecast_rows.append({
                    "horizon_minutes": horizon, "target_pct": target_pct,
                    "target_price": target_price, "hit_probability": ml.get("hit_probability"),
                })
        if not forecast_rows:
            stale_reason = ("model tahmini üretemedi (eğitimli model yok ya da sembol modelde yok; "
                            "başlangıç eğitimi açılıştan ~5 dk sonra çalışır)")

    if stale_reason:
        cached = await database.get_recent_chart_forecast(sym, timeframe, within_sec=STALE_FALLBACK_SEC)
        if cached:
            age_sec = int(time.time() - float(cached["created_at"]))
            row = {"horizon_minutes": cached["horizon_minutes"], "target_pct": cached["target_pct"],
                   "target_price": cached["target_price"], "hit_probability": cached["hit_probability"]}
            logger.info("chart_forecast %s: bayat tahmin döndü (%d sn) — %s", sym, age_sec, stale_reason)
            return {"symbol": sym, "timeframe": timeframe, "generated_at": cached["created_at"],
                    "forecasts": [row],
                    "cache": {"hit": True, "age_sec": age_sec, "stale": True, "stale_reason": stale_reason}}
        raise HTTPException(status_code=503, detail=stale_reason)

    return {"symbol": sym, "timeframe": timeframe,
            "generated_at": time.time(), "forecasts": forecast_rows, "cache": cache}


@router.get("/{symbol}/forecast-history")
async def chart_forecast_history(symbol: str, limit: int = 200):
    """Sembolün değerlendirilmiş tahminlerinin başarı özeti + son kayıtlar."""
    sym = str(symbol).upper()
    rows = await database.list_chart_forecasts(sym, limit=limit)
    evaluated = [r for r in rows if r["status"] == "evaluated" and r["direction_correct"] is not None]
    total = len(rows)
    correct = sum(1 for r in evaluated if r["direction_correct"])
    hit = sum(1 for r in evaluated
              if r.get("max_favorable_pct") is not None and r.get("target_pct")
              and r["max_favorable_pct"] * 100 >= r["target_pct"])
    recent = [
        {"id": r["id"], "horizon_minutes": r["horizon_minutes"], "target_pct": r["target_pct"],
         "entry_price": r["entry_price"], "direction_correct": r["direction_correct"],
         "max_favorable_pct": r.get("max_favorable_pct"), "created_at": r["created_at"],
         "status": r["status"], "hit_probability": r.get("hit_probability"),
         "timeframe": r.get("timeframe")}
        for r in rows[:20]
    ]
    return {
        "symbol": sym, "total": total, "evaluated": len(evaluated),
        "direction_correct_rate": round(correct / len(evaluated), 4) if evaluated else None,
        "target_hit_rate": round(hit / len(evaluated), 4) if evaluated else None,
        "recent": recent,
    }


@router.get("/forecasts")
async def chart_forecasts_list(symbol: str = "", limit: int = 50, offset: int = 0, status: str = ""):
    """Tüm sembollerin ML fiyat tahminleri — rapor sayfası için pagination'lı liste."""
    rows = await database.list_chart_forecasts_paginated(
        symbol=symbol or None, limit=limit, offset=offset, status=status or None
    )
    total = await database.count_chart_forecasts(symbol or None, status or None)
    return {"forecasts": rows, "total": total, "limit": limit, "offset": offset}


@router.get("/forecasts/summary")
async def chart_forecasts_summary(symbol: str = ""):
    """Sembol bazlı ML tahmin başarı metrikleri — rapor özet kartları için."""
    sym = str(symbol).upper() if symbol else None
    rows = await database.list_chart_forecasts(sym, limit=500) if sym else await database.list_chart_forecasts_all(limit=500)
    total = len(rows)
    evaluated = [r for r in rows if r["status"] == "evaluated" and r["direction_correct"] is not None]
    correct = sum(1 for r in evaluated if r["direction_correct"])
    hit = sum(1 for r in evaluated
              if r.get("max_favorable_pct") is not None and r.get("target_pct")
              and r["max_favorable_pct"] * 100 >= r["target_pct"])
    # Sembol bazlı başarı
    by_symbol: dict[str, dict] = {}
    for r in rows:
        s = r.get("symbol", "?")
        if s not in by_symbol:
            by_symbol[s] = {"total": 0, "evaluated": 0, "correct": 0, "hit": 0}
        by_symbol[s]["total"] += 1
        if r["status"] == "evaluated" and r["direction_correct"] is not None:
            by_symbol[s]["evaluated"] += 1
            if r["direction_correct"]:
                by_symbol[s]["correct"] += 1
            if r.get("max_favorable_pct") is not None and r.get("target_pct") and r["max_favorable_pct"] * 100 >= r["target_pct"]:
                by_symbol[s]["hit"] += 1
    symbol_stats = []
    for s, stats in by_symbol.items():
        symbol_stats.append({
            "symbol": s,
            "total": stats["total"],
            "evaluated": stats["evaluated"],
            "correct": stats["correct"],
            "hit": stats["hit"],
            "accuracy": round(stats["correct"] / stats["evaluated"], 4) if stats["evaluated"] else None,
            "hit_rate": round(stats["hit"] / stats["evaluated"], 4) if stats["evaluated"] else None,
        })
    symbol_stats.sort(key=lambda x: x["total"], reverse=True)
    return {
        "total": total,
        "evaluated": len(evaluated),
        "correct": correct,
        "hit": hit,
        "accuracy": round(correct / len(evaluated), 4) if evaluated else None,
        "hit_rate": round(hit / len(evaluated), 4) if evaluated else None,
        "by_symbol": symbol_stats,
    }


async def _outcome_from_closed_m1(symbol: str, forecast: dict):
    """Ufuk kapanınca M1 mumlarla kazancı ölçer (llm_forecast pattern'i)."""
    created_at_ms = int(float(forecast["created_at"]) * 1000)
    horizon_minutes = int(forecast["horizon_minutes"])
    due_at_ms = created_at_ms + horizon_minutes * 60_000
    grace_end_ms = due_at_ms + HIT_GRACE_MINUTES * 60_000
    # Sıcak WS cache yok — chart sembolleri, REST'ten kapanmış mumları al.
    try:
        rows = await fetch_klines(symbol, "1m", horizon_minutes + HIT_GRACE_MINUTES + 12,
                                  start_time_ms=created_at_ms, end_time_ms=grace_end_ms + 65_000)
    except Exception:
        rows = []
    if len(rows) < 2:
        return None
    timestamps = [int(r[0]) for r in rows]
    closes = [float(r[4]) for r in rows]
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    close_times = [t + 59_999 for t in timestamps]
    end_index = next((i for i, c in enumerate(close_times) if c >= due_at_ms), None)
    start_index = next((i for i, c in enumerate(close_times) if c >= created_at_ms), None)
    if start_index is None or end_index is None or end_index < start_index:
        return None
    entry = float(forecast["entry_price"])
    target_pct = float(forecast["target_pct"] or 0)
    target_price = (forecast.get("target_price")
                    or (entry * (1 + target_pct / 100) if entry else None))
    # Hedef dokunuşu: up varsayım (scalper yükseliş hedefi).
    hit_index = None
    if entry > 0 and target_price:
        for index in range(start_index, min(end_index + 1, len(highs))):
            if float(highs[index]) >= float(target_price):
                hit_index = index
                break
    return {
        "outcome_price": float(closes[end_index]),
        "max_high": max(float(v) for v in highs[start_index:end_index + 1]),
        "min_low": min(float(v) for v in lows[start_index:end_index + 1]),
        "first_hit_minutes": (round((int(timestamps[hit_index]) - created_at_ms) / 60_000.0, 1)
                              if hit_index is not None else None),
    }


async def chart_forecast_evaluation_loop():
    """pending tahminlerin ufku (5/15 dk) dolunca M1 ile ölç, evaluated yap."""
    await asyncio.sleep(20)
    while True:
        evaluated = 0
        try:
            pending = await database.get_pending_chart_forecasts(limit=200)
            for forecast in pending:
                observed = await _outcome_from_closed_m1(forecast["symbol"], forecast)
                if not observed:
                    continue
                entry = float(forecast["entry_price"])
                return_pct = observed["outcome_price"] / entry - 1 if entry else 0.0
                max_fav = observed["max_high"] / entry - 1 if entry else None
                max_adv = observed["min_low"] / entry - 1 if entry else None
                # Scalper yükseliş hedefi: yön her zaman up. Yön isabeti, net
                # getiriye (return_pct) göre belirlenir — yalnızca bir fitilin
                # girişe değmesi "doğru" sayılmaz (K4: şişirilmiş isabet düzeltmesi).
                direction_correct = bool(return_pct >= 0)
                outcome = {
                    "evaluated_at": time.time(),
                    "outcome_price": observed["outcome_price"],
                    "outcome_return_pct": return_pct,
                    "outcome_direction": "up" if return_pct >= 0 else "down" if return_pct < 0 else "range",
                    "direction_correct": direction_correct,
                    "max_favorable_pct": max_fav,
                    "max_adverse_pct": max_adv,
                    "outcome_details": {
                        "first_hit_minutes": observed["first_hit_minutes"],
                        "eventual_hit": observed["first_hit_minutes"] is not None,
                    },
                }
                if await database.mark_chart_forecast_evaluated(forecast["id"], outcome):
                    evaluated += 1
        except Exception as exc:
            logger.warning("chart_forecast eval hatası: %s", exc)
        if evaluated:
            logger.info("chart_forecast değerlendirildi: %s", evaluated)
        await asyncio.sleep(EVAL_INTERVAL_SEC)
