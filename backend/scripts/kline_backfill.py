#!/usr/bin/env python3
"""Binance TR'den 1m mum çeker ve `historical_candles`'a yazar (işçi için).

NEDEN (2026-12-01): düzeltme/tepe etiketlemesi **1m fiyat** ister. Sunucuda
`historical_candles`'ta ilgili semboller için 1m veri yoktu; HFT ücretsiz
katmanından 30 gün geriye indirme ise 404 dönüyor (eski saatler verilmiyor).
Binance TR'nin public kline ucu ise güvenilir, hızlı ve ağırlığı düşük
(1000 mum/istek → 30 gün ≈ 43 istek).

KULLANIM (işçi içinden): `backfill_symbol(conn, "BMTTRY", days=30)`
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

logger = logging.getLogger("scalper.kline_backfill")

# Binance TR public REST host'u `api.binance.me` (uygulamanın kendi istemcisi de
# bunu kullanır). `api.binance.tr` YANLIŞ: yanıt vermiyor/boş dönüyor.
BASE = "https://api.binance.me"
PATH = "/api/v3/klines"
TIMEOUT = 20
MAX_REQ = 400          # sembol başına istek üst sınırı (sonsuz döngü koruması)


def _get(symbol: str, interval: str, end_ms: int | None, limit: int = 1000) -> list:
    params = {"symbol": symbol, "interval": interval, "limit": str(limit)}
    if end_ms:
        params["endTime"] = str(int(end_ms))
    url = f"{BASE}{PATH}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "scalper-kline-backfill/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_range(symbol: str, days: int = 30, interval: str = "1m") -> list[tuple]:
    """[şimdi-days, şimdi] aralığındaki mumları eskiden yeniye döndürür."""
    horizon_ms = int((time.time() - days * 86400) * 1000)
    out: list[tuple] = []
    end_ms: int | None = None
    for _ in range(MAX_REQ):
        try:
            rows = _get(symbol, interval, end_ms)
        except Exception as exc:  # noqa: BLE001
            logger.info("kline %s: istek hatasi (%s)", symbol, exc)
            break
        if not isinstance(rows, list) or not rows:
            break
        for r in rows:
            try:
                out.append((
                    int(r[0]), int(r[6]), float(r[1]), float(r[2]),
                    float(r[3]), float(r[4]), float(r[5]), float(r[7] or 0),
                    int(r[8] or 0),
                ))
            except (TypeError, ValueError, IndexError):
                continue
        first = int(rows[0][0])
        if len(out) % 10000 < 1000:      # her ~10 bin mumda ilerleme satırı
            logger.info("kline %s: %s mum toplandi", symbol, len(out))
        if first <= horizon_ms or len(rows) < 2:
            break
        end_ms = first - 1        # geriye doğru
        time.sleep(0.12)          # ağırlık dostu
    out.sort(key=lambda x: x[0])
    return [r for r in out if r[0] >= horizon_ms]


def store_candles(conn, symbol: str, rows: list[tuple], timeframe: str = "1m") -> int:
    """`historical_candles`'a yaz (var olanı atla)."""
    if not rows:
        return 0
    now = time.time()
    payload = [(symbol, timeframe, r[0], r[1], r[2], r[3], r[4], r[5], r[6],
                r[7], r[8], "binance_tr_public", now) for r in rows]
    with conn.cursor() as cur:
        cur.executemany(
            """insert into historical_candles
               (symbol, timeframe, open_time, close_time, open, high, low, close,
                volume, quote_volume, trade_count, source, fetched_at)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (symbol, timeframe, open_time) do nothing""",
            payload)
    conn.commit()
    return len(payload)


def backfill_symbol(conn, symbol: str, days: int = 30, interval: str = "1m") -> tuple[int, str]:
    """Sembolün 1m mumlarını çek + yaz. (yazılan_mum, not) döndürür."""
    t0 = time.time()
    rows = fetch_range(symbol, days, interval)
    if not rows:
        return 0, "mum gelmedi"
    yazilan = store_candles(conn, symbol, rows, interval)
    ilk = datetime.fromtimestamp(rows[0][0] / 1000, timezone.utc).strftime("%Y-%m-%d")
    son = datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc).strftime("%Y-%m-%d")
    return yazilan, f"{ilk}..{son} · {len(rows)} mum · {time.time() - t0:.1f} sn"
