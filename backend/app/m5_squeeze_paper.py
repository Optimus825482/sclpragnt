"""M5 Bollinger Squeeze + Stoch RSI Reset Otonom Paper Motoru.

Backtestle doğrulanan `V3_SQUEEZE_STOCH_CROSS × E2_STRUCTURAL_TRAIL` kuralını
(5m kapanışlarda yükseliş trendi + günlük VWAP üstü + Bollinger daralması +
MACD > 0 + Stoch RSI <= 25 dibinden K > D yukarı kesişimi) izole bir paper
defteri (`m5_squeeze_paper`) üzerinde otonom olarak çalıştırır.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import date, datetime, time as day_time, timedelta, timezone

from app import database
from app.binance_tr_public import klines as fetch_klines, trading_symbols

logger = logging.getLogger("scalper.m5_squeeze")

ISTANBUL = timezone(timedelta(hours=3))
STARTING_CASH = 10_000.0
NOTIONAL = 1_000.0
MAX_OPEN_POSITIONS = 5
COOLDOWN_SEC = 30 * 60
MAX_HOLD_SEC = 8 * 3600


def _tp_pct() -> float:
    """5dk scalp için gerçekçi hedef (%); eski +%12 ulaşılamazdı. Env: M5_SQUEEZE_TP_PCT."""
    try:
        v = float(os.getenv("M5_SQUEEZE_TP_PCT", "4.0") or 4.0)
    except ValueError:
        v = 4.0
    return v if v > 0 else 4.0
UNIVERSE_SIZE = 40
SCAN_POLL_SEC = 30

# Binance TR Bronz + BNB indirimi varsayılan maliyetleri
FEE_TAKER = 0.0015
SLIP_BUY = 0.0003
SLIP_SELL = 0.0008

DEFAULT_UNIVERSE = [
    "BTCTRY",
    "ETHTRY",
    "SOLTRY",
    "XRPTRY",
    "AVAXTRY",
    "DOGETRY",
    "ADATRY",
    "LINKTRY",
    "SUITRY",
    "PEPETRY",
    "ARBITRY",
    "OPTRY",
    "NEARTRY",
    "APTTRY",
    "SOPHTRY",
    "ARKTRY",
    "BMTTRY",
    "PHATRY",
    "AMPTRY",
    "REZTRY",
    "NILTRY",
    "NOMTRY",
    "SAGATRY",
    "RADTRY",
    "ERATRY",
    "ACETRY",
    "TRUMPTRY",
    "INITTRY",
]

_scan_state: dict = {
    "scanned_at": None,
    "scanned_count": 0,
    "signals": [],
    "watch": [],
    "squeezes": [],
}


def is_enabled() -> bool:
    raw = os.getenv("M5_SQUEEZE_PAPER_ENABLED", "true")
    return str(raw).strip().lower() not in {"0", "false", "no", "off", ""}


def ensure_schema(conn=None) -> None:
    """`m5_squeeze_paper` tablosunu idempotent olarak oluşturur."""
    own = conn is None
    if own:
        conn = database._get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS m5_squeeze_paper (
                symbol TEXT NOT NULL,
                signal_bar_ts BIGINT NOT NULL,
                bb_width_pct DOUBLE PRECISION,
                max_bb_width_pct DOUBLE PRECISION,
                stoch_k DOUBLE PRECISION,
                stoch_d DOUBLE PRECISION,
                macd_line DOUBLE PRECISION,
                vwap_dist_pct DOUBLE PRECISION,
                status TEXT NOT NULL,
                block_reason TEXT,
                opened_at DOUBLE PRECISION,
                entry_price DOUBLE PRECISION,
                notional_try DOUBLE PRECISION,
                initial_stop_price DOUBLE PRECISION,
                tp_price DOUBLE PRECISION,
                peak_price DOUBLE PRECISION,
                peak_net_pct DOUBLE PRECISION,
                trailing_stop_price DOUBLE PRECISION,
                be_armed INTEGER DEFAULT 0,
                mark_price DOUBLE PRECISION,
                mark_net_pct DOUBLE PRECISION,
                marked_at DOUBLE PRECISION,
                closed_at DOUBLE PRECISION,
                exit_price DOUBLE PRECISION,
                exit_reason TEXT,
                net_pnl_pct DOUBLE PRECISION,
                net_pnl_try DOUBLE PRECISION,
                portfolio_synced INTEGER DEFAULT 0,
                PRIMARY KEY (symbol, signal_bar_ts)
            )
            """
        )
        if conn.__class__.__module__.startswith("sqlite3"):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(m5_squeeze_paper)").fetchall()}
            if "portfolio_synced" not in cols:
                conn.execute("ALTER TABLE m5_squeeze_paper ADD COLUMN portfolio_synced INTEGER DEFAULT 0")
        else:
            conn.execute("ALTER TABLE m5_squeeze_paper ADD COLUMN IF NOT EXISTS portfolio_synced INTEGER DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS m5_sq_status_ts_idx ON m5_squeeze_paper (status, signal_bar_ts DESC)")
        conn.commit()
    finally:
        if own:
            conn.close()


