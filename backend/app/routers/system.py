"""Health, memory and migration system routes."""

import asyncio
import os
import time
import logging
from functools import partial

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from app.config import config
from app import database
from app.state import market, analyzer
from app.api_common import _start_background, _background_tasks, rate_limit
from app.api_common import loop_health, get_task, is_shutting_down
from app import memory_service
from app import migration_monitor
from app.embedding_worker import worker as embedding_worker, trade_document, signal_document
from app.memory_service import build_document
from app.ws_runtime import ws_manager
import math
import json
from app.binance_tr_public import klines as fetch_klines
from app.technical_analysis import calculate_snapshot
from app import llm_analysis
from app.api_common import _main_pg_pool

logger = logging.getLogger("scalper.system")
router = APIRouter()


_embedding_backfill = {
    "status": "idle",
    "queued": 0,
    "total_candidates": 0,
    "skipped": 0,
    "model_id": None,
    "scope": "trades_only",
    "cancel_requested": False,
    "started_at": None,
    "finished_at": None,
    "message": None,
}
_embedding_repair = {"status": "idle", "queued": 0, "message": None}

# 2026-10-15 (denetim düzeltmesi, §5 P1): /health sabit "alive" dönüyordu —
# event loop kilitlense ya da strateji döngüsü kalıcı olarak düşse bile
# konteyner "healthy" kalıyordu ("canlı ama ölü"). Artık uç, süpervizörün
# döngü kaydına (`api_common.loop_health` + `get_task`) ve market akışının
# son olay zamanına bakar; aşağıdaki durumlardan biri varsa 503 döner:
#   * kritik bir döngü `MAX_BACKGROUND_RESTARTS` sonrası KALICI "failed",
#   * kritik bir döngünün görevi bitmiş/ölmüş (respawn edilmemiş),
#   * market akışı çalışıyor görünürken son olay `SCALPER_HEALTH_STALE_SEC`
#     saniyeden eski (varsayılan 120; 0 → bu kontrol kapalı).
# Ucuz kalır: sembol taraması/DB sorgusu YOK; yalnızca sözlük okumaları.
# Kritik döngü listesi env ile değiştirilebilir (virgülle ayrılmış isimler).
_HEALTH_CRITICAL_LOOPS_DEFAULT = ("market-connect", "strategy-loop", "ws-broadcast")


def _health_stale_sec() -> float:
    try:
        return max(0.0, float(os.getenv("SCALPER_HEALTH_STALE_SEC", "120") or 0))
    except (TypeError, ValueError):
        return 120.0


def _health_critical_loops() -> tuple[str, ...]:
    raw = os.getenv("SCALPER_HEALTH_CRITICAL_LOOPS", "").strip()
    if not raw:
        return _HEALTH_CRITICAL_LOOPS_DEFAULT
    return tuple(name.strip() for name in raw.split(",") if name.strip())


def _health_loop_states() -> tuple[dict, list[str]]:
    """Kritik döngülerin durumunu ve 503 gerektiren sebepleri döndür.

    Durumlar: ``running`` / ``starting`` (henüz kaydedilmedi — açılış
    sürüyor, ceza YOK) / ``failed`` (süpervizör vazgeçti) / ``dead`` (görev
    bitmiş ama respawn yok) / ``stopping`` (kapanış sırasında normal).
    """
    snapshot = loop_health()
    failed = snapshot.get("failed", {}) or {}
    counters = snapshot.get("restart_counters", {}) or {}
    shutting_down = is_shutting_down()
    states: dict = {}
    reasons: list[str] = []
    for name in _health_critical_loops():
        task = get_task(name)
        if name in failed:
            state = "failed"
        elif task is None:
            state = "starting"
        elif task.done():
            state = "stopping" if shutting_down else "dead"
        else:
            state = "running"
        states[name] = {"state": state, "restarts": int(counters.get(name, 0) or 0)}
        if state in ("failed", "dead"):
            reasons.append(f"loop:{name}:{state}")
    return states, reasons


