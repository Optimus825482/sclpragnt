"""5m Binance Futures BSR + Global Spot TBR erken ateşleme radarı + otonom PAPER girişi.

Aşamalar (UI etiketi): IGNITION = "🔥 ATEŞLEME", BUILDING = "⚡ KIVILCIM", WATCH = "İZLE".

2026-12-06 (kullanıcı): KIVILCIM ve ATEŞLEME tespitleri artık sanal portföyden
otonom PAPER işlem açar. Bir TRY sembolü izin verilen bir aşamaya YENİ geçtiğinde
(önceki taramada aynı aşamada değilken) süper tarama zarfına benzer bir zarf
kurulup `auto_paper.try_open_from_notification`'a verilir
(source="futures_ignition"). Tüm mevcut risk kuralları (ATR stop tavanı, ATR>%3
reddi, risk boyutlama, kısmi TP, chandelier, maker giriş, dedup, açık pozisyon
tavanı) auto_paper içinde aynen uygulanır; burada BTC rejim kapısı YOKTUR.
Yalnız PAPER — gerçek emir göndermez.

Bayraklar (os.getenv, config.py'ye eklenmedi):
  FUTURES_IGNITION_AUTO_PAPER_ENABLED      vars. 1
  FUTURES_IGNITION_AUTO_PAPER_STAGES       vars. "IGNITION,BUILDING"
  FUTURES_IGNITION_AUTO_PAPER_COOLDOWN_MIN vars. 60 (sembol başına, açılış sonrası)
  FUTURES_IGNITION_AUTO_PAPER_TARGET_PCT   vars. 2.0

Not: önceki IS/OOS 30 bps taker testinde kör giriş karlı çıkmamıştı; bu yol
paper'da etkisini ölçmek içindir (raporlarda "VADELİ ATEŞLEME" rozetiyle ayrışır).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import urllib.request

logger = logging.getLogger("scalper.futures_ignition")

STABLE_TRY_SYMBOLS = frozenset(
    {
        "USDTTRY",
        "EURTRY",
        "FDUSDTRY",
        "USDCTRY",
        "TUSDTRY",
        "BUSDTRY",
        "TRYTRY",
    }
)

UNIVERSE_TTL_SEC = 3600.0
SCAN_CACHE_TTL_SEC = 45.0
BACKGROUND_INTERVAL_SEC = 45.0
FORCE_MIN_AGE_SEC = 15.0
MAX_SCAN_SYMBOLS = 35
CONCURRENCY_LIMIT = 6

SYMBOL_CACHE_TTL_SEC = 3.0

_UNIVERSE_CACHE: dict = {"at": 0.0, "symbols": set()}
_SCAN_CACHE: dict = {"at": 0.0, "payload": None}
_SYMBOL_CACHE: dict[str, tuple[float, dict]] = {}
_INFLIGHT_TASK: asyncio.Task | None = None
_BACKGROUND_RUNNING = False

# --- Otonom paper (2026-12-06) ---
STAGE_LABELS = {"IGNITION": "ATEŞLEME", "BUILDING": "KIVILCIM", "WATCH": "İZLE"}
_STAGE_BASE_SCORE = {"IGNITION": 80.0, "BUILDING": 72.0}
#: sembol -> son taramadaki aşama (geçiş tespiti için)
_LAST_STAGE: dict[str, str] = {}
#: sembol -> son otonom paper AÇILIŞ zamanı (cooldown)
_LAST_AUTO_OPEN_AT: dict[str, float] = {}
#: fire-and-forget görev referansları (GC'ye karşı)
_AUTO_PAPER_TASKS: set = set()
_AUTO_PAPER_STATS: dict = {"attempted": 0, "opened": 0, "blocked": {}, "last": None}


def _env_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() not in {"0", "false", "no", "off", ""}


def auto_paper_enabled() -> bool:
    return _env_bool("FUTURES_IGNITION_AUTO_PAPER_ENABLED", "1")


def auto_paper_stages() -> set[str]:
    raw = os.getenv("FUTURES_IGNITION_AUTO_PAPER_STAGES", "IGNITION,BUILDING")
    return {x.strip().upper() for x in raw.split(",") if x.strip()}


def _auto_paper_cooldown_sec() -> float:
    try:
        return max(0.0, float(os.getenv("FUTURES_IGNITION_AUTO_PAPER_COOLDOWN_MIN", "60"))) * 60.0
    except ValueError:
        return 3600.0


def _auto_paper_target_pct() -> float:
    try:
        return float(os.getenv("FUTURES_IGNITION_AUTO_PAPER_TARGET_PCT", "2.0"))
    except ValueError:
        return 2.0


def classify_ignition(
    bsr_now: float | None,
    bsr_prev: float | None,
    global_tbr: float | None,
    vol_ratio_5m: float | None,
    ret_15m_pct: float | None,
    above_ema20: bool,
) -> str | None:
    """5dk Futures BSR + Global Spot TBR erken ateşleme sınıflandırması."""
    if bsr_now is None or global_tbr is None or vol_ratio_5m is None or ret_15m_pct is None:
        return None
    if (
        bsr_prev is not None
        and bsr_now >= 1.60
        and bsr_prev >= 1.60
        and global_tbr >= 0.60
        and vol_ratio_5m >= 2.0
        and 0.5 <= ret_15m_pct <= 4.5
        and above_ema20
    ):
        return "IGNITION"
    if bsr_now >= 1.50 and global_tbr >= 0.56 and vol_ratio_5m >= 1.5 and ret_15m_pct >= 0.2 and above_ema20:
        return "BUILDING"
    if bsr_now >= 1.35 and global_tbr >= 0.53 and ret_15m_pct > -0.5:
        return "WATCH"
    return None


def _http_get_json(url: str, timeout: float = 4.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_futures_usdt_symbols_sync() -> set[str]:
    """Binance Futures aktif PERPETUAL USDT sembollerini döndürür."""
    data = _http_get_json("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=6.0)
    out: set[str] = set()
    for row in data.get("symbols") or []:
        if (
            row.get("contractType") == "PERPETUAL"
            and row.get("quoteAsset") == "USDT"
            and row.get("status") == "TRADING"
        ):
            sym = str(row.get("symbol") or "").upper()
            if sym:
                out.add(sym)
    return out


async def _get_futures_universe() -> set[str]:
    now = time.time()
    cached = _UNIVERSE_CACHE.get("symbols")
    if cached and (now - float(_UNIVERSE_CACHE.get("at") or 0.0)) < UNIVERSE_TTL_SEC:
        return set(cached)
    try:
        syms = await asyncio.to_thread(_fetch_futures_usdt_symbols_sync)
        if syms:
            _UNIVERSE_CACHE["at"] = now
            _UNIVERSE_CACHE["symbols"] = syms
            return set(syms)
    except Exception as exc:  # noqa: BLE001
        logger.debug("futures_ignition universe alinamadi: %s", exc)
    return set(cached or ())


def _compute_ema(values: list[float], period: int = 20) -> float | None:
    if not values:
        return None
    k = 2.0 / (period + 1)
    ema = float(values[0])
    for v in values[1:]:
        ema = float(v) * k + ema * (1.0 - k)
    return ema


def _compute_bar_metrics(klines: list, now_ms: float | None = None) -> dict | None:
    """5dk kline listesinden mum başı 0.03x/1.00 düşüşünü önleyen metrikleri hesaplar."""
    if not isinstance(klines, list) or len(klines) < 6:
        return None
    try:
        opens = [float(k[1]) for k in klines]
        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]
        qvols = [float(k[7]) for k in klines]
        tbqvols = [float(k[10]) for k in klines]
        bar_ts = int(klines[-1][0])
    except (IndexError, TypeError, ValueError):
        return None

    ref_ms = float(now_ms) if now_ms is not None else time.time() * 1000.0
    elapsed_sec = max(0.0, (ref_ms - float(bar_ts)) / 1000.0)

    hist_vols = qvols[:-2][-20:] if len(qvols) >= 4 else qvols[:-1][-20:]
    avg_vol = (sum(hist_vols) / len(hist_vols)) if hist_vols else 0.0
    vol_ratio_curr = (qvols[-1] / avg_vol) if avg_vol > 0 else None
    vol_ratio_prev = (qvols[-2] / avg_vol) if avg_vol > 0 else None
    if elapsed_sec < 180.0 and vol_ratio_curr is not None and vol_ratio_prev is not None:
        vol_ratio_5m = max(vol_ratio_curr, vol_ratio_prev)
    else:
        vol_ratio_5m = vol_ratio_curr

    if elapsed_sec < 120.0:
        qv_sum = qvols[-2] + qvols[-1]
        global_tbr = ((tbqvols[-2] + tbqvols[-1]) / qv_sum) if qv_sum > 0 else None
    else:
        global_tbr = (tbqvols[-1] / qvols[-1]) if qvols[-1] > 0 else None

    c_now = closes[-1]
    c_prev1 = closes[-2]
    c_prev3 = closes[-4] if len(closes) >= 4 else closes[0]
    ret_5m_pct = ((c_now / c_prev1 - 1.0) * 100.0) if c_prev1 > 0 else None
    ret_15m_pct = ((c_now / c_prev3 - 1.0) * 100.0) if c_prev3 > 0 else None

    ema20 = _compute_ema(closes[-25:], period=20)
    above_ema20 = bool(ema20 is not None and c_now > ema20)

    wick_idx = -2 if elapsed_sec < 60.0 else -1
    rng = highs[wick_idx] - lows[wick_idx]
    upper_wick_ratio = ((highs[wick_idx] - max(opens[wick_idx], closes[wick_idx])) / rng) if rng > 0 else 0.0

    return {
        "global_tbr": global_tbr,
        "vol_ratio_5m": vol_ratio_5m,
        "ret_5m_pct": ret_5m_pct,
        "ret_15m_pct": ret_15m_pct,
        "above_ema20": above_ema20,
        "upper_wick_ratio": upper_wick_ratio,
        "bar_ts": bar_ts,
    }


def _fetch_symbol_metrics_sync(usdt_sym: str) -> dict | None:
    """Tek sembol için 5dk Futures BSR + 5dk Global Spot kline metriklerini çeker."""
    try:
        bsr_rows = _http_get_json(
            f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={usdt_sym}&period=5m&limit=3",
            timeout=4.0,
        )
    except Exception:
        return None
    if not isinstance(bsr_rows, list) or len(bsr_rows) < 2:
        return None
    try:
        bsr_now = float(bsr_rows[-1]["buySellRatio"])
        bsr_prev = float(bsr_rows[-2]["buySellRatio"])
        bsr_ts = int(bsr_rows[-1].get("timestamp") or 0)
    except (KeyError, TypeError, ValueError):
        return None

    try:
        klines = _http_get_json(
            f"https://api.binance.com/api/v3/klines?symbol={usdt_sym}&interval=5m&limit=25",
            timeout=4.0,
        )
    except Exception:
        return None
    bar = _compute_bar_metrics(klines)
    if not bar:
        return None

    return {
        "usdt_symbol": usdt_sym,
        "bsr_now": bsr_now,
        "bsr_prev": bsr_prev,
        "bsr_ts": bsr_ts,
        **bar,
    }


def _select_scan_pool(
    tickers: list[dict],
    futures_universe: set[str],
    extra_symbols: list[str] | None = None,
    max_symbols: int = MAX_SCAN_SYMBOLS,
) -> list[dict]:
    """TRY ticker'larını Futures evreniyle kesiştirip öncelikli tarama havuzunu seçer."""
    by_sym: dict[str, dict] = {}
    for row in tickers or []:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol") or "").replace("_", "").upper()
        if not sym.endswith("TRY") or len(sym) <= 3 or sym in STABLE_TRY_SYMBOLS:
            continue
        usdt_sym = f"{sym[:-3]}USDT"
        if futures_universe and usdt_sym not in futures_universe:
            continue
        try:
            price_try = float(row.get("lastPrice") or 0.0)
            vol_try = float(row.get("quoteVolume") or 0.0)
            chg_24h = float(row.get("priceChangePercent") or 0.0)
        except (TypeError, ValueError):
            continue
        if price_try <= 0:
            continue
        by_sym[sym] = {
            "symbol": sym,
            "usdt_symbol": usdt_sym,
            "price_try": price_try,
            "volume_24h_try": vol_try,
            "change_24h_pct": chg_24h,
        }

    picked: list[dict] = []
    seen: set[str] = set()

    def _add(sym: str) -> None:
        if len(picked) >= max_symbols or sym in seen:
            return
        item = by_sym.get(sym)
        if item is not None:
            seen.add(sym)
            picked.append(item)

    for raw in extra_symbols or []:
        _add(str(raw or "").replace("_", "").upper())

    by_vol = sorted(by_sym.values(), key=lambda r: r["volume_24h_try"], reverse=True)
    for item in by_vol[:20]:
        _add(item["symbol"])

    by_chg = sorted(
        (r for r in by_sym.values() if r["change_24h_pct"] > 0),
        key=lambda r: r["change_24h_pct"],
        reverse=True,
    )
    for item in by_chg[:15]:
        _add(item["symbol"])

    return picked


