"""Anahtarla korunan, salt okunur analiz dışa aktarımı (2026-12-06).

Amaç: Claude'un analiz için seçili tabloları, panelden CSV indirmeye gerek
kalmadan doğrudan çekebilmesi. Oturum (cookie) auth'u yerine env'deki gizli
anahtar kullanılır:

- ``ANALYTICS_EXPORT_TOKEN`` boşsa veya 32 karakterden kısaysa uç KAPALIDIR (404).
- İstek ``X-Export-Token`` başlığında anahtarı taşımalı (sabit zamanlı karşılaştırma).
- Yalnız izin listesindeki tablolar; kullanıcı, API anahtarı, parola, sohbet ve
  denetim tabloları listede YOK. Hassas sütunlar ayrıca ``***`` ile maskelenir.
- Salt okuma: yalnız SELECT, satır limiti ve gün filtresi.

Auth middleware bu önek için oturum aramaz (bkz. ``main.require_admin_session``);
korumanın tamamı bu dosyadadır.
"""
from __future__ import annotations

import csv
import hmac
import io
import json
import os
import time
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request, Response

from app import database, security

router = APIRouter()

PATH_PREFIX = "/api/analytics-export/"
_MIN_TOKEN_LEN = 32
_DEFAULT_LIMIT = 5000
_MAX_LIMIT = 20000
_MAX_DAYS = 90

# tablo -> zaman sütunu (gün filtresi ve sıralama için). None: filtre yok.
EXPORT_TABLES: dict[str, str | None] = {
    "auto_paper_trades": "entry_time",
    "auto_paper_fills": "ts",
    "auto_paper_trade_diagnostics": None,
    "monitoring_notifications": "detected_at",
    "notification_shadow": None,
    "notification_trade_plans": None,
    "entry_shadow_signals": "signal_ts",
    "macd_exit_shadow": "signal_ts",
    "llm_forecasts": "created_at",
    "llm_forecast_lessons": "generated_at",
    "trailing_guard_exits": "exited_at",
    "trades": None,
    "positions": None,
    "paper_orders": None,
    "signals": None,
    "decision_logs": None,
    "velocity_candidates": None,
    "chart_forecasts": None,
    "chat_predictions": None,
    "calibration_runs": None,
    "large_move_paper": None,
    "large_move_early_watch": None,
    "unified_candidate_outcomes": None,
    "unified_scan_runs": None,
    "ma_buy_signals": None,
    "rising_alerts": None,
    "daily_rising_candidates": None,
    "signal_eta_samples": None,
    "combined_paper_trades": None,
}
# Zaman sütunu açıkça verilmeyen tablolarda sırayla denenir.
_TIME_CANDIDATES = ("created_at", "detected_at", "entry_time", "ts", "opened_at",
                    "closed_at", "exit_time", "updated_at")
_NUMERIC_TYPES = {"double precision", "real", "numeric", "bigint", "integer", "smallint"}
_TS_TYPES = {"timestamp with time zone", "timestamp without time zone", "date"}


def _configured_token() -> str:
    return (os.getenv("ANALYTICS_EXPORT_TOKEN") or "").strip()


def _authorize(request: Request, given: str | None = None) -> None:
    expected = _configured_token()
    if len(expected) < _MIN_TOKEN_LEN:
        # Kapalıyken varlığını da belli etme.
        raise HTTPException(status_code=404, detail="Not Found")
    if given is None:
        given = request.headers.get("x-export-token") or ""
    given = str(given).strip()
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Geçersiz dışa aktarım anahtarı")


