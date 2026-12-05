"""Read-only report endpoints: signals, forecasts, chat predictions, decisions."""

import asyncio
import time
import logging
from datetime import date, datetime, timedelta, timezone
from functools import partial

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.config import config
from app import database
from app.state import market, analyzer
from app.api_common import _start_background, _json_safe_positions
from app import chat_prediction_learning
from app import chat_prediction_replay
from app.forecast_learning import normalize_direction, evaluate_forecast, derive_lessons
from app.binance_tr_public import klines as fetch_klines, historical_klines
from app.routers.llm_chat import (
    _forecast_evaluation_state,
    _chat_prediction_learning_state,
    _chat_pattern_state,
    _chat_auto_trade_state,
)

logger = logging.getLogger("scalper.reports")
router = APIRouter()


@router.get("/api/reports/large-move-paper")
async def get_large_move_paper_report(request: Request, day: date | None = None, include_archived: bool = False):
    from app.api_common import require_admin
    from app.large_move_paper import report

    require_admin(request)
    return await report(day, include_archived)


@router.get("/api/reports/large-move-monitor")
async def get_large_move_monitor(request: Request):
    from app.api_common import require_admin
    from app.large_move_paper import monitor_rows

    require_admin(request)
    return await monitor_rows(market)


@router.get("/api/reports/a5-multi-factor-paper")
async def get_a5_multi_factor_paper_report(request: Request, day: date | None = None, include_archived: bool = False):
    from app.api_common import require_admin
    from app.a5_multi_factor_paper import report

    require_admin(request)
    return await report(day, include_archived)


@router.get("/api/reports/m5-squeeze-monitor")
async def get_m5_squeeze_monitor(request: Request):
    from app.api_common import require_admin
    from app.m5_squeeze_paper import monitor_snapshot

    require_admin(request)
    return await monitor_snapshot(market)


@router.get("/api/reports/m5-squeeze-paper")
async def get_m5_squeeze_paper_report(request: Request, day: date | None = None, include_archived: bool = False):
    from app.api_common import require_admin
    from app.m5_squeeze_paper import report

    require_admin(request)
    return await report(day, include_archived)


# ---------------------------------------------------------------------------
# SİNYAL FİLTRE MODELİ (meta-label, R7) hazırlık durumu — 2026-12-05
# ---------------------------------------------------------------------------
# Eğitim verisi `scripts/train_meta_label.py --db` ile AYNI kaynaktan sayılır:
# kapanmış `auto_paper_trades` + `auto_paper_trade_diagnostics.entry_evidence.scan`.
# Uç salt okunurdur; model eğitmez, hiçbir ayarı değiştirmez.


def _meta_ts(v) -> float:
    """entry/exit zamanını epoch saniyeye çevirir (float, datetime veya ISO metin)."""
    if v is None:
        return 0.0
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).timestamp()
    try:
        return float(v)
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(str(v)).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return 0.0


def _meta_json(v) -> dict:
    import json

    if isinstance(v, dict):
        return v
    if isinstance(v, (str, bytes)) and v:
        try:
            parsed = json.loads(v)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _meta_min_train() -> int:
    import os

    try:
        return max(1, int(os.getenv("META_LABEL_MIN_TRAIN", "300")))
    except ValueError:
        return 300


def _exit_calibration_status() -> dict:
    """`app/data/exit_mfe_calibration.json` özeti (çıkış kalibrasyonu, R2)."""
    from app import exit_calibration_mfe as ecm

    path = ecm.CALIBRATION_PATH
    present = path.exists()
    data = ecm.load_calibration() if present else {}
    glob = data.get("global") if isinstance(data.get("global"), dict) else {}
    return {
        "present": bool(present),
        "accepted": data.get("accepted") if present else None,
        "global_k": glob.get("k"),
        "global_tp1_atr": glob.get("tp1_atr"),
        "active_k": ecm.k_for(None),
        "env_default_k": ecm.env_default_k(),
        "chandelier_enabled": ecm.chandelier_enabled(),
        "symbol_count": len(data.get("symbols") or {}) if isinstance(data.get("symbols"), dict) else 0,
        "generated_at": data.get("generated_at"),
        "n_trades": data.get("n_trades"),
        "note": data.get("note"),
    }


@router.get("/api/reports/meta-label-status")
async def get_meta_label_status(request: Request):
    """Sinyal filtre modeli (meta-label) için veri hazırlığı: kaç kapanmış işlem var,
    kaçı eğitimde kullanılabilir, hedefe (vars. 300) ne kadar kaldı, model dosyası var mı."""
    from app.api_common import require_admin
    from app import meta_label

    require_admin(request)

    def op(conn):
        return conn.execute(
            """SELECT t.pnl, t.exit_time, d.entry_evidence
                 FROM auto_paper_trades t
                 LEFT JOIN auto_paper_trade_diagnostics d ON d.trade_id = t.id
                WHERE t.status = 'closed' AND t.pnl IS NOT NULL AND t.entry_time IS NOT NULL"""
        ).fetchall()

    rows = await database._run_db(op)
    now = time.time()
    week_ago = now - 7 * 86400
    closed = usable = wins = losses = scored = 0
    usable_last_7d = closed_last_7d = 0
    pnl_sum = 0.0
    for r in rows:
        r = dict(r) if hasattr(r, "keys") else dict(zip(("pnl", "exit_time", "entry_evidence"), r))
        try:
            pnl = float(r.get("pnl"))
        except (TypeError, ValueError):
            continue
        closed += 1
        pnl_sum += pnl
        if pnl > 0:
            wins += 1
        else:
            losses += 1
        recent = _meta_ts(r.get("exit_time")) >= week_ago
        if recent:
            closed_last_7d += 1
        scan = _meta_json(r.get("entry_evidence")).get("scan")
        if isinstance(scan, dict) and scan:
            usable += 1
            if recent:
                usable_last_7d += 1
            if scan.get("meta_prob") is not None:
                scored += 1

    target = _meta_min_train()
    remaining = max(0, target - usable)
    daily_rate = usable_last_7d / 7.0
    if remaining == 0:
        eta_days = 0.0
    elif daily_rate > 0:
        eta_days = round(remaining / daily_rate, 1)
    else:
        eta_days = None

    model = meta_label.load_model()
    model_meta = None
    if model:
        model_meta = {k: model.get(k) for k in ("version", "trained_at", "n", "oos")}
        model_meta["feature_count"] = len(model.get("feature_names") or [])

    try:
        exit_cal = _exit_calibration_status()
    except Exception as exc:  # opsiyonel bölüm; ana raporu düşürmez
        logger.debug("exit kalibrasyon durumu okunamadı: %s", exc)
        exit_cal = None

    return {
        "paper_only": True,
        "closed_trades": closed,
        "usable_trades": usable,
        "target": target,
        "remaining": remaining,
        "progress_pct": round(min(100.0, usable / target * 100.0), 1) if target else 0.0,
        "ready": usable >= target,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(wins / closed * 100.0, 1) if closed else None,
        "avg_net_pnl": round(pnl_sum / closed, 4) if closed else None,
        "total_net_pnl": round(pnl_sum, 4),
        "shadow_scored": scored,
        "closed_last_7d": closed_last_7d,
        "usable_last_7d": usable_last_7d,
        "daily_rate": round(daily_rate, 2),
        "eta_days": eta_days,
        "mode": meta_label.mode(),
        "min_prob": meta_label.min_prob(),
        "model_present": model is not None,
        "model": model_meta,
        "exit_calibration": exit_cal,
    }