async def _run_scan(extra_symbols: list[str] | None = None) -> dict:
    from app.binance_tr_public import ticker_24h

    futures_universe = await _get_futures_universe()
    try:
        tickers = await ticker_24h() or []
    except Exception as exc:  # noqa: BLE001
        logger.debug("futures_ignition ticker_24h alinamadi: %s", exc)
        tickers = []

    pool = _select_scan_pool(tickers, futures_universe, extra_symbols=extra_symbols)
    sem = asyncio.Semaphore(CONCURRENCY_LIMIT)

    async def _probe(meta: dict) -> dict | None:
        async with sem:
            metrics = await asyncio.to_thread(_fetch_symbol_metrics_sync, meta["usdt_symbol"])
        if not metrics:
            return None
        stage = classify_ignition(
            bsr_now=metrics["bsr_now"],
            bsr_prev=metrics["bsr_prev"],
            global_tbr=metrics["global_tbr"],
            vol_ratio_5m=metrics["vol_ratio_5m"],
            ret_15m_pct=metrics["ret_15m_pct"],
            above_ema20=metrics["above_ema20"],
        )
        if not stage:
            return None
        tbr_val = metrics["global_tbr"]
        return {
            "symbol": meta["symbol"],
            "usdt_symbol": meta["usdt_symbol"],
            "stage": stage,
            "price_try": meta["price_try"],
            "change_24h_pct": round(meta["change_24h_pct"], 2),
            "volume_24h_try": round(meta["volume_24h_try"], 0),
            "bsr_now": round(metrics["bsr_now"], 2),
            "bsr_prev": round(metrics["bsr_prev"], 2),
            "global_tbr_pct": round(tbr_val * 100.0, 1) if tbr_val is not None else None,
            "vol_ratio_5m": round(metrics["vol_ratio_5m"], 2) if metrics["vol_ratio_5m"] is not None else None,
            "ret_5m_pct": round(metrics["ret_5m_pct"], 2) if metrics["ret_5m_pct"] is not None else None,
            "ret_15m_pct": round(metrics["ret_15m_pct"], 2) if metrics["ret_15m_pct"] is not None else None,
            "above_ema20": bool(metrics["above_ema20"]),
            "upper_wick_ratio": round(metrics["upper_wick_ratio"], 2),
            "bar_ts": metrics["bar_ts"],
        }

    results = await asyncio.gather(*(_probe(item) for item in pool), return_exceptions=True)

    ignitions: list[dict] = []
    building: list[dict] = []
    watch: list[dict] = []
    for row in results:
        if not isinstance(row, dict):
            continue
        stage = row.get("stage")
        if stage == "IGNITION":
            ignitions.append(row)
        elif stage == "BUILDING":
            building.append(row)
        elif stage == "WATCH":
            watch.append(row)

    ignitions.sort(key=lambda r: float(r.get("bsr_now") or 0.0), reverse=True)
    building.sort(key=lambda r: float(r.get("bsr_now") or 0.0), reverse=True)
    watch.sort(key=lambda r: float(r.get("bsr_now") or 0.0), reverse=True)
    watch = watch[:15]

    _ap_on = auto_paper_enabled()
    payload = {
        "enabled": True,
        "paper_only": True,
        # 2026-12-06: Kıvılcım/Ateşleme geçişleri otonom PAPER işlem açar.
        "auto_trade": _ap_on,
        "auto_paper": {
            "enabled": _ap_on,
            "stages": sorted(auto_paper_stages()),
            "cooldown_min": round(_auto_paper_cooldown_sec() / 60.0, 1),
            "target_pct": _auto_paper_target_pct(),
            "attempted": _AUTO_PAPER_STATS["attempted"],
            "opened": _AUTO_PAPER_STATS["opened"],
            "blocked": dict(_AUTO_PAPER_STATS["blocked"]),
            "last": _AUTO_PAPER_STATS["last"],
        },
        "large_move_confluence": _confluence_snapshot(),
        "background_active": _BACKGROUND_RUNNING,
        "scan_interval_sec": int(BACKGROUND_INTERVAL_SEC),
        "scanned_at": time.time(),
        "scanned_count": len(pool),
        "futures_universe_count": len(futures_universe),
        "ignitions": ignitions,
        "building": building,
        "watch": watch,
        "summary": {
            "ignition_count": len(ignitions),
            "building_count": len(building),
            "watch_count": len(watch),
        },
        "note": (
            "5dk Binance Futures BSR + Global Spot TBR erken ateşleme radarı; KIVILCIM/ATEŞLEME geçişleri "
            "sanal portföyde otonom PAPER işlem açar (gerçek emir yok)."
            if _ap_on
            else "5dk Binance Futures BSR + Global Spot TBR erken ateşleme radarı (otonom paper kapalı)."
        ),
    }
    _SCAN_CACHE["at"] = payload["scanned_at"]
    _SCAN_CACHE["payload"] = payload
    # Yeni Kıvılcım/Ateşleme geçişleri → otonom paper (arka planda; tarama yanıtını bekletmez).
    _schedule_auto_paper([*ignitions, *building, *watch])
    return payload


