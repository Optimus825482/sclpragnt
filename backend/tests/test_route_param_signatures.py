"""Route dekoratörü ↔ fonksiyon imzası kalkanı.

2026-11-30 arızası: `97315a99` ("uzun fonksiyonları böl" refactor'ü) yeni bir
yardımcı fonksiyonu (`_active_notif_fallback_to_trade`) dekoratör ile endpoint
arasına soktu. Sonuç: `@router.get("/api/monitoring/active-notification/{symbol}")`
**yardımcıya** bağlandı, gerçek endpoint (`monitoring_active_notification`) hiç
yayınlanmadı. Grafik sayfası her 15 sn'de bu adresi çağırdı ve FastAPI zorunlu
query parametreleri (`row`, `now`, `horizon` …) yüzünden **422** döndü; radar
bildirim paneli sessizce çalışmaz oldu, konsol saniyede bir 422 ile doldu.

Birim testleri fonksiyonu doğrudan çağırdığı için (`monitoring.monitoring_active_notification("X")`)
arıza görünmedi. Bu test HTTP katmanını denetler: yolda `{param}` olarak duran her
değer, endpoint fonksiyonunun imzasında bulunmak ZORUNDA.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
import unittest

from fastapi.routing import APIRoute

from app import routers as routers_pkg

_PATH_PARAM = re.compile(r"{([A-Za-z_][A-Za-z0-9_]*)}")
_ROUTER_ATTRS = ("router", "router_alias")


def _iter_routes():
    """`app.routers` altındaki her router'daki APIRoute'ları (modül adıyla) üretir."""
    for info in pkgutil.iter_modules(routers_pkg.__path__):
        module = importlib.import_module(f"app.routers.{info.name}")
        for attr in _ROUTER_ATTRS:
            router = getattr(module, attr, None)
            if router is None:
                continue
            for route in getattr(router, "routes", []) or []:
                if isinstance(route, APIRoute):
                    yield info.name, route


class RouteParamSignatureTest(unittest.TestCase):
    def test_kalkan_gercekten_yakaliyor(self):
        """Kalkan boş yere yeşil yanmasın: bilerek bozuk route'u yakalamalı."""

        async def yardimci(row, now: float):  # yol parametresi `symbol` imzada YOK
            return None

        bozuk = APIRoute("/api/x/{symbol}", yardimci, methods=["GET"])
        declared = set(_PATH_PARAM.findall(bozuk.path))
        missing = declared - set(inspect.signature(bozuk.endpoint).parameters)
        self.assertEqual({"symbol"}, missing)

    def test_yol_parametresi_imzada_var(self):
        """`{symbol}` gibi yol parametreleri endpoint imzasında yoksa route bozuktur."""
        problems = []
        for module_name, route in _iter_routes():
            declared = set(_PATH_PARAM.findall(route.path))
            params = set(inspect.signature(route.endpoint).parameters)
            missing = declared - params
            if missing:
                problems.append(
                    f"{module_name}: {route.path} -> {route.endpoint.__name__} "
                    f"eksik parametre {sorted(missing)}"
                )
        self.assertEqual([], problems, "Yol parametresi imzada yok (dekoratör yanlış fonksiyona bağlı):\n" + "\n".join(problems))

    def test_active_notification_dogru_handler_a_bagli(self):
        """Regresyon kilidi: radar bildirimi ucu GERÇEK endpoint'e bağlı olmalı."""
        matches = [
            route
            for _, route in _iter_routes()
            if route.path.endswith("/monitoring/active-notification/{symbol}")
        ]
        self.assertEqual(1, len(matches), "active-notification ucu tek ve doğru olmalı")
        route = matches[0]
        self.assertEqual("monitoring_active_notification", route.endpoint.__name__)
        self.assertEqual({"symbol"}, set(inspect.signature(route.endpoint).parameters))
        self.assertEqual({"GET"}, set(route.methods or ()))


if __name__ == "__main__":
    unittest.main()
