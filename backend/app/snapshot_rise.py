"""Tarama snapshot "YÜKSELİR'e yeni geçiş" sinyali → KAPISIZ otonom PAPER (2026-12-10, Erkan).

Kaynak: `scan_snapshots.csv` incelemesi (45 saat, 40.777 tekil satır;
project-files `analiz/scan-snapshots-incelemesi_2026-12-10.md`). O taramanın
skoru 7 alt skorun toplamıydı; s_global / s_fut / s_trap ölçümde ayırt edici
çıkmadı ve girdileri (g_buy, f_ratio) burada yok. Bu modül yalnız mumdan
yeniden üretilebilen 4 alt skoru kullanır (kurallar veriden %99,8+ doğrulukla
geri çıkarıldı):

  trend  : fiyat EMA20 üstünde +2 (≥ %5 uzaksa +1), altında −1
  mom    : r15 / r1h / r4h içinde pozitif sayısı 3→+2, 2→+1, 1→−1, 0→−2
  high   : 20 mum tepesine uzaklık > −%2 → +2, > −%5 → +1, > −%8 → 0, yoksa −1
  vol    : son mum hacmi / 20 mum ortalaması > 1 → +1

Sinyal: toplam ≥ 6 (en fazla 7), 24s değişim %5–%20 arası ve sembol en az
10 dk bu durumda DEĞİLKEN bu duruma geçiş. Aynı veride bu kural: 679 olay,
60 dk ileri getiri ort. +%0,73 (saatlik blok t≈3,1; iki yarıda da artı;
en iyi 7 coin hariç +%0,38). Komisyon/kayma hariç, tek piyasa dönemi.
`vol_regime` alanı mumdan yeniden üretilemediği için KULLANILMADI.

Erkan'ın isteği: hiçbir giriş kapısına takılmadan paper açsın. Bu kaynak
`auto_paper.try_open_from_notification` içinde `_open_ungated` yoluna gider:
skor / ATR / dedup / rejim / LLM / sessiz saat / cooldown / küme / tazelik /
MTF / max açık pozisyon / likidite / hacim bandı / 1 dk teyit / maker
kapılarının HİÇBİRİ uygulanmaz. Kalan yalnız yapısal sınırlar: otonom paper
ana şalteri, sembolde zaten açık pozisyon, min emir tutarı.
Yalnız PAPER — gerçek emir göndermez.

Bayraklar (os.getenv):
  SNAPSHOT_RISE_ENABLED         vars. 1
  SNAPSHOT_RISE_MIN_SCORE       vars. 6
  SNAPSHOT_RISE_CH24_MIN        vars. 5    (24s değişim tabanı, %)
  SNAPSHOT_RISE_CH24_MAX        vars. 20   (24s değişim tavanı, %)
  SNAPSHOT_RISE_GAP_MIN         vars. 10   ("yeni geçiş" için sinyalsiz süre)
  SNAPSHOT_RISE_COOLDOWN_MIN    vars. 60   (sembol başına, açılış sonrası)
  SNAPSHOT_RISE_MIN_QUOTE_TRY   vars. 5e6  (24s TRY hacim tabanı)
  SNAPSHOT_RISE_MAX_SYMBOLS     vars. 24   (tarama başına en fazla sembol)
  SNAPSHOT_RISE_TARGET_PCT      vars. 2.0  (paper TP hedefi)
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

logger = logging.getLogger("scalper.snapshot_rise")

SOURCE = "snapshot_rise"
SCAN_INTERVAL_SEC = 60.0
KLINE_LIMIT = 60
MIN_BARS = 50
CONCURRENCY = 4

_LAST_HIGH_AT: dict[str, float] = {}
_LAST_OPEN_AT: dict[str, float] = {}
_WARMED = False
STATS: dict = {"scans": 0, "scored": 0, "high": 0, "signals": 0, "attempted": 0, "opened": 0,
               "blocked": {}, "last_scan": None, "last": None, "top": []}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return str(os.getenv("SNAPSHOT_RISE_ENABLED", "1")).strip().lower() not in {"0", "false", "no", "off", ""}


def min_score() -> float:
    return _env_float("SNAPSHOT_RISE_MIN_SCORE", 6.0)


def ch24_band() -> tuple[float, float]:
    return _env_float("SNAPSHOT_RISE_CH24_MIN", 5.0), _env_float("SNAPSHOT_RISE_CH24_MAX", 20.0)


def gap_sec() -> float:
    return max(0.0, _env_float("SNAPSHOT_RISE_GAP_MIN", 10.0) * 60.0)


def cooldown_sec() -> float:
    return max(0.0, _env_float("SNAPSHOT_RISE_COOLDOWN_MIN", 60.0) * 60.0)


# ---------------------------------------------------------------------------
# Skor (saf fonksiyonlar)
# ---------------------------------------------------------------------------
def _ema(values: list[float], period: int) -> float:
    k = 2.0 / (period + 1)
    e = values[0]
    for x in values[1:]:
        e = x * k + e * (1 - k)
    return e


def evaluate(symbol: str, klines: list, ch24: float) -> dict | None:
    """5 dk mumlardan (son mum açık/canlı) 4 alt skor. Yetersiz veri → None."""
    if not klines or len(klines) < MIN_BARS:
        return None
    try:
        close = [float(k[4]) for k in klines]
        high = [float(k[2]) for k in klines]
        vol = [float(k[5]) for k in klines]
    except (TypeError, ValueError, IndexError):
        return None
    price = close[-1]
    if price <= 0 or min(close[-MIN_BARS:]) <= 0:
        return None

    def ret(back: int) -> float:
        return (price / close[-1 - back] - 1) * 100

    r15, r1h, r4h = ret(3), ret(12), ret(48)
    ema20 = _ema(close, 20)
    dist_ema = (price / ema20 - 1) * 100 if ema20 > 0 else 0.0
    dist_high20 = (price / max(high[-20:]) - 1) * 100
    avg_vol = sum(vol[-21:-1]) / 20
    vol_ratio = vol[-1] / avg_vol if avg_vol > 0 else 0.0

    s_trend = (1 if dist_ema >= 5 else 2) if dist_ema > 0 else -1
    s_mom = {3: 2, 2: 1, 1: -1, 0: -2}[(r15 > 0) + (r1h > 0) + (r4h > 0)]
    s_high = 2 if dist_high20 > -2 else 1 if dist_high20 > -5 else 0 if dist_high20 > -8 else -1
    s_vol = 1 if vol_ratio > 1 else 0
    return {"symbol": symbol, "price": price, "ch24": float(ch24), "score": s_trend + s_mom + s_high + s_vol,
            "s_trend": s_trend, "s_mom": s_mom, "s_high": s_high, "s_vol": s_vol,
            "r15": r15, "r1h": r1h, "r4h": r4h, "dist_ema": dist_ema, "dist_high20": dist_high20,
            "vol_ratio": vol_ratio, "bar_ms": int(float(klines[-1][0]))}


def is_high(row: dict | None) -> bool:
    if not row:
        return False
    lo, hi = ch24_band()
    return row["score"] >= min_score() and lo <= row["ch24"] < hi


def pick_transitions(rows: list[dict], now: float | None = None) -> list[dict]:
    """Yüksek durumdaki satırlardan YENİ geçişleri seçer ve durumu günceller.

    İlk tarama yalnız durumu tohumlar (yeniden başlatmada o an yüksek olan her
    sembol birden açılmasın)."""
    global _WARMED
    now = time.time() if now is None else now
    out = []
    for row in rows:
        if not is_high(row):
            continue
        last = _LAST_HIGH_AT.get(row["symbol"])
        _LAST_HIGH_AT[row["symbol"]] = now
        if _WARMED and (last is None or now - last > gap_sec()):
            out.append(row)
    _WARMED = True
    return sorted(out, key=lambda r: r["score"], reverse=True)


# ---------------------------------------------------------------------------
# Veri
# ---------------------------------------------------------------------------
async def _universe() -> list[tuple[str, float]]:
    """24s değişimi bantta, hacmi tabanın üstünde TRY çiftleri (ch24 azalan)."""
    from app import binance_public

    lo, hi = ch24_band()
    floor = _env_float("SNAPSHOT_RISE_MIN_QUOTE_TRY", 5e6)
    out = []
    for t in await binance_public.ticker_24h() or []:
        sym = str(t.get("symbol") or "")
        if not sym.endswith("TRY"):
            continue
        try:
            ch = float(t.get("priceChangePercent") or 0)
            qv = float(t.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            continue
        if lo <= ch < hi and qv >= floor:
            out.append((sym, ch))
    out.sort(key=lambda x: x[1], reverse=True)
    return out[: max(1, int(_env_float("SNAPSHOT_RISE_MAX_SYMBOLS", 24)))]


async def scan_once() -> list[dict]:
    """Evreni bir kez puanlar; yeni geçiş satırlarını döndürür."""
    from app import binance_public

    universe = await _universe()
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(sym: str, ch: float):
        async with sem:
            try:
                return evaluate(sym, await binance_public.klines(sym, "5m", KLINE_LIMIT), ch)
            except Exception as exc:  # noqa: BLE001
                logger.debug("snapshot_rise %s puanlanamadı: %s", sym, exc)
                return None

    scored = [r for r in await asyncio.gather(*(one(s, c) for s, c in universe)) if r]
    STATS["scored"] = len(scored)
    STATS["high"] = sum(1 for r in scored if is_high(r))
    STATS["top"] = [{"symbol": r["symbol"], "score": r["score"], "ch24": round(r["ch24"], 2)}
                    for r in sorted(scored, key=lambda r: r["score"], reverse=True)[:5]]
    sig = pick_transitions(scored)
    STATS["signals"] += len(sig)
    return sig


# ---------------------------------------------------------------------------
# Paper
# ---------------------------------------------------------------------------
def build_envelope(row: dict) -> dict:
    sym = row["symbol"]
    price = float(row["price"])
    atr_pct = None
    try:
        from app.routers import auto_paper as _ap

        atr_pct = _ap._atr_pct_15m_cached(sym, price)
    except Exception:  # noqa: BLE001 — ATR yoksa çıkış planı varsayılan stopu kullanır
        atr_pct = None
    target = _env_float("SNAPSHOT_RISE_TARGET_PCT", 2.0)
    now = time.time()
    evidence = {"sources": [SOURCE], "ungated": True, "price": price, "atr_pct_15m": atr_pct, "detected_at": now,
                **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items() if k != "symbol"}}
    return {
        "symbol": sym,
        "title": f"📈 YÜKSELİR geçişi · skor {row['score']}/7 · {sym}",
        "message": f"24s %{row['ch24']:.1f} · 15dk %{row['r15']:.2f} · 1sa %{row['r1h']:.2f} · 4sa %{row['r4h']:.2f}",
        "tag": f"snapshot-rise-{sym}",
        "url": f"/symbol-analysis?symbol={sym}",
        "score": round(80.0 + 20.0 * row["score"] / 7.0, 1),
        "scan_evidence": evidence,
        "target_pct": target,
        "horizon_minutes": 60,
        "price": price,
        "source": SOURCE,
        "mode": SOURCE,
        "notification_key": f"sr:{sym}:{row['bar_ms']}",
        "detected_at": now,
        "sent_via_push": False,
        "push_skipped_reason": "snapshot_rise_no_push",
        "atr_pct": atr_pct,
    }


def _bump(reason: str) -> None:
    STATS["blocked"][reason] = STATS["blocked"].get(reason, 0) + 1


async def dispatch(rows: list[dict]) -> set[str]:
    """Geçiş satırları için kapısız paper açmayı dener. Hata fırlatmaz."""
    opened: set[str] = set()
    if not enabled():
        return opened
    from app.routers import auto_paper

    now = time.time()
    for row in rows or []:
        sym = row["symbol"]
        last = _LAST_OPEN_AT.get(sym)
        if last is not None and now - last < cooldown_sec():
            _bump("cooldown")
            continue
        STATS["attempted"] += 1
        try:
            result = await auto_paper.try_open_from_notification(build_envelope(row))
        except Exception as exc:  # noqa: BLE001
            logger.warning("snapshot_rise paper hatası (%s): %s", sym, exc)
            result = {"status": "blocked", "reason": "paper_error"}
        status = (result or {}).get("status")
        reason = (result or {}).get("reason") or ("opened" if status == "opened" else "paper_not_opened")
        STATS["last"] = {"symbol": sym, "score": row["score"], "status": status, "reason": reason, "at": now}
        if status == "opened":
            STATS["opened"] += 1
            _LAST_OPEN_AT[sym] = now
            opened.add(sym)
            logger.info("SNAPSHOT_RISE paper AÇILDI %s (skor %s, 24s %%%.1f)", sym, row["score"], row["ch24"])
        else:
            _bump(reason)
    return opened


async def run_background_loop() -> None:
    """Dakikada bir tarama + kapısız paper denemesi."""
    await asyncio.sleep(45)
    while True:
        started = time.time()
        try:
            if enabled():
                rows = await scan_once()
                STATS["scans"] += 1
                STATS["last_scan"] = started
                await dispatch(rows)
                try:
                    from app import metrics

                    metrics.beat("snapshot_rise_loop")
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("snapshot_rise_loop hata: %s", exc)
        await asyncio.sleep(max(5.0, SCAN_INTERVAL_SEC - (time.time() - started)))


def snapshot() -> dict:
    lo, hi = ch24_band()
    return {"enabled": enabled(), "ungated": True, "min_score": min_score(), "ch24_min": lo, "ch24_max": hi,
            "gap_min": gap_sec() / 60.0, "cooldown_min": cooldown_sec() / 60.0, "warmed": _WARMED,
            "tracked": len(_LAST_HIGH_AT), **{k: STATS[k] for k in STATS}}