def _confluence_snapshot() -> dict | None:
    try:
        from app import large_move_confluence as _lmc

        return _lmc.snapshot()
    except Exception:  # noqa: BLE001
        return None


def _is_try_market(symbol: str) -> bool:
    sym = str(symbol or "").replace("_", "").upper()
    return sym.endswith("TRY") and len(sym) > 3 and sym not in STABLE_TRY_SYMBOLS


def _auto_paper_score(row: dict) -> float:
    """Aşama tabanlı giriş skoru (auto_paper min_score kapısı için).

    ATEŞLEME 80, KIVILCIM 72 taban; vadeli alıcı oranı 1.6× üstündeki her 0.1
    için +1 (en fazla +8)."""
    base = _STAGE_BASE_SCORE.get(str(row.get("stage") or ""), 0.0)
    try:
        bonus = max(0.0, min(8.0, (float(row.get("bsr_now") or 0.0) - 1.6) * 10.0))
    except (TypeError, ValueError):
        bonus = 0.0
    return round(base + bonus, 1)


def _build_auto_paper_envelope(row: dict) -> dict | None:
    """Ateşleme/Kıvılcım satırını otonom paper zarfına çevirir (TRY pazarı yoksa None)."""
    symbol = str(row.get("symbol") or "").replace("_", "").upper()
    if not _is_try_market(symbol):
        return None
    try:
        price = float(row.get("price_try") or 0.0)
    except (TypeError, ValueError):
        price = 0.0
    # TR ticker'dan daha taze fiyat varsa onu kullan (yoksa tarama fiyatı).
    try:
        from app.state import market as _market

        tk = _market.get_ticker(symbol) or {}
        last = float(tk.get("last_price") or 0.0)
        if last > 0:
            price = last
    except Exception:  # noqa: BLE001
        pass
    if price <= 0:
        return None
    atr_pct = None
    try:
        from app.routers import auto_paper as _ap

        atr_pct = _ap._atr_pct_15m_cached(symbol, price)
    except Exception:  # noqa: BLE001 — ATR yoksa auto_paper fail-open
        atr_pct = None
    stage = str(row.get("stage") or "")
    label = STAGE_LABELS.get(stage, stage)
    score = _auto_paper_score(row)
    target = _auto_paper_target_pct()
    now = time.time()
    bar_ts = row.get("bar_ts")
    key_ts = int(bar_ts) if isinstance(bar_ts, (int, float)) and bar_ts else int(now * 1000)
    evidence = {
        "sources": ["futures_ignition"],
        "stage": stage,
        "stage_label": label,
        "usdt_symbol": row.get("usdt_symbol"),
        "bsr_now": row.get("bsr_now"),
        "bsr_prev": row.get("bsr_prev"),
        "global_tbr_pct": row.get("global_tbr_pct"),
        "vol_ratio_5m": row.get("vol_ratio_5m"),
        "ret_5m_pct": row.get("ret_5m_pct"),
        "ret_15m_pct": row.get("ret_15m_pct"),
        "above_ema20": row.get("above_ema20"),
        "upper_wick_ratio": row.get("upper_wick_ratio"),
        "bar_ts": bar_ts,
        "score": score,
        "price": price,
        "target_pct": target,
        "atr_pct_15m": atr_pct,
        "detected_at": now,
    }
    return {
        "symbol": symbol,
        "title": f"🔥 Vadeli Ateşleme · {label} · {symbol}",
        "message": (
            f"{label} · Vadeli alıcı {row.get('bsr_now')}× · Global alım %{row.get('global_tbr_pct')} · "
            f"hacim {row.get('vol_ratio_5m')}×"
        ),
        "tag": f"futures-ignition-{symbol}",
        "url": f"/symbol-analysis?symbol={symbol}",
        "score": score,
        "scan_evidence": evidence,
        "target_pct": target,
        "horizon_minutes": 30,
        "price": price,
        "source": "futures_ignition",
        "stage": stage,
        "stage_label": label,
        # Raporlar kaynağı bu önekten ayırır: fi:<SEMBOL>:<AŞAMA>:<bar_ms>
        "notification_key": f"fi:{symbol}:{stage}:{key_ts}",
        "detected_at": now,
        "sent_via_push": False,
        "push_skipped_reason": "futures_ignition_no_push",
        "atr_pct": atr_pct,
        "mode": "futures_ignition",
    }


