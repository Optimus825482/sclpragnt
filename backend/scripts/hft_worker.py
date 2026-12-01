#!/usr/bin/env python
"""HFT kuyruk işçisi — eksik veriyi PARALEL indirir, bitince OTOMATİK kalibre eder.

AKIŞ: `hft_backfill_queue` (panel/otomatik motor doldurur) → bu işçi saatlik
parquet dosyalarını paralel indirir, dakikalık sürücüleri `hft_minute_features`'a
yazar, ardından sembolün tepelerinden eşikleri kalibre eder ve sonucu
`exit_calibration_profiles` tablosuna yazar. Profil yazıldığı an canlı motor o
sembol için kalibre eşikleri kullanmaya başlar.

KULLANIM (sunucuda, pandas/pyarrow olan bir python ile):
  python scripts/hft_worker.py                 # kuyruk boşalana kadar çalış
  python scripts/hft_worker.py --once          # tek tur
  python scripts/hft_worker.py --loop 60       # sürekli çalış (60 sn arayla)

GEREKLİ: CRYPTOHFTDATA_API_KEY, DATABASE_URL
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hft_decay_probe as H  # noqa: E402
from exit_exhaustion_backtest import connect  # noqa: E402
from hft_calibrate_symbol import DRIVERS, GRID, find_tops, youden  # noqa: E402
from hft_ingest import DDL, upsert  # noqa: E402
from hft_ingest_symbol import one_hour  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.exit_signals import should_replace_profile  # noqa: E402

# Kalibrasyon için minimum örnek; altındaysa eşik seçilmez (yalnız fiyat).
MIN_TOPS = 12
# Tepe tanımı sırası: önce büyük hareketler (daha güvenilir), az örnek varsa küçült.
TOPS_PLAN = [(4.0, 2.0), (3.0, 1.5), (2.0, 1.0)]


def queue_rows(conn, limit: int = 1):
    return conn.execute(
        """select id, symbol, hours_from, hours_to from hft_backfill_queue
           where status='queued' order by id limit %s""", (limit,)).fetchall()


def claim(conn, row_id: int) -> bool:
    cur = conn.execute(
        """update hft_backfill_queue set status='running', attempts=attempts+1, updated_at=now()
           where id=%s and status='queued' returning id""", (row_id,))
    ok = cur.fetchone() is not None
    conn.commit()
    return ok


def finish(conn, row_id: int, status: str, detail: str) -> None:
    conn.execute(
        "update hft_backfill_queue set status=%s, detail=%s, updated_at=now() where id=%s",
        (status, detail[:400], row_id))
    conn.commit()


def ingest_range(conn, symbol: str, hours_from, hours_to, workers: int = 6) -> tuple[int, int]:
    """Verilen aralıktaki saatleri paralel indirir; (yazılan_saat, satır) döner."""
    t0 = hours_from.timestamp() if hasattr(hours_from, "timestamp") else float(hours_from)
    t1 = hours_to.timestamp() if hasattr(hours_to, "timestamp") else float(hours_to)
    hours = []
    cur = datetime.fromtimestamp(t0, timezone.utc)
    end = datetime.fromtimestamp(t1, timezone.utc)
    while cur < end:
        hours.append(cur.timestamp())
        cur += timedelta(hours=1)
    if not hours:
        return 0, 0
    written = rows = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(one_hour, conn, symbol, h) for h in hours]
        for f in futs:
            try:
                status, n = f.result()
            except Exception:
                continue
            if status == "yazıldı":
                written += 1
                rows += n
    return written, rows


def calibrate(conn, symbol: str, hours_from, hours_to) -> dict | None:
    """Sembolün kendi tepelerinden eşik seçer; profil sözlüğü döner."""
    t0 = hours_from.timestamp() if hasattr(hours_from, "timestamp") else float(hours_from)
    t1 = hours_to.timestamp() if hasattr(hours_to, "timestamp") else float(hours_to)
    px: dict[int, tuple] = {}
    for m, h, l, c in conn.execute(
        """select open_time/60000, high, low, close from historical_candles
           where timeframe='1m' and symbol=%s and open_time between %s and %s
           order by open_time""", (symbol, int(t0 * 1000), int(t1 * 1000))):
        px[int(m)] = (float(h), float(l), float(c))
    ft: dict[int, tuple] = {}
    for m, imb, cvd, br, bn in conn.execute(
        """select minute_ts, depth_imbalance, cvd, buy_ratio, big_net
           from hft_minute_features where symbol=%s and minute_ts between %s and %s""",
        (symbol, int(t0) // 60, int(t1) // 60)):
        ft[int(m)] = (imb, cvd, br, bn)
    if len(px) < 500 or len(ft) < 500:
        return None

    best = None
    for rise, drop in TOPS_PLAN:
        tops = find_tops(px, rise, drop)
        samples = {d: [] for d in DRIVERS}
        used = 0
        for m, h, _dd in tops:
            pre = [ft[k] for k in range(m - 5, m) if k in ft]
            base = [ft[k] for k in range(m - 30, m - 15) if k in ft]
            if len(pre) < 3 or len(base) < 8:
                continue
            used += 1
            for j, d in enumerate(DRIVERS):
                pv = [x[j] for x in pre if x[j] is not None]
                bv = [x[j] for x in base if x[j] is not None]
                if pv and bv:
                    samples[d].append((float(statistics.mean(pv)), 1))
                    samples[d].append((float(statistics.mean(bv)), 0))
        if used >= MIN_TOPS:
            best = {"rise": rise, "drop": drop, "tops": len(tops), "used": used, "samples": samples}
            break
    if best is None:
        return None

    drivers = []
    for d in DRIVERS:
        sm = best["samples"][d]
        npos = sum(1 for _, y in sm if y == 1)
        nneg = sum(1 for _, y in sm if y == 0)
        if npos < 15 or nneg < 15:
            continue
        tpr, fpr, j, thr = max((youden(sm, t) + (t,) for t in GRID[d]), key=lambda x: x[2])
        if j > 0.12:
            drivers.append({"name": d, "threshold": thr, "j": round(j, 3),
                            "tpr": round(tpr, 3), "fpr": round(fpr, 3)})
    drivers.sort(key=lambda x: -x["j"])
    return {
        "drivers": drivers,
        "n_tops": best["used"],
        "window": f"+{best['rise']:g}%/-{best['drop']:g}%",
        "note": ("surucu bulunamadi -> yalniz fiyat" if not drivers
                 else ", ".join(f"{d['name']}={d['threshold']:g} (J {d['j']:+.2f})" for d in drivers)),
    }


def existing_profile(conn, symbol: str) -> dict | None:
    row = conn.execute(
        'select drivers, n_tops, "window" from exit_calibration_profiles where symbol=%s',
        (symbol,)).fetchone()
    if not row:
        return None
    return {"drivers": row[0] or [], "n_tops": row[1], "window": row[2]}


def save_profile(conn, symbol: str, prof: dict) -> None:
    conn.execute(
        """insert into exit_calibration_profiles (symbol, drivers, n_tops, "window", note, source, updated_at)
           values (%s, %s::jsonb, %s, %s, %s, 'hft-worker', now())
           on conflict (symbol) do update set
             drivers=excluded.drivers, n_tops=excluded.n_tops, "window"=excluded."window",
             note=excluded.note, source=excluded.source, updated_at=now()""",
        (symbol, json.dumps(prof["drivers"]), prof["n_tops"], prof["window"], prof["note"]))
    conn.commit()


def process_one(conn, row) -> str:
    row_id, symbol, hours_from, hours_to = row
    if not claim(conn, row_id):
        return "atlandı"
    t0 = time.time()
    try:
        written, rows = ingest_range(conn, symbol, hours_from, hours_to)
        prof = calibrate(conn, symbol, hours_from, hours_to)
        if prof is None:
            finish(conn, row_id, "error", f"kalibrasyon icin yetersiz veri (saat={written}, satir={rows})")
            return "veri yok"
        old = existing_profile(conn, symbol)
        if not should_replace_profile(old, prof):
            finish(conn, row_id, "done",
                   f"mevcut profil korundu (eski {old.get('n_tops')} tepe / yeni {prof['n_tops']})")
            print(f"  {symbol}: mevcut profil daha iyi, korundu")
            return "korundu"
        save_profile(conn, symbol, prof)
        finish(conn, row_id, "done",
               f"{written} saat / {rows} satir · {len(prof['drivers'])} surucu · {prof['window']}")
        print(f"  {symbol}: {written} saat, {prof['note']} ({time.time() - t0:.0f}s)")
        return "bitti"
    except Exception as exc:  # noqa: BLE001
        finish(conn, row_id, "error", f"{type(exc).__name__}: {exc}")
        print(f"  {symbol}: HATA {exc}")
        return "hata"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, default=0, help="saniye; verilirse sürekli")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--max-rows", type=int, default=0)
    args = ap.parse_args()
    H.KEY = H.api_key()
    conn = connect()
    conn.execute(DDL)
    conn.commit()
    done = 0
    while True:
        rows = queue_rows(conn, 1)
        if not rows:
            if args.once or not args.loop:
                print("kuyruk bos")
                break
            time.sleep(args.loop)
            continue
        process_one(conn, rows[0])
        done += 1
        if args.max_rows and done >= args.max_rows:
            break
        if args.once:
            break
    conn.close()


if __name__ == "__main__":
    main()
