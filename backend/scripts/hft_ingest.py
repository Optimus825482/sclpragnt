#!/usr/bin/env python
"""HFT dakikalık sürücü özelliklerini veritabanına aktarır (tek seferlik indirme).

MANTIK: ham parquet büyük (order book ~1 MB/saat), ama bize gereken **dakikalık
özet**. Bir kez indirilir, özet DB'ye yazılır, ham dosya silinir. Sonraki tüm
araştırmalar DB'den okur → tekrar indirme yok, sunucuda hızlı.

TABLO: hft_minute_features (symbol, minute_ts) — satır/dakika, sembol başına
  2 saat ≈ 120 satır. 200 işlem ≈ 24 bin satır (birkaç MB).

KULLANIM:
  python scripts/hft_ingest.py --days 90 --limit 200 --workers 6
  python scripts/hft_ingest.py --loop 3600        # saatte bir yeni işlemleri tamamla
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hft_decay_probe as H  # noqa: E402
from exit_exhaustion_backtest import connect  # noqa: E402

DDL = """
create table if not exists hft_minute_features (
    symbol            text        not null,
    minute_ts         bigint      not null,
    qv                double precision,
    trades            integer,
    buy_qv            double precision,
    sell_qv           double precision,
    cvd               double precision,
    buy_ratio         double precision,
    big_net           double precision,
    depth_imbalance   double precision,
    depth_try         double precision,
    source_symbol     text,
    updated_at        timestamptz default now(),
    primary key (symbol, minute_ts)
);
create index if not exists hft_minute_features_sym_idx on hft_minute_features (symbol, minute_ts);
-- 2026-12-01: fiyat kolonları. `historical_candles`'da 1m mum olmadığı için
-- düzeltme/tepe etiketlemesi fiyatsız kalıyordu; fiyat artık AYNI trades
-- dosyasından üretilir (ek istek yok).
alter table hft_minute_features add column if not exists vwap double precision;
alter table hft_minute_features add column if not exists hi   double precision;
alter table hft_minute_features add column if not exists lo   double precision;
"""


def candidates(symbol: str) -> list[str]:
    """TRY paritesi yoksa taban/USDT paritesine düşer."""
    out = [symbol]
    if symbol.endswith("TRY"):
        base = symbol[:-3]
        out += [f"{base}USDT", f"{base}USDC"]
    else:
        out.append(symbol)
    return list(dict.fromkeys(out))


def coverage(conn, symbol: str, minute_from: int, minute_to: int) -> int:
    row = conn.execute(
        "select count(*) from hft_minute_features where symbol=%s and minute_ts between %s and %s",
        (symbol, minute_from, minute_to)).fetchone()
    return int(row[0] or 0)


def upsert(conn, symbol: str, src: str, df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    rows = []
    for minute, r in df.iterrows():
        rows.append((symbol, int(minute), _f(r.get("qv")), _i(r.get("n")),
                     _f(r.get("buy_qv")), _f(r.get("sell_qv")), _f(r.get("cvd")),
                     _f(r.get("buy_ratio")), _f(r.get("big_net")),
                     _f(r.get("depth_imbalance")), _f(r.get("depth_try")), src))
    with conn.cursor() as cur:
        cur.executemany(
            """insert into hft_minute_features
               (symbol, minute_ts, qv, trades, buy_qv, sell_qv, cvd, buy_ratio,
                big_net, depth_imbalance, depth_try, source_symbol, updated_at)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
               on conflict (symbol, minute_ts) do update set
                 qv=excluded.qv, trades=excluded.trades, buy_qv=excluded.buy_qv,
                 sell_qv=excluded.sell_qv, cvd=excluded.cvd, buy_ratio=excluded.buy_ratio,
                 big_net=excluded.big_net, depth_imbalance=excluded.depth_imbalance,
                 depth_try=excluded.depth_try, source_symbol=excluded.source_symbol,
                 updated_at=now()""",
            rows)
    conn.commit()
    return len(rows)


def _f(v):
    try:
        if v is None or pd.isna(v):
            return None
        return float(v)
    except Exception:
        return None


def _i(v):
    try:
        if v is None or pd.isna(v):
            return None
        return int(v)
    except Exception:
        return None


def process(conn, symbol: str, entry_ts: float, hours: int) -> tuple[str, int]:
    """Tek işlem için gerekli saatleri indirir, dakikalık özeti DB'ye yazar."""
    m_from = int(entry_ts) // 60
    m_to = m_from + hours * 60
    if coverage(conn, symbol, m_from, m_to) >= hours * 60 * 0.5:
        return "atlandı", 0
    for src in candidates(symbol):
        df = H.features(src, entry_ts, hours=hours)
        if df is None or df.empty:
            continue
        df = df[(df.index >= m_from) & (df.index <= m_to)]
        if df.empty:
            continue
        n = upsert(conn, symbol, src, df)
        return src, n
    return "veri yok", 0


def run_once(args) -> None:
    H.KEY = H.api_key()
    conn = connect()
    try:
        conn.execute(DDL)
        conn.commit()
        since = time.time() - args.days * 86400
        rows = conn.execute(
            """select symbol, entry_time from auto_paper_trades
               where status='closed' and entry_time >= %s and entry_price > 0
               order by entry_time desc""", (since,)).fetchall()
        if args.limit:
            rows = rows[: args.limit]
        print(f"islem={len(rows)} pencere={args.window_hours}s isci={args.workers}")
        done = skipped = missing = rows_written = 0
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = []
            for sym, et in rows:
                futs.append((sym, pool.submit(process, conn, sym, float(et), args.window_hours)))
            for sym, fut in futs:
                try:
                    src, n = fut.result()
                except Exception as exc:  # ağ hatası tek işlemi düşürsün
                    print(f"  HATA {sym}: {exc}")
                    continue
                if src == "atlandı":
                    skipped += 1
                elif src == "veri yok":
                    missing += 1
                else:
                    done += 1
                    rows_written += n
        print(f"bitti: yazilan={done} atlanan={skipped} veri_yok={missing} "
              f"satir={rows_written} sure={time.time() - t0:.0f}s")
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--window-hours", type=int, default=2)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--loop", type=int, default=0, help="saniye; verilirse sürekli çalışır")
    args = ap.parse_args()
    if args.loop:
        while True:
            try:
                run_once(args)
            except Exception as exc:
                print("tur hatası:", exc)
            time.sleep(args.loop)
    else:
        run_once(args)


if __name__ == "__main__":
    main()