def _detect_new_transitions(rows: list[dict]) -> list[dict]:
    """Son taramaya göre izin verilen aşamaya YENİ geçen satırları döndürür ve durumu günceller.

    Tespit listesinde olmayan semboller durumdan düşer (sonraki girişleri yeni geçiş sayılır)."""
    allowed = auto_paper_stages()
    current: dict[str, str] = {}
    fresh: list[dict] = []
    for row in rows or []:
        sym = str(row.get("symbol") or "").replace("_", "").upper()
        stage = str(row.get("stage") or "").upper()
        if not sym or not stage:
            continue
        current[sym] = stage
        if stage in allowed and _LAST_STAGE.get(sym) != stage:
            fresh.append(row)
    _LAST_STAGE.clear()
    _LAST_STAGE.update(current)
    return fresh


async def _dispatch_auto_paper(rows: list[dict]) -> dict:
    """Yeni Kıvılcım/Ateşleme geçişleri için otonom paper girişi dener. Hata fırlatmaz."""
    out = {"attempted": 0, "opened": 0, "skipped": {}}
    transitions = _detect_new_transitions(rows)
    # 2026-12-06: Büyük Hareket konsensüsü (Nabız + BH tohumu + Kıvılcım/Ateşleme)
    # tek başına geçişten önce denenir; açtığı sembol aşağıda tekrar denenmez.
    confluence_opened: set[str] = set()
    try:
        from app import large_move_confluence as _lmc

        confluence_opened = await _lmc.dispatch(rows, _build_auto_paper_envelope)
    except Exception as exc:  # noqa: BLE001
        logger.warning("large_move_confluence dispatch hatası: %s", exc)
    now = time.time()
    for sym in confluence_opened:
        _LAST_AUTO_OPEN_AT[sym] = now
    if not auto_paper_enabled() or not transitions:
        return out
    from app.routers import auto_paper

    cooldown = _auto_paper_cooldown_sec()
    for row in transitions:
        sym = str(row.get("symbol") or "").replace("_", "").upper()
        last_open = _LAST_AUTO_OPEN_AT.get(sym)
        if last_open is not None and (now - last_open) < cooldown:
            out["skipped"]["cooldown"] = out["skipped"].get("cooldown", 0) + 1
            continue
        notif = _build_auto_paper_envelope(row)
        if notif is None:
            out["skipped"]["no_try_market"] = out["skipped"].get("no_try_market", 0) + 1
            continue
        out["attempted"] += 1
        _AUTO_PAPER_STATS["attempted"] += 1
        try:
            result = await auto_paper.try_open_from_notification(notif)
        except Exception as exc:  # noqa: BLE001
            logger.warning("futures_ignition otonom paper hatası (%s): %s", sym, exc)
            result = {"status": "blocked", "reason": "paper_error"}
        status = (result or {}).get("status")
        reason = (result or {}).get("reason") or ("opened" if status == "opened" else "paper_not_opened")
        _AUTO_PAPER_STATS["last"] = {"symbol": sym, "stage": row.get("stage"), "status": status, "reason": reason, "at": now}
        if status == "opened":
            out["opened"] += 1
            _AUTO_PAPER_STATS["opened"] += 1
            _LAST_AUTO_OPEN_AT[sym] = now
            logger.info("futures_ignition otonom paper AÇILDI %s (%s)", sym, row.get("stage"))
        else:
            blocked = _AUTO_PAPER_STATS["blocked"]
            blocked[reason] = blocked.get(reason, 0) + 1
    return out


