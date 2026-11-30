"""Prometheus metrikleri (gözlemlenebilirlik katmanı).

Neden var
---------
2026-11-29 denetimi: ``prometheus|/metrics|sentry`` araması **0 sonuç** verdi.
Sistemde 70+ arka plan döngüsü çalışıyor, ancak tek bir metrik yoktu: bir döngü
sessizce 40 dakika takılsa bunu görmenin yolu yoktu (``/health`` yalnız "kalıcı
başarısız" durumunu ve PTY/süreç ayakta mı bilgisini veriyordu).

Tasarım kararları
-----------------
1. **Tek doğruluk kaynağı**: döngü durumu ``api_common`` içinde zaten tutuluyor
   (``_background_registry``, ``_restart_counters``, ``_failed_loops``). Metrikler
   bu kayıtların kopyasını TUTMAZ; scrape anında okunur (``_LoopStateCollector``).
2. **Tur nabzı (beat)**: döngü gövdesinden ``beat("<döngü>")`` çağrılır. Bu, ucuz
   bir sözlük güncellemesi + iki metrik set işlemidir; tur başına maliyeti
   ölçülemeyecek kadar küçüktür ve döngüye asla istisna sızdırmaz (try/except).
3. **Kardinalite**: HTTP yolları şablonlanır (``/api/signals/123`` →
   ``/api/signals/{id}``); serbest metin (hata mesajı vb.) etiket olmaz.
4. **Güvenlik**: ``/metrics`` varsayılan olarak SADECE loopback'e açıktır.
   Uzaktan scrape gerekiyorsa ``SCALPER_METRICS_TOKEN`` verilir; o zaman
   ``?token=...`` veya ``Authorization: Bearer ...`` zorunlu olur.
   (Docker içinde scrape edecekseniz: ``http://127.0.0.1:8004/metrics``.)
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import re
import time

from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Counter, Gauge, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily

CONTENT_TYPE = CONTENT_TYPE_LATEST
TOKEN_ENV = "SCALPER_METRICS_TOKEN"

# ---------------------------------------------------------------------------
# Döngü metrikleri
# ---------------------------------------------------------------------------
# `ticks_total`  → döngü kaç tur attı (sayaç, restart'ta sıfırlanmaz: süreç ömrü)
# `last_tick_ts` → son turun bitiş zamanı; yaşı Grafana'da `time() - metric`
# `errors_total` → tur içinde yakalanan hatalar (kind = istisna sınıfı)
LOOP_TICKS = Counter("scalper_loop_ticks_total", "Arka plan döngüsünün tamamladığı tur sayısı.", ["loop"])
LOOP_ERRORS = Counter("scalper_loop_errors_total", "Döngü turunda yakalanan hata sayısı.", ["loop", "kind"])
LOOP_LAST_TICK = Gauge(
    "scalper_loop_last_tick_timestamp_seconds", "Döngünün son turu bitirdiği zaman (epoch sn).", ["loop"]
)

# ---------------------------------------------------------------------------
# HTTP metrikleri
# ---------------------------------------------------------------------------
HTTP_REQUESTS = Counter(
    "scalper_http_requests_total", "HTTP istek sayısı (yol şablonu, durum kodu).", ["method", "route", "status"]
)
HTTP_DURATION = Histogram(
    "scalper_http_request_duration_seconds",
    "HTTP istek süresi (sn).",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
HTTP_INFLIGHT = Gauge("scalper_http_requests_in_flight", "Şu anda işlenen HTTP istek sayısı.")

# Süreç içi nabız defteri (sayaç/Gauge ile aynı veriyi tutar; yaş hesabı ve
# /metrics JSON'u için tek yerde durur, scrape'te prometheus_client'e yazılır).
_beats: dict[str, dict] = {}

# Fonksiyon adı → supervisor kayıt adı eşlemesi. `_start_background` doldurur.
# Neden: döngü gövdesinde çağrılan `beat("global_radar_connect_loop")` ile
# `/health` ve restart sayaçlarının kullandığı kayıt adı (`global-radar`) aynı
# etikete düşsün; aksi hâlde `up` ve `ticks` serileri birleşmez.
_bound: dict[str, str] = {}


def bind(registration_name: str, coro_factory) -> None:
    """Supervisor kayıt adı ile coroutine fonksiyon adını eşle (idempotent)."""
    try:
        func = getattr(coro_factory, "func", coro_factory)  # functools.partial
        func_name = getattr(func, "__name__", None)
        if func_name and registration_name:
            _bound[func_name] = registration_name
    except Exception:  # noqa: BLE001
        pass


def label_for(name: str) -> str:
    """Döngü etiketi: kayıt adı varsa o, yoksa fonksiyon adı."""
    return _bound.get(name, name)


def beat(name: str) -> None:
    """Döngü bir turu başarıyla bitirdi. Döngü gövdesinden çağrılır.

    Asla istisna fırlatmaz: metrik katmanı iş mantığını durdurmamalı.
    """
    try:
        name = label_for(name)
        LOOP_TICKS.labels(name).inc()
        LOOP_LAST_TICK.labels(name).set(time.time())
        entry = _beats.get(name)
        if entry is None:
            _beats[name] = {"loops": 1, "errors": 0, "last_tick": time.time()}
        else:
            entry["loops"] += 1
            entry["last_tick"] = time.time()
    except Exception:  # noqa: BLE001 - metrik asla döngüyü öldürmez
        pass


def beat_error(name: str, exc: BaseException | None = None, kind: str | None = None) -> None:
    """Döngü turunda yakalanan hata (döngü ölmedi). Sayaç artar, tur nabzı artmaz."""
    try:
        name = label_for(name)
        LOOP_ERRORS.labels(name, kind or (type(exc).__name__ if exc else "unknown")).inc()
        entry = _beats.setdefault(name, {"loops": 0, "errors": 0, "last_tick": None})
        entry["errors"] += 1
    except Exception:  # noqa: BLE001
        pass


def snapshot() -> dict:
    """Döngü nabız defterinin kopyası (test/diagnostik yüzeyi)."""
    return {name: dict(info) for name, info in _beats.items()}


def reset() -> None:
    """Test izolasyonu: nabız defterini ve eşlemeyi temizle."""
    _beats.clear()
    _bound.clear()


# ---------------------------------------------------------------------------
# api_common kayıtlarından scrape anında üretilen metrikler
# ---------------------------------------------------------------------------
class _LoopStateCollector:
    """Supervisor durumunu (canlı görev, restart, kalıcı hata) metrige çevirir.

    Kopya tutmaz: her scrape'te `api_common.background_snapshot()` okunur, böylece
    iki ayrı doğruluk kaynağı oluşmaz.
    """

    def collect(self):
        up = GaugeMetricFamily("scalper_background_loop_up", "Kayıtlı canlı görev var mı (1/0).", labels=["loop"])
        restarts = GaugeMetricFamily(
            "scalper_background_loop_restarts", "Ardışık yeniden başlatma denemesi.", labels=["loop"]
        )
        failed = GaugeMetricFamily(
            "scalper_background_loop_failed", "Kalıcı olarak başarısız (1) / sağlıklı (0).", labels=["loop"]
        )
        failed_at = GaugeMetricFamily(
            "scalper_background_loop_failed_at_timestamp_seconds",
            "Kalıcı hataya düşme zamanı (epoch sn).",
            labels=["loop"],
        )
        last_ok = GaugeMetricFamily(
            "scalper_background_loop_last_tick_timestamp_seconds",
            "Son tur nabzı (epoch sn); 0 = hiç tur atmadı.",
            labels=["loop"],
        )
        tick_age = GaugeMetricFamily(
            "scalper_background_loop_tick_age_seconds",
            "Son turbdan bu yana geçen süre (sn); -1 = hiç tur yok.",
            labels=["loop"],
        )
        running = GaugeMetricFamily("scalper_background_tasks_running", "Süreçteki canlı background görev sayısı.")
        max_restarts = GaugeMetricFamily("scalper_background_max_restarts", "İzin verilen en fazla ardışık restart.")
        now = time.time()
        try:
            from app import api_common

            state = api_common.background_snapshot()
        except Exception:  # noqa: BLE001 - scrape asla 500 dönmemeli
            yield running
            yield max_restarts
            return
        loops = state.get("loops") or {}
        # Nabız almış ama kayıtlı olmayan (örn. tek seferlik iş) döngüleri de göster.
        for name in set(loops) | set(_beats):
            info = loops.get(name) or {}
            up.add_metric([name], 1 if info.get("running") else 0)
            restarts.add_metric([name], float(info.get("restarts") or 0))
            failed.add_metric([name], 1 if info.get("failed") else 0)
            if info.get("failed"):
                failed_at.add_metric([name], float(info.get("failed_at") or 0))
            beat_info = _beats.get(name) or {}
            last = beat_info.get("last_tick")
            last_ok.add_metric([name], float(last or 0))
            tick_age.add_metric([name], round(now - last, 3) if last else -1.0)
        running.add_metric([], float(state.get("running_count") or 0))
        max_restarts.add_metric([], float(state.get("max_restarts") or 0))
        yield up
        yield restarts
        yield failed
        yield failed_at
        yield last_ok
        yield tick_age
        yield running
        yield max_restarts


_collector_registered = False


def _ensure_collector() -> None:
    global _collector_registered
    if _collector_registered:
        return
    try:
        REGISTRY.register(_LoopStateCollector())
        _collector_registered = True
    except ValueError:  # zaten kayıtlı (test yeniden import)
        _collector_registered = True


def payload() -> bytes:
    """Prometheus text exposition gövdesi."""
    _ensure_collector()
    return generate_latest(REGISTRY)


# ---------------------------------------------------------------------------
# ASGI ara katmanı: istek sayısı / süre / eşzamanlılık
# ---------------------------------------------------------------------------
_ID_RE = re.compile(r"/(?:\d+|[0-9a-fA-F]{8,})(?=/|$)")
_UUID_RE = re.compile(r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)")


def route_template(scope) -> str:
    """İstek yolunu düşük kardinaliteli şablona indirger."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    if path:
        return path
    raw = scope.get("path") or "/"
    shaped = _UUID_RE.sub("/{id}", raw)
    shaped = _ID_RE.sub("/{id}", shaped)
    return shaped[:100] or "/"


