"""Admin yüzeyi: kullanıcı yönetimi, veritabanı tarayıcısı, denetim kayıtları.

``app/main.py`` içinden taşındı (god-module ayrıştırma, dilim 1). Davranış birebir:
- Yönlendirici ``main`` içinde eski konumda kaydedilir; rota sırası ve OpenAPI değişmez.
- ``_require_admin`` / ``_hash_password`` / ``_public_user`` hâlâ ``app.main`` içinde
  tanımlı; buradaki sarmalayıcılar çağrı anında ``main`` üzerinden çözer, böylece
  testlerin ``patch.object(main, ...)`` kullanımı bozulmaz.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, Response

from app import database, security
from app.api_common import log_user_action

router = APIRouter()


def _require_admin(request):
    from app import main
    return main._require_admin(request)


def _hash_password(value: str) -> str:
    from app import main
    return main._hash_password(value)


def _public_user(user: dict) -> dict:
    from app import main
    return main._public_user(user)

_ADMIN_EXPORT_MAX_ROWS = 20000
_DB_TABLE_DESCRIPTIONS = {
    "agent_eval_cases": "Ajan değerlendirme test senaryoları",
    "agent_eval_runs": "Ajan değerlendirme koşu kayıtları",
    "agent_evaluations": "Ajan çıktı değerlendirme sonuçları",
    "agent_experiences": "Ajan deneyim kayıtları (self-learning)",
    "agent_trace_events": "Ajan izleme (trace) olayları",
    "agent_traces": "Ajan işlem izleri",
    "alert_events": "Uyarı tetiklenme olayları",
    "alert_rules": "Uyarı kuralları",
    "analysis_snapshots": "Analiz anlık görüntüleri (regime/confluence)",
    "audit_logs": "Güvenlik ve kullanıcı hareket kayıtları",
    "chart_forecasts": "Chart tahmin journal'ı",
    "chart_settings": "Chart indikatör ayarları (sembol bazlı)",
    "chat_messages": "Chat mesaj geçmişi",
    "chat_prediction_insights": "Chat tahmin öğrenme içgörüleri",
    "chat_predictions": "Chat tahmin kayıtları",
    "decision_logs": "Strateji karar günlüğü",
    "embedding_jobs": "Embedding iş kuyruğu",
    "historical_candles": "Geçmiş mum verisi",
    "historical_feature_snapshots": "Geçmiş özellik anlık görüntüleri",
    "llm_forecast_lessons": "LLM tahmin dersleri (aktif/candidate)",
    "llm_forecasts": "LLM tahmin journal'ı",
    "llm_models": "LLM model tanımları",
    "llm_providers": "LLM sağlayıcıları (API anahtarları şifreli)",
    "llm_settings": "LLM ayar anahtar-değer deposu",
    "llm_skills": "LLM uzmanlık talimatları",
    "llm_symbol_guards": "Sembol koruma/cooldown kayıtları",
    "llm_tool_logs": "LLM araç çağrı günlüğü",
    "memory_documents": "Hafıza belgeleri",
    "memory_embeddings": "Hafıza vektör embedding'leri",
    "memory_relations": "Hafıza ilişki grafiği",
    "memory_retrieval_logs": "Hafıza getirme günlüğü",
    "microstructure_snapshots": "Mikro yapı (orderbook/akış) anlık görüntüleri",
    "migration_meta": "Şema migrasyon durumu",
    "ml_model_artifacts": "ML model artifact meta verisi",
    "monitoring_notifications": "Radar bildirim geçmişi",
    "notification_channels": "Bildirim kanal tanımları",
    "paper_orders": "Paper emir kayıtları",
    "positions": "Açık pozisyonlar",
    "push_subscriptions": "Web push abonelikleri",
    "replay_klines": "Replay/analiz için geçici mum verisi",
    "research_patterns": "Desen araştırma bulguları",
    "research_runs": "Araştırma koşu kayıtları",
    "signals": "Sinyal günlüğü",
    "symbol_target_state": "Sembol bazlı adaptif hedef durumu",
    "trades": "Kapanan işlemler (paper)",
    "trading_instincts": "Öğrenilmiş işlem içgüdüleri",
    "auto_paper_trades": "Otonom paper trade (bildirimden tetiklenen)",
    "users": "Kullanıcı hesapları",
    "velocity_candidates": "Hız avcısı aday journal'ı",
    "virtual_wallet": "Paper cüzdan bakiyeleri",
}


@router.get("/api/admin/db/tables")
async def admin_db_tables(request: Request):
    """Admin: tüm public tabloları + satır sayısı + açıklamayı listeler."""
    _require_admin(request)

    def op(conn):
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name"
        ).fetchall()
        names = [str(r["table_name"] if isinstance(r, dict) else r[0]) for r in rows]
        if not names:
            return []
        # N+1 yerine tek sorgu: her tablo için ayrı _run_db çağırmak her seferinde
        # yeni bir bağlantı/tur açıyordu. Tablolar tek UNION ALL ile sayılır.
        # Adlar information_schema'dan gelir; yine de tanımlayıcı doğrulanır.
        safe = [n for n in names if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", n)]
        parts = [f"SELECT '{n}' AS table_name, COUNT(*) AS row_count FROM \"{n}\"" for n in safe]
        counts = {
            str(r["table_name"] if isinstance(r, dict) else r[0]):
                int(r["row_count"] if isinstance(r, dict) else r[1])
            for r in conn.execute(" UNION ALL ".join(parts)).fetchall()
        }
        return [{"table": n, "rows": counts.get(n),
                 "description": _DB_TABLE_DESCRIPTIONS.get(n, "")} for n in names]

    return {"paper_only": True, "tables": await database._run_db(op)}


@router.get("/api/admin/db/table")
async def admin_db_table_rows(request: Request, table: str = "", page: int = 1, page_size: int = 50):
    """Admin: seçili tablonun verilerini sayfalı döndürür."""
    _require_admin(request)
    name = str(table or "").strip()
    if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
        raise HTTPException(status_code=422, detail="Geçersiz tablo adı")
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 500))
    offset = (page - 1) * page_size

    def op(conn):
        total = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        rows = conn.execute(f'SELECT * FROM "{name}" ORDER BY 1 DESC LIMIT %s OFFSET %s',
                            (page_size, offset)).fetchall()
        cols = [d[0] for d in (conn.execute(f'SELECT * FROM "{name}" LIMIT 0')).description]
        return {"total": int(total), "columns": cols,
                "rows": [dict(r) if isinstance(r, dict) else dict(zip(cols, r)) for r in rows]}

    try:
        data = await database._run_db(op)
        # 2026-10-15 (denetim düzeltmesi): hassas sütunlar (password_hash,
        # api_key, *_secret, phone, ip, user_agent, token…) admin'e dahi
        # düz metin gösterilmez; değer `***` ile maskelenir.
        sensitive = security.mask_sensitive_columns(data.get("columns") or [])
        data["rows"] = [security.mask_sensitive_row(r, sensitive) for r in data.get("rows") or []]
        data["masked_columns"] = sorted(sensitive)
        return {"paper_only": True, "table": name, "page": page,
                "page_size": page_size, **data}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tablo okunamadı: {exc}")


@router.get("/api/admin/db/table/export")
async def admin_db_table_export(request: Request, table: str = "", format: str = "csv"):
    """Admin: tablo verisini CSV veya SQL (INSERT) olarak indirir."""
    _require_admin(request)
    name = str(table or "").strip()
    if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
        raise HTTPException(status_code=422, detail="Geçersiz tablo adı")
    fmt = str(format or "csv").lower()
    if fmt not in {"csv", "sql"}:
        raise HTTPException(status_code=422, detail="format csv veya sql olmalı")

    def op(conn):
        # Sınırsız SELECT * büyük tablolarda (signals, decision_logs,
        # agent_trace_events) tüm veriyi belleğe çekip sunucuyu kilitliyordu.
        # LIMIT+1 çekip fazlalığı atıyoruz -> hem bellek sınırlı hem de
        # "kesildi mi?" bilgisi gerçekten doğru oluyor.
        rows = conn.execute(f'SELECT * FROM "{name}" LIMIT {_ADMIN_EXPORT_MAX_ROWS + 1}').fetchall()
        cols = [d[0] for d in (conn.execute(f'SELECT * FROM "{name}" LIMIT 0')).description]
        return {"columns": cols,
                "rows": [dict(r) if isinstance(r, dict) else dict(zip(cols, r)) for r in rows]}

    try:
        data = await database._run_db(op)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tablo okunamadı: {exc}")
    cols, rows = data["columns"], data["rows"]
    # G-01: `truncated` hiç tanımlanmıyordu -> endpoint her çağrıda NameError.
    truncated = len(rows) > _ADMIN_EXPORT_MAX_ROWS
    if truncated:
        rows = rows[:_ADMIN_EXPORT_MAX_ROWS]
    # 2026-10-15 (denetim düzeltmesi): CSV ve SQL çıktısında hassas sütunlar
    # maskelenir (JSON uçla aynı liste: security.SENSITIVE_COLUMN_RE).
    sensitive = security.mask_sensitive_columns(cols)
    if sensitive:
        rows = [security.mask_sensitive_row(r, sensitive) for r in rows]

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            clean = {}
            for k, v in r.items():
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False, default=str)
                clean[k] = v
            writer.writerow(clean)
        content = buf.getvalue()
        media = "text/csv; charset=utf-8"
        filename = f"{name}.csv"
    else:
        lines = [f"-- {name} export {datetime.now(timezone.utc).isoformat()}"]
        for r in rows:
            vals = []
            for col in cols:
                v = r.get(col)
                if v is None:
                    vals.append("NULL")
                elif isinstance(v, (dict, list)):
                    vals.append("'" + json.dumps(v, ensure_ascii=False, default=str).replace("'", "''") + "'")
                elif isinstance(v, bool):
                    vals.append("TRUE" if v else "FALSE")
                elif isinstance(v, (int, float)):
                    vals.append(str(v))
                else:
                    vals.append("'" + str(v).replace("'", "''") + "'")
            col_list = ", ".join(f'"{cc}"' for cc in cols)
            lines.append(f'INSERT INTO "{name}" ({col_list}) VALUES ({", ".join(vals)});')
        content = "\n".join(lines)
        media = "application/sql; charset=utf-8"
        filename = f"{name}.sql"

    return Response(content=content, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Content-Length": str(len(content.encode("utf-8"))),
        "X-Export-Rows": str(len(rows)),
        "X-Export-Truncated": "true" if truncated else "false",
    })


@router.get("/api/admin/users")
async def admin_list_users(request: Request):
    _require_admin(request)
    return {"ok": True, "users": await database.list_users()}


@router.post("/api/admin/users")
async def admin_create_user(payload: dict, request: Request):
    admin = _require_admin(request)
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not username or len(username) < 3 or len(username) > 32:
        raise HTTPException(status_code=422, detail="Kullanıcı adı 3-32 karakter olmalı")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", username):
        raise HTTPException(status_code=422, detail="Kullanıcı adı yalnız harf, rakam, nokta, tire ve alt çizgi içerebilir")
    # 2026-10-15 (denetim düzeltmesi): min 12 karakter + yaygın şifre reddi
    # (env-admin politikası değişmez; bu uç yalnız DB kullanıcısı oluşturur).
    policy_error = security.password_policy_error(password)
    if policy_error:
        raise HTTPException(status_code=422, detail=policy_error)
    existing = await database.get_user_by_username(username)
    if existing:
        raise HTTPException(status_code=409, detail="Bu kullanıcı adı zaten kayıtlı")
    role = str(payload.get("role") or "user").lower()
    if role not in {"admin", "user"}:
        raise HTTPException(status_code=422, detail="Rol 'admin' veya 'user' olmalı")
    user = await database.create_user(username, await asyncio.to_thread(_hash_password, password), role=role,
                                      is_active=bool(payload.get("is_active", True)))
    security.set_user_session_version((user or {}).get("username") or username.lower(), int((user or {}).get("session_version") or 0))
    await log_user_action(admin.get("username"), "admin", "user", "USER_CREATE",
                          target=(user or {}).get("username") or username.lower(),
                          details={"role": role, "is_active": bool(payload.get("is_active", True))}, request=request)
    return {"ok": True, "user": _public_user(user)}


@router.put("/api/admin/users/{user_id}")
async def admin_update_user(user_id: int, payload: dict, request: Request):
    admin = _require_admin(request)
    existing = await database.get_user_by_id(user_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")
    kwargs = {}
    if "username" in payload:
        username = str(payload.get("username") or "").strip()
        if not username or len(username) < 3 or len(username) > 32:
            raise HTTPException(status_code=422, detail="Kullanıcı adı 3-32 karakter olmalı")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", username):
            raise HTTPException(status_code=422, detail="Kullanıcı adı yalnız harf, rakam, nokta, tire ve alt çizgi içerebilir")
        dup = await database.get_user_by_username(username)
        if dup and int(dup["id"]) != int(user_id):
            raise HTTPException(status_code=409, detail="Bu kullanıcı adı zaten kayıtlı")
        kwargs["username"] = username
    if "password" in payload and str(payload.get("password") or "").strip():
        password = str(payload.get("password") or "")
        # 2026-10-15 (denetim düzeltmesi): aynı politika (min 12 + yaygın şifre reddi).
        policy_error = security.password_policy_error(password)
        if policy_error:
            raise HTTPException(status_code=422, detail=policy_error)
        kwargs["password_hash"] = await asyncio.to_thread(_hash_password, password)
    if "role" in payload:
        role = str(payload.get("role") or "user").lower()
        if role not in {"admin", "user"}:
            raise HTTPException(status_code=422, detail="Rol 'admin' veya 'user' olmalı")
        # Son admin kilitlenmesin: kendi rolünü değiştiren admin engellenir.
        if existing.get("username") == admin.get("username") and role != "admin":
            raise HTTPException(status_code=422, detail="Kendi admin rolünüzü değiştiremezsiniz")
        # DENETİM 3.3 #22 (2026-09-26): Başka bir admin'in rolü düşürülürken
        # sistemde başka admin kalmayabilir — son admin koruması kendi kendini
        # korumakla sınırlıydı. Rol değişikliği oturumları da etkilediği için
        # aşağıda oturum sürümü düşürülür; burada ek olarak "son admin" kuralı
        # TÜM admin'ler için uygulanır.
        if existing.get("role") == "admin" and role != "admin":
            admins = [u for u in await database.list_users()
                      if u.get("role") == "admin" and int(u.get("id") or 0) != int(user_id)]
            if not admins:
                raise HTTPException(status_code=422, detail="Son admin rolü düşürülemez")
        kwargs["role"] = role
    if "is_active" in payload:
        kwargs["is_active"] = bool(payload.get("is_active", True))
    user = await database.update_user(user_id, **kwargs)
    if user:
        # Rol/is_active/şifre değiştiğinde `database.update_user` `session_version`'ı
        # artırdığı için eski token'lar `sv` eşleşmediği için reddedilir. Burada
        # sürüm haritası hedef kullanıcı için YENİDEN YAZILIR; özellikle rol
        # düşürmede token'daki imzalı `role` bayat kalmasın diye eski kayıt önce
        # düşülür (denetim 3.3 #22 açık talebi).
        security.remove_user_session_version(existing.get("username") or "")
        security.set_user_session_version(user.get("username") or "", int(user.get("session_version") or 0))
    await log_user_action(admin.get("username"), "admin", "user", "USER_UPDATE",
                          target=(existing.get("username") or str(user_id)),
                          details={"changed": sorted(kwargs.keys()), "new_username": kwargs.get("username")}, request=request)
    return {"ok": True, "user": _public_user(user)}


@router.delete("/api/admin/users/{user_id}")
async def admin_delete_user(user_id: int, request: Request):
    admin = _require_admin(request)
    existing = await database.get_user_by_id(user_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")
    if existing.get("username") == admin.get("username"):
        raise HTTPException(status_code=422, detail="Kendi hesabınızı silemezsiniz")
    if existing.get("role") == "admin":
        admins = [u for u in await database.list_users() if u.get("role") == "admin"]
        if len(admins) <= 1:
            raise HTTPException(status_code=422, detail="Son admin silinemez")
    await database.delete_user(user_id)
    security.remove_user_session_version(existing.get("username") or "")
    await log_user_action(admin.get("username"), "admin", "user", "USER_DELETE",
                          target=existing.get("username") or str(user_id),
                          details={"role": existing.get("role")}, request=request)
    return {"ok": True, "deleted": user_id}


@router.get("/api/admin/audit-logs")
async def admin_list_audit_logs(request: Request, limit: int = 100, offset: int = 0,
                                actor: str | None = None, category: str | None = None,
                                action: str | None = None, q: str | None = None):
    """Admin-only olay kayıtları (kim, ne zaman, ne yaptı, IP, cihaz)."""
    _require_admin(request)
    logs = await database.list_audit_logs(limit, offset, actor=actor, category=category,
                                          action=action, q=q)
    total = await database.count_audit_logs(actor=actor, category=category, action=action, q=q)
    return {"ok": True, "logs": logs, "total": total, "limit": len(logs), "offset": offset}


@router.delete("/api/admin/audit-logs")
async def admin_delete_audit_logs(payload: dict = None, request: Request = None):
    """Eski olay kayıtlarını siler (varsayılan: 30 günden eski). before_ts epoch saniyedir."""
    admin = _require_admin(request)
    before_ts = float((payload or {}).get("before_ts") or 0)
    if not before_ts or before_ts > time.time():
        before_ts = time.time() - 30 * 86400
    deleted = await database.delete_audit_logs_before(before_ts)
    await log_user_action(admin.get("username"), "admin", "user", "AUDIT_LOG_PURGE",
                          details={"before_ts": before_ts, "deleted": deleted}, request=request)
    return {"ok": True, "deleted": deleted}
