"""`/metrics` ve döngü nabız katmanının sözleşme testleri.

NEDEN: 2026-11-29 denetiminde sistemde **tek bir metrik yoktu**; 70+ arka plan
döngüsü çalışıyor ama hiçbirinin canlılığı ölçülemiyordu. Bu dosya üç şeyi
kilitler:

1. `/metrics` ucu gerçekten exposition üretir (aile adları sabit).
2. Erişim kapısı: token yoksa yalnız loopback; token varsa zorunlu.
3. **Nabız kaybolmaz**: `while True` içeren her `*_loop` fonksiyonu
   `metrics.beat(...)` çağırmak zorunda. (Bu kural olmadan döngü metrikleri
   sessizce boşalabilir — nitekim geliştirme sırasında tam bu oldu.)
"""

import ast
import pathlib

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from fastapi.testclient import TestClient

from app import metrics


@pytest.fixture(autouse=True)
def _clean_metrics():
    metrics.reset()
    yield
    metrics.reset()


def _build_app():
    """Gerçek yolu taklit eden minimal uygulama (sistem router'ı + kapı)."""
    app = FastAPI()
    app.add_middleware(metrics.MetricsMiddleware)

    @app.get("/metrics")
    async def prometheus_metrics(request: Request):
        token = request.query_params.get("token")
        if not token:
            auth = request.headers.get("authorization") or ""
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        client_host = request.client.host if request.client else None
        if not metrics.metrics_allowed(client_host, token):
            raise HTTPException(status_code=403, detail="metrik erişimi kapalı")
        return Response(content=metrics.payload(), media_type=metrics.CONTENT_TYPE)

    @app.get("/api/signals/{signal_id}")
    async def signal(signal_id: int):
        return {"id": signal_id}

    return app


class TestMetricsEndpoint:
    def test_loopback_scrape_calisir(self):
        client = TestClient(_build_app())
        r = client.get("/metrics")
        assert r.status_code == 200
        assert "text/plain" in r.headers["content-type"]
        body = r.text
        for family in ("scalper_loop_ticks_total", "scalper_background_loop_up", "scalper_http_requests_total"):
            assert family in body

    def test_token_yoksa_yalniz_loopback_ve_ozel_ag(self, monkeypatch):
        # 2026-11-30: Docker port yayınında istek köprü IP'sinden (172.x) gelir →
        # özel ağ adresleri kabul edilir; GENEL adresler reddedilir.
        monkeypatch.delenv(metrics.TOKEN_ENV, raising=False)
        assert metrics.metrics_allowed("127.0.0.1", None) is True
        assert metrics.metrics_allowed("172.17.0.1", None) is True
        assert metrics.metrics_allowed("10.1.2.3", None) is True
        assert metrics.metrics_allowed("8.8.8.8", None) is False
        assert metrics.metrics_allowed("1.1.1.1", None) is False

    def test_token_varsa_zorunlu(self, monkeypatch):
        monkeypatch.setenv(metrics.TOKEN_ENV, "gizli-token")
        client = TestClient(_build_app())
        assert client.get("/metrics").status_code == 403
        assert client.get("/metrics", params={"token": "yanlis"}).status_code == 403
        ok = client.get("/metrics", params={"token": "gizli-token"})
        assert ok.status_code == 200
        bearer = client.get("/metrics", headers={"Authorization": "Bearer gizli-token"})
        assert bearer.status_code == 200

    def test_http_metrigi_yol_sablonuyla_sayilir(self):
        client = TestClient(_build_app())
        client.get("/api/signals/12345")
        client.get("/api/signals/99999")
        body = client.get("/metrics").text
        # İki istek TEK etikette toplanır (somut id etiket OLMAZ):
        assert 'route="/api/signals/{signal_id}"' in body
        assert 'route="/api/signals/12345"' not in body

    def test_route_template_yolu_sablonlar(self):
        assert metrics.route_template({"path": "/api/positions/42"}) == "/api/positions/{id}"
        assert metrics.route_template({"path": "/x/0f8fad5b-d9cb-469f-a165-70867728950e/yz"}) == "/x/{id}/yz"
        assert metrics.route_template({"path": "/health"}) == "/health"

    def test_metrics_kendi_isragini_saymaz(self):
        client = TestClient(_build_app())
        client.get("/metrics")
        body = client.get("/metrics").text
        assert 'route="/metrics"' not in body


class TestBeat:
    def test_beat_sayaci_artirir_ve_zaman_damgasi_yazar(self):
        metrics.beat("demo-loop")
        metrics.beat("demo-loop")
        snap = metrics.snapshot()["demo-loop"]
        assert snap["loops"] == 2
        assert snap["last_tick"] and snap["last_tick"] > 0

    def test_bind_fonksiyon_adini_kayit_adina_baglar(self):
        def global_radar_connect_loop():
            pass

        metrics.bind("global-radar", global_radar_connect_loop)
        assert metrics.label_for("global_radar_connect_loop") == "global-radar"
        metrics.beat("global_radar_connect_loop")
        assert "global-radar" in metrics.snapshot()

    def test_beat_error_tur_sayaci_artirmaz(self):
        metrics.beat("err-loop")
        metrics.beat_error("err-loop", ValueError("boom"))
        snap = metrics.snapshot()["err-loop"]
        assert snap["loops"] == 1
        assert snap["errors"] == 1
        body = metrics.payload().decode()
        assert 'scalper_loop_errors_total{kind="ValueError",loop="err-loop"} 1.0' in body

    def test_beat_istisna_firlatmaz(self, monkeypatch):
        def patlat(*_a, **_k):
            raise RuntimeError("kasten")

        monkeypatch.setattr(metrics.LOOP_TICKS, "labels", patlat)
        metrics.beat("dayanikli-loop")  # istisna sizmamali
        monkeypatch.undo()


class TestLoopInstrumentationGuard:
    """Statik kalkan: `while True` içeren her `*_loop` fonksiyonu nabız atmalı."""

    APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "app"

    def _loops_without_beat(self):
        missing = []
        for path in sorted(self.APP_DIR.glob("*.py")):
            src = path.read_text(encoding="utf-8")
            if "while True" not in src:
                continue
            tree = ast.parse(src)
            for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                if not fn.name.endswith("_loop"):
                    continue
                has_while = any(
                    isinstance(n, ast.While) and isinstance(n.test, ast.Constant) and n.test.value is True
                    for n in ast.walk(fn)
                )
                if not has_while:
                    continue
                body = ast.get_source_segment(src, fn) or ""
                if "metrics.beat(" not in body:
                    missing.append(f"{path.name}:{fn.name}:{fn.lineno}")
        return missing

    def test_her_dongu_nabiz_at_iyor(self):
        missing = self._loops_without_beat()
        assert missing == [], f"nabız atmayan döngüler: {missing}"