@router.get("/health")
async def health():
    # 2026-09-26 (deploy düzeltmesi): bu uç container healthcheck'inin
    # hedefi. Önceden TÜM semboller için `market.data_freshness()` çağırıyordu
    # (310 sembol × senkron sözlük/len hesabı) ve ayrıca `analyzer.positions`
    # ile `market.symbols` üzerinde tam tarama yapıyordu. Açılışta history
    # backfill'i event loop'u meşgul ettiği için bu uç zaman aşımına
    # uğruyor, container "unhealthy" oluyor ve Coolify deploy'u başarısız
    # sayıyordu.
    #
    # Liveness SÖZLEŞMESİ: bu uç SADECE sürecin ayakta olduğunu ve
    # market akışının bağlı olup olmadığını bildirir. "Piyasa taze mi"
    # sorusu bir hazırlık (readiness) sorusudur ve `/api/system/health`
    # (kimlik doğrulamalı) ile `market.data_freshness` üzerinden verilir.
    # Liveness, tazelik KOŞULU üzerinden karar verirse, veri geciktiğinde
    # yeniden başlatma tetiklenir — bu da aracın kurtarılmasını engeller.
    #
    # 2026-10-15 (denetim düzeltmesi, §5 P1): "sembol başına tazelik" hâlâ
    # readiness'tedir; burada eklenen YALNIZ süreç-içi döngü canlılığı
    # (süpervizör kaydı) ve market akışının TEK bir "son olay" zaman damgası
    # (`market.last_event_at`, WS ∪ REST). Akış `running` iken 120 sn boyunca
    # hiç olay gelmemesi "döngü kilitli/ölü" demektir; yeniden başlatma bu
    # durumda kurtarmanın ta kendisidir. Gövde biçimi geriye uyumlu: 200'de
    # eski anahtarlar aynen kalır, `loops` ayrıntısı EKLENİR; 503'te aynı
    # gövde `status: "unhealthy"` + `reasons` ile döner.
    loop_states, reasons = _health_loop_states()
    stale_sec = _health_stale_sec()
    last_event_at = getattr(market, "last_event_at", None)
    market_running = bool(getattr(market, "running", False))
    heartbeat_age = None
    if last_event_at:
        try:
            heartbeat_age = max(0.0, time.time() - float(last_event_at))
        except (TypeError, ValueError):
            heartbeat_age = None
    if (
        stale_sec > 0
        and market_running
        and heartbeat_age is not None
        and heartbeat_age > stale_sec
        and not is_shutting_down()
    ):
        reasons.append(f"market_heartbeat_stale:{heartbeat_age:.0f}s>{stale_sec:.0f}s")
    body = {
        "status": "unhealthy" if reasons else "alive",
        "mode": "paper",
        "market_data": "binance_tr_public",
        "market_running": market_running,
        "history_loaded": bool(getattr(market, "history_loaded", False)),
        "tracked_symbols": len(getattr(market, "symbols", ()) or ()),
        # G-30: /health kimlik doğrulamasız bir yoldur; açık pozisyon sembolleri
        # (hangi sembollerde pozisyon var) sızdırılmamalı. Yalnız sayı verilir;
        # sembol listesi kimlik doğrulamalı /api/positions'tan alınır.
        "open_position_count": len(getattr(analyzer, "positions", {}) or {}),
        "loops": {
            "critical": loop_states,
            "failed": sorted((loop_health().get("failed") or {}).keys()),
            "market_heartbeat_age_sec": None if heartbeat_age is None else round(heartbeat_age, 1),
            "stale_threshold_sec": stale_sec,
        },
    }
    if reasons:
        body["reasons"] = reasons
        return JSONResponse(status_code=503, content=body)
    return body


@router.get("/api/system/health")
async def system_health():
    now_ms = time.time() * 1000
    ages = [
        max(0.0, (now_ms - float(t.get("timestamp", now_ms))) / 1000)
        for t in market.tickers.values()
        if t.get("timestamp")
    ]
    vector_status = "not_checked_until_postgres_backend_is_enabled"
    db_status = "postgres_not_configured"
    if _main_pg_pool():
        try:
            async with _main_pg_pool().acquire() as conn:
                await conn.fetchval("SELECT 1")
                vector_status = bool(
                    await conn.fetchval("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname='vector')")
                )
                db_status = "postgres_healthy"
        except Exception as exc:
            db_status = f"postgres_error:{type(exc).__name__}"
            vector_status = False
    try:
        llm_active = bool(await database.get_active_llm_config())
        llm_error = None
    except Exception as exc:
        llm_active = False
        llm_error = f"{type(exc).__name__}: {exc}"
    freshness = {symbol: market.data_freshness(symbol, "5m") for symbol in market.symbols}
    fresh_count = sum(1 for value in freshness.values() if value["ticker"]["fresh"] and value["kline"]["fresh"])
    market_degraded = market.running and bool(market.symbols) and fresh_count == 0
    overall_degraded = (
        (db_status.startswith("postgres_") and db_status != "postgres_healthy") or llm_error or market_degraded
    )
    # MAX_OPEN_POSITIONS=0 "sınırsız" demektir; analyzer float("inf") döndürür ve
    # JSON bunu temsil edemez (allow_nan=False) → API'ye null olarak çıkar.
    _max_open_raw = analyzer.max_open_positions()
    max_open_json = None if isinstance(_max_open_raw, float) and not math.isfinite(_max_open_raw) else _max_open_raw
    real_sell_enabled = os.getenv("ENABLE_REAL_BINANCE_SELL", "0").strip().lower() in {"1", "true", "yes", "on"}
    return {
        "status": "degraded" if overall_degraded else "ok",
        "generated_at": time.time(),
        "market": {
            "symbols": len(market.symbols),
            "tickers": len(market.tickers),
            "fresh_symbols": fresh_count,
            "max_ticker_age_sec": max(ages) if ages else None,
            "timeframes": market.timeframes,
            "rest_last_event_at": market.rest_last_event_at,
            "rest_error": market.rest_last_error,
            "ws_last_event_at": market.ws_last_event_at,
            "ws_error": market.ws_last_error,
            "ws_generation": market.connection_generation,
        },
        "portfolio": {
            "open_positions": len(analyzer.positions),
            "max_open_positions": max_open_json,
            "pending_paper_orders": len(analyzer.pending_orders),
        },
        "database": {
            "backend": "postgres",
            "status": db_status,
            "postgres_configured": bool(os.getenv("DATABASE_URL", "").strip()),
            "vector_extension": vector_status,
        },
        "embedding": embedding_worker.snapshot(),
        "websocket_clients": len(ws_manager.active_connections),
        "llm": {
            "configured": bool(os.getenv("LLM_ENCRYPTION_KEY", "").strip()),
            "active": llm_active,
            "error": llm_error,
        },
        "safety": {
            "paper_only": not real_sell_enabled,
            "paper_trading_core": True,
            "real_sell_enabled": real_sell_enabled,
            "memory_content_untrusted": True,
            "tool_audit_enabled": True,
        },
    }


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request):
    """Prometheus text exposition (gözlemlenebilirlik).

    NEDEN: döngü sağlığı yalnız `/health` JSON'unda ve yalnız "kalıcı başarısız"
    durumunda görünüyordu; 40 dakika sessizce takılan bir döngü fark edilmiyordu.
    Bu uç, döngü tur nabzı + restart/hata sayaçları + HTTP istek metriklerini
    Prometheus biçiminde verir.

    ERİŞİM: `metrics.metrics_allowed` → `SCALPER_METRICS_TOKEN` tanımlıysa token
    şart (`?token=` veya `Authorization: Bearer`), değilse YALNIZ loopback.
    Kimlik ara katmanında bu yol `public_paths` içindedir; kapı burada uygulanır.
    """
    from app import metrics as _metrics

    token = request.query_params.get("token")
    if not token:
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    client_host = request.client.host if request.client else None
    if not _metrics.metrics_allowed(client_host, token):
        raise HTTPException(
            status_code=403, detail="metrik erişimi kapalı: SCALPER_METRICS_TOKEN tanımlayın veya loopback'ten çağırın"
        )
    from fastapi import Response

    return Response(content=_metrics.payload(), media_type=_metrics.CONTENT_TYPE, headers={"Cache-Control": "no-store"})