def _schedule_auto_paper(rows: list[dict]) -> None:
    """Taramayı (UI isteği dahil) bekletmeden otonom paper denemesini arka planda başlatır."""
    try:
        task = asyncio.get_running_loop().create_task(_dispatch_auto_paper(rows))
    except RuntimeError:
        return
    _AUTO_PAPER_TASKS.add(task)
    task.add_done_callback(_AUTO_PAPER_TASKS.discard)


async def scan_futures_ignition(
    force: bool = False,
    extra_symbols: list[str] | None = None,
    *,
    force_bg: bool = False,
) -> dict:
    """Önbellekli ve tek-uçuşlu 5dk Vadeli Ateşleme taraması."""
    global _INFLIGHT_TASK
    now = time.time()
    cached_payload = _SCAN_CACHE.get("payload")
    age = now - float(_SCAN_CACHE.get("at") or 0.0)
    if cached_payload is not None and not force_bg:
        if not force and age < SCAN_CACHE_TTL_SEC:
            return cached_payload
        if force and age < FORCE_MIN_AGE_SEC:
            return cached_payload

    if _INFLIGHT_TASK is None or _INFLIGHT_TASK.done():
        _INFLIGHT_TASK = asyncio.create_task(_run_scan(extra_symbols=extra_symbols))
    return await _INFLIGHT_TASK


