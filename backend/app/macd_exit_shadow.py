"""M1 MACD çıkış gölge kaydı (2026-12-06, Erkan onayı).

Kanıt: `project-files/analiz/m1-macd-cikis-simulasyonu_2026-12-06.md`.
1445 kapanmış otonom paper işlemde M1 MACD(12/26/9) histogramı pozitiften
negatife döndüğünde çıkmak tek başına ~0 etki verdi (kaybedeni de kazananı da
erken keser). Ayın iki yarısında da artıda kalan tek kurgu: fiyat girişten
+%1–1,5 tepe yaptıktan SONRA ilk "kırmızıya dönüş"te çıkmak (kısmi satış
sonrası kalan yarı / koşucu).

Bu modül işlemi KAPATMAZ. Açık işlemde tepe ``MACD_EXIT_ARM_PCT`` (vars. 1,5)
eşiğine ulaştıktan sonra kapanmış ilk M1 mumunda histogram >0 → ≤0 dönerse,
o anki fiyatı ve tahmini net getiriyi ``macd_exit_shadow`` tablosuna bir kez
yazar. Özet, gerçek çıkışla (auto_paper_trades.pnl_pct) karşılaştırır.

``MACD_EXIT_SHADOW_MODE``: ``shadow`` (vars.) | ``off``. Hata olursa sessizce
geçilir (fail-open), işlem yönetimi etkilenmez.
"""

from __future__ import annotations

import logging
import os
import time

logger = logging.getLogger(__name__)

# Tahmini net getiri için çıkış maliyeti: taker %0,1125 + %0,05 kayma.
EXIT_COST_FRAC = 0.001125 + 0.0005
_MIN_CLOSES = 40

_schema_ready = False
_armed: set[int] = set()
_done: set[int] = set()
_last_candle: dict[int, int] = {}


def _f(raw, default: float) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def mode() -> str:
    m = os.getenv("MACD_EXIT_SHADOW_MODE", "shadow").strip().lower()
    return m if m in {"off", "shadow"} else "shadow"


def arm_pct() -> float:
    return max(0.0, _f(os.getenv("MACD_EXIT_ARM_PCT", "1.5"), 1.5))


def _ema(values: list[float], n: int) -> list[float]:
    k = 2.0 / (n + 1)
    out: list[float] = []
    prev = values[0]
    for i, v in enumerate(values):
        prev = v if i == 0 else v * k + prev * (1 - k)
        out.append(prev)
    return out


def macd_hist(closes: list[float]) -> list[float]:
    """MACD(12,26,9) histogramı (macd − sinyal)."""
    if not closes:
        return []
    e12, e26 = _ema(closes, 12), _ema(closes, 26)
    macd = [a - b for a, b in zip(e12, e26)]
    sig = _ema(macd, 9)
    return [m - s for m, s in zip(macd, sig)]


def turned_red(closes: list[float]) -> bool:
    """Son kapanmış mumda histogram pozitiften sıfır/negatife döndü mü?"""
    if len(closes) < _MIN_CLOSES:
        return False
    h = macd_hist([float(c) for c in closes])
    return h[-2] > 0 and h[-1] <= 0


def est_net_pct(entry_price: float, price: float, entry_commission_frac: float | None) -> float:
    ec = entry_commission_frac if entry_commission_frac is not None else 0.001125
    return ((price * (1 - 0.0005)) / entry_price - 1.0) * 100.0 - (ec + 0.001125) * 100.0


def _ensure_schema(conn) -> None:
    global _schema_ready
    if _schema_ready:
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS macd_exit_shadow ("
        "trade_id BIGINT PRIMARY KEY, symbol TEXT NOT NULL, signal_ts DOUBLE PRECISION NOT NULL, "
        "candle_open_ms BIGINT, price DOUBLE PRECISION NOT NULL, entry_price DOUBLE PRECISION NOT NULL, "
        "peak_price DOUBLE PRECISION, arm_pct DOUBLE PRECISION, partial_sold BOOLEAN, "
        "est_net_pct DOUBLE PRECISION)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS macd_exit_shadow_ts_idx ON macd_exit_shadow(signal_ts DESC)")
    conn.commit()
    _schema_ready = True


async def _insert(row: dict) -> None:
    from app import database

    def op(conn):
        _ensure_schema(conn)
        conn.execute(
            "INSERT INTO macd_exit_shadow(trade_id, symbol, signal_ts, candle_open_ms, price, entry_price, "
            "peak_price, arm_pct, partial_sold, est_net_pct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (trade_id) DO NOTHING",
            (
                row["trade_id"],
                row["symbol"],
                row["signal_ts"],
                row.get("candle_open_ms"),
                row["price"],
                row["entry_price"],
                row.get("peak_price"),
                row.get("arm_pct"),
                row.get("partial_sold"),
                row.get("est_net_pct"),
            ),
        )
        conn.commit()

    await database._run_db(op)