# ---------------------------------------------------------------------------
# RAPOR BAŞLANGICI ("bu deploy" sınırı) — 2026-10-07
# ---------------------------------------------------------------------------
# Raporlar ve KPI'lar yalnızca bu andan SONRAKİ veriyle hesaplanır; öncesi
# "arşiv" sayılır ve varsayılan olarak gizlenir. Değer `llm_settings`'te
# tutulur (anahtar `reports_baseline_at`); DB'de kayıt yoksa
# `config.REPORTS_BASELINE_DEFAULT` (koda gömülü varsayılan) kullanılır.
class ReportsBaselinePayload(BaseModel):
    value: str | None = None


def _local_str(ts: float):
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=3))).strftime("%Y-%m-%d %H:%M") if ts else None


def _baseline_response(effective_ts: float, radar_ts: float = 0.0) -> dict:
    """Sınırın hem ham hem çözümlenmiş hâlini döndür (panel ikisini de gösterir).

    `radar_*`: radar bildirimi bölümlerine özel ek kesim (database.py
    `_get_radar_floor_sync`); radar bölümleri max(effective, radar) kullanır.
    """
    return {
        "radar_effective_ts": max(effective_ts or 0.0, radar_ts or 0.0) if radar_ts else None,
        "radar_effective_local": _local_str(max(effective_ts or 0.0, radar_ts or 0.0)) if radar_ts else None,
        "paper_only": True,
        "effective_ts": effective_ts,
        # epoch→yerel gösterim `database._parse_reports_baseline` ile AYNI saat
        # dilimini (UTC+3) kullanır; ayrışırsa panel yanlış saat gösterirdi.
        "effective_local": (
            datetime.fromtimestamp(effective_ts, timezone(timedelta(hours=3))).strftime("%Y-%m-%d %H:%M")
            if effective_ts
            else None
        ),
        "default_value": getattr(config, "REPORTS_BASELINE_DEFAULT", ""),
        "enabled": bool(effective_ts),
    }


@router.get("/api/reports/baseline")
async def get_reports_baseline_endpoint():
    """Etkin rapor başlangıcını döndür (0/None = filtre kapalı)."""
    return _baseline_response(await database.get_reports_baseline(), await database.get_radar_reports_baseline())


@router.put("/api/reports/baseline")
async def set_reports_baseline_endpoint(payload: ReportsBaselinePayload, request: Request):
    """Rapor başlangıcını AYARLA (admin).

    `value` kabul edilen biçimler: "YYYY-MM-DD HH:MM", "YYYY-MM-DD", epoch
    saniye, "" (koda gömülü varsayılana dön), "0" (filtreyi kapat).
    Geçersiz metin 400 döner — sessizce filtreyi kapatmak yerine operatör
    yazım hatasını GÖRSÜN.
    """
    from app.api_common import require_admin as _require_admin

    _require_admin(request)

    raw = "" if payload.value is None else str(payload.value).strip()
    # _parse_reports_baseline anlaşılmayan metinde 0.0 döner; burada ayırt edilir.
    if raw and raw != "0" and database._parse_reports_baseline(raw) == 0.0:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz tarih/saat. Beklenen: 'YYYY-MM-DD HH:MM', "
            "'YYYY-MM-DD', epoch saniye, '' (varsayılana dön) veya '0' (kapat).",
        )

    effective = await database.set_reports_baseline(raw)
    try:
        from app.api_common import log_user_action

        await log_user_action(
            None,
            None,
            "reports",
            "REPORTS_BASELINE_UPDATE",
            details={"value": raw, "effective_ts": effective},
            request=request,
        )
    except Exception as exc:
        logger.debug("rapor başlangıcı denetim kaydı yazılamadı: %s", exc)
    return {**_baseline_response(effective, await database.get_radar_reports_baseline()), "ok": True, "value": raw}


@router.get("/api/signals")
async def get_signals(limit: int = 100, offset: int = 0, symbol: str = "", action: str = ""):
    return {
        "signals": await database.get_signals(limit, offset, symbol or None, action or None),
        "total": await database.get_signal_count(symbol or None, action or None),
        "limit": limit,
        "offset": offset,
    }


@router.get("/api/analysis-snapshots/{symbol}")
async def get_analysis_snapshots(symbol: str, limit: int = 50):
    """İşlem açılışında kaydedilen metodoloji snapshot'larını getirir."""
    limit = max(1, min(int(limit), 500))

    def op(conn):
        rows = conn.execute(
            "SELECT * FROM analysis_snapshots WHERE symbol=? ORDER BY captured_at DESC LIMIT ?", (symbol.upper(), limit)
        ).fetchall()
        output = []
        for row in rows:
            item = dict(row)
            item["payload"] = database._json_value(item.get("payload"), {})
            output.append(item)
        return output

    return {"symbol": symbol.upper(), "snapshots": await database._run_db(op)}


@router.get("/api/symbol-analysis/{symbol}/forecasts")
async def get_symbol_forecasts(symbol: str, limit: int = 30):
    """Read-only forecast journal and measured outcomes for the analysis UI."""
    rows = await database.get_llm_forecasts(symbol=symbol, limit=limit)
    evaluated = [row for row in rows if row.get("status") == "evaluated"]
    accuracy = (sum(bool(row.get("direction_correct")) for row in evaluated) / len(evaluated)) if evaluated else None
    return {
        "symbol": symbol.upper(),
        "paper_only": True,
        "forecasts": rows,
        "evaluated_count": len(evaluated),
        "directional_accuracy": accuracy,
        "evaluator": dict(_forecast_evaluation_state),
    }