def _normalize_usdt_symbol(symbol: str) -> tuple[str, str]:
    clean = str(symbol or "").replace("_", "").replace("-", "").strip().upper()
    if clean.endswith("TRY") and len(clean) > 3:
        return clean, f"{clean[:-3]}USDT"
    if clean.endswith("USDT") and len(clean) > 4:
        return clean, clean
    return clean, f"{clean}USDT"


def _fetch_single_symbol_telemetry_sync(usdt_sym: str) -> dict | None:
    """Tek sembol için 5dk Global Spot kline + opsiyonel Futures BSR verisi çeker."""
    try:
        klines = _http_get_json(
            f"https://api.binance.com/api/v3/klines?symbol={usdt_sym}&interval=5m&limit=25",
            timeout=4.0,
        )
    except Exception:
        klines = None
    bar = _compute_bar_metrics(klines) if klines else None

    bsr_now: float | None = None
    bsr_prev: float | None = None
    try:
        bsr_rows = _http_get_json(
            f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={usdt_sym}&period=5m&limit=3",
            timeout=4.0,
        )
        if isinstance(bsr_rows, list) and len(bsr_rows) >= 2:
            bsr_now = float(bsr_rows[-1]["buySellRatio"])
            bsr_prev = float(bsr_rows[-2]["buySellRatio"])
        elif isinstance(bsr_rows, list) and len(bsr_rows) == 1:
            bsr_now = float(bsr_rows[-1]["buySellRatio"])
    except Exception:
        pass

    if bar is None and bsr_now is None:
        return None
    return {
        "usdt_symbol": usdt_sym,
        "bsr_now": bsr_now,
        "bsr_prev": bsr_prev,
        "global_tbr": bar.get("global_tbr") if bar else None,
        "vol_ratio_5m": bar.get("vol_ratio_5m") if bar else None,
        "ret_5m_pct": bar.get("ret_5m_pct") if bar else None,
        "ret_15m_pct": bar.get("ret_15m_pct") if bar else None,
        "above_ema20": bool(bar.get("above_ema20")) if bar else False,
        "upper_wick_ratio": bar.get("upper_wick_ratio") if bar else None,
        "bar_ts": bar.get("bar_ts") if bar else None,
    }