def _parse_5m_klines(raw: list) -> list[dict]:
    """Binance public kline dizisini standart 5m sözlük listesine çevirir (açık son mumu hariç tutar)."""
    now_ms = int(time.time() * 1000)
    out = []
    for k in raw or []:
        if not isinstance(k, (list, tuple)) or len(k) < 8:
            continue
        close_ms = int(k[6])
        if close_ms > now_ms:
            continue
        out.append(
            {
                "t": int(k[0]) // 1000,
                "o": float(k[1]),
                "h": float(k[2]),
                "l": float(k[3]),
                "c": float(k[4]),
                "qv": float(k[7] or 0.0),
            }
        )
    return out


def _sma_series(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    running = sum(values[:period])
    out[period - 1] = running / period
    for i in range(period, len(values)):
        running += values[i] - values[i - period]
        out[i] = running / period
    return out


def _ema_series(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    out[period - 1] = ema
    for i in range(period, len(values)):
        ema = values[i] * alpha + ema * (1.0 - alpha)
        out[i] = ema
    return out


def _wilder_rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        g = diff if diff > 0 else 0.0
        l = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _stoch_rsi_series(
    closes: list[float],
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_period: int = 3,
    d_period: int = 3,
) -> tuple[list[float | None], list[float | None]]:
    n = len(closes)
    rsi = _wilder_rsi_series(closes, rsi_period)
    raw_stoch: list[float | None] = [None] * n
    for i in range(n):
        if rsi[i] is None or i < rsi_period + stoch_period - 1:
            continue
        window = [rsi[j] for j in range(i - stoch_period + 1, i + 1) if rsi[j] is not None]
        if len(window) < stoch_period:
            continue
        lo = min(window)
        hi = max(window)
        raw_stoch[i] = 50.0 if hi == lo else ((rsi[i] - lo) / (hi - lo)) * 100.0

    k_line: list[float | None] = [None] * n
    for i in range(k_period - 1, n):
        win = [raw_stoch[j] for j in range(i - k_period + 1, i + 1)]
        if all(v is not None for v in win):
            k_line[i] = sum(win) / k_period  # type: ignore[arg-type]

    d_line: list[float | None] = [None] * n
    for i in range(d_period - 1, n):
        win = [k_line[j] for j in range(i - d_period + 1, i + 1)]
        if all(v is not None for v in win):
            d_line[i] = sum(win) / d_period  # type: ignore[arg-type]
    return k_line, d_line


def evaluate_m5_squeeze(bars: list[dict]) -> dict | None:
    """Son kapanmış 5m bar için M5 BB Squeeze + Stoch RSI Reset durumunu değerlendirir."""
    n = len(bars)
    if n < 110:
        return None
    i = n - 1
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    qv = [b["qv"] for b in bars]
    t = [b["t"] for b in bars]

    sma7 = _sma_series(c, 7)
    sma20 = _sma_series(c, 20)
    sma99 = _sma_series(c, 99)
    if sma7[i] is None or sma20[i] is None or sma99[i] is None:
        return None

    # Bollinger (20, 2)
    bb_upper: list[float | None] = [None] * n
    bb_lower: list[float | None] = [None] * n
    bb_width: list[float | None] = [None] * n
    for idx in range(19, n):
        mid = sma20[idx]
        if not mid or mid <= 0:
            continue
        win = c[idx - 19 : idx + 1]
        sd = math.sqrt(sum((x - mid) ** 2 for x in win) / 20.0)
        up = mid + 2.0 * sd
        lo = mid - 2.0 * sd
        bb_upper[idx] = up
        bb_lower[idx] = lo
        bb_width[idx] = (up - lo) / mid

    # Günlük UTC VWAP
    cur_day = -1
    cum_pv = 0.0
    cum_v = 0.0
    vwap_last = c[i]
    for idx in range(n):
        day = t[idx] // 86400
        if day != cur_day:
            cur_day = day
            cum_pv = 0.0
            cum_v = 0.0
        typical = (h[idx] + l[idx] + c[idx]) / 3.0
        vol = qv[idx] / c[idx] if c[idx] > 0 else 0.0
        cum_pv += typical * vol
        cum_v += vol
        if idx == i:
            vwap_last = (cum_pv / cum_v) if cum_v > 0 else c[i]

    price = c[i]
    if not (price > sma20[i] > sma99[i] and sma7[i] >= sma20[i] and price > vwap_last):  # type: ignore[operator]
        return None

    bbw = bb_width[i]
    if bbw is None:
        return None
    win_bbw = [bb_width[j] for j in range(max(0, i - 35), i + 1) if bb_width[j] is not None]
    if len(win_bbw) < 20:
        return None
    max_bbw = max(win_bbw)
    if not (max_bbw >= 0.025 and bbw <= 0.65 * max_bbw and bbw <= 0.045):
        return None

    # MACD (12, 26, 9)
    ema12 = _ema_series(c, 12)
    ema26 = _ema_series(c, 26)
    macd_raw = []
    macd_idx = []
    macd_line = None
    macd_hist = None
    for idx in range(n):
        if ema12[idx] is not None and ema26[idx] is not None:
            macd_raw.append(ema12[idx] - ema26[idx])  # type: ignore[operator]
            macd_idx.append(idx)
    sig_vals = _ema_series(macd_raw, 9)
    if macd_idx and macd_idx[-1] == i:
        macd_line = macd_raw[-1]
        if sig_vals[-1] is not None:
            macd_hist = macd_line - sig_vals[-1]

    sk_list, sd_list = _stoch_rsi_series(c, 14, 14, 3, 3)
    sk = sk_list[i]
    sd = sd_list[i]
    sk_prev = sk_list[i - 1]
    sd_prev = sd_list[i - 1]

    stage = "SQUEEZE"
    if macd_line is not None and macd_line > 0 and sk is not None and sd is not None:
        recent_sk = [sk_list[j] for j in range(max(0, i - 3), i + 1) if sk_list[j] is not None]
        if (
            recent_sk
            and min(recent_sk) <= 25.0
            and sk_prev is not None
            and sd_prev is not None
            and sk > sd
            and sk_prev <= sd_prev
        ):
            stage = "SIGNAL"
        elif sk <= 25.0:
            stage = "WATCH"

    return {
        "stage": stage,
        "signal_bar_ts": int(t[i]),
        "price": float(price),
        "sma7": float(sma7[i]),  # type: ignore[arg-type]
        "sma20": float(sma20[i]),  # type: ignore[arg-type]
        "sma99": float(sma99[i]),  # type: ignore[arg-type]
        "bb_upper": float(bb_upper[i] or price),
        "bb_lower": float(bb_lower[i] or price * 0.985),
        "bb_width_pct": round(float(bbw) * 100.0, 2),
        "max_bb_width_pct": round(float(max_bbw) * 100.0, 2),
        "vwap": float(vwap_last),
        "vwap_dist_pct": round(((price - vwap_last) / vwap_last) * 100.0, 2) if vwap_last > 0 else 0.0,
        "macd_line": round(float(macd_line), 6) if macd_line is not None else None,
        "macd_hist": round(float(macd_hist), 6) if macd_hist is not None else None,
        "stoch_k": round(float(sk), 2) if sk is not None else None,
        "stoch_d": round(float(sd), 2) if sd is not None else None,
    }


def _net_pct(entry_price: float, exit_price: float) -> float:
    if entry_price <= 0 or exit_price <= 0:
        return 0.0
    gross = (exit_price - entry_price) / entry_price
    return (gross - (2.0 * FEE_TAKER + SLIP_SELL)) * 100.0


def _compute_entry_plan(ev: dict) -> tuple[float, float, float]:
    """Giriş fiyatı (slippage dahil), yapısal başlangıç stopu ve TP fiyatını hesaplar."""
    entry_price = float(ev["price"]) * (1.0 + SLIP_BUY)
    struct_sl = min(float(ev["bb_lower"]), float(ev["sma20"]) * 0.992)
    sl_pct = max(0.012, min(0.025, (entry_price - struct_sl) / entry_price))
    initial_stop = entry_price * (1.0 - sl_pct)
    tp_price = entry_price * (1.0 + _tp_pct() / 100.0)
    return entry_price, initial_stop, tp_price


def _check_signal_eligibility(conn, symbol: str, ev: dict, now: float) -> str:
    """Sinyalin idempotent ve M5 Squeeze kurallarına uygun olup olmadığını kontrol eder.

    Engel varsa `blocked` satırını yazar ve `blocked:<sebep>` döner;
    zaten işlendiyse `duplicate` döner; açılışa uygunsa `eligible` döner.
    """
    bar_ts = int(ev["signal_bar_ts"])
    exists = conn.execute(
        "SELECT 1 FROM m5_squeeze_paper WHERE symbol = ? AND signal_bar_ts = ?",
        (symbol, bar_ts),
    ).fetchone()
    if exists:
        return "duplicate"

    open_rows = conn.execute("SELECT symbol FROM m5_squeeze_paper WHERE status = 'open'").fetchall()
    open_syms = {r[0] for r in open_rows}
    block_reason = None
    if symbol in open_syms:
        block_reason = "already_open"
    elif len(open_syms) >= MAX_OPEN_POSITIONS:
        block_reason = "max_open_positions"
    else:
        last_row = conn.execute(
            "SELECT MAX(opened_at) FROM m5_squeeze_paper WHERE symbol = ? AND opened_at IS NOT NULL",
            (symbol,),
        ).fetchone()
        last_opened = float(last_row[0]) if last_row and last_row[0] is not None else None
        if last_opened is not None and (now - last_opened) < COOLDOWN_SEC:
            block_reason = "cooldown"

    if block_reason:
        conn.execute(
            """INSERT INTO m5_squeeze_paper (
                symbol, signal_bar_ts, bb_width_pct, max_bb_width_pct, stoch_k, stoch_d,
                macd_line, vwap_dist_pct, status, block_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'blocked', ?)""",
            (
                symbol,
                bar_ts,
                ev["bb_width_pct"],
                ev["max_bb_width_pct"],
                ev["stoch_k"],
                ev["stoch_d"],
                ev["macd_line"],
                ev["vwap_dist_pct"],
                block_reason,
            ),
        )
        conn.commit()
        return f"blocked:{block_reason}"
    return "eligible"


def _persist_open_signal(
    conn,
    symbol: str,
    ev: dict,
    now: float,
    *,
    entry_price: float,
    notional_try: float,
    initial_stop: float,
    tp_price: float,
    portfolio_synced: int,
) -> None:
    bar_ts = int(ev["signal_bar_ts"])
    conn.execute(
        """INSERT INTO m5_squeeze_paper (
            symbol, signal_bar_ts, bb_width_pct, max_bb_width_pct, stoch_k, stoch_d,
            macd_line, vwap_dist_pct, status, opened_at, entry_price, notional_try,
            initial_stop_price, tp_price, peak_price, peak_net_pct, trailing_stop_price,
            be_armed, mark_price, mark_net_pct, marked_at, portfolio_synced
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)""",
        (
            symbol,
            bar_ts,
            ev["bb_width_pct"],
            ev["max_bb_width_pct"],
            ev["stoch_k"],
            ev["stoch_d"],
            ev["macd_line"],
            ev["vwap_dist_pct"],
            now,
            entry_price,
            notional_try,
            initial_stop,
            tp_price,
            entry_price,
            0.0,
            initial_stop,
            entry_price,
            _net_pct(entry_price, entry_price),
            now,
            portfolio_synced,
        ),
    )
    conn.commit()


def _persist_blocked_signal(conn, symbol: str, ev: dict, block_reason: str) -> None:
    conn.execute(
        """INSERT INTO m5_squeeze_paper (
            symbol, signal_bar_ts, bb_width_pct, max_bb_width_pct, stoch_k, stoch_d,
            macd_line, vwap_dist_pct, status, block_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'blocked', ?)""",
        (
            symbol,
            int(ev["signal_bar_ts"]),
            ev["bb_width_pct"],
            ev["max_bb_width_pct"],
            ev["stoch_k"],
            ev["stoch_d"],
            ev["macd_line"],
            ev["vwap_dist_pct"],
            block_reason,
        ),
    )
    conn.commit()


def _record_signal(conn, symbol: str, ev: dict, now: float) -> str:
    """Sinyali idempotent olarak kaydeder; kurallar uygunsa izole paper pozisyon açar."""
    status = _check_signal_eligibility(conn, symbol, ev, now)
    if status != "eligible":
        return status

    entry_price, initial_stop, tp_price = _compute_entry_plan(ev)
    _persist_open_signal(
        conn,
        symbol,
        ev,
        now,
        entry_price=entry_price,
        notional_try=NOTIONAL,
        initial_stop=initial_stop,
        tp_price=tp_price,
        portfolio_synced=0,
    )
    return "opened"


def _evaluate_open_row_step(
    row: dict,
    market,
    latest_bars_by_sym: dict[str, list[dict]],
    now: float,
    *,
    manually_closed: bool = False,
) -> dict:
    """Tek bir açık pozisyon satırı için E2_STRUCTURAL_TRAIL adımını hesaplar."""
    sym = row["symbol"]
    entry = float(row["entry_price"])
    notional = float(row.get("notional_try") or NOTIONAL)
    opened_at = float(row["opened_at"] or now)
    stop_price = float(row["trailing_stop_price"] or row["initial_stop_price"])
    tp_price = float(row["tp_price"] or (entry * (1.0 + _tp_pct() / 100.0)))
    peak = float(row.get("peak_price") or entry)
    be_armed = int(row.get("be_armed") or 0)

    live_price = None
    if market is not None:
        ticker = (getattr(market, "tickers", {}) or {}).get(sym) or {}
        p = ticker.get("price") or ticker.get("last") or ticker.get("last_price")
        if p and float(p) > 0:
            live_price = float(p)
    bars = latest_bars_by_sym.get(sym) or []
    last_bar = bars[-1] if bars else None
    mark_price = live_price or (float(last_bar["c"]) if last_bar else entry)
    bar_hi = max(mark_price, float(last_bar["h"]) if last_bar else mark_price)
    bar_lo = min(mark_price, float(last_bar["l"]) if last_bar else mark_price)

    if bar_hi > peak:
        peak = bar_hi
    peak_net_pct = ((peak - entry) / entry) * 100.0

    exit_price = None
    exit_reason = None
    if manually_closed:
        exit_price = mark_price
        exit_reason = "manual_close"
    elif bar_lo <= stop_price:
        exit_price = stop_price
        exit_reason = "trailing_stop" if be_armed else "structural_stop"
    elif bar_hi >= tp_price:
        exit_price = tp_price
        exit_reason = "take_profit"
    elif (now - opened_at) >= MAX_HOLD_SEC:
        exit_price = mark_price
        exit_reason = "time_8h"

    if exit_price is not None and exit_reason is not None:
        net_pct = _net_pct(entry, exit_price)
        net_try = notional * (net_pct / 100.0)
        return {
            "action": "close",
            "symbol": sym,
            "signal_bar_ts": int(row["signal_bar_ts"]),
            "exit_price": exit_price,
            "exit_reason": exit_reason,
            "net_pct": round(net_pct, 4),
            "net_try": round(net_try, 2),
            "peak": peak,
            "peak_net_pct": round(peak_net_pct, 4),
            "manually_closed": manually_closed,
        }

    prev_stop = stop_price
    if peak_net_pct >= 1.5:
        be_armed = 1
        stop_price = max(stop_price, entry * 1.001)
    if peak_net_pct >= 2.5:
        be_armed = 1
        stop_price = max(stop_price, peak * 0.985)
    mark_net = _net_pct(entry, mark_price)
    return {
        "action": "hold",
        "symbol": sym,
        "signal_bar_ts": int(row["signal_bar_ts"]),
        "peak": peak,
        "peak_net_pct": round(peak_net_pct, 4),
        "stop_price": stop_price,
        "stop_raised": stop_price > prev_stop + 1e-12,
        "be_armed": be_armed,
        "mark_price": mark_price,
        "mark_net": round(mark_net, 4),
    }


def _apply_open_step_sync(conn, step: dict, now: float, *, sync_positions_table: bool = False) -> None:
    if step["action"] == "close":
        conn.execute(
            """UPDATE m5_squeeze_paper
               SET status = 'closed', closed_at = ?, exit_price = ?, exit_reason = ?,
                   net_pnl_pct = ?, net_pnl_try = ?, peak_price = ?, peak_net_pct = ?,
                   mark_price = ?, mark_net_pct = ?, marked_at = ?
               WHERE symbol = ? AND signal_bar_ts = ?""",
            (
                now,
                step["exit_price"],
                step["exit_reason"],
                step["net_pct"],
                step["net_try"],
                step["peak"],
                step["peak_net_pct"],
                step["exit_price"],
                step["net_pct"],
                now,
                step["symbol"],
                step["signal_bar_ts"],
            ),
        )
    else:
        conn.execute(
            """UPDATE m5_squeeze_paper
               SET peak_price = ?, peak_net_pct = ?, trailing_stop_price = ?, be_armed = ?,
                   mark_price = ?, mark_net_pct = ?, marked_at = ?
               WHERE symbol = ? AND signal_bar_ts = ?""",
            (
                step["peak"],
                step["peak_net_pct"],
                step["stop_price"],
                step["be_armed"],
                step["mark_price"],
                step["mark_net"],
                now,
                step["symbol"],
                step["signal_bar_ts"],
            ),
        )
        if sync_positions_table:
            conn.execute(
                """UPDATE positions
                   SET stop_price = ?, breakeven_hit = ?, peak_price = ?
                   WHERE symbol = ? AND strategy = 'M5_SQUEEZE'""",
                (
                    step["stop_price"],
                    bool(step["be_armed"]),
                    step["peak"],
                    step["symbol"],
                ),
            )


def _update_open_positions(conn, market, latest_bars_by_sym: dict[str, list[dict]], now: float) -> None:
    rows = conn.execute("SELECT * FROM m5_squeeze_paper WHERE status = 'open' ORDER BY opened_at ASC").fetchall()
    for r in rows:
        step = _evaluate_open_row_step(dict(r), market, latest_bars_by_sym, now)
        _apply_open_step_sync(conn, step, now, sync_positions_table=False)
    conn.commit()


async def _pick_universe(market) -> list[str]:
    tickers = getattr(market, "tickers", {}) or {}
    if tickers:
        ranked = sorted(
            (
                (sym, float((info or {}).get("quote_volume") or 0.0))
                for sym, info in tickers.items()
                if str(sym).endswith("TRY") and str(sym) != "BTCTRY"
            ),
            key=lambda x: x[1],
            reverse=True,
        )
        syms = [s for s, _ in ranked[:UNIVERSE_SIZE]]
        if syms:
            return syms
    try:
        all_syms = await trading_symbols()
        try_syms = [s for s in all_syms if s.endswith("TRY") and s != "BTCTRY"]
        if try_syms:
            return try_syms[:UNIVERSE_SIZE]
    except Exception:
        pass
    return [s for s in DEFAULT_UNIVERSE if s != "BTCTRY"]


async def scan_once(market, analyzer=None) -> dict:
    """Evreni bir kez tarar, M5 Squeeze sinyallerini işler ve açık pozisyonları günceller."""
    symbols = await _pick_universe(market)
    sem = asyncio.Semaphore(6)

    async def load_one(sym: str):
        async with sem:
            try:
                raw = await fetch_klines(sym, "5m", 140)
                return sym, _parse_5m_klines(raw)
            except Exception:
                return sym, []

    pairs = await asyncio.gather(*(load_one(s) for s in symbols))
    bars_by_sym = {sym: bars for sym, bars in pairs if bars}

    signals = []
    watch = []
    squeezes = []
    for sym, bars in bars_by_sym.items():
        ev = evaluate_m5_squeeze(bars)
        if not ev:
            continue
        item = {"symbol": sym, **ev}
        if ev["stage"] == "SIGNAL":
            signals.append(item)
        elif ev["stage"] == "WATCH":
            watch.append(item)
        else:
            squeezes.append(item)

    signals.sort(key=lambda x: x["bb_width_pct"])
    watch.sort(key=lambda x: x["stoch_k"] if x["stoch_k"] is not None else 999.0)
    squeezes.sort(key=lambda x: x["bb_width_pct"])

    now = time.time()

    if analyzer is None:

        def db_step(conn):
            ensure_schema(conn)
            for sig in signals:
                _record_signal(conn, sig["symbol"], sig, now)
            _update_open_positions(conn, market, bars_by_sym, now)

        await database._run_db(db_step)
    else:
        await _sync_with_analyzer(analyzer, market, signals, bars_by_sym, now)

    _scan_state.update(
        {
            "scanned_at": now,
            "scanned_count": len(bars_by_sym),
            "signals": signals,
            "watch": watch,
            "squeezes": squeezes[:30],
        }
    )
    return dict(_scan_state)


async def _sync_with_analyzer(
    analyzer,
    market,
    signals: list[dict],
    bars_by_sym: dict[str, list[dict]],
    now: float,
) -> None:
    """Sinyalleri ve açık pozisyonları Sanal Portföy (`analyzer`) ile senkronize eder."""
    # 1. Yeni sinyalleri kontrol et ve uygunsa gate-bypass ile Sanal Portföy'de aç
    for sig in signals:
        sym = sig["symbol"]
        eligibility = await database._run_db(
            lambda conn, _s=sym, _ev=sig: (ensure_schema(conn), _check_signal_eligibility(conn, _s, _ev, now))[1]
        )
        if eligibility != "eligible":
            continue
        _entry_est, initial_stop, tp_price = _compute_entry_plan(sig)
        # Ortak rejim kapısı (BTC panik / baskı) — girişten önce
        try:
            from app.regime_gate import regime_block_reason
            if regime_block_reason(sym):
                continue
        except Exception:
            logger.debug("m5_squeeze: rejim kapısı hatası", exc_info=True)
        ctx = {
            "source": "m5_squeeze_paper",
            "signal_bar_ts": int(sig["signal_bar_ts"]),
            "bb_width_pct": sig["bb_width_pct"],
            "max_bb_width_pct": sig["max_bb_width_pct"],
            "stoch_k": sig["stoch_k"],
            "stoch_d": sig["stoch_d"],
            "macd_line": sig["macd_line"],
            "vwap_dist_pct": sig["vwap_dist_pct"],
        }
        bypass = os.getenv("M5_SQUEEZE_BYPASS_GATES", "0").strip().lower() in {"1", "true", "yes", "on"}
        if bypass or not hasattr(analyzer, "open_position"):
            res = await analyzer.open_position_bypass_gates(
                sym,
                float(sig["price"]),
                strat_name="M5_SQUEEZE",
                order_value=NOTIONAL,
                stop_price=initial_stop,
                take_profit=tp_price,
                entry_context=ctx,
            )
        else:
            # Varsayılan: normal (riskli kapılı) giriş; stop/TP yüzde (kesir) olarak verilir
            px = float(sig["price"])
            res = await analyzer.open_position(
                sym,
                px,
                strat_name="M5_SQUEEZE",
                order_value=NOTIONAL,
                stop_loss_pct=max(0.0001, min(0.25, (px - initial_stop) / px)),
                take_profit_pct=max(0.0001, min(0.25, (tp_price - px) / px)),
                entry_context_extra=ctx,
            )
        if res.get("action") == "BUY_SIGNAL":
            fill = float(res["price"])
            notional_try = float(res.get("order_value_try") or NOTIONAL)
            await database._run_db(
                lambda conn, _s=sym, _ev=sig, _f=fill, _n=notional_try: _persist_open_signal(
                    conn,
                    _s,
                    _ev,
                    now,
                    entry_price=_f,
                    notional_try=_n,
                    initial_stop=initial_stop,
                    tp_price=tp_price,
                    portfolio_synced=1,
                )
            )
        else:
            reason = f"portfolio:{res.get('reason') or 'open_failed'}"
            await database._run_db(lambda conn, _s=sym, _ev=sig, _r=reason: _persist_blocked_signal(conn, _s, _ev, _r))

    # 2. Açık pozisyonları değerlendir, çıkışları ve trailing stop'ları portföyle senkronla
    def fetch_open_sync(conn):
        ensure_schema(conn)
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM m5_squeeze_paper WHERE status = 'open' ORDER BY opened_at ASC"
            ).fetchall()
        ]

    open_rows = await database._run_db(fetch_open_sync)
    for row in open_rows:
        sym = row["symbol"]
        synced = int(row.get("portfolio_synced") or 0) == 1
        pos = analyzer.positions.get(sym)
        in_portfolio = pos is not None and pos.get("strategy") == "M5_SQUEEZE"
        manually_closed = synced and not in_portfolio

        step = _evaluate_open_row_step(row, market, bars_by_sym, now, manually_closed=manually_closed)
        if step["action"] == "close":
            if in_portfolio and not manually_closed:
                await analyzer.close_position(sym, float(step["exit_price"]), f"m5_squeeze_{step['exit_reason']}")
            await database._run_db(
                lambda conn, _st=step: (
                    _apply_open_step_sync(conn, _st, now, sync_positions_table=False),
                    conn.commit(),
                )
            )
        else:
            if in_portfolio:
                pos["max_price"] = max(float(pos.get("max_price") or 0), float(step["peak"]))
                if step["be_armed"] or step["stop_raised"]:
                    pos["stop_price"] = step["stop_price"]
                    pos["system_stop_price"] = step["stop_price"]
                    pos["breakeven_hit"] = bool(step["be_armed"])
            await database._run_db(
                lambda conn, _st=step, _ip=in_portfolio: (
                    _apply_open_step_sync(conn, _st, now, sync_positions_table=_ip),
                    conn.commit(),
                )
            )


