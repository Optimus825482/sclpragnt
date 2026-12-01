#!/usr/bin/env python
"""Tek sembolün HFT geçmişini toplu çeker → dakikalık sürücüler DB'ye.

FARK: `hft_ingest.py` paper işlem pencerelerini doldurur (az veri). Bu script
bir sembolün **istediğin tarih aralığını** saat saat indirir; özet çıkarır,
ham dosyayı **siler**. Böylece tek sembolde yüzlerce tepe olur ve eşikler
o sembolün kendi emir defteri geçmişinden kalibre edilir.

TABLO: hft_minute_features (hft_ingest ile aynı)
DİSK: ham dosya işlenir işlenmez silinir → 1 saat ≈ 1 MB, kalıcı kayıt yok.

KULLANIM:
  python scripts/hft_ingest_symbol.py --symbol ACETRY --start 2026-09-01 --end 2026-10-28
  python scripts/hft_ingest_symbol.py --symbol ACETRY --days 30 --workers 8
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hft_decay_probe as H  # noqa: E402
from exit_exhaustion_backtest import connect  # noqa: E402
from hft_ingest import DDL, upsert  # noqa: E402


def covered(conn, symbol: str, hour_start_min: int) -> bool:
    row = conn.execute(
        "select count(*) from hft_minute_features where symbol=%s and minute_ts between %s and %s",
        (symbol, hour_start_min, hour_start_min + 59)).fetchone()
    return int(row[0] or 0) >= 30


def one_hour(conn, symbol: str, ts: float) -> tuple[str, int]:
    """Tek saat: indir → dakikalık özet → DB → ham dosyayı sil."""
    d = datetime.fromtimestamp(ts, timezone.utc)
    date, hour = d.strftime("%Y-%m-%d"), d.hour
    m_from = int(ts) // 60
    if covered(conn, symbol, m_from):
        return "atlandı", 0
    tp = H.fetch(date, hour, symbol, "trades")
    if tp is None:
        return "islem yok", 0
    try:
        mt = H.minute_trades(tp)
    except Exception:
        return "bozuk işlem dosyası", 0
    op = H.fetch(date, hour, symbol, "orderbook")
    if op is not None:
        try:
            md = H.minute_depth(op)
            if md is not None and not md.empty:
                mt = mt.join(md[["depth_imbalance", "depth_try"]], how="outer")
        except Exception:
            pass
        try:
            op.unlink()
        except OSError:
            pass
    try:
        tp.unlink()
    except OSError:
        pass
    mt = mt[(mt.index >= m_from) & (mt.index <= m_from + 59)]
    if mt.empty:
        return "boş", 0
    return "yazıldı", upsert(conn, symbol, symbol, mt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--start", default=None, help="YYYY-MM-DD (UTC)")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (UTC, dahil değil)")
    ap.add_argument("--days", type=int, default=0, help="--start yoksa: son N gün")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--max-hours", type=int, default=0)
    args = ap.parse_args()

    sym = args.symbol.upper()
    H.KEY = H.api_key()
    if args.start:
        t0 = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        t1 = (datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
              if args.end else datetime.now(timezone.utc))
    else:
        days = args.days or 30
        t1 = datetime.now(timezone.utc) - timedelta(hours=2)
        t0 = t1 - timedelta(days=days)
    hours = []
    cur = t0
    while cur < t1:
        hours.append(cur.timestamp())
        cur += timedelta(hours=1)
    if args.max_hours:
        hours = hours[: args.max_hours]
    print(f"{sym}: {len(hours)} saat ({t0.date()} -> {t1.date()}) | isci {args.workers}")

    conn = connect()
    conn.execute(DDL)
    conn.commit()
    stats = {"yazıldı": 0, "atlandı": 0, "islem yok": 0, "boş": 0, "bozuk işlem dosyası": 0}
    rows = 0
    t_start = time.time()
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [(h, pool.submit(one_hour, conn, sym, h)) for h in hours]
            for i, (h, fut) in enumerate(futs, 1):
                try:
                    status, n = fut.result()
                except Exception as exc:
                    status, n = f"hata: {exc}", 0
                stats[status] = stats.get(status, 0) + 1
                rows += n
                if i % 50 == 0 or i == len(futs):
                    el = time.time() - t_start
                    rate = i / el * 60 if el else 0
                    eta = (len(futs) - i) / max(rate, 0.01)
                    print(f"  {i}/{len(futs)} | satir {rows:,} | {rate:.1f} saat/dk | ETA {eta:.0f} dk | {stats}")
    finally:
        conn.close()
    print(f"bitti: {stats} | toplam satir {rows:,} | sure {(time.time() - t_start) / 60:.1f} dk")


if __name__ == "__main__":
    main()