async def get_symbol_telemetry(symbol: str) -> dict:
    """Seçili sembol için 5dk Vadeli Alıcı, Global Alım % ve Ateşleme/Kıvılcım durumunu döndürür."""
    norm_sym, usdt_sym = _normalize_usdt_symbol(symbol)
    if not norm_sym or norm_sym in STABLE_TRY_SYMBOLS:
        return {
            "symbol": norm_sym,
            "usdt_symbol": usdt_sym,
            "available": False,
            "stage": None,
            "bsr_now": None,
            "bsr_prev": None,
            "global_tbr_pct": None,
            "vol_ratio_5m": None,
            "ret_5m_pct": None,
            "ret_15m_pct": None,
            "above_ema20": False,
            "upper_wick_ratio": None,
            "bar_ts": None,
        }

    now = time.time()
    cached = _SYMBOL_CACHE.get(norm_sym)
    if cached and (now - cached[0]) < SYMBOL_CACHE_TTL_SEC:
        return cached[1]

    metrics = await asyncio.to_thread(_fetch_single_symbol_telemetry_sync, usdt_sym)
    if not metrics:
        return {
            "symbol": norm_sym,
            "usdt_symbol": usdt_sym,
            "available": False,
            "stage": None,
            "bsr_now": None,
            "bsr_prev": None,
            "global_tbr_pct": None,
            "vol_ratio_5m": None,
            "ret_5m_pct": None,
            "ret_15m_pct": None,
            "above_ema20": False,
            "upper_wick_ratio": None,
            "bar_ts": None,
        }

    stage = classify_ignition(
        bsr_now=metrics["bsr_now"],
        bsr_prev=metrics["bsr_prev"],
        global_tbr=metrics["global_tbr"],
        vol_ratio_5m=metrics["vol_ratio_5m"],
        ret_15m_pct=metrics["ret_15m_pct"],
        above_ema20=metrics["above_ema20"],
    )
    tbr_val = metrics["global_tbr"]
    bsr_now = metrics["bsr_now"]
    bsr_prev = metrics["bsr_prev"]
    payload = {
        "symbol": norm_sym,
        "usdt_symbol": usdt_sym,
        "available": True,
        "stage": stage,
        "bsr_now": round(bsr_now, 2) if bsr_now is not None else None,
        "bsr_prev": round(bsr_prev, 2) if bsr_prev is not None else None,
        "global_tbr_pct": round(tbr_val * 100.0, 1) if tbr_val is not None else None,
        "vol_ratio_5m": round(metrics["vol_ratio_5m"], 2) if metrics["vol_ratio_5m"] is not None else None,
        "ret_5m_pct": round(metrics["ret_5m_pct"], 2) if metrics["ret_5m_pct"] is not None else None,
        "ret_15m_pct": round(metrics["ret_15m_pct"], 2) if metrics["ret_15m_pct"] is not None else None,
        "above_ema20": bool(metrics["above_ema20"]),
        "upper_wick_ratio": round(metrics["upper_wick_ratio"], 2) if metrics["upper_wick_ratio"] is not None else None,
        "bar_ts": metrics["bar_ts"],
    }
    _SYMBOL_CACHE[norm_sym] = (now, payload)
    return payload