@router.get("/api/system/db-stats")
async def system_db_stats(request: Request = None):
    """Veritabanı boyutu + en büyük tablolar (yönetici, salt okunur).

    NEDEN: disk şişmesi ancak log'a bakınca fark ediliyordu. Bu uç, Ayarlar
    ekranındaki "Veritabanı" kartını besler; hiçbir şey silmez.
    """
    from app.api_common import require_admin as _require_admin
    from app import db_stats

    _require_admin(request)
    return {"ok": True, **(await db_stats.snapshot(limit_tables=12))}


@router.post("/api/system/db-limit")
async def system_db_limit(request: Request = None):
    """DB boyut sınırını ayarlar (MB). 0 = koruma kapalı.

    NEDEN BURADA: sınır ortam değişkeni değil, ayar olarak tutulur; panelden
    değiştirilebilsin. Koruma yalnız sınır > 0 iken çalışır.
    """
    from app.api_common import require_admin as _require_admin
    from app import db_stats

    _require_admin(request)
    body = await request.json()
    try:
        limit = await db_stats.set_limit_mb((body or {}).get("limit_mb"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="limit_mb sayı olmalı (0 = kapalı)")
    return {"ok": True, "limit_mb": limit, "enabled": limit > 0}


@router.post("/api/system/db-deep-clean")
async def system_db_deep_clean(request: Request = None):
    """Hafıza vektörleri için derin temizlik: budama + REINDEX CONCURRENTLY + VACUUM.

    `VACUUM FULL` BİLİNÇLİ olarak çalıştırılmaz (tabloyu kilitler). Uzun sürebilir;
    aynı anda tek çalışma kilitlenmiştir.
    """
    from app.api_common import require_admin as _require_admin
    from app import db_stats, database

    _require_admin(request)
    if not _main_pg_pool():
        raise HTTPException(status_code=503, detail="PostgreSQL yapılandırılmadı")
    body = {}
    try:
        body = await request.json() or {}
    except Exception:
        body = {}
    tables = body.get("tables") or ["memory_embeddings"]
    tables = tuple(str(t) for t in tables if str(t).isalnum() or "_" in str(t))[:4] or ("memory_embeddings",)
    return await db_stats.deep_clean(tables=tables, prune=database.prune_retention)


@router.post("/api/system/db-prune")
async def system_db_prune(request: Request = None):
    """Elle budama: retention penceresini uygular ve boyut korumasını çalıştırır."""
    from app.api_common import require_admin as _require_admin
    from app import db_stats, database
    from app.config import config as _cfg

    _require_admin(request)
    if not _main_pg_pool():
        raise HTTPException(status_code=503, detail="PostgreSQL yapılandırılmadı")
    deleted = await database.prune_retention(
        days=_cfg.RETENTION_DAYS,
        microstructure_days=_cfg.MICROSTRUCTURE_RETENTION_DAYS,
        memory_days=_cfg.MEMORY_RETENTION_DAYS,
        history_days=_cfg.HISTORY_RETENTION_DAYS,
        embedding_jobs_days=_cfg.EMBEDDING_JOBS_RETENTION_DAYS,
        decision_logs_days=_cfg.DECISION_LOGS_RETENTION_DAYS,
    )
    guard = await db_stats.size_guard(prune=database.prune_retention)
    return {"ok": True, "deleted": deleted, "guard": guard, **(await db_stats.snapshot(limit_tables=12))}


@router.get("/api/memory/status")
async def memory_status():
    persistent = {"documents": 0, "embedded": 0}
    if _main_pg_pool():
        async with _main_pg_pool().acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COUNT(*) AS documents, COUNT(*) FILTER (WHERE embedding_status='ready') AS embedded FROM memory_documents"
            )
            persistent = {"documents": int(row["documents"]), "embedded": int(row["embedded"])}
    return {
        "enabled": bool(_main_pg_pool()),
        "backend": os.getenv("DB_BACKEND", "postgres"),
        "worker": embedding_worker.snapshot(),
        "persistent": persistent,
        "backfill": dict(_embedding_backfill),
        "repair": dict(_embedding_repair),
        "message": None if _main_pg_pool() else "PostgreSQL memory backend aktif değil",
    }


VOYAGE_FREE_QUOTA_TOKENS = 200_000_000
VOYAGE_DASHBOARD_URL = "https://dash.voyageai.com/"