async def run(market, analyzer=None) -> None:
    await database._run_db(ensure_schema)
    while True:
        try:
            if is_enabled():
                await scan_once(market, analyzer)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("m5_squeeze_paper döngü hatası: %s", exc, exc_info=True)
        await asyncio.sleep(SCAN_POLL_SEC)


async def monitor_snapshot(market) -> dict:
    def op(conn):
        ensure_schema(conn)
        rows = conn.execute("SELECT * FROM m5_squeeze_paper WHERE status = 'open' ORDER BY opened_at DESC").fetchall()
        return [dict(r) for r in rows]

    open_positions = await database._run_db(op)
    return {
        "enabled": is_enabled(),
        "scanned_at": _scan_state.get("scanned_at"),
        "scanned_count": int(_scan_state.get("scanned_count") or 0),
        "open_positions": open_positions,
        "signals": list(_scan_state.get("signals") or []),
        "watch": list(_scan_state.get("watch") or []),
        "squeezes": list(_scan_state.get("squeezes") or []),
        "summary": {
            "open_count": len(open_positions),
            "max_open_positions": MAX_OPEN_POSITIONS,
            "signal_count": len(_scan_state.get("signals") or []),
            "watch_count": len(_scan_state.get("watch") or []),
            "squeeze_count": len(_scan_state.get("squeezes") or []),
        },
    }


