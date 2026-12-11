"""Rozet sinyallerinin 30 dk sonuç takibi (masaüstü `signal_watches` karşılığı, 2026-12-11 V3.3).

Her yeni rozet geçişi için bir kayıt açılır: giriş = sinyal anındaki fiyat, hedef = 1 sa hedef
yüzdesi (h60 yukarı). Sonuç:
  SUCCESS : 30 dk içinde fiyat hedefe ulaştı
  PARTIAL : 30 dk sonunda hedef yok ama fiyat girişin üstünde
  FAILED  : 30 dk sonunda fiyat girişte ya da altında
Süresi dolan kayıt canlı fiyat yokken kapatılmaz; fiyat gelince değerlendirilir. Paper işlemin
kendi çıkışından (stop / iz süren stop / kâr al) bağımsızdır; yalnız ölçümdür.
Fiyat dakikada bir örneklenir (masaüstü anlık akış kullanır), kısa süreli iğneler kaçabilir.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

WATCH_SEC = 1800.0
_schema_ready = False


def _ensure_schema(conn) -> None:
    global _schema_ready
    if _schema_ready:
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS snapshot_rise_watches ("
        "id BIGSERIAL PRIMARY KEY, symbol TEXT NOT NULL, badge TEXT NOT NULL, system_tag TEXT NOT NULL, "
        "started_at DOUBLE PRECISION NOT NULL, entry_price DOUBLE PRECISION NOT NULL, "
        "target_pct DOUBLE PRECISION NOT NULL, score DOUBLE PRECISION, h60_prob DOUBLE PRECISION, "
        "status TEXT NOT NULL DEFAULT 'WATCHING', finished_at DOUBLE PRECISION, "
        "final_price DOUBLE PRECISION, final_pct DOUBLE PRECISION, "
        "peak_price DOUBLE PRECISION, peak_pct DOUBLE PRECISION)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS snapshot_rise_watches_status_idx ON snapshot_rise_watches(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS snapshot_rise_watches_ts_idx ON snapshot_rise_watches(started_at DESC)")
    conn.commit()
    _schema_ready = True


def resolve(watch: dict, price: float | None, now: float) -> dict | None:
    """Tek kayıt için güncelleme alanları (değişiklik yoksa None). Saf fonksiyon."""
    entry = float(watch["entry_price"])
    if not price or price <= 0 or entry <= 0:
        return None  # canlı fiyat yokken asla +%0,00 ile kapatma
    pct = (price - entry) / entry * 100.0
    out: dict = {}
    if price > float(watch.get("peak_price") or 0.0):
        out.update(peak_price=price, peak_pct=pct)
    target = float(watch["target_pct"])
    hit = target > 0 and pct >= target
    expired = now - float(watch["started_at"]) >= WATCH_SEC
    if hit or expired:
        out.update(status="SUCCESS" if hit else "PARTIAL" if pct > 0 else "FAILED",
                   finished_at=now, final_price=price, final_pct=pct)
    return out or None


async def start(row: dict, system_tag: str, now: float | None = None) -> None:
    from app import database

    now = time.time() if now is None else now
    args = (row["symbol"], row["badge"], system_tag, now, float(row["price"]), float(row.get("h60_up") or 0.0),
            float(row.get("score") or 0.0), float(row.get("h60_prob") or 0.0), float(row["price"]))

    def op(conn):
        _ensure_schema(conn)
        conn.execute(
            "INSERT INTO snapshot_rise_watches (symbol, badge, system_tag, started_at, entry_price, target_pct, "
            "score, h60_prob, peak_price, peak_pct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)", args)
        conn.commit()

    await database._run_db(op)


def _live_price(symbol: str) -> float | None:
    try:
        from app.state import market

        price = float((market.get_ticker(symbol) or {}).get("last_price") or 0.0)
        return price if price > 0 else None
    except Exception:  # noqa: BLE001
        return None


async def evaluate_open(scan_prices: dict[str, float] | None = None, now: float | None = None) -> int:
    """Açık kayıtları canlı fiyatla (yoksa son tarama fiyatıyla) değerlendirir. Dönüş: sonuçlanan sayısı."""
    from app import database

    now = time.time() if now is None else now

    def load(conn):
        _ensure_schema(conn)
        return [dict(r) for r in conn.execute(
            "SELECT * FROM snapshot_rise_watches WHERE status = 'WATCHING' ORDER BY id LIMIT 500").fetchall()]

    updates = []
    for w in await database._run_db(load):
        price = _live_price(w["symbol"]) or (scan_prices or {}).get(w["symbol"])
        fields = resolve(w, price, now)
        if fields:
            updates.append((int(w["id"]), fields))
    if not updates:
        return 0

    def save(conn):
        for row_id, fields in updates:
            cols = list(fields)
            conn.execute(f"UPDATE snapshot_rise_watches SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                         (*[fields[c] for c in cols], row_id))
        conn.commit()

    await database._run_db(save)
    return sum(1 for _, f in updates if "status" in f)


def summarize(rows: list[dict], labels: dict[str, str]) -> dict:
    """Rozet bazlı sonuç tablosu (saf)."""
    by: dict[str, dict] = {}
    watching = 0
    for r in rows:
        if r.get("status") == "WATCHING":
            watching += 1
            continue
        b = by.setdefault(r["badge"], {"badge": r["badge"], "label": labels.get(r["badge"], r["badge"]),
                                       "total": 0, "success": 0, "partial": 0, "failed": 0,
                                       "_gain": [], "_loss": []})
        pct = float(r.get("final_pct") or 0.0)
        b["total"] += 1
        b[{"SUCCESS": "success", "PARTIAL": "partial"}.get(r.get("status"), "failed")] += 1
        (b["_gain"] if pct > 0 else b["_loss"]).append(pct)
    out = []
    for b in by.values():
        gain, loss = b.pop("_gain"), b.pop("_loss")
        b["success_rate"] = b["success"] / b["total"] * 100.0
        b["in_profit_rate"] = (b["success"] + b["partial"]) / b["total"] * 100.0
        b["avg_gain_pct"] = sum(gain) / len(gain) if gain else None
        b["avg_loss_pct"] = sum(loss) / len(loss) if loss else None
        out.append(b)
    return {"watch_minutes": int(WATCH_SEC // 60), "watching": watching,
            "by_badge": sorted(out, key=lambda b: -b["total"])}


async def summary(system_tag: str, labels: dict[str, str], since: float | None = None,
                  until: float | None = None) -> dict:
    from app import database

    def op(conn):
        _ensure_schema(conn)
        clauses, args = ["system_tag = ?"], [system_tag]
        if since:
            clauses.append("started_at >= ?")
            args.append(since)
        if until is not None:
            clauses.append("started_at < ?")
            args.append(until)
        sql = f"SELECT * FROM snapshot_rise_watches WHERE {' AND '.join(clauses)} ORDER BY started_at DESC LIMIT 2000"
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    return summarize(await database._run_db(op), labels)
