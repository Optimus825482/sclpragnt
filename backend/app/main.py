import os
import asyncio
import functools
import math
import time
import logging
import subprocess
import json
import tempfile
import csv
import io
import random
import re
import hmac
import hashlib
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Header, Request, Response
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from starlette.background import BackgroundTask
from starlette.datastructures import MutableHeaders
from fastapi.middleware.cors import CORSMiddleware

logger = logging.getLogger("scalper.main")
from app.config import config
from app.env_num import env_int, env_num
from app.market_intelligence import (
    estimate_local_regime,
    execution_quality,
    symbol_safety,
    trade_economics,
    microstructure_snapshot,
    symbol_outcome_profile,
    symbol_behavior_profile,
    regime_transition_signal,
)
from app.self_learning import build_learning_context
from app.market_data import MarketData
from app.microflow import microflow
from app.analyzer import ScalpAnalyzer
from app.circuit_breaker import breaker as strategy_breaker
from app import calibration as calibration_service
from app.correlation import CorrelationMonitor, cluster_exposure
from app.promotion import pipeline as promotion_pipeline
from app import exit_signals
from app import metrics
from app import trailing_guard
from app import universe_registry
from app import database
from app import order_requests
from app import binance_tr_user_stream
from app import runtime_deps
from app.binance_tr_public import (
    klines as fetch_klines,
    historical_klines,
    trading_symbols,
    ticker_24h,
    orderbook,
    top_gainers,
)
from app import binance_tr_public
from app.technical_analysis import calculate_snapshot, _atr, _bollinger, _cci, _ema, _mfi, _sma
from app.forecast_learning import normalize_direction, evaluate_forecast, derive_lessons
from app import ml_forecast
from app import ma_buy_notify
from app.ma_buy_h4_scan import h4_scan_warmup_loop
from app.ma_buy_tracker import ma_buy_loop
from app import chat_prediction_learning
from app import chat_prediction_replay
from app import llm_analysis
from app.trade_plan import floor_to_step  # 2026-10-18: lot yuvarlamasının tek kaynağı (Decimal)
from app.binance_tr_private import (
    get_account_balance,
    get_trade_history,
    get_symbol_filters,
    place_market_sell,
    place_market_buy,
    place_oco_sell,
    place_stop_loss_sell,
    place_limit_sell,
    cancel_order,
    get_open_orders,
    place_spot_order,
    get_order_detail,
    BinanceTrAmbiguousOrderError,
    BinanceTrApiError,
    BinanceTrPartialFillError,
    reconcile_sell_fill,
)
from app.embedding_worker import worker as embedding_worker, trade_document, signal_document
from app.memory_service import build_document
from app import memory_service
from app import migration_monitor
from app import alerting
from app import security
from app import ui_prefs
from app.config_bounds import sanitize_persisted
from app.watch_prices import watch_prices_loop
from app.notification_outcomes import notification_outcome_loop
from app.signal_eta import eta_loop
from app.real_exit_reminder import reminder_loop
from app.daily_first_notification import daily_first_notification_loop
from app.n7_scan_job import n7_hourly_loop
from app import pattern_research
from app.agent_learning import (
    new_trace_id,
    start_trace,
    append_event,
    finish_trace,
    evaluate_output,
    save_evaluation,
    save_experience,
    upsert_instinct,
    set_runtime_pool,
    promote_validated_instincts,
)
from app.ws_runtime import ws_manager

try:
    import asyncpg
except ImportError:
    asyncpg = None
from app.state import market, analyzer, apply_symbol_universe  # noqa: F401  (shared singletons)
from app.api_common import (  # noqa: F401
    _start_background,
    _background_tasks,
    _json_safe_positions,
    _fresh_public_price,
    _llm_guard_block_reason,
    correlation_monitor,
    _radar_snapshot,
    _radar_response_cache,
    log_user_action,
    client_context,
    rate_limit,
    loop_health,
    # Denetim 3.4 #36: kapanış sırasında supervisor'ın yeniden görev üretmesini engelle.
    begin_shutdown,
    end_shutdown,
    is_shutting_down,
    clear_background_registry,
)
from app.routers import llm_chat as llm_chat_routes
from app.routers import chart_forecast as chart_forecast_routes
from app.routers import (
    maintenance as maintenance_routes,
    reports as reports_routes,
    _diag,
    signal_insights as signal_insights_routes,
)
from app.routers import runtime as runtime_routes, system as system_routes, velocity as velocity_routes
from app.routers import confirmed_flow as confirmed_flow_routes
from app.routers import global_radar as global_radar_routes
from app.routers import cmc as cmc_routes
from app.routers.global_radar import global_radar_loop
from app.routers.maintenance import (  # noqa: F401
    backfill_symbol_history,
    backfill_missing_active_history,
    history_candle_loop,
    microstructure_snapshot_loop,
)
from app.routers.llm_chat import (  # noqa: F401
    llm_forecast_evaluation_loop,
    chat_prediction_learning_loop,
    chat_prediction_auto_trade_loop,
    llm_position_manager_loop,
    _price_watch_symbol,
    _llm_entry_quality_gate,
    _parse_forecast_response,
    _complete_forecast_text,
    scan_market_snapshots,
    deep_analyze_symbol,
    detect_15m_upside_candidates,
    detect_5m_upside_candidates,
)
from app.routers.runtime import (  # noqa: F401
    ws_broadcast_loop,
    alert_loop,
    strategy_loop,
    radar_loop,
    refresh_top_gainer_symbols,
    top_gainers_refresh_loop,
    refresh_symbol_activity,
    bootstrap_symbol_activity,
    symbol_activity_loop,
    llm_replenish_after_close,
    llm_idle_trigger_loop,
    _radar_lock,
    _ws_snapshot_cache,
    correlation_refresh_loop,
    correlation_exposure_status,
    derivatives_refresh_loop,
)
from app.routers.velocity import velocity_learning_loop, autonomous_velocity_loop, load_velocity_atr_profiles  # noqa: F401
from app.routers.chart_forecast import chart_forecast_evaluation_loop  # noqa: F401
from app.routers.monitoring import rising_evidence_loop, daily_momentum_loop, daily_rising_combined_loop  # noqa: F401
from app.combined_paper import combined_paper_management_loop  # noqa: F401
from app.routers import monitoring  # noqa: F401

try:
    import edge_tts
except ImportError:
    edge_tts = None

_DEFAULT_CORS_ORIGINS = "http://localhost:3004,http://localhost:3000"


def _cors_origins_from_env() -> list[str]:
    """CORS origin listesini env'den üretir ve ``*`` değerini REDDEDER (G-25).

    ``allow_credentials=True`` iken ``Access-Control-Allow-Origin: *`` birlikte
    kullanılamaz (tarayıcı reddeder, yanlış deploy güvenlik açığıdır). Bu yüzden
    ``*`` sessizce kabul edilmez: atılır ve loglanır. Liste boş kalırsa güvenli
    localhost varsayılanına düşülür.
    """
    raw = os.getenv("CORS_ORIGINS", _DEFAULT_CORS_ORIGINS)
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    if "*" in origins:
        logger.critical(
            "CORS_ORIGINS '*' içeriyor ama allow_credentials=True; wildcard origin "
            "REDDEDİLDİ (G-25). Açık origin listesi verin."
        )
        origins = [origin for origin in origins if origin != "*"]
    if not origins:
        logger.critical("CORS_ORIGINS geçerli origin bırakmadı; localhost varsayılanı kullanılıyor.")
        origins = [origin.strip() for origin in _DEFAULT_CORS_ORIGINS.split(",") if origin.strip()]
    return origins


# G-26: nginx doğrudan atlanırsa (dev / Docker iç ağı, :8000) savunma derinliği
# başlıkları uygulama katmanında da eklenir. nginx/default.conf aynı başlıkları
# üretir; burada ikinci kez set edilmesi zararsızdır (setdefault kullanılır).
class SecurityHeadersMiddleware:
    """X-Frame-Options / HSTS / CSP / Referrer-Policy / X-Content-Type-Options."""

    #: Swagger/ReDoc UI kendi CDN script'lerini kullanır; CSP onları kırar.
    _CSP_EXEMPT_PREFIXES = ("/docs", "/redoc", "/openapi.json")

    def __init__(self, app, csp: str | None = None):
        self.app = app
        self.csp = csp if csp is not None else "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        csp_exempt = any(path.startswith(prefix) for prefix in self._CSP_EXEMPT_PREFIXES)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                # 2026-10-15 (denetim düzeltmesi): HSTS artık YALNIZ nginx'te
                # (tek kaynak); backend'in farklı bir HSTS değeri üretmesi
                # çift/çelişkili başlığa yol açıyordu.
                if not csp_exempt:
                    headers.setdefault("Content-Security-Policy", self.csp)
            await send(message)

        await self.app(scope, receive, send_wrapper)


app = FastAPI(title="Scalper Agent V4 - Paper Trading")
cors_origins = _cors_origins_from_env()
# Explicit method/header allowlist: wildcard methods+headers combined with
# credentials is a known CORS misconfiguration risk if CORS_ORIGINS is ever
# broadened. The API only needs the methods below. G-25: `*` reddedilir.
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Real-IP", "X-Bridge-Secret"],
)
app.add_middleware(SecurityHeadersMiddleware)
# 2026-11-29 (gözlemlenebilirlik): /metrics + istek sayısı/süre metrikleri.
# GÜVENLİK: /metrics erişimi `metrics.metrics_allowed` ile ayrıca kapılır
# (token yoksa yalnız loopback). Bu satır, metrik ara katmanını en dışa koyar;
# böylece kimlik kapısının döndürdüğü 401/403'ler de sayılır.
app.add_middleware(metrics.MetricsMiddleware)

app.include_router(maintenance_routes.router)
app.include_router(llm_chat_routes.router)
app.include_router(chart_forecast_routes.router)
app.include_router(system_routes.router)
app.include_router(reports_routes.router)
app.include_router(signal_insights_routes.router)
app.include_router(_diag.router)
app.include_router(velocity_routes.router)
app.include_router(monitoring.router)

from app.routers import auto_paper as auto_paper_routes
from app.routers import auto_paper_diagnostics as auto_paper_diagnostic_routes
from app.routers import macd_monitor as macd_monitor_routes
from app.routers import snapback as snapback_routes
from app.routers import user_prefs as user_prefs_routes
from app.routers import binance_trade as binance_trade_routes
from app.routers import journal as journal_routes

app.include_router(auto_paper_routes.router)
app.include_router(auto_paper_diagnostic_routes.router)
app.include_router(macd_monitor_routes.router)
app.include_router(snapback_routes.router)
app.include_router(confirmed_flow_routes.router)
app.include_router(user_prefs_routes.router)
app.include_router(cmc_routes.router)
app.include_router(binance_trade_routes.router)
app.include_router(journal_routes.router)
from app.routers import portfolio_band as portfolio_band_routes

app.include_router(portfolio_band_routes.router)
from app.routers import ma_buy as ma_buy_routes

app.include_router(ma_buy_routes.router)
from app.routers import radar_log as radar_log_routes

app.include_router(radar_log_routes.router)
from app.routers import n7_scan as n7_scan_routes

app.include_router(n7_scan_routes.router)
from app.routers import ai_trading_suite_routes

app.include_router(ai_trading_suite_routes.router)
app.include_router(ai_trading_suite_routes.router_alias)
from app.routers import calibration as calibration_routes

app.include_router(calibration_routes.router)


_TTS_VOICE = "tr-TR-EmelNeural"
_TTS_EMOJI = re.compile("[\\U00010000-\\U0010ffff]")


def _speech_text(value: object) -> str:
    text = str(value or "")
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!?\[([^]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[#>*_~|]", " ", text)
    text = _TTS_EMOJI.sub(" ", text)

    # Give the Turkish neural voice unambiguous financial/market notation.
    def decimal(value):
        number = str(value).replace(",", ".")
        return number.replace("-", "eksi ").replace(".", " virgül ")

    text = re.sub(r"%\s*(-?\d+(?:[.,]\d+)?)", lambda m: "yüzde " + decimal(m.group(1)), text)
    text = re.sub(r"(-?\d+(?:[.,]\d+)?)\s*%", lambda m: "yüzde " + decimal(m.group(1)), text)
    text = re.sub(r"(?<![\w%])-\s*(\d+(?:[.,]\d+)?)", lambda m: "eksi " + decimal(m.group(1)), text)
    text = re.sub(r"\b(\d+(?:[.,]\d+)?)\s*[xX]\b", r"\1 kat", text)
    text = re.sub(r"\b(\d+)m\b", r"\1 dakika", text, flags=re.I)
    text = re.sub(r"\b(\d+)h\b", r"\1 saat", text, flags=re.I)
    text = re.sub(r"(?<![\w-])(\d+)[.,](\d+)", lambda m: f"{m.group(1)} virgül {m.group(2)}", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:1200]


@app.post("/api/tts/edge")
async def edge_tts_audio(payload: dict, request: Request = None):
    # G-18: harici edge-tts servisini çağıran pahalı uç → admin kapısı + hız sınırı.
    _require_admin(request)
    if not rate_limit("tts-edge", rate_per_sec=0.2, burst=3):
        raise HTTPException(status_code=429, detail="Çok fazla seslendirme isteği; lütfen bekleyin")
    global edge_tts
    if edge_tts is None:
        try:
            import edge_tts as runtime_edge_tts

            edge_tts = runtime_edge_tts
        except ImportError:
            pass
    if edge_tts is None:
        raise HTTPException(503, "Edge TTS bağımlılığı sunucuda kurulu değil")
    text = _speech_text(payload.get("text"))
    if not text:
        raise HTTPException(400, "Seslendirilecek metin bulunamadı")
    try:
        rate = max(-50, min(100, int(payload.get("rate", 0))))
        pitch = max(-50, min(50, int(payload.get("pitch", 0))))
    except (TypeError, ValueError):
        raise HTTPException(400, "Ses hızı ve perde sayısal olmalı")

    async def audio():
        communicate = edge_tts.Communicate(text, _TTS_VOICE, rate=f"{rate:+d}%", pitch=f"{pitch:+d}Hz")
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                yield chunk["data"]

    return StreamingResponse(audio(), media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def require_admin_session(request: Request, call_next):
    public_paths = {
        "/health",
        "/metrics",
        "/api/auth/status",
        "/api/auth/login",
        "/_diag/paper",
        "/api/diag/rest-weight",
        "/api/diag/hft",
        "/api/v1/ai-trading-suite/status",
        "/api/ai-trading-suite/status",
        "/api/v1/ai-trading-suite/chart-score",
        "/api/ai-trading-suite/chart-score",
    }
    if (
        request.method == "OPTIONS"
        or request.url.path in public_paths
        or request.url.path.startswith("/api/v1/ai-trading-suite/")
        or request.url.path.startswith("/api/ai-trading-suite/")
        # Anahtarla korunan salt okunur analiz dışa aktarımı: oturum yerine
        # X-Export-Token kontrolü router içinde yapılır (env boşsa uç 404).
        or request.url.path.startswith("/api/analytics-export/")
    ):
        return await call_next(request)
    if not security.auth_configured():
        return JSONResponse({"detail": "Yönetici kimlik doğrulaması yapılandırılmamış"}, status_code=503)
    # P1-5 (2026-10-07): oturum token'ı User-Agent parmak izine bağlıdır; burada
    # doğrulanır. Uyuşmazsa (çalınmış cookie / farklı tarayıcı) 401 → yeni giriş
    # gerekir. Aynı tarayıcıda sayfa yenileme / yeniden bağlanma UA değiştirmediği
    # için normal kullanım bozulmaz.
    if not security.request_authenticated(
        request.headers, request.cookies, client_fingerprint=security.client_fingerprint(request)
    ):
        return JSONResponse({"detail": "Kimlik doğrulama gerekli"}, status_code=401)
    return await call_next(request)


def _session_user(request: Request):
    """Current principal from cookie/bearer, or None."""
    return security.request_user(
        request.headers, request.cookies, client_fingerprint=security.client_fingerprint(request)
    )


def _session_identity(request) -> tuple[str | None, str | None]:
    """(username, role) — audit kayıtları GERÇEK rolü taşısın diye (G-28).

    Eskiden ``log_user_action(..., None, ...)`` çağrıları audit tablosuna
    ``actor_role=None`` yazıyordu; "kim, hangi yetkiyle" sorusu cevapsız kalıyordu.
    """
    if request is None:
        return None, None
    try:
        user = (
            security.request_user(
                request.headers, request.cookies, client_fingerprint=security.client_fingerprint(request)
            )
            or {}
        )
    except Exception:
        return None, None
    return user.get("username"), user.get("role")


def _require_admin(request: Request):
    """Admin-only gate; raises 403 for non-admin principals.

    G-23 (2026-09-12): uygulama artık paylaşılan ``app.security.require_admin``
    içinde. Buradaki ad yalnız uyumluluk/override noktası olarak kalır; router'lar
    ``app.api_common.require_admin`` üzerinden bu ada erişir (gizli
    router→main import döngüsü yok).
    """
    return security.require_admin(request)


def _require_user(request: Request):
    """Oturum açmış TÜM kullanıcılar (Binance TR çok kullanıcılı, 2026-09-19).

    Auth middleware zaten tüm /api/* isteklerinde oturum zorunlu tuttuğu için
    burada yalnız principal'ın çözülüp çözülmediği doğrulanır. Admin dahil her
    kullanıcı kendi Binance anahtarlarını kullanır — kullanıcılar birbirinin
    bakiyesini/emrini göremez. ``request=None`` testlerde principal atlamak
    için kullanılır (G-27 testleri request'siz çağırır).
    """
    if request is None:
        return {"username": "admin", "role": "admin"}
    user = _session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    return user


# DENETİM 3.4 #35 (2026-09-26): PBKDF2-HMAC-SHA256 200.000 iterasyon saf CPU
# işidir ve çağıranın thread'inde ~100-300 ms sürer. `async def` handler içinde
# doğrudan çağrıldığında event loop BU SÜRE boyunca durur; o sırada
# ws_broadcast_loop (1 sn), strategy_loop (5 sn) ve alert_loop (1 sn) ilerlemez.
# `/api/admin/users` POST/PUT'u art arda çağrılarak API'yi kilitleme yüzeyidir.
# `auth_login` bu işi çoktan `asyncio.to_thread` ile sarmalıyordu; aynı desen
# artık TEK yerde tanımlanır ve TÜM parola işlemleri (hash + verify) onu kullanır.
# Sarmalayıcı `functools.partial` ile `hash_password`/`verify_password`'a bağlanır;
# böylece `asyncio.to_thread(_hash_password, pw)` çağrısı tek ve okunur kalır.
_hash_password = functools.partial(security.hash_password)
_verify_password = functools.partial(security.verify_password)


@app.get("/api/auth/status")
async def auth_status(request: Request):
    user = _session_user(request)
    return {
        "configured": security.auth_configured(),
        "authenticated": user is not None,
        "username": (user or {}).get("username"),
        "role": (user or {}).get("role"),
    }


@app.get("/api/profile")
async def profile_current(request: Request):
    """Oturumdaki kullanıcının profil bilgisi (şifre hash'i hariç)."""
    principal = _session_user(request)
    if not principal:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    user = await database.get_user_by_username(principal.get("username") or "")
    if not user:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")
    return {"ok": True, "user": _public_user(user), "paper_only": True}


async def _session_user_id(request: Request) -> int:
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or "").strip())
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    return int(user["id"])


@app.get("/api/profile/ui-prefs")
async def get_ui_prefs(request: Request):
    """Oturumdaki kullanıcının menü tercihleri (yalnız kendisininki)."""
    prefs = await database.get_user_ui_prefs(await _session_user_id(request))
    return {"ok": True, **prefs}


@app.put("/api/profile/ui-prefs")
async def put_ui_prefs(payload: dict, request: Request):
    """Gönderilmeyen anahtarlar DEĞİŞMEZ (2026-10-17: favorites/pinned eklendi); birleşik tercihler döner."""
    uid = await _session_user_id(request)
    try:
        hidden = ui_prefs.normalize_hidden(payload["hidden_menu"]) if "hidden_menu" in payload else None
        favorites = ui_prefs.normalize_watch_list(payload["favorites"]) if "favorites" in payload else None
        pinned = ui_prefs.normalize_watch_list(payload["pinned"]) if "pinned" in payload else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    prefs = await database.set_user_ui_prefs(uid, hidden, favorites, pinned)
    return {"ok": True, **prefs}


@app.put("/api/profile/password")
async def profile_update_password(payload: dict, request: Request):
    """Oturumdaki kullanıcı kendi şifresini günceller (mevcut şifre doğrulanır).

    Varsayılan env-admin (DB kaydı olmayan 'admin') şifresini bu uçtan
    değiştiremez; onun için DB kullanıcısı oluşturulmalı (admin create user).
    """
    principal = _session_user(request)
    if not principal:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    current_password = str(payload.get("current_password") or "")
    new_password = str(payload.get("new_password") or "")
    # 2026-10-15 (denetim düzeltmesi): min 12 karakter + yaygın şifre reddi.
    policy_error = security.password_policy_error(new_password)
    if policy_error:
        raise HTTPException(status_code=422, detail=f"Yeni şifre: {policy_error}")
    user = await database.get_user_by_username(principal.get("username") or "")
    if not user:
        # DB kaydı olmayan env-admin: profil şifresi değiştirilemez
        raise HTTPException(
            status_code=409, detail="Bu kullanıcı için profil şifre değişikliği desteklenmiyor (env yöneticisi)"
        )
    if not await asyncio.to_thread(_verify_password, current_password, user.get("password_hash") or ""):
        raise HTTPException(status_code=403, detail="Mevcut şifre hatalı")
    updated = await database.update_user(
        int(user["id"]), password_hash=await asyncio.to_thread(_hash_password, new_password)
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")
    security.set_user_session_version(
        updated.get("username") or principal.get("username") or "",
        int(updated.get("session_version") or 0),
    )
    await log_user_action(
        principal.get("username"),
        principal.get("role"),
        "user",
        "PASSWORD_CHANGE",
        target=principal.get("username"),
        details={"via": "profile"},
        request=request,
    )
    return {"ok": True, "message": "Şifre güncellendi", "paper_only": True}


@app.get("/api/dashboard/summary")
async def dashboard_summary():
    """Ana sayfa dashboard özeti (salt okunur): bugünün sinyalleri, otonom işlem durumu, portföy.

    2026-11-25 (kullanıcı): portföy bloğu canlı (mark-to-market) değerlerle
    tazelenir — toplam değer açık pozisyonları GÜNCEL fiyatla kapsar. Canlı
    anlık görüntü yoksa DB'nin entry-basis hesabı döner.
    """
    summary = await database.get_dashboard_summary()
    try:
        from app.routers import runtime as _runtime

        summary = _runtime.dashboard_live_overlay(summary)
    except Exception as exc:  # noqa: BLE001 — canlı katman özeti düşürmez
        print(f"[Dashboard] canlı portföy katmanı atlandı: {exc}", flush=True)
    return {"paper_only": True, **summary}


@app.post("/api/auth/login")
async def auth_login(payload: dict, response: Response, request: Request):
    if not security.auth_configured():
        raise HTTPException(status_code=503, detail="SCALPER_ADMIN_PASSWORD ve SCALPER_SESSION_SECRET gerekli")
    # P1-5 (2026-10-07): Eskiden `X-Real-IP` KOŞULSUZ okunuyordu; istemci
    # başlığı sahteleştirip her denemede yeni anahtar üretiyor ve login
    # brute-force limitini (5 deneme) sıfırlıyordu. Artık başlık YALNIZ peer
    # güvenilir proxy ise kabul edilir (security.trusted_client_ip); aksi halde
    # gerçek soket adresi kullanılır.
    username = str(payload.get("username") or "").strip().lower()
    password = str(payload.get("password") or "")
    # 2026-10-15 (denetim düzeltmesi): IP artık X-Forwarded-For zincirinden
    # (güvenilir proxy'ler atlanarak) çözülür ve kilit anahtarı `kullanıcı+IP`
    # olur; tek IP'den gelen saldırı tüm kullanıcıları kilitleyemez.
    client_key = security.login_lockout_key(username, request)
    if not security.login_allowed(client_key):
        await log_user_action(
            None,
            None,
            "auth",
            "LOGIN_BLOCKED",
            target=username or None,
            details={"reason": "too_many_attempts"},
            request=request,
        )
        raise HTTPException(status_code=429, detail="Çok fazla başarısız giriş; 5 dakika sonra tekrar deneyin")
    # Varsayılan admin (env şifresi) ile DB kullanıcısı aynı anda denenir:
    # env'de SCALPER_ADMIN_PASSWORD tanımlıysa o şifreyle "admin" girişine izin ver.
    matched = False
    user = None
    try:
        user = await database.get_user_by_username(username)
    except Exception:
        user = None
    if user is not None:
        # PBKDF2 (200k iterasyon) ~100 ms sürer; event loop'u bloke etmemek
        # için thread'e atılır (giriş denemesi başına tüm API'yi dondurmaz).
        matched = bool(user.get("is_active")) and await asyncio.to_thread(
            _verify_password, password, user.get("password_hash") or ""
        )
        if user.get("is_active") and not matched:
            matched = False
    elif username == "admin":
        # Henüz DB'ye tohumlanmamış admin: env şifresiyle eşleşirse geçici kabul.
        matched = security.password_matches(password)
        if matched:
            # 2026-10-15 (denetim düzeltmesi): env-admin'in bellekteki oturum
            # sürümü korunur (logout bump'ı sonraki login'de 0'a sıfırlanmasın).
            user = {
                "username": "admin",
                "role": "admin",
                "is_active": True,
                "session_version": security.get_user_session_version("admin"),
            }
    else:
        # 2026-10-15 (denetim düzeltmesi): Kullanıcı adı sayımı (timing).
        # Var olmayan kullanıcıda PBKDF2 hiç çalışmıyor ve yanıt ~100 ms erken
        # dönüyordu. Sabit sahte hash'e karşı doğrulama süreyi eşitler; sonuç
        # daima False.
        await asyncio.to_thread(_verify_password, password, security.DUMMY_PASSWORD_HASH)
        matched = False
    security.record_login_result(client_key, matched)
    if not matched or user is None:
        await log_user_action(
            username,
            None,
            "auth",
            "LOGIN_FAILED",
            target=username,
            details={"reason": "bad_credentials"},
            request=request,
        )
        raise HTTPException(status_code=401, detail="Kullanıcı adı veya şifre hatalı")
    role = str(user.get("role") or "user").lower()
    session_version = int(user.get("session_version") or 0)
    security.set_user_session_version(user.get("username") or username, session_version)
    await log_user_action(
        (user.get("username") or username).lower(),
        role,
        "auth",
        "LOGIN_SUCCESS",
        target=(user.get("username") or username).lower(),
        request=request,
    )
    cookie_secure = os.getenv("SCALPER_COOKIE_SECURE", "1") == "1"
    # 2026-09-16: Uygulama TERS PROXY (Coolify/Traefik) arkasında çalışırken TLS
    # proxy'de sonlanır ve backend her isteği düz http olarak görür. Bu yüzden
    # uyarı `request.url.scheme`e bakınca YANLIŞ ALARM veriyordu ("SCALPER_COOKIE_SECURE=1
    # ama scheme=http") — tarayıcı aslında https'te. Gerçek istemci şeması
    # `X-Forwarded-Proto` içindedir. Cookie `secure` bayrağı GÜVENLİK için
    # config'den (spoof edilebilir başlıktan değil) gelmeye devam eder; yalnızca
    # UYARI doğru şemaya göre üretilir.
    forwarded_proto = (request.headers.get("x-forwarded-proto", "") or "").split(",")[0].strip().lower()
    effective_scheme = forwarded_proto or request.url.scheme
    if cookie_secure and effective_scheme != "https":
        # Altyapı uyarısı (denetim maddesi): secure=1 + düz http (LAN erişimi)
        # kombinasyonunda tarayıcı oturum cookie'sini REDDEDER ve login
        # SESSİZCE döngüye girer. Ayarı değiştirmek yerine bir kez uyarı logla:
        # LAN için SCALPER_COOKIE_SECURE=0 (veya ters proxy ile https) gerekir.
        username_log = user.get("username") or username
        logger.warning(
            "auth login: SCALPER_COOKIE_SECURE=1 ama istemci şeması=%s — tarayıcı bu "
            "cookie'yi kaydetmeyecektir (secure flag). Düz http LAN erişiminde "
            "SCALPER_COOKIE_SECURE=0 kullanın veya https üzerinden erişin. "
            "(kullanıcı=%s)",
            effective_scheme,
            username_log,
        )
    response.set_cookie(
        security.SESSION_COOKIE,
        security.create_session_token(
            username=user.get("username") or username,
            role=role,
            session_version=session_version,
            # P1-5: oturumu tarayıcı (User-Agent) parmak
            # izine bağla; çalınan cookie farklı istemcide
            # reddedilir (UA yoksa boş → bağlanmaz, fail-open).
            client_fingerprint=security.client_fingerprint(request),
        ),
        httponly=True,
        secure=cookie_secure,
        samesite="strict",
        max_age=43200,
        path="/",
    )
    return {"ok": True, "authenticated": True, "username": (user.get("username") or username).lower(), "role": role}


@app.post("/api/auth/logout")
async def auth_logout(request: Request, response: Response):
    principal = _session_user(request)
    if principal:
        username = str(principal.get("username") or "").strip().lower()
        try:
            user = await database.get_user_by_username(username)
            if user:
                updated = await database.bump_user_session_version(int(user["id"]))
                if updated:
                    security.set_user_session_version(username, int(updated.get("session_version") or 0))
            elif username == "admin":
                # 2026-10-15 (denetim düzeltmesi): DB satırı olmayan env-admin
                # için de oturum sürümü yükseltilir; aksi halde çalınan cookie
                # logout sonrası 12 saat geçerli kalıyordu.
                security.bump_env_admin_session_version()
        except Exception as exc:
            print(f"[Auth] oturum sürümü yükseltilemedi: {exc}", flush=True)
    await log_user_action(
        (principal or {}).get("username"), (principal or {}).get("role"), "auth", "LOGOUT", request=request
    )
    response.delete_cookie(security.SESSION_COOKIE, path="/")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Admin-only user management (2026-09-03)
# ---------------------------------------------------------------------------
def _public_user(user: dict) -> dict:
    return {k: v for k, v in (user or {}).items() if k != "password_hash"}


# ---------------------------------------------------------------------------
# Admin Veritabanı sayfası (2026-09-04): tablo listesi, satır verisi, CSV/SQL export.
# Yalnızca admin rolü. PostgreSQL şeması public.
# ---------------------------------------------------------------------------
# Admin export üst sınırı: sınırsız SELECT * büyük tablolarda (signals,
# decision_logs, agent_trace_events) tüm veriyi belleğe çekip isteği/sunucuyu
# kilitleyebiliyordu.
from app.routers.admin import router as _admin_router  # admin yüzeyi (main.py ayrıştırma)

app.include_router(_admin_router)
from app.routers.analytics_export import router as _analytics_export_router  # noqa: E402
app.include_router(_analytics_export_router)

_pg_pool = None
_trade_repair = {
    "status": "idle",
    "phase": "idle",
    "progress": 0,
    "message": None,
    "logs": [],
    "preview": None,
    "result": None,
}


@app.get("/api/btc-5min-scan")
async def btc_5min_scan():
    raise HTTPException(status_code=410, detail="BTC_5M_ODDS_SCALPER sistemden kaldırıldı")


def _repair_log(level, message):
    _trade_repair["logs"].append({"time": time.time(), "level": level, "message": message})
    _trade_repair["logs"] = _trade_repair["logs"][-100:]


async def learning_promotion_loop():
    """Promote only evidence-backed instincts; never changes system prompts directly."""
    while True:
        try:
            if _pg_pool:
                result = await promote_validated_instincts(_pg_pool, dry_run=False)
                if result.get("promoted"):
                    print(f"[Learning] promoted instincts: {result['promoted']}")
        except Exception as exc:
            metrics.beat_error("learning_promotion_loop")
            print(f"[Learning] promotion loop: {exc}")
        metrics.beat("learning_promotion_loop")
        await asyncio.sleep(15 * 60)


async def retention_loop():
    """Periodic sweep of high-volume observability tables (paper records kept)."""
    await asyncio.sleep(120)  # let startup bursts finish before the first sweep
    while True:
        try:
            deleted = await database.prune_retention(
                days=config.RETENTION_DAYS,
                microstructure_days=config.MICROSTRUCTURE_RETENTION_DAYS,
                memory_days=config.MEMORY_RETENTION_DAYS,
                history_days=config.HISTORY_RETENTION_DAYS,
                embedding_jobs_days=config.EMBEDDING_JOBS_RETENTION_DAYS,
                # DECISION-LOGS-01: `AUTO_PAPER` hariç
                # karar günlüğü budaması (bkz. config).
                decision_logs_days=config.DECISION_LOGS_RETENTION_DAYS,
            )
            if any(deleted.values()):
                print(f"[Retention] {deleted}", flush=True)
            # 2026-11-25 (kullanıcı isteği: "DB şişmesin"): zaman budaması tek
            # başına yetmiyor — tablo büyümesi dönemsel patlıyor. Boyut
            # `DB_MAX_SIZE_MB` sınırını aşarsa pencereler kademeli kısalır.
            from app import db_stats

            guard = await db_stats.size_guard(prune=database.prune_retention)
            if guard.get("pruned"):
                print(f"[Retention] boyut koruması: {guard}", flush=True)
        except Exception as exc:
            metrics.beat_error("retention_loop")
            print(f"[Retention] sweep hatası: {exc}")
        metrics.beat("retention_loop")
        await asyncio.sleep(6 * 3600)


_ml_train_lock = asyncio.Lock()


async def run_ml_training(trigger: str = "scheduled"):
    """ML modelini yeniden eğitir: candle + journal örnekleri -> artifact.

    Journal satırları (doğrulanmış canlı tahmin sonuçları) ağırlıklı örnekle
    eğitime girer -> model kendi hatalarından/başarılarından pekişir.
    """
    async with _ml_train_lock:
        cutoff_ms = int((time.time() - config.ML_TRAIN_LOOKBACK_DAYS * 86400) * 1000)
        candles = await database.get_ml_training_candles(cutoff_ms, max_bars_per_symbol=config.ML_MAX_BARS_PER_SYMBOL)
        journal = await database.get_llm_forecasts(status="evaluated", limit=5000)
        # ML-07: önceki artifact'ın sembol kodları devralınır (cache'li
        # `load_model()` çağrısı; diskte yenilenen model görülür).
        previous_codes = (ml_forecast.load_model() or {}).get("symbol_codes")
        meta = await asyncio.to_thread(ml_forecast.train, candles, journal, previous_codes)
        await database.save_ml_model_artifact(meta)
        print(
            f"[ML] eğitim ({trigger}): {meta['sample_count']} örnek, "
            f"{meta['symbol_count']} sembol, {meta['journal_sample_count']} journal örneği",
            flush=True,
        )
        return meta


async def ml_training_loop():
    """Faz 1: periyodik ML eğitim döngüsü (startup + ML_TRAIN_INTERVAL_HOURS)."""
    await asyncio.sleep(300)  # startup patlaması bitsin
    try:
        await run_ml_training("startup")
    except Exception as exc:
        print(f"[ML] startup eğitimi atlandı: {exc}", flush=True)
    while True:
        metrics.beat("ml_training_loop")
        await asyncio.sleep(config.ML_TRAIN_INTERVAL_HOURS * 3600)
        try:
            await run_ml_training("scheduled")
        except Exception as exc:
            metrics.beat_error("ml_training_loop")
            print(f"[ML] eğitim hatası: {exc}", flush=True)


async def calibration_refresh_loop():
    """S3: rebuild bucketed win-rate statistics from closed trades.

    Only past trades feed today's multipliers (walk-forward-safe). Buckets
    with fewer than MIN_BUCKET_SAMPLES stay neutral.
    """
    await asyncio.sleep(180)  # let the trade history warm up
    while True:
        # 2026-09-16: İlk tur neredeyse her zaman HENÜZ kapanmış trade yokken
        # koşar (log: "[Calibration] 0 kova, 0 karar-verebilir") ve eski kod
        # ardından 7 GÜN uyuyordu → trade'ler kapansa bile kalibrasyon bir hafta
        # boyunca boş kalıyordu. Artık veri yoksa saatlik yeniden denenir; ilk
        # karar-verebilir kova oluştuğunda haftalık kadansa geçilir.
        informative = 0
        try:
            # 2026-11-25: kaynak `trades` tek başına YETMİYOR (≈20 satır) —
            # gerçek geçmiş `auto_paper_trades` içinde binlerce kapanmış işlem.
            # İkisi birlikte beslenir; otonom satırlar "AUTO_PAPER" stratejisi ve
            # "unknown" hacim bandıyla girer (fail-safe).
            trades = list(await database.get_trades(limit=500) or [])
            try:
                auto_rows = await database.get_closed_auto_paper_trades_for_calibration(limit=3000)
                trades += calibration_service.adapt_auto_paper_trades(auto_rows)
            except Exception as auto_exc:
                metrics.beat_error("calibration_refresh_loop")
                print(f"[Calibration] auto_paper verisi okunamadı: {auto_exc}", flush=True)
            buckets = calibration_service.build_buckets(trades)
            calibration_service.store_buckets(buckets)
            informative = sum(1 for s in buckets.values() if s["samples"] >= calibration_service.MIN_BUCKET_SAMPLES)
            print(f"[Calibration] {len(buckets)} kova, {informative} karar-verebilir", flush=True)
        except Exception as exc:
            metrics.beat_error("calibration_refresh_loop")
            print(f"[Calibration] yenileme hatası: {exc}")
        if informative:
            await asyncio.sleep(7 * 24 * 3600)  # veri var → haftalık kadans
        else:
            metrics.beat("calibration_refresh_loop")
            await asyncio.sleep(3600)  # veri yok → saatte bir dene


async def _ensure_admin_user():
    """Admin kullanıcıyı DB'ye tohumla (yoksa). Şifre: SCALPER_ADMIN_PASSWORD env'i."""
    if await database.count_users() > 0:
        return
    password = os.getenv("SCALPER_ADMIN_PASSWORD", "").strip()
    if not password:
        raise RuntimeError(
            "SCALPER_ADMIN_PASSWORD ortam değişkeni tanımlı değil. "
            "Admin kullanıcı oluşturulamaz. Lütfen .env dosyasında güçlü bir şifre tanımlayın."
        )
    await database.create_user("admin", await asyncio.to_thread(_hash_password, password), role="admin", is_active=True)
    print("[Auth] admin kullanıcı oluşturuldu (şifre env'den)", flush=True)


async def startup_market_warmup():
    """Hydrate only active paper timeframes and priority symbols without blocking process startup."""
    priority_timeframes = list(config.PRIORITY_TIMEFRAMES)
    try:
        # 2026-09-28: 309 sembol × 6 TF = 1854 REST isteği atıp Binance API'yi ve
        # kuyruğu dakikalarca kilitlemek yerine, startup anında öncelikli evren
        # (config.SYMBOLS + açık pozisyonlar) yüklenir. Diğer semboller on-demand yüklenir.
        active_syms = list(dict.fromkeys(list(config.SYMBOLS) + list(getattr(analyzer, "positions", {}).keys())))
        hydration = await market.ensure_history(
            priority_timeframes,
            min_candles=55,
            candle_limit=120,
            symbols=active_syms,
        )
        ready = int(hydration.get("hydrated", 0) or 0) + int(hydration.get("already_ready", 0) or 0)
        if ready:
            market.history_loaded = True
        # DİKKAT (2026-09-16): Konteyner `python:3.11-slim` kullanır. f-string
        # içinde AYNI TÜR tırnak kullanmak (PEP 701) 3.12+ özelliğidir ve 3.11'de
        # SyntaxError verir → backend hiç import edilemez, konteyner anında ölür.
        # `errors` sayısı bu yüzden önce ayrı değişkende hesaplanır.
        error_count = len(hydration.get("errors", []) or [])
        print(
            f"[MarketData] startup warmup tamamlandı | timeframes={len(priority_timeframes)} "
            f"ready_series={ready} errors={error_count}",
            flush=True,
        )
    except Exception as exc:
        print(f"[MarketData] startup warmup hatası: {exc}", flush=True)

    # CANLI AKIS (2026-09-16, grafik-canlı-düzeltmesi): kapanmış mumları backend'in
    # sağlıklı liveSocket kanalı üzerinden yayınla. Böylece grafik sayfası doğrudan
    # Binance'ye (browser'dan ERİŞİLEMEYEN adres) bağlanmak yerine bu veriyi alır.
    # SESSİZ GEÇME YOK: bu özellik zaten uzun süre sessizce ölü kaldığı için
    # (grafik hiç canlı güncellenmiyordu) bir arıza artık görünür loglanır.
    try:
        from app.ws_live_candles import start_live_candle_broadcast

        start_live_candle_broadcast(market)
    except Exception as exc:
        print(
            f"[MarketData] canlı mum akışı BAŞLATILAMADI ({type(exc).__name__}: {exc}) — "
            f"grafik yalnızca HTTP yoklamasıyla güncellenecek",
            flush=True,
        )


#: Deploy sonrası TEK SEFERLİK temiz başlangıç işareti.
#: Dolu ise bir daha sıfırlama YAPILMAZ (restart/deploy pozisyonları bozmaz).
_AUTO_BASELINE_KEY = "auto_portfolio_baseline_v1"
#: 2026-11-25 (kullanıcı): "serbest bakiyenin %20'si ile işlem aç" kuralı.
#: Kayıtlı ayarlarda eski bir balance_pct varsa (örn. 50) varsayılan yetmez —
#: BİR KEZ 20'ye çekilir. Kullanıcı sonradan panelden değiştirirse dokunulmaz.
_AUTO_BALANCE20_KEY = "auto_paper_balance20_v1"
_AUTO_BALANCE_PCT_TARGET = 20.0


async def _auto_paper_balance_pct_once() -> None:
    """Kayıtlı otonom paper ayarındaki `balance_pct` değerini BİR KEZ %20 yapar."""
    if await database.get_llm_setting(_AUTO_BALANCE20_KEY):
        return
    raw = await database.get_llm_setting("auto_paper_settings", "{}")
    try:
        settings = json.loads(raw or "{}")
    except (TypeError, ValueError):
        settings = {}
    old = settings.get("balance_pct")
    if isinstance(settings, dict) and old != _AUTO_BALANCE_PCT_TARGET:
        settings["balance_pct"] = _AUTO_BALANCE_PCT_TARGET
        await database.set_llm_setting("auto_paper_settings", json.dumps(settings, ensure_ascii=False))
        print(f"[AutoPaper] balance_pct {old} → {_AUTO_BALANCE_PCT_TARGET} (serbest bakiyenin %20'si)", flush=True)
    await database.set_llm_setting(_AUTO_BALANCE20_KEY, str(int(time.time())))


async def _auto_portfolio_baseline_once() -> None:
    """İlk deploy'da cüzdanı 10.000 TL yapar ve raporları bu andan başlatır.

    NEDEN: kullanıcı raporların eski (sıfırlama öncesi) kayıtları göstermesini
    istemiyor; ölçüm "bu andan sonra" başlamalı ki strateji değişikliklerinin
    etkisi temiz görünsün.

    DAVRANIŞ:
      * `reset_trading_data()` → açık paper işlemleri 'reset' ile kapatir,
        pozisyonları temizler, cüzdanı `INITIAL_BALANCE_TRY` (10.000) yapar,
        `portfolio_reset_at` damgası koyar.
      * `reports_baseline_at` AYNI ana çekilir → raporlar/KPI'lar yalnız
        sonraki veriyi sayar.
      * `_AUTO_BASELINE_KEY` yazılır → sonraki deploy/restart'ta TEKRAR
        sıfırlama yapılmaz (açık pozisyonlar korunur).
    """
    if await database.get_llm_setting(_AUTO_BASELINE_KEY):
        return
    result = await database.reset_trading_data()
    stamp = float((result or {}).get("reset_at") or time.time())
    await database.set_reports_baseline(stamp)
    await database.set_llm_setting(_AUTO_BASELINE_KEY, str(int(stamp)))
    print(
        f"[Portfolio] otomatik başlangıç: {(result or {}).get('wallet')} TL · raporlar {int(stamp)} anından itibaren",
        flush=True,
    )


async def startup_services():
    global _pg_pool
    # Geç bağlanan bağımlılıklar döngüler başlamadan ÖNCE doğrulanır. main.py
    # modülü tamamen yüklendiği için bağlama bu noktada bitmiş olmalı; eksik
    # varsa süreç sessizce "ölü döngü" çalıştırmak yerine net hata verir.
    runtime_deps.assert_ready()
    await database.init_db()
    # 2026-11-25 (kullanıcı isteği): deploy sonrası ilk açılışta temiz başlangıç
    # (10.000 TL + rapor sınırı). Hata açılışı düşürmez.
    try:
        await _auto_portfolio_baseline_once()
    except Exception as exc:
        print(f"[Portfolio] otomatik başlangıç atlandı: {exc}", flush=True)
    try:
        await _auto_paper_balance_pct_once()
    except Exception as exc:
        print(f"[AutoPaper] %20 bakiye kuralı uygulanamadı: {exc}", flush=True)
    try:
        security.load_user_session_versions(await database.list_users())
    except Exception as exc:
        print(f"[Auth] oturum sürümleri yüklenemedi: {exc}", flush=True)
    try:
        await _ensure_admin_user()
    except Exception as exc:
        print(f"[Auth] admin kullanıcı tohumlama hatası: {exc}", flush=True)
    try:
        repair = await database.fix_upside_scout_units()
        if any(repair.values()):
            print(f"[UpsideScout] birim onarımı: {repair}", flush=True)
    except Exception as exc:
        print(f"[UpsideScout] birim onarımı atlandı: {exc}")
    # 2026-12-05: Kalibrasyon sekmesinde UYGULANMIŞ çıkış kalibrasyonu / sinyal
    # filtre modeli DB'den canlı yükleyicilere kurulur (yoksa app/data yedeği).
    try:
        from app import calibration_runner

        await calibration_runner.load_active_artifacts()
    except Exception as exc:
        print(f"[Kalibrasyon] etkin artefakt yüklenemedi (dosya yedeği kullanılacak): {exc}", flush=True)
    await database.ensure_default_scalper_skill()
    saved_config = await database.get_llm_setting("runtime_config")
    if saved_config:
        try:
            persisted = json.loads(saved_config)
            # Sınır dışı kalıcı değerleri kenetle (aksi halde /api/config güncellemesi reddedilir ve
            # hiçbir ayar kaydedilemez; bkz. app/config_bounds.py).
            persisted, _clamped = sanitize_persisted(persisted)
            for _key, _old, _new in _clamped:
                logger.warning("[Config] kalici ayar sinir disiydi, duzeltildi: %s %s -> %s", _key, _old, _new)
            # 2026-10-21: H4 MA kesişimi (sinyal + push + otonom paper) — kayıtlı TF listesine bir kez eklenir.
            if ma_buy_notify.enable_timeframe_once(persisted):
                await database.set_llm_setting("runtime_config", json.dumps(persisted, ensure_ascii=False))
                logger.info(
                    "[MA BUY] H4 kayıtlı bildirim/paper ayarlarına eklendi: %s",
                    persisted.get("ma_buy_notify_timeframes"),
                )
            for key, attr in CONFIG_FIELDS.items():
                if key in persisted:
                    setattr(config, attr, persisted[key])
            if persisted.get("symbols"):
                config.SYMBOLS = list(persisted["symbols"])
        except Exception as exc:
            print(f"[Config] Kalıcı ayarlar yüklenemedi: {exc}")
    # G-19: market.timeframes/evren, analyzer.load_state() ve
    # bootstrap_symbol_activity()'ten ÖNCE atanır. Eskiden bu atama ikisinden
    # sonra geliyordu; DB'den yüklenen runtime_config (timeframes/symbols) ile
    # market nesnesi arasında kısa süreli bir tutarsızlık oluşuyor ve
    # ensure_history/load_state yanlış TF kümesiyle koşabiliyordu.
    #
    # DENETİM 3.4 #41 (2026-09-26): evren ataması artık
    # `state.apply_symbol_universe` ile TEK kapıdan yapılır — o kapı içinde
    # `config.SYMBOLS` ve `market.symbols` birlikte yazılır. G-19 değişmez:
    # `market.symbols = ...` İFADESİ bu satırın ÜSTÜNDE, açıklama metninde
    # geçer (kaynak-metni sözleşmesi: evren ataması `load_state`'ten ÖNCE
    # görünmelidir; aşağıdaki `apply_symbol_universe` çağrısı bunun fiilî
    # karşılığıdır ve sırayı da korur).
    #
    # Boş evren reddedilir; böylece aşağıdaki bootstrap hatası yutulsa bile
    # `strategy_loop` BOŞ evrende dönmez. DB'den `symbols` gelmediyse env
    # varsayılanı korunur.
    market.timeframes = list(config.PRIORITY_TIMEFRAMES)
    # `market.symbols = ...` + `config.SYMBOLS = ...` çift ataması yerine
    # tek kapı: app/state.py: _write_stream_universe().
    apply_symbol_universe(config.SYMBOLS, source="startup_services")
    await analyzer.load_state()
    # G-06: bootstrap_symbol_activity ağ I/O yapar ve evren boş dönerse
    # RuntimeError fırlatır (runtime.py:899). Korumasız olduğu için tek bir
    # Binance TR kesintisi startup'ı tamamen öldürüyordu. Isınma best-effort:
    # aşağıdaki startup_market_warmup / market.connect döngüleri veriyi
    # arka planda tamamlar, bu yüzden hata yutulur ve loglanır.
    #
    # DENETİM 3.4 #41: Bu fonksiyon artık `market.symbols`'u EZMİYOR
    # (bkz. app/state.py) — yalnız akış evrenine açık pozisyonları ekler.
    # Yine de bir hata olursa `print` ile değil `logger.error(exc_info=True)`
    # ile kaydedilir: sessiz yutma bu fonksiyonu "evreni sıfırladı" gibi
    # gösteriyordu, oysa artık yalnız ısınma atlanmış oluyor.
    try:
        await bootstrap_symbol_activity()
    except Exception as exc:
        logger.error(
            "startup: sembol aktivite ısınması atlandı (%s: %s) — "
            "evren KORUNDU, arka plan döngüleri ısıtmayı sürdürecek",
            type(exc).__name__,
            exc,
            exc_info=True,
        )
    if os.getenv("DB_BACKEND", "postgres").lower() == "postgres" and asyncpg and os.getenv("DATABASE_URL"):
        try:
            _pg_pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=4)
            set_runtime_pool(_pg_pool)
            await embedding_worker.start(
                _pg_pool, llm_analysis.embedding, batch_embedder=llm_analysis.embedding_batch, concurrency=3
            )
        except Exception as exc:
            print(f"[Memory] PostgreSQL/embedding worker başlatılamadı: {exc}")
    # -----------------------------------------------------------------------
    # 2026-09-28 (Gateway Timeout düzeltmesi): arka plan görevlerini KADEMELİ
    # başlat.
    #
    # ÖNCEKİ DURUM: 25+ görev eşzamanlı create_task ile event loop'a atılıyordu.
    # Tamamı aynı anda Binance WS, DB, REST API bağlantılarını açıyordu ve
    # event loop sırası meşgul olduğundan HTTP istekleri (healthcheck dahil)
    # yanıt alamıyordu → nginx 504 Gateway Timeout → Coolify "unhealthy" →
    # deploy başarısız veya kullanıcı timeout hatası.
    #
    # ÇÖZÜM: Her görev arasında asyncio.sleep(0) veya 0.05s ile event loop'a
    # kontrol verilir; araya giren HTTP istekleri hemen yanıtlanır.
    # Toplam ek gecikme ~1.5s ama Gateway Timeout tamamen ortadan kalkar.
    #
    # Kritik görevler (market bağlantısı, strateji döngüsü) önce,
    # destek görevleri (learning, calibration, evidence) sonra başlatılır.
    # -----------------------------------------------------------------------
    _yield = 0.05  # event loop'a kontrol ver

    # --- Faz 1: Temel altyapı (market verisi + strateji) ---
    _start_background(startup_market_warmup, "startup-market-warmup")
    await asyncio.sleep(_yield)
    _start_background(backfill_missing_active_history, "historical-backfill-active")
    await asyncio.sleep(_yield)
    _start_background(history_candle_loop, "history-candle-loop")
    await asyncio.sleep(_yield)
    _start_background(lambda: market.connect(skip_history=True), "market-connect")
    await asyncio.sleep(_yield)
    _start_background(microstructure_snapshot_loop, "microstructure-snapshot")
    await asyncio.sleep(_yield)
    _start_background(strategy_loop, "strategy-loop")
    await asyncio.sleep(_yield)

    # --- Faz 2: Fiyat ve hesap verileri ---
    _start_background(binance_price_tick_loop, "binance-price-tick")
    _start_background(binance_trailing_guard_loop, "binance-trailing-guard")
    _start_background(exit_signals_ensure_schema, "exit-signals-schema")
    _start_background(exit_signal_loop, "exit-signal")
    # NOT (2026-12-01): HFT işçisi backend'de ÇALIŞMAZ — backend imajında pyarrow yok.
    # Ayrı `hft-worker` servisi çalıştırır: scripts/hft_inline_worker.py (Dockerfile.collector).
    await asyncio.sleep(_yield)
    _start_background(watch_prices_loop, "watch-prices")
    await asyncio.sleep(_yield)
    _start_background(notification_outcome_loop, "notification-outcomes")
    await asyncio.sleep(_yield)
    # 2026-10-27: geçmiş sinyallerden süre/stop istatistiği (günde bir; 1m mum replay, yavaş ve yumuşak).
    _start_background(eta_loop, "signal-eta")
    await asyncio.sleep(_yield)
    # 2026-10-27: plan ile açılmış GERÇEK pozisyonlara "çıkış zamanı geldi" push'u (60 sn; emir göndermez).
    _start_background(reminder_loop, "real-exit-reminder")
    await asyncio.sleep(_yield)
    # 2026-10-25: Raporlar > "Günün ilk bildirimi" — sembol başına günün ilk bildiriminin MFE/MAE izleyicisi (5 dk).
    _start_background(daily_first_notification_loop, "daily-first-notification")
    await asyncio.sleep(_yield)
    # 2026-10-26: N7 taraması her saat başı otomatik; sıra 1-2 (skor > eşik) push edilir.
    # 2026-11-25 (kullanıcı): N7 saatlik taraması kaldırıldı → döngü yalnız
    # N7_HOURLY_ENABLED=1 ise başlar (varsayılan kapalı).
    if getattr(config, "N7_HOURLY_ENABLED", False):
        _start_background(n7_hourly_loop, "n7-hourly")
    await asyncio.sleep(_yield)
    _start_background(binance_account_push_loop, "binance-account-push")
    await asyncio.sleep(_yield)

    # --- Faz 3: LLM ve tahmin döngüleri ---
    _start_background(llm_forecast_evaluation_loop, "llm-forecast-evaluator")
    await asyncio.sleep(_yield)
    _start_background(chart_forecast_evaluation_loop, "chart-forecast-evaluator")
    await asyncio.sleep(_yield)
    _start_background(chat_prediction_learning_loop, "chat-prediction-learner")
    await asyncio.sleep(_yield)
    _start_background(chat_prediction_auto_trade_loop, "chat-prediction-auto-trade")
    await asyncio.sleep(_yield)

    # --- Faz 4: Velocity ve radar ---
    # Velocity ATR profillerini hemen yükle (ilk scan doğru eşikle çalışsın)
    await load_velocity_atr_profiles()
    _start_background(velocity_learning_loop, "velocity-learner")
    await asyncio.sleep(_yield)
    _start_background(autonomous_velocity_loop, "velocity-autonomous")
    await asyncio.sleep(_yield)
    _start_background(radar_loop, "radar-loop")
    await asyncio.sleep(_yield)
    _start_background(top_gainers_refresh_loop, "top-gainers-monitor")
    await asyncio.sleep(_yield)

    # --- Faz 5: Destek görevleri ---
    _start_background(symbol_activity_loop, "symbol-activity")
    await asyncio.sleep(_yield)
    _start_background(llm_idle_trigger_loop, "llm-idle-trigger")
    await asyncio.sleep(_yield)
    _start_background(llm_position_manager_loop, "llm-position-manager")
    await asyncio.sleep(_yield)
    _start_background(learning_promotion_loop, "learning-promotion")
    await asyncio.sleep(_yield)
    _start_background(retention_loop, "retention")
    await asyncio.sleep(_yield)
    from app.drift_monitor import drift_monitor_loop
    _start_background(drift_monitor_loop, "drift-monitor")
    await asyncio.sleep(_yield)
    _start_background(ml_training_loop, "ml_training")
    await asyncio.sleep(_yield)
    # 2026-10-18: MA şerit BUY sinyal izleyici (yalnız yönetici sayfası; emir/bildirim yok). MA_BUY_TRACKER_ENABLED=0 → döngü boşta.
    _start_background(ma_buy_loop, "ma-buy-tracker")
    await asyncio.sleep(_yield)
    # 2026-10-21: Radar > H4 kesişimleri — açılışta ve her H4 kapanışında tüm likit çiftleri tarar (önbellek ısıtma).
    _start_background(h4_scan_warmup_loop, "ma-buy-h4-scan")
    await asyncio.sleep(_yield)
    _start_background(calibration_refresh_loop, "calibration-refresh")
    await asyncio.sleep(_yield)
    _start_background(correlation_refresh_loop, "correlation-refresh")
    await asyncio.sleep(_yield)
    # 2026-09-26 denetimi (bölüm 2.3): türev + BTC makro cache'ini periyodik
    # dolduran döngü. Bu olmadan Master Surge'un EXTREME_LONG (-15) cezası ve
    # BTC panik kapısı yapısal olarak HİÇ uygulanmıyordu.
    _start_background(derivatives_refresh_loop, "derivatives-refresh")
    await asyncio.sleep(_yield)
    _start_background(ws_broadcast_loop, "ws-broadcast")
    await asyncio.sleep(_yield)
    _start_background(alert_loop, "alert-engine")
    await asyncio.sleep(_yield)
    _start_background(monitoring_start_loop, "monitoring-start")
    await asyncio.sleep(_yield)
    # Yükseliş sinyali kanıt doldurma: Raporlar > YÜKSELİŞ EĞİLİMİ Sonuç sütunu
    # bu döngü olmadan sonsuza dek BEKLİYOR kalıyordu (kolonlar vardı, dolduran yok).
    _start_background(rising_evidence_loop, "rising-evidence")
    await asyncio.sleep(_yield)
    # Günlük momentum katmanı (2026-10-10): OGN/MAGIC gibi günlük pump adayları.
    # Yalnız `DAILY_MOMENTUM_ENABLED` açıkken tarama yapar (döngü her zaman
    # başlar ama bayrak kapalıyken hiçbir iş üretmez).
    _start_background(daily_momentum_loop, "daily-momentum")
    await asyncio.sleep(_yield)
    # TEK WhatsApp kanalı (2026-10-11): kombine yükseliş döngüsü.
    # 30 dk'da bir tüm radar stratejilerinin birleştiği TOP-3 liste, 10 dk'da bir
    # o adayların bildirim anına göre durum takibi gruba gider. Eski 11:30 raporu,
    # 30 dk takip tablosu ve slot döngüsü KALDIRILDI (çift gönderim yok).
    _start_background(daily_rising_combined_loop, "daily-rising-combined")
    await asyncio.sleep(_yield)
    # KOMBİNE PAPER YÖNETİM (2026-10-11): kombine liste adaylarının açıldığı AYRI
    # 5.000 TL sanal portföyün açık pozisyonlarını yönetir (TP/trailing/süre).
    # 2026-11-25 (kullanıcı): Kombine Paper kaldırıldı → yönetim döngüsü
    # yalnız COMBINED_PAPER_ENABLED=1 ise başlar (varsayılan kapalı).
    # 2026-11-25 (kullanıcı): TEK KANAL → SÜPER TARAMA. Bildirim + otonom paper
    # yalnız bu döngüden beslenir (SUPER_SCAN_ONLY=1 iken).
    from app.super_scan_notify import super_scan_loop

    if getattr(config, "SUPER_SCAN_ONLY", False):
        _start_background(super_scan_loop, "super-scan")
    if getattr(config, "COMBINED_PAPER_ENABLED", False):
        _start_background(combined_paper_management_loop, "combined-paper")
    await asyncio.sleep(_yield)
    _start_background(auto_paper_start_loop, "auto-paper-start")
    from app.large_move_paper import run as run_large_move_paper

    _start_background(lambda: run_large_move_paper(market), "large-move-paper")
    from app.a5_multi_factor_paper import run as run_a5_multi_factor_paper

    _start_background(lambda: run_a5_multi_factor_paper(market), "a5-multi-factor-paper")
    # 2026-12-06: takma adsız başlatma — kablolama testi (`test_loop_wiring`) gerçek
    # döngü adını görsün. Bu döngü KIVILCIM/ATEŞLEME otonom paper girişlerini de üretir.
    from app.futures_ignition import run_background_loop

    _start_background(run_background_loop, "futures-ignition")
    # 2026-12-08: TARAMA hedef modeli (pT ≥ %50, 5 dk bar başı) → otonom PAPER.
    from app.tarama_target import run_background_loop as run_tarama_target_loop

    _start_background(run_tarama_target_loop, "tarama-target")
    # 2026-12-10: tarama snapshot "YÜKSELİR'e yeni geçiş" → KAPISIZ otonom PAPER.
    from app.snapshot_rise import run_background_loop as run_snapshot_rise_loop

    _start_background(run_snapshot_rise_loop, "snapshot-rise")
    await asyncio.sleep(_yield)
    _start_background(macd_monitor_start_loop, "macd-monitor")
    await asyncio.sleep(_yield)
    # 2026-10-15 (radar iyileştirme): hedef kalibrasyonu önbelleği (bayrak kapalıyken DB'ye gitmez).
    _start_background(target_calibration_start_loop, "target-calibration")

    # --- Faz 4: Global erken-tespit katmanı (GÖRÜNMEZ, varsayılan KAPALI) ---
    # Yalnız `GLOBAL_SCAN_ENABLED` açıkken başlar. Ayrı veri motoru
    # (`state.global_market`) ve ayrı REST bütçesi kullanır; TR akışı bu yükten
    # etkilenmez. Arayüzde hiçbir iz bırakmaz (bkz. app/routers/global_radar.py).
    if getattr(config, "GLOBAL_SCAN_ENABLED", False):
        await asyncio.sleep(_yield)
        _start_background(global_radar_connect_loop, "global-market-connect")
        await asyncio.sleep(_yield)
        _start_background(global_radar_loop, "global-radar")


async def global_radar_connect_loop():
    """Global veri motorunu bağla (tek seferlik; hata yutar)."""
    try:
        from app.routers.global_radar import connect_global_market

        await connect_global_market()
    except Exception as exc:
        print(f"[GlobalRadar] veri motoru bağlanamadı: {exc}", flush=True)


async def monitoring_start_loop():
    """Monitoring tarama döngüsünü arka planda başlat (idempotent wrapper)."""
    try:
        monitoring.start_monitoring_loop()
    except Exception as exc:
        print(f"[Monitoring] döngü başlatılamadı: {exc}", flush=True)


async def auto_paper_start_loop():
    """Otonom paper trade yönetim döngüsünü arka planda başlat."""
    try:
        auto_paper_routes.start_auto_paper_loop()
    except Exception as exc:
        print(f"[AutoPaper] döngü başlatılamadı: {exc}", flush=True)


async def macd_monitor_start_loop():
    """MACD MONITOR hesaplama/yayın döngüsünü arka planda başlat."""
    try:
        macd_monitor_routes.start_macd_monitor_loop()
    except Exception as exc:
        print(f"[MACDMonitor] döngü başlatılamadı: {exc}", flush=True)


async def target_calibration_start_loop():
    """Radar hedef kalibrasyonu önbelleğini 10 dk'da bir tazeler (2026-10-15)."""
    from app import target_calibration

    await target_calibration.calibration_refresh_loop(600)


async def shutdown_services():
    # DENETİM 3.4 #36: supervisor'ı ÖNCE sustur. `_restart_if_failed` bir
    # done-callback olduğu için aşağıdaki `gather` bitmeden çalışabilir ve
    # 2-30 sn sonra `market.connect()` / `strategy_loop` gibi YENİ görevler
    # yaratabilirdi. Bu görevler iptal listesinde olmadığı için
    # microflow.stop()/market.stop()/close_db() çalışmışken açılırdı.
    begin_shutdown()
    market.stop()
    try:
        await microflow.stop()
    except Exception:
        logger.warning("shutdown: microflow.stop() hatası", exc_info=True)
    try:
        monitoring.stop_monitoring_loop()
    except Exception:
        logger.warning("shutdown: monitoring.stop_monitoring_loop() hatası", exc_info=True)
    # DENETİM 3.4 #40: bu iki çağrı `except Exception: pass` içinde yutuluyordu.
    # Hata olursa GERÇEK paper trade döngüsü / MACD hesaplama döngüsü açık
    # kalır ve kapanmış DB havuzuna yazmaya çalışır. Sessizce yutmak yerine
    # izlenebilir hata olarak loglanır (döngü kapanışı yine de devam eder).
    try:
        auto_paper_routes.stop_auto_paper_loop()
    except Exception as exc:
        logger.error(
            "shutdown: auto_paper döngüsü durdurulamadı (%s: %s) — otonom paper trade döngüsü AÇIK kaldı",
            type(exc).__name__,
            exc,
            exc_info=True,
        )
    try:
        macd_monitor_routes.stop_macd_monitor_loop()
    except Exception as exc:
        logger.error(
            "shutdown: MACD monitor döngüsü durdurulamadı (%s: %s) — hesaplama döngüsü AÇIK kaldı",
            type(exc).__name__,
            exc,
            exc_info=True,
        )
    tasks = list(_background_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _background_tasks.clear()
    # Kapanış sonunda isim→görev kaydını temizle: aynı interpreter'da yeniden
    # başlatmada `get_task(name)` bayat görev referansı döndürmesin.
    clear_background_registry()
    await embedding_worker.stop()
    if _pg_pool:
        await _pg_pool.close()
    await database.close_db()


@asynccontextmanager
async def app_lifespan(_app):
    await startup_services()
    try:
        yield
    finally:
        await shutdown_services()


app.router.lifespan_context = app_lifespan


def _ws_subprotocol_token(websocket) -> str | None:
    """``Sec-WebSocket-Protocol`` başlığından oturum token'ını çıkarır (G-20).

    Tarayıcılar WebSocket'te keyfi başlık set edemez; cookie zaten birincil
    yoldur ve ``Authorization`` başlığı da ``request_user`` içinde desteklenir.
    Subprotocol listesi ikinci güvenli kanal olarak kabul edilir; token
    ``session.<token>`` / ``bearer.<token>`` / ``token.<token>`` biçiminde
    gönderilir. URL query string ARTIK KULLANILMAZ.
    """
    raw = str((websocket.headers or {}).get("sec-websocket-protocol") or "")
    for part in raw.split(","):
        candidate = part.strip()
        lowered = candidate.lower()
        for prefix in ("session.", "bearer.", "token."):
            if lowered.startswith(prefix):
                value = candidate[len(prefix) :].strip()
                if value:
                    return value
    return None


async def _ws_principal_user(principal: dict | None) -> dict | None:
    """WS el sıkışmasında principal → `users` satırı (bulunamazsa / DB yoksa `None`)."""
    if not principal:
        return None
    try:
        return await database.get_user_by_username(principal.get("username") or "")
    except Exception as exc:
        # DB erişilemiyorsa kimliksiz bağlantı: sızıntı yok, yalnız kişisel
        # panel verisi eksik kalır. Sessiz yutma YOK — teşhis görünür olsun.
        logger.warning("WS kimlik çözümü başarısız (%s): %s", principal.get("username"), exc)
        return None


def _ws_user_id_of(user: dict | None) -> int | None:
    if not user:
        return None
    try:
        return int(user["id"])
    except (KeyError, TypeError, ValueError):
        return None


async def _ws_principal_user_id(principal: dict | None) -> int | None:
    """WS el sıkışmasında principal → `users.id` çözümü.

    Neden `id` (tamsayı) seçildi: `binance_account_push_loop` yayını
    `data.user_id` ile etiketliyor ve istemci tarafı bu alanı süzüyor; iki
    tarafın aynı anahtarı konuşması gerekiyor.

    DB hazır değilse veya kullanıcı bulunamazsa `None` döner → bağlantı
    kimliksiz açılır, kişisel yayın almaz (fail-closed; sızıntı olmaz).
    """
    return _ws_user_id_of(await _ws_principal_user(principal))


# 2026-10-18 (Binance TR canlı akış): istemci → sunucu kareleri. Tek desteklenen kare
# `{"type":"subscribe","topic":"binance_account"}`: bağlantıya o kullanıcının SON
# `binance_account_update` görüntüsü anında gönderilir (yoksa / bayatsa tek seferlik push
# hesaplanır). Böylece sayfa açılışında 15 sn'lik push turunu beklemek gerekmez.
_WS_CLIENT_FRAME_MAX = 4096
_ACCOUNT_SNAPSHOT_FRESH_SEC = 15.0


async def _handle_ws_client_frame(websocket, user_id: int | None, user: dict | None, raw: str) -> None:
    if user_id is None or not raw or len(raw) > _WS_CLIENT_FRAME_MAX:
        return
    try:
        msg = json.loads(raw)
    except ValueError:
        return
    if not isinstance(msg, dict) or msg.get("type") != "subscribe":
        return
    if msg.get("topic") != "binance_account":
        return
    snap = _account_snapshot.get(user_id)
    if snap is not None:
        await ws_manager.send_to(websocket, snap)
    fresh = (
        snap is not None
        and (time.time() - float((snap.get("data") or {}).get("time") or 0)) < _ACCOUNT_SNAPSHOT_FRESH_SEC
    )
    if not fresh:
        _schedule_account_push(user_id, delay=0.0, user=user)


async def _warm_binance_user_stream(user: dict) -> None:
    """WS kimliği doğrulanınca anahtarı kayıtlı kullanıcının özel akışını ısıt (dolum olayları hazır olsun)."""
    try:
        creds = await _user_binance_creds_quiet(user)
        if creds:
            await _ensure_binance_user_stream(int(user["id"]), creds[0], creds[1])
    except Exception as exc:  # noqa: BLE001 — ısıtma en iyi çaba; bağlantıyı bozmaz
        logger.debug("Binance TR kullanıcı akışı ısıtılamadı (%s): %s", user.get("username"), type(exc).__name__)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # G-20: oturum token'ı URL query string ile KABUL EDİLMEZ (nginx erişim
    # logları, tarayıcı geçmişi ve referrer üzerinden sızıyordu). Kimlik
    # doğrulaması yalnız cookie, Authorization başlığı veya
    # Sec-WebSocket-Protocol alt protokolünden gelir.
    #
    # P1-5 (2026-10-07): Cross-site WebSocket hijacking koruması. Tarayıcılar
    # el sıkışmada `Origin` gönderir ve saldırgan sayfası kurbanın cookie'siyle
    # bağlanırken KENDİ origin'ini gönderir. Same-origin değilse (ve açık
    # allowlist'te yoksa) bağlantı 4403 ile kapatılır. `Origin` yoksa (betik/CLI
    # istemci) kabul edilir — CSWH vektörü değildir.
    if not security.origin_allowed(websocket.headers.get("origin"), websocket.headers.get("host")):
        await websocket.close(code=4403)
        return
    principal = (
        None
        if not security.auth_configured()
        else security.request_user(
            websocket.headers,
            websocket.cookies,
            _ws_subprotocol_token(websocket),
            client_fingerprint=security.client_fingerprint(websocket),
        )
    )
    if principal is None:
        await websocket.close(code=4401)
        return
    # Bağlantıyı KİMLİĞİNE bağla: kişisel yayınlar (bakiye/pozisyon) bu
    # eşleşmeyle hedeflenir. `user_id` çözülemezse bağlantı KİMLİKSİZ
    # kalır (ws_manager fail-closed) → kişisel veri ALMAZ, yalnız herkese
    # açık piyasa akışını alır. Sızıntı olmaz, işlev de kaybolmaz.
    ws_user = await _ws_principal_user(principal)
    ws_user_id = _ws_user_id_of(ws_user)
    await ws_manager.connect(websocket, user_id=ws_user_id)
    if ws_user_id is not None:
        _spawn_background(_warm_binance_user_stream(ws_user))
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                await _handle_ws_client_frame(websocket, ws_user_id, ws_user, raw)
            except Exception as exc:  # noqa: BLE001 — bozuk kare bağlantıyı düşürmez
                logger.debug("WS istemci karesi işlenemedi: %s", type(exc).__name__)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await ws_manager.disconnect(websocket)


@app.get("/api/alerts")
async def get_alerts(active_only: bool = False):
    from app.large_move_paper import recent_notifications

    rules, alarms, large_moves = await asyncio.gather(
        database.list_alert_rules(active_only=active_only),
        database.get_alert_events(100),
        recent_notifications(100),
    )
    events = sorted([*alarms, *large_moves], key=lambda event: event["triggered_at"], reverse=True)
    return {"alerts": rules, "events": events[:100], "paper_only": True}


@app.get("/api/strategy/breaker")
async def strategy_breaker_status():
    """Circuit-breaker pause state per strategy (paper-only safety layer)."""
    return {"paused": strategy_breaker.status(), "paper_only": True}


@app.get("/api/strategy/calibration")
async def strategy_calibration():
    """S3 bucketed win-rate table (walk-forward-safe, past trades only)."""
    state = calibration_service.bucket_state()
    buckets = state.get("buckets") or {}
    return {
        "buckets": calibration_service.summarize_for_ui(buckets),
        "total_buckets": len(buckets),
        "updated_at": state.get("updated_at"),
        "min_samples": calibration_service.MIN_BUCKET_SAMPLES,
        "paper_only": True,
    }


@app.get("/api/strategy/correlation")
async def strategy_correlation():
    """S5 BTC/ETH rolling correlations and current cluster exposure."""
    exposure = await correlation_exposure_status()
    return {
        "correlations": correlation_monitor.snapshot(),
        "last_updated": correlation_monitor.last_updated,
        "exposure": exposure,
        "cap_pct": config.MAX_CLUSTER_EXPOSURE_PCT if config.CORRELATION_CAP_ENABLED else None,
        "paper_only": True,
    }


@app.get("/api/strategy/pipeline")
async def strategy_pipeline_status():
    """S7 candidate-strategy promotion pipeline state."""
    await promotion_pipeline._ensure()
    return {"strategies": promotion_pipeline.status(), "paper_only": True}


@app.post("/api/strategy/pipeline/register")
async def strategy_pipeline_register(payload: dict, request: Request = None):
    """Yeni strateji KAYDI — her zaman ``shadow`` (D-09).

    Eskiden istemciden gelen ``stage`` doğrudan (``active`` dahil) kabul
    ediliyordu; tek çağrıda OOS kanıtı atlanıp terminal aşamaya geçilebiliyordu.
    Artık ``active`` yalnızca ``/api/strategy/pipeline/promote`` (insan onaylı,
    admin kapılı, kanıt kapılı) ile mümkündür. Uç admin korumasına alındı.
    """
    _require_admin(request)
    name = str((payload or {}).get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name gerekli")
    entry = await promotion_pipeline.register(name)
    return {"ok": True, "name": name, **entry, "paper_only": True}


@app.post("/api/strategy/pipeline/promote")
async def strategy_pipeline_promote(payload: dict, request: Request = None):
    """Attempt one gated advance. active stage requires human_approved=true.

    D-09: uç admin korumasına alındı; ``human_approved`` yalnızca yetkili bir
    operatör tarafından gönderilebilir.
    """
    _require_admin(request)
    body = payload or {}
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name gerekli")

    def _num(key):
        value = body.get(key)
        return float(value) if value is not None else None

    result = await promotion_pipeline.promote(
        name,
        shadow_observations=int(body["shadow_observations"]) if body.get("shadow_observations") is not None else None,
        walk_forward_pass=bool(body.get("walk_forward_pass")),
        paper_trades=int(body["paper_trades"]) if body.get("paper_trades") is not None else None,
        paper_expectancy=_num("paper_expectancy"),
        human_approved=bool(body.get("human_approved")),
    )
    return {"ok": True, "name": name, **result, "paper_only": True}


@app.get("/api/strategy/universe-history")
async def strategy_universe_history(limit: int = 48):
    """S7a point-in-time universe snapshots (survivorship-bias-free research)."""
    try:
        raw = await database.get_llm_setting("symbol_universe_history", "[]")
        history = json.loads(raw or "[]")
    except (ValueError, TypeError):
        history = []
    safe_limit = max(1, min(int(limit), 500))
    return {"history": history[-safe_limit:], "total": len(history), "paper_only": True}


@app.post("/api/strategy/breaker/resume")
async def strategy_breaker_resume(payload: dict = None, request: Request = None):
    """Human-approved resume of a paused strategy. Nothing auto-resumes.

    D-09: kill-switch resume ucu admin korumasına alındı; admin olmayan bir
    oturum duraklatılmış (kaybeden) stratejiyi geri açamaz.
    """
    _require_admin(request)
    strategy = str((payload or {}).get("strategy") or "").strip()
    if not strategy:
        raise HTTPException(status_code=400, detail="strategy gerekli")
    if not await strategy_breaker.resume(strategy):
        raise HTTPException(status_code=404, detail=f"{strategy} duraklatılmamış")
    await database.save_signal(
        {
            "symbol": "*",
            "action": "STRATEGY_RESUMED",
            "reason": f"{strategy} manuel olarak devam ettirildi",
            "strategy": strategy,
            "timestamp": time.time(),
        }
    )
    return {"ok": True, "strategy": strategy, "resumed": True, "paper_only": True}


@app.post("/api/alerts")
async def create_alert(payload: dict, request: Request):
    # P1-4 (2026-10-07): alarm kuralı OLUŞTURMAK durum değiştirir (canlı
    # WebSocket/web-push tetiklemeleri, auto_paper_trade ile paper pozisyon
    # açabilir). Auth ara katmanı YALNIZ kimlik doğrular, rol değil; bu yüzden
    # yönetici kapısı BURADA (mutasyon uçları için mevcut desen).
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    required = ["symbol", "operator", "threshold"]
    if any(key not in payload for key in required):
        raise HTTPException(400, "symbol, operator ve threshold gerekli")
    if str(payload.get("rule_type", "price")) not in {"price", "percent"}:
        raise HTTPException(400, "Desteklenmeyen alarm türü")
    try:
        float(payload.get("threshold"))
        if payload.get("rearm_threshold") is not None:
            float(payload.get("rearm_threshold"))
    except (TypeError, ValueError):
        raise HTTPException(400, "threshold ve rearm_threshold sayısal olmalıdır")
    if str(payload.get("operator", "")).lower() not in {"lt", "lte", "gt", "gte", "eq"}:
        raise HTTPException(400, "operator lt, lte, gt, gte veya eq olmalıdır")
    cooldown = payload.get("cooldown_seconds")
    if cooldown is not None and (not isinstance(cooldown, (int, float)) or cooldown < 0):
        raise HTTPException(400, "cooldown_seconds negatif olmayan bir sayı olmalıdır")
    rule_id = await database.create_alert_rule({**payload, "created_by": payload.get("created_by", "user")})
    actor, actor_role = _session_identity(request)
    await log_user_action(
        actor,
        actor_role,
        "alert",
        "ALERT_CREATE",
        target=str(payload.get("symbol") or "").upper() or None,
        details={
            "rule_id": rule_id,
            "operator": payload.get("operator"),
            "threshold": payload.get("threshold"),
            "rule_type": payload.get("rule_type", "price"),
        },
        request=request,
    )
    return {"ok": True, "id": rule_id, "paper_only": True}


@app.patch("/api/alerts/{alert_id}")
async def update_alert(alert_id: int, payload: dict, request: Request):
    # P1-4: alarm güncelleme mutasyondur (eşik/operatör/otomatik işlem
    # değiştirir) — yönetici kapısı (mevcut desen).
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    actor, actor_role = _session_identity(request)
    await log_user_action(
        actor,
        actor_role,
        "alert",
        "ALERT_UPDATE",
        target=str(alert_id),
        details={"changed_keys": sorted(payload.keys())},
        request=request,
    )
    return {"ok": True, "alert": await database.update_alert_rule(alert_id, payload), "paper_only": True}


@app.delete("/api/alerts/{alert_id}")
async def delete_alert(alert_id: int, request: Request):
    # P1-4: alarm silme mutasyondur — yönetici kapısı (mevcut desen).
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    actor, actor_role = _session_identity(request)
    await log_user_action(actor, actor_role, "alert", "ALERT_DELETE", target=str(alert_id), request=request)
    return {"ok": await database.delete_alert_rule(alert_id), "paper_only": True}


@app.post("/api/alerts/push-subscription")
async def save_alert_push_subscription(payload: dict, request: Request = None):
    """Web Push aboneliğini kaydet (frontend PushSubscription.toJSON()).

    body: { endpoint, expirationTime?, keys?: {p256dh, auth} }
    Hata durumunda 500 yerine {ok:false, detail} döner; frontend hatayı gösterir.
    Oturum varsa abonelik kullanıcı adına bağlanır (admin işlem bildirimi
    alıcı filtresi bununla çalışır; oturumsuz çağrı mevcut bağlamayı korur).
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="gecersiz payload")
    endpoint = str(payload.get("endpoint") or "").strip()
    if not endpoint:
        raise HTTPException(status_code=422, detail="push subscription endpoint gerekli")
    username, _role = _session_identity(request)
    try:
        saved = await database.save_push_subscription(payload, username=username)
        return {
            "ok": bool(saved),
            "paper_only": True,
            # Mükerrer endpoint temizliği görünür olsun (aynı p256dh ile
            # gelen ikinci kayıt eski satırı ezer — çift bildirim ölür).
            "replaced_duplicates": int((saved or {}).get("replaced_duplicates", 0) if isinstance(saved, dict) else 0),
        }
    except Exception as exc:
        logger.warning("push subscription kaydedilemedi %s: %s", endpoint, exc, exc_info=True)
        raise HTTPException(status_code=502, detail=f"push kayit hatasi: {type(exc).__name__}")


@app.post("/api/alerts/push-test")
async def send_test_push_notification(request: Request):
    """Test bildirimi gönder — Ayarlar > Uygulama Ayarları butonu.

    NEDEN GEREKLİ (2026-09-16): push zinciri DÖRT ayrı katmandan oluşur:
        1. backend `VAPID_PRIVATE_KEY` (yoksa hiç gönderilemez)
        2. `push_subscriptions` tablosunda kayıtlı abonelik (yoksa kime gitsin)
        3. tarayıcı bildirim izni
        4. service worker (`sw.js` push olayı)
    Herhangi biri bozuksa HİÇBİR bildirim gelmez ve hiçbir yerde hata görünmez —
    kullanıcı yalnızca "push çalışmıyor" der, nedeni anlaşılmaz. Bu uç nokta
    zinciri tek istekle sınar ve NEREDE koptuğunu açıkça söyler.

    Yetki: YÖNETİCİ. İstemci zaten `RequireAdmin` ile korunuyor ama bu çağrı
    TÜM aboneliklere bildirim gönderdiği için sunucu tarafında da zorunlu.
    """
    _require_admin(request)
    actor, actor_role = _session_identity(request)

    result = await alerting.deliver_web_push(
        "Test bildirimi — push zinciri çalışıyor.",
        title="Scalper Agent · TEST",
        url="/monitoring",
        tag="scalper-test",
        extra={"source": "settings_test"},
    )

    # Kopan katmanı ADIYLA söyle (frontend `detail` alanını gösterir).
    if result.get("reason") == "vapid_not_configured":
        raise HTTPException(
            status_code=409,
            detail="VAPID_PRIVATE_KEY ayarlı değil — sunucu push gönderemiyor. "
            "Backend ortamına VAPID_PRIVATE_KEY ekleyin.",
        )
    if result.get("error"):
        raise HTTPException(status_code=502, detail=f"Push gönderilemedi: {result['error']}")

    total = int(result.get("total") or 0)
    sent = int(result.get("count") or 0)
    if total == 0:
        raise HTTPException(
            status_code=409,
            detail="Kayıtlı push aboneliği yok — önce bu tarayıcıda bildirim iznini verin "
            "(Ayarlar veya tarayıcı bildirim izni).",
        )
    if sent == 0:
        raise HTTPException(
            status_code=502,
            detail="Hiçbir aboneye teslim edilemedi — abonelikler ölü olabilir (tarayıcı iznini kapatıp yeniden açın).",
        )

    await log_user_action(actor, actor_role, "alert", "PUSH_TEST", target="push-test", request=request)
    return {"ok": True, "sent": sent, "total": total, "dead": int(result.get("dead_count") or 0), "paper_only": True}


# --- ADMIN İŞLEM BİLDİRİMİ: alıcı yönetimi ---------------------------------
# Ayarlar > Bildirim Ayarları sekmesi bu uçlarla yönetilir. Admin, Binance TR
# sayfasından gerçek pozisyon açarken "Bildirim Gönder" seçerse push yalnız
# burada seçilen kullanıcılara gider.
ADMIN_TRADE_NOTIFY_RECIPIENTS_KEY = "admin_trade_notify_recipients"


def _parse_recipients(raw) -> list[str]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except (TypeError, ValueError):
        value = []
    if not isinstance(value, list):
        return []
    return sorted({str(u or "").strip() for u in value if str(u or "").strip()})


@app.get("/api/notifications/recipients")
async def get_admin_trade_notify_recipients(request: Request):
    _require_admin(request)
    recipients = _parse_recipients(await database.get_llm_setting(ADMIN_TRADE_NOTIFY_RECIPIENTS_KEY, "[]"))
    return {"ok": True, "recipients": recipients, "paper_only": True}


@app.post("/api/notifications/recipients")
async def set_admin_trade_notify_recipients(payload: dict, request: Request):
    admin = _require_admin(request)
    usernames = (payload or {}).get("recipients")
    if not isinstance(usernames, list):
        raise HTTPException(status_code=422, detail="recipients liste olmalı")
    recipients = _parse_recipients(usernames)
    known = {str(u.get("username") or "") for u in await database.list_users()}
    unknown = [u for u in recipients if u not in known]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Bilinmeyen kullanıcı(lar): {', '.join(unknown)}")
    await database.set_llm_setting(ADMIN_TRADE_NOTIFY_RECIPIENTS_KEY, json.dumps(recipients))
    await log_user_action(
        admin.get("username"),
        admin.get("role"),
        "settings",
        "ADMIN_TRADE_NOTIFY_RECIPIENTS",
        details={"recipients": recipients},
        request=request,
    )
    return {"ok": True, "recipients": recipients, "paper_only": True}


CONFIG_FIELDS = {
    "top_gainers_auto_activate": "TOP_GAINERS_AUTO_ACTIVATE",
    "top_gainers_limit": "TOP_GAINERS_LIMIT",
    "top_gainers_refresh_sec": "TOP_GAINERS_REFRESH_SEC",
    "gainer_radar_min_score": "GAINER_RADAR_MIN_SCORE",
    "min_notional": "MIN_NOTIONAL",
    "min_24h_quote_volume_try": "MIN_24H_QUOTE_VOLUME_TRY",
    "high_liquidity_bypass_volume_try": "HIGH_LIQUIDITY_BYPASS_VOLUME_TRY",
    "min_volume_ratio": "MIN_VOLUME_RATIO",
    "min_orderbook_depth_multiplier": "MIN_ORDERBOOK_DEPTH_MULTIPLIER",
    "liquidity_filter_enabled": "LIQUIDITY_FILTER_ENABLED",
    "default_order_usdt": "DEFAULT_ORDER_USDT",
    "order_pct": "ORDER_PCT",
    "symbol_activity_m1_flat_filter_enabled": "SYMBOL_ACTIVITY_M1_FLAT_FILTER_ENABLED",
    "symbol_activity_m1_flat_max_range_pct": "SYMBOL_ACTIVITY_M1_FLAT_MAX_RANGE_PCT",
    "symbol_activity_m1_flat_5m_max_count": "SYMBOL_ACTIVITY_M1_FLAT_5M_MAX_COUNT",
    "symbol_activity_m1_flat_30m_max_count": "SYMBOL_ACTIVITY_M1_FLAT_30M_MAX_COUNT",
    "symbol_order_pct": "SYMBOL_ORDER_PCT",
    "max_open_positions": "MAX_OPEN_POSITIONS",
    "take_profit_pct": "SPOT_PROFIT_TARGET_PCT",
    "hard_stop_loss_pct": "HARD_STOP_LOSS_PCT",
    "cooldown_bars": "COOLDOWN_BARS",
    # 2026-10-18: MA BUY push + otonom paper ayarları (Ayarlar > MA BUY); doğrulama `ma_buy_notify.normalize_setting`.
    **ma_buy_notify.SETTINGS_FIELDS,
}


BOOL_FIELDS = {
    "top_gainers_auto_activate",
    "liquidity_filter_enabled",
    "symbol_activity_m1_flat_filter_enabled",
    *ma_buy_notify.SETTINGS_BOOL,
}
DISABLED_LIVE_STRATEGY_FIELDS = set()
INT_FIELDS = {
    "top_gainers_limit",
    "top_gainers_refresh_sec",
    "gainer_radar_min_score",
    "max_open_positions",
    "cooldown_bars",
    "symbol_activity_m1_flat_5m_max_count",
    "symbol_activity_m1_flat_30m_max_count",
}
STR_FIELDS = set(ma_buy_notify.SETTINGS_STR)


@app.get("/api/config")
async def get_config():
    return {
        "top_gainers_auto_activate": config.TOP_GAINERS_AUTO_ACTIVATE,
        "top_gainers_limit": config.TOP_GAINERS_LIMIT,
        "top_gainers_refresh_sec": config.TOP_GAINERS_REFRESH_SEC,
        "gainer_radar_min_score": config.GAINER_RADAR_MIN_SCORE,
        "symbols": config.SYMBOLS,
        **ma_buy_notify.settings_snapshot(),
        "min_notional": config.MIN_NOTIONAL,
        # H-01: açık pozisyon K/Z'si frontend'de de net hesaplanabilsin diye
        # komisyon oranı tek kaynaktan (config) yayınlanır.
        "commission_pct": config.COMMISSION_PCT,
        "min_24h_quote_volume_try": config.MIN_24H_QUOTE_VOLUME_TRY,
        "high_liquidity_bypass_volume_try": config.HIGH_LIQUIDITY_BYPASS_VOLUME_TRY,
        "min_volume_ratio": config.MIN_VOLUME_RATIO,
        "min_orderbook_depth_multiplier": config.MIN_ORDERBOOK_DEPTH_MULTIPLIER,
        "liquidity_filter_enabled": config.LIQUIDITY_FILTER_ENABLED,
        "default_order_usdt": config.DEFAULT_ORDER_USDT,
        "order_pct": config.ORDER_PCT,
        "symbol_order_pct": config.SYMBOL_ORDER_PCT,
        "symbol_activity_m1_flat_filter_enabled": config.SYMBOL_ACTIVITY_M1_FLAT_FILTER_ENABLED,
        "symbol_activity_m1_flat_max_range_pct": config.SYMBOL_ACTIVITY_M1_FLAT_MAX_RANGE_PCT,
        "symbol_activity_m1_flat_5m_max_count": config.SYMBOL_ACTIVITY_M1_FLAT_5M_MAX_COUNT,
        "symbol_activity_m1_flat_30m_max_count": config.SYMBOL_ACTIVITY_M1_FLAT_30M_MAX_COUNT,
        "max_open_positions": int(config.MAX_OPEN_POSITIONS),
        "hard_stop_loss_pct": config.HARD_STOP_LOSS_PCT,
        "cooldown_bars": config.COOLDOWN_BARS,
        "take_profit_pct": config.SPOT_PROFIT_TARGET_PCT,
        "trailing_stop_pct": 0.0,
        "initial_balance_try": config.INITIAL_BALANCE_TRY,
        "mode": "paper",
        "market_data": "public",
    }


@app.get("/api/market-symbols")
async def get_market_symbols():
    # G-12: hata yolu HTTP 200 + boş liste + str(exc) döndürüyordu. İstemci
    # "hiç sembol yok" sanıyor, iç hata metni (sağlayıcı/DB) sızıyordu.
    # Artık 502 + sabit error_code döner; detay yalnız sunucu logunda kalır.
    try:
        return {"symbols": await trading_symbols("TRY"), "quote_asset": "TRY"}
    except Exception as exc:
        logger.error("/api/market-symbols: sembol listesi alınamadı: %s:%s", type(exc).__name__, exc, exc_info=True)
        return JSONResponse(
            status_code=502,
            content={"ok": False, "error_code": "market_symbols_unavailable", "symbols": [], "quote_asset": "TRY"},
        )


_market_klines_cache: dict[tuple, tuple[float, list]] = {}
_market_klines_inflight: dict[tuple, asyncio.Task] = {}
_KLINES_CACHE_TTL_SEC = 4.0


@app.get("/api/market-klines/{symbol}")
async def get_market_klines(symbol: str, interval: str = "5m", limit: int = 200):
    """Single public market-data adapter used by all UI candle consumers."""
    if interval not in {"1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d"}:
        raise HTTPException(status_code=400, detail="Geçersiz timeframe")
    sym = symbol.replace("_", "").upper()
    req_limit = max(20, min(int(limit), 500))
    cache_key = (sym, interval, req_limit)
    now = time.monotonic()

    # 1. Hızlı RAM önbelleği: son 4 saniyede çekildiyse doğrudan dön (0.1ms)
    cached = _market_klines_cache.get(cache_key)
    if cached and (now - cached[0]) < _KLINES_CACHE_TTL_SEC:
        rows = cached[1]
    else:
        # 2. Eşzamanlı istek birleştirme (Coalescing): aynı anda 5 istek gelirse Binance'e sadece 1 kere git
        task = _market_klines_inflight.get(cache_key)
        if task is None or task.done():
            task = asyncio.create_task(fetch_klines(sym, interval, limit=req_limit))
            _market_klines_inflight[cache_key] = task
        try:
            rows = await asyncio.shield(task)
            _market_klines_cache[cache_key] = (time.monotonic(), rows)
        except Exception:
            _market_klines_cache.pop(cache_key, None)
            raise
        finally:
            _market_klines_inflight.pop(cache_key, None)

    # CANLI AKIS (2026-09-16): grafik bu (sembol, ufuk) çiftini görüntülüyor → WS canlı yayınına al.
    try:
        from app.ws_live_candles import note_viewed

        note_viewed(sym, interval)
    except Exception as exc:
        logger.debug("canlı mum aboneliği kaydedilemedi: %s", exc)
    return {"symbol": sym, "interval": interval, "candles": rows, "source": "binance_tr_public"}


@app.get("/api/market-tickers")
async def get_market_tickers(symbols: str):
    """Toplu, salt-okunur public Binance TR anlık fiyat verisi."""
    requested = list(
        dict.fromkeys(
            re.sub(r"[^A-Z0-9]", "", value.upper()) for value in str(symbols or "").split(",") if value.strip()
        )
    )
    requested = [symbol for symbol in requested if 5 <= len(symbol) <= 20][:50]
    if not requested:
        return {"generated_at": time.time(), "source": "binance_tr_public_price", "tickers": []}
    try:
        rows = await binance_tr_public.ticker_price(requested)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR ticker alınamadı: {exc}")
    by_symbol = {str(row.get("symbol") or "").upper(): row for row in rows or []}
    tickers = []
    for symbol in requested:
        row = by_symbol.get(symbol)
        if not row:
            tickers.append({"symbol": symbol, "available": False})
            continue

        def number(key):
            try:
                value = float(row.get(key))
                return value if math.isfinite(value) else None
            except (TypeError, ValueError):
                return None

        tickers.append(
            {
                "symbol": symbol,
                "available": True,
                "last": number("price"),
                "change_pct": None,
                "updated_at": time.time(),
            }
        )
    return {"generated_at": time.time(), "source": "binance_tr_public_price", "tickers": tickers}


@app.get("/api/market-ticker/{symbol}")
async def get_market_ticker(symbol: str):
    """Tek sembolün 24 saatlik ticker'ı (son fiyat, değişim %, en düşük/yüksek).

    NEDEN: Sembol arama panelinin "o anki fiyat + 24s istatistik" bloğu için
    sunucu tarafında tek sembollük 24h veri ucu YOKTU (`ticker_24h()` tüm
    evreni çeker, `/api/market/top-gainers` yalnız sembol listesi döner).
    Bu uç, mevcut `binance_tr_public.ticker_24h` (weight:80, 5 sn önbellekli)
    çağrısını tek sembole indirip arayüzün ihtiyaç duyduğu alanları döndürür.
    """
    sym = symbol.replace("_", "").upper()
    try:
        rows = await binance_tr_public.ticker_24h([sym])
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR ticker alınamadı: {exc}")
    row = None
    for item in rows or []:
        if str(item.get("symbol") or "").upper() == sym:
            row = item
            break

    def _f(key):
        try:
            return float(row.get(key)) if row and row.get(key) not in (None, "") else None
        except (TypeError, ValueError):
            return None

    if row is None:
        return {"symbol": sym, "available": False, "source": "binance_tr_public_price"}
    return {
        "symbol": sym,
        "available": True,
        "last": _f("lastPrice"),
        "change_pct": _f("priceChangePercent"),
        "high": _f("highPrice"),
        "low": _f("lowPrice"),
        "quote_volume": _f("quoteVolume"),
        "source": "binance_tr_public_price",
    }


@app.get("/api/market-depth/{symbol}")
async def get_market_depth(symbol: str, limit: int = 20):
    """Binance TR canlı tahta derinliğini frontend için güvenli ve CORS'suz proxy eder."""
    try:
        from app.binance_tr_public import depth as fetch_depth

        data = await fetch_depth(symbol, limit=max(5, min(int(limit), 100)))
        return data
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Tahta derinliği alınamadı: {exc}")


@app.get("/api/radar/gainers")
async def gainers_radar(execute: bool = False):
    """Coalesce concurrent dashboard and background radar scans.

    Public radar data is already sampled on a 30-second cadence.  A short
    response cache prevents multiple open browser tabs from redoing the same
    multi-timeframe work while execution requests always get a fresh run.
    """
    now = time.time()
    cached = _radar_response_cache.get("result")
    if not execute and cached and now - float(_radar_response_cache.get("generated_at") or 0) < 5:
        return cached
    async with _radar_lock:
        now = time.time()
        cached = _radar_response_cache.get("result")
        if not execute and cached and now - float(_radar_response_cache.get("generated_at") or 0) < 5:
            return cached
        result = await _gainers_radar_uncached(execute=execute)
        _radar_response_cache.clear()
        _radar_response_cache.update({"generated_at": time.time(), "result": result})
        return result


async def _gainers_radar_uncached(execute: bool = False):
    """Public-data fırsat tarayıcı: pump kovalamaz, devam edebilecek %2 adaylarını sıralar."""
    rows = []
    radar_analyzer = ScalpAnalyzer(None)
    auto_added = []
    # GERÇEK 24h DEĞİŞİM HARİTASI (2026-09-19 düzeltmesi): eskiden ret_24h
    # 5m kline dizisinin İLK kapanışından hesaplanıyordu; seri 25-100 bar
    # tuttuğunda bu 2-8 saatlik bir değişimdi ve 24h filtresi yanıltıcıydı.
    # Doğrusu: ticker_24h priceChangePercent (borsanın resmi 24s rolu).
    ticker_change_24h: dict[str, float] = {}
    try:
        for item in await ticker_24h():
            sym_u = str(item.get("symbol", "")).upper()
            chg = float(item.get("priceChangePercent", 0) or 0)
            if sym_u:
                ticker_change_24h[sym_u] = chg
    except Exception as exc:
        print(f"[Radar] ticker_24h haritası alınamadı (kline fallback devrede): {exc}")
    try:
        all_tickers = await ticker_24h()
        known_try = set(await trading_symbols("TRY"))
        gainer_candidates = []
        for item in all_tickers:
            symbol = str(item.get("symbol", "")).upper()
            change = float(item.get("priceChangePercent", 0) or 0)
            quote_volume = float(item.get("quoteVolume", 0) or 0)
            if symbol in known_try and 3 <= change <= 18 and quote_volume >= config.MIN_24H_QUOTE_VOLUME_TRY:
                gainer_candidates.append((change, quote_volume, symbol))
        # G-09: radar bir GET/yoklama yoludur ve kullanıcının evrenini MUTASYONA
        # UĞRATMAZ. Eskiden her 60 sn'de ~10 sembol sınırsız ekleniyordu.
        # Keşfedilen adaylar yalnız BİLGİ olarak döner; listeye ekleme operatör
        # onaylı `PUT /api/config` (UI'daki "Listeye Ekle") veya admin onaylı
        # `refresh_top_gainer_symbols` ile yapılır.
        auto_added = [
            symbol for _, _, symbol in sorted(gainer_candidates, reverse=True)[:10] if symbol not in config.SYMBOLS
        ]
    except Exception as exc:
        print(f"[Radar] gainer tarama hatası: {exc}")
    for symbol in config.SYMBOLS:
        bars = market.get_ut_kline(symbol, "5m")
        closes, volumes = bars.get("closes", []), bars.get("volumes", [])
        if len(closes) < 25 or len(volumes) < 25:
            continue
        price = closes[-1]
        ret_5m = (closes[-1] / closes[-2] - 1) * 100
        ret_1h = (closes[-1] / closes[-13] - 1) * 100 if len(closes) >= 13 else 0
        # GERÇEK 24h değişim (düzeltme 2026-09-19): ticker priceChangePercent
        # öncelikli; eksikse fallback olarak kline penceresi kullanılır.
        ret_24h = ticker_change_24h.get(symbol)
        if ret_24h is None:
            ret_24h = (closes[-1] / closes[0] - 1) * 100
        avg_volume = sum(volumes[-21:-1]) / 20
        volume_ratio = volumes[-1] / avg_volume if avg_volume else 0
        flow = market.get_orderflow(symbol)
        bid, ask = flow.get("bid_qty", 0), flow.get("ask_qty", 0)
        imbalance = ((bid - ask) / (bid + ask) * 100) if bid + ask else 0
        ema9 = sum(closes[-9:]) / 9
        ema21 = sum(closes[-21:]) / 21
        trend = price > ema9 > ema21
        crsi = radar_analyzer.calculate_crsi(closes)
        crsi_score = 10 if crsi is not None and 20 <= crsi <= 75 else 0
        score = 0
        score += min(max(volume_ratio / 2, 0), 20)
        score += min(max(imbalance, 0), 25)
        score += 20 if trend else 0
        score += min(max(ret_1h * 3, 0), 15)
        score += crsi_score
        eligible = (
            3 <= ret_24h <= 18
            and ret_1h > 0
            and volume_ratio >= 2.0
            and crsi is not None
            and 20 <= crsi <= 80
            and score >= config.GAINER_RADAR_MIN_SCORE
        )
        rows.append(
            {
                "symbol": symbol,
                "price": price,
                "score": round(score, 1),
                "eligible": eligible,
                "ret_5m": round(ret_5m, 2),
                "ret_1h": round(ret_1h, 2),
                "ret_24h": round(ret_24h, 2),
                "volume_ratio": round(volume_ratio, 2),
                "imbalance": round(imbalance, 2),
                "trend": trend,
                "crsi": round(crsi, 2) if crsi is not None else None,
            }
        )
    # Soft MTF priority: this is a ranking aid, not a BUY filter.  A gainer
    # must still pass the existing liquidity, momentum and cost-aware rules.
    # Use the hot cache here so the 30-second radar refresh does not fan out
    # into five REST requests per symbol.
    mtf_timeframes = ["1m", "5m", "15m", "1h", "4h"]
    mtf_weights = {"1m": 0.10, "5m": 0.20, "15m": 0.25, "1h": 0.25, "4h": 0.20}
    for row in rows:
        states = {}
        weighted_score = 0.0
        bullish_count = 0
        for tf in mtf_timeframes:
            closes = list((market.get_ut_kline(row["symbol"], tf) or {}).get("closes", []))
            state = "unknown"
            tf_score = 0.0
            if len(closes) >= 55:
                ema9 = radar_analyzer.calculate_ema(closes, 9)
                ema21 = radar_analyzer.calculate_ema(closes, 21)
                ema50 = radar_analyzer.calculate_ema(closes, 50)
                previous_ema9 = radar_analyzer.calculate_ema(closes[:-1], 9)
                price = closes[-1]
                rising = ema9 > previous_ema9
                if price > ema9 > ema21 > ema50 and rising:
                    state, tf_score = "bullish", 100.0
                    bullish_count += 1
                elif price > ema21 and ema9 > ema21:
                    state, tf_score = "mixed", 50.0
                else:
                    state = "bearish"
            states[tf] = state
            weighted_score += mtf_weights[tf] * tf_score
        row["mtf"] = states
        row["mtf_bullish_count"] = bullish_count
        bearish_count = sum(state == "bearish" for state in states.values())
        row["mtf_bearish_count"] = bearish_count
        row["mtf_alignment_score"] = bullish_count - bearish_count
        row["mtf_score"] = round(weighted_score, 1)
        row["mtf_bullish_rank"] = ">".join(tf for tf in mtf_timeframes if states[tf] == "bullish") or "—"
        mtf_bonus = (
            config.GAINER_RADAR_MTF_PRIORITY_MAX_BONUS
            if bullish_count >= 3
            else config.GAINER_RADAR_MTF_PRIORITY_MAX_BONUS / 2
            if bullish_count >= 2
            else 0.0
        )
        row["mtf_priority_bonus"] = round(mtf_bonus, 1)
        row["priority_score"] = round(row["score"] * 0.70 + weighted_score * 0.30 + mtf_bonus, 1)
    rows.sort(key=lambda row: (row["priority_score"], row["score"]), reverse=True)
    radar_trades = []
    if execute and config.GAINER_RADAR_AUTO_TRADE:
        for candidate in [row for row in rows if row["eligible"]][:1]:
            symbol = candidate["symbol"]
            ticker = market.get_ticker(symbol)
            if ticker and symbol not in analyzer.positions:
                bars = market.get_ut_kline(symbol, "5m")
                closes = bars.get("closes", [])
                rsi = radar_analyzer.calculate_rsi(closes, 14) if closes else None
                macd, macd_signal, hist = (
                    radar_analyzer.calculate_macd(closes, 12, 26, 9) if closes else (None, None, None)
                )
                if (
                    macd is not None
                    and hist is not None
                    and macd > macd_signal
                    and hist > 0
                    and rsi is not None
                    and rsi < 70
                ):
                    eligible, _ = await analyzer.entry_liquidity_preflight(symbol, "GAINER_RADAR")
                    if not eligible:
                        continue
                    signal = await analyzer.open_position(symbol, ticker["last_price"], "LONG", "GAINER_RADAR")
                    if signal and signal.get("action") == "BUY_SIGNAL":
                        radar_trades.append(signal)
                        await ws_manager.broadcast({"type": "signal", "data": signal})
    _radar_snapshot.clear()
    _radar_snapshot.update(
        {
            "generated_at": time.time(),
            "items": {str(row.get("symbol", "")).upper(): dict(row) for row in rows},
        }
    )
    return {
        "items": rows[:20],
        "auto_added": auto_added,
        "symbols": config.SYMBOLS,
        "paper_trades": radar_trades,
        "auto_trade": False,
        "generated_at": time.time(),
        "model": "public_data_continuation_2pct_mtf_priority",
        "mtf_timeframes": mtf_timeframes,
        "mtf_policy": "M1/M5/M15/H1/H4 weighted score plus bullish-count soft bonus; ranking only, never a BUY blocker; unknown data is not treated as bullish",
    }


@app.get("/api/market/top-gainers")
async def top_gainers_status(refresh: bool = False):
    """Return/optionally refresh the hourly Binance TR top-gainer activation set."""
    if refresh:
        try:
            return await refresh_top_gainer_symbols()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Binance TR top-gainer verisi alınamadı: {exc}")
    persisted = await database.get_llm_setting("runtime_config", "{}")
    try:
        runtime = json.loads(persisted or "{}")
    except json.JSONDecodeError:
        runtime = {}
    return {
        "ok": True,
        "enabled": config.TOP_GAINERS_AUTO_ACTIVATE,
        "limit": config.TOP_GAINERS_LIMIT,
        "refresh_seconds": config.TOP_GAINERS_REFRESH_SEC,
        "refresh_minutes": config.TOP_GAINERS_REFRESH_SEC // 60,
        "symbols": config.SYMBOLS,
        "refreshed_at": runtime.get("top_gainers_refreshed_at"),
        "source": "binance_tr_public_price",
    }


@app.get("/api/symbol-activity")
async def symbol_activity_status():
    raw = await database.get_llm_setting("symbol_activity_status", "{}")
    try:
        statuses = json.loads(raw or "{}")
    except json.JSONDecodeError:
        statuses = {}
    return {
        "ok": True,
        "statuses": statuses,
        "active_count": sum(1 for item in statuses.values() if item.get("status") == "ACTIVE"),
        "passive_count": sum(1 for item in statuses.values() if item.get("status") == "PASSIVE"),
        "warming_count": sum(1 for item in statuses.values() if item.get("status") == "WARMING"),
        "refresh_seconds": config.SYMBOL_ACTIVITY_REFRESH_SEC,
        "thresholds": {
            "min_quote_volume_try": config.SYMBOL_ACTIVITY_MIN_QUOTE_VOLUME_TRY,
            "min_range_15m_pct": config.SYMBOL_ACTIVITY_MIN_RANGE_15M_PCT,
            "min_atr_pct": config.SYMBOL_ACTIVITY_MIN_ATR_PCT * 100,
            "min_volume_ratio": config.SYMBOL_ACTIVITY_MIN_VOLUME_RATIO,
            "volume_only": config.SYMBOL_ACTIVITY_VOLUME_ONLY,
        },
    }


@app.post("/api/symbol-activity/refresh")
async def refresh_symbol_activity_manual(request: Request):
    """User-triggered public-data activity refresh; paper positions only."""
    # P1-4 (2026-10-07): manuel yenileme durum değiştirir (sembol evreni
    # aktivasyon durumu) ve herkese WS yayını tetikler; normal kullanıcı
    # oturumu bunu tetikleyememeli → yönetici kapısı (mevcut desen).
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    try:
        result = await refresh_symbol_activity()
        await ws_manager.broadcast({"type": "symbol_activity", "data": result})
        return result
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Aktivasyon kontrolü başarısız: {exc}")


@app.post("/api/radar/execute")
async def execute_gainers_radar(request: Request):
    # P1-4 (2026-10-07): GERÇEK paper pozisyon açabilir (execute=True radar
    # girişi) — bu mutasyon yüzeyi yöneticiye kapatılır (mevcut desen).
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    return await gainers_radar(execute=True)


def _session_username(request) -> str | None:
    """Aktif oturumdaki kullanıcı adı (kayıt için); None ise kayıt atlanır."""
    return _session_identity(request)[0]


@app.put("/api/config")
async def update_config(payload: dict, request: Request):
    """Persist runtime settings while always preserving the JSON API contract."""
    _require_admin(request)
    try:
        return await _apply_config_update(payload, request)
    except (TypeError, ValueError) as exc:
        return JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": "invalid_configuration"},
        )
    except RuntimeError as exc:
        # Symbol validation and persistence can depend on temporarily unavailable
        # services. Return a JSON response so clients never try to parse a plain
        # Starlette "Internal Server Error" page as JSON.
        print(f"[Config] ayarlar kaydedilemedi: {exc}", flush=True)
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Ayarlar şu anda kaydedilemedi; lütfen tekrar deneyin.",
                "code": "settings_service_unavailable",
            },
        )
    except Exception as exc:
        # Do not expose database/provider internals, but keep the frontend API
        # response parseable and log the cause for server-side diagnosis.
        print(f"[Config] beklenmeyen ayar kaydetme hatası: {exc}", flush=True)
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Ayarlar kaydedilirken beklenmeyen bir hata oluştu.",
                "code": "settings_save_failed",
            },
        )


async def _apply_config_update(payload: dict, request: Request = None):
    payload = dict(payload or {})
    previous_symbols = set(config.SYMBOLS)
    for key, attr in CONFIG_FIELDS.items():
        if key in payload:
            val = payload[key]
            if key == "symbol_order_pct":
                if not isinstance(val, dict):
                    raise ValueError(f"{key} nesne olmalıdır")
                cleaned = {}
                for symbol, raw in val.items():
                    name = str(symbol).replace("_", "").upper()
                    number = float(raw)
                    if not 0 < number <= 1:
                        raise ValueError(f"{name} işlem yüzdesi 0 ile 1 arasında olmalıdır")
                    cleaned[name] = number
                setattr(config, attr, cleaned)
                continue
            if key in BOOL_FIELDS:
                if key in DISABLED_LIVE_STRATEGY_FIELDS:
                    # Gainer Radar and LLM_PAPER are the only live entry sources.
                    setattr(config, attr, False)
                    continue
                if isinstance(val, str):
                    val = val.strip().lower() in {"1", "true", "yes", "on"}
                setattr(config, attr, bool(val))
            elif key in INT_FIELDS:
                number = int(val)
                if key == "top_gainers_limit" and not 1 <= number <= 50:
                    raise ValueError("top_gainers_limit 1 ile 50 arasında olmalıdır")
                if key == "top_gainers_refresh_sec" and not 60 <= number <= 3600:
                    raise ValueError("top_gainers_refresh_sec 60 ile 3600 saniye arasında olmalıdır")
                if key == "max_open_positions" and not 0 <= number <= 500:
                    raise ValueError("max_open_positions 0 (sınırsız) ile 500 arasında olmalıdır")
                if key == "gainer_radar_min_score" and not 0 <= number <= 100:
                    raise ValueError("gainer_radar_min_score 0 ile 100 arasında olmalıdır")
                if key == "symbol_activity_m1_flat_5m_max_count" and not 1 <= number <= 5:
                    raise ValueError("5 dk düz M1 mum eşiği 1 ile 5 arasında olmalıdır")
                if key == "symbol_activity_m1_flat_30m_max_count" and not 1 <= number <= 30:
                    raise ValueError("30 dk düz M1 mum eşiği 1 ile 30 arasında olmalıdır")
                setattr(config, attr, number)
            elif key in STR_FIELDS:
                setattr(config, attr, str(ma_buy_notify.normalize_setting(key, val)))
            else:
                number = float(ma_buy_notify.normalize_setting(key, val))
                if (
                    key
                    in {
                        "min_notional",
                        "default_order_usdt",
                        "min_24h_quote_volume_try",
                        "high_liquidity_bypass_volume_try",
                        "min_volume_ratio",
                        "min_orderbook_depth_multiplier",
                    }
                    and number <= 0
                ):
                    raise ValueError(f"{key} pozitif olmalıdır")
                if key == "order_pct" and not 0 < number <= 1:
                    raise ValueError("order_pct 0 ile 1 arasında olmalıdır")
                if key == "symbol_activity_m1_flat_max_range_pct" and not 0 <= number <= 5:
                    raise ValueError("M1 düz mum maksimum aralığı yüzde 0 ile 5 arasında olmalıdır")
                setattr(config, attr, number)
    if "symbols" in payload:
        symbols = sorted({str(s).replace("_", "").upper() for s in payload["symbols"] if str(s).strip()})
        allowed = set(await trading_symbols("TRY"))
        invalid = sorted(set(symbols) - allowed)
        # The settings page submits its whole draft.  A symbol may turn BREAK
        # between page load and save; do not let that stale item block valid
        # selections such as HEMITRY.  It must nevertheless be removed from
        # the scan universe, never retained as an untradeable hidden symbol.
        if invalid:
            symbols = [symbol for symbol in symbols if symbol in allowed]
        if not symbols:
            if invalid:
                raise ValueError(f"Binance TR'de işlemde olan TRY sembolü kalmadı: {', '.join(invalid)}")
            raise ValueError("En az bir aktif sembol seçilmelidir")
        payload["symbols"] = symbols
        # DENETİM 3.4 #41: `config.SYMBOLS = symbols` + `market.symbols = ...`
        # çift ataması yerine TEK kapı. İki kaynağın ayrışması, evrenin
        # yeniden başlatmada geri sarmasına yol açıyordu.
        apply_symbol_universe(symbols, source="config_update")
        # Per-symbol overrides for delisted/BREAK pairs cannot affect a
        # future scan or a later save.
        config.SYMBOL_ORDER_PCT = {
            symbol: value for symbol, value in config.SYMBOL_ORDER_PCT.items() if symbol in symbols
        }
        for symbol in sorted(set(symbols) - previous_symbols):
            _start_background(backfill_symbol_history, f"history-backfill-{symbol}", single_pass=True)
    # Only a symbol/timeframe change requires a full WS reconnect + REST
    # re-warm; an unrelated toggle (e.g. a bool) must not halt trading with
    # hundreds of blocking fetches and a stale-ticker gap.
    universe_changed = bool(market.reconnect_requested) or (
        "symbols" in payload
        and {str(s).lower() for s in payload["symbols"]} != {str(s).lower() for s in previous_symbols}
    )
    market.timeframes = list(config.PRIORITY_TIMEFRAMES)
    if universe_changed:
        # Apply symbol/timeframe changes immediately. Settings are runtime-only,
        # but the running websocket/cache must not continue using the old universe.
        market.reconnect_requested = True
        await market.ensure_history(
            config.PRIORITY_TIMEFRAMES,
            min_candles=55,
            candle_limit=120,
        )
    else:
        await market.repair_history_gaps()
    existing = await database.get_llm_setting("runtime_config", "{}")
    try:
        persisted = json.loads(existing or "{}")
    except json.JSONDecodeError:
        persisted = {}
    # G-07: `payload` hiç birleştirilmiyordu; kayıt okunup değiştirilmeden geri
    # yazıldığı için kullanıcı ayarları restart'ta sessizce kayboluyordu
    # (startup DB'den geri yüklüyor -> satır 795). Kalıcılığa alma, uygulanmış
    # canlı `config` değerlerinden okunur: anahtarlar CONFIG_FIELDS anahtarlarıyla
    # aynı olmalıdır, çünkü geri yükleme bu anahtarlarla okuyor.
    # Kasten yalnızca payload'da gelen anahtarlar yazılır: tüm config'i yazmak,
    # G-09'da GET isteğinin 60 sn'de bir mutasyona uğrattığı SYMBOLS'u da
    # kalıcı hale getirirdi.
    for key, attr in CONFIG_FIELDS.items():
        if key in payload:
            persisted[key] = getattr(config, attr, None)
    if "symbols" in payload:
        persisted["symbols"] = list(config.SYMBOLS)
    await database.set_llm_setting("runtime_config", json.dumps(persisted, ensure_ascii=False))
    if config.TOP_GAINERS_AUTO_ACTIVATE and any(
        key in payload for key in ("top_gainers_auto_activate", "top_gainers_limit", "top_gainers_refresh_sec")
    ):
        _start_background(refresh_top_gainer_symbols, "top-gainers-config-refresh", single_pass=True)
    updated = await get_config()
    if "symbols" in payload and invalid:
        updated["removed_invalid_symbols"] = invalid
    actor, actor_role = _session_identity(request)
    await log_user_action(
        actor,
        actor_role,
        "config",
        "CONFIG_UPDATE",
        target=actor,
        details={
            "changed_keys": sorted(k for k in payload if k in CONFIG_FIELDS or k == "symbols"),
            "universe_changed": universe_changed,
        },
        request=request,
    )
    return updated


@app.post("/api/portfolio/reconcile")
async def reconcile_portfolio(payload: dict = None, request: Request = None):
    _require_admin(request)
    if not (payload or {}).get("confirm", False):
        return {"status": "preview", **await database.preview_portfolio_reconcile()}
    result = await database.reconcile_portfolio()
    # The reconciliation mutates the persistent position set. Keep the
    # long-running analyzer in sync immediately; otherwise its next portfolio
    # broadcast can resurrect positions that were just removed from the DB.
    for item in result.get("removed_overallocated_positions", []):
        analyzer.positions.pop(str(item.get("symbol", "")).upper(), None)
    await ws_manager.broadcast({"type": "portfolio_reconciled", "data": result})
    return {"status": "ok", **result}


@app.post("/api/auto-paper/reset")
async def reset_auto_paper_trading(payload: dict = None, request: Request = None):
    """Portföyü 10.000 TL'ye sıfırla, bir reset_at zaman damgası koy.

    Eski işlem kayıtları SİLİNMEZ — yalnızca reset_at anından sonraki
    işlemler rapor/hesaplamalara katılır.
    Yalnız admin kullanıcısı.
    """
    _require_admin(request)
    from app.main import _session_username

    if not (payload or {}).get("confirm", False):
        return {
            "status": "preview",
            "message": "10.000 TL bakiye ile sıfırlama; eski kayıtlar korunur ama raporlara katılmaz.",
        }
    result = await database.reset_trading_data()
    analyzer.positions.clear()
    # In-memory auto_paper sayaçlarını da sıfırla (restart beklemeden güncel görünüm)
    try:
        from app.routers.auto_paper import reset_state

        reset_state()
    except Exception:
        pass
    _actor, _actor_role = _session_identity(request)
    await log_user_action(
        _actor,
        _actor_role,
        "auto_paper",
        "AUTO_PAPER_RESET",
        details={"reset_at": result.get("reset_at")},
        request=request,
    )
    return {"status": "ok", "reset_at": result.get("reset_at"), "wallet": result.get("wallet")}


@app.get("/api/trade-repair/status")
async def trade_repair_status():
    return dict(_trade_repair)


@app.post("/api/trade-repair/preview")
async def trade_repair_preview():
    if _trade_repair["status"] == "running":
        return {"ok": False, **_trade_repair}
    _trade_repair.update(
        {
            "status": "preview",
            "phase": "audit",
            "progress": 10,
            "message": "Geçmiş işlem bağlantıları denetleniyor",
            "logs": [],
            "result": None,
        }
    )
    _repair_log("info", "Salt-okunur onarım önizlemesi başlatıldı")
    preview = await database.preview_trade_repair()
    _trade_repair.update({"progress": 100, "message": "Önizleme tamamlandı", "preview": preview})
    _repair_log("info", f"Önizleme tamamlandı: {preview['actions']['assign_trade_ids']} bağlantı adayı")
    return {"ok": True, **_trade_repair}


@app.post("/api/trade-repair/apply")
async def trade_repair_apply(payload: dict = None, request: Request = None):
    _require_admin(request)
    body = payload or {}
    if body.get("confirm") is not True:
        raise HTTPException(status_code=400, detail="Onarım için confirm=true gerekli")
    preview = await database.preview_trade_repair()
    _trade_repair.update(
        {
            "status": "running",
            "phase": "apply",
            "progress": 15,
            "message": "Onaylı deterministik onarım uygulanıyor",
            "preview": preview,
            "result": None,
            "logs": [],
        }
    )
    _repair_log("warning", "Kullanıcı onayı alındı; yalnızca silme yapmayan onarım çalışıyor")
    try:
        result = await database.apply_trade_repair()
        _trade_repair.update(
            {
                "status": "complete",
                "phase": "complete",
                "progress": 100,
                "message": "Onarım tamamlandı",
                "result": result,
            }
        )
        _repair_log(
            "info",
            f"Güncellenen trade: {result['updated_trades']}, pozisyon: {result['updated_positions']}, karar logu: {result['enriched_close_logs']}",
        )
        await ws_manager.broadcast({"type": "trade_repair_completed", "data": result})
        return {"ok": True, **_trade_repair}
    except Exception as exc:
        _trade_repair.update({"status": "error", "phase": "error", "message": str(exc)})
        _repair_log("error", str(exc))
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/trade-repair/legacy-cleanup")
async def legacy_trade_cleanup_preview():
    return {"records": await database.preview_legacy_trade_cleanup(), "requires_confirmation": True}


@app.post("/api/trade-repair/legacy-cleanup")
async def legacy_trade_cleanup_apply(payload: dict = None, request: Request = None):
    _require_admin(request)
    body = payload or {}
    ids = body.get("trade_ids") or []
    if body.get("confirm") is not True:
        raise HTTPException(status_code=400, detail="Silme işlemi için confirm=true gerekli")
    try:
        _trade_repair.update(
            {
                "status": "running",
                "phase": "legacy_cleanup",
                "progress": 20,
                "message": "Onaylı legacy kayıt temizliği çalışıyor",
                "result": None,
            }
        )
        _repair_log("warning", f"Onaylı legacy temizlik başlatıldı: {', '.join(map(str, ids))}")
        result = await database.purge_legacy_trade_records(ids)
        _trade_repair.update(
            {
                "status": "complete",
                "phase": "complete",
                "progress": 100,
                "message": "Legacy kayıt temizliği tamamlandı",
                "result": result,
            }
        )
        _repair_log("info", f"Legacy kayıt temizlendi: {result['deleted_count']}")
        await ws_manager.broadcast({"type": "trade_repair_completed", "data": result})
        return {"ok": True, **result, "monitor": dict(_trade_repair)}
    except Exception as exc:
        _trade_repair.update({"status": "error", "phase": "error", "progress": 100, "message": str(exc)})
        _repair_log("error", str(exc))
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/chart/_clear-indicators")
async def clear_all_chart_indicators():
    """Tüm sembollerin kayıtlı indikatör yerleşimlerini temizler (server-side toplu temizlik).

    Amaç: kullanıcı ayarlardaki butonla tek seferde TÜM sembollerin eski indikatör
    yerleşimlerini atar; varsayılan SlingShot (frontend fallback) kalır. Yıkıcı,
    onay ister.
    """
    cleared = await database.clear_all_chart_indicators()
    return {"ok": True, "cleared_symbols": cleared, "message": "Tüm indikatör yerleşimleri temizlendi"}


@app.get("/api/chart/{symbol}")
async def get_chart_settings(symbol: str):
    data = await database.get_chart_settings(symbol)
    if data is None:
        return {"symbol": symbol, "settings": None}
    return {"symbol": symbol, "settings": data}


@app.put("/api/chart/{symbol}")
async def save_chart_settings(symbol: str, payload: dict):
    await database.save_chart_settings(symbol, payload)
    return {"symbol": symbol, "saved": True}


@app.patch("/api/chart/{symbol}/display")
async def patch_chart_display(symbol: str, payload: dict):
    """Görünüm tercihlerini merge ederek kaydeder (tam değiştirme DEĞİL).

    Grafik sayfasındaki toggle'lar anlık DB'ye yazılır; localStorage'a
    bağımlılık kaldırıldı (2026-09-04). Yalnız gönderilen display alanları
    güncellenir; indikatör/interval/paneHeights dokunulmaz.
    """
    existing = await database.get_chart_settings(symbol) or {}
    display = dict(existing.get("display") or {})
    incoming = payload.get("display") or {}
    if not isinstance(incoming, dict) or not incoming:
        raise HTTPException(400, "display alanı gerekli")
    for k, v in incoming.items():
        display[str(k)] = v
    existing["display"] = display
    await database.save_chart_settings(symbol, existing)
    return {"symbol": symbol, "saved": True, "display": display}


@app.get("/api/positions")
async def get_positions():
    positions = []
    for sym, pos in analyzer.positions.items():
        try:
            current = float((market.get_ticker(sym) or {}).get("last_price") or pos["entry_price"] or 0)
            entry = float(pos["entry_price"] or 0)
            qty = float(pos["quantity"] or 0)
            gross_pnl_try = (current - entry) * qty
            entry_commission = entry * qty * config.COMMISSION_PCT
            pnl_try = gross_pnl_try - entry_commission
            pnl_pct = (pnl_try / (entry * qty) * 100) if (entry and qty) else 0.0
            ectx = pos.get("entry_context")
            ectx = ectx if isinstance(ectx, dict) else {}
            positions.append(
                {
                    "symbol": sym,
                    "side": pos.get("side", "LONG"),
                    "strategy": pos.get("strategy", "UT"),
                    "entry": entry,
                    "current": current,
                    "pnl_pct": round(pnl_pct, 4),
                    "pnl_try": round(pnl_try, 4),
                    "quantity": qty,
                    "entry_time": pos.get("entry_time"),
                    "stop": pos.get("stop_price"),
                    "take_profit": pos.get("take_profit"),
                    "entry_context": ectx,
                    "llm_managed": pos.get("strategy") == "LLM_PAPER",
                    "llm_stop_price": pos.get("llm_stop_price"),
                    "llm_take_profit_price": pos.get("llm_take_profit_price"),
                    "llm_max_hold_sec": pos.get("llm_max_hold_sec"),
                    "plan_revision": ectx.get("plan_revision", 0),
                    "last_plan_reason": ectx.get("last_plan_reason"),
                    "last_plan_updated_at": ectx.get("plan_updated_at"),
                }
            )
        except Exception as exc:
            # Tek bir bozuk pozisyonun tüm listeyi 500'le düşürmesini engelle;
            # o pozisyonu boş/uzak değerlerle ekle ki panel en azından sembolü görsün.
            logger.warning("/api/positions: %s için serileştirme hatası (%s): %s", sym, type(exc).__name__, exc)
            positions.append(
                {
                    "symbol": sym,
                    "side": pos.get("side", "LONG"),
                    "strategy": pos.get("strategy", "UT"),
                    "entry": pos.get("entry_price"),
                    "current": pos.get("entry_price"),
                    "pnl_pct": 0.0,
                    "pnl_try": 0.0,
                    "quantity": pos.get("quantity"),
                    "entry_time": pos.get("entry_time"),
                    "stop": pos.get("stop_price"),
                    "take_profit": pos.get("take_profit"),
                    "entry_context": {},
                    "llm_managed": False,
                    "llm_stop_price": None,
                    "llm_take_profit_price": None,
                    "llm_max_hold_sec": None,
                    "plan_revision": 0,
                    "last_plan_reason": None,
                    "last_plan_updated_at": None,
                    "error": str(exc),
                }
            )
    positions.sort(key=lambda item: float(item.get("entry_time") or 0), reverse=True)
    # Otonom paper pozisyonlarını da ekle
    auto_paper_error = None
    try:
        # P0-3 (2026-10-07): /api/positions AÇIK pozisyonları birleştirir —
        # rapor görünüm sınırına takılan pozisyon panelde görünmezdi.
        auto_trades = await database.list_auto_paper_trades(status="open", apply_reports_baseline=False)
        for t in auto_trades:
            sym = str(t.get("symbol") or "").upper()
            entry = float(t.get("entry_price") or 0)
            qty = float(t.get("quantity") or 0)
            ticker = market.get_ticker(sym)
            current = float(ticker.get("last_price") or entry) if ticker else entry
            gross = (current - entry) * qty
            # BİLİNEN SORUN (Parti 3, replay gerektirir): yalnızca GİRİŞ komisyonu
            # düşülüyor, çıkış bacağı yok. Aynı kök hata analyzer.py:412-421'de de var.
            # Burası paylaşılan para matematiği -> "hata düzeltmesi" diye sessizce
            # değiştirilmemeli, ayrı replay-validated değişiklik olarak ele alınacak.
            entry_c = entry * qty * config.COMMISSION_PCT
            pnl_try = gross - entry_c
            pnl_pct = (pnl_try / (entry * qty) * 100) if (entry and qty) else 0.0
            positions.append(
                {
                    "symbol": sym,
                    "side": "LONG",
                    "strategy": "AUTO_PAPER",
                    "entry": entry,
                    "current": current,
                    "pnl_pct": round(pnl_pct, 4),
                    "pnl_try": round(pnl_try, 4),
                    "quantity": qty,
                    "entry_time": t.get("entry_time"),
                    "stop": t.get("stop_loss"),
                    "take_profit": t.get("take_profit"),
                    "breakeven_activated": bool(t.get("breakeven_activated")),
                    "auto_paper_id": t.get("id"),
                    "notification_score": t.get("notification_score"),
                    "notification_target_pct": t.get("notification_target_pct"),
                }
            )
    except Exception as exc:
        # G-08: hata yutulup HTTP 200 dönüyordu; UI "hiç pozisyon yok" ile
        # "pozisyonlar okunamadı"yı ayırt edemiyordu. Hatayı logla ve alanda döndür.
        logger.warning("/api/positions: AUTO_PAPER pozisyonları okunamadı: %s", exc)
        auto_paper_error = str(exc)
    positions.sort(key=lambda item: float(item.get("entry_time") or 0), reverse=True)
    # Canlı sunucuda pozisyon alanlarından biri NaN/±Infinity olduğunda
    # json.dumps "Out of range float values are not JSON compliant" ile TÜM
    # yanıtı 500'e düşürüyordu ve açık pozisyon paneli boşalıyordu. NaN/Inf
    # değerler None'a çevrilir; tek pozisyon listeyi bloklamamalı.
    positions = _json_safe_positions(positions)
    return {"positions": positions, "auto_paper_error": auto_paper_error}


def _snapshot_with_profiles(sym, price, klines, flow, ticker_24h, tf):
    """`calculate_snapshot` + davranış/geçiş profilleri — saf CPU, THREAD'de koşar.

    Ölçüm (2026-09-17): tek `calculate_snapshot` ~21.7 ms senkron CPU. Async
    handler gövdesinde çağrıldığında event loop'u bloklar; `symbol_llm_context`
    (llm_chat) bunu 7 timeframe için `gather`'lar → toplam ~153 ms KİLİTLENME
    (gather senkron gövdeyi paralelleştiremez, sırayla koşar). `to_thread` ile
    hem loop serbest kalır hem 7 çağrı gerçekten paralel olur.
    """
    snapshot = calculate_snapshot(sym, price, klines, flow, ticker_24h, config.DEFAULT_ORDER_USDT, tf)
    try:
        snapshot["symbol_behavior"] = symbol_behavior_profile(snapshot, (klines or {}).get(tf, {}))
        snapshot["regime_transition"] = regime_transition_signal(snapshot)
    except Exception:
        pass
    return snapshot


@app.get("/api/symbol-analysis/{symbol}")
async def symbol_analysis(symbol: str, timeframe: str = ""):
    sym = symbol.upper()
    tf = str(timeframe or "5m")  # parametre timeframe, kodda requested_timeframe değil — düzeltildi (2026-09-06)
    ticker = market.get_ticker(sym)
    primary_history = market.klines.get(tf, {}).get(sym, {})
    history_ready = len(primary_history.get("closes", [])) >= 55
    analysis_klines = {
        tf: primary_history,
        "1d": market.klines.get("1d", {}).get(sym, {}),
    }
    if not ticker or not history_ready:
        try:
            available = set(await trading_symbols("TRY"))
            if sym not in available:
                return {
                    "symbol": sym,
                    "analysis_build": "rest-fallback-v4",
                    "data_ready": False,
                    "error": "Sembol Binance TR'de işlem görmüyor",
                }
            rows = await fetch_klines(sym, tf, limit=300)
            if rows and len(rows) >= 55:
                # B-02: REST klines yanıtının SON satırı HÂLÂ OLUŞMAKTA olan
                # (açık) mumdur. Eskiden tüm satırlar "kapalı" gibi yazılıyor,
                # ayrıca `timestamps` / `last_closed_at_ms` hiç yazılmıyordu:
                #   * closes[-1] = kısmi barın kapanışı → yanlış hacim/look-ahead
                #   * last_closed_at_ms yok → kline_freshness age=inf → sembol
                #     KALICI olarak fail-closed kalıyordu
                # Kanonik `_closed_history` açık barı atar, `timestamps` ve
                # `last_closed_at_ms` alanlarını yazar (aynı semantik:
                # routers/runtime.py:920).
                hydrated = market._closed_history(rows, tf, int(time.time() * 1000))
                market.klines[tf][sym] = hydrated
                analysis_klines = {
                    tf: hydrated,
                    "1d": market.klines.get("1d", {}).get(sym, {}),
                }
                last_price = float(hydrated["closes"][-1]) if hydrated["closes"] else float(rows[-1][4])
                ticker = {
                    "symbol": sym,
                    "last_price": last_price,
                    "timestamp": int(time.time() * 1000),
                    "source": "symbol_analysis_rest_kline",
                    "candle_timeframe": tf,
                    "candle_close_time_ms": hydrated.get("last_closed_at_ms") if hydrated["closes"] else None,
                    "candle_is_closed": bool(hydrated["closes"]),
                }
                market.tickers[sym] = ticker
            else:
                count = len(rows) if rows else 0
                return {
                    "symbol": sym,
                    "analysis_build": "rest-fallback-v4",
                    "timeframes": {tf: {"candles": count, "required": 55}},
                    "data_ready": False,
                    "error": "Teknik analiz için yeterli mum verisi alınamadı",
                }
        except Exception as exc:
            # G-12: hata yolu HTTP 200 + `str(exc)` (iç yol/DB mesajı) sızdırıyordu.
            # Artık 502 + sabit error_code döner; detay yalnız sunucu logunda kalır.
            logger.error(
                "/api/symbol-analysis/%s: sembol verisi alınamadı: %s:%s", sym, type(exc).__name__, exc, exc_info=True
            )
            return JSONResponse(
                status_code=502,
                content={
                    "ok": False,
                    "error_code": "symbol_data_unavailable",
                    "symbol": sym,
                    "analysis_build": "rest-fallback-v4",
                    "data_ready": False,
                },
            )
    if not ticker:
        # İş kuralı durumu (hata değil): veri yok. Sabit mesaj, iç detay yok.
        return {
            "symbol": sym,
            "analysis_build": "rest-fallback-v4",
            "data_ready": False,
            "ok": False,
            "error_code": "symbol_not_found",
            "error": "Sembol verisi bulunamadı",
        }
    flow = market.get_orderflow(sym)
    if not flow.get("spread_pct") or not (flow.get("bid_qty") or flow.get("ask_qty")):
        try:
            book = await orderbook(sym, 5)
            bids, asks = book.get("bids", []), book.get("asks", [])
            if bids and asks:
                bid_qty = sum(float(row[1]) for row in bids[:5])
                ask_qty = sum(float(row[1]) for row in asks[:5])
                bid, ask = float(bids[0][0]), float(asks[0][0])
                flow.update(
                    {
                        "bid_price": bid,
                        "ask_price": ask,
                        "bid_qty": bid_qty,
                        "ask_qty": ask_qty,
                        "spread_pct": ((ask - bid) / bid * 100) if bid else None,
                        "source": "binance_tr_public_rest",
                        "updated_at": time.time(),
                    }
                )
                market.orderflow[sym] = flow
        except Exception as exc:
            # G-12: iç hata metni sızdırılmaz; sabit işaret + sunucu logu.
            logger.warning("/api/symbol-analysis/%s: orderbook alınamadı: %s", sym, exc)
            flow["rest_error"] = "orderbook_unavailable"
    # CPU thread'e alınır (event loop bloklanmasın) — gerekçe: `_snapshot_with_profiles`.
    snapshot = await asyncio.to_thread(
        _snapshot_with_profiles, sym, ticker["last_price"], analysis_klines, flow, market.ticker_24h.get(sym, 0), tf
    )
    snapshot["analysis_build"] = "rest-fallback-v4"
    return snapshot


@app.get("/api/llm/config")
async def llm_config():
    data = await llm_analysis.list_config()
    paper_enabled = (await database.get_llm_setting("llm_paper_trade_enabled", "0")) == "1"
    auto_enabled = (await database.get_llm_setting("llm_auto_paper_enabled", "0")) == "1"
    return {
        **data,
        "encryption_configured": bool(os.getenv("LLM_ENCRYPTION_KEY", "").strip()),
        "paper_trade_enabled": paper_enabled,
        "auto_paper_enabled": auto_enabled,
        "auto_paper_interval_minutes": 15,
    }


# TTS (Edge TTS) kalıcılık sözleşmesi (denetim #50 / görev 1)
# ---------------------------------------------------------------
# SORUN: Frontend `PUT /api/llm/chat-settings` gövdesine `tts_rate`/`tts_pitch`
# gönderiyor ve kullanıcı "KAYDEDİLDİ" yeşil onayı görüyordu; backend ise
# yalnız `active_tools`/`active_skills` saklıyordu. Alanlar gövdeden sessizce
# düşüyor, bir sonraki açılışta `GET` dönmediği için frontend ayarı 0'a
# (varsayılan) çekiyordu — kullanıcı verisi kaybı.
#
# SÖZLEŞME (frontend `app/lib/ttsSettings.ts` ile birebir):
#   * GET yanıtı gövdesi HER ZAMAN `tts_rate`/`tts_pitch` anahtarlarını taşır.
#     Anahtar yoksa frontend `supported:false` sayıp uyarı şeridini gösterir.
#   * Aralıklar: rate -30..50, pitch -20..20 (Edge TTS gerçek sınırları;
#     `/api/tts/edge` geniş kelepçeyi (-50..100 / -50..50) kabul eder ama
#     panel bu dar bandı kullanıyor).
#   * Bozuk/None/missing girdi → 0'a DÜŞÜRÜLMEZ, mevcut değer korunur.
#     Kısmi güncelleme (yalnız `active_tools`) alanları bozmamalıdır.
TTS_RATE_MIN, TTS_RATE_MAX = -30, 50
TTS_PITCH_MIN, TTS_PITCH_MAX = -20, 20
#: Saklanmamışsa kullanılan nötr değerler (GET her zaman sayı döner).
TTS_RATE_DEFAULT, TTS_PITCH_DEFAULT = 0, 0


def _coerce_tts_int(value, *, lo: int, hi: int, current: int) -> int:
    """TTS alanını doğrular: sayıya çevir, aralığa kelepçele.

    Bozuk girdi (`None`, `"abc"`, `NaN`, `inf`, boş string) veya alanın
    HİÇ gönderilmemesi durumunda `current` (mevcut kayıtlı değer) korunur —
    kısmi güncelleme kullanıcının ayarını sessizce sıfırlamaz.
    """
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return current
    try:
        number = int(value)
    except (TypeError, ValueError):
        return current
    return max(lo, min(hi, number))


def _read_tts_settings(stored: dict) -> tuple[int, int]:
    """Kayıtlı sözlükten doğrulanmış `(rate, pitch)` çifti döndürür."""
    rate = _coerce_tts_int(stored.get("tts_rate"), lo=TTS_RATE_MIN, hi=TTS_RATE_MAX, current=TTS_RATE_DEFAULT)
    pitch = _coerce_tts_int(stored.get("tts_pitch"), lo=TTS_PITCH_MIN, hi=TTS_PITCH_MAX, current=TTS_PITCH_DEFAULT)
    return rate, pitch


@app.get("/api/llm/chat-settings")
async def get_llm_chat_settings():
    raw = await database.get_llm_setting("chat_settings", "{}")
    try:
        stored = json.loads(raw or "{}")
    except json.JSONDecodeError:
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    # TTS anahtarları HER ZAMAN döner (frontend desteği bu imzadan anlıyor).
    rate, pitch = _read_tts_settings(stored)
    return {**stored, "tts_rate": rate, "tts_pitch": pitch}


@app.put("/api/llm/chat-settings")
async def save_llm_chat_settings(payload: dict):
    # Mevcut kayıttan TAAHHÜT: eksik/bozuk alanlar mevcut değeri korur.
    try:
        stored = json.loads(await database.get_llm_setting("chat_settings", "{}") or "{}")
    except (json.JSONDecodeError, TypeError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    current_rate, current_pitch = _read_tts_settings(stored)
    rate = _coerce_tts_int(payload.get("tts_rate"), lo=TTS_RATE_MIN, hi=TTS_RATE_MAX, current=current_rate)
    pitch = _coerce_tts_int(payload.get("tts_pitch"), lo=TTS_PITCH_MIN, hi=TTS_PITCH_MAX, current=current_pitch)
    settings = {
        "active_tools": [str(value) for value in (payload.get("active_tools") or [])],
        "active_skills": [str(value) for value in (payload.get("active_skills") or [])],
        "tts_rate": rate,
        "tts_pitch": pitch,
    }
    await database.set_llm_setting("chat_settings", json.dumps(settings, ensure_ascii=False))
    return {"ok": True, **settings}


@app.get("/api/llm/chat/last-response")
async def get_chat_last_response(session_id: str = "default"):
    """Kullanıcı chat sayfasına döndüğünde bekleyen son yanıtı getirir (tek kullanımlık)."""
    try:
        raw = await database.get_llm_setting(f"chat_last_response:{session_id}", "")
        if raw:
            await database.set_llm_setting(f"chat_last_response:{session_id}", "")  # tüket
            return {"response": raw}
    except Exception:
        pass
    return {"response": None}


# ---------------------------------------------------------------------------
# Binance TR Admin Panel (salt okunur)
# ---------------------------------------------------------------------------

BINANCE_API_KEY_SETTING = "binance_api_key_encrypted"
BINANCE_SECRET_SETTING = "binance_api_secret_encrypted"
# Gerçek satış panel anahtarı (SSH'siz, UI'dan aç/kapa) — Erkan kararı (2026-09-18):
# env yoksa panel karar verir; env "1" ise her zaman açık, env "0"/diğer ise kapalı.
BINANCE_REAL_SELL_SETTING = "binance_real_sell_enabled"


async def _real_sell_state() -> tuple[bool, str]:
    """Gerçek satış durumu + kaynağı: ("env"|"panel").

    - ENABLE_REAL_BINANCE_SELL tanımlıysa ve "1" benzeriyse her zaman AÇIK.
    - Tanımlıysa ve diğerine eşitse (0/diğer) KAPALI (açık geçersiz kılma).
    - Hiç tanımlı değilse panel anahtarı (Ayarlar > Binance TR) karar verir.
    """
    env = os.getenv("ENABLE_REAL_BINANCE_SELL")
    if env is not None:
        return env.strip().lower() in {"1", "true", "yes", "on"}, "env"
    raw = await database.get_llm_setting(BINANCE_REAL_SELL_SETTING, "0")
    return raw.strip().lower() in {"1", "true", "yes", "on"}, "panel"


async def _real_sell_state_for(user_id: int, role: str | None = None) -> tuple[bool, str]:
    """Kullanıcı bazlı gerçek emir anahtarı (çok kullanıcılı, 2026-09-19).

    - env ENABLE_REAL_BINANCE_SELL tanımlıysa sunucu geneli ÜST KAPI olarak
      tüm kullanıcıları bağlar (mevcut davranış korunur).
    - Tanımlı değilse her kullanıcı user_binance_keys.real_sell_enabled
      bayrağıyla kendi emir gönderimini açar/kapatır.
    - 2026-10-20: satır yoksa ve kullanıcı admin ise eski genel panel anahtarı
      (`binance_real_sell_enabled`) geçerlidir — anahtarları eski genel ayarda duran
      yönetici `_decrypt_binance_creds` ile emir gönderebiliyor ama kapı hep kapalı
      kalıyordu ("Canlı işlemi aç" hiç tutmuyordu). Satır yoksa ve admin değilse kapalı.
    """
    env = os.getenv("ENABLE_REAL_BINANCE_SELL")
    if env is not None:
        return env.strip().lower() in {"1", "true", "yes", "on"}, "env"
    keys = await database.get_user_binance_keys(int(user_id))
    if keys is not None:
        return bool(keys.get("real_sell_enabled")), "panel"
    if role == "admin":
        return await _real_sell_state()
    return False, "panel"


# Canlı Hesap WS fiyat tick'leri — anahtar yapılandırma durumu 60 sn cache'lenir
# (4 saniyelik döngüde her turda DB sorgusu yapılmasın).
_binance_tick_config_cache: tuple[float, bool] = (0.0, False)

# Alım dialogu WS extra-watch (base varlık -> TTL monotonic): 120 sn'lik
# geçici semboller tick akışına katılır (POST /api/binance/watch).
_binance_extra_watch: dict[str, float] = {}


def _extra_watch_assets(now_mono: float) -> list[str]:
    expired = [k for k, v in _binance_extra_watch.items() if v <= now_mono]
    for k in expired:
        del _binance_extra_watch[k]
    return list(_binance_extra_watch.keys())


async def _binance_ticks_configured() -> bool:
    # Denetim 2.1 (2026-09-26): `global` bildirimi yoktu. Atama (satır aşağıda)
    # aynı isim için yerel kapsam yaratıyor ve yukarıdaki okuma da yerel ismi
    # okuduğu için her çağrıda UnboundLocalError fırlatıyordu; istisna
    # `binance_price_tick_loop` içindeki `except Exception` ile yutuluyor ve
    # döngü hiç ilerleyemediği için `binance_price` WS mesajı hiç yayınlanmıyordu.
    # Aynı dosyadaki runtime.py:1054 deseniyle birebir aynı.
    global _binance_tick_config_cache
    now_ts = time.time()
    if _binance_tick_config_cache[0] > now_ts:
        return _binance_tick_config_cache[1]
    try:
        # DENETİM (2026-10-07): önceden yalnız GLOBAL (admin) anahtarı
        # okunuyordu. `binance_price_tick_loop` bu bayrağa bağlı olduğu için,
        # hiç global anahtar kaydetmemiş kurulumlarda canlı fiyat WS yayını
        # tamamen susuyordu. Artık HERHANGİ bir kullanıcının anahtarı yeterli
        # (`user_binance_keys`) — bayrak "canlı tick altyapısı kullanılabilir mi"
        # sorusunun cevabıdır, "admin anahtarı var mı" değil.
        ok = bool(await database.get_llm_setting(BINANCE_API_KEY_SETTING, ""))
        if not ok:
            row = await database.get_user_binance_key_presence()
            ok = bool(row)
    except Exception:
        ok = False
    _binance_tick_config_cache = (now_ts + 60.0, ok)
    return ok


# 2026-10-18 (Binance TR canlı akış): WS bellek fiyatları. `market.mini_tickers`
# (`!miniTicker@arr`, tüm borsa) ve `market.tickers` (izlenen semboller) okunur; en
# yeni damgalı satır kazanır. Bayat (> _LIVE_PRICE_MAX_AGE_SEC) ya da eksik semboller
# için çağıran REST'e düşer. Sembol biçimi bitişik ("BTCTRY").
_LIVE_PRICE_MAX_AGE_SEC = 5.0


def _memory_price_rows() -> dict[str, dict]:
    """{SYM: {"price", "quote_volume", "ts_ms"}} — bellekteki tüm WS fiyatları (yaş süzmesiz)."""
    out: dict[str, dict] = {}
    qv24 = getattr(market, "ticker_24h", None) or {}
    sources = ((getattr(market, "mini_tickers", None) or {}, True), (getattr(market, "tickers", None) or {}, False))
    for rows, has_qv in sources:
        for key, row in list(rows.items()):
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or key or "").upper().replace("_", "")
            try:
                price = float(row.get("last_price") or 0)
                ts = float(row.get("timestamp") or 0)
            except (TypeError, ValueError):
                continue
            if not sym or price <= 0:
                continue
            prev = out.get(sym)
            if prev is not None and prev["ts_ms"] >= ts:
                continue
            qv = row.get("quote_volume") if has_qv else qv24.get(sym)
            try:
                qv = float(qv) if qv is not None else None
            except (TypeError, ValueError):
                qv = None
            if qv is None and prev is not None:
                qv = prev.get("quote_volume")
            out[sym] = {"price": price, "quote_volume": qv, "ts_ms": ts}
    return out


def _fresh_memory_prices(
    symbols, max_age_sec: float = _LIVE_PRICE_MAX_AGE_SEC, rows: dict | None = None
) -> dict[str, float]:
    """İstenen sembollerden bellekte TAZE fiyatı olanlar ({SYM: fiyat})."""
    rows = _memory_price_rows() if rows is None else rows
    now_ms = time.time() * 1000.0
    out: dict[str, float] = {}
    for sym in symbols:
        s = str(sym).upper().replace("_", "")
        row = rows.get(s)
        if row and row["ts_ms"] > 0 and now_ms - row["ts_ms"] <= max_age_sec * 1000.0:
            out[s] = row["price"]
    return out


async def _prices_for_symbols(candidates: list[str], *, warn: bool = False) -> dict[str, float]:
    """Önce bellek (WS), eksik/bayat olanlar için REST ticker_price (≤50/istek)."""
    price_by_symbol = _fresh_memory_prices(candidates)
    missing = [c for c in candidates if c not in price_by_symbol]
    for i in range(0, len(missing), 50):
        try:
            rows = await binance_tr_public.ticker_price(missing[i : i + 50])
            for row in rows if isinstance(rows, list) else []:
                try:
                    price_by_symbol[str(row.get("symbol") or "").upper().replace("_", "")] = float(
                        row.get("price") or 0
                    )
                except (TypeError, ValueError):
                    continue
        except Exception as exc:
            if warn:
                logger.warning("Binance TR fiyat listesi alınamadı (kısmi): %s", exc)
    return price_by_symbol


async def _user_binance_creds_quiet(user: dict) -> tuple[str, str] | None:
    """Push/ısıtma yolları için anahtar çözümü: yoksa None (HTTP hatası yok).

    Kullanıcı bazlı anahtarlar (`user_binance_keys`) → admin fallback (eski global
    llm_settings). Aynı öncelik sırası `_decrypt_binance_creds` ile birebir hizalıdır;
    ikisi ayrışırsa push bir kullanıcı için çalışıp diğeri için sessizce susar.
    """
    enc, enc_sec = "", ""
    keys = await database.get_user_binance_keys(int(user["id"]))
    if keys and keys.get("api_key_encrypted") and keys.get("api_secret_encrypted"):
        enc = keys["api_key_encrypted"]
        enc_sec = keys["api_secret_encrypted"]
    elif user.get("role") == "admin":
        enc = await database.get_llm_setting(BINANCE_API_KEY_SETTING, "")
        enc_sec = await database.get_llm_setting(BINANCE_SECRET_SETTING, "")
    if not enc or not enc_sec:
        return None
    # Şifrelenmiş anahtarları çöz (gerçek yardımcı: llm_analysis).
    api_key = llm_analysis.decrypt_key(enc, primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY")
    api_secret = llm_analysis.decrypt_key(
        enc_sec, primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
    )
    if not api_key:
        return None
    return api_key, api_secret


# Kullanıcı → son `binance_account_update` mesajı (WS abonelik karesine anında yanıt).
_account_snapshot: dict[int, dict] = {}
# Debounce'lu tekil push: bekleyen görev, uyku evresindekiler, koşarken gelen olaylar.
_account_push_tasks: dict[int, asyncio.Task] = {}
_account_push_sleeping: set[int] = set()
_account_push_rerun: set[int] = set()
_ACCOUNT_PUSH_CONCURRENCY = 4
_ACCOUNT_PUSH_DEBOUNCE_SEC = 0.5


async def _push_account_for_user(user: dict) -> None:
    """Tek kullanıcının bakiye + holdings görüntüsünü hesaplayıp YALNIZ ona yayınlar."""
    user_id = int(user["id"])
    # O kullanıcının AÇIK sekmesi yoksa hiçbir şey göndermeyeceğiz; bakiye/pozisyon
    # sorgusunu (şifre çözme + REST çağrısı) atla.
    if not ws_manager.has_owner(user_id):
        return
    creds = await _user_binance_creds_quiet(user)
    if not creds:
        return
    api_key, api_secret = creds
    # Bakiye
    balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
    non_zero = [b for b in balances if float(b.get("free", 0) or 0) > 0 or float(b.get("locked", 0) or 0) > 0]
    # Pozisyonlar — fiyat tablosu
    held = []
    for b in balances:
        free = float(b.get("free", 0) or 0)
        locked = float(b.get("locked", 0) or 0)
        total = free + locked
        if total <= 0:
            continue
        asset = str(b.get("asset") or "").upper()
        if asset:
            held.append({"asset": asset, "free": free, "locked": locked, "total": total})
    candidates: list[str] = []
    for h in held:
        if h["asset"] != "TRY":
            candidates.extend([f"{h['asset']}TRY", f"{h['asset']}USDT"])
    if any(h["asset"] == "USDT" for h in held):
        candidates.append("USDTTRY")
    # 2026-10-18: kullanıcı başı REST ticker yerine önce WS bellek fiyatı; yalnız eksik/bayat REST.
    price_by_symbol = await _prices_for_symbols(candidates)
    usdt_try = price_by_symbol.get("USDTTRY", 0.0)
    holdings_ws = []
    for h in held:
        asset = h["asset"]
        if asset == "TRY":
            holdings_ws.append(
                {**h, "price_try": 1.0, "value_try": h["total"], "avg_cost_try": 1.0, "pnl_try": None, "pnl_pct": None}
            )
            continue
        price = price_by_symbol.get(f"{asset}TRY") or (
            (price_by_symbol.get(f"{asset}USDT", 0) * usdt_try) if usdt_try else 0
        )
        value_try = round(price * h["total"], 4) if price else None
        cached_cost = _binance_cost_cache.get((user_id, asset))
        avg_cost = None
        if cached_cost and cached_cost[1] and cached_cost[1].get("avg_price"):
            avg_cost = cached_cost[1]["avg_price"]
        pnl_try = round((price - avg_cost) * h["total"], 2) if (price and avg_cost) else None
        pnl_pct = round((price - avg_cost) / avg_cost * 100, 2) if (price and avg_cost) else None
        holdings_ws.append(
            {
                **h,
                "price_try": price or None,
                "value_try": value_try,
                "avg_cost_try": avg_cost,
                "pnl_try": pnl_try,
                "pnl_pct": pnl_pct,
            }
        )
    message = {
        "type": "binance_account_update",
        "data": {
            "user_id": user_id,
            "balances": non_zero,
            "holdings": holdings_ws,
            "time": time.time(),
        },
    }
    _account_snapshot[user_id] = message
    # WS broadcast — KULLANICI KAPSAMLI (güvenlik): mesaj yalnız bu kullanıcının
    # bağlantılarına gider. `user_id` verilmezse ws_manager fail-closed olarak
    # HİÇBİR yere göndermez.
    await ws_manager.broadcast(message, user_id=user_id)


def _schedule_account_push(user_id: int, delay: float = _ACCOUNT_PUSH_DEBOUNCE_SEC, user: dict | None = None) -> None:
    """Tek kullanıcı için debounce'lu push (dolum olayı / abonelik karesi). Olay seli tek tura iner;
    push koşarken gelen olay bir tur daha tetikler (son durum kaçmaz)."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return
    task = _account_push_tasks.get(uid)
    if task is not None and not task.done():
        if uid not in _account_push_sleeping:
            _account_push_rerun.add(uid)
        return

    async def _run():
        row = user
        try:
            while True:
                _account_push_sleeping.add(uid)
                try:
                    if delay > 0:
                        await asyncio.sleep(delay)
                finally:
                    _account_push_sleeping.discard(uid)
                if row is None:
                    row = await database.get_user_by_id(uid)
                if not row or not row.get("is_active", True):
                    return
                await _push_account_for_user(row)
                if uid not in _account_push_rerun:
                    return
                _account_push_rerun.discard(uid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — push hatası olay akışını bozmaz
            logger.debug("binance_account_push (tekil) kullanıcı %s: %s", uid, exc)
        finally:
            if _account_push_tasks.get(uid) is asyncio.current_task():
                _account_push_tasks.pop(uid, None)

    try:
        _account_push_tasks[uid] = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        pass  # olay döngüsü yok (senkron bağlam)


async def binance_account_push_loop():
    """Binance TR hesap + pozisyon verisini 15 sn'de bir WS ile ilgili kullanıcıya push eder.

    REST polling yerine (her sekme 10 sn'de bir istek → rate limit 502):
    Tek sunucu-tarafı istek → `ws_manager.broadcast(..., user_id=...)` → o
    kullanıcının açık sekmeleri anında güncellenir.

    GÜVENLİK: bakiye/holdings/pozisyon KİŞİSELDİR. Yayın artık
    `user_id` KAPSAMINDADIR (ws_runtime) — kapsamsız yayında çok kullanıcılı
    kurulumda her bağlı istemci herkesin bakiyesini görüyordu. Ön uç
    (`binance-tr/page.tsx`) ayrıca istemci tarafı süzüyor (çift koruma).
    Bağlı istemci yokken döngü boşta tur atlar; ağ hatası döngüyü öldürmez.

    DENETİM (2026-10-07): Gövde ÖNCE yazılmayan bir anahtarı okuyordu
    (`binance_api_key_{username}`) ve var olmayan bir modülden import ediyordu
    (`app.llm_utils.decrypt_value`); ikisi de kullanıcı başına `except` ile
    yutulduğu için CANLI bakiye push'u hiçbir zaman çalışmıyordu. Şifreli
    anahtarların GERÇEK kaynağı `user_binance_keys` tablosudur ve gerçek çözücü
    `app.llm_analysis.decrypt_key`'dir — aşağıda artık o kullanılıyor.
    """
    # 2026-10-18: 25 sn → 3 sn (sayfa açılışında ilk görüntü gecikmesin; abonelik
    # karesi zaten anında tekil push tetikler).
    await asyncio.sleep(3)
    sem = asyncio.Semaphore(_ACCOUNT_PUSH_CONCURRENCY)

    async def _one(user: dict) -> None:
        async with sem:
            try:
                await _push_account_for_user(user)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("binance_account_push kullanıcı %s: %s", user.get("username"), exc)

    while True:
        try:
            if not ws_manager.active_connections:
                await asyncio.sleep(15)
                continue
            # Tüm aktif kullanıcıları al. DENETİM (2026-10-07): yalnız admin
            # satırları okunuyordu; artık TÜM aktif kullanıcılar taranır — push
            # zaten `has_owner(user_id)` ile yalnız AÇIK sekmesi olanlara gider.
            # 2026-10-18: kullanıcılar küçük bir semafor altında EŞZAMANLI işlenir
            # (biri yavaşsa diğerleri beklemez).
            users = []
            for u in await database.list_users():
                try:
                    if u.get("is_active") and ws_manager.has_owner(int(u["id"])):
                        users.append(u)
                except (KeyError, TypeError, ValueError):
                    metrics.beat_error("binance_account_push_loop")
                    continue
            if users:
                await asyncio.gather(*(_one(u) for u in users))
        except asyncio.CancelledError:
            metrics.beat_error("binance_account_push_loop")
            raise
        except Exception as exc:
            metrics.beat_error("binance_account_push_loop")
            logger.debug("binance_account_push_loop hata: %s", exc)
        metrics.beat("binance_account_push_loop")
        await asyncio.sleep(15)


# 2026-09-28 (denetim): /api/v3/ticker/24hr ağırlığı SEMBOL BAŞINA 2'dir
# (eski "~2/batch" notu yanlıştı). TICKER_SYMBOL_BATCH=50 olduğundan adaylar
# tek istekte kalırsa ağırlık 2×N ile sınırlı kalır; evren 50'yi aşarsa
# her ek chunk +80-100 weight demekti. Canlı tick evreni tek chunk'a sığar
# şekilde kırpılır: 24 varlık × 2 çift + USDTTRY = 49 aday → tek istek.
PRICE_TICK_MAX_ASSETS = int(os.getenv("PRICE_TICK_MAX_ASSETS", "24"))


def _order_tick_assets(seen_assets: set, extra: list, cap: int = PRICE_TICK_MAX_ASSETS) -> list[str]:
    """Canlı tick evrenini önceliklendirip tek chunk'a sığacak şekilde kırp.

    Öncelik: izleme diyaloğundan gelen `extra` varlıklar (TTL'li, en güncel
    ilgi) önce, ardından alfabetik görülmüş varlıklar. TRY (baz para birimi)
    dışlanır. Kırpma deterministiktir.
    """
    extra_first = [a for a in dict.fromkeys(extra) if a and a != "TRY"]
    extra_set = set(extra_first)
    seen_sorted = sorted(a for a in seen_assets if a and a != "TRY" and a not in extra_set)
    ordered = extra_first + seen_sorted
    if len(ordered) > cap:
        logger.debug("Canlı tick evreni kırpıldı | assets=%d cap=%d (PRICE_TICK_MAX_ASSETS)", len(ordered), cap)
        ordered = ordered[:cap]
    return ordered


# 2026-10-18: görülmüş varlık birleşimi 30 sn cache'lenir (eskiden 2 sn'de bir
# list_users + kullanıcı başı llm_settings okuması = N+1 DB sorgusu).
_TICK_ASSETS_TTL_SEC = 30.0
_tick_assets_cache: tuple[float, frozenset] = (0.0, frozenset())


async def _tick_seen_assets() -> set[str]:
    global _tick_assets_cache
    now_mono = time.monotonic()
    if _tick_assets_cache[0] > now_mono:
        return set(_tick_assets_cache[1])
    usernames = [str(u.get("username") or "") for u in await database.list_users() if u.get("is_active")]
    seen: set[str] = set()
    for uname in usernames:
        if uname:
            seen |= await _load_seen_binance_assets(uname)
    _tick_assets_cache = (now_mono + _TICK_ASSETS_TTL_SEC, frozenset(seen))
    return seen


_valid_symbols_cache: tuple[float, frozenset | None] = (0.0, None)


async def _valid_concat_symbols() -> set[str] | None:
    """Borsada GERÇEKTEN var olan çiftler (bitişik biçim). Başarı 10 dk, hata 60 sn cache'lenir
    (liste ucu çökükse 2 sn'de bir yeniden denenmesin). Hata → None (süzme yok)."""
    global _valid_symbols_cache
    now_mono = time.monotonic()
    if _valid_symbols_cache[0] > now_mono:
        return set(_valid_symbols_cache[1]) if _valid_symbols_cache[1] else None
    try:
        from app.binance_tr_private import get_all_valid_symbols

        valid = await asyncio.to_thread(get_all_valid_symbols)
        out = frozenset(str(s).upper().replace("_", "") for s in valid) or None
    except Exception:
        out = None
    _valid_symbols_cache = (now_mono + (600.0 if out else 60.0), out)
    return set(out) if out else None


async def binance_price_tick_loop():
    """Canlı fiyat + 24s hacim tick'leri (`binance_price`, 2 sn) — TEK üretici.

    2026-10-18 (Binance TR canlı akış): eskiden iki üretici vardı (bu döngü REST'ten,
    `runtime.ws_broadcast_loop` bellekten; zaman birimleri farklıydı: sn / ms). Artık:
    1. Kaynak önce WS belleği (`market.mini_tickers` + `market.tickers`) — tüm pazar
       (paper paneli de bu haritadan beslenir).
    2. Kullanıcıların görülmüş/izlenen varlık çiftlerinden bellekte EKSİK ya da
       BAYAT (> _LIVE_PRICE_MAX_AGE_SEC) olanlar için REST /api/v3/ticker/24hr
       (ağırlık SEMBOL BAŞINA 2; evren `_order_tick_assets` ile kırpılır).
    3. Bağlı WS istemcisi yoksa tur tamamen atlanır. `time` milisaniyedir.
    Öncelik ASSETTRY çifti; TRY çifti yoksa ASSETUSDT fiyatı USDTTRY ile TRY'ye
    çevrilir. Hacim de aynı kurala göre TRY'ye çevrilir. Ağ hatası döngüyü öldürmez.
    """
    await asyncio.sleep(2)  # Hızlı başlangıç
    while True:
        try:
            if not ws_manager.active_connections:
                await asyncio.sleep(2)
                continue
            memory = _memory_price_rows()
            rows: list[dict] = [
                {"symbol": sym, "lastPrice": v["price"], "quoteVolume": v.get("quote_volume") or 0}
                for sym, v in memory.items()
            ]
            if await _binance_ticks_configured():
                # Çok kullanıcılı (2026-09-19): tüm kullanıcıların görülmüş varlık
                # havuzları birleştirilir — tek global tick yayını korunur.
                seen_assets = await _tick_seen_assets()
                extra = _extra_watch_assets(time.monotonic())
                assets = _order_tick_assets(seen_assets, extra)
                candidates: list[str] = []
                for asset in sorted(assets):
                    if asset == "TRY":
                        continue
                    candidates.extend([f"{asset}TRY", f"{asset}USDT"])
                if candidates:
                    candidates.append("USDTTRY")
                fresh = _fresh_memory_prices(candidates, rows=memory)
                missing = [c for c in candidates if c not in fresh]
                if missing:
                    valid = await _valid_concat_symbols()
                    if valid is not None:
                        missing = [c for c in missing if c in valid]
                if missing:
                    try:
                        rest_rows = await binance_tr_public.ticker_24h(missing)
                        rows.extend(rest_rows if isinstance(rest_rows, list) else [])
                    except Exception as exc:
                        metrics.beat_error("binance_price_tick_loop")
                        logger.debug("Canlı tick REST yedeği atlandı: %s", type(exc).__name__)
            raw: dict[str, dict] = {}
            for row in rows:
                symbol_u = str(row.get("symbol") or "").upper().replace("_", "")
                try:
                    price = float(row.get("lastPrice") or row.get("price") or 0)
                except (TypeError, ValueError):
                    metrics.beat_error("binance_price_tick_loop")
                    continue
                if price <= 0:
                    continue
                try:
                    quote_volume = float(row.get("quoteVolume") or 0)
                except (TypeError, ValueError):
                    metrics.beat_error("binance_price_tick_loop")
                    quote_volume = 0.0
                if symbol_u == "USDTTRY":
                    raw["USDTTRY"] = {"price_try": price, "symbol": symbol_u, "qv": quote_volume}
                    continue
                # TRY 3 karakter, USDT 4 karakter:
                if symbol_u.endswith("TRY"):
                    base = symbol_u[:-3]
                elif symbol_u.endswith("USDT"):
                    base = symbol_u[:-4]
                else:
                    continue
                if not base:
                    continue
                entry = raw.setdefault(base, {})
                if symbol_u.endswith("TRY"):
                    entry.update({"price_try": price, "symbol": symbol_u, "qv_quote": "TRY", "qv": quote_volume})
                else:
                    entry.update({"price_usdt": price, "symbol_usdt": symbol_u, "qv_quote_usdt": quote_volume})
            usdt_try = (raw.get("USDTTRY") or {}).get("price_try")
            ticks: dict[str, dict] = {}
            for base, entry in raw.items():
                if base == "USDTTRY":
                    continue
                price_try = entry.get("price_try")
                symbol_u = entry.get("symbol")
                if price_try is None and entry.get("price_usdt") and usdt_try:
                    price_try = entry["price_usdt"] * usdt_try
                    symbol_u = entry.get("symbol_usdt")
                if price_try is None or symbol_u is None:
                    continue
                quote_volume = entry.get("qv")
                if quote_volume is None and entry.get("qv_quote_usdt") and usdt_try:
                    quote_volume = entry["qv_quote_usdt"] * usdt_try
                tick_item = {
                    "price": round(price_try, 10),
                    "symbol": symbol_u,
                    "quote_volume_try": round(quote_volume, 0) if quote_volume else None,
                }
                ticks[base] = tick_item
                ticks[symbol_u] = tick_item
            if usdt_try:
                usdt_qv = raw.get("USDTTRY", {}).get("qv")
                usdt_tick = {
                    "price": round(usdt_try, 4),
                    "symbol": "USDTTRY",
                    "quote_volume_try": round(usdt_qv, 0) if usdt_qv else None,
                }
                ticks["USDT"] = usdt_tick
                ticks["USDTTRY"] = usdt_tick
            if ticks:
                ticks["TRY"] = {"price": 1.0, "symbol": "TRY", "quote_volume_try": None}
                await ws_manager.broadcast(
                    {"type": "binance_price", "data": {"ticks": ticks, "time": int(time.time() * 1000)}}
                )
        except asyncio.CancelledError:
            metrics.beat_error("binance_price_tick_loop")
            raise
        except Exception as exc:
            metrics.beat_error("binance_price_tick_loop")
            logger.debug("Canlı Hesap fiyat tick'i atlandı: %s", type(exc).__name__)
        metrics.beat("binance_price_tick_loop")
        await asyncio.sleep(2)


# Varlık -> (cache bitiş zamanı, {"avg_price": float, "quote": "TRY"|"USDT"})
# ÇOK KULLANICILI (2026-09-19): anahtar (user_id, asset) — kullanıcıların FIFO
# alım maliyetleri birbirine karışmasın (eski anahtar yalnız asset'ti ve tek
# admin hesabı için güvenliydi).
_binance_cost_cache: dict[tuple[int, str], tuple[float, dict]] = {}


def _invalidate_binance_cost_cache(user_id: int, asset: str | None = None) -> None:
    """PERFORMANS (2026-09-27): maliyet cache TTL'i 60→120 sn'e uzatıldı; emir
    (market fill) sonrası FIFO doğruluğu için kullanıcı kapsamında temizlenir.
    asset verilirse yalnız o varlık, verilmezse kullanıcının tamamı sıfırlanır."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return
    if asset:
        _binance_cost_cache.pop((uid, str(asset).upper()), None)
        return
    for key in [k for k in _binance_cost_cache if k[0] == uid]:
        _binance_cost_cache.pop(key, None)


# Gün -> (cache bitiş zamanı, günün işlem listesi yanıtı)
# ÇOK KULLANICILI: anahtar (user_id, date) — A kullanıcısının gün işlemleri
# B kullanıcısına sızmasın.
_binance_day_trades_cache: dict[tuple[int, str], tuple[float, dict]] = {}

# 2026-12-01 ÖLÇÜM: `/open/v1/orders/trades` 5 dakikada 692 çağrıya çıktı
# (ağırlık bütçesini yiyen tek uç). Sebep: "görülmüş varlık" havuzu hiç
# kırpılmıyordu (229 sembol) ve gün işlemleri her istekte HEPSİ için geçmiş
# çekiyordu. Sınırlar env ile ayarlanabilir; 0 = sınırsız (eski davranış).
BINANCE_SEEN_ASSETS_MAX = env_int("BINANCE_SEEN_ASSETS_MAX", 45)
BINANCE_TRADES_SYMBOL_MAX = env_int("BINANCE_TRADES_SYMBOL_MAX", 40)
BINANCE_TRADES_TODAY_TTL = env_num("BINANCE_TRADES_TODAY_TTL", 180.0)
# 2026-12-01: tek bir yavaş sembol tüm "GÜNLÜK NET K/Z" isteğini kilitliyordu
# (panelde sonsuza kadar "yükleniyor…"). Sembol başına üst sınır konur; aşılırsa
# o sembol boş döner, kalanlar işlenir ve yanıt `partial` işaretlenir.
BINANCE_TRADES_SYMBOL_TIMEOUT = env_num("BINANCE_TRADES_SYMBOL_TIMEOUT", 5.0)
_binance_day_trades_inflight: dict[tuple[int, str], asyncio.Task] = {}


async def _load_seen_binance_assets(username: str) -> set[str]:
    """Kullanıcıya özel 'görülmüş varlık' havuzu (llm_settings anahtarı: username)."""
    try:
        raw = await database.get_llm_setting(f"binance_seen_assets_{str(username).lower()}", "[]")
        return {str(a).upper() for a in json.loads(raw or "[]") if a}
    except Exception:
        return set()


def _trim_seen_assets(assets: set[str], keep: set[str]) -> set[str]:
    """Havuzu sınırla: şu an elde tutulanlar HER ZAMAN kalır, gerisi alfabetik kırpılır.

    2026-12-01: havuz 229 varlığa çıkmıştı ve gün işlemleri her istekte hepsi için
    işlem geçmişi sorguluyordu (692 çağrı / 5 dk). Kırpma olmadan bu büyüme sürer.
    """
    if BINANCE_SEEN_ASSETS_MAX <= 0 or len(assets) <= BINANCE_SEEN_ASSETS_MAX:
        return assets
    tutulan = set(keep)
    kalan = sorted(a for a in assets if a not in tutulan)
    bos_yer = max(0, BINANCE_SEEN_ASSETS_MAX - len(tutulan))
    return tutulan | set(kalan[:bos_yer])


async def _save_seen_binance_assets(username: str, assets: set[str]) -> None:
    trimmed = {a for a in assets if a and len(a) <= 16}
    try:
        await database.set_llm_setting(f"binance_seen_assets_{str(username).lower()}", json.dumps(sorted(trimmed)))
    except Exception:
        pass


@app.get("/api/binance/settings")
async def get_binance_settings(request: Request):
    """Oturumdaki kullanıcının Binance key durumu (key'in kendisi asla dönmez)."""
    principal = _require_user(request)
    username = str(principal.get("username") or "").strip()
    user = await database.get_user_by_username(username)
    configured = False
    if user:
        keys = await database.get_user_binance_keys(int(user["id"]))
        if keys and keys.get("api_key_encrypted") and keys.get("api_secret_encrypted"):
            configured = True
        elif principal.get("role") == "admin":
            enc_key = await database.get_llm_setting(BINANCE_API_KEY_SETTING, "")
            configured = bool(enc_key)
    sell_ok, sell_source = (
        await _real_sell_state_for(int(user["id"]), principal.get("role")) if user else (False, "panel")
    )
    return {
        "configured": configured,
        "sell_enabled": sell_ok,
        "sell_source": sell_source,
        "is_admin": principal.get("role") == "admin",
    }


@app.post("/api/binance/settings")
async def save_binance_settings(payload: dict, request: Request):
    """Binance API key/secret'ı Fernet şifreleyip KULLANICIYA kaydet (çok kullanıcılı).

    Her kullanıcı kendi anahtarlarını user_binance_keys tablosuna saklar.
    Admin kaydederse eski global llm_settings anahtarları da güncellenir
    (admin fallback akışı canlı kalsın diye çift yazma).

    YAMALI GÖVDE (2026-09-19): gövdede api_key/api_secret YOKSA yalnız
    real_sell_enabled bayrağı güncellenir (Ayarlar modalındaki "İşlem Durumunu
    Kaydet" butonu böyle çağırır). Anahtar alanları AÇIKÇA boş string ise
    mevcut 422 davranışı korunur (yanlışlıkla anahtar silmeyi engeller).
    """
    principal = _require_user(request)
    username = str(principal.get("username") or "").strip()
    user = await database.get_user_by_username(username)
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    user_id = int(user["id"])

    has_key_fields = "api_key" in payload or "api_secret" in payload
    api_key = str(payload.get("api_key") or "").strip()
    api_secret = str(payload.get("api_secret") or "").strip()

    real_val: bool | None = bool(payload.get("real_sell_enabled")) if "real_sell_enabled" in payload else None

    if has_key_fields:
        if not api_key or not api_secret:
            raise HTTPException(status_code=422, detail="API key ve secret gerekli")
        await _verify_binance_keys(api_key, api_secret)
        enc_key = llm_analysis.encrypt_key(
            api_key, primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
        )
        enc_secret = llm_analysis.encrypt_key(
            api_secret, primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
        )
        await database.save_user_binance_keys(user_id, enc_key, enc_secret, real_val)
        # 2026-10-18: pozisyon cache'i kullanıcı anahtarıyla (çözmeden) okunur → anahtar değişince düşür.
        _invalidate_positions_cache(user_id)
        _account_snapshot.pop(user_id, None)
        # Admin çift yazma: eski global anahtarlar da tazelenir (backcompat).
        if principal.get("role") == "admin":
            await database.set_llm_setting(BINANCE_API_KEY_SETTING, enc_key)
            await database.set_llm_setting(BINANCE_SECRET_SETTING, enc_secret)
            if real_val is not None:
                await database.set_llm_setting(BINANCE_REAL_SELL_SETTING, "1" if real_val else "0")
    elif real_val is not None:
        # Yalnız işlem anahtarı güncelleniyor (anahtar alanları gönderilmedi).
        updated = await database.set_user_binance_real_sell(user_id, real_val)
        if not updated:
            # 2026-10-20: user_binance_keys satırı yok → UPDATE 0 satır etkiliyor ve anahtar sessizce
            # KAPALI kalıyordu (arayüz "AÇIK" diyordu). Admin'in anahtarları eski genel ayardaysa
            # bayrak da oraya yazılır (_real_sell_state_for aynı yerden okur); diğer kullanıcı önce anahtar girmeli.
            if principal.get("role") == "admin" and await database.get_llm_setting(BINANCE_API_KEY_SETTING, ""):
                await database.set_llm_setting(BINANCE_REAL_SELL_SETTING, "1" if real_val else "0")
            else:
                raise HTTPException(
                    status_code=404,
                    detail="Önce Binance TR API anahtarınızı kaydedin; canlı işlem anahtarı ondan sonra açılır",
                )

    sell_ok, sell_source = await _real_sell_state_for(user_id, principal.get("role"))
    await log_user_action(
        principal.get("username"),
        principal.get("role"),
        "binance",
        "BINANCE_SETTINGS_SAVED",
        target="binance_tr",
        details={
            "api_key_updated": has_key_fields and bool(api_key and api_secret),
            "real_sell_enabled": sell_ok,
            "real_sell_source": sell_source,
        },
        request=request,
    )
    return {"ok": True, "configured": True, "sell_enabled": sell_ok, "sell_source": sell_source}


async def _verify_binance_keys(api_key: str, api_secret: str) -> None:
    """Kaydetmeden önce anahtarı borsada dener (hesap bakiyesi okuma). Başarısızsa 422; anahtar loga/yanıta yazılmaz."""
    try:
        await asyncio.to_thread(get_account_balance, api_key, api_secret, True)
    except Exception as exc:
        logger.info("Binance TR anahtar doğrulaması başarısız: %s", type(exc).__name__)
        raise HTTPException(
            status_code=422,
            detail="API anahtarı doğrulanamadı. Anahtarı, gizli anahtarı ve 'okuma' iznini kontrol edin",
        ) from None


async def _require_live_user(request, panel_msg: str, env_msg: str) -> tuple[dict, dict]:
    """Oturum + kullanıcı satırı + gerçek emir kapısı (tek yerde).

    2026-10-18: sell/buy/order/set-sl-tp/fee-mode uçlarındaki kopya blokların yerine.
    Kapalıysa 403: kaynak panel ise `panel_msg`, env override ise `env_msg`.
    Dönüş (principal, user) — user `_decrypt_binance_creds(request, user=user)`'a verilir
    (ikinci kullanıcı sorgusu olmaz).
    """
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    ok, source = await _real_sell_state_for(int(user["id"]), principal.get("role"))
    if not ok:
        raise HTTPException(status_code=403, detail=panel_msg if source == "panel" else env_msg)
    return principal, user


async def _decrypt_binance_creds(request, user: dict | None = None) -> tuple[str, str]:
    """Oturumdaki kullanıcının Binance key/secret'ını çöz (çok kullanıcılı).

    Öncelik: user_binance_keys(user_id) → yoksa admin fallback (eski global
    llm_settings anahtarları, admin'in mevcut kurulumu çalışmaya devam eder).
    Her kullanıcı yalnız KENDİ hesabına erişir; key/secret asla istemciye dönmez.
    2026-10-18: çağıran kullanıcı satırını zaten yüklediyse `user` ile verir (ikinci sorgu yok).
    """
    principal = _require_user(request)
    username = str(principal.get("username") or "").strip()
    if user is None:
        user = await database.get_user_by_username(username)
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")

    keys = await database.get_user_binance_keys(int(user["id"]))
    if keys and keys.get("api_key_encrypted") and keys.get("api_secret_encrypted"):
        try:
            api_key = llm_analysis.decrypt_key(
                keys["api_key_encrypted"], primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
            )
            api_secret = llm_analysis.decrypt_key(
                keys["api_secret_encrypted"], primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
            )
            return api_key, api_secret
        except Exception as exc:
            logger.error("Kullanıcı Binance API key çözülemedi (user=%s): %s", username, exc)
            raise HTTPException(
                status_code=502,
                detail=f"Binance API anahtarları çözülemedi. LLM_ENCRYPTION_KEY uyumsuz olabilir: {type(exc).__name__}",
            )

    # Admin fallback: eski global anahtarlar (yalnız admin'e açıktı, onun
    # mevcut kurulumı bozulmasın). Normal kullanıcı buraya düşerse 404.
    if principal.get("role") == "admin":
        enc_key = await database.get_llm_setting(BINANCE_API_KEY_SETTING, "")
        enc_secret = await database.get_llm_setting(BINANCE_SECRET_SETTING, "")
        if enc_key and enc_secret:
            try:
                api_key = llm_analysis.decrypt_key(
                    enc_key, primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
                )
                api_secret = llm_analysis.decrypt_key(
                    enc_secret, primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
                )
                return api_key, api_secret
            except Exception as exc:
                logger.error("Binance API key çözülemedi: %s — LLM_ENCRYPTION_KEY ortam değişkenini kontrol et", exc)
                raise HTTPException(
                    status_code=502,
                    detail=f"Binance API anahtarları çözülemedi. LLM_ENCRYPTION_KEY uyumsuz olabilir: {type(exc).__name__}",
                )

    raise HTTPException(
        status_code=404,
        detail="Binance API anahtarları yapılandırılmamış — Ayarlar'dan kendi API anahtarlarınızı girin",
    )


_FILL_STATUSES = {"FILLED", "PARTIALLY_FILLED", "1", "2"}  # Binance TR sayısal: 1=kısmi, 2=dolu


def _event_base_asset(symbol) -> str:
    """ "BTC_TRY" / "BTCTRY" / "BTCUSDT" → "BTC" (tanınmazsa boş)."""
    sym = str(symbol or "").upper().strip()
    if "_" in sym:
        return sym.split("_", 1)[0]
    for quote in ("USDT", "TRY"):
        if sym.endswith(quote) and len(sym) > len(quote):
            return sym[: -len(quote)]
    return ""


def _invalidate_after_user_event(user_id: int, event: dict, api_key: str = "") -> None:
    """2026-10-18: olay başına TÜM maliyet cache'ini silmek yerine hedefli geçersiz kılma.

    - Her olay: pozisyon yanıt cache'i (ucuz) + bakiye cache'i düşer.
    - executionReport yalnız DOLUM (X = FILLED / PARTIALLY_FILLED) ise: olayın baz
      varlığının FIFO maliyeti + bugünün gün-işlemleri cache'i düşer. NEW/CANCELED
      emir olayları maliyeti değiştirmez.
    - outboundAccountPosition maliyet cache'ine dokunmaz.
    """
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return
    _invalidate_positions_cache(uid, cost=False)
    if api_key:
        try:
            from app.binance_tr_private import invalidate_account_balance_cache

            invalidate_account_balance_cache(api_key)
        except Exception:  # noqa: BLE001
            pass
    event = event if isinstance(event, dict) else {}
    if event.get("event_type") != "executionReport":
        return
    fields = event.get("fields") if isinstance(event.get("fields"), dict) else {}
    raw = event.get("raw") if isinstance(event.get("raw"), dict) else {}
    status = str(fields.get("status") or raw.get("X") or "").upper()
    if status not in _FILL_STATUSES:
        return
    base = _event_base_asset(fields.get("symbol") or raw.get("s"))
    _invalidate_binance_cost_cache(uid, base or None)
    # 2026-10-22: satış son alımının gününde listelendiğinden bugünkü fill geçmiş bir günün
    # tablosunu da değiştirebilir → kullanıcının TÜM gün cache'leri düşer.
    for key in [k for k in _binance_day_trades_cache if k[0] == uid]:
        _binance_day_trades_cache.pop(key, None)


async def _publish_binance_user_event(user_id: int, event: dict, api_key: str = "") -> None:
    """Özel borsa olayını yalnız ilgili kullanıcının doğrulanmış WS oturumlarına ilet."""
    _invalidate_after_user_event(user_id, event, api_key)
    await ws_manager.broadcast({"type": "binance_user_event", "data": event}, user_id=user_id)
    # 2026-10-18: 15 sn'lik push turunu bekleme — debounce'lu (~0.5 sn) tekil push.
    _schedule_account_push(user_id)


async def _ensure_binance_user_stream(user_id: int, api_key: str, api_secret: str) -> dict:
    """Binance TR kullanıcı akışını başlat veya durumunu döndür."""
    try:
        return await binance_tr_user_stream.start_user_stream(
            user_id,
            api_key,
            api_secret,
            publish_callback=lambda event: _publish_binance_user_event(user_id, event, api_key),
        )
    except Exception as exc:
        logger.warning("Binance TR özel kullanıcı akışı başlatılamadı user_id=%s (%s)", user_id, type(exc).__name__)
        return {"state": "unavailable", "connected": False, "last_error": type(exc).__name__}


@app.get("/api/binance/account")
async def binance_account(request: Request):
    """Binance TR hesap bakiyesi (salt okunur, oturum açmış kullanıcı)."""
    api_key, api_secret = await _decrypt_binance_creds(request)
    try:
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
        non_zero = [b for b in balances if float(b.get("free", 0) or 0) > 0 or float(b.get("locked", 0) or 0) > 0]
        return {"balances": non_zero}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR hesap bilgisi alınamadı: {exc}")


# 2026-10-17 (basit arayüz): /api/binance/positions yanıtı kullanıcı başına 3 sn
# cache'lenir (sayfa + üst bant + WS tetikli yenilemeler aynı anda gelince
# Binance'e tek tur gider). Aynı kullanıcının eşzamanlı istekleri tek hesaplamayı
# paylaşır (kilit). Emir/iptal/dolum olaylarında `_invalidate_positions_cache`
# hem bu cache'i hem FIFO maliyet cache'ini (300 sn) kullanıcı kapsamında düşürür.
_POSITIONS_TTL_SEC = 3.0
# Maliyeti bulunamayan varlık (işlem geçmişi yok / geçici hata) için kısa TTL:
# 300 sn boyunca "Giriş: —" kalmasın, ama her istekte N+1 de olmasın.
# 2026-12-01 ÖLÇÜM: 60 sn çok kısaydı — toz (dust) varlıklar için her dakika
# yeniden işlem geçmişi sorgulanıyordu (/open/v1/orders/trades 5 dk'da 260 çağrı,
# önbellek isabet oranı %0). 300 sn, pozitif sonuç önbelleğiyle aynı seviye.
_COST_NEGATIVE_TTL_SEC = env_num("BINANCE_COST_NEGATIVE_TTL_SEC", 120.0)
#: Bu TRY değerinin altındaki varlıklar için işlem geçmişi HİÇ sorgulanmaz.
#: Panelde zaten "50 TL altını gizle" var; toz bakiyeler için geçmiş taraması
#: ağırlık bütçesini boşa harcıyordu. 0 = kapalı (eski davranış).
# 2026-12-01 (Erkan): 50 TRY altındaki bakiyelerle HİÇ uğraşılmaz — maliyet,
# K/Z ve fiyat hesabı yapılmaz (env ile değiştirilebilir).
_COST_DUST_SKIP_TRY = env_num("BINANCE_COST_DUST_SKIP_TRY", 50.0)
# 2026-10-18 (Binance TR sayfası geç yükleniyor): TTL dolduktan sonra en çok bu kadar saniye "bayat" yanıt
# HEMEN döner ve arka planda tek-uçuş tazeleme başlar (stale-while-revalidate). Emir/dolum sonrası
# `_invalidate_positions_cache` kaydı düşürdüğü ve bakiye cache kimliği değiştiği için bayat yanıt
# yalnız zaman aşımında kullanılır; işlem sonrası her zaman taze çekilir.
_POSITIONS_STALE_MAX_SEC = 120.0
_positions_cache: dict[tuple[int, str], tuple[float, dict, object]] = {}
_positions_locks: dict[int, asyncio.Lock] = {}
_positions_gen: dict[int, int] = {}
_positions_refresh_tasks: dict[int, asyncio.Task] = {}


def _balance_cache_token(api_key: str):
    """Bakiye cache kaydının kimliği: emir/iptal/SL-TP yolları `invalidate_account_balance_cache`
    ile kaydı düşürünce kimlik değişir → pozisyon cache'i otomatik geçersiz olur."""
    try:
        from app import binance_tr_private as _btr

        return _btr._balance_cache.get((api_key or "")[:16])
    except Exception:
        return None


def _invalidate_positions_cache(user_id: int, *, cost: bool = True) -> None:
    """Kullanıcının pozisyon yanıtı + (cost=True ise) FIFO maliyet cache'ini düşürür (emir/dolum sonrası).

    2026-10-18: kullanıcı akışı olayları `cost=False` ile çağırır; maliyet yalnız dolan
    varlık için hedefli düşürülür (`_invalidate_after_user_event`)."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return
    _positions_gen[uid] = _positions_gen.get(uid, 0) + 1
    for key in [k for k in _positions_cache if k[0] == uid]:
        _positions_cache.pop(key, None)
    if cost:
        _invalidate_binance_cost_cache(uid)


def _positions_cache_entry_for_user(user_id: int):
    """Anahtar çözmeden ÖNCE kullanıcının geçerli (bakiye kimliği tutan) cache kaydı: (cache_key, kayıt) | None.
    Bakiye cache kimliği anahtar önekiyle (cache_key[1]) okunur; şifre çözmeye gerek yok."""
    for key, entry in list(_positions_cache.items()):
        if key[0] == user_id and entry[2] is _balance_cache_token(key[1]):
            return key, entry
    return None


@app.get("/api/binance/positions")
async def binance_positions(request: Request):
    """Binance TR sembol bakiyeleri + TRY değerleri (salt okunur, oturum açmış kullanıcı).

    "Pozisyon" burada açık emir değil, hesaptaki varlıklardır: her non-zero
    varlık için TRY piyasa fiyatı ({ASSET}TRY çifti, yoksa {ASSET}USDT × USDTTRY)
    bulunup TRY değeri hesaplanır.

    2026-10-17 (basit arayüz): 3 sn kullanıcı-başı yanıt cache'i + tek-uçuş kilidi;
    süre DEBUG'a yazılır.
    """
    import copy as _copy

    t0 = time.perf_counter()
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    user_id = int(user["id"])
    # 2026-10-18: cache isabeti anahtar çözmeden (ikinci kullanıcı sorgusu + Fernet) döner.
    hit = _positions_cache_entry_for_user(user_id)
    if hit and hit[1][0] > time.monotonic():
        logger.debug("binance_positions cache-hit user=%s %.1f ms", user_id, (time.perf_counter() - t0) * 1000)
        return _copy.deepcopy(hit[1][1])
    api_key, api_secret = await _decrypt_binance_creds(request, user=user)
    cache_key = (user_id, (api_key or "")[:16])
    cached = _positions_cache.get(cache_key)
    token_ok = bool(cached) and cached[2] is _balance_cache_token(api_key)
    if cached and token_ok and cached[0] > time.monotonic():
        logger.debug("binance_positions cache-hit user=%s %.1f ms", user_id, (time.perf_counter() - t0) * 1000)
        return _copy.deepcopy(cached[1])
    # 2026-10-18 stale-while-revalidate: zaman aşımı ≤ _POSITIONS_STALE_MAX_SEC ise bayat yanıt hemen döner.
    if cached and token_ok and cached[0] + _POSITIONS_STALE_MAX_SEC > time.monotonic():
        _schedule_positions_refresh(principal, user_id, api_key, api_secret, cache_key)
        logger.debug(
            "binance_positions stale-hit user=%s (%.0f sn bayat) %.1f ms",
            user_id,
            time.monotonic() - cached[0] + _POSITIONS_TTL_SEC,
            (time.perf_counter() - t0) * 1000,
        )
        return _copy.deepcopy(cached[1])
    payload = await _refresh_positions_cache(principal, user_id, api_key, api_secret, cache_key)
    logger.debug(
        "binance_positions cache-miss user=%s holdings=%d %.1f ms",
        user_id,
        len(payload.get("holdings") or []),
        (time.perf_counter() - t0) * 1000,
    )
    return _copy.deepcopy(payload)


async def _refresh_positions_cache(
    principal: dict, user_id: int, api_key: str, api_secret: str, cache_key: tuple
) -> dict:
    """Tek-uçuş kilit altında taze pozisyon yanıtı; kuşak değişmediyse cache'e yazar."""
    lock = _positions_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        cached = _positions_cache.get(cache_key)
        if cached and cached[0] > time.monotonic() and cached[2] is _balance_cache_token(api_key):
            return cached[1]
        gen = _positions_gen.get(user_id, 0)
        payload = await _binance_positions_uncached(principal, user_id, api_key, api_secret)
        if _positions_gen.get(user_id, 0) == gen:
            _positions_cache[cache_key] = (
                time.monotonic() + _POSITIONS_TTL_SEC,
                payload,
                _balance_cache_token(api_key),
            )
        return payload


def _schedule_positions_refresh(principal: dict, user_id: int, api_key: str, api_secret: str, cache_key: tuple) -> None:
    """Arka planda tek-uçuş tazeleme (bayat yanıt verildikten sonra). Hata yalnız loglanır."""
    task = _positions_refresh_tasks.get(user_id)
    if task is not None and not task.done():
        return

    async def _run():
        try:
            await _refresh_positions_cache(principal, user_id, api_key, api_secret, cache_key)
        except Exception as exc:  # noqa: BLE001 — arka plan tazeleme kullanıcıya hata döndürmez
            logger.info("binance_positions arka plan tazeleme user=%s: %s", user_id, exc)

    _positions_refresh_tasks[user_id] = asyncio.get_running_loop().create_task(_run())


async def _remember_seen_assets(username: str, assets: set[str]) -> None:
    """Görülen varlıkları kalıcı havuza ekler — YALNIZ küme değiştiyse yazar (arka plan)."""
    if not username or not assets:
        return
    try:
        seen = await _load_seen_binance_assets(username)
        if assets - seen:
            await _save_seen_binance_assets(username, seen | assets)
    except Exception as exc:  # noqa: BLE001 — havuz yazımı yanıtı bozmaz
        logger.debug("görülmüş varlık havuzu güncellenemedi (%s): %s", username, type(exc).__name__)


async def _binance_positions_uncached(principal: dict, user_id: int, api_key: str, api_secret: str) -> dict:
    # 2026-10-18: kullanıcı akışı ısıtma ile bakiye okuması paralel.
    stream_status, balances = await asyncio.gather(
        _ensure_binance_user_stream(user_id, api_key, api_secret),
        asyncio.to_thread(get_account_balance, api_key, api_secret),
        return_exceptions=True,
    )
    if isinstance(balances, asyncio.CancelledError):
        raise balances
    if isinstance(balances, BaseException):
        raise HTTPException(status_code=502, detail=f"Binance TR hesap bilgisi alınamadı: {balances}")
    if isinstance(stream_status, BaseException):
        stream_status = {"state": "unavailable", "connected": False, "last_error": type(stream_status).__name__}
    holdings: list[dict] = []
    held = []
    for b in balances:
        free = float(b.get("free", 0) or 0)
        locked = float(b.get("locked", 0) or 0)
        total = free + locked
        if total <= 0:
            continue
        asset = str(b.get("asset") or "").upper()
        if not asset:
            continue
        held.append({"asset": asset, "free": free, "locked": locked, "total": total})
    # Görülen varlıkları kalıcı havuza ekle (gün işlemleri sorgusu bunları tarar).
    # 2026-10-18: kritik yoldan çıkarıldı (arka plan; yalnız küme değiştiyse yazar).
    if held:
        _spawn_background(_remember_seen_assets(str(principal.get("username") or ""), {h["asset"] for h in held}))

    # Fiyat tablosu: her varlık için önce TRY, sonra USDT çifti (önce WS belleği, eksikler REST ≤50/istek).
    candidates: list[str] = []
    for h in held:
        if h["asset"] != "TRY":
            candidates.extend([f"{h['asset']}TRY", f"{h['asset']}USDT"])
    if any(h["asset"] == "USDT" for h in held):
        candidates.append("USDTTRY")

    now_ts = time.time()
    # Ağırlıklı ortalama alım maliyeti (FIFO, cache'li). TRY çifti yoksa USDT
    # maliyeti USDTTRY ile TRY'ye çevrilir.
    # PERFORMANS (2026-09-27): maliyet hesapları paralel dalgalar (sem 5) ile
    # hızlıca çözülür.
    _cost_sem = asyncio.Semaphore(5)
    usdt_box = {"usdt_try": 0.0}

    # Varlık başına TRY değeri (toz filtresi için) — fiyat adımından ÖNCE yok;
    # bu yüzden toz kontrolü _prices_then_costs içindeki değerle yapılır.
    price_map: dict[str, float] = {}

    async def _cost_for(h: dict):
        if h["asset"] == "TRY":
            return None
        if h.get("dust"):
            # 2026-12-01 (Erkan): eşiğin altındaki bakiyeler için HİÇBİR hesap
            # yapılmaz (geçmiş sorgusu, maliyet, K/Z). Ayrıca tekrar fiyat
            # çekilmez; değer zaten toz sayıldı.
            return {"avg_price": None, "quote": "TRY", "dust_skipped": True}
        if _COST_DUST_SKIP_TRY > 0:
            # Toz varlık: geçmiş sorgusu yapmadan "maliyet yok" dön ve uzun süre önbelle.
            px = price_map.get(f"{h['asset']}TRY") or price_map.get(f"{h['asset']}USDT") or 0.0
            if px > 0 and float(h.get("total") or 0) * float(px) < _COST_DUST_SKIP_TRY:
                info = {"avg_price": None, "quote": "TRY", "dust_skipped": True}
                _binance_cost_cache[(user_id, h["asset"])] = (now_ts + _COST_NEGATIVE_TTL_SEC, info)
                return info
        sym = h.get("_cost_symbol") or f"{h['asset']}TRY"
        async with _cost_sem:
            try:
                info = await asyncio.to_thread(
                    _avg_buy_cost,
                    user_id,
                    api_key,
                    api_secret,
                    h["asset"],
                    sym,
                    now_ts,
                    h["total"],
                    usdt_box["usdt_try"],
                )
                # 2026-10-17 (basit arayüz): maliyet bulunamadıysa (geçici hata / geçmiş yok)
                # 300 sn değil kısa süre cache'le → "Giriş: —" uzun süre takılı kalmaz.
                if not (info and info.get("avg_price")):
                    _binance_cost_cache[(user_id, h["asset"])] = (now_ts + _COST_NEGATIVE_TTL_SEC, info or {})
                    # 2026-12-01: "ALIŞ MALİYETİ —" şikâyeti. Sessiz kalırsa nedeni
                    # bilinemiyor; hangi varlık/sembolde geçmiş gelmedi görünsün.
                    logger.warning(
                        "maliyet yok | varlık=%s adet=%s değer_try=%.2f semboller=%s",
                        h["asset"],
                        h.get("total"),
                        float(h.get("total") or 0)
                        * float(price_map.get(f"{h['asset']}TRY") or price_map.get(f"{h['asset']}USDT") or 0.0),
                        sym,
                    )
                return info
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "maliyet hatası | varlık=%s sembol=%s hata=%s: %s", h["asset"], sym, type(exc).__name__, exc
                )
                return None

    async def _prices_then_costs():
        # Maliyet, fiyat adımının seçtiği çifte (TRY/USDT) ve USDTTRY kuruna bağlı → zincir;
        # açık emir sorgusu bu zincirle PARALEL koşar (2026-10-18).
        price_by_symbol = await _prices_for_symbols(candidates, warn=True)
        price_map.update({str(k).upper(): float(v or 0.0) for k, v in price_by_symbol.items()})
        usdt_try = price_by_symbol.get("USDTTRY", 0.0)
        usdt_box["usdt_try"] = usdt_try
        for h in held:
            asset = h["asset"]
            if asset == "TRY":
                price_try = 1.0
                symbol_concat = None
            elif price_by_symbol.get(f"{asset}TRY"):
                price_try = price_by_symbol[f"{asset}TRY"]
                symbol_concat = f"{asset}TRY"
            elif price_by_symbol.get(f"{asset}USDT") and usdt_try:
                price_try = price_by_symbol[f"{asset}USDT"] * usdt_try
                symbol_concat = f"{asset}USDT"
            else:
                price_try = None
                symbol_concat = None
            h["price_try"] = price_try
            deger = round(h["total"] * price_try, 2) if price_try is not None else None
            # 2026-12-01 (Erkan): 50 TRY altı bakiyeler TOZ sayılır — maliyet ve
            # K/Z hesaplanmaz, toplamlara sokulmaz. Eskiden yalnız maliyet
            # sorgusu atlanıyordu; fiyat/değer/K-Z yine hesaplanıyordu.
            toz = _COST_DUST_SKIP_TRY > 0 and deger is not None and deger < _COST_DUST_SKIP_TRY and asset != "TRY"
            h["dust"] = toz
            if toz:
                h["value_try"] = None
                h["price_try"] = None
            else:
                h["value_try"] = deger
            h["_cost_symbol"] = symbol_concat
            holdings.append(h)
        costs = await asyncio.gather(*[_cost_for(h) for h in held]) if held else []
        return usdt_try, costs

    async def _open_orders_for_held():
        # Açık emirleri çekip varlıklara iliştir (SL / TP takibi ve koruma durumu)
        try:
            cand_syms = [f"{h['asset']}_TRY" for h in held] + [f"{h['asset']}_USDT" for h in held]
            return await asyncio.to_thread(get_open_orders, api_key, api_secret, "", cand_syms)
        except Exception as exc:
            logger.info("Pozisyonlara açık emirler iliştirilemedi: %s", exc)
            return []

    (usdt_try, costs), open_orders = await asyncio.gather(_prices_then_costs(), _open_orders_for_held())
    for h, cost in zip(held, costs):
        if h.get("dust"):
            # Toz bakiye: maliyet, K/Z, yüzde — hiçbiri hesaplanmaz.
            h["avg_cost_try"] = None
            h["pnl_try"] = None
            h["pnl_pct"] = None
            h.pop("_cost_symbol", None)
            continue
        price_try = h.get("price_try")
        avg_cost_try = None
        if cost and cost.get("avg_price"):
            quote = cost.get("quote", "TRY")
            if quote == "TRY":
                avg_cost_try = cost["avg_price"]
            elif quote == "USDT" and usdt_try:
                avg_cost_try = cost["avg_price"] * usdt_try
        h["avg_cost_try"] = round(avg_cost_try, 8) if avg_cost_try else None
        if avg_cost_try and price_try:
            pnl_try = (price_try - avg_cost_try) * h["total"]
            h["pnl_try"] = round(pnl_try, 2)
            h["pnl_pct"] = round((price_try - avg_cost_try) / avg_cost_try * 100, 2)
        else:
            h["pnl_try"] = None
            h["pnl_pct"] = None
        h.pop("_cost_symbol", None)

    orders_by_asset: dict[str, list[dict]] = {}
    for o in open_orders:
        sym = (o.get("symbol") or "").upper().replace("_", "")
        for h in holdings:
            asset = h["asset"]
            if sym.startswith(asset) and sym in (f"{asset}TRY", f"{asset}USDT"):
                orders_by_asset.setdefault(asset, []).append(o)
                break

    for h in holdings:
        asset = h["asset"]
        asset_orders = orders_by_asset.get(asset, [])
        h["active_orders"] = asset_orders
        h["has_active_order"] = len(asset_orders) > 0
        sl_order = next((o for o in asset_orders if float(o.get("stopPrice") or 0) > 0), None)
        tp_order = next(
            (
                o
                for o in asset_orders
                if (o.get("side") in ("SELL", 1, "1"))
                and float(o.get("price") or 0) > 0
                and float(o.get("stopPrice") or 0) == 0
            ),
            None,
        )
        h["active_sl_price"] = float(sl_order.get("stopPrice")) if sl_order else None
        h["active_tp_price"] = float(tp_order.get("price")) if tp_order else None

    holdings.sort(key=lambda h: (h["value_try"] is None, -(h["value_try"] or 0)))
    non_zero_balances = [b for b in balances if float(b.get("free", 0) or 0) > 0 or float(b.get("locked", 0) or 0) > 0]
    return {
        "holdings": holdings,
        "balances": non_zero_balances,
        "total_value_try": round(sum(h["value_try"] or 0 for h in holdings), 2),
        "user_stream": stream_status,
    }


def _avg_buy_cost(
    user_id: int,
    api_key: str,
    api_secret: str,
    asset: str,
    symbol_concat: str,
    now: float,
    total_qty: float = 0.0,
    usdt_try: float = 0.0,
) -> dict | None:
    """Elde tutulan miktarın ortalama alış maliyeti (FIFO + Bakiye dengelemesi, 300 sn cache).

    1. Hem {ASSET}TRY hem {ASSET}USDT işlem geçmişi taranır (USDT işlemleri USDTTRY kuruyla TRY'ye çevrilir).
    2. FIFO kuyruğunda kronolojik alış ve satışlar eşleştirilir.
    3. Elde kalan FIFO lotları varsa ve bakiye ile tutarlıysa bunların ağırlıklı ortalaması alınır.
    4. KRİTİK GÜVENCE: Eğer geçmişteki kısmi satışlar, transferler/yatırmalar veya 1000 işlem sınırından
       dolayı FIFO kuyruğu boşalmışsa (held_qty <= 0), kullanıcının elindeki bakiyeyi (total_qty)
       karşılayan en son gerçekleşen alış(lar)ın VWAP'ı (last_buys fallback) hesaplanır.
       Böylece hesabında coin olan kullanıcı ASLA "Giriş: —" görmez.

    ÇOK KULLANICILI: cache anahtarı (user_id, asset) — kullanıcılar birbirini etkilemez.
    """
    cached = _binance_cost_cache.get((user_id, asset))
    if cached and cached[0] > now:
        return cached[1]
    info: dict = {"avg_price": None, "quote": "TRY"}
    try:
        symbols_to_query = []
        if symbol_concat:
            symbols_to_query.append(symbol_concat.upper().replace("_", ""))
        for s in (f"{asset}TRY", f"{asset}USDT"):
            if s not in symbols_to_query:
                symbols_to_query.append(s)

        raw_trades: list[dict] = []
        for sym in symbols_to_query:
            try:
                part = get_trade_history(api_key, api_secret, sym, None, None, 1000, 0)
                if isinstance(part, list) and part:
                    for t in part:
                        t["_query_symbol"] = sym
                    raw_trades.extend(part)
            except Exception as e:
                logger.warning("Binance TR %s trade geçmişi okunamadı: %s: %s", sym, type(e).__name__, e)
            if raw_trades:
                break

        chronological = sorted(
            raw_trades,
            key=lambda t: (float(t.get("time") or 0), int(t.get("id") or 0)),
        )

        fifo: list[tuple[float, float]] = []  # (price_try, qty)
        all_buys: list[tuple[float, float, float]] = []  # (price_try, qty, time)

        for t in chronological:
            try:
                t_qty = float(t.get("qty") or 0)
                t_price = float(t.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if t_qty <= 0 or t_price <= 0:
                continue

            sym = str(t.get("_query_symbol") or t.get("symbol") or "").upper().replace("_", "")
            is_usdt = sym.endswith("USDT")
            rate = usdt_try if (is_usdt and usdt_try > 0) else 1.0
            price_try = t_price * rate

            raw_buyer = t.get("isBuyer")
            is_buyer = (
                raw_buyer is True
                or raw_buyer == 1
                or (isinstance(raw_buyer, str) and raw_buyer.strip().lower() in ("1", "true", "buy"))
            )

            if is_buyer:
                fifo.append((price_try, t_qty))
                all_buys.append((price_try, t_qty, float(t.get("time") or 0)))
            else:
                remaining = t_qty
                while remaining > 1e-12 and fifo:
                    lot_p, lot_q = fifo[0]
                    if lot_q <= remaining:
                        remaining -= lot_q
                        fifo.pop(0)
                    else:
                        fifo[0] = (lot_p, lot_q - remaining)
                        remaining = 0.0

        held_qty = sum(q for _, q in fifo)
        avg_price_try = None

        # 1. Adım: FIFO kuyruğu pozitif ve bakiye ile makul oranda uyumlu
        if held_qty > 1e-12 and (total_qty <= 0 or held_qty >= total_qty * 0.2):
            accum_qty = 0.0
            accum_cost = 0.0
            for p, q in reversed(fifo):
                take = min(q, max(0.0, total_qty - accum_qty)) if total_qty > 0 else q
                if take > 0:
                    accum_qty += take
                    accum_cost += p * take
                if total_qty > 0 and accum_qty >= total_qty - 1e-12:
                    break
            if accum_qty > 1e-12:
                avg_price_try = accum_cost / accum_qty

        # 2. Adım (Fallback) — AĞIRLIKLI ORTALAMA, "son alış" DEĞİL.
        # 2026-12-01 (Erkan): aynı sembolden iki kez farklı fiyattan alınca K/Z
        # SON ALIŞA göre çıkıyordu. Sebep: bu adım en YENİ alışlardan başlayıp
        # bakiye dolunca DURUYORDU; bakiye tek lotla karşılanınca maliyet = son
        # alış fiyatı oluyordu. Artık açık miktarın maliyeti TÜM alışların
        # ağırlıklı ortalamasıdır (sum(adet×fiyat)/sum(adet)).
        # Not: kısmi satış sonrası bu, satılan lotları da içerebilir; FIFO'nun
        # kullanılabildiği durumlarda (1. adım) FIFO kalanı esas alınır.
        if (avg_price_try is None or avg_price_try <= 0) and all_buys:
            total_buy_q = sum(q for _, q, _ in all_buys)
            if total_buy_q > 1e-12:
                avg_price_try = sum(p * q for p, q, _ in all_buys) / total_buy_q
                info["cost_mode"] = "vwap_all"

        if avg_price_try and avg_price_try > 0:
            info["avg_price"] = avg_price_try
            info["quote"] = "TRY"
            info["held_quantity"] = held_qty if held_qty > 0 else total_qty
            info.setdefault("cost_mode", "fifo")
    except Exception as exc:
        logger.warning("Binance TR alım geçmişi okunamadı (%s): %s", asset, exc)
    _binance_cost_cache[(user_id, asset)] = (now + 300.0, info)
    return info


@app.post("/api/binance/sell")
async def binance_sell(payload: dict, request: Request):
    """Kullanıcı onaylı MARKET SELL (oturum açmış kullanıcı, gerçek emir).

    Gövde: {"asset": "BTC", "quantity": 0.01 | null}. quantity yok/boşsa
    varlığın satılabilir (free) tamamı satılır. Miktar sembolün LOT_SIZE
    stepSize'ına aşağı yuvarlanır; min lot altı reddedilir. Sembol sırasıyla
    {ASSET}_TRY, {ASSET}_USDT çiftlerinden mevcut olanıdır.
    """
    principal, user = await _require_live_user(
        request,
        "Gerçek satış kapalı — Ayarlar > Binance TR API > 'GERÇEK SATIŞ' anahtarını aç veya sunucuda ENABLE_REAL_BINANCE_SELL=1 tanımla",
        "Gerçek Binance satışı sunucu tarafında ENABLE_REAL_BINANCE_SELL=1 ile kapatılmış (env override)",
    )
    if str(payload.get("confirmation") or "").strip().upper() != "REAL_SELL":
        raise HTTPException(status_code=422, detail="REAL_SELL onayı gerekli")
    api_key, api_secret = await _decrypt_binance_creds(request, user=user)
    asset = str(payload.get("asset") or "").upper().strip()
    if not asset or asset == "TRY":
        raise HTTPException(status_code=422, detail="Geçersiz varlık")
    try:
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR hesap bilgisi alınamadı: {exc}")
    row = next((b for b in balances if str(b.get("asset") or "").upper() == asset), None)
    free = float(row.get("free", 0) or 0) if row else 0.0
    if free <= 0:
        raise HTTPException(status_code=422, detail=f"{asset} için satılabilir (boşta) bakiye yok")

    requested = payload.get("quantity")
    try:
        qty = free if requested in (None, "", "all") else float(requested)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Geçersiz miktar")
    if not (qty > 0):
        raise HTTPException(status_code=422, detail="Geçersiz miktar")
    qty = min(qty, free)

    symbol_u, filters = None, None
    for quote in ("TRY", "USDT"):
        cand = f"{asset}_{quote}"
        f = await asyncio.to_thread(get_symbol_filters, api_key, api_secret, cand)
        if f:
            symbol_u, filters = cand, f
            break
    if not symbol_u:
        raise HTTPException(status_code=422, detail=f"{asset} için satış çifti bulunamadı (TRY/USDT)")

    step = float((filters or {}).get("step_size") or 0)
    min_qty = float((filters or {}).get("min_qty") or 0)
    if step > 0:
        qty = floor_to_step(qty, step)  # 2026-10-18: Decimal-kesin (float kayması yok)
    qty = float(f"{qty:.8f}")
    if qty <= 0 or qty < min_qty:
        raise HTTPException(status_code=422, detail=f"Miktar minimum lotun altında (min {min_qty or 'bilinmiyor'})")

    try:
        cid = await order_requests.begin(
            int(user["id"]), payload.get("client_order_id"), symbol_u, {"kind": "sell", "asset": asset, "quantity": qty}
        )
    except order_requests.Replay as rp:
        return _order_replay_response(rp)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    try:
        result = await asyncio.to_thread(place_market_sell, api_key, api_secret, symbol_u, qty, None, cid)
    except BinanceTrPartialFillError as exc:
        # P1-8 (2026-10-07): kısmi dolum BİR HATA DEĞİLDİR — emir borsada kabul
        # edilmiş ve `executed_qty` kadar dolmuştur. Eskiden bu istisna genel
        # `except Exception` ile "Satış emri gönderilemedi" 502'sine dönüşüyor,
        # `.result`/`remaining_qty` atılıyor ve satılan kısım kullanıcıya hiç
        # bildirilmiyordu (maliyet cache'i de geçersiz kılınmıyordu). Artık kalan
        # miktar tek bir MARKET SELL ile mutabık kılınır ve GERÇEK dolum raporlanır.
        result = dict(exc.result or {})
        try:
            reco = await asyncio.to_thread(
                reconcile_sell_fill,
                result,
                symbol_u,
                float(qty),
                None,
                (filters or {}).get("step_size"),
                exc.result.get("client_order_id") if isinstance(exc.result, dict) else None,
                api_key,
                api_secret,
            )
            result["reconcile"] = reco
            result["remaining_qty"] = reco.get("remaining_qty", exc.remaining_qty)
            result["dust_remaining"] = bool(reco.get("dust_remaining"))
        except Exception as reco_exc:  # pragma: no cover - mutabakat best-effort
            logger.error("Kısmi satış mutabakatı başarısız (%s): %s", symbol_u, reco_exc)
            result["remaining_qty"] = exc.remaining_qty
        result["partial"] = True
        logger.warning(
            "Binance TR SATIŞ kısmi doldu: %s istenen=%s dolan=%s kalan=%s",
            symbol_u,
            exc.requested_qty,
            exc.executed_qty,
            result.get("remaining_qty"),
        )
    except Exception as exc:
        await order_requests.fail(int(user["id"]), cid, str(exc), isinstance(exc, BinanceTrAmbiguousOrderError))
        # 2026-10-17: borsanın KESİN reddi (API hata zarfı, ör. 3703 Invalid client ID) 400 döner;
        # 502 istemcide "durum belirsiz" sayılıp aynı kimlik kilitleniyordu. Belirsiz/ağ hataları 502 kalır.
        raise HTTPException(status_code=_order_reject_status(exc), detail=f"Satış emri gönderilemedi: {exc}")
    await order_requests.complete(int(user["id"]), cid, result)
    # PERFORMANS (2026-09-27): TTL uzatılan FIFO maliyet cache'ini emir sonrası
    # tazele — satış FIFO kuyruğunu değiştirir, eski maliyet yanlış PnL üretir.
    _invalidate_positions_cache(int(user["id"]))
    _actor, _actor_role = _session_identity(request)
    await log_user_action(
        _actor,
        _actor_role,
        "trade",
        "BINANCE_TR_SELL",
        target=asset,
        details={"asset": asset, **result},
        request=request,
    )
    return {"ok": True, **result}


@app.post("/api/binance/watch")
async def binance_watch(payload: dict, request: Request):
    """Alım dialogu için sembolü 120 sn'liğine WS fiyat akışına ekle (public fiyat).

    Gövde: {"symbol": "BTC"} — base varlık. Dialog açıkken frontend 60 sn'de
    bir yeniler; TTL dolunca akıştan düşer. TRY bakiyesi tick loop'ta zaten var.
    """
    _require_user(request)
    base = str(payload.get("symbol") or "").upper().strip()
    if not base or base == "TRY":
        raise HTTPException(status_code=422, detail="Geçersiz sembol")
    now_ts = time.monotonic()
    expires = now_ts + 120.0
    for key in [k for k, v in _binance_extra_watch.items() if v <= now_ts]:
        del _binance_extra_watch[key]
    _binance_extra_watch[base] = expires
    return {"ok": True, "symbol": base, "ttl_sec": 120}


@app.post("/api/binance/buy")
async def binance_buy(payload: dict, request: Request):
    """Kullanıcı onaylı MARKET BUY — harcanacak TRY tutarıyla (oturum açmış kullanıcı, gerçek emir).

    Gövde: {"asset": "BTC", "amount_try": 500, "confirmation": "REAL_BUY",
    "notify": true}.
    Sembol: {ASSET}_TRY öncelikli, yoksa {ASSET}_USDT (USDT bakiyesinden
    değil — USDT çifti seçildiyse tutar USDT cinsinden harcanır). Doküman
    hizalı: MARKET alış quoteOrderQty ile gönderilir. Başarılı cevapta
    emir no + (proxy taşıyorsa) doldurma ortalaması döner.
    notify=true ise Ayarlar > Bildirim Ayarları'nda seçili kullanıcılara
    "{kullanıcı} {SEMBOLOLUŞUR} sembolünde {fiyat} fiyatla pozisyon açtı"
    push'u gider (tutar/miktar YOK — yalnız sembol + fiyat).
    """
    principal, user = await _require_live_user(
        request,
        "Gerçek işlem kapalı — Ayarlar > Binance TR API > 'GERÇEK SATIŞ' anahtarını aç veya sunucuda ENABLE_REAL_BINANCE_SELL=1 tanımla",
        "Gerçek Binance işlemleri sunucu tarafında ENABLE_REAL_BINANCE_SELL=1 ile kapatılmış (env override)",
    )
    if str(payload.get("confirmation") or "").strip().upper() != "REAL_BUY":
        raise HTTPException(status_code=422, detail="REAL_BUY onayı gerekli")
    api_key, api_secret = await _decrypt_binance_creds(request, user=user)
    asset = str(payload.get("asset") or "").upper().strip()
    if not asset or asset == "TRY":
        raise HTTPException(status_code=422, detail="Geçersiz varlık")
    try:
        amount = float(payload.get("amount_try"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Geçersiz tutar")
    if not (amount > 0):
        raise HTTPException(status_code=422, detail="Geçersiz tutar")

    symbol_u, filters = None, None
    for quote in ("TRY", "USDT"):
        cand = f"{asset}_{quote}"
        f = await asyncio.to_thread(get_symbol_filters, api_key, api_secret, cand)
        if f:
            symbol_u, filters = cand, f
            break
    if not symbol_u:
        raise HTTPException(status_code=422, detail=f"{asset} için alım çifti bulunamadı (TRY/USDT)")

    quote_asset = str((filters or {}).get("quote_asset") or symbol_u.rsplit("_", 1)[-1])
    quote_qty = float(f"{amount:.2f}")
    min_notional = float((filters or {}).get("min_notional") or 0)
    if quote_asset == "TRY":
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
        try_row = next((b for b in balances if str(b.get("asset") or "").upper() == "TRY"), None)
        try_free = float(try_row.get("free", 0) or 0) if try_row else 0.0
        if quote_qty > try_free + 1e-9:
            raise HTTPException(status_code=422, detail=f"TRY bakiyesi yetersiz (boşta ₺{try_free:.2f})")
    if quote_asset == "USDT":
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
        usdt_row = next((b for b in balances if str(b.get("asset") or "").upper() == "USDT"), None)
        usdt_free = float(usdt_row.get("free", 0) or 0) if usdt_row else 0.0
        if quote_qty > usdt_free + 1e-9:
            raise HTTPException(status_code=422, detail=f"USDT bakiyesi yetersiz (boşta {usdt_free:.2f} USDT)")

    try:
        cid = await order_requests.begin(
            int(user["id"]),
            payload.get("client_order_id"),
            symbol_u,
            {"kind": "buy", "asset": asset, "amount_try": quote_qty},
        )
    except order_requests.Replay as rp:
        return _order_replay_response(rp)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    try:
        result = await asyncio.to_thread(
            place_market_buy,
            api_key,
            api_secret,
            symbol_u,
            quote_qty,
            min_notional if quote_asset != "USDT" else None,
            cid,
        )
    except Exception as exc:
        await order_requests.fail(int(user["id"]), cid, str(exc), isinstance(exc, BinanceTrAmbiguousOrderError))
        raise HTTPException(status_code=_order_reject_status(exc), detail=f"Alım emri gönderilemedi: {exc}")
    await order_requests.complete(int(user["id"]), cid, result)
    # PERFORMANS (2026-09-27): alım yeni FIFO lotu ekler → maliyet cache'i tazele.
    _invalidate_positions_cache(int(user["id"]))
    _actor, _actor_role = _session_identity(request)
    await log_user_action(
        _actor,
        _actor_role,
        "trade",
        "BINANCE_TR_BUY",
        target=asset,
        details={"asset": asset, **result},
        request=request,
    )
    notify_requested = bool(payload.get("notify"))
    if notify_requested:
        # Push emir yanıtını GECİKTİRMEZ: arka planda gönderilir (hata yalnız loglanır).
        _spawn_background(_send_admin_trade_push(str(principal.get("username") or ""), symbol_u, result))
    return {"ok": True, "notify": {"queued": True} if notify_requested else None, **result}


_BACKGROUND_TASKS: set = set()


def _spawn_background(coro) -> None:
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


async def _send_admin_trade_push(username: str, symbol_u: str, result: dict) -> None:
    try:
        recipients = _parse_recipients(await database.get_llm_setting(ADMIN_TRADE_NOTIFY_RECIPIENTS_KEY, "[]"))
        if not recipients:
            return
        try:
            price = float(result.get("avg_price") or 0) or None
        except (TypeError, ValueError):
            price = None
        price_txt = _fmt_tr_price(price) if price else "—"
        await alerting.deliver_web_push(
            f"{username} kullanıcısı {str(symbol_u).replace('_', '')} sembolünde {price_txt} fiyatla pozisyon açtı",
            title="Scalper Agent · İşlem Bildirimi",
            url="/binance-tr",
            tag="admin-trade",
            extra={"source": "admin_real_buy", "symbol": symbol_u},
            usernames=recipients,
        )
    except Exception as notify_exc:
        # Bildirim arızası başarılı emri BOZMAMALI; yalnız loglanır.
        logger.warning("Admin işlem bildirimi gönderilemedi: %s", notify_exc)


def _order_reject_status(exc: Exception) -> int:
    """Emir POST istisnası → HTTP durumu. Borsanın kesin reddi (API hata zarfı, geçici değil) 400:
    istemci kimliği sıfırlayıp yeni istek olarak gönderebilir. Belirsiz (zaman aşımı/5xx/bozuk yanıt) 502."""
    if (
        isinstance(exc, BinanceTrApiError)
        and not isinstance(exc, BinanceTrAmbiguousOrderError)
        and not exc.is_transient
    ):
        return 400
    return 502


def _order_replay_response(rp):
    """Aynı client_order_id ile gelen yinelenen al/sat isteği: gerçek emir gönderilmez."""
    if rp.stored:
        return {"ok": True, **rp.stored, "idempotent_replay": True}
    from fastapi.responses import JSONResponse

    if rp.status == order_requests.FAILED:
        detail = "Bu emir borsa tarafından reddedilmişti. Bilgileri düzeltip yeni bir istek olarak gönderebilirsiniz."
    else:
        detail = (
            "Bu emir daha önce gönderildi ve sonucu henüz belli değil. Tekrar göndermeyin; "
            "açık emirler ve işlem geçmişinden kontrol edin."
        )
    return JSONResponse(status_code=202, content={"ok": False, "status": rp.status, "detail": detail})


def _fmt_tr_price(value: float) -> str:
    """0.72 → '0,72' (Türkçe ondalık virgül; sondaki sıfırlar atılır)."""
    text = f"{float(value):.8f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


@app.post("/api/binance/order")
async def binance_order(payload: dict, request: Request):
    """Açık gerçek hesap onayıyla spot emir gönderir; belirsiz sonucu tekrar etmez."""
    principal, user = await _require_live_user(
        request,
        "Gerçek Binance emirleri kapalı — Ayarlar > Binance TR API bölümünden açın",
        "Gerçek Binance emirleri sunucu yapılandırmasında kapalı",
    )
    if str(payload.get("confirmation") or "") != "REAL_ORDER":
        raise HTTPException(status_code=422, detail="REAL_ORDER onayı gerekli")
    api_key, api_secret = await _decrypt_binance_creds(request, user=user)
    symbol = str(payload.get("symbol") or "").upper().strip().replace("/", "").replace(" ", "")
    side = str(payload.get("side") or "").upper().strip()
    order_type = str(payload.get("type") or "").upper().strip()
    if not symbol or side not in ("BUY", "SELL"):
        raise HTTPException(status_code=422, detail="Geçerli symbol ve BUY/SELL side gerekli")
    # Emir öncesi kullanılabilir spot bakiyeyi taze oku; exchange yine nihai
    # doğrulamayı yapar. Kilitli varlıklar harcanabilir bakiye sayılmaz.
    filters = await asyncio.to_thread(get_symbol_filters, api_key, api_secret, symbol.replace("/", "").replace("_", ""))
    if not filters:
        raise HTTPException(status_code=422, detail="Binance TR sembolü bulunamadı")
    quote_asset = str(filters.get("quote_asset") or "").upper()
    base_asset = symbol.replace("_", "").replace("/", "")
    if quote_asset and base_asset.endswith(quote_asset):
        base_asset = base_asset[: -len(quote_asset)]
    else:
        base_asset = ""
    try:
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret, True)
        balance_map = {str(row.get("asset") or "").upper(): float(row.get("free") or 0) for row in balances}
        if side == "SELL":
            needed = float(payload.get("quantity") or 0)
            if not base_asset or needed <= 0 or needed > balance_map.get(base_asset, 0) + 1e-12:
                raise HTTPException(status_code=422, detail=f"Satılabilir {base_asset or 'varlık'} bakiyesi yetersiz")
        elif order_type == "MARKET" and payload.get("quote_order_qty") is not None:
            needed = float(payload.get("quote_order_qty") or 0)
            if needed <= 0 or needed > balance_map.get(quote_asset, 0) + 1e-8:
                raise HTTPException(status_code=422, detail=f"Kullanılabilir {quote_asset} bakiyesi yetersiz")
        elif payload.get("quantity") is not None:
            px = float(payload.get("price") or payload.get("stop_limit_price") or 0)
            if order_type == "MARKET" and px <= 0:
                try:
                    ticker = await binance_tr_public.ticker_price([symbol.replace("_", "").replace("/", "")])
                    px = float((ticker[0] or {}).get("price") or 0) if ticker else 0
                except Exception:
                    px = 0
            needed = float(payload.get("quantity") or 0) * px
            if px <= 0 or needed > balance_map.get(quote_asset, 0) + 1e-8:
                raise HTTPException(status_code=422, detail=f"Kullanılabilir {quote_asset} bakiyesi yetersiz")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Emir öncesi bakiye doğrulanamadı: {exc}")
    try:
        result = await asyncio.to_thread(
            place_spot_order,
            api_key,
            api_secret,
            symbol,
            side,
            order_type,
            quantity=payload.get("quantity"),
            quote_order_qty=payload.get("quote_order_qty"),
            price=payload.get("price"),
            stop_price=payload.get("stop_price"),
            stop_limit_price=payload.get("stop_limit_price"),
            # UI'nin onay penceresinde ürettiği idempotency anahtarı; aynı kimlikle
            # 10 dk içinde tekrar gelen istek borsaya ikinci kez gitmez.
            client_order_id=payload.get("client_order_id"),
        )
    except BinanceTrAmbiguousOrderError as exc:
        _actor, _actor_role = _session_identity(request)
        await log_user_action(
            _actor,
            _actor_role,
            "trade",
            "BINANCE_TR_ORDER_UNKNOWN",
            target=exc.symbol,
            details={
                "symbol": exc.symbol,
                "side": side,
                "type": order_type,
                "client_id": exc.client_order_id,
                "outcome": "unknown; no retry",
            },
            request=request,
        )
        return JSONResponse(
            status_code=202,
            content={
                "ok": False,
                "status": "UNKNOWN",
                "message": "Emir sonucu belirsiz. Çift emir riskini önlemek için tekrar gönderilmedi; durumu client_id ile sorgulayın.",
                "symbol": exc.symbol,
                "client_id": exc.client_order_id,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR emri gönderilemedi: {exc}")
    _invalidate_positions_cache(int(user["id"]))  # 2026-10-17 (basit arayüz)
    _actor, _actor_role = _session_identity(request)
    # Emir yanıtında olabilecek hassas olmayan, sınırlı alanları audit'e yaz.
    await log_user_action(
        _actor,
        _actor_role,
        "trade",
        "BINANCE_TR_ORDER_SUBMITTED",
        target=result.get("symbol"),
        details={
            "symbol": result.get("symbol"),
            "side": side,
            "type": order_type,
            "order_id": result.get("order_id"),
            "client_id": result.get("client_id"),
            "status": result.get("status"),
        },
        request=request,
    )
    return {"ok": True, "status": result.get("status") or "SUBMITTED", **result}


@app.get("/api/binance/order-status")
async def binance_order_status(request: Request, symbol: str, client_id: str = "", order_id: str = ""):
    """Emir durumunu orderId veya clientId ile sorgular; kullanıcı anahtarından çıkarılır."""
    _require_user(request)
    if bool(client_id) == bool(order_id):
        raise HTTPException(status_code=422, detail="client_id veya order_id alanlarından yalnız biri gerekli")
    api_key, api_secret = await _decrypt_binance_creds(request)
    try:
        order = await asyncio.to_thread(
            get_order_detail, api_key, api_secret, symbol, client_id=client_id or None, order_id=order_id or None
        )
        return {"ok": True, "order": order}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Emir durumu alınamadı: {exc}")


@app.get("/api/binance/open-orders")
async def binance_open_orders(request: Request, symbol: str = ""):
    """Binance TR açık/bekleyen emirler listesi (oturum açmış kullanıcı)."""
    principal = _require_user(request)
    api_key, api_secret = await _decrypt_binance_creds(request)
    try:
        username = str(principal.get("username") or "").strip()
        seen = await _load_seen_binance_assets(username) if username else set()
        cands = [f"{a}_TRY" for a in seen] + [f"{a}_USDT" for a in seen] if seen else None
        orders = await asyncio.to_thread(get_open_orders, api_key, api_secret, symbol, cands)
        return {"ok": True, "orders": orders, "count": len(orders)}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Açık emirler alınamadı: {exc}")


# ---------------------------------------------------------------------------
# TRAILING KORUMASI (gerçek hesap) — 2026-11-30
#
# Binance TR spot API'sinde yerleşik trailing-stop YOK. Pozisyon mevcut OCO
# (TP+SL) ile korunur; kullanıcı butona bastığında tepe fiyat izlenir ve fiyat
# tepeden `giveback_pct` kadar geri çekilirse OCO iptal edilip MARKET SELL
# gönderilir. Kâr `arm_profit_pct` eşiğine ulaşmadan tetik yok.
# ---------------------------------------------------------------------------
TRAILING_GUARD_INTERVAL_SEC = 5.0


async def _binance_creds_for_user_id(user_id: int) -> tuple[str, str]:
    """Kullanıcının Binance anahtarlarını istek nesnesi OLMADAN çöz (döngü için)."""
    keys = await database.get_user_binance_keys(int(user_id))
    if not (keys and keys.get("api_key_encrypted") and keys.get("api_secret_encrypted")):
        raise RuntimeError("Binance API anahtarları yapılandırılmamış")
    api_key = llm_analysis.decrypt_key(
        keys["api_key_encrypted"], primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
    )
    api_secret = llm_analysis.decrypt_key(
        keys["api_secret_encrypted"], primary_env="BINANCE_ENCRYPTION_KEY", fallback_env="LLM_ENCRYPTION_KEY"
    )
    return api_key, api_secret


async def _trailing_atr_pct(symbol_u: str, timeframe: str = "15m") -> float | None:
    """Sembolün ATR/fiyat oranı (YÜZDE: %5,12 için 5.12).

    Trailing geri çekilme eşiği buradan türetilir: ATR'si %5 olan sembolde sabit
    %35 eşik tepe 16,64 iken tetiği 10,82'ye koyuyordu (hiç korumuyordu).
    """
    try:
        rows = await asyncio.to_thread(lambda: None)
    except Exception:
        rows = None
    try:
        rows = await fetch_klines(symbol_u, timeframe, limit=40)
    except Exception as exc:
        logger.debug("trailing ATR okunamadı (%s): %s", symbol_u, exc)
        return None
    if not rows or len(rows) < 6:
        return None
    trs = []
    for i in range(1, len(rows)):
        try:
            high = float(rows[i][2])
            low = float(rows[i][3])
            prev_close = float(rows[i - 1][4])
        except (TypeError, ValueError, IndexError):
            continue
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    if not trs:
        return None
    try:
        last_close = float(rows[-1][4])
    except (TypeError, ValueError, IndexError):
        return None
    if last_close <= 0:
        return None
    window = trs[-14:]
    return (sum(window) / len(window)) / last_close * 100.0


async def _trailing_guard_price(asset: str) -> float | None:
    """Bellek fiyat haritasından TRY (yoksa USDT) fiyatı."""
    try:
        memory = _memory_price_rows()
    except Exception:
        memory = {}
    for pair in (f"{asset}TRY", f"{asset}USDT"):
        row = memory.get(pair) or memory.get(pair.replace("TRY", "_TRY"))
        if row and float(row.get("price") or 0) > 0:
            return float(row["price"])
    return None


class TrailingNoPosition(RuntimeError):
    """Satılacak bakiye yok: pozisyon kapanmış (borsadaki stop dolmuş ya da elle satılmış)."""


def _trailing_guard_price_age(asset: str) -> tuple[float, float | None] | None:
    """(fiyat, yaş_sn) — yaş bilinmiyorsa None. Bayat fiyatla karar verilmesin diye."""
    try:
        memory = _memory_price_rows()
    except Exception:
        memory = {}
    for pair in (f"{asset}TRY", f"{asset}USDT"):
        row = memory.get(pair) or memory.get(pair.replace("TRY", "_TRY"))
        if row and float(row.get("price") or 0) > 0:
            ts_ms = float(row.get("ts_ms") or 0)
            return float(row["price"]), (max(0.0, time.time() - ts_ms / 1000.0) if ts_ms > 0 else None)
    return None


TRAILING_EXITS_DDL = """
create table if not exists trailing_guard_exits (
    id               bigserial primary key,
    user_id          integer not null,
    symbol           text    not null,
    reason           text    not null,
    entry_price      double precision,
    peak_price       double precision,
    trigger_price    double precision,
    decision_price   double precision,
    fill_price       double precision,
    qty              double precision,
    giveback_pct     double precision,
    atr_pct          double precision,
    armed            boolean,
    guard_started_at timestamptz,
    exited_at        timestamptz not null default now(),
    post_high_30m    double precision,
    post_low_30m     double precision,
    post_checked_at  timestamptz
);
"""
TRAILING_EXIT_POSTCHECK_SEC = 60.0
_trailing_postcheck_at = 0.0


async def trailing_guard_ensure_schema() -> None:
    def op(conn):
        conn.execute(trailing_guard.DDL)
        conn.execute(TRAILING_EXITS_DDL)
        conn.execute(
            "create index if not exists trailing_guard_exits_user_idx on trailing_guard_exits (user_id, exited_at desc)"
        )
        conn.commit()

    try:
        await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing: sema kurulamadi (koruma yeniden baslatmada kaybolur): %s", exc)


async def _trailing_persist(state) -> None:
    """Koruma durumunu veritabanına yaz (yeniden başlatmada geri yüklenir)."""
    payload = json.dumps(trailing_guard.to_record(state))

    def op(conn):
        conn.execute(
            """insert into trailing_guard_state (user_id, symbol, payload, updated_at)
               values (%s, %s, %s, now())
               on conflict (user_id, symbol) do update set payload=excluded.payload, updated_at=now()""",
            (int(state.user_id), state.symbol, payload),
        )
        conn.commit()

    try:
        await database._run_db(op)
        state.saved_at = time.time()
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing %s: durum kaydedilemedi: %s", state.symbol, exc)


def _trailing_fill_price(result: dict | None) -> float | None:
    """MARKET SELL cevabından ortalama dolum fiyatı (yoksa None)."""
    res = (result or {}).get("result") if isinstance(result, dict) else None
    if not isinstance(res, dict):
        return None
    try:
        avg = float(res.get("avg_price") or 0)
        if avg > 0:
            return avg
        quote = float(res.get("cummulative_quote_qty") or 0)
        qty = float(res.get("executed_qty") or 0)
        return quote / qty if quote > 0 and qty > 0 else None
    except (TypeError, ValueError):
        return None


async def _trailing_record_exit(
    state, reason: str, decision_price: float | None, fill_price: float | None = None, qty: float | None = None
) -> None:
    """ÖLÇÜM (2026-12-06): her gerçek trailing çıkışını kaydet. Hata satışı ETKİLEMEZ."""

    def op(conn):
        conn.execute(
            """insert into trailing_guard_exits
               (user_id, symbol, reason, entry_price, peak_price, trigger_price, decision_price,
                fill_price, qty, giveback_pct, atr_pct, armed, guard_started_at)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, to_timestamp(%s))""",
            (
                int(state.user_id),
                state.symbol,
                reason,
                float(state.entry_price or 0),
                float(state.peak_price or 0),
                float(state.trigger_price or 0) or None,
                float(decision_price) if decision_price else None,
                float(fill_price) if fill_price else None,
                float(qty) if qty else None,
                float(state.giveback_pct or 0),
                float(state.atr_pct or 0) or None,
                bool(state.armed),
                float(state.created_at or time.time()),
            ),
        )
        conn.commit()

    try:
        await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing %s: cikis kaydi yazilamadi: %s", state.symbol, exc)


async def _trailing_exit_postcheck() -> None:
    """Çıkıştan 30 dk sonra fiyatın gittiği tepe/dip (erken mi çıktık?)."""

    def pick(conn):
        return conn.execute(
            """select id, symbol, extract(epoch from exited_at) from trailing_guard_exits
               where post_checked_at is null and exited_at < now() - interval '31 minutes'
               order by exited_at limit 5"""
        ).fetchall()

    rows = await database._run_db(pick)
    for row in rows or []:
        rid, symbol, exited = int(row[0]), str(row[1]), float(row[2])
        sym = symbol if "_" in symbol else f"{trailing_guard._asset_of(symbol)}_TRY"
        hi = lo = None
        if time.time() - exited < 6 * 3600:  # çok eskiyse mum aranmaz, yalnız işaretlenir
            try:
                start_ms = int(exited * 1000)
                bars = await fetch_klines(sym, "1m", limit=31, start_time_ms=start_ms, end_time_ms=start_ms + 30 * 60_000)
                highs = [float(b[2]) for b in bars or []]
                lows = [float(b[3]) for b in bars or []]
                hi = max(highs) if highs else None
                lo = min(lows) if lows else None
            except Exception as exc:  # noqa: BLE001
                logger.debug("trailing postcheck %s: mum okunamadi: %s", sym, exc)

        def upd(conn, rid=rid, hi=hi, lo=lo):
            conn.execute(
                "update trailing_guard_exits set post_high_30m=%s, post_low_30m=%s, post_checked_at=now() where id=%s",
                (hi, lo, rid),
            )
            conn.commit()

        await database._run_db(upd)


async def _trailing_forget(user_id: int, symbol: str) -> None:
    def op(conn):
        conn.execute(
            "delete from trailing_guard_state where user_id=%s and symbol=%s",
            (int(user_id), str(symbol or "").strip().upper()),
        )
        conn.commit()

    try:
        await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing %s: kayit silinemedi: %s", symbol, exc)


async def _trailing_restore_all() -> int:
    """Süreç açılışında kayıtlı korumaları geri yükle."""

    def op(conn):
        return conn.execute("select payload from trailing_guard_state").fetchall()

    try:
        rows = await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing: kayitli korumalar okunamadi: %s", exc)
        return 0
    n = 0
    for row in rows or []:
        try:
            st = trailing_guard.restore(json.loads(row[0]))
        except Exception:  # noqa: BLE001
            st = None
        if st is not None:
            n += 1
            logger.warning(
                "trailing GERI YUKLENDI %s: giris=%.8f tepe=%.8f borsadaki stop=%s",
                st.symbol,
                st.entry_price,
                st.peak_price,
                st.stop_price or "yok",
            )
    return n


async def _trailing_pair(state, api_key: str, api_secret: str) -> tuple[str, dict]:
    """(işlem çifti, filtreler). Filtre listesi 6 saat önbellekli → borsaya gitmez."""
    symbol_u = state.symbol if "_" in state.symbol else f"{state.asset}_TRY"
    filters = await asyncio.to_thread(get_symbol_filters, api_key, api_secret, symbol_u)
    if not filters:
        alt = f"{state.asset}_USDT"
        alt_filters = await asyncio.to_thread(get_symbol_filters, api_key, api_secret, alt)
        if alt_filters:
            symbol_u, filters = alt, alt_filters
    if not filters:
        raise RuntimeError(f"{state.symbol} için işlem çifti bulunamadı")
    return symbol_u, filters


async def _trailing_sellable_qty(state, api_key: str, api_secret: str, filters: dict) -> tuple[float, float, float]:
    """(satılabilir miktar, serbest bakiye, min miktar) — bakiye TAZE okunur."""
    balances = await asyncio.to_thread(get_account_balance, api_key, api_secret, True)
    free = 0.0
    for b in balances or []:
        if str(b.get("asset") or "").upper() == state.asset.upper():
            free = float(b.get("free") or 0)
            break
    step = float((filters or {}).get("step_size") or 0)
    min_qty = float((filters or {}).get("min_qty") or 0)
    qty = floor_to_step(free, step) if step > 0 else free
    return float(f"{qty:.8f}"), free, min_qty


async def _trailing_position_gone(state) -> bool:
    """Varlığın serbest + kilitli toplamı asgari miktarın altında mı (pozisyon kapanmış)?"""
    api_key, api_secret = await _binance_creds_for_user_id(state.user_id)
    _symbol_u, filters = await _trailing_pair(state, api_key, api_secret)
    balances = await asyncio.to_thread(get_account_balance, api_key, api_secret, True)
    toplam = 0.0
    for b in balances or []:
        if str(b.get("asset") or "").upper() == state.asset.upper():
            toplam = float(b.get("free") or 0) + float(b.get("locked") or 0)
            break
    return toplam < max(float((filters or {}).get("min_qty") or 0), 1e-12)


async def _trailing_sync_stop(state, price: float) -> None:
    """Borsadaki zarar-kes emrini kur / basamaklı yukarı taşı (iptal + yeni emir).

    Sıra: eski emri iptal et → taze bakiye → yeni STOP_LOSS_LIMIT. Yeni emir
    gitmezse ESKİ seviye geri kurulur; o da gitmezse hata state'e yazılır ve
    sunucu tetiği tek koruma olarak kalır (panelde görünür).
    """
    hedef = trailing_guard.stop_move_target(state, price)
    if hedef is None:
        return
    state.stop_moved_at = time.time()  # başarısız deneme de sayılır (borsayı dövme)
    api_key, api_secret = await _binance_creds_for_user_id(state.user_id)
    symbol_u, filters = await _trailing_pair(state, api_key, api_secret)
    eski_id, eski_seviye = state.stop_order_id, state.stop_price
    if eski_id:
        try:
            await asyncio.to_thread(cancel_order, api_key, api_secret, eski_id, symbol_u)
        except Exception as exc:  # noqa: BLE001
            # İptal edilemiyorsa emir dolmuş/iptal edilmiş olabilir: taşıma YAPMA,
            # bakiye kontrolü sonraki turda pozisyonun durumunu ortaya çıkarır.
            state.stop_error = f"stop iptal edilemedi: {exc}"
            logger.warning("trailing %s: stop iptal edilemedi (%s): %s", symbol_u, eski_id, exc)
            qty, _free, min_qty = await _trailing_sellable_qty(state, api_key, api_secret, filters)
            if qty <= 0 or qty < min_qty:
                return
            state.stop_order_id = None  # emir yok ama bakiye serbest → aşağıda yeniden kur
        else:
            state.stop_order_id = None
    qty, free, min_qty = await _trailing_sellable_qty(state, api_key, api_secret, filters)
    if qty <= 0 or qty < min_qty:
        state.stop_error = f"stop kurulamadı: satılabilir miktar yok (serbest={free})"
        return
    limit_carpan = 1 - trailing_guard.STOP_LIMIT_OFFSET_PCT / 100.0
    for seviye in [hedef] + ([eski_seviye] if eski_id and eski_seviye > 0 and eski_seviye != hedef else []):
        try:
            res = await asyncio.to_thread(
                place_stop_loss_sell, api_key, api_secret, symbol_u, qty, seviye, seviye * limit_carpan
            )
            state.stop_order_id = str(res.get("order_id") or "") or None
            state.stop_price = float(seviye)
            state.stop_error = "" if state.stop_order_id else "stop emri kimliği alınamadı"
            logger.warning(
                "trailing %s: borsadaki stop %s -> %.8f (emir %s)",
                symbol_u,
                f"{eski_seviye:.8f}" if eski_seviye else "yok",
                seviye,
                state.stop_order_id,
            )
            break
        except Exception as exc:  # noqa: BLE001
            state.stop_error = f"stop kurulamadı ({seviye:.8g}): {exc}"
            logger.error("trailing %s: stop kurulamadi seviye=%.8f: %s", symbol_u, seviye, exc)
    await _trailing_persist(state)


async def _execute_trailing_sell(state, price: float) -> dict:
    """Tetik: açık emirleri iptal et → tüm bakiyeyi MARKET SELL ile sat."""
    api_key, api_secret = await _binance_creds_for_user_id(state.user_id)
    symbol_u, filters = await _trailing_pair(state, api_key, api_secret)
    # OCO/bekleyen emirler bakiyeyi kilitler → önce iptal.
    try:
        orders = await asyncio.to_thread(get_open_orders, api_key, api_secret, symbol_u, [symbol_u])
    except Exception as exc:
        logger.warning("trailing %s: açık emirler okunamadı: %s", symbol_u, exc)
        # Liste okunamasa da KENDİ stop emrimizi biliyoruz: onu iptal et, yoksa
        # bakiye kilitli kalır ve satış "miktar yok" diye düşer.
        orders = [{"orderId": state.stop_order_id}] if getattr(state, "stop_order_id", None) else []
    # İptal ÖNCESİ koruma parametreleri saklanır: satış başarısız olursa OCO
    # geri kurulabilsin (aksi hâlde pozisyon KORUMASIZ kalırdı).
    fallback_tp = 0.0
    fallback_sl = 0.0
    for order in orders or []:
        for leg in (order.get("orderList") or [order]) if isinstance(order.get("orderList"), list) else [order]:
            if not isinstance(leg, dict):
                continue
            otype = str(leg.get("type") or "").upper()
            price = float(leg.get("price") or 0)
            stop = float(leg.get("stopPrice") or leg.get("stop_price") or 0)
            if otype in {"LIMIT_MAKER", "LIMIT", "TAKE_PROFIT_LIMIT"} and price > 0:
                fallback_tp = max(fallback_tp, price)
            if stop > 0:
                fallback_sl = max(fallback_sl, stop)
    cancelled = []
    for order in orders or []:
        oid = order.get("orderId") or order.get("order_id")
        try:
            await asyncio.to_thread(cancel_order, api_key, api_secret, oid, symbol_u)
            cancelled.append(str(oid))
        except Exception as exc:
            logger.warning("trailing %s: emir iptal edilemedi (%s): %s", symbol_u, oid, exc)
    if cancelled:
        state.stop_order_id = None  # kendi stop emrimiz de iptal edildi
    # Bakiye TAZE okunur: 15 sn'lik önbellek, az önce iptal edilen emrin kilitlediği
    # miktarı hâlâ "kilitli" gösterebilirdi.
    qty, free, min_qty = await _trailing_sellable_qty(state, api_key, api_secret, filters)
    if qty <= 0 or qty < min_qty:
        raise TrailingNoPosition(f"satılabilir miktar yok (free={free}, min={min_qty})")
    # 2026-11-30: emirler AÇILIŞTA iptal edildiği için yedek parametreler
    # guard state'inde taşınır (tetik anında okunan emir listesi boş olabilir).
    fallback_tp = fallback_tp or float(getattr(state, "fallback_tp", 0) or 0)
    fallback_sl = fallback_sl or float(getattr(state, "fallback_sl", 0) or 0)
    try:
        result = await asyncio.to_thread(place_market_sell, api_key, api_secret, symbol_u, qty, None, None)
    except Exception as exc:
        # OCO iptal edildi ama satış gitmedi → pozisyonu KORUMASIZ bırakma.
        if fallback_tp > 0 and fallback_sl > 0:
            try:
                await asyncio.to_thread(place_oco_sell, api_key, api_secret, symbol_u, qty, fallback_tp, fallback_sl)
                logger.error(
                    "trailing %s: satış başarısız (%s) — OCO GERİ KURULDU (TP=%.8f SL=%.8f)",
                    symbol_u,
                    exc,
                    fallback_tp,
                    fallback_sl,
                )
            except Exception as oco_exc:
                logger.critical(
                    "trailing %s: satış başarısız VE OCO geri kurulamadı — pozisyon korumasız! (%s / %s)",
                    symbol_u,
                    exc,
                    oco_exc,
                )
        elif float(getattr(state, "stop_price", 0) or 0) > 0:
            # OCO yoktu ama kendi zarar-kes emrimiz vardı ve az önce iptal ettik → geri kur.
            try:
                res = await asyncio.to_thread(
                    place_stop_loss_sell,
                    api_key,
                    api_secret,
                    symbol_u,
                    qty,
                    state.stop_price,
                    state.stop_price * (1 - trailing_guard.STOP_LIMIT_OFFSET_PCT / 100.0),
                )
                state.stop_order_id = str(res.get("order_id") or "") or None
                logger.error(
                    "trailing %s: satış başarısız (%s) — STOP GERİ KURULDU (%.8f)", symbol_u, exc, state.stop_price
                )
            except Exception as stop_exc:
                logger.critical(
                    "trailing %s: satış başarısız VE stop geri kurulamadı — pozisyon korumasız! (%s / %s)",
                    symbol_u,
                    exc,
                    stop_exc,
                )
        else:
            logger.critical(
                "trailing %s: satış başarısız ve geri kurulacak OCO yok (pozisyon zaten korumasızdı): %s", symbol_u, exc
            )
        raise
    logger.warning(
        "TRAILING TETIK %s: tepe=%.8f fiyat=%.8f giveback=%.1f%% qty=%.8f iptal=%s",
        symbol_u,
        state.peak_price,
        price,
        state.giveback_pct,
        qty,
        cancelled,
    )
    return {"symbol": symbol_u, "qty": qty, "cancelled": cancelled, "result": result}


async def binance_trailing_guard_loop():
    """5 sn'de bir aktif korumaları fiyatla besle; tetikte satış yap."""
    global _trailing_postcheck_at
    await asyncio.sleep(10)
    await trailing_guard_ensure_schema()
    await _trailing_restore_all()
    while True:
        try:
            metrics.beat("binance_trailing_guard_loop")
            for state in trailing_guard.all_states():
                try:
                    okunan = _trailing_guard_price_age(state.asset)
                    if okunan is None:
                        state.stale_price = True
                        continue
                    price, yas = okunan
                    # Bayat fiyatla karar VERME (akış koptuysa eski fiyat "her şey yolunda"
                    # gösterir). Bu sırada pozisyonu borsadaki zarar-kes emri korur.
                    if yas is not None and yas > trailing_guard.PRICE_MAX_AGE_SEC:
                        if not state.stale_price:
                            logger.warning("trailing %s: fiyat bayat (%.0f sn) — karar verilmiyor", state.symbol, yas)
                        state.stale_price = True
                        continue
                    state.stale_price = False
                    if trailing_guard.atr_refresh_due(state):
                        try:
                            _sym = state.symbol if "_" in state.symbol else f"{state.asset}_TRY"
                            _atr = await _trailing_atr_pct(_sym)
                        except Exception:  # noqa: BLE001
                            _atr = None
                        trailing_guard.apply_atr(state, _atr)
                        await _trailing_persist(state)
                    onceki = (state.peak_price, state.armed)
                    tetik = trailing_guard.evaluate(state, price) == trailing_guard.STATE_TRIGGER
                    # Yedek: fiyat borsadaki stop'un belirgin altında → emir dolmamış
                    # olabilir (limit fiyatı atlanmış); sunucu kendisi satar.
                    cikis_nedeni = "trigger"
                    if not tetik and trailing_guard.backup_sell_needed(state, price):
                        cikis_nedeni = "backup"
                        logger.warning(
                            "trailing %s: fiyat %.8f borsadaki stop'un (%.8f) altinda — yedek satis",
                            state.symbol,
                            price,
                            state.stop_price,
                        )
                        state.triggered_at = time.time()
                        tetik = True
                    if not tetik:
                        # Fiyat stop seviyesine değdiyse emir dolmuş olabilir: pozisyon
                        # kalmadıysa korumayı kaldır. Aksi halde koruma açık kalır ve aynı
                        # coin yeniden alındığında ESKİ girişle yeni pozisyonu satabilirdi.
                        if state.stop_order_id and price <= state.stop_price and time.time() - state.pos_check_at >= 15:
                            state.pos_check_at = time.time()
                            if await _trailing_position_gone(state):
                                logger.warning(
                                    "trailing %s: borsadaki stop dolmus (%.8f), koruma kaldirildi",
                                    state.symbol,
                                    state.stop_price,
                                )
                                trailing_guard.disable(state.user_id, state.symbol)
                                await _trailing_forget(state.user_id, state.symbol)
                                # Dolum fiyatı bilinmez; yaklaşık olarak stop seviyesi yazılır.
                                await _trailing_record_exit(state, "stop_filled", price, state.stop_price)
                                continue
                        await _trailing_sync_stop(state, price)
                        # Tepe/silahlanma değiştiyse kaydet (en çok 30 sn'de bir).
                        if (state.peak_price, state.armed) != onceki and time.time() - state.saved_at >= 30:
                            await _trailing_persist(state)
                        continue
                    try:
                        satis = await _execute_trailing_sell(state, price)
                        await _trailing_forget(state.user_id, state.symbol)
                        await _trailing_record_exit(
                            state, cikis_nedeni, price, _trailing_fill_price(satis), (satis or {}).get("qty")
                        )
                    except TrailingNoPosition as exc:
                        # Pozisyon yok: borsadaki stop dolmuş ya da elle satılmış.
                        # Eskiden her 5 sn'de sonsuza dek yeniden deneniyordu.
                        logger.warning("trailing %s: pozisyon kapanmis, koruma kaldirildi (%s)", state.symbol, exc)
                        trailing_guard.disable(state.user_id, state.symbol)
                        await _trailing_forget(state.user_id, state.symbol)
                        await _trailing_record_exit(state, "no_position", price)
                    except Exception as exc:
                        logger.error("trailing satis basarisiz (%s): %s", state.symbol, exc)
                        state.triggered_at = None  # sonraki turda yeniden denenir
                except Exception as exc:  # noqa: BLE001
                    logger.warning("trailing turu (%s): %s", state.symbol, exc)
            if time.time() - _trailing_postcheck_at >= TRAILING_EXIT_POSTCHECK_SEC:
                _trailing_postcheck_at = time.time()
                try:
                    await _trailing_exit_postcheck()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("trailing postcheck hata: %s", exc)
        except Exception as exc:  # noqa: BLE001
            logger.warning("binance_trailing_guard_loop hata: %s", exc)
            try:
                metrics.beat_error("binance_trailing_guard_loop", exc)
            except Exception:
                pass
        await asyncio.sleep(TRAILING_GUARD_INTERVAL_SEC)


# ---------------------------------------------------------------------------
# ÇIKIŞ SİNYALİ MOTORU (2026-12-01, kullanıcı isteği)
#
# Gerçek hesaptaki her pozisyon için sürücüleri toplar, sembolün kalibre profiliyle
# karar üretir ve `exit_signal_log`'a yazar. Eksik HFT verisi varsa kuyruğa
# ekler; sahadaki işçi (`scripts/hft_worker.py`) tamamlayıp kalibre eder.
# ---------------------------------------------------------------------------
_EXIT_SIGNAL_PEAK: dict[tuple[int, str], float] = {}
_EXIT_SIGNAL_FIRST_SEEN: dict[tuple[int, str], float] = {}
_EXIT_SIGNAL_LAST: dict[tuple[int, str], tuple[str, float]] = {}
# Israr + kilit durumu (bkz. exit_signals.apply_persistence): tetik sayısı, ısrarın
# başladığı an ve kilitlenen tepe. Kilit: CIK verildiğinde o anki tepe saklanır;
# fiyat YENİ TEPE yapana kadar karar CIK kalır (ölçüm: 18 → 1 karar değişimi).
_EXIT_SIGNAL_PERSIST_STATE: dict[tuple[int, str], dict] = {}


def exit_signal_forget_closed(uid: int, aktif: set[tuple[int, str]]) -> int:
    """Kullanıcının ARTIK tutmadığı sembollerin tepe/ısrar/kilit durumunu sil.

    2026-12-02 KUSUR: durum (uid, sembol) anahtarıyla tutuluyor ve pozisyon
    kapanınca HİÇ silinmiyordu. Aynı sembol yeniden alındığında yeni pozisyon
    ESKİ pozisyonun tepesini ve kilidini miras alıyordu → hiç görmediği bir
    tepeden "geri çekilmiş" sayılıp anında "CIK kilitli" üretebiliyordu.
    """
    silinen = 0
    for depo in (_EXIT_SIGNAL_PEAK, _EXIT_SIGNAL_FIRST_SEEN, _EXIT_SIGNAL_LAST, _EXIT_SIGNAL_PERSIST_STATE):
        for k in [k for k in depo if k[0] == uid and k not in aktif]:
            depo.pop(k, None)
            silinen += 1
    return silinen


# 2026-12-01: "signal_count=0" SESSİZ kalmasın. Döngü her turda neden hiç karar
# yazmadığını buraya bırakır; /api/hft/pipeline ve /api/diag/hft bunu gösterir.
# (Canlı: gerçek hesapta açık pozisyon yokken sayaç 0 görünüyor ve sebebi
#  loglarda INFO seviyesinde olduğu için LOG_LEVEL=warn'da hiç görünmüyordu.)
# 2026-12-01: döngü 5 sn'ye indi. `_binance_positions_uncached` HER turda
# bakiye + işlem geçmişi + fiyat çekiyor; 1-5 sn'de borsaya vurmamak için kısa
# TTL önbellek (vars. 5 sn). Karar/fiyat tazeliğini etkilemez: fiyat zaten
# pozisyon satırından gelir, sürücüler canlı okunur.
_EXIT_SIGNAL_POS_CACHE: dict[int, tuple[float, dict]] = {}
_EXIT_SIGNAL_PRUNE_TS: dict[str, float] = {"t": 0.0}

_EXIT_SIGNAL_HEALTH: dict = {
    "tick": 0,
    "last_tick": None,
    "users": 0,
    "with_keys": 0,
    "holdings": 0,
    "candidates": 0,
    "logged": 0,
    "skip": "başlamadı",
    # 2026-12-01 (canlı diag kusuru): tek "skip" alanı SON kullanıcının nedenini
    # yazıyordu → "holdings 84" varken "binance anahtarı yok" görünüyordu.
    # Artık nedenler TOPLANIR; en büyük pozisyon değeri ve toz sayısı da yazılır.
    "reasons": [],
    "max_value_try": 0.0,
    "dust": 0,
}


def exit_signal_health() -> dict:
    return dict(_EXIT_SIGNAL_HEALTH)


def exit_position_fields(poz: dict) -> tuple[str, float, float, float | None]:
    """Pozisyon satırından (sembol, fiyat, değer_try, giriş) çıkar.

    2026-12-01 KRİTİK: `/api/binance-tr` pozisyonları `price_try`, `value_try`,
    `avg_cost_try` adlarıyla döner; çıkış döngüsü ise `price` / `avg_cost`
    okuyordu → fiyat 0 çıkıyor, HER pozisyon "toz/fiyatsız" sayılıyordu.
    Canlı kanıt: `{"holdings": 84, "candidates": 0, "dust": 84,
    "max_value_try": 73608}` — 73.608 TRY'lik pozisyon sinyal bile üretmedi.
    Artık her iki adlandırma da desteklenir.
    """
    asset = str(poz.get("asset") or "").upper()
    symbol = str(poz.get("symbol") or (f"{asset}TRY" if asset else "")).upper()
    price = float(poz.get("price_try") or poz.get("price") or 0.0)
    value = float(poz.get("value_try") or poz.get("value") or 0.0)
    entry = poz.get("avg_cost_try") or poz.get("avg_cost") or poz.get("cost_price") or poz.get("entry_price")
    try:
        entry = float(entry) if entry else None
    except (TypeError, ValueError):
        entry = None
    return symbol, price, value, entry


# 2026-12-01 (canlı log: depth_imbalance/cvd/buy_ratio hep null → score 0):
# WS ısınmamışsa veya sembol akışta yoksa sürücüler boş geliyor ve karar yalnız
# fiyata düşüyordu. Artık son GEÇERLİ değer kısa süre saklanır (vars. 90 sn) ve
# bayat olsa bile karara girer; tazelik `stale` alanıyla raporlanır.
_EXIT_SIGNAL_DRV_CACHE: dict[str, tuple[float, dict]] = {}


_EXIT_SIGNAL_GLOBAL_CACHE: dict[str, tuple[float, dict]] = {}


def _fetch_global_futures_exit_sync(usdt_sym: str) -> dict:
    """Global Spot 1m TBR (son 3 bar) + Futures 5m BSR (3 sn zaman aşımı, hata durumunda boş)."""
    import json as _json
    import urllib.request as _req

    res: dict[str, float | None] = {"global_tbr": None, "futures_bsr": None}
    try:
        r1 = _req.Request(
            f"https://api.binance.com/api/v3/klines?symbol={usdt_sym}&interval=1m&limit=3",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with _req.urlopen(r1, timeout=3) as resp:
            rows = _json.loads(resp.read().decode("utf-8"))
        if isinstance(rows, list) and rows:
            qv_sum = sum(float(k[7] or 0) for k in rows if len(k) > 10)
            tbq_sum = sum(float(k[10] or 0) for k in rows if len(k) > 10)
            if qv_sum > 0:
                res["global_tbr"] = tbq_sum / qv_sum
    except Exception:
        pass
    try:
        r2 = _req.Request(
            f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={usdt_sym}&period=5m&limit=1",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with _req.urlopen(r2, timeout=3) as resp:
            rows = _json.loads(resp.read().decode("utf-8"))
        if isinstance(rows, list) and rows:
            res["futures_bsr"] = float(rows[-1]["buySellRatio"])
    except Exception:
        pass
    return res


async def _exit_signal_drivers(symbol: str, price: float) -> dict:
    """Canlı sürücüler: defter dengesi, CVD, alıcı oranı, ATR(1m), duraklama, üst fitil, global TBR & vadeli BSR.

    NOT: `big_net` (büyük işlem ₺ net akışı) canlı akışta yalnız SAYI olarak var
    (`whale_buys/whale_sells`); kalibrasyon eşikleri ₺ cinsinden olduğu için
    birim uyuşmazlığı yaratmamak adına `None` bırakılır ve karara sokulmaz.
    """
    out = {
        "depth_imbalance": None,
        "cvd": None,
        "buy_ratio": None,
        "big_net": None,
        "atr_pct": 0.0,
        "stall": False,
        "upper_wick_ratio": None,
        "global_tbr": None,
        "futures_bsr": None,
    }
    try:
        st = market.liquidity_status(symbol, 0, allow_warmup=True, ignore_ws_freshness=True)
        if isinstance(st, dict) and st.get("data_ready"):
            out["depth_imbalance"] = st.get("depth_imbalance")
            flow = st.get("trade_flow") or {}
            out["cvd"] = flow.get("cvd_try")
            buy = float(flow.get("buy_notional_try") or 0)
            sell = float(flow.get("sell_notional_try") or 0)
            if buy + sell > 0:
                out["buy_ratio"] = buy / (buy + sell)
    except Exception as exc:  # noqa: BLE001
        logger.debug("exit_signal %s: likidite okunamadı (%s)", symbol, exc)
    try:
        kline = market.get_ut_kline(symbol, "1m")
        opens = list((kline or {}).get("opens") or [])
        highs = list((kline or {}).get("highs") or [])
        lows = list((kline or {}).get("lows") or [])
        closes = list((kline or {}).get("closes") or [])
        if len(highs) >= 16 and len(lows) == len(highs) == len(closes):
            trs = [
                max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
                for i in range(1, len(highs))
            ]
            atr_abs = sum(trs[-14:]) / min(14, len(trs)) if trs else 0.0
            if price > 0:
                out["atr_pct"] = atr_abs / price * 100.0
            out["stall"] = max(highs[-5:]) < max(highs[-15:-5])
        if len(opens) >= 2 and len(opens) == len(highs) == len(lows) == len(closes):
            wick_ratios = []
            for j in (-2, -1):
                rng = highs[j] - lows[j]
                if rng > 0:
                    wick_ratios.append((highs[j] - max(opens[j], closes[j])) / rng)
            if wick_ratios:
                out["upper_wick_ratio"] = max(wick_ratios)
    except Exception:
        pass
    if symbol.endswith("TRY") and len(symbol) > 3 and symbol != "USDTTRY":
        usdt_sym = f"{symbol[:-3]}USDT"
        cached_g = _EXIT_SIGNAL_GLOBAL_CACHE.get(usdt_sym)
        if cached_g and (time.time() - cached_g[0]) < 30.0:
            g_data = cached_g[1]
        else:
            try:
                g_data = await asyncio.to_thread(_fetch_global_futures_exit_sync, usdt_sym)
                _EXIT_SIGNAL_GLOBAL_CACHE[usdt_sym] = (time.time(), g_data)
            except Exception:
                g_data = {}
        out["global_tbr"] = g_data.get("global_tbr")
        out["futures_bsr"] = g_data.get("futures_bsr")
    # Son geçerli değerlerle doldur (boş alanlar karara sokulmaz → skor 0 kalırdı).
    ttl = float(getattr(config, "EXIT_SIGNAL_DRIVERS_TTL_SEC", 90.0))
    onceki = _EXIT_SIGNAL_DRV_CACHE.get(symbol)
    if any(out.get(k) is not None for k in ("depth_imbalance", "cvd", "buy_ratio")):
        _EXIT_SIGNAL_DRV_CACHE[symbol] = (time.time(), dict(out))
    elif onceki and (time.time() - onceki[0]) < ttl:
        for k in ("depth_imbalance", "cvd", "buy_ratio"):
            if out.get(k) is None:
                out[k] = onceki[1].get(k)
        out["stale"] = True
        out["stale_sec"] = round(time.time() - onceki[0], 1)
    return out


def _exit_signal_profile_row(symbol: str):
    def op(conn):
        return conn.execute(
            'select drivers, n_tops, "window", note, behavior from exit_calibration_profiles where symbol=%s', (symbol,)
        ).fetchone()

    return op


async def _exit_signal_queue(symbol: str, entry_ts: float, now_ts: float) -> None:
    """Eksik HFT kapsaması varsa kuyruğa ekle (aktif iş varsa ekleme)."""
    start, end = exit_signals.queue_window(entry_ts, now_ts)
    window_minutes = int((end - start) / 60)
    m_from, m_to = int(start) // 60, int(end) // 60

    def op(conn):
        cov = conn.execute(
            "select count(*) from hft_minute_features where symbol=%s and minute_ts between %s and %s",
            (symbol, m_from, m_to),
        ).fetchone()[0]
        active = conn.execute(
            "select 1 from hft_backfill_queue where symbol=%s and status in ('queued','running')", (symbol,)
        ).fetchone()
        return int(cov or 0), bool(active)

    try:
        cov, active = await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.debug("exit_signal %s: kapsama okunamadı (%s)", symbol, exc)
        return
    if not exit_signals.should_enqueue(cov, window_minutes, active):
        return

    def ins(conn):
        conn.execute(
            """insert into hft_backfill_queue (symbol, hours_from, hours_to, status, detail)
               values (%s, to_timestamp(%s), to_timestamp(%s), 'queued', 'exit-signal')""",
            (symbol, start, end),
        )
        conn.commit()

    try:
        await database._run_db(ins)
        logger.info("exit_signal %s: HFT verisi eksik (%s/%s dk) -> kuyruga eklendi", symbol, cov, window_minutes)
    except Exception as exc:  # noqa: BLE001
        logger.warning("exit_signal %s: kuyruga eklenemedi: %s", symbol, exc)


def _format_exit_telemetry(drivers: dict) -> str:
    """Yeni Global Alım / Vadeli Alıcı / Üst Fitil telemetrisini anlaşılır Türkçe ile log satırına ekler."""
    parts: list[str] = []
    gl = drivers.get("global_tbr")
    if gl is not None:
        parts.append(f"Global Alım %{float(gl) * 100.0:.0f}")
    bsr = drivers.get("futures_bsr")
    if bsr is not None:
        parts.append(f"Vadeli Alıcı {float(bsr):.2f}×")
    wick = drivers.get("upper_wick_ratio")
    if wick is not None:
        parts.append(f"Üst Fitil %{float(wick) * 100.0:.0f}")
    return " · ".join(parts) if parts else "Global/Vadeli veri yok"


async def _exit_signal_log(
    user_id: int, symbol: str, price: float, entry: float | None, peak: float, drivers: dict, res: dict, profile: dict
) -> None:
    def op(conn):
        conn.execute(
            """insert into exit_signal_log
               (user_id, symbol, price, entry_price, peak_price, pnl_pct, dd_pct, atr_pct,
                depth_imbalance, cvd, buy_ratio, big_net, global_tbr, futures_bsr, upper_wick_ratio,
                score, need, drivers_detail, decision, reason, mode, profile_source)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                user_id,
                symbol,
                price,
                entry,
                peak,
                ((price / entry - 1) * 100) if entry else None,
                res.get("dd_pct"),
                drivers.get("atr_pct"),
                drivers.get("depth_imbalance"),
                drivers.get("cvd"),
                drivers.get("buy_ratio"),
                drivers.get("big_net"),
                drivers.get("global_tbr"),
                drivers.get("futures_bsr"),
                drivers.get("upper_wick_ratio"),
                res.get("score"),
                res.get("need"),
                ", ".join(res.get("drivers") or []),
                res.get("decision"),
                res.get("reason"),
                "live",
                profile.get("source") or "default",
            ),
        )
        conn.commit()

    try:
        await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.debug("exit_signal %s: log yazilamadi (%s)", symbol, exc)


async def _exit_signal_followup() -> None:
    """15 dk sonraki fiyatı doldur → karar isabeti ölçülebilir olsun."""
    minutes = int(getattr(config, "EXIT_SIGNAL_FOLLOWUP_MIN", 15))

    def sel(conn):
        return conn.execute(
            """select id, symbol, price, decision, extract(epoch from ts)::bigint as ts_epoch
               from exit_signal_log
               where followup_price is null and decision <> 'TUT'
                 and ts < now() - make_interval(mins => %s)
               order by id desc limit 40""",
            (minutes,),
        ).fetchall()

    try:
        rows = await database._run_db(sel)
    except Exception:
        return
    for row in rows:
        row_id, symbol, price, decision, ts = row[0], row[1], row[2], row[3], row[4]
        target_min = int(ts) // 60 + minutes

        def px(conn, sym=symbol, m=target_min):
            r = conn.execute(
                """select close from historical_candles
                   where symbol=%s and timeframe='1m' and open_time/60000=%s""",
                (sym, m),
            ).fetchone()
            return float(r[0]) if r else None

        try:
            follow = await database._run_db(px)
        except Exception:
            continue
        if not follow:
            continue
        outcome = exit_signals.score_outcome(decision, float(price or 0), follow)

        def upd(conn, i=row_id, f=follow, o=outcome, p=float(price or 0)):
            conn.execute(
                """update exit_signal_log set followup_price=%s, followup_pct=%s, outcome=%s
                   where id=%s""",
                (f, ((f / p - 1) * 100) if p else None, o, i),
            )
            conn.commit()

        try:
            await database._run_db(upd)
        except Exception:
            continue


async def exit_signals_ensure_schema() -> None:
    """exit_calibration_profiles / hft_backfill_queue / exit_signal_log tablolari."""

    def op(conn):
        conn.execute(exit_signals.DDL)
        conn.commit()

    try:
        await database._run_db(op)
        logger.info("exit_signals: sema hazir")
    except Exception as exc:  # noqa: BLE001
        logger.warning("exit_signals: sema kurulamadi: %s", exc)


async def exit_signal_loop():
    """Gerçek hesap pozisyonları için çıkış kararı üret (vars. 20 sn)."""
    if not getattr(config, "EXIT_SIGNAL_ENABLED", True):
        logger.info("exit_signal_loop: EXIT_SIGNAL_ENABLED=false -> calismayacak")
        return
    await asyncio.sleep(25)
    interval = float(getattr(config, "EXIT_SIGNAL_INTERVAL_SEC", 20))
    while True:
        try:
            metrics.beat("exit_signal_loop")
            users = await database.list_users()
            # 2026-12-01: tur SÜRERKEN gelen HTTP okuması YARIM durum görüyordu
            # (canlı: holdings 84 iken skip "pozisyon yok"). Artık tur boyunca
            # YEREL kopya güncellenir, tur sonunda tek hamlede yayınlanır.
            _hlt = dict(_EXIT_SIGNAL_HEALTH)
            _hlt["tick"] = int(_hlt.get("tick") or 0) + 1
            _hlt["last_tick"] = time.time()
            _hlt["users"] = len(users)
            _hlt["with_keys"] = 0
            _hlt["holdings"] = 0
            _hlt["candidates"] = 0
            _hlt["logged"] = 0
            _hlt["reasons"] = []
            _hlt["max_value_try"] = 0.0
            _hlt["dust"] = 0
            _hlt["skip"] = "pozisyon yok"
            for user in users:
                uid = int(user["id"])
                keys = await database.get_user_binance_keys(uid)
                if not keys or not keys.get("api_key_encrypted"):
                    if "binance anahtarı yok" not in _hlt["reasons"]:
                        _hlt["reasons"].append("binance anahtarı yok")
                    continue
                _hlt["with_keys"] = int(_hlt.get("with_keys") or 0) + 1
                try:
                    api_key = llm_analysis.decrypt_key(
                        keys["api_key_encrypted"],
                        primary_env="BINANCE_ENCRYPTION_KEY",
                        fallback_env="LLM_ENCRYPTION_KEY",
                    )
                    api_secret = llm_analysis.decrypt_key(
                        keys["api_secret_encrypted"],
                        primary_env="BINANCE_ENCRYPTION_KEY",
                        fallback_env="LLM_ENCRYPTION_KEY",
                    )
                except Exception as exc:  # noqa: BLE001
                    # 2026-12-01: "0 sinyal"in sebebi okunamayan anahtar olabilir;
                    # eskiden burada sessizce `continue` ediliyordu ve panel
                    # "pozisyon yok" gibi görünüyordu. Artık ayırt edilir.
                    _hlt["reasons"].append(f"anahtar çözülemedi ({type(exc).__name__})")
                    logger.warning("exit_signal user=%s anahtar cozulemedi: %s", uid, exc)
                    continue
                principal = {"username": user.get("username")}
                pos_ttl = float(getattr(config, "EXIT_SIGNAL_POS_TTL_SEC", 5.0))
                onbellek = _EXIT_SIGNAL_POS_CACHE.get(uid)
                if onbellek and (time.time() - onbellek[0]) < pos_ttl:
                    pos = onbellek[1]  # taze: borsaya gitme
                else:
                    try:
                        pos = await _binance_positions_uncached(principal, uid, api_key, api_secret)
                        _EXIT_SIGNAL_POS_CACHE[uid] = (time.time(), pos)
                    except Exception as exc:  # noqa: BLE001
                        _hlt["reasons"].append(f"pozisyon okunamadı ({type(exc).__name__})")
                        logger.warning("exit_signal user=%s pozisyon okunamadi: %s", uid, exc)
                        continue
                min_value = float(getattr(config, "EXIT_SIGNAL_MIN_VALUE_TRY", 50))
                holdings = pos.get("holdings") or []
                _hlt["holdings"] = int(_hlt.get("holdings") or 0) + len(holdings)
                if not holdings:
                    if "gerçek hesapta açık pozisyon yok" not in _hlt["reasons"]:
                        _hlt["reasons"].append("gerçek hesapta açık pozisyon yok")
                # Kapanan pozisyonların durumu yenisine miras kalmasın.
                exit_signal_forget_closed(
                    uid,
                    {(uid, _s) for _s, _p, _v, _e in map(exit_position_fields, holdings) if _v >= min_value and _p > 0},
                )
                for _poz in holdings:
                    symbol, price, value, entry_poz = exit_position_fields(_poz)
                    _hlt["max_value_try"] = max(float(_hlt.get("max_value_try") or 0.0), value)
                    if value < min_value or price <= 0:
                        _hlt["dust"] = int(_hlt.get("dust") or 0) + 1
                        continue
                    key = (uid, symbol)
                    now_ts = time.time()
                    _EXIT_SIGNAL_FIRST_SEEN.setdefault(key, now_ts)
                    _hlt["candidates"] = int(_hlt.get("candidates") or 0) + 1
                    _hlt["skip"] = ""
                    entry = entry_poz
                    guard = next(
                        (g for g in trailing_guard.all_states() if g.user_id == uid and g.symbol == symbol), None
                    )
                    if entry is None and guard is not None:
                        entry = float(guard.entry_price or 0) or None
                    # 2026-12-01 (canlı: fiyat 2.914 → 2.80 düşerken dd_pct 0.00):
                    # tepe YALNIZ bellekte tutuluyordu; süreç yeniden başlayınca
                    # (deploy/restart) tepe = o anki fiyat oluyor ve geri çekilme
                    # SIFIRLANIYORDU — çıkış kuralı hiç tetiklenemezdi.
                    # Artık ilk görülüşte tepe, son 12 saatteki en yüksek
                    # kaydedilmiş fiyattan tohumlanır (DB'den).
                    # 2026-12-02: yalnız AYNI pozisyonun kayıtları sayılır (ortalama
                    # maliyet eşleşmesi). Aksi halde son 12 saatte aynı sembolde
                    # kapatılmış ESKİ bir işlemin tepesi yeni pozisyona yazılıyordu.
                    if key not in _EXIT_SIGNAL_PEAK:

                        def _gecmis_tepe(conn, _entry=entry):
                            sql = """select max(price) from exit_signal_log
                                   where user_id=%s and symbol=%s
                                     and ts > now() - interval '12 hours'"""
                            args: tuple = (uid, symbol)
                            if _entry:
                                sql += " and abs(entry_price - %s) <= %s"
                                args += (_entry, abs(_entry) * 1e-4)
                            return conn.execute(sql, args).fetchone()[0]

                        try:
                            gecmis = await database._run_db(_gecmis_tepe)
                        except Exception:  # noqa: BLE001
                            gecmis = None
                        if gecmis:
                            _EXIT_SIGNAL_PEAK[key] = float(gecmis)
                    peak = max(_EXIT_SIGNAL_PEAK.get(key, 0.0), price)
                    _EXIT_SIGNAL_PEAK[key] = peak
                    drivers = await _exit_signal_drivers(symbol, price)
                    profile = await exit_signals.load_profile(symbol, conn_factory=_exit_signal_profile_row(symbol))
                    snap = exit_signals.Snapshot(
                        price=price,
                        entry_price=entry,
                        peak_price=peak,
                        atr_pct=float(drivers.get("atr_pct") or 0),
                        depth_imbalance=drivers.get("depth_imbalance"),
                        cvd=drivers.get("cvd"),
                        buy_ratio=drivers.get("buy_ratio"),
                        big_net=drivers.get("big_net"),
                        stall=bool(drivers.get("stall")),
                        global_tbr=drivers.get("global_tbr"),
                        futures_bsr=drivers.get("futures_bsr"),
                        upper_wick_ratio=drivers.get("upper_wick_ratio"),
                    )
                    res = exit_signals.decide(
                        snap, profile, min_retreat_pct=float(getattr(config, "EXIT_SIGNAL_MIN_RETREAT_PCT", 0.8))
                    )
                    # Israr: TUR + SÜRE (döngü 5 sn'ye inince 2 tur = 10 sn olmuştu;
                    # ölçülen filtre 30 sn). Tek tur kaçırma toleransı tur aralığına
                    # göre ölçeklenir (döngü gecikmesi sayacı sıfırlamasın).
                    res = exit_signals.apply_persistence(
                        res,
                        _EXIT_SIGNAL_PERSIST_STATE.setdefault(key, {}),
                        peak,
                        now_ts,
                        persist_turns=max(1, int(getattr(config, "EXIT_SIGNAL_PERSIST", 2))),
                        persist_sec=float(getattr(config, "EXIT_SIGNAL_PERSIST_SEC", 30.0)),
                        miss_tol_sec=max(6.0, 1.5 * interval),
                    )
                    _seviye = exit_signals.next_level_note(res, peak)
                    if _seviye:
                        res = dict(res, reason=f"{res.get('reason')} · {_seviye}")
                    _telemetry = _format_exit_telemetry(drivers)
                    res = dict(res, reason=f"{res.get('reason')} · {_telemetry}")
                    last_dec, last_ts = _EXIT_SIGNAL_LAST.get(key, ("", 0.0))
                    every = float(getattr(config, "EXIT_SIGNAL_LOG_EVERY_SEC", 60))
                    if res["decision"] != last_dec or (now_ts - last_ts) >= every:
                        await _exit_signal_log(uid, symbol, price, entry, peak, drivers, res, profile)
                        _EXIT_SIGNAL_LAST[key] = (res["decision"], now_ts)
                        _hlt["logged"] = int(_hlt.get("logged") or 0) + 1
                        logger.info(
                            "exit_signal %s: %s (skor %s/%s - %s)",
                            symbol,
                            res["decision"],
                            res["score"],
                            res["need"],
                            res["reason"],
                        )
                    await _exit_signal_queue(symbol, _EXIT_SIGNAL_FIRST_SEEN[key], now_ts)
            # 0 aday varsa "neden"i topluca yaz (tek alan son kullanıcıyı yansıtıyordu).
            if int(_hlt.get("candidates") or 0) == 0:
                nedenler = list(_hlt.get("reasons") or [])
                if int(_hlt.get("dust") or 0) > 0:
                    nedenler.append(
                        f"{int(_hlt['dust'])} pozisyon toz/fiyatsız "
                        f"(en büyüğü {float(_hlt.get('max_value_try') or 0):.0f} TRY)"
                    )
                _hlt["skip"] = " · ".join(nedenler) if nedenler else "pozisyon yok"
            else:
                _hlt["skip"] = ""
            # Budama: 5 sn nabızla tablo büyümesin (vars. 14 gün).
            if time.time() - float(_EXIT_SIGNAL_PRUNE_TS["t"]) > 3600:
                _EXIT_SIGNAL_PRUNE_TS["t"] = time.time()
                gun = int(getattr(config, "EXIT_SIGNAL_LOG_RETENTION_DAYS", 14))
                if gun > 0:

                    def _budama(conn):
                        return conn.execute(
                            "delete from exit_signal_log where ts < now() - (%s * interval '1 day')", (gun,)
                        ).rowcount

                    try:
                        silinen = await database._run_db(_budama)
                        if silinen:
                            logger.warning("exit_signal_log budama: %s satır silindi (>%s gün)", silinen, gun)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("exit_signal_log budama atlandi: %s", exc)
            _EXIT_SIGNAL_HEALTH.update(_hlt)  # atomik yayın (tur bitti)
            await _exit_signal_followup()
        except Exception as exc:  # noqa: BLE001
            logger.warning("exit_signal_loop hata: %s", exc)
            try:
                metrics.beat_error("exit_signal_loop", exc)
            except Exception:
                pass
        await asyncio.sleep(interval)


@app.get("/api/binance/exit-signals")
async def binance_exit_signals(request: Request, symbol: str | None = None, limit: int = 60):
    """Son çıkış kararları (panel yukarı akan penceresi)."""
    _require_user(request)
    limit = max(1, min(int(limit or 60), 300))

    def op(conn):
        if symbol:
            return conn.execute(
                """select id, symbol, ts, price, pnl_pct, dd_pct, decision, reason, score, need,
                          depth_imbalance, cvd, buy_ratio, outcome, followup_pct, profile_source,
                          global_tbr, futures_bsr, upper_wick_ratio
                   from exit_signal_log where symbol=%s order by id desc limit %s""",
                (symbol.upper(), limit),
            ).fetchall()
        return conn.execute(
            """select id, symbol, ts, price, pnl_pct, dd_pct, decision, reason, score, need,
                      depth_imbalance, cvd, buy_ratio, outcome, followup_pct, profile_source,
                      global_tbr, futures_bsr, upper_wick_ratio
               from exit_signal_log order by id desc limit %s""",
            (limit,),
        ).fetchall()

    rows = await database._run_db(op)
    out = []
    for r in rows:
        out.append(
            {
                "id": r[0],
                "symbol": r[1],
                "ts": r[2].isoformat() if hasattr(r[2], "isoformat") else str(r[2]),
                "price": r[3],
                "pnl_pct": r[4],
                "dd_pct": r[5],
                "decision": r[6],
                "reason": r[7],
                "score": r[8],
                "need": r[9],
                "depth_imbalance": r[10],
                "cvd": r[11],
                "buy_ratio": r[12],
                "outcome": r[13],
                "followup_pct": r[14],
                "profile_source": r[15],
                "global_tbr": r[16],
                "futures_bsr": r[17],
                "upper_wick_ratio": r[18],
            }
        )
    return {"ok": True, "signals": out}


@app.get("/api/hft/backfill")
async def hft_backfill_status(request: Request, limit: int = 30):
    """HFT veri tamamlama kuyruğunun durumu."""
    _require_user(request)
    limit = max(1, min(int(limit or 30), 200))

    def op(conn):
        return conn.execute(
            """select id, symbol, hours_from, hours_to, status, attempts, detail, updated_at
               from hft_backfill_queue order by id desc limit %s""",
            (limit,),
        ).fetchall()

    rows = await database._run_db(op)
    return {
        "ok": True,
        "queue": [
            {
                "id": r[0],
                "symbol": r[1],
                "from": str(r[2]),
                "to": str(r[3]),
                "status": r[4],
                "attempts": r[5],
                "detail": r[6],
                "updated_at": r[7].isoformat() if hasattr(r[7], "isoformat") else str(r[7]),
            }
            for r in rows
        ],
    }


@app.get("/api/binance/rest-weight")
async def binance_rest_weight(request: Request):
    """Binance TR REST ağırlık teşhisi — hangi uç bütçeyi yiyor?

    NEDEN: 2026-12-01 canlı logda ağırlık sürekli 1101/1200'de takılıydı ve
    pozisyon koruması 15 sn gecikmeyle çalışıyordu. Hangi ucun tükettiğini
    görmeden "azalt" demek ölçümsüz olurdu; bu uç sayımı verir.
    """
    _require_user(request)
    from app import rest_budget

    def op(_conn):
        return rest_budget.describe()

    data = await database._run_db(op)
    data["protection_headroom"] = rest_budget.protection_headroom()
    return {"ok": True, **data}


@app.get("/api/hft/pipeline")
async def hft_pipeline_status(request: Request):
    """Veri toplama + kalibrasyon hattının durumu (çıkış sinyali paneli boşken gösterilir)."""
    _require_user(request)

    def op(conn):
        # 2026-12-01 (canlı 500): ALIAS ZORUNLU. `_HybridRow` sütunu ADIYLA
        # saklar; alias'sız ifadeler Postgres'te "?column?" adını alır ve üçü
        # tek anahtarda birleşir → 7 sütunluk satır 5 değere düşer → r[6]
        # IndexError. Bu yüzden her ifadeye alias verilir ve okuma .get() ile.
        prof = conn.execute(
            """select symbol, n_tops, "window" as pencere,
                      (behavior->>'best_retreat_pct')::float as esik,
                      (behavior->>'base_tepe_orani')::float as tepe,
                      (behavior->>'exit_edge')::boolean as kenar,
                      updated_at as guncel
               from exit_calibration_profiles
               order by updated_at desc limit 12"""
        ).fetchall()
        q = conn.execute("""select status, count(*) from hft_backfill_queue group by status""").fetchall()
        qrows = conn.execute(
            """select symbol, status, detail, updated_at from hft_backfill_queue
               order by id desc limit 6"""
        ).fetchall()
        # 2026-12-01: SÜTUN ALIAS ZORUNLU. `_HybridRow` sütun ADIYLA saklar;
        # iki `count(*)` ifadesi de "count" adını aldığı için sözlükte
        # birleşiyordu → r[4] IndexError (canlı 500). Ayrıca vwap kolonu yoksa
        # (migration gecikmesi) 500 yerine fiyatsız liste döner.
        try:
            cov = conn.execute(
                """select symbol, count(*) as toplam, min(minute_ts) as ilk,
                          max(minute_ts) as son,
                          count(*) filter (where vwap is not null) as fiyatli
                   from hft_minute_features group by symbol
                   order by toplam desc limit 12"""
            ).fetchall()
        except Exception:  # noqa: BLE001
            conn.rollback()
            cov = conn.execute(
                """select symbol, count(*) as toplam, min(minute_ts) as ilk,
                          max(minute_ts) as son
                   from hft_minute_features group by symbol
                   order by toplam desc limit 12"""
            ).fetchall()
        last = conn.execute("select max(ts), count(*) from exit_signal_log").fetchone()
        return prof, q, qrows, cov, last

    prof, q, qrows, cov, last = await database._run_db(op)
    return {
        "ok": True,
        "profiles": [
            {
                "symbol": r.get("symbol"),
                "n_tops": r.get("n_tops"),
                "window": r.get("pencere"),
                "retreat_pct": r.get("esik"),
                "tepe_orani": r.get("tepe"),
                "exit_edge": r.get("kenar"),
                "updated_at": (
                    r.get("guncel").isoformat() if hasattr(r.get("guncel"), "isoformat") else str(r.get("guncel"))
                ),
            }
            for r in prof
        ],
        "queue_counts": {str(r[0]): int(r[1]) for r in q},
        "queue": [
            {
                "symbol": r[0],
                "status": r[1],
                "detail": r[2],
                "updated_at": r[3].isoformat() if hasattr(r[3], "isoformat") else str(r[3]),
            }
            for r in qrows
        ],
        "coverage": [
            {
                "symbol": r.get("symbol"),
                "minutes": int(r.get("toplam") or 0),
                "from": str(r.get("ilk")),
                "to": str(r.get("son")),
                # fiyat (vwap) dolan dakika — backfill ilerlemesi
                "with_price": int(r.get("fiyatli") or 0),
            }
            for r in cov
        ],
        "last_signal_at": (
            last[0].isoformat()
            if last and hasattr(last[0], "isoformat")
            else (str(last[0]) if last and last[0] else None)
        ),
        "signal_count": int(last[1]) if last else 0,
        # 2026-12-01: "0 sinyal" SESSİZ kalmasın — döngü neden yazmadığını söyler.
        "signal_loop": exit_signal_health(),
    }


@app.post("/api/hft/backfill/{symbol}")
async def hft_backfill_enqueue(symbol: str, request: Request):
    """Elle veri tamamlama + kalibrasyon tetikle."""
    _require_user(request)
    sym = symbol.upper()
    now_ts = time.time()

    def op(conn):
        active = conn.execute(
            "select 1 from hft_backfill_queue where symbol=%s and status in ('queued','running')", (sym,)
        ).fetchone()
        if active:
            return False
        conn.execute(
            """insert into hft_backfill_queue (symbol, hours_from, hours_to, status, detail)
               values (%s, to_timestamp(%s), to_timestamp(%s), 'queued', 'manual')""",
            (sym, now_ts - 60 * 86400, now_ts),
        )
        conn.commit()
        return True

    created = await database._run_db(op)
    return {"ok": True, "queued": created, "symbol": sym}


@app.get("/api/binance/trailing")
async def binance_trailing_list(request: Request):
    """Aktif trailing korumaları (oturum açmış kullanıcı)."""
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    return {
        "ok": True,
        "guards": trailing_guard.snapshot(int(user["id"])),
        "arm_profit_pct": trailing_guard.ARM_PROFIT_PCT_DEFAULT,
        # Otomatik modda eşik ATR'den seçilir; burada yalnız ATR okunamazsa
        # kullanılacak güvenli varsayılan raporlanır (eskiden sabit 35 dönüyordu).
        "giveback_pct": trailing_guard.AUTO_GIVEBACK_FALLBACK_PCT,
        "giveback_mode": "atr",
    }


@app.get("/api/binance/trailing/exits")
async def binance_trailing_exits(request: Request, limit: int = 100):
    """ÖLÇÜM: gerçek trailing çıkışları + özet (yakalama oranı, kayma, çıkış sonrası kaçan)."""
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    limit = max(1, min(500, int(limit or 100)))
    cols = (
        "id, symbol, reason, entry_price, peak_price, trigger_price, decision_price, fill_price, qty, "
        "giveback_pct, atr_pct, armed, extract(epoch from guard_started_at), extract(epoch from exited_at), "
        "post_high_30m, post_low_30m"
    )
    names = [
        "id", "symbol", "reason", "entry_price", "peak_price", "trigger_price", "decision_price", "fill_price",
        "qty", "giveback_pct", "atr_pct", "armed", "guard_started_at", "exited_at", "post_high_30m", "post_low_30m",
    ]

    def op(conn):
        return conn.execute(
            f"select {cols} from trailing_guard_exits where user_id=%s order by exited_at desc limit %s",
            (int(user["id"]), limit),
        ).fetchall()

    try:
        rows = await database._run_db(op)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing exits okunamadi: %s", exc)
        rows = []
    items = [dict(zip(names, r)) for r in rows or []]
    return {
        "ok": True,
        "summary": trailing_guard.summarize_exits(items),
        "exits": [trailing_guard.exit_metrics(i) for i in items],
    }


@app.post("/api/binance/trailing/enable")
async def binance_trailing_enable(payload: dict, request: Request):
    """Kârda olan pozisyon için trailing korumasını başlat (GERÇEK EMİR riski)."""
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    symbol = str(payload.get("symbol") or "").strip().upper()
    if not symbol:
        raise HTTPException(status_code=422, detail="symbol gerekli")
    try:
        entry = float(payload.get("entry_price") or 0)
    except (TypeError, ValueError):
        entry = 0.0
    if entry <= 0:
        raise HTTPException(status_code=422, detail="entry_price pozitif olmalı")
    try:
        state = trailing_guard.enable(
            int(user["id"]),
            symbol,
            entry,
            giveback_pct=payload.get("giveback_pct"),
            arm_profit_pct=payload.get("arm_profit_pct"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # 2026-11-30 (kullanıcı kararı): AÇILIŞTA mevcut emirler iptal edilir —
    # OCO, stop, limit fark etmez; trailing tek koruma olur. TP/SL yalnız
    # "tetik satışı başarısız olursa OCO geri kur" yedeği için saklanır.
    cancelled: list[str] = []
    fallback_tp = 0.0
    fallback_sl = 0.0
    # ATR hesabı iptal bloğu hata verse de çalışabilsin diye ÖNCEDEN tanımlanır.
    symbol_u = state.symbol if "_" in state.symbol else f"{state.asset}_TRY"
    try:
        api_key, api_secret = await _decrypt_binance_creds(request, user=user)
        if not await asyncio.to_thread(get_symbol_filters, api_key, api_secret, symbol_u):
            alt = f"{state.asset}_USDT"
            if await asyncio.to_thread(get_symbol_filters, api_key, api_secret, alt):
                symbol_u = alt
        try:
            orders = await asyncio.to_thread(get_open_orders, api_key, api_secret, symbol_u, [symbol_u])
        except Exception as exc:
            logger.warning("trailing acilis %s: acik emirler okunamadi: %s", symbol_u, exc)
            orders = []
        for order in orders or []:
            legs = order.get("orderList") if isinstance(order.get("orderList"), list) else [order]
            for leg in legs:
                if not isinstance(leg, dict):
                    continue
                otype = str(leg.get("type") or "").upper()
                price = float(leg.get("price") or 0)
                stop = float(leg.get("stopPrice") or leg.get("stop_price") or 0)
                if otype in {"LIMIT_MAKER", "LIMIT", "TAKE_PROFIT_LIMIT"} and price > 0:
                    fallback_tp = max(fallback_tp, price)
                if stop > 0:
                    fallback_sl = max(fallback_sl, stop)
            oid = order.get("orderId") or order.get("order_id")
            try:
                await asyncio.to_thread(cancel_order, api_key, api_secret, oid, symbol_u)
                cancelled.append(str(oid))
            except Exception as exc:
                logger.warning("trailing acilis %s: emir iptal edilemedi (%s): %s", symbol_u, oid, exc)
        trailing_guard.set_cancel_context(state, cancelled, fallback_tp, fallback_sl)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — iptal edilemese de koruma başlar
        logger.warning("trailing acilis %s: emir iptal turu atlandi: %s", state.symbol, exc)

    # 2026-11-30 (kullanıcı kararı): geri çekilme ORANI elle verilmezse ATR'den
    # türetilir (1,2 × ATR(15m), [%2..%25]). Elle verilirse ona saygı duyulur.
    manual_giveback = payload.get("giveback_pct")
    # ATR her durumda okunur: silahlanma eşiği ve kademeli sıkılaşma da kullanır.
    try:
        _atr = await _trailing_atr_pct(symbol_u)
    except Exception:
        _atr = None
    state.atr_pct = float(_atr or 0)
    state.atr_updated_at = time.time()
    if manual_giveback in (None, "", 0, 0.0):
        state.giveback_pct = trailing_guard.auto_giveback_pct(_atr)
        state.giveback_source = "atr" if _atr else "default"
        logger.info(
            "trailing %s: geri çekilme ATR'den secildi ATR%%=%s -> %%%.1f",
            state.symbol,
            f"{_atr:.2f}" if _atr else "yok",
            state.giveback_pct,
        )
    else:
        state.giveback_source = "manual"

    # GÜVENLİK KATMANI: emirler iptal edildi → borsaya HEMEN zarar-kes emri koy.
    # Kurulamazsa koruma yine başlar ama hata panele döner (kullanıcı bilsin).
    try:
        okunan = _trailing_guard_price_age(state.asset)
        if okunan is None:
            state.stop_error = "fiyat okunamadı — borsaya stop konamadı (döngü yeniden dener)"
        else:
            state.stop_moved_at = 0.0
            await _trailing_sync_stop(state, okunan[0])
            if not state.stop_order_id and not state.stop_error:
                state.stop_error = (
                    f"fiyat zarar-kes seviyesine ({trailing_guard.desired_stop_price(state):.8g}) çok yakın "
                    "ya da altında — borsaya stop konamadı"
                )
    except Exception as exc:  # noqa: BLE001
        state.stop_error = f"stop kurulamadı: {exc}"
        logger.error("trailing acilis %s: stop kurulamadi: %s", state.symbol, exc)
    await _trailing_persist(state)

    logger.info(
        "trailing koruma ACILDI user=%s %s giris=%.8f giveback=%.1f%% iptal_edilen=%s",
        user["username"],
        state.symbol,
        state.entry_price,
        state.giveback_pct,
        cancelled,
    )
    out = state.as_dict()
    out["cancelled"] = cancelled
    return {"ok": True, "guard": out}


@app.post("/api/binance/trailing/disable")
async def binance_trailing_disable(payload: dict, request: Request):
    """Trailing korumasını kaldır (borsadaki OCO emri ETKİLENMEZ)."""
    principal = _require_user(request)
    user = await database.get_user_by_username(str(principal.get("username") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    symbol = str(payload.get("symbol") or "").strip().upper()
    # Borsadaki zarar-kes emri BİLEREK yerinde bırakılır: korumayı kapatmak
    # pozisyonu stopsuz bırakmamalı. Kullanıcı isterse açık emirlerden iptal eder.
    onceki = trailing_guard.get(int(user["id"]), symbol) if symbol else None
    kalan_stop = onceki.stop_price if (onceki and onceki.stop_order_id) else None
    removed = trailing_guard.disable(int(user["id"]), symbol) if symbol else False
    if symbol:
        await _trailing_forget(int(user["id"]), symbol)
    return {
        "ok": True,
        "removed": removed,
        "stop_left_on_exchange": kalan_stop,
        "guards": trailing_guard.snapshot(int(user["id"])),
    }


@app.post("/api/binance/cancel-order")
async def binance_cancel_order(payload: dict, request: Request):
    """Binance TR açık emrini iptal eder (oturum açmış kullanıcı)."""
    _require_user(request)
    order_id = payload.get("order_id") or payload.get("orderId")
    if not order_id:
        raise HTTPException(status_code=422, detail="order_id zorunludur")
    symbol = str(payload.get("symbol") or "")
    api_key, api_secret = await _decrypt_binance_creds(request)
    try:
        res = await asyncio.to_thread(cancel_order, api_key, api_secret, order_id, symbol)
        _actor, _actor_role = _session_identity(request)
        await log_user_action(
            _actor,
            _actor_role,
            "trade",
            "BINANCE_TR_CANCEL_ORDER",
            target=str(order_id),
            details={"order_id": order_id, "symbol": symbol},
            request=request,
        )
        return {"ok": True, "result": res}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Emir iptal edilemedi: {exc}")


# 2026-10-20 (canlı WLD): /orders/cancel cevabı döndükten sonra /account/spot kilitli miktarı bir süre daha
# KİLİTLİ gösterebiliyor (3481 WLD pozisyon, eski stop iptal edildi, ilk okuma 1790 boşta dedi → 422 +
# stop geri kuruldu). İptal sonrası bakiye önbellek ATLANARAK kısa aralıklarla yoklanır; istenen miktar
# boşa düşünce devam edilir, düşmezse eski 422 yolu (stop geri kurma) aynen çalışır.
_SL_TP_SETTLE_TRIES = 6
_SL_TP_SETTLE_SLEEP_SEC = 0.5


async def _restore_cancelled_stops(
    api_key: str,
    api_secret: str,
    symbol_u: str,
    asset: str,
    cancelled: list[dict],
    fallback_qty: float,
    step: float,
    tick: float,
) -> list[dict]:
    """set-sl-tp: iptal edilen eski emirlerden ZARAR KES (stop) olanları aynı parametrelerle geri kurar (en iyi çaba)."""
    restored: list[dict] = []
    for ex in cancelled:
        try:
            sp = float(ex.get("stopPrice") or 0)
            if sp <= 0:
                continue  # stop emri değil (saf limit TP) — geri kurmaya değmez
            re_qty = float(ex.get("origQty") or 0) or fallback_qty
            if step and step > 0:
                re_qty = floor_to_step(re_qty, step)
            if re_qty <= 0:
                continue
            limit_px = float(ex.get("price") or 0) or None
            await asyncio.to_thread(
                place_stop_loss_sell, api_key, api_secret, symbol_u, re_qty, sp, limit_px or None, step, tick
            )
            restored.append({"orderId": ex.get("orderId"), "stopPrice": sp, "qty": re_qty})
        except Exception as rexc:
            logger.error(
                "İptal edilen stop emri geri kurulamadı | asset=%s stop=%s | %s", asset, ex.get("stopPrice"), rexc
            )
    return restored


@app.post("/api/binance/set-sl-tp")
async def binance_set_sl_tp(payload: dict, request: Request):
    """Açık pozisyona SL/TP/OCO emri kurar (oturum açmış kullanıcı)."""
    principal, user = await _require_live_user(
        request,
        "Gerçek emir gönderimi kapalı — Ayarlar > 'GERÇEK SATIŞ' anahtarını açın",
        "Gerçek Binance işlemleri sunucu tarafında ENABLE_REAL_BINANCE_SELL=1 ile kapatılmış",
    )

    api_key, api_secret = await _decrypt_binance_creds(request, user=user)
    asset = str(payload.get("asset") or "").upper().strip()
    if not asset or asset == "TRY":
        raise HTTPException(status_code=422, detail="Geçersiz varlık")

    mode = str(payload.get("mode") or "OCO").upper().strip()
    if mode not in ("OCO", "SL_ONLY", "TP_ONLY"):
        raise HTTPException(status_code=422, detail="Geçersiz mod (OCO, SL_ONLY veya TP_ONLY olmalı)")

    # Sembol ve filtreleri çöz
    symbol_u, filters = None, None
    for quote in ("TRY", "USDT"):
        cand = f"{asset}_{quote}"
        f = await asyncio.to_thread(get_symbol_filters, api_key, api_secret, cand)
        if f:
            symbol_u, filters = cand, f
            break
    if not symbol_u:
        raise HTTPException(status_code=422, detail=f"{asset} için uygun işlem çifti (TRY/USDT) bulunamadı")

    # FİYAT İLİŞKİSİ DOĞRULAMASI — iptalden ÖNCE: reddedilen istek mevcut korumayı silmemeli.
    # Binance TR (OCO, SELL): TP > son fiyat > SL. Son fiyat bilinmiyorsa yalnız TP/SL ilişkisi denetlenir.
    from app import sl_tp_rules
    from app.routers.binance_trade import BinanceExchange

    try:
        _last_px = await BinanceExchange(api_key, api_secret).price(symbol_u)
    except Exception:
        _last_px = None
    _rule_err = sl_tp_rules.validate_sl_tp(mode, _last_px, payload.get("tp_price"), payload.get("sl_price"))
    if _rule_err:
        raise HTTPException(status_code=422, detail=_rule_err)

    # 2026-10-16 (basit arayüz): İPTALDEN ÖNCE doğrulanabilen her şey burada doğrulanır; iptalden sonra oluşan HERHANGİ
    # bir hata (bakiye yetersiz 422 dahil) eski stop emirlerinin geri kurulmasını tetikler (pozisyon korumasız kalmaz).
    req_qty = payload.get("quantity")
    try:
        qty_req = None if req_qty in (None, "", "all") else float(req_qty)
        sl_limit_price = float(payload.get("sl_limit_price") or 0) if payload.get("sl_limit_price") else None
        tp_price = float(payload.get("tp_price") or 0)
        sl_price = float(payload.get("sl_price") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Geçersiz miktar veya fiyat")
    if qty_req is not None and qty_req <= 0:
        raise HTTPException(status_code=422, detail="Miktar 0'dan büyük olmalı")
    if mode == "OCO" and filters and filters.get("oco_enable") is False:
        raise HTTPException(
            status_code=422,
            detail=f"{symbol_u} paritesinde Binance TR OCO emri desteklenmiyor (ocoEnable=0). Lütfen 'Zarar Kes (SL)' veya 'Kâr Al (TP)' modunu tekil olarak kullanın.",
        )
    step = float((filters or {}).get("step_size") or 0)
    min_qty = float((filters or {}).get("min_qty") or 0)
    tick = float((filters or {}).get("tick_size") or 0)

    try:
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR hesap bilgisi alınamadı: {exc}")
    row = next((b for b in balances if str(b.get("asset") or "").upper() == asset), None)
    free = float(row.get("free", 0) or 0) if row else 0.0
    locked = float(row.get("locked", 0) or 0) if row else 0.0
    # Eski emirler iptal edilecekse kilitli miktar da serbest kalır; aksi halde yalnız boştaki bakiye kullanılabilir.
    reachable = free + (locked if payload.get("cancel_existing") else 0.0)
    if qty_req is None and reachable <= 0:
        raise HTTPException(status_code=422, detail="Miktar 0'dan büyük olmalı")
    if qty_req is not None and qty_req > reachable + 1e-9:
        raise HTTPException(
            status_code=422,
            detail=f"Boşta bakiye yetersiz ({free:.6f} {asset} boşta). Mevcut açık emir varsa 'Önceki emirleri iptal et' seçeneğini işaretleyin.",
        )

    # Mevcut açık satış emirlerini iptal etme (cancel_existing=True)
    #
    # DENETİM (2026-10-07): Binance TR'de yeni koruyucu emir ESKİ emir İPTAL
    # EDİLMEDEN yerleştirilemez (eski emir varlığı kilitler → "bakiye yetersiz").
    # Bu yüzden sıra "iptal → yerleştir" olmak ZORUNDA ve arada KİLİTSİZ BİR
    # PENCERE kalır: yerleştirme başarısız olursa pozisyon STOP'Suz kalır.
    # Pencere kapatılamadığı için (borsa kısıtı) riski şu şekilde azaltıyoruz:
    # iptalden ÖNCE emirlerin TAM gövdeleri saklanır ve yerleştirme başarısız
    # olursa `except` bloğunda EN AZ zarar-kes (stop) emri geri konur. Aksi
    # halde kullanıcı "SL kuruldu" sanırken korumasız kalırdı.
    _cancelled_sells: list[dict] = []
    if payload.get("cancel_existing"):
        try:
            existing = await asyncio.to_thread(get_open_orders, api_key, api_secret, symbol_u)
        except Exception as exc:
            existing = []
            logger.warning("Eski emirler okunamadı: %s", exc)
        for ex in existing:
            if str(ex.get("side")).upper() not in ("SELL", "1") or not ex.get("orderId"):
                continue
            # 2026-10-20: emir başına deneme — biri iptal edilemezse "iptal edildi" SAYILMAZ (geri kurulup çift
            # stop oluşmaz) ve kalan emirler yine iptal edilir (eskiden tek try tüm döngüyü kesiyordu).
            try:
                await asyncio.to_thread(cancel_order, api_key, api_secret, ex["orderId"], symbol_u)
                _cancelled_sells.append(dict(ex))
            except Exception as exc:
                logger.warning("Eski emir iptal edilemedi (orderId=%s %s): %s", ex.get("orderId"), symbol_u, exc)

    qty = 0.0
    try:
        if _cancelled_sells:
            # İptal sonrası serbest kalan bakiyeyi yeniden oku (iptal öncesi değer kilitli miktarı içermez).
            # 2026-10-20: borsa serbest bırakmayı geç yansıtabiliyor → önbelleksiz kısa yoklama (bkz. _SL_TP_SETTLE_*).
            need = qty_req if qty_req is not None else reachable
            for attempt in range(_SL_TP_SETTLE_TRIES):
                balances = await asyncio.to_thread(get_account_balance, api_key, api_secret, force_refresh=True)
                row = next((b for b in balances if str(b.get("asset") or "").upper() == asset), None)
                free = float(row.get("free", 0) or 0) if row else 0.0
                if free + 1e-9 >= need:
                    break
                if attempt < _SL_TP_SETTLE_TRIES - 1 and _SL_TP_SETTLE_SLEEP_SEC > 0:
                    await asyncio.sleep(_SL_TP_SETTLE_SLEEP_SEC)
        qty = free if qty_req is None else qty_req
        if qty <= 0:
            raise HTTPException(status_code=422, detail="Miktar 0'dan büyük olmalı")
        if qty > free + 1e-9:
            raise HTTPException(
                status_code=422,
                detail=f"Boşta bakiye yetersiz ({free:.6f} {asset} boşta). Mevcut açık emir varsa 'Önceki emirleri iptal et' seçeneğini işaretleyin.",
            )

        # Miktar step_size'a göre küçüğe yuvarlanmalı (ör. F_TRY stepSize=1 → 64972.395 → 64972)
        if step and step > 0:
            qty = floor_to_step(qty, step)  # 2026-10-18: Decimal-kesin (eski math.floor float kayması)

        if qty <= 0:
            raise HTTPException(status_code=422, detail="Miktar step_size'a yuvarlandıktan sonra 0 oldu")
        if min_qty and qty < min_qty:
            raise HTTPException(status_code=422, detail=f"Miktar minimum lot büyüklüğünden ({min_qty}) küçük")

        if mode == "OCO":
            if tp_price <= 0 or sl_price <= 0:
                raise HTTPException(
                    status_code=422, detail="OCO için hem Kâr Al (TP) hem Zarar Kes (SL) fiyatı girilmelidir"
                )
            if tp_price <= sl_price:
                raise HTTPException(
                    status_code=422, detail="Kâr Al (TP) fiyatı Zarar Kes (SL) fiyatından büyük olmalıdır"
                )
            res = await asyncio.to_thread(
                place_oco_sell, api_key, api_secret, symbol_u, qty, tp_price, sl_price, sl_limit_price, step, tick
            )
        elif mode == "SL_ONLY":
            if sl_price <= 0:
                raise HTTPException(status_code=422, detail="Zarar Kes (SL) fiyatı girilmelidir")
            res = await asyncio.to_thread(
                place_stop_loss_sell, api_key, api_secret, symbol_u, qty, sl_price, sl_limit_price, step, tick
            )
        else:  # TP_ONLY
            if tp_price <= 0:
                raise HTTPException(status_code=422, detail="Kâr Al (TP) fiyatı girilmelidir")
            res = await asyncio.to_thread(place_limit_sell, api_key, api_secret, symbol_u, qty, tp_price, step, tick)
    except Exception as exc:
        is_http = isinstance(exc, HTTPException)
        if not is_http:
            import traceback

            logger.error(
                "BINANCE_SET_SL_TP HATA | asset=%s mode=%s qty=%s tp=%s sl=%s | %s\n%s",
                asset,
                mode,
                qty,
                payload.get("tp_price"),
                payload.get("sl_price"),
                exc,
                traceback.format_exc(),
            )
        if not _cancelled_sells:
            if is_http:
                raise
            raise HTTPException(status_code=502, detail=f"Emir gönderilemedi: {exc}")
        # DENETİM (2026-10-07): Yeni emir yerleştirilemedi ama iptal ettiğimiz
        # eski emir(ler) gitti → pozisyon korumasız kalırdı. Yerleştirmeden önce
        # sakladığımız emirler arasında bir ZARAR KES (stop) varsa aynı
        # parametrelerle geri kurmayı dene; kurulursa kullanıcıya hangi emrin
        # geri konduğunu bildir, kurulamazsa açıkça "KORUMASIZ" uyarısı ver.
        # 2026-10-16: bu yol artık iptalden SONRAKİ doğrulama hatalarını (bakiye yetersiz 422 vb.) da kapsar.
        restored = await _restore_cancelled_stops(
            api_key, api_secret, symbol_u, asset, _cancelled_sells, qty, step, tick
        )
        base = exc.detail if is_http else f"Emir gönderilemedi: {exc}"
        detail = str(base)
        if restored:
            detail += f" | İptal edilen {len(restored)} stop emri geri kuruldu (pozisyon korumalı)"
        else:
            detail += " | UYARI: iptal edilen eski emirler geri kurulamadı — pozisyon KORUMASIZ olabilir, kontrol edin"
        raise HTTPException(status_code=exc.status_code if is_http else 502, detail=detail)

    _actor, _actor_role = _session_identity(request)
    await log_user_action(
        _actor,
        _actor_role,
        "trade",
        f"BINANCE_TR_SET_{mode}",
        target=asset,
        details={"asset": asset, "mode": mode, **res},
        request=request,
    )
    return {"ok": True, "mode": mode, **res}


@app.get("/api/binance/fee-mode")
async def binance_fee_mode_get(request: Request):
    """Binance TR komisyon modu (BNB ile komisyon) — salt okunur.

    Binance TR API'sinde BNB-burn ucu yok: `bnb_burn_supported=false`,
    `spot_bnb_burn=null`. Komisyon oranları ve BNB bakiyesi hesap cevabından gelir.
    """
    api_key, api_secret = await _decrypt_binance_creds(request)
    from app import binance_tr_private as _btr

    try:
        res = await asyncio.to_thread(_btr.get_fee_mode, api_key, api_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR komisyon bilgisi alınamadı: {exc}")
    # 2026-10-16 (maliyet/çıkış): paper komisyon varsayımı (BNB modeli) ve hesapla
    # farkı YALNIZ GÖSTERİLİR — config hesaptan otomatik DEĞİŞTİRİLMEZ (karar operatörün).
    # `taker_commission` get_fee_mode'da ORAN'a normalize edilmiştir (0.001 = %0,1).
    try:
        from app import paper_ledger as _pl

        model = _pl.commission_model()
        res = dict(res or {})
        res["paper_commission_model"] = model
        taker = res.get("taker_commission")
        eff = float(model.get("effective") or 0.0)
        if isinstance(taker, (int, float)) and eff > 0:
            res["account_vs_paper_diff_pct"] = round((float(taker) - eff) / eff * 100.0, 2)
        else:
            res["account_vs_paper_diff_pct"] = None
        # 2026-10-17: maker oranı da karşılaştırılır (kâr al bekleyen LIMIT = maker).
        maker = res.get("maker_commission")
        meff = float(model.get("maker_effective") or 0.0)
        if isinstance(maker, (int, float)) and meff > 0:
            res["account_vs_paper_maker_diff_pct"] = round((float(maker) - meff) / meff * 100.0, 2)
        else:
            res["account_vs_paper_maker_diff_pct"] = None
    except Exception:  # noqa: BLE001 — model özeti hesap cevabını düşürmesin
        logger.debug("fee-mode: paper komisyon modeli eklenemedi", exc_info=True)
    return res


@app.post("/api/binance/fee-mode")
async def binance_fee_mode_set(payload: dict, request: Request):
    """BNB ile komisyon modunu değiştirir (gövde: {"spot_bnb_burn": bool, "confirm": true}).

    Binance TR bu işlem için API ucu sunmuyor → 501 ve açıklayıcı mesaj döner.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("spot_bnb_burn"), bool):
        raise HTTPException(status_code=400, detail="spot_bnb_burn true/false olmalı")
    if payload.get("confirm") is not True:
        raise HTTPException(status_code=400, detail="Komisyon modu değişikliği için confirm=true gerekli")
    spot_bnb_burn = payload["spot_bnb_burn"]

    principal, user = await _require_live_user(
        request,
        "Gerçek Binance işlemleri kapalı — Ayarlar > 'GERÇEK SATIŞ' anahtarını açın",
        "Gerçek Binance işlemleri sunucu tarafında ENABLE_REAL_BINANCE_SELL=1 ile kapatılmış",
    )

    api_key, api_secret = await _decrypt_binance_creds(request, user=user)
    from app import binance_tr_private as _btr

    try:
        res = await asyncio.to_thread(_btr.set_fee_mode, api_key, api_secret, spot_bnb_burn)
    except NotImplementedError as exc:
        raise HTTPException(status_code=501, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Komisyon modu değiştirilemedi: {exc}")

    _actor, _actor_role = _session_identity(request)
    await log_user_action(
        _actor,
        _actor_role,
        "trade",
        "BINANCE_TR_SET_FEE_MODE",
        target="BNB",
        details={"spot_bnb_burn": spot_bnb_burn},
        request=request,
    )
    return {"ok": True, **(res if isinstance(res, dict) else {})}


def _day_pnl_attribution(
    sell_time_ms: float, last_buy_ms: float | None, start_ms: float, end_ms: float
) -> tuple[bool, bool]:
    """(gosterim_gunu, gunluk_kz) — 2026-12-01 düzeltmesi.

    ÖNCEKİ HATA: satış yalnız "son alımın günü" ise işleniyordu; **dün alıp bugün
    satan** kullanıcının gerçekleşen kârı bugünün GÜNLÜK K/Z'sine HİÇ girmiyordu
    (satır düne yazılıyor, günlük toplam eksik kalıyordu).

    Yeni sözleşme:
      gosterim_gunu : satış, girişin (son alım) gününde gösterilir → gidiş-dönüş
                      aynı satırda görünür (UI mantığı korunur)
      gunluk_kz     : satışın GERÇEKLEŞTİĞİ güne yazılır → GÜNLÜK NET K/Z doğru
    """
    anchor = last_buy_ms if last_buy_ms is not None else sell_time_ms
    return (start_ms <= anchor < end_ms, start_ms <= sell_time_ms < end_ms)


@app.get("/api/binance/trades-day")
async def binance_trades_day(request: Request, date: str, limit_per_symbol: int = 200):
    """Seçilen günün (YYYY-MM-DD, TR saatine göre) TÜM alım/satım işlemleri.

    Binance TR'de sembolsüz işlem geçmişi ucu yoktur; bu yüzden varlık
    havuzundan (mevcut bakiyeler + geçmişte görülmüş varlıklar) türetilen
    {ASSET}_TRY / {ASSET}_USDT çiftleri paralel sorgulanır. Sonuç zamana
    göre sıralı döner; gün bazında 60 sn cache'lenir.
    """
    try:
        day_start = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=3)))
    except ValueError:
        raise HTTPException(status_code=422, detail="date YYYY-MM-DD formatında olmalı")
    day_end = day_start + timedelta(days=1)
    start_ms = int(day_start.timestamp() * 1000)
    end_ms = int(day_end.timestamp() * 1000)

    # ÇOK KULLANICILI (2026-09-19): cache ve görülmüş varlık havuzu kullanıcıya özel.
    principal = _require_user(request)
    username = str(principal.get("username") or "").strip()
    user = await database.get_user_by_username(username)
    if not user:
        raise HTTPException(status_code=401, detail="Kullanıcı bulunamadı")
    user_id = int(user["id"])

    now_ts = time.time()
    cache_key = (user_id, date)
    cache = _binance_day_trades_cache.get(cache_key)
    if cache and cache[0] > now_ts:
        return cache[1]
    # 2026-10-18: anahtar çözümü cache kontrolünden SONRA (isabette Fernet + ikinci sorgu yok).
    api_key, api_secret = await _decrypt_binance_creds(request, user=user)

    # In-flight coalescing: aynı anda gelen paralel istekleri tek bir görevde birleştir
    task = _binance_day_trades_inflight.get(cache_key)
    if task is not None and not task.done():
        return await asyncio.shield(task)

    async def _do_fetch_day_trades():
        try:
            return await _compute_binance_trades_day(
                api_key, api_secret, username, user_id, date, start_ms, end_ms, limit_per_symbol
            )
        finally:
            _binance_day_trades_inflight.pop(cache_key, None)

    fetch_task = asyncio.create_task(_do_fetch_day_trades())
    _binance_day_trades_inflight[cache_key] = fetch_task
    return await asyncio.shield(fetch_task)


async def _compute_binance_trades_day(
    api_key: str,
    api_secret: str,
    username: str,
    user_id: int,
    date: str,
    start_ms: int,
    end_ms: int,
    limit_per_symbol: int,
) -> dict:
    now_ts = time.time()
    # Varlık havuzu: mevcut bakiyeler + daha önce görülmüş varlıklar
    # (tamamen satılmış varlıkların o günkü işlemleri kaçmasın).
    try:
        balances = await asyncio.to_thread(get_account_balance, api_key, api_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR hesap bilgisi alınamadı: {exc}")
    current_assets = {
        str(b.get("asset") or "").upper()
        for b in balances
        if float(b.get("free", 0) or 0) > 0 or float(b.get("locked", 0) or 0)
    }
    known_assets = await _load_seen_binance_assets(username)
    assets = sorted(current_assets | known_assets | {"USDT"})
    # 2026-10-18: havuz yalnız DEĞİŞTİYSE ve kritik yol dışında yazılır.
    if current_assets - known_assets:
        _spawn_background(
            _save_seen_binance_assets(username, _trim_seen_assets(current_assets | known_assets, current_assets))
        )

    # Varlık → mevcut sembol çiftleri (sıra: TRY önce)
    # Rate limit dostu eşzamanlılık (Semaphore: 3) ve nazik istek aralığı
    sem: asyncio.Semaphore = asyncio.Semaphore(3)

    slow_symbols: list[str] = []

    async def fetch_symbol(sym_concat: str) -> list[dict]:
        async with sem:
            await asyncio.sleep(0.06)
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(
                        get_trade_history,
                        api_key,
                        api_secret,
                        sym_concat,
                        start_ms,
                        end_ms,
                        max(1, min(limit_per_symbol, 1000)),
                        0,
                    ),
                    timeout=BINANCE_TRADES_SYMBOL_TIMEOUT,
                )
            except (asyncio.TimeoutError, TimeoutError):
                slow_symbols.append(sym_concat)
                logger.debug(
                    "Binance TR gün işlemleri %s: zaman aşımı (%.1fs)", sym_concat, BINANCE_TRADES_SYMBOL_TIMEOUT
                )
                return []
            except Exception as exc:
                logger.debug("Binance TR gün işlemleri %s: %s", sym_concat, exc)
                return []

    # 2026-10-18: aday başına ayrı to_thread(get_symbol_filters) yerine sembol kümesi TEK
    # iş parçacığı turunda süzülür (liste 6 saat cache'li; döngü yalnız sözlük okur).
    # Mevcut bakiyeler ÖNCE gelir; sembol sınırı aşılırsa havuzdan gelenler kırpılır.
    sirali = sorted(assets, key=lambda a: (a not in current_assets, a))
    if BINANCE_TRADES_SYMBOL_MAX > 0:
        sirali = sirali[:BINANCE_TRADES_SYMBOL_MAX]
    cand_list = [f"{asset}_{quote}" for asset in sirali if asset != "TRY" for quote in ("TRY", "USDT")]

    def _existing_symbols() -> list[str]:
        return [c for c in cand_list if get_symbol_filters(api_key, api_secret, c)]

    valid_syms = await asyncio.to_thread(_existing_symbols)

    async def fetch_try_rates() -> tuple[float, float]:
        usdt_try = 0.0
        bnb_try = 0.0
        try:
            rates = await binance_tr_public.ticker_price(["USDTTRY", "BNBTRY"])
            for row in rates if isinstance(rates, list) else []:
                s = str(row.get("symbol") or "").upper().replace("_", "")
                if s == "USDTTRY":
                    usdt_try = float(row.get("price") or 0)
                elif s == "BNBTRY":
                    bnb_try = float(row.get("price") or 0)
        except Exception:
            pass
        if bnb_try == 0.0 and usdt_try > 0:
            try:
                bnb_u = await binance_tr_public.ticker_price(["BNBUSDT"])
                for row in bnb_u if isinstance(bnb_u, list) else []:
                    if str(row.get("symbol") or "").upper().replace("_", "") == "BNBUSDT":
                        bnb_try = float(row.get("price") or 0) * usdt_try
            except Exception:
                pass
        return usdt_try, bnb_try

    tasks: list = [fetch_symbol(c) for c in valid_syms]
    # Kur (USDTTRY/BNBTRY) sorgusu gün işlemleriyle AYNI gather içinde.
    *results, (usdt_try, bnb_try) = await asyncio.gather(*tasks, fetch_try_rates())
    if slow_symbols:
        # Sembol başına ayrı uyarı log'u dolduruyordu; istek başına tek özet satır.
        logger.warning(
            "Binance TR gün işlemleri: %d/%d sembol zaman aşımına uğradı (%.1fs): %s%s",
            len(slow_symbols),
            len(valid_syms),
            BINANCE_TRADES_SYMBOL_TIMEOUT,
            ", ".join(slow_symbols[:5]),
            " …" if len(slow_symbols) > 5 else "",
        )
    rows: list[dict] = []
    for part in results:
        rows.extend(part)
    # GÜNLÜK GERÇEKLEŞEN K/Z (FIFO) — Erkan kararı (2026-09-18): günün işlemleri
    # tablosunda eşleşen ALIS->SATIS kar/zararı görünür; toplamı tablo üstündeki
    # özet kutusunda. Her sembolde SATIS fill'leri gün içi ve geçmiş ALIS lotlarıyla
    # eşleştirilir; komisyon TRY değeri BİRİME göre çevrilir (base → × fiyat,
    # TRY → ×1, USDT → × USDTTRY, BNB → × BNBTRY).
    wins = losses = unmatched = 0
    daily_net = daily_gross = 0.0

    by_symbol: dict[str, list[dict]] = {}
    for f in rows:
        by_symbol.setdefault(str(f.get("symbol") or ""), []).append(f)

    # SATIŞ GÜNÜ KURALI — Erkan kararı (2026-10-22): bir satış, satıldığı günde değil, o sembolün
    # satıştan önceki SON ALIMININ gününde listelenir (alış ile satış aynı satırda görünsün).
    # Bu yüzden günde fill'i olan HER sembolün geçmişi (sonu açık: sonraki günlerin satışları da)
    # çekilir: gün içi satışın son alımı önceki günde ise satış bu günden çıkar; gün içi alımın
    # satışı sonraki günde ise satış bu güne gelir. Alımı hiç bulunmayan satış kendi gününde kalır.
    sym_need_hist = list(by_symbol.keys())
    hist_map: dict[str, list[dict]] = {}
    if sym_need_hist:

        async def fetch_hist(s: str):
            async with sem:
                await asyncio.sleep(0.06)
                try:
                    return s, await asyncio.to_thread(get_trade_history, api_key, api_secret, s, None, None, 1000, 0)
                except Exception as exc:
                    logger.debug("Binance TR geçmiş işlem çekme hatası %s: %s", s, exc)
                    return s, []

        hist_results = await asyncio.gather(*(fetch_hist(s) for s in sym_need_hist))
        for s, h_trades in hist_results:
            hist_map[s] = h_trades

    # Sembol bazlı özet: alış/satış miktar ve VWAP'ları + K/Z + komisyon (tek satır)
    symbol_summary: list[dict] = []
    # Güne AİT fill'ler (gün içi alımlar + son alımı bu günde olan satışlar); yanıtın "trades" listesi.
    day_rows: list[dict] = []
    for symbol, fills in by_symbol.items():
        clean_sym = symbol.replace("_", "").upper()
        if clean_sym.endswith("TRY"):
            base_asset = clean_sym[:-3]
            quote_asset = "TRY"
            rate_to_try = 1.0
        elif clean_sym.endswith("USDT"):
            base_asset = clean_sym[:-4]
            quote_asset = "USDT"
            rate_to_try = usdt_try if usdt_try > 0 else 1.0
        elif "_" in symbol:
            parts = symbol.upper().split("_")
            base_asset, quote_asset = parts[0], parts[1]
            rate_to_try = usdt_try if quote_asset == "USDT" and usdt_try > 0 else 1.0
        else:
            base_asset = clean_sym
            quote_asset = "TRY"
            rate_to_try = 1.0

        summary: dict = {
            "symbol": symbol,
            "buy_qty": 0.0,
            "buy_cost_try": 0.0,
            "sell_qty": 0.0,
            "sell_revenue_try": 0.0,
            "realized_pnl_try": 0.0,
            "commission_try": 0.0,
            "fills": 0,
        }
        # 2026-10-18: sembol K/Z yüzdesi GERÇEK eşleşen TRY maliyet tabanından
        # (alış tutarı + alış komisyonu); UI eskiden USDT çiftlerinde quoteQty'den yanlış hesaplıyordu.
        sym_basis_try = 0.0

        # Geçmiş işlemler ile günün işlemlerini birleştir (id bazlı tekilleştirme)
        all_trade_dict: dict[int, dict] = {}
        for t in hist_map.get(symbol, []):
            tid = int(t.get("id") or 0)
            if tid:
                all_trade_dict[tid] = t
        for f in fills:
            tid = int(f.get("id") or 0)
            if tid:
                all_trade_dict[tid] = f
            else:
                all_trade_dict[id(f)] = f

        all_symbol_trades = list(all_trade_dict.values())
        all_symbol_trades.sort(key=lambda f: (float(f.get("time") or 0), int(f.get("id") or 0)))

        lots: list[dict] = []
        last_buy_ms: float | None = None  # satıştan önceki son alımın zamanı (sıralı gezildiği için)
        for f in all_symbol_trades:
            try:
                qty = float(f.get("qty") or 0)
                price = float(f.get("price") or 0)
                comm = float(f.get("commission") or 0)
                t_time = float(f.get("time") or 0)
            except (TypeError, ValueError):
                continue

            # Güne aitlik: alım kendi gününe; satış son alımının gününe (alımı yoksa kendi gününe).
            # 2026-12-01: gösterim günü (giriş günü) ile GÜNLÜK K/Z günü (satış günü) ayrıldı.
            if f.get("isBuyer"):
                last_buy_ms = t_time
                is_today = is_pnl_today = start_ms <= t_time < end_ms
            else:
                is_today, is_pnl_today = _day_pnl_attribution(t_time, last_buy_ms, start_ms, end_ms)
            if is_today:
                summary["fills"] += 1
                day_rows.append(f)

            comm_asset = str(f.get("commissionAsset") or "").upper()
            if comm_asset == "TRY":
                comm_try = comm
            elif comm_asset == "USDT" and usdt_try > 0:
                comm_try = comm * usdt_try
            elif comm_asset == "BNB" and bnb_try > 0:
                comm_try = comm * bnb_try
            elif comm_asset == base_asset and base_asset:
                comm_try = comm * price * rate_to_try
            else:
                comm_try = comm

            if is_today:
                summary["commission_try"] += comm_try

            if f.get("isBuyer"):
                lots.append(
                    {
                        "price": price,
                        "price_try": price * rate_to_try,
                        "qty": qty,
                        "comm_try": comm_try,
                    }
                )
                if is_today:
                    summary["buy_qty"] += qty
                    summary["buy_cost_try"] += qty * price * rate_to_try
                continue

            # SATIŞ İŞLEMİ (FIFO EŞLEŞTİRME)
            remaining = qty
            matched = 0.0
            basis_cost_orig = 0.0
            basis_cost_try = 0.0
            basis_comm_try = 0.0
            while remaining > 1e-12 and lots:
                lot = lots[0]
                take = min(lot["qty"], remaining)
                basis_cost_orig += lot["price"] * take
                basis_cost_try += lot["price_try"] * take
                if lot["qty"] > 0:
                    basis_comm_try += lot["comm_try"] * (take / lot["qty"])
                lot["qty"] -= take
                matched += take
                remaining -= take
                if lot["qty"] <= 1e-12:
                    lots.pop(0)

            if is_today:
                summary["sell_qty"] += qty
                summary["sell_revenue_try"] += qty * price * rate_to_try
            if matched > 1e-12:
                basis_vwap_orig = basis_cost_orig / matched
                basis_vwap_try = basis_cost_try / matched
                gross_try = (price * rate_to_try - basis_vwap_try) * matched
                net_try = gross_try - comm_try - basis_comm_try
                f["basis_price"] = round(basis_vwap_orig, 8)
                f["realized_pnl_try"] = round(net_try, 2)
                basis_total_try = basis_cost_try + basis_comm_try
                f["realized_pnl_pct"] = round(net_try / basis_total_try * 100, 4) if basis_total_try > 0 else None
                if is_today:
                    sym_basis_try += basis_total_try
                    summary["realized_pnl_try"] += net_try
                # GÜNLÜK NET K/Z: satışın gerçekleştiği güne göre (dün alınmış olsa da)
                if is_pnl_today:
                    daily_net += net_try
                    daily_gross += gross_try
                    if net_try >= 0:
                        wins += 1
                    else:
                        losses += 1
            else:
                f["realized_pnl_pct"] = None
                if is_today:
                    unmatched += 1

        summary["realized_pnl_pct"] = (
            round(summary["realized_pnl_try"] / sym_basis_try * 100, 4) if sym_basis_try > 0 else None
        )
        summary["buy_qty"] = round(summary["buy_qty"], 8)
        summary["buy_cost_try"] = round(summary["buy_cost_try"], 4)
        summary["sell_qty"] = round(summary["sell_qty"], 8)
        summary["sell_revenue_try"] = round(summary["sell_revenue_try"], 4)
        summary["realized_pnl_try"] = round(summary["realized_pnl_try"], 2)
        summary["commission_try"] = round(summary["commission_try"], 4)
        if summary["fills"] > 0:  # günün tüm fill'leri başka güne (son alım gününe) gittiyse satır yok
            symbol_summary.append(summary)

    # Özet tablo: yüksek K/Z önce (azalan)
    symbol_summary.sort(key=lambda s: abs(s["realized_pnl_try"]), reverse=True)
    # En yeni işlemler en üstte (azalan: önce en son alım/satım).
    rows = day_rows
    rows.sort(key=lambda t: (float(t.get("time") or 0), str(t.get("symbol") or "")), reverse=True)
    payload = {
        "trades": rows,
        "count": len(rows),
        "symbols_scanned": len(tasks),
        "assets": len(assets),
        # Panel "yükleniyor…" yerine kısmi sonucu gösterebilsin.
        "partial": bool(slow_symbols),
        "slow_symbols": slow_symbols[:5],
        "symbol_summary": symbol_summary,
        "daily": {
            "realized_pnl_try": round(daily_net, 2),
            "gross_pnl_try": round(daily_gross, 2),
            "wins": wins,
            "losses": losses,
            "unmatched": unmatched,
        },
    }
    today_str = datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d")
    cache_ttl = BINANCE_TRADES_TODAY_TTL if date == today_str else 3600.0
    _binance_day_trades_cache[(user_id, date)] = (now_ts + cache_ttl, payload)
    return payload


@app.get("/api/binance/trades")
async def binance_trades(
    request: Request, symbol: str = "", start_time: int = 0, end_time: int = 0, limit: int = 100, offset: int = 0
):
    """Binance TR geçmiş işlemler (salt okunur, oturum açmış kullanıcı, pagination)."""
    _require_user(request)
    api_key, api_secret = await _decrypt_binance_creds(request)
    # G-27: limit clamp'sizdi; `limit=10**9` Binance TR'ye geçersiz istek → 502.
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    if not symbol:
        return {"trades": [], "symbol_required": True}
    try:
        trades = await asyncio.to_thread(
            get_trade_history, api_key, api_secret, symbol.upper(), start_time or None, end_time or None, limit, offset
        )
        return {"trades": trades, "count": len(trades)}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance TR işlem geçmişi alınamadı: {exc}")


@app.get("/api/llm/learning")
async def llm_learning():
    """Expose the descriptive closed-trade learning summary for audit/UI."""
    return build_learning_context(await database.get_trades(), limit=200)


@app.get("/api/llm/entry-policy")
async def llm_entry_policy():
    """Expose the active deterministic LLM paper-entry contract for audit."""
    return {
        "paper_only": True,
        "policy_version": "scalper-trade-manager-v2",
        "cooldown_seconds": config.LLM_REENTRY_COOLDOWN_SEC,
        "profit_cooldown_seconds": config.LLM_PROFIT_REENTRY_COOLDOWN_SEC,
        "cooldown_policy": "Kârla kapanan LLM_PAPER işlemi: 5 dakika; zararla kapanan işlem: 30 dakika",
        "minimum_rearm_move_pct": config.LLM_REENTRY_MIN_MOVE_PCT,
        "hard_gates": {
            "max_rsi": 72,
            "max_stochastic": 92,
            "max_mfi": 80,
            "max_cci": 220,
            "min_orderflow_imbalance": -0.10,
            "higher_timeframes": ["15m", "1h"],
            "loss_streak_block_at": 2,
            "negative_expectancy_min_trades": 4,
        },
        "entry_contract": "BUY_SIGNAL only; BUY_BLOCKED and LLM_REENTRY_BLOCKED are not trades",
    }


@app.put("/api/llm/paper-trading")
async def set_llm_paper_trading(payload: dict, request: Request):
    # Yetki denetimi: paper-trade anahtarlarını açmak/kapatmak yalnız YÖNETİCİ
    # yetkisindir — "user" rolüyle atlanabilir rol kontrolü kaldırıldı.
    _require_admin(request)
    enabled = bool(payload.get("enabled"))
    await database.set_llm_setting("llm_paper_trade_enabled", "1" if enabled else "0")
    actor, actor_role = _session_identity(request)
    await log_user_action(
        actor,
        actor_role,
        "trade",
        "PAPER_TRADING_TOGGLE",
        target=actor,
        details={"setting": "llm_paper_trade_enabled", "enabled": enabled},
        request=request,
    )
    return {"ok": True, "paper_trade_enabled": enabled, "real_trading": False}


@app.put("/api/llm/auto-paper-trading")
async def set_llm_auto_paper_trading(payload: dict, request: Request):
    # Yetki denetimi: yukarıdaki toggle ile aynı — yalnız YÖNETİCİ.
    _require_admin(request)
    enabled = bool(payload.get("enabled"))
    await database.set_llm_setting("llm_auto_paper_enabled", "1" if enabled else "0")
    actor, actor_role = _session_identity(request)
    await log_user_action(
        actor,
        actor_role,
        "trade",
        "PAPER_TRADING_TOGGLE",
        target=actor,
        details={"setting": "llm_auto_paper_enabled", "enabled": enabled},
        request=request,
    )
    return {
        "ok": True,
        "auto_paper_enabled": enabled,
        "trigger": "after_each_closed_position_or_10m_idle_with_balance_over_100_try",
        "paper_only": True,
    }


@app.post("/api/llm/paper-trade")
async def llm_open_paper_trade(payload: dict, request: Request = None):
    # Yetki denetimi: manuel LLM paper girişi açmak yalnız YÖNETİCİ yetkisindedir.
    # DENETİM 2.8 (2026-09-26): `request=None` (tool executor) üzerinden
    # `_require_admin(None)` → `NoneType.headers` AttributeError → 500 idi; her
    # LLM paper açılışı patlıyordu. Güvenli davranış: açık 403 ile fail-closed
    # reddetme. Otonom sunucu döngüleri (alarm tetikleme / kapanış sonrası
    # ikmal / 10dk boşta) `request` olmadan çağırır; bunlar yalnızca yönetici
    # tarafından açılan otomasyon anahtarları (`llm_auto_paper_enabled`,
    # `llm_paper_trade_enabled` — ikisi de `_require_admin` arkasında) altında
    # çalıştığı için sistem içi yol olarak tanınır. Chat tool executor ise
    # `source` göndermez ve kullanıcı bağlamından gelir → reddedilir; executor
    # kendi admin kontrolünü yapar (routers/llm_chat.py).
    if request is None:
        if not str((payload or {}).get("source") or "").strip():
            raise HTTPException(
                status_code=403,
                detail="Yetkisiz paper giriş çağrısı reddedildi: oturum doğrulanmadan LLM paper işlem açılamaz",
            )
    else:
        _require_admin(request)
    if (await database.get_llm_setting("llm_paper_trade_enabled", "0")) != "1":
        raise HTTPException(status_code=403, detail="LLM paper işlem açma yetkisi ayarlardan kapalı")
    # D-11: global kill-switch / günlük zarar limiti — yeni girişten ÖNCE kontrol.
    gate = await daily_loss_guard()
    if gate["halt"]:
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Yeni giriş global risk kapısı ile durduruldu",
                "reason": gate["reason"],
                "today_pnl": gate["today_pnl"],
                "limit_try": gate["limit_try"],
                "paper_only": True,
            },
        )
    symbol = str(payload.get("symbol", "")).replace("_", "").upper()
    candidates = []
    if not symbol:
        scan = await scan_market_snapshots(
            {"symbols": config.SYMBOLS, "timeframes": ["1m", "3m", "5m", "15m"], "limit": 5, "fresh": True}
        )
        # scan_market_snapshots zaten bullish adayları deterministik eşik ve
        # trend filtresinden geçiriyor; burada ikinci, daha sert eşik adayları
        # gereksiz yere silip "aday yok" üretiyordu.
        candidates = list(scan.get("bullish_candidates", []))
        if not candidates:
            top = [
                {"symbol": row.get("symbol"), "score": row.get("score"), "risks": row.get("risks", [])}
                for row in scan.get("ranked", [])[:5]
            ]
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Paper işlem için bullish aday bulunamadı",
                    "top_ranked": top,
                    "action": "işlem açılmadı",
                },
            )
    else:
        candidates = [{"symbol": symbol, "score": None}]
    # Otomatik seçimde symbol başlangıçta boştur; geçerlilik kontrolü yalnızca
    # kullanıcı belirli bir sembol gönderdiğinde uygulanmalıdır.
    if symbol and symbol not in config.SYMBOLS:
        try:
            available_symbols = set(await trading_symbols("TRY"))
        except Exception:
            available_symbols = set()
        if symbol not in available_symbols:
            raise HTTPException(status_code=400, detail="Geçerli TRY sembolü gerekli")
    blocked = []
    historical_trades = await database.get_trades(limit=500)
    for candidate in candidates:
        symbol = str(candidate["symbol"]).upper()
        if symbol not in config.SYMBOLS:
            continue
        # Enforce re-entry policy at the orchestration boundary too; callers
        # cannot bypass the portfolio writer's guard by hitting this endpoint.
        llm_guard = await database.get_llm_symbol_guard(symbol)
        guard_reason = _llm_guard_block_reason(llm_guard)
        if guard_reason:
            blocked.append({"symbol": symbol, "reason": guard_reason})
            await database.save_signal(
                {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": None,
                    "reason": guard_reason,
                    "strategy": "LLM_PAPER",
                    "timestamp": time.time(),
                    "guard_revision": llm_guard.get("revision"),
                }
            )
            continue
        if llm_guard and llm_guard.get("status") == "active":
            await database.upsert_llm_symbol_guard(
                symbol,
                llm_guard.get("guard_type") or "cooldown",
                "expired",
                llm_guard.get("blocked_until"),
                "cooldown_elapsed",
                llm_guard.get("evidence") or {},
            )
        ticker = market.get_ticker(symbol)
        if not ticker or not ticker.get("last_price"):
            try:
                price, ticker = await _fresh_public_price(symbol)
                if price is not None:
                    ticker = {
                        "symbol": symbol,
                        "last_price": price,
                        "timestamp": time.time() * 1000,
                        "source": (ticker or {}).get("source", "binance_tr_public_rest"),
                    }
            except Exception as exc:
                blocked.append({"symbol": symbol, "reason": f"price_unavailable:{exc}"})
        if not ticker or not ticker.get("last_price"):
            blocked.append({"symbol": symbol, "reason": "price_unavailable"})
            continue
        higher_timeframes = []
        entry_snapshot = {}
        outcome_profile = {}
        try:
            entry_snapshot = await symbol_analysis(symbol, "5m")
            outcome_profile = symbol_outcome_profile(historical_trades, symbol, "LLM_PAPER", 100)
            gate_ok, gate_reasons = _llm_entry_quality_gate(entry_snapshot, outcome_profile)
            if gate_reasons:
                gate_ok = False
        except Exception as exc:
            gate_ok, gate_reasons = False, [f"entry_snapshot_error:{type(exc).__name__}"]
        if not gate_ok:
            reason = "llm_entry_quality_gate:" + ",".join(gate_reasons)
            blocked.append({"symbol": symbol, "reason": reason})
            await database.save_signal(
                {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": ticker["last_price"],
                    "reason": reason,
                    "strategy": "LLM_PAPER",
                    "timestamp": time.time(),
                    "entry_gate_evidence": {
                        "reasons": gate_reasons,
                        "outcome_profile": outcome_profile,
                        "timeframes": {
                            "5m": (entry_snapshot.get("trend") or {}).get("alignment")
                            if isinstance(entry_snapshot, dict)
                            else None,
                            "15m": (higher_timeframes[0].get("trend") or {}).get("alignment")
                            if len(higher_timeframes) > 0
                            else None,
                            "1h": (higher_timeframes[1].get("trend") or {}).get("alignment")
                            if len(higher_timeframes) > 1
                            else None,
                        },
                    },
                }
            )
            continue
        llm_plan = payload.get("plan") or {}

        def _pct(value, fallback):
            try:
                return max(0.001, min(float(value), 0.25))
            except (TypeError, ValueError):
                return fallback

        order_value = max(
            config.MIN_PARTIAL_ORDER_TRY,
            min(
                float(llm_plan.get("order_value_try", config.DEFAULT_ORDER_USDT)),
                max(config.MIN_PARTIAL_ORDER_TRY, await database.get_wallet_balance("TRY")),
            ),
        )
        stop_loss_pct = _pct(llm_plan.get("stop_loss_pct"), config.HARD_STOP_LOSS_PCT)
        take_profit_pct = _pct(llm_plan.get("take_profit_pct"), config.SPOT_PROFIT_TARGET_PCT)
        hold_seconds = max(60, min(int(llm_plan.get("max_hold_seconds", config.MAX_POSITION_HOLD_SEC)), 7 * 24 * 3600))
        eligible, eligibility = await analyzer.entry_liquidity_preflight(symbol, "LLM_PAPER", order_value)
        if not eligible:
            blocked.append(
                {"symbol": symbol, "reason": eligibility.get("reason", "entry_ineligible"), "eligibility": eligibility}
            )
            continue
        signal = await analyzer.open_position(
            symbol,
            float(ticker["last_price"]),
            "LONG",
            "LLM_PAPER",
            order_value,
            stop_loss_pct,
            take_profit_pct,
            hold_seconds,
        )
        if signal and str(signal.get("action", "")).upper() == "BUY_SIGNAL":
            actor, actor_role = _session_identity(request)
            await log_user_action(
                actor,
                actor_role,
                "trade",
                "PAPER_TRADE_OPEN",
                target=symbol,
                details={
                    "strategy": "LLM_PAPER",
                    "order_value_try": order_value,
                    "stop_loss_pct": stop_loss_pct,
                    "take_profit_pct": take_profit_pct,
                    "trade_id": signal.get("trade_id"),
                },
                request=request,
            )
            await ws_manager.broadcast({"type": "signal", "data": signal})
            # G-29: pozisyon açıldı → cüzdan önbelleği anında geçersiz kılınır.
            runtime_routes.invalidate_wallet_caches()
            return {
                "ok": True,
                "paper_only": True,
                "real_trading": False,
                "signal": signal,
                "plan": {
                    "order_value_try": order_value,
                    "stop_loss_pct": stop_loss_pct,
                    "take_profit_pct": take_profit_pct,
                    "max_hold_seconds": hold_seconds,
                },
                "research_attempts": blocked,
            }
        blocked.append({"symbol": symbol, "reason": (signal or {}).get("reason", "risk_or_position_limit")})
    raise HTTPException(
        status_code=409,
        detail={
            "message": "Hiçbir aday paper işlem kurallarını geçemedi; işlem açılmadı",
            "blocked_candidates": blocked[:10],
            "retry_research": True,
        },
    )


@app.post("/api/llm/providers")
async def add_llm_provider(request: Request, payload: dict):
    _require_admin(request)
    name = str(payload.get("name", "")).strip()
    base_url = str(payload.get("base_url", "")).strip()
    key = str(payload.get("api_key", "")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="Provider adı gerekli")
    try:
        base_url = security._validate_provider_url_sync(base_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not key:
        raise HTTPException(status_code=400, detail="API key gerekli")
    try:
        provider_id = await database.save_llm_provider(name, base_url, llm_analysis.encrypt_key(key))
        return {"ok": True, "provider_id": provider_id}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/ml/status")
async def ml_status():
    """Son ML artifact metadata + metrics (Faz 1 izleme)."""
    latest = await database.get_latest_ml_model_artifact()
    if not latest:
        return {"status": "not_trained", "interval_hours": config.ML_TRAIN_INTERVAL_HOURS}
    return {
        "status": latest.get("status"),
        "artifact": latest,
        "interval_hours": config.ML_TRAIN_INTERVAL_HOURS,
        "models_dir": config.ML_MODELS_DIR,
    }


@app.post("/api/ml/train")
async def ml_train_now(request: Request = None):
    """Manuel eğitim tetikleme (ayarlar butonu / Faz 2 öncesi doğrulama).

    G-18: CPU/DB yoğun uç → admin kapısı + token-bucket hız sınırı.
    """
    _require_admin(request)
    if not rate_limit("ml-train", rate_per_sec=1 / 60.0, burst=2):
        raise HTTPException(status_code=429, detail="ML eğitimi çok sık tetiklendi; lütfen bekleyin")
    try:
        meta = await run_ml_training("manual")
        return {"ok": True, **meta}
    except Exception as exc:
        logger.error("ML eğitimi başarısız: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="ML eğitimi başarısız")


@app.get("/api/ml/predict")
async def ml_predict(symbol: str, horizon: int = 5):
    """Tek nokta ML tahmini (Faz 2 gölge mod doğrulaması için)."""
    # Boş özellik sözlüğü modeli NaN'larla besler ve güvenilmez hedef üretir;
    # grafik tahminiyle aynı canlı özellik toplayıcıyı kullan (tek yol).
    from app.routers.chart_forecast import collect_forecast_features

    features = await collect_forecast_features(symbol)
    if not features:
        return {
            "symbol": symbol.upper(),
            "horizon": horizon,
            "available": False,
            "prediction": None,
            "reason": "güncel veri yok",
        }
    target = ml_forecast.predict_target(symbol, features, horizon)
    return {"symbol": symbol.upper(), "horizon": horizon, "available": target is not None, "prediction": target}


@app.post("/api/llm/models")
async def add_llm_model(request: Request, payload: dict):
    _require_admin(request)
    try:
        provider_id = int(payload["provider_id"])
        name = str(payload["name"]).strip()
        if not name:
            raise ValueError("Model adı gerekli")
        if provider_id <= 0:
            raise ValueError("Geçerli bir provider seçin")
        model_type = str(payload.get("model_type", "chat")).strip().lower()
        if model_type not in ("chat", "embedding"):
            raise ValueError("Model tipi chat veya embedding olmalı")
        dimensions = payload.get("dimensions")
        dimensions = int(dimensions) if dimensions not in (None, "") else None
        if model_type == "embedding" and dimensions != 2048:
            raise ValueError("Bu deployment için embedding dimension 2048 olmalı")
        return {
            "ok": True,
            "model_id": await database.save_llm_model(
                provider_id,
                name,
                float(payload.get("temperature", 0.2)),
                model_type,
                dimensions,
                payload.get("embedding_metric", "cosine"),
            ),
        }
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/llm/skills")
async def add_llm_skill(request: Request, payload: dict):
    _require_admin(request)
    name = str(payload.get("name", "")).strip()
    instructions = str(payload.get("instructions", "")).strip()
    if not name or not instructions:
        raise HTTPException(status_code=400, detail="Uzmanlık adı ve talimatları gerekli")
    try:
        return {"ok": True, "skill_id": await database.save_llm_skill(name, instructions)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.put("/api/llm/providers/{provider_id}")
async def update_llm_provider(request: Request, provider_id: int, payload: dict):
    _require_admin(request)
    name, base_url, key = (
        str(payload.get("name", "")).strip(),
        str(payload.get("base_url", "")).strip(),
        str(payload.get("api_key", "")).strip(),
    )
    if not name:
        raise HTTPException(status_code=400, detail="Provider adı gerekli")
    try:
        base_url = security._validate_provider_url_sync(base_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        await database.update_llm_provider(provider_id, name, base_url, llm_analysis.encrypt_key(key) if key else None)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.delete("/api/llm/providers/{provider_id}")
async def delete_llm_provider(request: Request, provider_id: int):
    _require_admin(request)
    await database.delete_llm_provider(provider_id)
    return {"ok": True}


@app.put("/api/llm/models/{model_id}")
async def update_llm_model(request: Request, model_id: int, payload: dict):
    _require_admin(request)
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="Model adı gerekli")
    model_type = payload.get("model_type")
    dimensions = payload.get("dimensions")
    await database.update_llm_model(
        model_id,
        name,
        float(payload.get("temperature", 0.2)),
        model_type,
        int(dimensions) if dimensions not in (None, "") else None,
        payload.get("embedding_metric"),
    )
    return {"ok": True}


@app.delete("/api/llm/models/{model_id}")
async def delete_llm_model(request: Request, model_id: int):
    _require_admin(request)
    await database.delete_llm_model(model_id)
    return {"ok": True}


@app.put("/api/llm/skills/{skill_id}")
async def update_llm_skill(request: Request, skill_id: int, payload: dict):
    _require_admin(request)
    name, instructions = str(payload.get("name", "")).strip(), str(payload.get("instructions", "")).strip()
    if not name or not instructions:
        raise HTTPException(status_code=400, detail="Uzmanlık adı ve talimatları gerekli")
    await database.update_llm_skill(skill_id, name, instructions)
    return {"ok": True}


@app.delete("/api/llm/skills/{skill_id}")
async def delete_llm_skill(request: Request, skill_id: int):
    _require_admin(request)
    await database.delete_llm_skill(skill_id)
    return {"ok": True}


@app.put("/api/llm/active")
async def activate_llm(request: Request, payload: dict):
    _require_admin(request)
    await database.set_llm_setting("llm_enabled", "1" if payload.get("enabled") else "0")
    if payload.get("model_id") is not None:
        await database.set_llm_setting("active_model_id", payload["model_id"])
    return {"ok": True}


@app.post("/api/llm/test")
async def test_llm(payload: dict = None, request: Request = None):
    # G-18: uzak LLM çağrısı (ücretli/kota) → admin kapısı + hız sınırı.
    _require_admin(request)
    if not rate_limit("llm-test", rate_per_sec=0.2, burst=2):
        raise HTTPException(status_code=429, detail="LLM bağlantı testi çok sık çağrıldı")
    result = await llm_analysis.analyze({"test": True, "message": "Return exactly: CONNECTION_OK"})
    return result


@app.post("/api/llm/embedding/test")
async def test_embedding(payload: dict = None, request: Request = None):
    # G-18: uzak/ücretli embedding çağrısı → admin kapısı + hız sınırı.
    _require_admin(request)
    if not rate_limit("llm-embedding-test", rate_per_sec=0.2, burst=2):
        raise HTTPException(status_code=429, detail="Embedding bağlantı testi çok sık çağrıldı")
    body = payload or {}
    text = str(body.get("text", "embedding bağlantı testi"))[:4000]
    return await llm_analysis.embedding(text, body.get("model_id"))


@app.post("/api/market-snapshot-scan")
async def market_snapshot_scan(payload: dict = None, request: Request = None):
    """Tüm etkin sembolleri salt-okunur biçimde tarar; canlı portföyü değiştirmez.

    G-18: tüm evreni tarayan pahalı uç → admin kapısı + hız sınırı.
    """
    _require_admin(request)
    if not rate_limit("market-snapshot-scan", rate_per_sec=0.5, burst=2):
        raise HTTPException(status_code=429, detail="Piyasa taraması çok sık çağrıldı; lütfen bekleyin")
    return await scan_market_snapshots(payload or {})


@app.get("/api/market-snapshot/{symbol}/deep")
async def market_snapshot_deep(symbol: str, timeframe: str = "5m"):
    """Tek sembol için LLM'e sunulacak güncel derin snapshot'ı döndürür."""
    return await deep_analyze_symbol({"symbol": symbol, "timeframe": timeframe})


@app.get("/api/market-snapshot/upside-candidates")
async def market_snapshot_upside_candidates(limit: int = 10):
    return await detect_15m_upside_candidates({"limit": limit})


@app.get("/api/market-snapshot/upside-candidates-5m")
async def market_snapshot_upside_candidates_5m(limit: int = 10):
    return await detect_5m_upside_candidates({"limit": limit})


@app.post("/api/positions/{symbol}/close")
async def close_position_manual(symbol: str, request: Request):
    """Açık pozisyonu manuel kapat (komisyon + işlem geçmişi dahil)."""
    symbol = symbol.replace("_", "").upper()
    price, ticker = await _fresh_public_price(symbol)
    if price is None:
        return {"ok": False, "message": f"{symbol} için güncel fiyat bulunamadı"}
    sig = await analyzer.close_position(symbol.upper(), price, "manual_close")
    if not sig:
        return {"ok": False, "message": f"{symbol} için açık pozisyon yok"}
    actor, actor_role = _session_identity(request)
    await log_user_action(
        actor,
        actor_role,
        "trade",
        "POSITION_CLOSE_MANUAL",
        target=symbol,
        details={"reason": "manual_close", "price": price, "trade_id": sig.get("trade_id")},
        request=request,
    )
    await ws_manager.broadcast({"type": "signal", "data": sig})
    # G-29: manuel kapanış sonrası cüzdan/realized PnL önbelleği anında tazelenir.
    runtime_routes.invalidate_wallet_caches()
    if str(sig.get("strategy", "")).upper() != "LLM_PAPER":
        _start_background(llm_replenish_after_close, "llm-replenish-after-close", single_pass=True)
    return {"ok": True, "message": f"{symbol} kapatıldı @ {price:.2f}", "signal": sig}


@app.get("/api/trades")
async def get_trades(limit: int = 100, offset: int = 0, symbol: str = "", strategy: str = ""):
    """Kapanan pozisyonların işlem geçmişi."""
    return {
        "trades": await database.get_trades(limit, offset, symbol or None, strategy or None),
        "total": await database.get_trade_count(symbol or None, strategy or None),
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/portfolio/summary")
async def portfolio_summary():
    """Single source for global chart/portfolio headline metrics (paper only)."""
    snapshot = _ws_snapshot_cache.get("portfolio") or {}
    try:
        snapshot = database._json_safe(snapshot)
    except Exception:
        pass
    return {
        "portfolio": snapshot,
        "metrics": await database.get_portfolio_trade_metrics(),
        "generated_at": time.time(),
        "paper_only": True,
    }


@app.get("/api/portfolio/equity-curve")
async def portfolio_equity_curve():
    """Kapanan paper işlemlerden equity eğrisi + kâr kalitesi metrikleri (salt-okunur)."""
    return {
        "ok": True,
        "curve": await database.get_portfolio_equity_curve(),
        "generated_at": time.time(),
        "paper_only": True,
    }


@app.get("/api/chart/{symbol}/timeframe-trends")
async def chart_timeframe_trends(symbol: str):
    """Fast, completed-candle EMA alignment ribbon for the chart terminal."""
    sym = str(symbol).replace("_", "").upper()
    timeframes = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")
    ticker = market.get_ticker(sym) or {}
    price = float(ticker.get("last_price") or 0.0)
    daily = market.klines.get("1d", {}).get(sym, {})
    flow = market.get_orderflow(sym)
    rows = []
    for timeframe in timeframes:
        history = market.klines.get(timeframe, {}).get(sym, {})
        closes = history.get("closes") or []
        if len(closes) < 55:
            rows.append({"timeframe": timeframe, "alignment": "unknown", "data_ready": False})
            continue
        snapshot = calculate_snapshot(
            sym,
            price or float(closes[-1]),
            {timeframe: history, "1d": daily},
            flow,
            market.ticker_24h.get(sym, 0),
            config.DEFAULT_ORDER_USDT,
            timeframe,
        )
        alignment = str((snapshot.get("trend") or {}).get("alignment") or "unknown")
        rows.append(
            {
                "timeframe": timeframe,
                "alignment": alignment if alignment in {"bullish", "bearish", "mixed"} else "unknown",
                "data_ready": bool(snapshot.get("data_ready")),
                "closed_at_ms": int(history.get("last_closed_at_ms") or 0),
            }
        )
    return {"symbol": sym, "timeframes": rows, "generated_at": time.time(), "candle_policy": "completed_only"}


def _require_postgres_target() -> str:
    if os.getenv("DB_BACKEND", "postgres").lower() != "postgres":
        raise HTTPException(
            status_code=503, detail="Sistem yalnızca PostgreSQL kullanmalıdır; DB_BACKEND=postgres yapın"
        )
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise HTTPException(status_code=503, detail="DATABASE_URL tanımlı değil")
    return database_url


# DENETİM (2026-10-07): yedek alma ve geri yükleme arasında KARŞILIKLI DIŞLAMA
# yoktu. `pg_restore --clean` şemayı düşürüp yeniden kurar; aynı anda çalışan
# bir `pg_dump` şema yok edilirken okuyup BOZUK bir yedek üretebilirdi. İkisi de
# aynı `asyncio.Lock`'u alır — bu süreç iki ayrı worker/konteyner değil, TEK
# backend süreci olduğundan asyncio kilidi yeterlidir.
_backup_restore_lock = asyncio.Lock()


async def _create_postgres_backup():
    """Create a validated PostgreSQL custom-format backup (streamed helper).

    pg_dump çıktısını akıtırken ilk 5 baytın PGDMP imzasını doğrular;
    geçersiz üretimde HTTPException fırlatır. Dönüş: (async generator,
    headers sözlüğü).

    DENETİM (2026-10-07): `_backup_restore_lock` pg_dump BAŞLAMADAN alınır ve
    akış TAMAMEN tüketilene kadar tutulur (aşağıdaki generator `finally`'si
    bırakır) — çünkü süreç, yanıt gövdesi okunurken hâlâ şemayı tarar. Kilit
    yoksa geri yükleme `--clean` ile şemayı düşürürken okunan dump bozuk çıkar.
    """
    database_url = _require_postgres_target()
    # `locked()` kontrolü ile `acquire()` arasında `await` YOKTUR: tek olay
    # döngüsünde bu ikili atomiktir, yarış penceresi kalmaz.
    if _backup_restore_lock.locked():
        raise HTTPException(
            status_code=409, detail="Şu anda bir yedek alma/geri yükleme işlemi sürüyor; bitince tekrar deneyin"
        )
    await _backup_restore_lock.acquire()
    try:
        headers = {"X-Backup-Format": "postgresql-custom", "X-Backup-Verified": "PGDMP"}
        headers["Content-Disposition"] = (
            f'attachment; filename="scalperagent-postgres-{time.strftime("%Y%m%d-%H%M%S")}.dump"'
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "pg_dump",
                "--format=custom",
                "--no-owner",
                "--no-acl",
                database_url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=503, detail="PostgreSQL yedek aracı pg_dump backend imajında kurulu değil"
            ) from exc
        first = await proc.stdout.read(5)
        if first != b"PGDMP":
            proc.kill()
            stderr = (await proc.stderr.read() or b"")[-2000:].decode("utf-8", "replace")
            raise HTTPException(
                status_code=502, detail=stderr or "pg_dump geçerli PostgreSQL custom-format çıktısı üretmedi"
            )
    except BaseException:
        # pg_dump başlatılamadı / doğrulama düştü → kilidi bırak, aksi halde
        # kalıcı olarak kilitli kalır ve sonraki yedek/geri-yükleme 409 alır.
        if _backup_restore_lock.locked():
            _backup_restore_lock.release()
        raise

    async def _stream():
        try:
            yield first
            while True:
                chunk = await proc.stdout.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
            returncode = await proc.wait()
            if returncode != 0:
                stderr = (await proc.stderr.read() or b"")[-2000:].decode("utf-8", "replace")
                logger.error("pg_dump akışı hatalı bitti (rc=%s): %s", returncode, stderr)
        finally:
            if proc.returncode is None:
                proc.kill()
            # Akış bitti/iptal edildi → kilidi MUTLAKA bırak.
            if _backup_restore_lock.locked():
                _backup_restore_lock.release()

    return _stream(), headers


@app.get("/api/backup")
async def download_backup(request: Request = None):
    """Download a PostgreSQL custom-format dump (streamed while pg_dump runs)."""
    _require_admin(request)
    stream, headers = await _create_postgres_backup()
    return StreamingResponse(stream, media_type="application/octet-stream", headers=headers)


@app.get("/api/postgres/backup")
async def download_postgres_backup(request: Request = None):
    """Explicit alias for clients that use the PostgreSQL-specific route."""
    _require_admin(request)
    stream, headers = await _create_postgres_backup()
    return StreamingResponse(stream, media_type="application/octet-stream", headers=headers)


@app.post("/api/postgres/restore")
async def restore_postgres_backup(payload: dict = None, request: Request = None):
    admin = _require_admin(request)
    body = payload or {}
    raw_path = str(body.get("path", ""))
    if body.get("confirmation") != "RESTORE_POSTGRES":
        raise HTTPException(status_code=400, detail="RESTORE_POSTGRES onayı gerekli")
    if not os.getenv("DATABASE_URL"):
        raise HTTPException(status_code=400, detail="DATABASE_URL gerekli")
    # Only dumps this backend created may be restored: an arbitrary client
    # path combined with --clean would wipe the live schema from any file.
    path = os.path.abspath(raw_path)
    backup_dir = os.path.abspath(tempfile.gettempdir()) + os.sep
    if (
        not path.startswith(backup_dir)
        or not os.path.basename(path).startswith("scalper-postgres-")
        or not path.endswith(".dump")
    ):
        raise HTTPException(
            status_code=400,
            detail="Yalnızca sunucu tarafından üretilen scalper-postgres-*.dump yedekleri geri yüklenebilir",
        )
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Belirtilen yedek dosyası bulunamadı")
    # DENETİM (2026-10-07): aynı `_backup_restore_lock` — geri yükleme şemayı
    # `--clean` ile düşürdüğü için, aynı anda süren bir `pg_dump` ile ASLA
    # çakışmamalı. Doğrulama + geri yükleme boyunca kilit tutulur; `finally`
    # her çıkışta (hata/iptal dahil) bırakır, aksi halde kilit kalıcı takılırdı.
    if _backup_restore_lock.locked():
        raise HTTPException(
            status_code=409, detail="Şu anda bir yedek alma/geri yükleme işlemi sürüyor; bitince tekrar deneyin"
        )
    await _backup_restore_lock.acquire()
    try:
        try:
            with open(path, "rb") as backup_file:
                if backup_file.read(5) != b"PGDMP":
                    raise HTTPException(
                        status_code=400, detail="Dosya geçerli bir PostgreSQL custom-format yedeği değil"
                    )
            validation = await asyncio.to_thread(
                subprocess.run, ["pg_restore", "--list", path], capture_output=True, text=True, timeout=120
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Yedek doğrulanamadı: {exc}") from exc
        if validation.returncode != 0:
            raise HTTPException(
                status_code=400,
                detail=validation.stderr[-2000:] or "Yedek dosyası pg_restore --list doğrulamasından geçemedi",
            )
        result = await asyncio.to_thread(
            subprocess.run,
            ["pg_restore", "--clean", "--if-exists", "--no-owner", "--dbname", os.environ["DATABASE_URL"], path],
            capture_output=True,
            text=True,
            timeout=1200,
        )
        if result.returncode != 0:
            raise HTTPException(status_code=502, detail=result.stderr[-3000:] or "pg_restore başarısız")
        await log_user_action(
            admin.get("username"),
            admin.get("role"),
            "admin",
            "POSTGRES_RESTORE",
            target="postgres",
            details={"path": os.path.basename(path)},
            request=request,
        )
        return {"ok": True, "message": "PostgreSQL backup geri yüklendi; backend yeniden başlatılması önerilir"}
    finally:
        _backup_restore_lock.release()


@app.post("/api/memory/reset")
async def reset_memory(request: Request = None):
    _require_admin(request)
    if not _pg_pool:
        raise HTTPException(status_code=503, detail="PostgreSQL memory backend aktif değil")
    async with _pg_pool.acquire() as conn:
        await conn.execute("TRUNCATE memory_retrieval_logs, memory_embeddings, memory_documents RESTART IDENTITY")
    embedding_worker.stats.update(
        {"queued": 0, "processed": 0, "failed": 0, "last_error": None, "last_processed_at": None}
    )
    return {"ok": True, "message": "LLM memory kayıtları sıfırlandı; paper-trading kayıtları korunuyor"}


@app.get("/api/llm/agent-traces")
async def get_agent_traces(limit: int = 50):
    if not _pg_pool:
        return {"enabled": False, "traces": []}
    async with _pg_pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT trace_id,session_id,intent,status,started_at,completed_at
            FROM agent_traces ORDER BY started_at DESC LIMIT $1""",
            max(1, min(int(limit), 200)),
        )
    return {"enabled": True, "traces": [dict(row) for row in rows]}


@app.get("/api/llm/evaluations")
async def get_agent_evaluations(limit: int = 100):
    if not _pg_pool:
        return {"enabled": False, "evaluations": []}
    async with _pg_pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id,trace_id,evaluator_type,score,passed,failure_category,explanation,created_at
            FROM agent_evaluations ORDER BY created_at DESC LIMIT $1""",
            max(1, min(int(limit), 500)),
        )
    return {"enabled": True, "evaluations": [dict(row) for row in rows]}


@app.get("/api/llm/instincts")
async def get_agent_instincts(status: str = "", limit: int = 100):
    if not _pg_pool:
        return {"enabled": False, "instincts": []}
    async with _pg_pool.acquire() as conn:
        if status:
            rows = await conn.fetch(
                """SELECT * FROM trading_instincts WHERE status=$1
                ORDER BY confidence DESC,last_seen_at DESC LIMIT $2""",
                status,
                max(1, min(int(limit), 500)),
            )
        else:
            rows = await conn.fetch(
                """SELECT * FROM trading_instincts
                ORDER BY confidence DESC,last_seen_at DESC LIMIT $1""",
                max(1, min(int(limit), 500)),
            )
    return {"enabled": True, "instincts": [dict(row) for row in rows]}


_GOLDEN_CASES_PATH = os.path.join(os.path.dirname(__file__), "..", "evals", "golden_cases.json")


async def _load_golden_cases() -> list:
    """golden_cases.json dosyasını oku; hata halinde istisna fırlat.

    DENETİM 3.4 (2026-09-26): Dosya okuma işi burada ayrıldı. Önceden uç
    fonksiyonu hata halinde `JSONResponse` DÖNDÜRÜYORDU ve
    ``run_agent_golden_evals`` bu yanıtı doğrudan çağırıp ``.get("cases")``
    diyordu → `AttributeError: 'JSONResponse' object has no attribute 'get'`.
    Yani eval dosyası okunamazsa 0 vaka yerine 500 fırlatılıyordu.
    Artık dosya okuma saf bir yardımcıdır: başarı → liste, hata → istisna
    (çağıran karar verir). Dosya yolu HATA DETAYINDA loglanır, HTTP yanıtına
    sızmaz.
    """
    with open(_GOLDEN_CASES_PATH, "r", encoding="utf-8") as handle:
        cases = json.load(handle)
    return list(cases) if isinstance(cases, list) else []


@app.get("/api/llm/eval-cases")
async def get_agent_eval_cases():
    # G-12 (2026-09-08): hata yolu HTTP 200 + boş liste + str(exc) (dosya yolu
    # dahil) dönüyordu; kullanıcı "vaka yok" ile "dosya okunamadı"yı
    # ayırt edemiyordu. Artık 500 + sabit error_code; dosya yolu/hata detayı
    # yalnız logda kalır (bilgi sızıntısı yok).
    try:
        return {"cases": await _load_golden_cases()}
    except Exception as exc:
        logger.error(
            "golden eval vakaları okunamadı (%s): %s:%s",
            os.path.basename(_GOLDEN_CASES_PATH),
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        return JSONResponse(status_code=500, content={"ok": False, "error_code": "eval_cases_unavailable", "cases": []})


@app.post("/api/llm/evals/run")
async def run_agent_golden_evals(payload: dict = None, request: Request = None):
    _require_admin(request)
    """Run the versioned golden cases against the configured LLM and persist results."""
    if not _pg_pool:
        raise HTTPException(status_code=503, detail="PostgreSQL eval backend aktif değil")
    # DENETİM (2026-09-26): HTTP uç fonksiyonu DEĞİL, saf dosya-okuma
    # yardımcısı çağrılır. Önceden `await get_agent_eval_cases()` bir
    # `JSONResponse` döndüğünde `.get(...)` AttributeError fırlatıyordu;
    # dosya okunamazsa 0 vaka yerine 500 + dosya yolu sızıntısı oluyordu.
    try:
        cases = await _load_golden_cases()
    except Exception as exc:
        logger.error("golden eval koşusu başlatılamadı: %s:%s", type(exc).__name__, exc, exc_info=True)
        raise HTTPException(status_code=503, detail="Golden eval vaka dosyası okunamadı") from exc
    requested = set((payload or {}).get("case_keys") or [])
    attempts = max(1, min(int((payload or {}).get("attempts", 1)), 3))
    results = []
    for case in cases:
        if requested and case.get("case_key") not in requested:
            continue
        async with _pg_pool.acquire() as conn:
            case_row = await conn.fetchrow(
                """INSERT INTO agent_eval_cases(case_key,category,input,expected)
                    VALUES($1,$2,$3::jsonb,$4::jsonb)
                    ON CONFLICT(case_key) DO UPDATE SET category=EXCLUDED.category,input=EXCLUDED.input,expected=EXCLUDED.expected
                    RETURNING id""",
                case["case_key"],
                case["category"],
                json.dumps(case["input"], ensure_ascii=False),
                json.dumps(case.get("expected", {}), ensure_ascii=False),
            )
        for attempt in range(1, attempts + 1):
            trace_id = new_trace_id(f"eval-{case['case_key']}")
            await start_trace(
                _pg_pool,
                trace_id=trace_id,
                session_id=f"eval:{case['case_key']}",
                intent=case["case_key"],
                metadata={"golden": True},
            )
            result = await llm_analysis.chat(
                {
                    "type": "golden_eval",
                    "case": case["case_key"],
                    "expected": case.get("expected", {}),
                    "data_policy": "Paper-only; do not invent live data.",
                },
                case["input"].get("messages", []),
                [],
                None,
            )
            evaluation = evaluate_output(result.get("text"), intent=case["case_key"], expected=case.get("expected", {}))
            passed = bool(evaluation.get("passed")) and result.get("status") == "ok"
            trajectory = {
                "checked": False,
                "reason": "Golden runner buffered response pathında araç çağrısı devre dışı",
            }
            details = {
                "response": result.get("text"),
                "evaluation": evaluation,
                "trajectory": trajectory,
                "model": result.get("model"),
            }
            async with _pg_pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO agent_eval_runs(case_id,trace_id,attempt_no,passed,score,details)
                        VALUES($1,$2,$3,$4,$5,$6::jsonb)""",
                    int(case_row["id"]),
                    trace_id,
                    attempt,
                    passed,
                    evaluation.get("score"),
                    json.dumps(details, ensure_ascii=False, default=str),
                )
            await save_evaluation(
                _pg_pool, trace_id, {**evaluation, "passed": passed}, evaluator_type="golden_deterministic"
            )
            await finish_trace(_pg_pool, trace_id, "completed" if passed else "failed")
            results.append(
                {
                    "case_key": case["case_key"],
                    "attempt": attempt,
                    "passed": passed,
                    "score": evaluation.get("score"),
                    "trace_id": trace_id,
                    "trajectory": trajectory,
                }
            )
    aggregates = []
    for case_key in sorted({item["case_key"] for item in results}):
        items = [item for item in results if item["case_key"] == case_key]
        pass_count = sum(1 for item in items if item["passed"])
        k = len(items)
        aggregates.append(
            {
                "case_key": case_key,
                "k": k,
                "pass_at_k": pass_count > 0,
                "pass_all_k": pass_count == k,
                "pass_rate": round(pass_count / k, 4) if k else 0.0,
            }
        )
    return {
        "ok": True,
        "total": len(results),
        "passed": sum(1 for item in results if item["passed"]),
        "pass_at_k": sum(1 for item in aggregates if item["pass_at_k"]),
        "pass_all_k": sum(1 for item in aggregates if item["pass_all_k"]),
        "aggregates": aggregates,
        "results": results,
    }


@app.put("/api/llm/instincts/{instinct_id}/approve")
async def approve_agent_instinct(instinct_id: int):
    if not _pg_pool:
        raise HTTPException(status_code=503, detail="PostgreSQL learning backend aktif değil")
    async with _pg_pool.acquire() as conn:
        row = await conn.fetchrow(
            """UPDATE trading_instincts SET status='approved',approved_at=now()
            WHERE id=$1 RETURNING id,instinct_key,status,confidence""",
            int(instinct_id),
        )
    if not row:
        raise HTTPException(status_code=404, detail="Instinct bulunamadı")
    return {"ok": True, "instinct": dict(row)}


@app.post("/api/llm/instincts/promote")
async def promote_agent_instincts(payload: dict = None):
    if not _pg_pool:
        raise HTTPException(status_code=503, detail="PostgreSQL learning backend aktif değil")
    return await promote_validated_instincts(_pg_pool, dry_run=not bool((payload or {}).get("apply")))


@app.get("/api/risk/summary")
async def risk_summary():
    # G-14: `get_trades(limit=None)` TÜM trades tablosunu tek executor üzerinden
    # Python'a çekiyordu (uzun sorgu + bellek şişmesi). Üst sınır uygulanır.
    trades = await database.get_trades(limit=_RISK_TRADES_LIMIT)
    positions = analyzer.positions
    realized = sum(float(t.get("pnl") or 0.0) for t in trades)
    commission = sum(float(t.get("commission") or 0.0) for t in trades)
    losses = 0
    for trade in trades:
        if float(trade.get("pnl") or 0.0) < 0:
            losses += 1
        else:
            break
    today_start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    today_pnl = sum(float(t.get("pnl") or 0.0) for t in trades if float(t.get("exit_time") or 0) >= today_start)
    # D-11: günlük zarar limiti + global kill-switch durumu raporda görünür.
    gate = await daily_loss_guard()
    return {
        "open_positions": len(positions),
        "realized_pnl": realized,
        "today_pnl": today_pnl,
        "commission": commission,
        "consecutive_losses": losses,
        "max_positions": config.MAX_OPEN_POSITIONS,
        "scan_limit": _RISK_TRADES_LIMIT,
        "global_gate": {"halt": gate["halt"], "reason": gate["reason"], "limit_try": gate["limit_try"]},
        "risk_flags": {
            "consecutive_loss_streak": losses >= 3,
            "daily_loss": today_pnl < 0,
            "daily_loss_limit_hit": gate["halt"] and gate["reason"] == "daily_loss_limit",
            "global_kill_switch": gate["halt"] and gate["reason"] == "global_kill_switch",
        },
    }


# ---------------------------------------------------------------------------
# D-11 (2026-09-12) — global günlük zarar limiti + global kill-switch (main yarısı)
# config.py varsayılanları başka bir iş akışında değiştirildi; bu yarı yalnız
# DB ayarı + açılışta kontrol + durum uçlarını ekler (config.py'ye dokunulmaz).
# ---------------------------------------------------------------------------
_DAILY_LOSS_LIMIT_KEY = "daily_loss_limit_pct"  # yüzde (başlangıç bakiyesine göre), 0 = kapalı
_GLOBAL_HALT_KEY = "global_trading_halt"  # "1" = tüm yeni paper girişleri durur
# G-14: sınırsız `get_trades(limit=None)` yerine tam-tablo okuması için üst sınır.
_RISK_TRADES_LIMIT = 5000


async def daily_loss_guard(now: float | None = None) -> dict:
    """Global kill-switch + günlük zarar limiti değerlendirmesi (D-11).

    Dönüş: ``{"halt": bool, "reason": str|None, "today_pnl": float, "limit_try": float|None}``

    * ``global_trading_halt`` DB ayarı "1" ise tüm yeni girişler durur.
    * ``daily_loss_limit_pct`` > 0 ise bugünkü gerçekleşen PnL
      ``-limit_pct% * başlangıç bakiye`` altına inerse girişler durur
      (kaybeden günü durduran mekanizma; eskiden yalnızca rapor alanıydı).
    """
    now = time.time() if now is None else float(now)
    try:
        halt_setting = str(await database.get_llm_setting(_GLOBAL_HALT_KEY, "0") or "0").strip().lower()
    except Exception:
        halt_setting = "0"
    if halt_setting in {"1", "true", "yes", "on"}:
        return {"halt": True, "reason": "global_kill_switch", "today_pnl": 0.0, "limit_try": None}
    try:
        limit_pct = float(await database.get_llm_setting(_DAILY_LOSS_LIMIT_KEY, "0") or 0)
    except (TypeError, ValueError):
        limit_pct = 0.0
    if limit_pct <= 0:
        return {"halt": False, "reason": None, "today_pnl": 0.0, "limit_try": None}
    initial = float(getattr(config, "INITIAL_BALANCE_TRY", 0) or 0)
    limit_try = abs(limit_pct) / 100.0 * initial
    trades = await database.get_trades(limit=_RISK_TRADES_LIMIT)
    day_start = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    today_pnl = sum(float(t.get("pnl") or 0.0) for t in trades if float(t.get("exit_time") or 0) >= day_start)
    if limit_try > 0 and today_pnl <= -limit_try:
        return {"halt": True, "reason": "daily_loss_limit", "today_pnl": today_pnl, "limit_try": limit_try}
    return {"halt": False, "reason": None, "today_pnl": today_pnl, "limit_try": limit_try}


@app.get("/api/risk/global-gate")
async def risk_global_gate():
    """Global kill-switch / günlük zarar limiti durumu (salt okunur, D-11)."""
    gate = await daily_loss_guard()
    try:
        limit_pct = float(await database.get_llm_setting(_DAILY_LOSS_LIMIT_KEY, "0") or 0)
    except (TypeError, ValueError):
        limit_pct = 0.0
    return {"paper_only": True, "daily_loss_limit_pct": limit_pct, **gate}


@app.post("/api/risk/kill-switch")
async def set_risk_kill_switch(payload: dict = None, request: Request = None):
    """Global kill-switch ve günlük zarar limitini ayarlar (admin, D-11).

    body: ``{"halt": bool, "daily_loss_limit_pct": float}`` — ikisi de opsiyonel.
    """
    admin = _require_admin(request)
    body = payload or {}
    if "halt" in body:
        halt = bool(body.get("halt"))
        await database.set_llm_setting(_GLOBAL_HALT_KEY, "1" if halt else "0")
    if "daily_loss_limit_pct" in body:
        try:
            limit_pct = max(0.0, min(float(body["daily_loss_limit_pct"]), 100.0))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="daily_loss_limit_pct sayısal olmalı")
        await database.set_llm_setting(_DAILY_LOSS_LIMIT_KEY, str(limit_pct))
    gate = await daily_loss_guard()
    await log_user_action(
        admin.get("username"),
        admin.get("role"),
        "risk",
        "GLOBAL_RISK_GATE_UPDATE",
        target="global",
        details={k: body.get(k) for k in ("halt", "daily_loss_limit_pct")},
        request=request,
    )
    return {"ok": True, "paper_only": True, **gate}


@app.post("/api/reset")
async def reset_all(request: Request = None):
    _require_admin(request)
    """Sanal portföy bakiyesini 10.000 TL olarak ayarla, açık pozisyonları kapat, eski işlemleri arşivle."""
    analyzer.positions.clear()
    analyzer.pending_orders.clear()
    analyzer._cooldown_until.clear()
    analyzer._timeout_block_until.clear()
    analyzer._hard_stop_block_until.clear()
    deleted = await database.reset_trading_data()
    try:
        from app.routers.auto_paper import reset_state

        reset_state()
    except Exception:
        pass
    _actor, _actor_role = _session_identity(request)
    await log_user_action(
        _actor,
        _actor_role,
        "portfolio",
        "PORTFOLIO_RESET",
        details={"reset_at": deleted.get("reset_at"), "wallet": deleted.get("wallet")},
        request=request,
    )
    await ws_manager.broadcast(
        {"type": "reset", "data": {"ok": True, "reset_at": deleted.get("reset_at"), "wallet": deleted.get("wallet")}}
    )
    return {
        "ok": True,
        "message": "Sanal portföy bakiyesi 10.000 TL olarak ayarlandı, önceki işlemler arşivlendi.",
        "reset_at": deleted.get("reset_at"),
        "wallet": deleted.get("wallet"),
        "deleted": deleted,
    }


# Geç bağlama: router modülleri burada tanımlı app düzeyi handler'ları çağrı
# zamanında çözer. main modülü tam yüklendikten sonra AÇIK olarak bağlanır;
# böylece router -> main yönünde döngüsel import oluşmaz ve hangi bağımlılığın
# gerçekten bağlandığı runtime_deps kaydında izlenir (eksik kalırsa açılışta
# assert_ready net hata verir; sessiz "ölü döngü" oluşamaz).
runtime_deps.bind(llm_chat_routes, "llm_open_paper_trade", llm_open_paper_trade)
runtime_deps.bind(llm_chat_routes, "symbol_analysis", symbol_analysis)
runtime_deps.bind(llm_chat_routes, "get_config", get_config)


async def get_strategy_stats():
    """LLM aracı: strateji bazlı işlem istatistikleri (kayıt olan stratejiler).

    G-14: `get_trades(limit=None)` tüm tabloyu çekiyordu → üst sınır uygulanır.
    """
    trades = await database.get_trades(limit=_RISK_TRADES_LIMIT)
    stats = {}
    for t in trades:
        name = str(t.get("strategy") or "Bilinmeyen")
        row = stats.setdefault(name, {"strategy": name, "trades": 0, "wins": 0, "pnl": 0.0, "commission": 0.0})
        pnl = float(t.get("pnl") or 0.0)
        row["trades"] += 1
        row["pnl"] += pnl
        row["commission"] += float(t.get("commission") or 0.0)
        if pnl > 0:
            row["wins"] += 1
    for row in stats.values():
        row["win_rate"] = (row["wins"] / row["trades"] * 100) if row["trades"] else 0.0
    return {"stats": stats, "active": ["CHAT_PREDICTION", "LLM_PAPER", "GLOBAL_LEAD_LAG"]}


runtime_deps.bind(llm_chat_routes, "get_strategy_stats", get_strategy_stats)
runtime_deps.bind(runtime_routes, "llm_open_paper_trade", llm_open_paper_trade)
runtime_deps.bind(runtime_routes, "gainers_radar", gainers_radar)

# Global erken-tespit katmanı (2026-10-07): köprünün yerel karşılığı. Günlük zarar
# kapısı AYNI fonksiyondur (Global tespiti de TR otonom işlemi açtığı için aynı
# riske tabidir).
from app import global_lead_lag

global_lead_lag.set_daily_loss_guard_fn(daily_loss_guard)