@router.get("/api/reports/llm-forecasts")
async def get_llm_forecast_report():
    """Read-only, all-symbol success view for the report center."""
    horizons = await database.get_llm_forecast_report()
    recent = await database.get_llm_forecasts(limit=20)
    evaluated = sum(int(row.get("evaluated_count") or 0) for row in horizons)
    correct = sum(int(row.get("correct_count") or 0) for row in horizons)
    pending = sum(int(row.get("pending_count") or 0) for row in horizons)
    for row in horizons:
        count = int(row.get("evaluated_count") or 0)
        row["directional_accuracy"] = (int(row.get("correct_count") or 0) / count) if count else None
    return {
        "paper_only": True,
        "evaluated_count": evaluated,
        "correct_count": correct,
        "pending_count": pending,
        "directional_accuracy": (correct / evaluated) if evaluated else None,
        "horizons": horizons,
        "recent": recent,
    }


@router.get("/api/reports/llm-chat-forecasts")
async def get_llm_chat_forecast_report():
    """Chat button candidate forecasts only; separate from other LLM forecasts."""
    horizons = await database.get_llm_forecast_report(source="chat")
    recent = await database.get_llm_forecasts(limit=50, source="chat")
    evaluated = sum(int(row.get("evaluated_count") or 0) for row in horizons)
    correct = sum(int(row.get("correct_count") or 0) for row in horizons)
    pending = sum(int(row.get("pending_count") or 0) for row in horizons)
    for row in horizons:
        count = int(row.get("evaluated_count") or 0)
        row["directional_accuracy"] = (int(row.get("correct_count") or 0) / count) if count else None
    return {
        "paper_only": True,
        "source": "chat_upside_candidate_buttons",
        "evaluated_count": evaluated,
        "correct_count": correct,
        "pending_count": pending,
        "directional_accuracy": (correct / evaluated) if evaluated else None,
        "horizons": horizons,
        "recent": recent,
    }


@router.get("/api/reports/upside-scout-forecasts")
async def get_upside_scout_forecast_report(limit: int = 100):
    """Upside-scout (en hızlı yükseliş keşfi) journal'ı: hedefe ulaşma başarısı.

    Hedefe ulaşma: ufuk içinde en yüksek fiyat (max_favorable_pct) tahmin
    edilen min_move_pct hedefine değdi mi? Snapshot'lar satırla birlikte döner.
    """
    limit = max(1, min(int(limit), 500))
    horizons = await database.get_llm_forecast_report(source="upside_scout")
    recent = await database.get_llm_forecasts(limit=limit, source="upside_scout")
    now = time.time()
    for row in recent:
        # min_move_pct kesirdir (0.02 = %2); evaluate_forecast ile aynı kural.
        target = row.get("min_move_pct")
        entry = row.get("entry_price")
        row["target_pct_display"] = float(target) * 100 if target is not None else None
        row["target_price"] = float(entry) * (1 + float(target)) if entry and target is not None else None
        if row.get("status") == "evaluated" and row.get("direction") == "up":
            mfe = row.get("max_favorable_pct")
            row["target_hit"] = mfe is not None and target is not None and float(mfe) >= float(target)
        else:
            row["target_hit"] = None
        details = row.get("outcome_details") or {}
        row["first_hit_minutes"] = details.get("first_hit_minutes")
        row["eventual_hit"] = bool(details.get("eventual_hit")) if row.get("status") == "evaluated" else None
        row["window_closed"] = bool(
            row.get("created_at") and float(row["created_at"]) + int(row.get("horizon_minutes") or 0) * 60 <= now
        )
        # Gölge mod: ML hedefi vs sabit hedef sapması (ölçülen satırlarda).
        ml_target = (row.get("snapshot") or {}).get("ml_target_pct")
        row["ml_target_pct"] = ml_target
        row["ml_hit_probability"] = (row.get("snapshot") or {}).get("ml_hit_probability")
        if row.get("status") == "evaluated" and row.get("max_favorable_pct") is not None:
            actual_pct = float(row["max_favorable_pct"]) * 100
            row["fixed_error_pct"] = abs(float(target) * 100 - actual_pct) if target is not None else None
            row["ml_error_pct"] = abs(float(ml_target) - actual_pct) if ml_target is not None else None
        else:
            row["fixed_error_pct"] = None
            row["ml_error_pct"] = None
    evaluated = sum(int(row.get("evaluated_count") or 0) for row in horizons)
    correct = sum(int(row.get("correct_count") or 0) for row in horizons)
    target_hits = sum(int(row.get("target_hit_count") or 0) for row in horizons)
    eventual_hits = sum(int(row.get("eventual_hit_count") or 0) for row in horizons)
    pending = sum(int(row.get("pending_count") or 0) for row in horizons)
    for row in horizons:
        count = int(row.get("evaluated_count") or 0)
        row["directional_accuracy"] = (int(row.get("correct_count") or 0) / count) if count else None
        row["target_hit_rate"] = (int(row.get("target_hit_count") or 0) / count) if count else None
        row["eventual_hit_rate"] = (int(row.get("eventual_hit_count") or 0) / count) if count else None
    fixed_errs = [float(r["fixed_error_pct"]) for r in recent if r.get("fixed_error_pct") is not None]
    ml_errs = [float(r["ml_error_pct"]) for r in recent if r.get("ml_error_pct") is not None]
    shadow = {
        "ml_rows": len(ml_errs),
        "fixed_mae_pct": round(sum(fixed_errs) / len(fixed_errs), 3) if fixed_errs else None,
        "ml_mae_pct": round(sum(ml_errs) / len(ml_errs), 3) if ml_errs else None,
    }
    if shadow["fixed_mae_pct"] is not None and shadow["ml_mae_pct"] is not None:
        shadow["ml_better"] = shadow["ml_mae_pct"] < shadow["fixed_mae_pct"]
        shadow["improvement_pct"] = round(
            (shadow["fixed_mae_pct"] - shadow["ml_mae_pct"]) / shadow["fixed_mae_pct"] * 100, 1
        )
    # Madencilenen desen dersleri: aktif önce, adaylar sonra.
    pattern_rows = await database.get_llm_forecast_lessons(regime="pattern", status=None, limit=14)
    pattern_rows.sort(key=lambda r: (0 if r.get("status") == "active" else 1, -(int(r.get("sample_size") or 0))))
    return {
        "paper_only": True,
        "source": "upside_scout",
        "evaluated_count": evaluated,
        "correct_count": correct,
        "target_hit_count": target_hits,
        "eventual_hit_count": eventual_hits,
        "pending_count": pending,
        "directional_accuracy": (correct / evaluated) if evaluated else None,
        "target_hit_rate": (target_hits / evaluated) if evaluated else None,
        "eventual_hit_rate": (eventual_hits / evaluated) if evaluated else None,
        "shadow": shadow,
        "patterns": pattern_rows,
        "horizons": horizons,
        "recent": recent,
        "evaluator": dict(_forecast_evaluation_state),
    }


