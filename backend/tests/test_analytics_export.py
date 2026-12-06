from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import analytics_export as ax

app = FastAPI()
app.include_router(ax.router)
client = TestClient(app)
TOKEN = "t" * 40


class _Cur:
    def __init__(self, rows, cols=None):
        self._rows, self.description = rows, [(c,) for c in (cols or [])]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0]


class _Conn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append((sql, params))
        if "information_schema.columns" in sql:
            return _Cur([("id", "bigint"), ("symbol", "text"), ("created_at", "double precision"),
                         ("api_key", "text")])
        return _Cur([(2, "BTCTRY", 1.0, "s3cr3t"), (1, "ETHTRY", 0.5, None)],
                    ["id", "symbol", "created_at", "api_key"])


def _run(conn):
    async def fake(op):
        return op(conn)
    return fake


def test_disabled_without_env(monkeypatch):
    monkeypatch.delenv("ANALYTICS_EXPORT_TOKEN", raising=False)
    r = client.get("/api/analytics-export/table", params={"table": "llm_forecasts"},
                   headers={"X-Export-Token": TOKEN})
    assert r.status_code == 404


def test_short_env_token_keeps_disabled(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_TOKEN", "short")
    r = client.get("/api/analytics-export/tables", headers={"X-Export-Token": "short"})
    assert r.status_code == 404


def test_wrong_token_rejected(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_TOKEN", TOKEN)
    r = client.get("/api/analytics-export/table", params={"table": "llm_forecasts"},
                   headers={"X-Export-Token": "x" * 40})
    assert r.status_code == 401


def test_table_not_in_allowlist(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_TOKEN", TOKEN)
    for t in ("users", "user_binance_keys", "llm_providers", "audit_logs", "x; drop table trades"):
        r = client.get("/api/analytics-export/table", params={"table": t},
                       headers={"X-Export-Token": TOKEN})
        assert r.status_code == 422


def test_csv_export_masks_and_filters(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_TOKEN", TOKEN)
    conn = _Conn()
    with patch.object(ax.database, "_run_db", _run(conn)):
        r = client.get("/api/analytics-export/table",
                       params={"table": "llm_forecasts", "days": 2, "limit": 1},
                       headers={"X-Export-Token": TOKEN})
    assert r.status_code == 200
    assert r.headers["x-export-truncated"] == "true"
    assert r.headers["x-export-rows"] == "1"
    assert "s3cr3t" not in r.text and "***" in r.text
    select_sql, params = conn.sql[-1]
    assert select_sql.startswith('SELECT * FROM "llm_forecasts" WHERE "created_at" >= %s')
    assert params[-1] == 2


def test_middleware_bypasses_session_for_prefix():
    from app import main
    with patch.dict("os.environ", {"ANALYTICS_EXPORT_TOKEN": TOKEN}):
        c = TestClient(main.app)
        r = c.get("/api/analytics-export/table", params={"table": "users"},
                  headers={"X-Export-Token": TOKEN})
    assert r.status_code == 422  # oturum 401 değil, router'ın izin listesi cevabı


def test_post_form_token(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_TOKEN", TOKEN)
    conn = _Conn()
    with patch.object(ax.database, "_run_db", _run(conn)):
        bad = client.post("/api/analytics-export/table", data={"token": "x" * 40, "table": "llm_forecasts"})
        ok = client.post("/api/analytics-export/table",
                         data={"token": TOKEN, "table": "llm_forecasts", "format": "csv"})
    assert bad.status_code == 401
    assert ok.status_code == 200
    assert "content-disposition" not in ok.headers
    assert ok.headers["content-type"].startswith("text/plain")


def test_columns_and_prefix_filter(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_TOKEN", TOKEN)
    conn = _Conn()
    with patch.object(ax.database, "_run_db", _run(conn)):
        bad = client.get("/api/analytics-export/table",
                         params={"table": "llm_forecasts", "columns": 'id,"x'},
                         headers={"X-Export-Token": TOKEN})
        ok = client.get("/api/analytics-export/table",
                        params={"table": "llm_forecasts", "columns": "id,symbol",
                                "prefix_filter": "symbol:BT_"},
                        headers={"X-Export-Token": TOKEN})
    assert bad.status_code == 422
    assert ok.status_code == 200
    sql, params = conn.sql[-1]
    assert sql.startswith('SELECT "id", "symbol" FROM "llm_forecasts" WHERE "symbol"::text LIKE %s')
    assert params[0] == "BT\\_%"