async def run_background_loop() -> None:
    """Arka planda düzenli 5dk Vadeli Ateşleme taraması yürütür."""
    global _BACKGROUND_RUNNING
    await asyncio.sleep(15)
    _BACKGROUND_RUNNING = True
    while True:
        try:
            extra: list[str] = []
            try:
                from app import large_move_confluence as _lmc
                from app.routers import monitoring as _mon

                pulse_rows = _mon._monitoring_state.get("pulse") or []
                # Canlı Nabız sembolleri konsensüs için kaydedilir; Büyük Hareket
                # tohumları da taramaya eklenir (Ateşleme aşaması ölçülsün).
                _lmc.note_pulse(r.get("symbol") for r in pulse_rows if isinstance(r, dict))
                extra.extend(_lmc.seed_symbols())
                for bucket in (
                    pulse_rows,
                    _mon._monitoring_state.get("warm") or [],
                    _mon._monitoring_state.get("last_candidates") or [],
                ):
                    for row in bucket:
                        if isinstance(row, dict) and row.get("symbol"):
                            extra.append(str(row["symbol"]))
            except Exception:
                pass
            await scan_futures_ignition(force=True, extra_symbols=extra, force_bg=True)
            try:
                from app import metrics

                metrics.beat("futures_ignition_loop")
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("futures_ignition_loop hata: %s", exc)
        await asyncio.sleep(BACKGROUND_INTERVAL_SEC)