@router.get("/api/reports/chat-predictions")
async def get_chat_predictions_report(symbol: str | None = None, limit: int = 50):
    """Chat M5/M15 prediction journal: measured success + LLM postmortems + insights."""
    horizons = await database.get_chat_prediction_aggregates()
    recent = await database.get_chat_predictions(symbol=symbol, limit=limit)
    insights = await database.get_chat_prediction_insights(limit=12)
    evaluated = sum(int(row.get("evaluated_count") or 0) for row in horizons.get("horizons", []))
    correct = sum(int(row.get("correct_count") or 0) for row in horizons.get("horizons", []))
    pending = sum(int(row.get("pending_count") or 0) for row in horizons.get("horizons", []))
    analyzed = sum(int(row.get("analyzed_count") or 0) for row in horizons.get("horizons", []))
    for row in horizons.get("horizons", []):
        count = int(row.get("evaluated_count") or 0)
        row["directional_accuracy"] = (int(row.get("correct_count") or 0) / count) if count else None
    for row in horizons.get("symbols", []):
        count = int(row.get("evaluated_count") or 0)
        row["directional_accuracy"] = (int(row.get("correct_count") or 0) / count) if count else None
    auto_trade_enabled = (
        config.CHAT_PREDICTION_AUTO_TRADE_ENABLED
        and (await database.get_llm_setting("llm_paper_trade_enabled", "0")) == "1"
    )
    return {
        "paper_only": True,
        "evaluated_count": evaluated,
        "correct_count": correct,
        "pending_count": pending,
        "analyzed_count": analyzed,
        "directional_accuracy": (correct / evaluated) if evaluated else None,
        "horizons": horizons.get("horizons", []),
        "symbols": horizons.get("symbols", []),
        "insights": insights,
        "recent": recent,
        "learning_state": dict(_chat_prediction_learning_state),
        "pattern_state": dict(_chat_pattern_state),
        "auto_trade": {
            "enabled": bool(auto_trade_enabled),
            "config": {
                "min_pattern_matches": config.CHAT_PREDICTION_MIN_PATTERN_MATCHES,
                "high_confidence_matches": config.CHAT_PREDICTION_HIGH_CONFIDENCE_MATCHES,
                "tp_pct": config.CHAT_PREDICTION_TP_PCT,
                "sl_pct": config.CHAT_PREDICTION_SL_PCT,
                "max_hold_seconds": config.CHAT_PREDICTION_MAX_HOLD_SEC,
                "max_open_positions": config.CHAT_PREDICTION_MAX_OPEN_POSITIONS,
                "order_value_try": config.CHAT_PREDICTION_ORDER_VALUE_TRY,
            },
            "state": {key: value for key, value in _chat_auto_trade_state.items() if key != "last_enqueued"},
        },
    }


@router.get("/api/reports/chat-predictions/insights")
async def get_chat_prediction_insights_endpoint(symbol: str | None = None, horizon_minutes: int | None = None):
    """Learned lessons from analyzed chat predictions; read-only."""
    rows = await database.get_chat_prediction_insights(symbol=symbol, horizon_minutes=horizon_minutes, limit=20)
    return {"paper_only": True, "insights": rows, "learning_state": dict(_chat_prediction_learning_state)}


_chat_prediction_replay_state = {
    "status": "idle",
    "running": False,
    "started_at": None,
    "finished_at": None,
    "progress": 0,
    "total": 0,
    "message": None,
    "result": None,
}


async def _run_chat_prediction_replay(symbols: list[str], lookback_hours: int, horizons: list[int], step_minutes: int):
    """Background replay job; state is polled by the reports UI."""

    def log(message: str):
        _chat_prediction_replay_state["message"] = message

    try:
        runner = chat_prediction_replay.ReplayRunner(
            symbols,
            lookback_hours=lookback_hours,
            horizons=horizons,
            step_minutes=step_minutes,
            fetch_klines=fetch_klines,
            log=log,
        )
        _chat_prediction_replay_state["total"] = len(runner.symbols)
        result = await runner.run()
        _chat_prediction_replay_state["result"] = result
        _chat_prediction_replay_state["status"] = "completed" if result.get("status") == "ok" else "failed"
        _chat_prediction_replay_state["message"] = None if result.get("status") == "ok" else result.get("message")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Chat prediction replay failed: %s", exc)
        _chat_prediction_replay_state["status"] = "failed"
        _chat_prediction_replay_state["message"] = str(exc)
    finally:
        _chat_prediction_replay_state["running"] = False
        _chat_prediction_replay_state["finished_at"] = time.time()


@router.get("/api/reports/chat-predictions/replay")
async def get_chat_prediction_replay(
    lookback_hours: int = 6,
    horizons: str = "5,15",
    step_minutes: int | None = None,
    symbols: str | None = None,
    refresh: bool = False,
):
    """Causal replay backtest of the chat M5/M15 candidate pipeline.

    Default: last 6 hours, both horizons, at most 20 active symbols. Public
    data only; read-only research that never writes the prediction journal.
    """
    try:
        horizon_list = sorted({int(item) for item in str(horizons).split(",") if item.strip()})
    except ValueError:
        raise HTTPException(status_code=400, detail="horizons virgülle ayrılmış sayı olmalı, örn. 5,15")
    horizon_list = [value for value in horizon_list if value in (5, 15)] or [5, 15]
    lookback_hours = max(1, min(int(lookback_hours), 48))
    step_minutes = max(max(horizon_list), min(int(step_minutes or max(horizon_list)), 240))
    if symbols and symbols.strip():
        symbol_list = [token.strip().upper() for token in symbols.split(",") if token.strip()][:20]
    else:
        symbol_list = [str(symbol).upper() for symbol in config.SYMBOLS][:20]
    if refresh or not _chat_prediction_replay_state.get("result") or not _chat_prediction_replay_state.get("running"):
        if not _chat_prediction_replay_state.get("running"):
            _chat_prediction_replay_state.update(
                {
                    "status": "running",
                    "running": True,
                    "started_at": time.time(),
                    "finished_at": None,
                    "progress": 0,
                    "message": "1m verileri yükleniyor…",
                    "result": None,
                }
            )
            _start_background(
                partial(_run_chat_prediction_replay, symbol_list, lookback_hours, horizon_list, step_minutes),
                "chat-prediction-replay",
            )
    return {
        "paper_only": True,
        "state": dict(_chat_prediction_replay_state),
        "parameters": {
            "lookback_hours": lookback_hours,
            "horizons": horizon_list,
            "step_minutes": step_minutes,
            "symbols": symbol_list,
        },
    }


