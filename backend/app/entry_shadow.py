"""Giriş gölge kaydı (2026-12-06, zarar analizi önerileri 1-2-3).

Kanıt: `project-files/analiz/zararli-giris-analizi_2026-12-06.md`.
3.912 kapanmış otonom paper işlemde brüt beklenti ~0; 25 Kas sonrası işlemlerin
%17,5'i girişten sonra hiç yukarı gitmedi ve dönemin tüm zararını açıkladı.
Giriş hacim oranı < 0,85 olan girişler iki ayrı zaman diliminde de en kötü kovaydı.

Bu modül her otonom giriş adayı için şunları kaydeder (``entry_shadow_signals``):

Varsayılanlar (2026-12-06, Erkan kararı): hacim bandı ve 1 dk teyit ENFORCE;
gölge kayıt izlemeye devam eder.

1. **Hacim filtresi** — ``entry_volume_ratio`` ve [0,85, 2,5] bandında olup olmadığı
   (``ENTRY_VOLUME_RATIO_MIN`` / ``ENTRY_VOLUME_RATIO_MAX``; MAX=0 üst sınırı kapatır).
   ``ENTRY_VOLUME_FILTER_MODE``: ``shadow`` (vars., yalnız kayıt), ``enforce``
   (eşik altını açmaz), ``off``.
2. **1 dk teyit** — sinyalden ~60 sn sonraki fiyat sinyal fiyatının üstündeyse
   ``confirm_pass``. ``ENTRY_CONFIRM_MODE=enforce`` (vars.) iken giriş 60 sn
   ertelenir ve yalnız teyitte açılır (`auto_paper._confirm_entry_task`).
3. **Fiyat yolu** — sinyalden sonra 15 dk boyunca dakikada bir son fiyat
   (``path``), buradan MFE/MAE ve 15 dk getiri.

Hiçbir yol giriş kararını ``enforce`` dışında değiştirmez; hata olursa sessizce
geçilir (fail-open), işlem akışı etkilenmez.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

logger = logging.getLogger(__name__)

PATH_MINUTES = 15
SAMPLE_SEC = 60.0
_MAX_TRACKERS = 300

_schema_ready = False
_trackers: set[asyncio.Task] = set()


def _f(raw, default: float) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return os.getenv("ENTRY_SHADOW_ENABLED", "1").strip().lower() not in {"0", "false", "off", "no"}


def volume_filter_mode() -> str:
    # 2026-12-06 (Erkan): binlerce örnekle zarar açık → varsayılan ENFORCE.
    m = os.getenv("ENTRY_VOLUME_FILTER_MODE", "enforce").strip().lower()
    return m if m in {"off", "shadow", "enforce"} else "enforce"


def confirm_mode() -> str:
    """1 dk teyit: ``enforce`` (vars.) → sinyalden ~60 sn sonra fiyat sinyal
    fiyatının üstündeyse girer, değilse girmez; ``shadow`` → hemen girer, yalnız ölçer."""
    m = os.getenv("ENTRY_CONFIRM_MODE", "enforce").strip().lower()
    return m if m in {"off", "shadow", "enforce"} else "enforce"


def confirm_wait_sec() -> float:
    return max(5.0, _f(os.getenv("ENTRY_CONFIRM_WAIT_SEC", "60"), 60.0))


def volume_ratio_min() -> float:
    return _f(os.getenv("ENTRY_VOLUME_RATIO_MIN", "0.85"), 0.85)


def volume_ratio_max() -> float:
    """Üst sınır (2026-12-06): aşırı hacim sıçraması (>2,5×) girişleri iki veri
    setinde de en kötü kovaydı. 0 = üst sınır yok."""
    return _f(os.getenv("ENTRY_VOLUME_RATIO_MAX", "2.5"), 2.5)


def volume_pass(ratio: float | None) -> bool | None:
    """Bant kontrolü [min, max]; oran bilinmiyorsa None (fail-open: engellenmez)."""
    if ratio is None:
        return None
    r = float(ratio)
    hi = volume_ratio_max()
    return r >= volume_ratio_min() and (hi <= 0 or r <= hi)


def should_block_volume(ratio: float | None) -> bool:
    return volume_filter_mode() == "enforce" and volume_pass(ratio) is False


def summarize_path(signal_price: float, path: list[float]) -> dict:
    """Fiyat yolundan MFE/MAE/15 dk getiri ve teyitli giriş sonucu (yüzde)."""
    out: dict = {"mfe_pct": None, "mae_pct": None, "ret_end_pct": None, "confirmed_ret_end_pct": None}
    pts = [float(p) for p in path if p and float(p) > 0]
    if not signal_price or signal_price <= 0 or not pts:
        return out
    rets = [(p / signal_price - 1.0) * 100.0 for p in pts]
    out["mfe_pct"] = round(max(0.0, max(rets)), 4)
    out["mae_pct"] = round(min(0.0, min(rets)), 4)
    out["ret_end_pct"] = round(rets[-1], 4)
    # Teyitli giriş: 1. dakikadaki fiyattan girilmiş gibi, aynı ufkun sonuna.
    if len(pts) >= 2 and pts[0] > signal_price:
        out["confirmed_ret_end_pct"] = round((pts[-1] / pts[0] - 1.0) * 100.0, 4)
    return out


def _ensure_schema(conn) -> None:
    global _schema_ready
    if _schema_ready:
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS entry_shadow_signals ("
        "id BIGSERIAL PRIMARY KEY, symbol TEXT NOT NULL, source TEXT, "
        "signal_ts DOUBLE PRECISION NOT NULL, signal_price DOUBLE PRECISION NOT NULL, "
        "score DOUBLE PRECISION, volume_ratio DOUBLE PRECISION, volume_pass BOOLEAN, "
        "volume_mode TEXT, blocked BOOLEAN NOT NULL DEFAULT FALSE, decision TEXT, "
        "confirm_price DOUBLE PRECISION, confirm_pass BOOLEAN, "
        "path JSONB, mfe_pct DOUBLE PRECISION, mae_pct DOUBLE PRECISION, "
        "ret_end_pct DOUBLE PRECISION, confirmed_ret_end_pct DOUBLE PRECISION, "
        "completed_at DOUBLE PRECISION)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS entry_shadow_signals_ts_idx ON entry_shadow_signals(signal_ts DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS entry_shadow_signals_sym_ts_idx ON entry_shadow_signals(symbol, signal_ts)"
    )
    conn.commit()
    _schema_ready = True


async def _insert(row: dict) -> int | None:
    from app import database

    def op(conn):
        _ensure_schema(conn)
        cur = conn.execute(
            "INSERT INTO entry_shadow_signals(symbol, source, signal_ts, signal_price, score, volume_ratio, "
            "volume_pass, volume_mode, blocked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (
                row["symbol"],
                row.get("source"),
                row["signal_ts"],
                row["signal_price"],
                row.get("score"),
                row.get("volume_ratio"),
                row.get("volume_pass"),
                row.get("volume_mode"),
                bool(row.get("blocked")),
            ),
        )
        r = cur.fetchone()
        conn.commit()
        if r is None:
            return None
        return int(r["id"] if isinstance(r, dict) else r[0])

    return await database._run_db(op)


async def _update(row_id: int, fields: dict) -> None:
    from app import database

    cols = list(fields)
    vals = [json.dumps(fields[c]) if c == "path" else fields[c] for c in cols]
    sets = ", ".join(f"{c} = ?::jsonb" if c == "path" else f"{c} = ?" for c in cols)

    def op(conn):
        conn.execute(f"UPDATE entry_shadow_signals SET {sets} WHERE id = ?", (*vals, int(row_id)))
        conn.commit()

    await database._run_db(op)


def _live_price(symbol: str) -> float | None:
    try:
        from app.state import market

        ticker = market.get_ticker(symbol) or {}
        price = float(ticker.get("last_price") or 0.0)
        return price if price > 0 else None
    except Exception:  # noqa: BLE001 — gölge kayıt asla akışı bozmaz
        return None


async def _track(row_id: int, symbol: str, signal_price: float, started: float) -> None:
    path: list[float | None] = []
    try:
        for i in range(PATH_MINUTES):
            target = started + SAMPLE_SEC * (i + 1)
            await asyncio.sleep(max(0.0, target - time.time()))
            price = _live_price(symbol)
            path.append(price)
            if i == 0:
                await _update(
                    row_id,
                    {
                        "confirm_price": price,
                        "confirm_pass": (price > signal_price) if price else None,
                    },
                )
        summary = summarize_path(signal_price, [p for p in path if p])
        await _update(row_id, {"path": path, **summary, "completed_at": time.time()})
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("entry_shadow %s: yol izleme hatası", symbol, exc_info=True)


async def record(
    symbol: str,
    signal_price: float,
    *,
    source: str | None,
    score: float | None,
    volume_ratio: float | None,
    blocked: bool,
) -> None:
    """Adayı kaydeder ve 15 dk fiyat yolu izlemesini arka planda başlatır."""
    if not enabled() or not signal_price or signal_price <= 0:
        return
    if len(_trackers) >= _MAX_TRACKERS:
        logger.debug("entry_shadow: izleyici tavanı dolu, %s atlandı", symbol)
        return
    now = time.time()
    try:
        row_id = await _insert(
            {
                "symbol": symbol,
                "source": source,
                "signal_ts": now,
                "signal_price": float(signal_price),
                "score": score,
                "volume_ratio": volume_ratio,
                "volume_pass": volume_pass(volume_ratio),
                "volume_mode": volume_filter_mode(),
                "blocked": blocked,
            }
        )
    except Exception:  # noqa: BLE001
        logger.debug("entry_shadow %s: kayıt eklenemedi", symbol, exc_info=True)
        return
    if row_id is None:
        return
    task = asyncio.create_task(_track(row_id, symbol, float(signal_price), now))
    _trackers.add(task)
    task.add_done_callback(_trackers.discard)


def decision_label(result) -> str | None:
    """`try_open` sonucunu kısa karar etiketine çevirir."""
    if not isinstance(result, dict):
        return None
    status = result.get("status")
    if status == "blocked":
        return f"blocked:{result.get('reason')}"
    return str(status) if status else None


async def set_decision(symbol: str, signal_price: float, decision: str | None) -> None:
    """Giriş sonucunu (opened / pending_maker / blocked:...) son satıra yazar."""
    if not enabled() or not decision:
        return
    from app import database

    def op(conn):
        _ensure_schema(conn)
        conn.execute(
            "UPDATE entry_shadow_signals SET decision = ? WHERE id = ("
            "SELECT id FROM entry_shadow_signals WHERE symbol = ? AND signal_price = ? "
            "ORDER BY signal_ts DESC LIMIT 1)",
            (str(decision)[:80], symbol, float(signal_price)),
        )
        conn.commit()

    try:
        await database._run_db(op)
    except Exception:  # noqa: BLE001
        logger.debug("entry_shadow %s: karar yazılamadı", symbol, exc_info=True)


async def summary(days: float = 14.0) -> dict:
    """Gölge kovaları: hacim bandı (düşük/bant içi/yüksek/bilinmiyor) × 1 dk teyit;
    15 dk fiyat yolu, "anında ölen" oranı ve eşleşen gerçek işlem PnL'i + son kayıtlar.

    Gerçek işlem, aynı sembolde sinyalden sonraki 5 dk içinde açılan kapanmış
    otonom paper işlemle eşlenir.
    """
    from app import database

    since = time.time() - float(days) * 86400.0
    lo, hi = volume_ratio_min(), volume_ratio_max()
    band_sql = (
        "CASE WHEN s.volume_ratio IS NULL THEN 'unknown' "
        "WHEN s.volume_ratio < ? THEN 'low' "
        "WHEN ? > 0 AND s.volume_ratio > ? THEN 'high' ELSE 'in' END"
    )
    trade_join = """
            LEFT JOIN LATERAL (
                SELECT id, pnl, pnl_pct, exit_reason FROM auto_paper_trades a
                WHERE a.symbol = s.symbol AND a.entry_time >= s.signal_ts - 5
                  AND a.entry_time <= s.signal_ts + 300 AND a.status = 'closed'
                ORDER BY a.entry_time LIMIT 1
            ) t ON TRUE"""

    def op(conn):
        _ensure_schema(conn)
        buckets = conn.execute(
            f"""
            SELECT {band_sql} AS band, s.confirm_pass AS confirm_pass,
                   COUNT(*) AS n,
                   COUNT(s.completed_at) AS n_done,
                   AVG(s.ret_end_pct) AS avg_ret_end_pct,
                   AVG(s.confirmed_ret_end_pct) AS avg_confirmed_ret_end_pct,
                   AVG(s.mfe_pct) AS avg_mfe_pct,
                   AVG(s.mae_pct) AS avg_mae_pct,
                   AVG(CASE WHEN s.mfe_pct < 0.15 THEN 1.0 ELSE 0.0 END)
                       FILTER (WHERE s.completed_at IS NOT NULL)::float AS dead_rate,
                   COUNT(t.id) AS n_trades,
                   AVG(CASE WHEN t.pnl > 0 THEN 1.0 ELSE 0.0 END) FILTER (WHERE t.id IS NOT NULL)::float AS trade_win_rate,
                   SUM(t.pnl) AS trade_pnl_try,
                   AVG(t.pnl_pct) AS trade_avg_pnl_pct
            FROM entry_shadow_signals s {trade_join}
            WHERE s.signal_ts >= ?
            GROUP BY 1, 2
            ORDER BY 1, 2 NULLS LAST
            """,
            (lo, hi, hi, since),
        ).fetchall()
        recent = conn.execute(
            f"""
            SELECT s.id AS id, s.symbol AS symbol, s.source AS source, s.signal_ts AS signal_ts,
                   s.score AS score, s.volume_ratio AS volume_ratio, {band_sql} AS band,
                   s.confirm_pass AS confirm_pass, s.decision AS decision, s.blocked AS blocked,
                   s.mfe_pct AS mfe_pct, s.mae_pct AS mae_pct, s.ret_end_pct AS ret_end_pct,
                   s.confirmed_ret_end_pct AS confirmed_ret_end_pct,
                   t.pnl AS trade_pnl_try, t.pnl_pct AS trade_pnl_pct, t.exit_reason AS exit_reason
            FROM entry_shadow_signals s {trade_join}
            WHERE s.signal_ts >= ?
            ORDER BY s.signal_ts DESC
            LIMIT 60
            """,
            (lo, hi, hi, since),
        ).fetchall()
        return [dict(r) for r in buckets], [dict(r) for r in recent]

    buckets, recent = await database._run_db(op)
    return {
        "paper_only": True,
        "enabled": enabled(),
        "days": days,
        "volume_mode": volume_filter_mode(),
        "confirm_mode": confirm_mode(),
        "volume_ratio_min": lo,
        "volume_ratio_max": hi,
        "buckets": buckets,
        "recent": recent,
    }