@router.get("/api/memory/embeddings/overview")
async def memory_embeddings_overview(
    model_id: int | None = None,
    tab: str = "missing",
    source: str = "all",
    limit: int = 50,
    offset: int = 0,
):
    tab = tab if tab in ("missing", "ready", "jobs") else "missing"
    source = source if source in ("all", "trade", "signal") else "all"
    limit = max(1, min(100, int(limit)))
    offset = max(0, int(offset))

    # Modelleri settings?tab=llm ile aynı kaynaktan (`database.get_llm_config`) yükle;
    # böylece PG havuzu veya memory tablosu hatası olsa bile kayıtlı modeller listelenir.
    llm_cfg = await database.get_llm_config()
    providers_by_id = {int(p["id"]): p for p in (llm_cfg.get("providers") or []) if p.get("id") is not None}
    models = []
    for m in llm_cfg.get("models") or []:
        if str(m.get("model_type") or "").strip().lower() != "embedding":
            continue
        pid = int(m["provider_id"])
        prov = providers_by_id.get(pid) or {}
        prov_url = str(prov.get("base_url") or "")
        models.append(
            {
                "id": int(m["id"]),
                "name": m.get("name"),
                "dimensions": m.get("dimensions"),
                "enabled": bool(m.get("enabled", True)),
                "provider_id": pid,
                "provider_name": prov.get("name") or f"Provider #{pid}",
                "provider_base_url": prov_url,
                "provider_enabled": bool(prov.get("enabled", True)),
                "is_voyage": llm_analysis._is_voyage_provider(prov_url),
            }
        )

    selected_model_id = model_id
    if selected_model_id is None and models:
        active_m = next((m for m in models if m["enabled"] and m["provider_enabled"]), models[0])
        selected_model_id = int(active_m["id"])
    selected_model = next((m for m in models if m["id"] == selected_model_id), None)

    usage = await database.get_embedding_token_usage(selected_model_id)
    is_voyage = bool(selected_model and selected_model.get("is_voyage"))
    total_tokens = int(usage.get("total_tokens") or 0)
    token_usage = {
        **usage,
        "is_voyage": is_voyage,
        "free_quota_tokens": VOYAGE_FREE_QUOTA_TOKENS if is_voyage else None,
        "remaining_estimated_tokens": max(0, VOYAGE_FREE_QUOTA_TOKENS - total_tokens) if is_voyage else None,
        "dashboard_url": VOYAGE_DASHBOARD_URL if is_voyage else None,
    }

    pool = _main_pg_pool()
    if not pool:
        return {
            "enabled": False,
            "db_error": None,
            "models": models,
            "selected_model_id": selected_model_id,
            "token_usage": token_usage,
            "counts": {
                "trades_total": 0,
                "trades_embedded": 0,
                "signals_total": 0,
                "signals_embedded": 0,
                "documents": 0,
                "ready": 0,
            },
            "jobs": {
                "pending": 0,
                "queued": 0,
                "processing": 0,
                "completed": 0,
                "failed": 0,
                "active": 0,
                "last_error": None,
            },
            "progress": {"total_sources": 0, "total_embedded": 0, "total_missing": 0, "percent": 0.0, "active": False},
            "worker": embedding_worker.snapshot(),
            "backfill": dict(_embedding_backfill),
            "items": [],
            "items_total": 0,
            "limit": limit,
            "offset": offset,
        }

    trades_total = 0
    signals_total = 0
    trades_embedded = 0
    signals_embedded = 0
    doc_row = None
    job_counts = {"pending": 0, "queued": 0, "processing": 0, "completed": 0, "failed": 0}
    jobs_active = 0
    last_job_err = None
    items = []
    items_total = 0
    db_error = None

    compat_ids = None
    if selected_model_id is not None:
        try:
            compat_ids = await database.get_compatible_embedding_model_ids(int(selected_model_id))
        except Exception:
            compat_ids = [int(selected_model_id)]

    try:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            trades_total = int(await conn.fetchval("SELECT COUNT(*) FROM trades") or 0)
            signals_total = int(await conn.fetchval("SELECT COUNT(*) FROM signals") or 0)
            trades_embedded = int(
                await conn.fetchval(
                    """SELECT COUNT(*) FROM trades t
                       WHERE EXISTS (
                         SELECT 1 FROM memory_documents md
                         WHERE md.source_type IN ('trade_historical', 'trade_exit')
                           AND md.source_id = t.id::text
                           AND md.embedding_status = 'ready'
                           AND ($1::bigint[] IS NULL OR md.embedding_model_id = ANY($1::bigint[]))
                       )""",
                    compat_ids,
                )
                or 0
            )
            signals_embedded = int(
                await conn.fetchval(
                    """SELECT COUNT(*) FROM signals s
                       WHERE EXISTS (
                         SELECT 1 FROM memory_documents md
                         WHERE md.source_type = 'signal'
                           AND md.source_id = s.id::text
                           AND md.embedding_status = 'ready'
                           AND ($1::bigint[] IS NULL OR md.embedding_model_id = ANY($1::bigint[]))
                       )""",
                    compat_ids,
                )
                or 0
            )
            doc_row = await conn.fetchrow(
                "SELECT COUNT(*) AS documents, COUNT(*) FILTER (WHERE embedding_status='ready') AS ready FROM memory_documents"
            )
            job_rows = await conn.fetch("SELECT status, COUNT(*) AS cnt FROM embedding_jobs GROUP BY status")
            for jr in job_rows:
                st = str(jr["status"])
                if st in job_counts:
                    job_counts[st] = int(jr["cnt"])
            jobs_active = job_counts["pending"] + job_counts["queued"] + job_counts["processing"]
            last_job_err = await conn.fetchval(
                "SELECT last_error FROM embedding_jobs WHERE status='failed' AND last_error IS NOT NULL ORDER BY id DESC LIMIT 1"
            )

            if tab == "jobs":
                items_total = jobs_active + job_counts["failed"]
                rows = await conn.fetch(
                    """SELECT id, status, attempts, last_error,
                              EXTRACT(EPOCH FROM created_at) AS ts,
                              document->>'source_type' AS source_type,
                              document->>'source_id' AS source_id,
                              document->>'symbol' AS symbol,
                              document->>'strategy' AS strategy
                       FROM embedding_jobs
                       WHERE status IN ('pending', 'queued', 'processing', 'failed')
                       ORDER BY id DESC
                       LIMIT $1 OFFSET $2""",
                    limit,
                    offset,
                )
                items = [
                    {
                        "id": int(r["id"]),
                        "source": "signal" if r["source_type"] == "signal" else "trade",
                        "source_type": r["source_type"],
                        "source_id": r["source_id"],
                        "symbol": r["symbol"],
                        "strategy": r["strategy"],
                        "ts": float(r["ts"]) if r["ts"] is not None else None,
                        "status": r["status"],
                        "attempts": int(r["attempts"] or 0),
                        "error": r["last_error"],
                        "summary": r["last_error"] or f"Deneme: {int(r['attempts'] or 0)}",
                    }
                    for r in rows
                ]
            else:
                is_ready = tab == "ready"
                exists_op = "EXISTS" if is_ready else "NOT EXISTS"
                trade_status_sql = (
                    "'ready'"
                    if is_ready
                    else """CASE WHEN EXISTS (
                                     SELECT 1 FROM embedding_jobs j
                                     WHERE j.status IN ('pending','queued','processing')
                                       AND j.document->>'source_type' IN ('trade_historical','trade_exit')
                                       AND j.document->>'source_id' = t.id::text
                                   ) THEN 'queued' ELSE 'missing' END"""
                )
                signal_status_sql = (
                    "'ready'"
                    if is_ready
                    else """CASE WHEN EXISTS (
                                     SELECT 1 FROM embedding_jobs j
                                     WHERE j.status IN ('pending','queued','processing')
                                       AND j.document->>'source_type' = 'signal'
                                       AND j.document->>'source_id' = s.id::text
                                   ) THEN 'queued' ELSE 'missing' END"""
                )
                parts = []
                if source in ("all", "trade"):
                    parts.append(
                        f"""SELECT 'trade' AS source, t.id::text AS source_id, t.symbol, t.strategy,
                                   COALESCE(t.exit_time, t.entry_time, 0) AS ts,
                                   {trade_status_sql} AS status,
                                   t.reason AS summary
                            FROM trades t
                            WHERE {exists_op} (
                              SELECT 1 FROM memory_documents md
                              WHERE md.source_type IN ('trade_historical', 'trade_exit')
                                AND md.source_id = t.id::text
                                AND md.embedding_status = 'ready'
                                AND ($1::bigint[] IS NULL OR md.embedding_model_id = ANY($1::bigint[]))
                            )"""
                    )
                if source in ("all", "signal"):
                    parts.append(
                        f"""SELECT 'signal' AS source, s.id::text AS source_id, s.symbol, s.strategy,
                                   COALESCE(s.timestamp, 0) AS ts,
                                   {signal_status_sql} AS status,
                                   s.reason AS summary
                            FROM signals s
                            WHERE {exists_op} (
                              SELECT 1 FROM memory_documents md
                              WHERE md.source_type = 'signal'
                                AND md.source_id = s.id::text
                                AND md.embedding_status = 'ready'
                                AND ($1::bigint[] IS NULL OR md.embedding_model_id = ANY($1::bigint[]))
                            )"""
                    )
                union_sql = " UNION ALL ".join(parts)
                items_total = int(await conn.fetchval(f"SELECT COUNT(*) FROM ({union_sql}) sub", compat_ids) or 0)
                rows = await conn.fetch(
                    f"SELECT * FROM ({union_sql}) sub ORDER BY ts DESC LIMIT $2 OFFSET $3",
                    compat_ids,
                    limit,
                    offset,
                )
                items = [
                    {
                        "source": r["source"],
                        "source_id": r["source_id"],
                        "symbol": r["symbol"],
                        "strategy": r["strategy"],
                        "ts": float(r["ts"]) if r["ts"] is not None else None,
                        "status": r["status"],
                        "error": None,
                        "summary": r["summary"],
                    }
                    for r in rows
                ]
    except Exception as exc:
        logger.warning("embeddings overview DB sorgusu başarısız: %s", exc)
        db_error = str(exc)

    total_sources = trades_total + signals_total
    total_embedded = trades_embedded + signals_embedded
    total_missing = max(0, total_sources - total_embedded)
    percent = round((total_embedded / total_sources) * 100, 1) if total_sources > 0 else 0.0
    active = bool(_embedding_backfill["status"] == "running" or jobs_active > 0)

    return {
        "enabled": True,
        "db_error": db_error,
        "models": models,
        "selected_model_id": selected_model_id,
        "token_usage": token_usage,
        "counts": {
            "trades_total": trades_total,
            "trades_embedded": trades_embedded,
            "signals_total": signals_total,
            "signals_embedded": signals_embedded,
            "documents": int(doc_row["documents"]) if doc_row else 0,
            "ready": int(doc_row["ready"]) if doc_row else 0,
        },
        "jobs": {**job_counts, "active": jobs_active, "last_error": last_job_err},
        "progress": {
            "total_sources": total_sources,
            "total_embedded": total_embedded,
            "total_missing": total_missing,
            "percent": percent,
            "active": active,
        },
        "worker": embedding_worker.snapshot(),
        "backfill": dict(_embedding_backfill),
        "items": items,
        "items_total": items_total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/api/memory/backfill")
async def memory_backfill(payload: dict | None = Body(default=None), request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    if not _main_pg_pool():
        raise HTTPException(status_code=503, detail="PostgreSQL memory backend aktif değil")
    if _embedding_backfill["status"] == "running":
        return {"ok": False, **_embedding_backfill}

    req_model_id = payload.get("model_id") if isinstance(payload, dict) else None
    req_model_id = int(req_model_id) if req_model_id not in (None, "") else None
    only_missing = bool(payload.get("only_missing", True)) if isinstance(payload, dict) else True
    scope = str(payload.get("scope") or "all").strip().lower() if isinstance(payload, dict) else "all"
    if scope not in ("trades_only", "signals_30d", "all"):
        scope = "all"

    cfg = await database.get_embedding_llm_config(req_model_id)
    if not cfg:
        raise HTTPException(status_code=400, detail="Aktif embedding modeli bulunamadı")
    resolved_model_id = int(cfg["model"]["id"])

    _embedding_backfill.update(
        {
            "status": "running",
            "queued": 0,
            "total_candidates": 0,
            "skipped": 0,
            "model_id": resolved_model_id,
            "scope": scope,
            "cancel_requested": False,
            "started_at": time.time(),
            "finished_at": None,
            "message": "Kayıtlar embedding kuyruğuna alınıyor",
        }
    )

    async def enqueue_existing():
        try:
            queued = 0
            try:
                compat_ids = await database.get_compatible_embedding_model_ids(resolved_model_id)
            except Exception:
                compat_ids = [resolved_model_id]
            async with _main_pg_pool().acquire() as conn, conn.transaction():
                await conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
                if only_missing:
                    trades = [
                        dict(row)
                        for row in await conn.fetch(
                            """SELECT * FROM trades t
                               WHERE NOT EXISTS (
                                 SELECT 1 FROM memory_documents md
                                 WHERE md.source_type IN ('trade_historical', 'trade_exit')
                                   AND md.source_id = t.id::text
                                   AND md.embedding_status = 'ready'
                                   AND md.embedding_model_id = ANY($1::bigint[])
                               )
                               AND NOT EXISTS (
                                 SELECT 1 FROM embedding_jobs j
                                 WHERE j.status IN ('pending', 'queued', 'processing')
                                   AND j.document->>'source_type' IN ('trade_historical', 'trade_exit')
                                   AND j.document->>'source_id' = t.id::text
                               )
                               ORDER BY t.id""",
                            compat_ids,
                        )
                    ]
                    if scope == "trades_only":
                        signals = []
                    else:
                        window_clause = (
                            "AND COALESCE(s.timestamp, 0) >= EXTRACT(EPOCH FROM now() - interval '30 days')"
                            if scope == "signals_30d"
                            else ""
                        )
                        signals = [
                            dict(row)
                            for row in await conn.fetch(
                                f"""SELECT * FROM signals s
                                   WHERE NOT EXISTS (
                                     SELECT 1 FROM memory_documents md
                                     WHERE md.source_type = 'signal'
                                       AND md.source_id = s.id::text
                                       AND md.embedding_status = 'ready'
                                       AND md.embedding_model_id = ANY($1::bigint[])
                                   )
                                   AND NOT EXISTS (
                                     SELECT 1 FROM embedding_jobs j
                                     WHERE j.status IN ('pending', 'queued', 'processing')
                                       AND j.document->>'source_type' = 'signal'
                                       AND j.document->>'source_id' = s.id::text
                                   )
                                   {window_clause}
                                   ORDER BY s.id""",
                                compat_ids,
                            )
                        ]
                else:
                    trades = [dict(row) for row in await conn.fetch("SELECT * FROM trades ORDER BY id")]
                    if scope == "trades_only":
                        signals = []
                    elif scope == "signals_30d":
                        signals = [
                            dict(row)
                            for row in await conn.fetch(
                                "SELECT * FROM signals WHERE COALESCE(timestamp, 0) >= EXTRACT(EPOCH FROM now() - interval '30 days') ORDER BY id"
                            )
                        ]
                    else:
                        signals = [dict(row) for row in await conn.fetch("SELECT * FROM signals ORDER BY id")]

            total_candidates = len(trades) + len(signals)
            _embedding_backfill["total_candidates"] = total_candidates

            for trade in trades:
                if _embedding_backfill.get("cancel_requested"):
                    break
                doc = trade_document(
                    "historical",
                    trade.get("symbol") or "unknown",
                    trade,
                    {"action": "HISTORICAL_TRADE", "timestamp": trade.get("exit_time")},
                )
                doc["model_id"] = resolved_model_id
                queued += int(await embedding_worker.enqueue_persistent(doc))
                _embedding_backfill["queued"] = queued
            for signal in signals:
                if _embedding_backfill.get("cancel_requested"):
                    break
                doc = signal_document(signal)
                doc["model_id"] = resolved_model_id
                queued += int(await embedding_worker.enqueue_persistent(doc))
                _embedding_backfill["queued"] = queued

            cancelled = bool(_embedding_backfill.get("cancel_requested"))
            _embedding_backfill.update(
                {
                    "status": "idle" if cancelled else "completed",
                    "queued": queued,
                    "finished_at": time.time(),
                    "message": "Kuyruk durduruldu"
                    if cancelled
                    else (
                        "Embedding kuyruğu hazır; worker kayıtları işliyor"
                        if queued > 0
                        else (
                            "Seçili kapsamda (Sadece İşlemler) yapılmamış kayıt kalmadı. Sinyaller için kapsamı 'İşlemler + Son 30 Gün Sinyalleri' veya 'Tümü' yapın."
                            if scope == "trades_only"
                            else "Seçili kapsamda kuyruğa eklenecek yeni kayıt bulunamadı"
                        )
                    ),
                }
            )
        except Exception as exc:
            _embedding_backfill.update(
                {
                    "status": "error",
                    "finished_at": time.time(),
                    "message": str(exc),
                }
            )

    _start_background(enqueue_existing, "embedding-backfill", single_pass=True)
    return {"ok": True, **_embedding_backfill}


@router.post("/api/memory/embeddings/retry-failed")
async def retry_failed_embeddings(request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    pool = _main_pg_pool()
    if not pool:
        raise HTTPException(status_code=503, detail="PostgreSQL memory backend aktif değil")
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """UPDATE embedding_jobs
               SET status='pending', attempts=0, available_at=now(), locked_at=NULL, last_error=NULL
               WHERE status='failed'
               RETURNING id"""
        )
    await embedding_worker._fill_from_persistence()
    return {"ok": True, "retried": len(rows)}


@router.post("/api/memory/embeddings/usage/reset")
async def reset_embedding_usage(payload: dict | None = Body(default=None), request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    req_model_id = payload.get("model_id") if isinstance(payload, dict) else None
    req_model_id = int(req_model_id) if req_model_id not in (None, "") else None
    usage = await database.reset_embedding_token_usage(req_model_id)
    return {"ok": True, "usage": usage}


@router.post("/api/memory/embeddings/usage/import-csv")
async def import_embedding_usage_csv(payload: dict | None = Body(default=None), request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    csv_text = str((payload or {}).get("csv_text") or "")
    if not csv_text.strip():
        raise HTTPException(status_code=400, detail="csv_text gerekli")
    res = await database.import_embedding_token_usage_csv(csv_text)
    return {"ok": True, **res}


@router.post("/api/memory/embeddings/clear-queue")
async def clear_embedding_queue(payload: dict | None = Body(default=None), request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    include_failed = bool(payload.get("include_failed", False)) if isinstance(payload, dict) else False
    _embedding_backfill.update(
        {
            "cancel_requested": True,
            "status": "idle",
            "finished_at": time.time(),
            "message": "Kuyruk durduruldu ve temizlendi",
        }
    )
    res = await embedding_worker.clear_queue(include_failed=include_failed)
    return {"ok": True, **res}


@router.post("/api/memory/embeddings/clear-failed")
async def clear_failed_embeddings(request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    deleted = await embedding_worker.clear_failed()
    return {"ok": True, "deleted": deleted}


@router.post("/api/memory/repair-historical")
async def repair_historical_memory(request: Request = None):
    """Rebuild historical trade memory without inventing unavailable market data."""
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    if not _main_pg_pool():
        raise HTTPException(status_code=503, detail="PostgreSQL memory backend aktif değil")
    if _embedding_repair["status"] == "running":
        return {"ok": False, **_embedding_repair}
    _embedding_repair.update({"status": "running", "queued": 0, "message": "Tarihsel snapshot'lar onarılıyor"})

    async def repair():
        try:
            queued = 0
            async with _main_pg_pool().acquire() as conn:
                trades = [dict(row) for row in await conn.fetch("SELECT * FROM trades ORDER BY id")]
                for trade in trades:
                    context = trade.get("entry_context")
                    if isinstance(context, str):
                        try:
                            context = json.loads(context)
                        except json.JSONDecodeError:
                            context = {}
                    context = context if isinstance(context, dict) else {}
                    technical = context.get("technical") if isinstance(context.get("technical"), dict) else {}
                    # Reconstruct OHLCV-based indicators around the original
                    # entry time. Order-book fields remain explicitly unknown.
                    try:
                        entry_ms = int(float(trade.get("entry_time") or 0) * 1000)
                        symbol = str(trade.get("symbol") or "").upper()
                        rows_5m = await fetch_klines(symbol, "5m", 300, max(0, entry_ms - 300 * 5 * 60 * 1000))
                        rows_1d = await fetch_klines(symbol, "1d", 250, max(0, entry_ms - 250 * 86400 * 1000))

                        def pack(rows):
                            return {
                                "opens": [float(r[1]) for r in rows],
                                "highs": [float(r[2]) for r in rows],
                                "lows": [float(r[3]) for r in rows],
                                "closes": [float(r[4]) for r in rows],
                                "volumes": [float(r[5]) for r in rows],
                            }

                        rebuilt = calculate_snapshot(
                            symbol,
                            float(trade.get("entry_price") or 0),
                            {"5m": pack(rows_5m), "1d": pack(rows_1d)},
                            {"source": "historical_reconstruction", "spread_pct": None, "bid_qty": 0, "ask_qty": 0},
                            0,
                            float(trade.get("entry_price") or 0) * float(trade.get("quantity") or 0),
                            "5m",
                        )
                        technical = rebuilt if rebuilt.get("data_ready") else technical
                    except Exception as exc:
                        _embedding_repair["message"] = f"Bazı kayıtlar yeniden hesaplanamadı: {exc}"
                    liquidity = technical.get("liquidity") if isinstance(technical.get("liquidity"), dict) else {}
                    missing = [
                        key
                        for key in ("spread_pct", "orderbook_depth_try", "orderflow_imbalance")
                        if liquidity.get(key) in (None, 0, 0.0)
                    ]
                    technical["liquidity"] = {
                        **liquidity,
                        "spread_pct": None,
                        "orderbook_depth_try": None,
                        "depth_multiplier": None,
                        "orderflow_imbalance": None,
                        "source": "historical_reconstruction",
                        "missing_fields": missing,
                    }
                    context["technical"] = technical
                    context["data_provenance"] = "historical_reconstruction"
                    context["data_quality"] = {
                        "missing_fields": missing,
                        "note": "Historical order-book data was not available; no values were estimated.",
                    }
                    trade["entry_context"] = context
                    source_id = str(trade.get("id"))
                    await conn.execute(
                        "DELETE FROM memory_embeddings WHERE memory_document_id IN (SELECT id FROM memory_documents WHERE source_type='trade_historical' AND source_id=$1)",
                        source_id,
                    )
                    await conn.execute(
                        "DELETE FROM memory_documents WHERE source_type='trade_historical' AND source_id=$1", source_id
                    )
                    doc = trade_document(
                        "historical",
                        trade.get("symbol") or "unknown",
                        trade,
                        {"action": "HISTORICAL_TRADE", "timestamp": trade.get("exit_time")},
                    )
                    queued += int(await embedding_worker.enqueue_persistent(doc))
            _embedding_repair.update(
                {
                    "status": "completed",
                    "queued": queued,
                    "message": "Eksik tarihsel likidite alanları tahmin edilmeden yeniden embedding kuyruğuna alındı",
                }
            )
        except Exception as exc:
            _embedding_repair.update({"status": "error", "message": str(exc)})

    _start_background(repair, "historical-memory-repair", single_pass=True)
    return {"ok": True, **_embedding_repair}


@router.get("/api/migration/status")
async def migration_status():
    return dict(migration_monitor.state)


@router.post("/api/migration/start")
async def migration_start(payload: dict = None, request: Request = None):
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    body = payload or {}
    source = str(body.get("source") or os.getenv("MIGRATION_SOURCE_PATH") or "legacy-pasif")
    if migration_monitor.state["status"] == "running":
        return {"ok": False, "message": "Migration zaten çalışıyor"}
    # V-21: SQLite migration kalıcı olarak kaldırıldı → 410 Gone (400 "bad
    # request" kullanıcıyı girdiyi düzeltmeye çalıştırıyordu).
    try:
        info = migration_monitor.inspect_source(source)
    except Exception as exc:
        raise HTTPException(status_code=410, detail=str(exc))
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise HTTPException(status_code=503, detail="DATABASE_URL tanımlı değil")
    migration_monitor.state.update(
        {"source": info, "status": "queued", "phase": "queued", "progress": 0, "message": "Migration kuyruğa alındı"}
    )
    _start_background(partial(migration_monitor.run, source, database_url), "legacy-migration-check", single_pass=True)
    return {"ok": True, "source": info}


@router.post("/api/memory/retrieve")
async def memory_retrieve(payload: dict = None, request: Request = None):
    # G-13: her çağrı ücretli/uzak bir embedding + vektör arama + log yazımı
    # yapıyordu; admin kapısı ve hız sınırı yoktu. İkisi de eklendi.
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    if not rate_limit("memory-retrieve", rate_per_sec=1.0, burst=5):
        raise HTTPException(status_code=429, detail="Hafıza sorgusu çok sık çağrıldı; lütfen bekleyin")
    if not _main_pg_pool():
        raise HTTPException(status_code=503, detail="PostgreSQL memory backend aktif değil")
    body = payload or {}
    text = str(body.get("query", "")).strip()
    if not text:
        raise HTTPException(status_code=400, detail="query gerekli")
    embedded = await llm_analysis.embedding(text, body.get("model_id"))
    if embedded.get("status") == "disabled":
        return {
            "query": text,
            "results": [],
            "count": 0,
            "status": "disabled",
            "message": embedded.get("error", "Embedding modeli aktif değil"),
        }
    if embedded.get("status") != "ok":
        raise HTTPException(status_code=502, detail=embedded.get("error", "Embedding üretilemedi"))
    requested_symbol = str(body.get("symbol")).strip().upper() if body.get("symbol") else None
    async with _main_pg_pool().acquire() as conn:
        rows = await memory_service.retrieve(
            conn,
            embedded["vector"],
            limit=body.get("limit", 8),
            layer=body.get("layer"),
            symbol=requested_symbol,
            strategy=body.get("strategy"),
            timeframe=body.get("timeframe"),
            model_id=embedded.get("model_id"),
            model_ids=embedded.get("compatible_model_ids"),
            query_text=text,
        )
        await conn.execute(
            "INSERT INTO memory_retrieval_logs(query_scope,query_text_hash,filters,model_id,result_ids,latency_ms) VALUES($1,$2,$3::jsonb,$4,$5::jsonb,$6)",
            body.get("scope", "memory"),
            memory_service.content_hash(text),
            json.dumps(
                {k: body.get(k) for k in ("layer", "symbol", "strategy", "timeframe") if body.get(k) is not None}
            ),
            embedded.get("model_id"),
            json.dumps([r.get("id") for r in rows]),
            None,
        )
    return {"query": text, "results": rows, "count": len(rows)}