@router.get("/api/reports/overview")
async def get_report_overview(day: str | None = None, include_archived: bool = False):
    """Admin Rapor Merkezi Özet sekmesi: yalnız AUTO_PAPER (monitoring bildiriminden
    tetiklenen otonom) işlem verilerini gösterir. Belirtilen güne (varsayılan: bugün) göre filtrelenir.

    `include_archived=True` → "arşivi göster": RAPOR BAŞLANGICI öncesi veri de sayılır.
    """
    decision_summary = await database.get_report_decision_summary()
    ap_stats = await database.get_auto_paper_stats(day=day, ignore_reports_baseline=include_archived)
    master_surge_stats = await database.get_auto_paper_stats(
        confluence_4way_only=True, day=day, ignore_reports_baseline=include_archived
    )
    symbols = await database.get_auto_paper_symbol_breakdown(day=day, ignore_reports_baseline=include_archived)
    try:
        balance = await database.get_wallet_balance("TRY")
    except Exception:
        balance = None
    now = time.time()
    total_pnl = (ap_stats or {}).get("total_pnl_try", 0) or 0
    total_commission = round(sum(float(s.get("commission") or 0) for s in symbols), 2)
    overall = {
        "trade_count": (ap_stats or {}).get("closed", 0) or 0,
        "net_pnl": round(total_pnl, 2),
        "winning": (ap_stats or {}).get("winning", 0) or 0,
        "commission": total_commission,
        "open_positions": (ap_stats or {}).get("open", 0) or 0,
        "try_balance": balance or 0,
    }
    # Self-Learning Bias Özeti
    try:
        from app.surge_learning import bias_summary

        learning_bias_summary = bias_summary()
    except Exception:
        learning_bias_summary = {"enabled": False, "symbol_count": 0}

    return _json_safe_positions(
        {
            "paper_only": True,
            "generated_at": now,
            "day": day or "today",
            "overall": overall,
            "master_surge_stats": master_surge_stats,
            "learning_bias": learning_bias_summary,
            "symbols": symbols,
            "decision_summary": decision_summary[:40],
            "open_positions": [],
        }
    )


@router.get("/api/reports/rising-signals")
async def get_report_rising_signals(
    limit: int = 100, kind: str | None = None, days: float = 7.0, include_archived: bool = False
):
    """YÜKSELİŞ EĞİLİMİ sekmesi (R4, 2026-09-14).

    MACD MONITOR'ün kanıtlanmış öncülerinden türeyen erken/yükseliş sinyallerinin
    isabet ölçümü. Kaynak `rising_alerts` tablosudur — `velocity_candidates`
    kalibrasyon istatistiklerinden AYRI tutulur (eşik besleyicisi kirlenmesin).

    `live`: MACD snapshot'ından şu an geçerli adaylar (canlı durum).
    `stats`: seçilen dönem için toplam / ölçülen / isabet oranı / ort. MFE-MAE.
    `include_archived=True` → RAPOR BAŞLANGICI öncesi veri de sayılır.
    """
    limit = max(1, min(500, int(limit)))
    stats = await database.get_rising_stats(
        days=float(days), ignore_reports_baseline=include_archived, apply_radar_floor=True
    )
    signals = await database.list_rising_alerts(
        limit=limit, kind=kind or None, ignore_reports_baseline=include_archived, apply_radar_floor=True
    )
    try:
        from app import rising_signals as rising

        live = rising.rising_summary_payload()
    except Exception as exc:
        logger.debug("rising canlı özet alınamadı: %s", exc)
        live = None
    return {"paper_only": True, "generated_at": time.time(), "stats": stats, "signals": signals, "live": live}