async def report(day: date | None = None, include_archived: bool = False) -> dict:
    def op(conn):
        ensure_schema(conn)
        lower = 0.0 if include_archived else float(database._get_reports_baseline_sync(conn) or 0.0)
        clauses = []
        args = []
        if day is not None:
            start_dt = datetime.combine(day, day_time.min, tzinfo=ISTANBUL)
            end_dt = start_dt + timedelta(days=1)
            clauses.append("signal_bar_ts >= ? AND signal_bar_ts < ?")
            args.extend([int(max(lower, start_dt.timestamp())), int(end_dt.timestamp())])
        elif lower > 0:
            clauses.append("signal_bar_ts >= ?")
            args.append(int(lower))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM m5_squeeze_paper {where_sql} ORDER BY signal_bar_ts DESC LIMIT 500",
                args,
            ).fetchall()
        ]
        learning_stats = {
            "m5_evaluations": 0,
            "m5_instincts": 0,
            "total_evaluations": 0,
            "total_instincts": 0,
            "last_eval_at": None,
        }
        try:
            is_sqlite = conn.__class__.__module__.startswith("sqlite3")

            def _table_exists(tbl: str) -> bool:
                if is_sqlite:
                    return bool(
                        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone()
                    )
                return bool(
                    conn.execute("SELECT 1 FROM information_schema.tables WHERE table_name=?", (tbl,)).fetchone()
                )

            if _table_exists("agent_experiences"):
                r_exp = conn.execute(
                    "SELECT COUNT(*), MAX(created_at) FROM agent_experiences WHERE strategy = 'M5_SQUEEZE'"
                ).fetchone()
                learning_stats["m5_evaluations"] = int((r_exp[0] if r_exp else 0) or 0)
                if r_exp and r_exp[1] is not None:
                    learning_stats["last_eval_at"] = str(r_exp[1])
            if _table_exists("agent_evaluations"):
                r_ev = conn.execute("SELECT COUNT(*) FROM agent_evaluations").fetchone()
                learning_stats["total_evaluations"] = int((r_ev[0] if r_ev else 0) or 0)
            if _table_exists("trading_instincts"):
                r_in_m5 = conn.execute(
                    "SELECT COUNT(*) FROM trading_instincts WHERE strategy = 'M5_SQUEEZE'"
                ).fetchone()
                r_in_tot = conn.execute("SELECT COUNT(*) FROM trading_instincts").fetchone()
                learning_stats["m5_instincts"] = int((r_in_m5[0] if r_in_m5 else 0) or 0)
                learning_stats["total_instincts"] = int((r_in_tot[0] if r_in_tot else 0) or 0)
        except Exception:
            pass
        return rows, learning_stats

    rows, learning_stats = await database._run_db(op)
    opened = [r for r in rows if r["status"] in ("open", "closed")]
    closed = [r for r in rows if r["status"] == "closed"]
    blocked = [r for r in rows if r["status"] == "blocked"]
    wins = [r for r in closed if float(r.get("net_pnl_pct") or 0) > 0]
    net_pcts = [float(r.get("net_pnl_pct") or 0) for r in closed]
    net_trys = [float(r.get("net_pnl_try") or 0) for r in closed]
    pos_sum = sum(x for x in net_trys if x > 0)
    neg_sum = -sum(x for x in net_trys if x < 0)
    pf = (pos_sum / neg_sum) if neg_sum > 0 else (99.0 if pos_sum > 0 else 0.0)

    by_reason: dict[str, dict] = {}
    for r in closed:
        reason = str(r.get("exit_reason") or "unknown")
        b = by_reason.setdefault(reason, {"reason": reason, "count": 0, "wins": 0, "net_try": 0.0})
        b["count"] += 1
        if float(r.get("net_pnl_pct") or 0) > 0:
            b["wins"] += 1
        b["net_try"] = round(b["net_try"] + float(r.get("net_pnl_try") or 0), 2)

    return {
        "paper_only": True,
        "enabled": is_enabled(),
        "initial_cash": STARTING_CASH,
        "notional": NOTIONAL,
        "max_open_positions": MAX_OPEN_POSITIONS,
        "hold_hours": 8,
        "fee_taker_pct": round(FEE_TAKER * 100.0, 3),
        "summary": {
            "signals": len(rows),
            "opened": len(opened),
            "open": len([r for r in rows if r["status"] == "open"]),
            "closed": len(closed),
            "blocked": len(blocked),
            "wins": len(wins),
            "win_rate_pct": round((len(wins) / len(closed)) * 100.0, 1) if closed else 0.0,
            "avg_net_pct": round(sum(net_pcts) / len(net_pcts), 3) if net_pcts else 0.0,
            "net_try": round(sum(net_trys), 2),
            "profit_factor": round(pf, 2),
        },
        "by_exit_reason": list(by_reason.values()),
        "learning": learning_stats,
        "rows": rows,
    }