async def observe(
    trade: dict,
    symbol: str,
    current_price: float,
    peak_price: float | None,
    *,
    partial_sold: bool = False,
    now: float | None = None,
) -> bool:
    """Açık işlem için gölge MACD çıkışını değerlendirir; kayıt yazıldıysa True."""
    if mode() == "off":
        return False
    try:
        trade_id = int(trade["id"])
        if trade_id in _done:
            return False
        entry = float(trade.get("entry_price") or 0.0)
        if entry <= 0:
            return False
        peak = max(float(peak_price or 0.0), float(trade.get("peak_price") or 0.0), float(current_price or 0.0))
        thr = arm_pct()
        if trade_id not in _armed:
            if peak < entry * (1 + thr / 100.0):
                return False
            _armed.add(trade_id)
        from app.state import market

        kline = market.get_ut_kline(symbol, "1m") or {}
        ts = kline.get("timestamps") or []
        closes = kline.get("closes") or []
        if not ts or len(ts) != len(closes):
            return False
        last_open = int(ts[-1])
        if _last_candle.get(trade_id) == last_open:
            return False
        first_check = trade_id not in _last_candle
        _last_candle[trade_id] = last_open
        # Silahlanmadan önce kapanmış muma bakma: ilk görülen mum yalnız referans.
        if first_check or not turned_red(closes):
            return False
        _done.add(trade_id)
        price = float(current_price or closes[-1])
        await _insert(
            {
                "trade_id": trade_id,
                "symbol": symbol,
                "signal_ts": float(now or time.time()),
                "candle_open_ms": last_open,
                "price": price,
                "entry_price": entry,
                "peak_price": peak,
                "arm_pct": thr,
                "partial_sold": bool(partial_sold),
                "est_net_pct": round(est_net_pct(entry, price, trade.get("entry_commission_pct")), 4),
            }
        )
        return True
    except Exception:  # noqa: BLE001 — gölge kayıt asla yönetimi bozmaz
        logger.debug("macd_exit_shadow %s: değerlendirme hatası", symbol, exc_info=True)
        return False


def forget(trade_id: int) -> None:
    _armed.discard(trade_id)
    _done.discard(trade_id)
    _last_candle.pop(trade_id, None)


async def summary(days: float = 14.0) -> dict:
    """Gölge MACD çıkışı vs gerçek çıkış (kapanmış işlemler)."""
    from app import database

    since = time.time() - float(days) * 86400.0

    def op(conn):
        _ensure_schema(conn)
        agg = conn.execute(
            """
            SELECT COUNT(*) AS n,
                   AVG(s.est_net_pct) AS avg_shadow_net_pct,
                   AVG(t.pnl_pct) AS avg_actual_pnl_pct,
                   AVG(s.est_net_pct - t.pnl_pct) AS avg_diff_pp,
                   SUM((s.est_net_pct - t.pnl_pct) * t.order_value_try / 100.0) AS diff_try,
                   AVG(CASE WHEN s.est_net_pct > t.pnl_pct THEN 1.0 ELSE 0.0 END)::float AS better_rate
            FROM macd_exit_shadow s JOIN auto_paper_trades t ON t.id = s.trade_id
            WHERE t.status = 'closed' AND s.signal_ts >= ? AND s.signal_ts < t.exit_time
            """,
            (since,),
        ).fetchone()
        recent = conn.execute(
            """
            SELECT s.trade_id AS trade_id, s.symbol AS symbol, s.signal_ts AS signal_ts,
                   s.est_net_pct AS shadow_net_pct, s.partial_sold AS partial_sold,
                   t.pnl_pct AS actual_pnl_pct, t.exit_reason AS exit_reason, t.status AS status
            FROM macd_exit_shadow s LEFT JOIN auto_paper_trades t ON t.id = s.trade_id
            WHERE s.signal_ts >= ?
            ORDER BY s.signal_ts DESC LIMIT 60
            """,
            (since,),
        ).fetchall()
        return (dict(agg) if agg else {}), [dict(r) for r in recent]

    agg, recent = await database._run_db(op)
    return {"paper_only": True, "mode": mode(), "arm_pct": arm_pct(), "days": days, "summary": agg, "recent": recent}