@router.get("/api/reports/macd-mtf")
async def get_macd_mtf_report(days: int = 14, limit: int = 1000, include_archived: bool = False):
    """MACD MTF konfluans ölçüm raporu (2026-09-26).

    Bildirim ANINDAKI konfluans snapshot'ı (`macd_mtf_verdict/confluence`) ile
    pencere sonu ölçülen gerçek sonucu (HEDEFE_ULTI/STOP/SURE_DOLDU + MFE/MAE)
    grup bazında karşılaştırır: kullanıcının "MTF MACD" metodu eşiklere
    bağlanmadan ÖNCE kanıt üretilir.

    PRE-REGISTERED KARAR KURALI (veri görülmeden önce sabitlendi): GÜÇLÜ
    grubun dokunma oranı ZAYIF'tan en az +10 puan yüksek VE grup başına
    >= 30 ölçülmüş olay varsa konfluans eşiklere girer (warm terfisi /
    fake kapısı); aksi halde yalnız bilgi rozeti olarak kalır.

    `include_archived=True` → RAPOR BAŞLANGICI öncesi bildirimler de sayılır.
    """
    days = max(1, min(int(days), 60))
    rows = await database.list_macd_mtf_report(
        days=days, limit=max(1, min(int(limit), 2000)), ignore_reports_baseline=include_archived, apply_radar_floor=True
    )
    order = {"GÜÇLÜ": 0, "ORTA": 1, "ZAYIF": 2, "YOK": 3}
    groups: dict[str, dict] = {}
    # DENETİM (2026-10-07): buradaki `getattr` yedeği 1.5'ti ama gerçek stop
    # tabanı `AUTO_PAPER_SL_PCT_DEFAULT` = 5.0 (config.py). Yedek literal
    # yanlış olduğu için, nitelik bir gün tanımsız kalırsa "sahte sinyal"
    # eşiği 5.0 yerine 1.5 uygulanır ve -%1.5 ile -%5 arasında düşen sinyaller
    # haksız yere SAHTE sayılırdı. Doğrudan okuyoruz: nitelik her zaman tanımlı,
    # eksikse sessiz yanlış sayı yerine gürültülü hata doğrudur.
    fake_threshold_pct = -float(config.AUTO_PAPER_SL_PCT_DEFAULT)
    for r in rows:
        verdict = str(r.get("macd_mtf_verdict") or "YOK")
        g = groups.setdefault(
            verdict,
            {
                "verdict": verdict,
                "count": 0,
                "measured": 0,
                "touched": 0,
                "stopped": 0,
                "expired": 0,
                "_mfe": 0.0,
                "_mae": 0.0,
                "_fakes": 0,
            },
        )
        g["count"] += 1
        if not r.get("outcome_status"):
            continue  # penceresi dolmamış sinyal — henüz ölçülemedi
        g["measured"] += 1
        if r["outcome_status"] == "HEDEFE_ULTI":
            g["touched"] += 1
        elif r["outcome_status"] == "STOP":
            g["stopped"] += 1
        else:
            g["expired"] += 1
        mfe, mae = r.get("mfe_pct"), r.get("mae_pct")
        if mfe is not None:
            g["_mfe"] += float(mfe)
        if mae is not None:
            g["_mae"] += float(mae)
            if float(mae) <= fake_threshold_pct:
                g["_fakes"] += 1
    group_list = []
    for g in groups.values():
        measured = g["measured"]
        group_list.append(
            {
                "verdict": g["verdict"],
                "count": g["count"],
                "measured": measured,
                "touched": g["touched"],
                "stopped": g["stopped"],
                "expired": g["expired"],
                "touch_rate_pct": round(g["touched"] / measured * 100.0, 1) if measured else None,
                "avg_mfe_pct": round(g["_mfe"] / measured, 2) if measured else None,
                "avg_mae_pct": round(g["_mae"] / measured, 2) if measured else None,
                "fake_rate_pct": round(g["_fakes"] / measured * 100.0, 1) if measured else None,
            }
        )
    group_list.sort(key=lambda x: order.get(x["verdict"], 9))
    recent_keys = (
        "id",
        "symbol",
        "macd_mtf_verdict",
        "macd_mtf_confluence",
        "outcome_status",
        "mfe_pct",
        "mae_pct",
        "score",
        "target_pct",
        "detected_at",
        "mode",
    )
    recent = [{k: r.get(k) for k in recent_keys} for r in rows[:30]]
    return {
        "paper_only": True,
        "generated_at": time.time(),
        "days": days,
        "total": len(rows),
        "fake_threshold_pct": fake_threshold_pct,
        "groups": group_list,
        "recent": recent,
    }


@router.get("/api/reports/daily-first-notification")
async def get_daily_first_notification_report(days: int = 7):
    """GÜNÜN İLK BİLDİRİMİ raporu (2026-10-25; app/daily_first_notification.py, migration 029).

    Son `days` Europe/Istanbul günü (bugün dahil) için sembol başına günün ilk bildirimi ve o andan gün
    sonuna kadar ölçülen MFE (en yüksek high'a yükseliş, >= 0) / MAE (en düşük low'a düşüş, <= 0 NEGATİF).
    Zamanlar epoch saniye; arayüz Europe/Istanbul'a çevirir. `summary`: gün başına adet, ort. MFE,
    ort. MAE, MFE >= %1 olan sembollerin payı (ölçülmüş satırlar üzerinden).
    """
    from app import push_daily_counter

    days = max(1, min(int(days), 60))
    now = time.time()
    since_key = push_daily_counter.day_key(push_daily_counter.day_start(now) - (days - 1) * 86400 + 3600)
    rows = await database.list_daily_first_notifications(since_key)
    row_keys = (
        "id",
        "symbol",
        "day_key",
        "first_notification_id",
        "first_ts",
        "first_price",
        "mfe_pct",
        "mfe_ts",
        "mae_pct",
        "mae_ts",
        "last_tracked_ts",
        "finalized",
    )
    out_rows = [{k: r.get(k) for k in row_keys} for r in rows]
    per_day: dict[str, dict] = {}
    for r in out_rows:
        d = per_day.setdefault(
            str(r["day_key"]),
            {
                "day_key": str(r["day_key"]),
                "count": 0,
                "measured": 0,
                "finalized": 0,
                "_mfe": 0.0,
                "_mae": 0.0,
                "_mae_n": 0,
                "_ge1": 0,
            },
        )
        d["count"] += 1
        if r.get("finalized"):
            d["finalized"] += 1
        if r.get("mfe_pct") is not None:
            d["measured"] += 1
            d["_mfe"] += float(r["mfe_pct"])
            if float(r["mfe_pct"]) >= 1.0:
                d["_ge1"] += 1
        if r.get("mae_pct") is not None:
            d["_mae"] += float(r["mae_pct"])
            d["_mae_n"] += 1
    summary = []
    for d in per_day.values():
        measured = d["measured"]
        summary.append(
            {
                "day_key": d["day_key"],
                "count": d["count"],
                "measured": measured,
                "finalized": d["finalized"],
                "avg_mfe_pct": round(d["_mfe"] / measured, 2) if measured else None,
                "avg_mae_pct": round(d["_mae"] / d["_mae_n"], 2) if d["_mae_n"] else None,
                "mfe_ge_1_share_pct": round(d["_ge1"] / measured * 100.0, 1) if measured else None,
            }
        )
    summary.sort(key=lambda x: x["day_key"], reverse=True)
    return {
        "paper_only": True,
        "generated_at": now,
        "days": days,
        "since_day_key": since_key,
        "today_day_key": push_daily_counter.day_key(now),
        "mae_sign": "negative",
        "total": len(out_rows),
        "summary": summary,
        "rows": out_rows,
    }