def _column_types(conn, table: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    out = {}
    for r in rows:
        name = r["column_name"] if isinstance(r, dict) else r[0]
        dtype = r["data_type"] if isinstance(r, dict) else r[1]
        out[str(name)] = str(dtype).lower()
    return out


def _pick_time_column(table: str, types: dict[str, str]) -> str | None:
    preferred = EXPORT_TABLES.get(table)
    for col in ((preferred,) if preferred else ()) + _TIME_CANDIDATES:
        if col in types and (types[col] in _NUMERIC_TYPES or types[col] in _TS_TYPES):
            return col
    return None


async def _form(request: Request) -> dict[str, str]:
    """Form gövdesi (urlencoded). Betik ağ erişimi olmayan tarayıcılar yalnız
    form POST ile gezinebildiği için anahtar URL'ye değil gövdeye konur."""
    raw = (await request.body())[:8192].decode("utf-8", "replace")
    return {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}


@router.post("/api/analytics-export/tables")
async def analytics_export_tables_post(request: Request):
    form = await _form(request)
    _authorize(request, form.get("token", ""))
    return await _tables_payload()


@router.post("/api/analytics-export/table")
async def analytics_export_table_post(request: Request):
    form = await _form(request)
    _authorize(request, form.get("token", ""))
    days = form.get("days") or None
    resp = await _table_response(
        str(form.get("table") or ""), float(days) if days else None,
        int(form.get("limit") or _DEFAULT_LIMIT), str(form.get("format") or "json"),
        form.get("columns") or "", form.get("prefix_filter") or "")
    # Tarayıcıda indirme yerine sayfada göster.
    if "content-disposition" in resp.headers:
        del resp.headers["content-disposition"]
    if resp.media_type and resp.media_type.startswith("text/csv"):
        resp.headers["content-type"] = "text/plain; charset=utf-8"
    return resp


@router.get("/api/analytics-export/tables")
async def analytics_export_tables(request: Request):
    _authorize(request)
    return await _tables_payload()


async def _tables_payload():

    def op(conn):
        out = []
        for name in EXPORT_TABLES:
            types = _column_types(conn, name)
            if not types:
                continue
            count = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()
            count = count[0] if not isinstance(count, dict) else list(count.values())[0]
            out.append({"table": name, "rows": int(count),
                        "time_column": _pick_time_column(name, types),
                        "columns": list(types)})
        return out

    return {"tables": await database._run_db(op)}


@router.get("/api/analytics-export/table")
async def analytics_export_table(request: Request, table: str = "", days: float | None = None,
                                 limit: int = _DEFAULT_LIMIT, format: str = "csv",
                                 columns: str = "", prefix_filter: str = ""):
    _authorize(request)
    return await _table_response(table, days, limit, format, columns, prefix_filter)


async def _table_response(table: str, days: float | None, limit: int, format: str,
                          columns: str = "", prefix_filter: str = "") -> Response:
    """columns: virgüllü kolon listesi (boş = hepsi). prefix_filter: "kolon:önek"
    (metin kolonunda LIKE 'önek%'). Kolon adları gerçek şemaya karşı doğrulanır."""
    name = str(table or "").strip()
    if name not in EXPORT_TABLES:
        raise HTTPException(status_code=422, detail="Tablo izin listesinde değil")
    fmt = str(format or "csv").lower()
    if fmt not in {"csv", "json"}:
        raise HTTPException(status_code=422, detail="format csv veya json olmalı")
    limit = max(1, min(int(limit), _MAX_LIMIT))
    if days is not None:
        days = max(0.01, min(float(days), _MAX_DAYS))

    def op(conn):
        types = _column_types(conn, name)
        if not types:
            raise HTTPException(status_code=404, detail="Tablo bulunamadı")
        tcol = _pick_time_column(name, types)
        wanted = [c.strip() for c in str(columns or "").split(",") if c.strip()]
        unknown = [c for c in wanted if c not in types]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Bilinmeyen kolon: {unknown}")
        select = ", ".join(f'"{c}"' for c in wanted) if wanted else "*"
        conds, params = [], []
        if days is not None and tcol:
            since = time.time() - days * 86400.0
            if types[tcol] in _NUMERIC_TYPES:
                conds.append(f'"{tcol}" >= %s')
            else:
                conds.append(f'"{tcol}" >= to_timestamp(%s)')
            params.append(since)
        if prefix_filter:
            fcol, _, prefix = str(prefix_filter).partition(":")
            if fcol not in types:
                raise HTTPException(status_code=422, detail="prefix_filter kolonu bilinmiyor")
            conds.append(f'"{fcol}"::text LIKE %s')
            params.append(prefix.replace("%", r"\%").replace("_", r"\_") + "%")
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        order = f'ORDER BY "{tcol}" DESC' if tcol else "ORDER BY 1 DESC"
        params.append(limit + 1)
        cur = conn.execute(f'SELECT {select} FROM "{name}" {where} {order} LIMIT %s', tuple(params))
        cols = [d[0] for d in cur.description]
        rows = [dict(r) if isinstance(r, dict) else dict(zip(cols, r)) for r in cur.fetchall()]
        return cols, rows, tcol

    try:
        cols, rows, tcol = await database._run_db(op)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tablo okunamadı: {exc}")
    truncated = len(rows) > limit
    rows = rows[:limit]
    sensitive = security.mask_sensitive_columns(cols)
    if sensitive:
        rows = [security.mask_sensitive_row(r, sensitive) for r in rows]
    headers = {"X-Export-Rows": str(len(rows)),
               "X-Export-Truncated": "true" if truncated else "false",
               "X-Export-Time-Column": tcol or "",
               "Cache-Control": "no-store"}

    if fmt == "json":
        body = json.dumps({"table": name, "columns": cols, "rows": rows,
                           "truncated": truncated, "masked_columns": sorted(sensitive)},
                          ensure_ascii=False, default=str)
        return Response(content=body, media_type="application/json; charset=utf-8", headers=headers)

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: (json.dumps(v, ensure_ascii=False, default=str)
                             if isinstance(v, (dict, list)) else v) for k, v in r.items()})
    headers["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    return Response(content=buf.getvalue(), media_type="text/csv; charset=utf-8", headers=headers)