class MetricsMiddleware:
    """Saf ASGI ara katmanı (BaseHTTPMiddleware ek görev açmaz, ucuz)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        method = scope.get("method") or "GET"
        started = time.perf_counter()
        status_holder = {"code": 0}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                status_holder["code"] = int(message.get("status") or 0)
            await send(message)

        HTTP_INFLIGHT.inc()
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            HTTP_INFLIGHT.dec()
            route = route_template(scope)
            code = status_holder["code"] or 500
            try:
                HTTP_REQUESTS.labels(method, route, str(code)).inc()
                HTTP_DURATION.labels(method, route).observe(time.perf_counter() - started)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Erişim kapısı
# ---------------------------------------------------------------------------
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "testclient"}
# Docker'da port yayını (`127.0.0.1:8004:8004`) isteği container'a KÖPRÜ
# IP'sinden (172.17.0.1 gibi) ulaştırır; backend loopback görmez. Bu yüzden
# "token yoksa yalnız loopback" kuralı host'tan yapılan scrape'i 403'e düşürdü
# (2026-11-30 canlı ölçüm: {"detail":"metrik erişimi kapalı..."}). Kural artık
# özel/ayrılmış ağ adreslerini (RFC1918 + IPv6 ULA/loopback) kabul eder; port
# yalnız 127.0.0.1'e yayınlandığı için internetten erişim yoktur.
def _is_private_host(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host.split("%")[0].strip())
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback or addr.is_link_local


def metrics_allowed(client_host: str | None, provided_token: str | None) -> bool:
    """``/metrics`` erişim kuralı.

    - ``SCALPER_METRICS_TOKEN`` tanımlıysa: token eşleşmesi (sabit zamanlı) şart.
    - Tanımlı değilse: loopback + özel ağ adresleri (Docker köprüsü dahil).
      Genel (public) IP'ler reddedilir; dışarıdan scrape için token gerekir.
    """
    expected = os.getenv(TOKEN_ENV, "").strip()
    if expected:
        return bool(provided_token) and hmac.compare_digest(str(provided_token), expected)
    host = (client_host or "").split("%")[0].strip().lower()
    if host in _LOOPBACK_HOSTS:
        return True
    return _is_private_host(host)


__all__ = [
    "beat",
    "beat_error",
    "bind",
    "label_for",
    "payload",
    "snapshot",
    "reset",
    "MetricsMiddleware",
    "metrics_allowed",
    "route_template",
    "CONTENT_TYPE",
    "TOKEN_ENV",
]