@router.get("/api/reports/symbols")
async def get_report_symbols(limit: int = 200, day: str | None = None, include_archived: bool = False):
    """Sembol bazlı detaylı rapor: net PnL, başarı, MFE/DD ve ilk/son işlem.

    `include_archived=True` → RAPOR BAŞLANGICI öncesi veri de sayılır.
    """
    limit = max(1, min(int(limit) or 200, 500))
    breakdown = await database.get_report_trade_breakdown(day=day, ignore_reports_baseline=include_archived)
    symbols = [dict(row) for row in breakdown.get("symbols", [])][:limit]

    # Auto paper sembollerini de ekle / birleştir
    ap_symbols = await database.get_auto_paper_symbol_breakdown(day=day, ignore_reports_baseline=include_archived)
    existing_syms = {str(s.get("symbol", "")).upper() for s in symbols}
    for ap in ap_symbols:
        sym = str(ap.get("symbol", "")).upper()
        if sym not in existing_syms:
            symbols.append(
                {
                    "symbol": sym,
                    "trade_count": ap.get("trade_count", 0),
                    "winning": ap.get("winning", 0),
                    "win_rate": ap.get("win_rate", 0.0),
                    "net_pnl": ap.get("net_pnl", 0.0),
                    "commission": ap.get("commission", 0.0),
                    "avg_mfe_pct": None,
                    "avg_dd_pct": None,
                    "first_seen": None,
                    "last_seen": None,
                }
            )
            existing_syms.add(sym)

    velocity = await database.get_report_symbol_velocity_quality(day=day, ignore_reports_baseline=include_archived)
    velocity_by_symbol = {str(row.get("symbol", "")).upper(): row for row in velocity}
    for row in symbols:
        sym = str(row.get("symbol", "")).upper()
        vrow = velocity_by_symbol.get(sym) or {}
        row["velocity_evaluated"] = int(vrow.get("evaluated") or 0)
        row["velocity_touched"] = int(vrow.get("touched") or 0)
        ev = int(vrow.get("evaluated") or 0)
        row["velocity_touch_rate"] = round(int(vrow.get("touched") or 0) / ev * 100, 2) if ev else None
    return {"paper_only": True, "symbols": symbols, "total": len(symbols), "day": day or "today"}


@router.get("/api/reports/autonomous-log")
async def get_report_autonomous_log(
    limit: int = 200, offset: int = 0, symbol: str = "", strategy: str = "", include_archived: bool = False
):
    """Geçmiş otonom işlem akışı (signals) — yönetici raporu için salt okunur.

    `include_archived=True` → RAPOR BAŞLANGICI öncesi kayıtlar da listelenir.
    """
    limit = max(1, min(int(limit) or 200, 500))
    offset = max(0, int(offset) or 0)
    rows = await database.get_report_autonomous_log(
        limit=limit, offset=offset, symbol=symbol, strategy=strategy, ignore_reports_baseline=include_archived
    )
    return {
        "paper_only": True,
        "rows": rows,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + len(rows) if len(rows) == limit else None,
    }


@router.get("/api/reports/self-learning")
async def get_report_self_learning(limit: int = 12):
    """Self-learning sistem özeti: dersler + velocity pattern kırılımı + ML durumu.

    Salt okunur; öğrenme sistemi durumunu ve türetilmiş dersleri raporlar.
    Öğrenme hiçbir zaman aktif strateji parametrelerini değiştirmez.
    """
    limit = max(1, min(int(limit) or 12, 50))
    from app.self_learning import build_learning_context

    trades = await database.get_trades(limit=200)
    learning = build_learning_context(trades, limit=200)
    lessons = await database.get_llm_forecast_lessons(limit=limit)
    velocity_patterns = await database.get_velocity_pattern_hit_rates()
    ml_artifact = await database.get_latest_ml_model_artifact()
    return {
        "paper_only": True,
        "learning": learning,
        "lessons": lessons,
        "velocity_patterns": velocity_patterns,
        "ml_artifact": ml_artifact,
    }


@router.get("/api/reports/autonomous-decisions")
async def get_report_autonomous_decisions(limit: int = 100, offset: int = 0, symbol: str = "", strategy: str = ""):
    """Karar logu özeti (decision_logs) — yönetici raporu için salt okunur."""
    limit = max(1, min(int(limit) or 100, 300))
    offset = max(0, int(offset) or 0)
    decisions = await database.get_decision_logs(
        limit=limit, offset=offset, symbol=symbol or None, strategy=strategy or None
    )
    summary = await database.get_report_decision_summary(symbol=symbol, limit=30)
    return {
        "paper_only": True,
        "decisions": decisions,
        "summary": summary,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + len(decisions) if len(decisions) == limit else None,
    }


@router.get("/api/reports/capital-lock")
async def get_capital_lock_report():
    """Read-only capital-lock outcomes; never changes positions or rules."""
    return await database.get_capital_lock_report()


@router.get("/api/microstructure-snapshots/{symbol}")
async def get_microstructure_snapshots(symbol: str, limit: int = 500, start: float = 0, end: float = 0):
    """Return archived live spread/depth samples; read-only and paper-only."""
    safe_limit = max(1, min(int(limit), 5000))

    def op(conn):
        clauses = ["symbol=?"]
        values = [symbol.upper()]
        if start:
            clauses.append("captured_at>=?")
            values.append(float(start))
        if end:
            clauses.append("captured_at<=?")
            values.append(float(end))
        values.append(safe_limit)
        rows = conn.execute(
            f"SELECT * FROM microstructure_snapshots WHERE {' AND '.join(clauses)} ORDER BY captured_at DESC LIMIT ?",
            values,
        ).fetchall()
        return [dict(row) for row in rows]

    return {
        "symbol": symbol.upper(),
        "snapshots": await database._run_db(op),
        "source": "binance_tr_public_archived",
        "paper_only": True,
    }


@router.get("/api/research/ma-cascade-shadow")
async def ma_cascade_shadow_status(limit: int = 200, symbol: str = ""):
    """Read-only paper research events for the 1m SMA(7/25/99) hypothesis.

    DENETİM 2.7 (2026-09-26): Bu strateji 2026-09-04'te kaldırıldı; `config.py`
    içinde `SMA_CASCADE_*` tanımları SİLİNDİ. Endpoint korumasız `config.SMA_...`
    erişimiyle her çağrıda `AttributeError` → 500 veriyordu. Tanımları
    `config.py`'ye geri koymak yerine (o dosya başka ajanın sahipliğinde)
    burada `getattr(..., None)` ile korunur: özellik kapalıysa endpoint 200 döner,
    `enabled: False` ve boş `events` bildirir — 500 değil.
    """

    def _cfg(name, default=None):
        return getattr(config, name, default)

    shadow_enabled = bool(_cfg("SMA_CASCADE_SHADOW_ENABLED", False))
    if not shadow_enabled:
        # Özellik kapalı: gereksiz DB sorgusu yapmadan "kapalı" yanıtı ver.
        return {
            "paper_only": True,
            "enabled": False,
            "retired": True,
            "rule": "closed 1m SMA7>SMA25 crossover, then SMA7>SMA99, then SMA25>SMA99 within the configured window",
            "windows": {
                "max_sequence_minutes": _cfg("SMA_CASCADE_MAX_SEQUENCE_MINUTES"),
                "breakout_minutes": _cfg("SMA_CASCADE_BREAKOUT_WINDOW_MINUTES"),
                "outcome_minutes": _cfg("SMA_CASCADE_OUTCOME_WINDOW_MINUTES"),
            },
            "events": [],
            "note": "SMA_CASCADE stratejisi 2026-09-04'te kaldırıldı; uç nokta hâlâ belgelidir ama kapalıdır.",
        }

    records = await database.get_decision_logs(
        limit=min(max(1, limit) * 4, 500), symbol=symbol or None, strategy="SMA_CASCADE_SHADOW"
    )
    records = [
        row
        for row in records
        if str(row.get("decision", "")).upper()
        in {
            "CASCADE_DETECTED",
            "BREAKOUT_OBSERVED",
            "OUTCOME_30M",
        }
    ]
    return {
        "paper_only": True,
        "enabled": True,
        "rule": "closed 1m SMA7>SMA25 crossover, then SMA7>SMA99, then SMA25>SMA99 within the configured window",
        "windows": {
            "max_sequence_minutes": _cfg("SMA_CASCADE_MAX_SEQUENCE_MINUTES"),
            "breakout_minutes": _cfg("SMA_CASCADE_BREAKOUT_WINDOW_MINUTES"),
            "outcome_minutes": _cfg("SMA_CASCADE_OUTCOME_WINDOW_MINUTES"),
        },
        "events": records[: max(1, min(limit, 200))],
    }


@router.get("/api/research/universe-at")
async def research_universe_at(ts: float = 0):
    """S7/B-20: point-in-time evren anlık görüntüsü (hayatta kalma yanlılığı).

    ``ts`` verilmezse şimdiki zaman kullanılır. Salt okunurdur; yalnızca
    kaydedilmiş evren geçmişini döndürür, hiçbir şey yazmaz. Geri-test /
    replay araçları "o anda hangi semboller aktifti" sorusunu buradan
    yanıtlayabilir.
    """
    from app import universe_registry

    target = float(ts) if ts else time.time()
    result = await universe_registry.universe_at(target)
    return {**result, "requested_ts": target, "paper_only": True}


@router.get("/api/decisions")
async def get_decisions(limit: int = 500, offset: int = 0, symbol: str = "", strategy: str = ""):
    return {
        "decisions": await database.get_decision_logs(limit, symbol or None, strategy or None, offset),
        "limit": limit,
        "offset": offset,
    }


@router.get("/api/llm/tool-logs")
async def get_llm_tool_logs(limit: int = 500):
    return {"logs": await database.get_llm_tool_logs(limit)}


@router.get("/api/reports/llm-vs-rules")
async def get_llm_vs_rules_report(day: str | None = None, limit: int = 500, include_archived: bool = False):
    """Kural bazlı otonom işlemler ile LLM İkinci Göz kararlarını karşılaştırır."""
    limit = max(1, min(int(limit), 2000))
    res = await database.get_llm_vs_rules_comparison(day=day, limit=limit, include_archived=include_archived)
    return {
        "paper_only": True,
        "day": day or "today",
        "stats": res["stats"],
        "trades": res["trades"],
        "total": len(res["trades"]),
        "include_archived": include_archived,
    }


@router.get("/api/reports/llm-vs-rules/csv")
async def get_llm_vs_rules_csv(day: str | None = None, limit: int = 1000, include_archived: bool = False):
    """Karşılaştırmalı analiz tablosunu Excel uyumlu UTF-8 CSV olarak dışa aktarır."""
    import csv
    import io
    from fastapi.responses import Response

    limit = max(1, min(int(limit), 5000))
    res = await database.get_llm_vs_rules_comparison(day=day, limit=limit, include_archived=include_archived)
    trades = res.get("trades", [])

    output = io.StringIO()
    # Excel Türkçe karakter uyumu için BOM yaz
    output.write("\ufeff")
    writer = csv.writer(output, delimiter=";")

    # Başlık satırı
    headers = [
        "İşlem ID",
        "Sembol",
        "Durum",
        "Giriş Zamanı",
        "Çıkış Zamanı",
        "Giriş Fiyatı",
        "Çıkış Fiyatı",
        "İşlem Tutarı (TRY)",
        "Net PnL (TRY)",
        "Net PnL (%)",
        "Çıkış Nedeni",
        "Radar Skoru",
        "Hedef (%)",
        "LLM Kararı",
        "LLM Güven (%)",
        "Karşılaştırma Sonucu",
        "LLM Açıklaması",
    ]
    writer.writerow(headers)

    for t in trades:
        entry_dt = (
            datetime.fromtimestamp(t["entry_time"], tz=timezone(timedelta(hours=3))).strftime("%Y-%m-%d %H:%M:%S")
            if t.get("entry_time")
            else ""
        )
        exit_dt = (
            datetime.fromtimestamp(t["exit_time"], tz=timezone(timedelta(hours=3))).strftime("%Y-%m-%d %H:%M:%S")
            if t.get("exit_time")
            else ""
        )
        writer.writerow(
            [
                t.get("trade_id", ""),
                t.get("symbol", ""),
                t.get("status", ""),
                entry_dt,
                exit_dt,
                f"{float(t.get('entry_price') or 0):.6f}".replace(".", ","),
                f"{float(t.get('exit_price') or 0):.6f}".replace(".", ",") if t.get("exit_price") else "",
                f"{float(t.get('order_value_try') or 0):.2f}".replace(".", ","),
                f"{float(t.get('pnl') or 0):.2f}".replace(".", ","),
                f"{float(t.get('pnl_pct') or 0):.2f}%".replace(".", ","),
                t.get("exit_reason", "") or "",
                t.get("notification_score", "") or "",
                f"{float(t.get('notification_target_pct') or 0):.2f}%".replace(".", ",")
                if t.get("notification_target_pct")
                else "",
                t.get("llm_verdict", "DEĞERLENDİRİLMEDİ") or "DEĞERLENDİRİLMEDİ",
                f"%{int(t['llm_confidence'])}" if t.get("llm_confidence") is not None else "",
                t.get("comparison_label", ""),
                (t.get("llm_summary") or "").replace(";", " - ").replace("\n", " "),
            ]
        )

    csv_data = output.getvalue()
    filename = f"kural_vs_llm_karsilastirma_{day or 'bugun'}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
