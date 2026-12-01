"""Gömülü (inline) HFT işçisi — backend içinde otomatik çalışır, pandas gerekmez.

NEDEN: kullanıcı gerçek hesabında alım yaptığında eksik HFT verisinin **elle
kurulum yapılmadan** tamamlanmasını ve bitince otomatik kalibre edilmesini
istiyor. Sunucuda ayrı bir servis/pip kurulumu istemiyoruz.

NASIL: `pyarrow` yeterli (pandas yok). Saatlik parquet indirilir, sürücüler
saf Python sözlükleriyle dakikaya indirgenir, `hft_minute_features`'a yazılır,
ardından sembolün tepelerinden eşikler seçilip `exit_calibration_profiles`'a
yazılır. `pyarrow` yoksa işçi tek satır uyarı basıp sessizce devre dışı kalır
(sistem çalışmaya devam eder).

KAPATMA: `HFT_INLINE_WORKER=false`. Öncelik sırası: kuyruk → iş → boşsa uyku.
"""

from __future__ import annotations

import json
import logging
import os
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import hft_labeling
from app.env_num import env_int, env_num

logger = logging.getLogger("scalper.hft_inline")

BASE = "https://api.cryptohftdata.com/v1"
CACHE_DIR = Path(os.getenv("HFT_CACHE", "/tmp/hftcache"))
MIN_TOPS = 12
#: Anahtar yokken istekler arası bekleme (60 istek/dk sınırının altında kalmak için).
FREE_TIER_GAP_SEC = env_num("HFT_FREE_TIER_GAP_SEC", 1.1)
#: Veri yetersizliğinden profil üretilemeyen sembolü ne kadar süre atla (sn).
#: 2026-12-01: BMTTRY için 45 sn'de bir aynı uyarı basılıyordu (log spam +
#: gereksiz sorgu). Atlama, log gürültüsünü ve sorgu yükünü keser.
HEAL_RETRY_SEC = env_num("HFT_HEAL_RETRY_SEC", 1800.0)
_HEAL_SKIP: dict[str, float] = {}
#: Fiyatı (vwap) olmayan sembolleri yeniden indirmek için pencere (gün).
#: 30 gün → 14 gün: etiketleme için fazlasıyla yeterli (olaylar 3 dakikada bir
#: taranıyor), Binance TR kline isteği sayısı yarıya iner (~43 → ~21 istek).
PRICE_BACKFILL_DAYS = env_int("HFT_PRICE_BACKFILL_DAYS", 14)
# 2026-12-01: ayni sembolu kac saatte bir yeniden denemeli (sonsuz dongu kilidi).
PRICE_BACKFILL_RETRY_HOURS = env_num("HFT_PRICE_BACKFILL_RETRY_HOURS", 6.0)
TOPS_PLAN = [(4.0, 2.0), (3.0, 1.5), (2.0, 1.0)]
DRIVERS = ["depth_imbalance", "cvd", "buy_ratio", "big_net"]
GRID = {
    "depth_imbalance": [-0.50, -0.40, -0.35, -0.30, -0.25, -0.20, -0.15, -0.10, -0.05, 0.0, 0.10],
    "cvd": [-100000, -50000, -20000, -10000, -5000, -2000, 0, 2000, 5000],
    "buy_ratio": [0.25, 0.30, 0.35, 0.40, 0.45, 0.48, 0.50, 0.55, 0.60],
    "big_net": [-200000, -100000, -50000, -20000, -5000, 0, 5000, 20000],
}

try:  # pyarrow opsiyonel: yoksa işçi devre dışı
    import pyarrow.parquet as pq  # type: ignore
    PYARROW_OK = True
except Exception:  # noqa: BLE001
    PYARROW_OK = False


def api_key() -> str:
    key = os.getenv("CRYPTOHFTDATA_API_KEY", "")
    if key:
        return key
    for path in (Path("/app/.env"), Path(__file__).resolve().parents[1] / ".env"):
        try:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("CRYPTOHFTDATA_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            continue
    return ""


# ---------------------------------------------------------------------------
# İndirme (doğrulamalı, atomik)
# ---------------------------------------------------------------------------
def _parquet_ok(path: Path) -> bool:
    try:
        if path.stat().st_size < 1024:
            return False
        with path.open("rb") as fh:
            return fh.read(4) == b"PAR1"
    except OSError:
        return False


def fetch(date: str, hour: int, symbol: str, kind: str) -> Path | None:
    key = api_key()
    if not key:
        return None
    path = CACHE_DIR / f"{date}_{hour:02d}_{symbol}_{kind}.parquet"
    if path.exists():
        if _parquet_ok(path):
            return path
        try:
            path.unlink()
        except OSError:
            return None
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    rel = f"binance_spot/{date}/{hour:02d}/{symbol}_{kind}.parquet"
    url = f"{BASE}/download?api_key={key}&file={urllib.parse.quote(rel)}"
    for attempt in range(2):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                data = r.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if attempt == 1:
                return None
            continue
        except Exception:
            if attempt == 1:
                return None
            continue
        if len(data) < 1024 or data[:4] != b"PAR1":
            if attempt == 1:
                return None
            continue
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            return None
        return path
    return None


# ---------------------------------------------------------------------------
# Parquet → dakikalık sürücüler (pandas'sız)
# ---------------------------------------------------------------------------
def minute_features(trades_path: Path, book_path: Path | None) -> dict[int, dict]:
    """Tek saatlik dosyadan {dakika: {qv, trades, buy_qv, sell_qv, cvd, buy_ratio,
    big_net, depth_imbalance}} üretir."""
    t = pq.read_table(trades_path, columns=["price", "quantity", "trade_time", "is_buyer_maker"])
    prices = t.column("price").to_pylist()
    qtys = t.column("quantity").to_pylist()
    times = t.column("trade_time").to_pylist()
    makers = t.column("is_buyer_maker").to_pylist()
    notionals = []
    for p, q in zip(prices, qtys):
        try:
            notionals.append(float(p) * float(q))
        except (TypeError, ValueError):
            notionals.append(0.0)
    big_thr = statistics.quantiles(notionals, n=100)[98] if len(notionals) > 200 else float("inf")
    out: dict[int, dict] = defaultdict(lambda: {"qv": 0.0, "trades": 0, "buy_qv": 0.0,
                                                "sell_qv": 0.0, "big_buy": 0.0, "big_sell": 0.0,
                                                "base_qty": 0.0, "hi": None, "lo": None})
    for n, ts, maker, p, q in zip(notionals, times, makers, prices, qtys):
        m = int(ts) // 60_000
        row = out[m]
        row["qv"] += n
        row["trades"] += 1
        # 2026-12-01: fiyat verisi (historical_candles boş olabildiği için) AYNI
        # dosyadan üretilir → düzeltme/tepe etiketlemesi ek istek gerektirmez.
        try:
            pxf = float(p)
            qtyf = float(q)
        except (TypeError, ValueError):
            pxf = qtyf = None
        if pxf is not None and qtyf is not None:
            row["base_qty"] += qtyf
            row["hi"] = pxf if row["hi"] is None else max(row["hi"], pxf)
            row["lo"] = pxf if row["lo"] is None else min(row["lo"], pxf)
        if maker:                    # is_buyer_maker True → agresör SATICI
            row["sell_qv"] += n
            if n >= big_thr:
                row["big_sell"] += n
        else:                        # agresör ALICI
            row["buy_qv"] += n
            if n >= big_thr:
                row["big_buy"] += n
    for row in out.values():
        bq = row.pop("base_qty", 0.0) or 0.0
        row["vwap"] = (row["qv"] / bq) if bq > 0 else None
        row["cvd"] = row["buy_qv"] - row["sell_qv"]
        row["buy_ratio"] = (row["buy_qv"] / row["qv"]) if row["qv"] else None
        row["big_net"] = row["big_buy"] - row["big_sell"]

    if book_path is not None:
        try:
            b = pq.read_table(book_path, columns=["event_time", "event_type", "side", "price", "quantity"])
            ets = b.column("event_time").to_pylist()
            types = b.column("event_type").to_pylist()
            sides = b.column("side").to_pylist()
            bprices = b.column("price").to_pylist()
            bqtys = b.column("quantity").to_pylist()
            bids: dict[float, float] = {}
            asks: dict[float, float] = {}
            cur_min = None
            for et, typ, side, px, qty in zip(ets, types, sides, bprices, bqtys):
                m = int(et) // 60_000
                if cur_min is not None and m != cur_min:
                    out[cur_min]["depth_imbalance"] = _imbalance(bids, asks)
                cur_min = m
                try:
                    px = float(px)
                    qty = float(qty)
                except (TypeError, ValueError):
                    continue
                book = bids if side == "bid" else asks
                if qty == 0:
                    book.pop(px, None)
                else:
                    book[px] = qty
            if cur_min is not None:
                out[cur_min]["depth_imbalance"] = _imbalance(bids, asks)
        except Exception as exc:  # noqa: BLE001
            logger.debug("orderbook okunamadi (%s): %s", book_path.name, exc)
    return dict(out)


def _imbalance(bids: dict[float, float], asks: dict[float, float], levels: int = 5) -> float | None:
    b = sorted(bids.items(), reverse=True)[:levels]
    a = sorted(asks.items())[:levels]
    bnot = sum(p * q for p, q in b)
    anot = sum(p * q for p, q in a)
    tot = bnot + anot
    return (bnot - anot) / tot if tot > 0 else None


def store(conn, symbol: str, source: str, rows: dict[int, dict]) -> int:
    if not rows:
        return 0
    payload = [
        (symbol, int(m), r.get("qv"), int(r.get("trades") or 0), r.get("buy_qv"), r.get("sell_qv"),
         r.get("cvd"), r.get("buy_ratio"), r.get("big_net"), r.get("depth_imbalance"), source,
         r.get("vwap"), r.get("hi"), r.get("lo"))
        for m, r in rows.items()
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """insert into hft_minute_features
               (symbol, minute_ts, qv, trades, buy_qv, sell_qv, cvd, buy_ratio, big_net,
                depth_imbalance, source_symbol, vwap, hi, lo, updated_at)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
               on conflict (symbol, minute_ts) do update set
                 qv=excluded.qv, trades=excluded.trades, buy_qv=excluded.buy_qv,
                 sell_qv=excluded.sell_qv, cvd=excluded.cvd, buy_ratio=excluded.buy_ratio,
                 big_net=excluded.big_net, depth_imbalance=excluded.depth_imbalance,
                 source_symbol=excluded.source_symbol, vwap=excluded.vwap,
                 hi=excluded.hi, lo=excluded.lo, updated_at=now()""",
            payload)
    conn.commit()
    return len(payload)


def ingest_symbol(conn, symbol: str, t0: float, t1: float,
                  want_orderbook: bool = True,
                  require_vwap: bool = False) -> tuple[int, int]:
    """Aralıktaki saatleri indirir; (yazılan_saat, satır) döner.

    `want_orderbook=False`: yalnız trades dosyası indirilir (fiyat + akış).
    Fiyat backfill'inde emir defteri gereksizdir ve indirme süresini YARILAR
    (ücretsiz katmanda sembol başına ~25 dk yerine ~13 dk).
    """
    written = rows = 0
    cur = datetime.fromtimestamp(t0, timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = datetime.fromtimestamp(t1, timezone.utc)
    while cur < end:
        date, hour = cur.strftime("%Y-%m-%d"), cur.hour
        m_from = int(cur.timestamp()) // 60
        # 2026-12-01 HATA: yalnız "veri var mı" bakılıyordu. Eski satırlarda
        # vwap BOŞ olduğu için fiyat backfill'i TÜM saatleri atlıyor ve hiçbir
        # şey indirmiyordu (queue detail: 'saat=0, satir=0'). Fiyat isteniyorsa
        # ölçüt "vwap DOLU dakika sayısı" olmalı.
        if require_vwap:
            have = conn.execute(
                """select count(*) from hft_minute_features
                   where symbol=%s and minute_ts between %s and %s and vwap is not null""",
                (symbol, m_from, m_from + 58)).fetchone()[0]
        else:
            have = conn.execute(
                "select count(*) from hft_minute_features where symbol=%s and minute_ts between %s and %s",
                (symbol, m_from, m_from + 58)).fetchone()[0]
        if int(have or 0) >= 30:
            cur += timedelta(hours=1)
            continue
        # Ücretsiz katman (anahtar yok) IP başına 60 istek/dk ile sınırlı.
        # Saatlik indirmeler sıralı olduğundan basit bir aralık yeterlidir.
        if not api_key():
            time.sleep(FREE_TIER_GAP_SEC)
        tp = fetch(date, hour, symbol, "trades")
        if tp is None:                     # parite yok → USDT'ye düş
            alt = symbol[:-3] + "USDT" if symbol.endswith("TRY") else None
            if alt:
                tp = fetch(date, hour, alt, "trades")
                symbol_src = alt
            else:
                symbol_src = symbol
            if tp is None:
                cur += timedelta(hours=1)
                continue
        else:
            symbol_src = symbol
        op = fetch(date, hour, symbol_src, "orderbook") if want_orderbook else None
        try:
            feats = minute_features(tp, op)
        except Exception as exc:  # noqa: BLE001
            logger.debug("%s %s: ozet cikarilamadi (%s)", symbol, hour, exc)
            feats = {}
        finally:
            for p in (tp, op):
                try:
                    if p is not None:
                        p.unlink()
                except OSError:
                    pass
        feats = {m: r for m, r in feats.items() if m_from <= m <= m_from + 59}
        if feats:
            written += 1
            rows += store(conn, symbol, symbol_src, feats)
        cur += timedelta(hours=1)
    return written, rows


# ---------------------------------------------------------------------------
# Kalibrasyon (saf Python)
# ---------------------------------------------------------------------------
def find_tops(px: dict[int, tuple], rise_pct: float, drop_pct: float,
              look: int = 30, after: int = 15) -> list[tuple[int, float]]:
    ms = sorted(px)
    tops = []
    for i in range(look, len(ms) - after, 5):
        m = ms[i]
        h = px[m][0]
        prev = [px[x] for x in ms[i - look:i]]
        if not prev:
            continue
        lo = min(p[1] for p in prev)
        if (h / lo - 1) * 100 < rise_pct or h < max(p[0] for p in prev):
            continue
        nxt = [px[x] for x in ms[i + 1:i + 1 + after]]
        if not nxt:
            continue
        if (h - min(p[1] for p in nxt)) / h * 100 < drop_pct:
            continue
        tops.append((m, h))
    return tops


def youden(samples: list[tuple[float, int]], thr: float) -> tuple[float, float, float]:
    pos = [v for v, y in samples if y == 1]
    neg = [v for v, y in samples if y == 0]
    if not pos or not neg:
        return (0.0, 0.0, 0.0)
    tp = sum(1 for v, y in samples if y == 1 and v < thr) / len(pos)
    fp = sum(1 for v, y in samples if y == 0 and v < thr) / len(neg)
    return (tp, fp, tp - fp)


def calibrate(conn, symbol: str, t0: float, t1: float) -> dict | None:
    px: dict[int, tuple] = {}
    for m, h, low, c in conn.execute(
        """select open_time/60000, high, low, close from historical_candles
           where timeframe='1m' and symbol=%s and open_time between %s and %s
           order by open_time""", (symbol, int(t0 * 1000), int(t1 * 1000))):
        px[int(m)] = (float(h), float(low), float(c))
    ft: dict[int, tuple] = {}
    for m, imb, cvd, br, bn in conn.execute(
        """select minute_ts, depth_imbalance, cvd, buy_ratio, big_net
           from hft_minute_features where symbol=%s and minute_ts between %s and %s""",
        (symbol, int(t0) // 60, int(t1) // 60)):
        ft[int(m)] = (imb, cvd, br, bn)
    if len(px) < 400 or len(ft) < 400:
        logger.info(
            "hft worker: %s icin davranis verisi az (1m mum=%s, hft dk=%s) — "
            "fiyat verisi yoksa etiketleme yapilamaz", symbol, len(px), len(ft))
        return None

    best = None
    for rise, drop in TOPS_PLAN:
        tops = find_tops(px, rise, drop)
        samples: dict[str, list[tuple[float, int]]] = {d: [] for d in DRIVERS}
        used = 0
        for m, _h in tops:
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
            best = {"rise": rise, "drop": drop, "used": used, "samples": samples}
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
    return {"drivers": drivers, "n_tops": best["used"],
            "window": f"+{best['rise']:g}%/-{best['drop']:g}%",
            "note": ("surucu bulunamadi -> yalniz fiyat" if not drivers else
                     ", ".join(f"{d['name']}={d['threshold']:g} (J {d['j']:+.2f})" for d in drivers))}


def _existing(conn, symbol: str) -> dict | None:
    row = conn.execute(
        'select drivers, n_tops, "window" from exit_calibration_profiles where symbol=%s',
        (symbol,)).fetchone()
    if not row:
        return None
    return {"drivers": row[0] or [], "n_tops": row[1], "window": row[2]}


def save_profile(conn, symbol: str, prof: dict, behavior: dict | None = None) -> None:
    conn.execute(
        """insert into exit_calibration_profiles
             (symbol, drivers, n_tops, "window", note, source, behavior, updated_at)
           values (%s, %s::jsonb, %s, %s, %s, 'inline-worker', %s::jsonb, now())
           on conflict (symbol) do update set
             drivers=excluded.drivers, n_tops=excluded.n_tops, "window"=excluded."window",
             note=excluded.note, source=excluded.source, behavior=excluded.behavior,
             updated_at=now()""",
        (symbol, json.dumps(prof["drivers"]), prof["n_tops"], prof["window"], prof["note"],
         json.dumps(behavior) if behavior else None))
    conn.commit()


def behavior_profile(conn, symbol: str, t0: float, t1: float) -> dict | None:
    """Düzeltme/tepe etiketlemesinden sembol davranış profili (arka plan)."""
    px: dict[int, tuple] = {}
    for m, h, l, c in conn.execute(
        """select open_time/60000, high, low, close from historical_candles
           where timeframe='1m' and symbol=%s and open_time between %s and %s
           order by open_time""", (symbol, int(t0 * 1000), int(t1 * 1000))):
        px[int(m)] = (float(h), float(l), float(c))
    ft: dict[int, tuple] = {}
    for m, imb, cvd, br, bn, qv, vwap, hi, lo in conn.execute(
        """select minute_ts, depth_imbalance, cvd, buy_ratio, big_net, qv, vwap, hi, lo
           from hft_minute_features where symbol=%s and minute_ts between %s and %s""",
        (symbol, int(t0) // 60, int(t1) // 60)):
        ft[int(m)] = (imb, cvd, br, bn, qv)
        # MUM YOKSA: hft tablosundaki fiyattan (vwap/hi/lo) mum üret.
        if int(m) not in px and vwap is not None:
            hi_f = float(hi) if hi is not None else float(vwap)
            lo_f = float(lo) if lo is not None else float(vwap)
            px[int(m)] = (hi_f, lo_f, float(vwap))
    # 2026-12-01 (canlı sonsuz döngü): burada `ft >= 400` şartı vardı; AMPTRY
    # gibi HFT sürücü verisi eski/seyrek sembollerde (hft dk=116) fiyat 20160
    # mum olmasına rağmen davranış profili HİÇ üretilmiyordu. Etiketleme
    # FİYAT ile yapılır (sürücüler opsiyonel) → yalnız fiyat aranır.
    if len(px) < 400:
        logger.info(
            "hft worker: %s icin davranis verisi az (1m mum=%s, hft dk=%s) — "
            "fiyat verisi yoksa etiketleme yapilamaz", symbol, len(px), len(ft))
        return None
    if len(ft) < 400:
        logger.info("hft worker: %s davranis FIYAT ile etiketleniyor "
                    "(surucu dk=%s, yetersiz)", symbol, len(ft))
    events = hft_labeling.detect_events(px, ft)
    return hft_labeling.build_behavior_profile(events)


def behavior_from_rows(conn, symbol: str, rows: list[tuple]) -> dict | None:
    """Elde TUTULAN mumlardan davranış profili üret (DB'ye bağımlı değil).

    NEDEN (2026-12-01): `historical_candles` + retention + vwap kolonu zinciri
    kırılgan; kline verisi yazılsa bile profil üretilemiyordu. Burada mumlar
    doğrudan `hft_labeling`'e verilir; sürücüler `hft_minute_features`'tan gelir.

    rows: (open_ms, close_ms, open, high, low, close, volume, quote_volume, trades)
    """
    if not rows or len(rows) < 500:
        return None
    px: dict[int, tuple] = {}
    for r in rows:
        try:
            px[int(r[0]) // 60_000] = (float(r[3]), float(r[4]), float(r[5]))
        except (TypeError, ValueError, IndexError):
            continue
    if len(px) < 500:
        return None
    t0 = min(px) * 60
    t1 = max(px) * 60 + 60
    ft: dict[int, tuple] = {}
    try:
        for m, imb, cvd, br, bn, qv in conn.execute(
            """select minute_ts, depth_imbalance, cvd, buy_ratio, big_net, qv
               from hft_minute_features where symbol=%s and minute_ts between %s and %s""",
            (symbol, int(t0) // 60, int(t1) // 60)):
            ft[int(m)] = (imb, cvd, br, bn, qv)
    except Exception as exc:  # noqa: BLE001
        logger.debug("%s: hft ozellikleri okunamadi (%s)", symbol, exc)
    # Sürücü verisi seyrekse de etiketlenir (yalnız fiyat) — bkz. hft_labeling.
    events = hft_labeling.detect_events(px, ft)
    if not events:
        logger.info("hft worker: %s icin olay bulunamadi (mum=%s, hft dk=%s)",
                    symbol, len(px), len(ft))
        return None
    return hft_labeling.build_behavior_profile(events)


def save_behavior_only(conn, symbol: str, behave: dict) -> None:
    """Sürücü profili üretilemediğinde yalnız davranış profilini yaz."""
    conn.execute(
        """insert into exit_calibration_profiles
             (symbol, drivers, n_tops, "window", note, source, behavior, updated_at)
           values (%s, '[]'::jsonb, %s, '60d', 'davranis-only', 'hft-worker',
                   %s::jsonb, now())
           on conflict (symbol) do update set
             behavior=excluded.behavior, n_tops=excluded.n_tops, updated_at=now()""",
        (symbol, int(behave.get("events") or 0), json.dumps(behave)))
    conn.commit()
    logger.info("hft worker: davranis profili tamamlandi - %s", symbol)


def process_row(conn, symbol: str, t0: float, t1: float,
                want_orderbook: bool = True,
                require_vwap: bool = False,
                skip_ingest: bool = False) -> tuple[str, str]:
    """Kuyruk satırını işler.

    `skip_ingest=True`: HFT indirmesi YAPILMAZ; yalnız kalibrasyon + davranış
    profili üretilir. Fiyat başka kaynaktan (Binance TR 1m mumları) geldiyse
    ücretsiz katmanda 30 günlük parquet indirmeye gerek yoktur.
    """
    if skip_ingest:
        written, rows = 0, 0
    else:
        written, rows = ingest_symbol(conn, symbol, t0, t1, want_orderbook, require_vwap)
    prof = calibrate(conn, symbol, t0, t1)
    if prof is None:
        # 2026-12-01: SÜRÜCÜ kalibrasyonu başarısız olsa bile DAVRANIŞ profili
        # (düzeltme/tepe eşiği) üretilebilir — panelin "Kalibrasyon hazır"
        # saydığı şey odur. Eskiden burada erken dönülüyordu ve fiyat/kline
        # başarıyla gelse bile profiller tabloya HİÇ yazılmıyordu.
        behave = behavior_profile(conn, symbol, t0, t1)
        if behave:
            save_behavior_only(conn, symbol, behave)
            tepe = behave.get("base_tepe_orani")
            esik = behave.get("best_retreat_pct")
            # 2026-12-01: eşik None dönebilir ("hiçbir eşikte tutmak kaybettirmiyor")
            # → "tepe %None" yerine okunur metin.
            return "done", (
                f"sürücü yok · davranış: tepe "
                f"{('%' + str(round(tepe, 1))) if tepe is not None else '-'} · "
                f"eşik {('%' + str(round(esik, 1))) if esik is not None else 'yok'} · "
                f"{behave.get('events') or 0} olay (saat={written}, satir={rows})")
        # 2026-12-01 (canlı: 17 `error` satırı): fiyat VAR ama etiketlenecek
        # olay (≥%2 yükseliş + geri çekilme) YOKSA bu bir HATA değil, ölçülmüş
        # bir sonuçtur ("bu sembolde tepe/düzeltme olayı oluşmadı"). `error`
        # yazmak kuyruğu kirletiyor ve gerçek arızaları gizliyordu.
        px_n = 0
        try:
            px_n = int(conn.execute(
                """select count(*) from historical_candles
                   where timeframe='1m' and symbol=%s and open_time between %s and %s""",
                (symbol, int(t0 * 1000), int(t1 * 1000))).fetchone()[0] or 0)
        except Exception:  # noqa: BLE001
            px_n = 0
        if px_n >= 400:
            return "done", (f"olay yok · 1m mum={px_n} · etiketlenecek tepe/düzeltme "
                            f"olayı oluşmadı (saat={written}, satir={rows})")
        return "error", (f"fiyat yok · kalibrasyon icin yetersiz veri "
                         f"(saat={written}, satir={rows}, 1m mum={px_n})")
    from app.exit_signals import should_replace_profile
    old = _existing(conn, symbol)
    behave = behavior_profile(conn, symbol, t0, t1)
    if not should_replace_profile(old, prof):
        if behave:
            conn.execute(
                "update exit_calibration_profiles set behavior=%s::jsonb, updated_at=now() where symbol=%s",
                (json.dumps(behave), symbol))
            conn.commit()
        return "done", f"mevcut surucu profili korundu (eski {(old or {}).get('n_tops')} / yeni {prof['n_tops']})"
    save_profile(conn, symbol, prof, behave)
    beh = (f" · davranis: tepe %{behave['base_tepe_orani']} · esik %{behave['best_retreat_pct']}"
           if behave and behave.get("best_retreat_pct") else "")
    return "done", f"{written} saat / {rows} satir · {len(prof['drivers'])} surucu · {prof['window']}{beh}"


# ---------------------------------------------------------------------------
# Döngü
# ---------------------------------------------------------------------------
def enqueue_price_backfill(conn, max_symbols: int = 1) -> list[str]:
    """Fiyatı (vwap) boş sembolleri yeniden indirme kuyruğuna al.

    NEDEN (2026-12-01): `hft_minute_features` eski satırlarında vwap YOK (kolon
    sonradan eklendi). Etiketleme fiyat ister; kullanıcı auth'lu backfill ucunu
    tetikleyemediği için işçi bunu KENDİSİ yapar.
    """
    # 2026-12-01 (canlı sonsuz döngü): seçim yalnız `vwap IS NULL` bakıyordu.
    # Kline backfill'i fiyatı `historical_candles`'a yazar, `vwap` kolonu eski
    # satırlarda BOŞ kalır → aynı sembol her turda yeniden kuyruğa giriyordu
    # (AMPTRY: 20+25+22 sn'lik sonsuz tekrar, kuyruk `error` doluyordu).
    # Artık: pencere içinde 1m kline VARSA yeniden kuyruğa alınmaz; ayrıca son
    # HFT_PRICE_BACKFILL_RETRY_HOURS saat içinde denenmiş sembol atlanır.
    now_ts = time.time()
    esik_ms = int((now_ts - PRICE_BACKFILL_DAYS * 86400) * 1000)
    try:
        rows = conn.execute(
            """select f.symbol from hft_minute_features f
               group by f.symbol
               having count(*) >= 200 and count(f.vwap) = 0
                  and not exists (
                        select 1 from historical_candles h
                         where h.symbol = f.symbol and h.timeframe = '1m'
                           and h.open_time >= %s)
                  and not exists (
                        select 1 from hft_backfill_queue q
                         where q.symbol = f.symbol
                           and q.updated_at > now() - (%s * interval '1 hour'))
               order by count(*) desc limit %s""",
            (esik_ms, PRICE_BACKFILL_RETRY_HOURS, max_symbols)).fetchall()
    except Exception as exc:  # noqa: BLE001
        logger.debug("fiyat backfill sorgusu atlandi: %s", exc)
        return []
    queued: list[str] = []
    for (sym,) in rows:
        aktif = conn.execute(
            "select 1 from hft_backfill_queue where symbol=%s and status in ('queued','running')",
            (sym,)).fetchone()
        if aktif:
            continue
        conn.execute(
            """insert into hft_backfill_queue (symbol, hours_from, hours_to, status, detail)
               values (%s, to_timestamp(%s), to_timestamp(%s), 'queued', 'vwap-backfill')""",
            (sym, now_ts - PRICE_BACKFILL_DAYS * 86400, now_ts))
        queued.append(sym)
    if queued:
        conn.commit()
        logger.info("hft worker: fiyat backfill kuyruga alindi - %s (%s gun)",
                    ", ".join(queued), PRICE_BACKFILL_DAYS)
    return queued


def heal_behavior_conn(conn, max_symbols: int = 1) -> list[str]:
    """Davranış profili eksik sembolleri MEVCUT veriden üret (indirme yok).

    Neden: kalibrasyon (sürücüler) ile davranış etiketlemesi (düzeltme/tepe) ayrı
    koşuyor; eski sembollerde `behavior` boş kalıyordu ve panel "0 sembol hazır"
    gösteriyordu. Bu fonksiyon kuyruk boşken eksikleri tamamlar.
    """
    rows = conn.execute(
        """select f.symbol, count(*) as n
           from hft_minute_features f
           left join exit_calibration_profiles p on p.symbol = f.symbol
           where p.behavior is null
           group by f.symbol having count(*) >= 600
           order by count(*) desc limit %s""", (max_symbols,)).fetchall()
    if not rows:
        # 2026-12-01: sessiz kalınca "neden 0 sembol hazır" cevaplanamıyordu.
        try:
            veri = conn.execute(
                "select count(distinct symbol) from hft_minute_features").fetchone()[0]
            yeterli = conn.execute(
                """select count(*) from (select symbol from hft_minute_features
                   group by symbol having count(*) >= 600) t""").fetchone()[0]
            prof = conn.execute(
                "select count(*), count(behavior) from exit_calibration_profiles").fetchone()
            mum = conn.execute(
                """select count(distinct symbol) from historical_candles
                   where timeframe='1m'""").fetchone()[0]
            logger.info(
                "hft worker: davranis adayi YOK | hft veri sembolu=%s · >=600dk=%s · "
                "profil=%s (behavior dolu=%s) · 1m mum sembolu=%s",
                veri, yeterli, prof[0], prof[1], mum)
        except Exception as exc:  # noqa: BLE001
            logger.debug("hft worker teshis hatasi: %s", exc)
        # Profil üretilemiyorsa sebep fiyat eksikliği olabilir → kendi kendine
        # yeniden indirme kuyruğu aç (kullanıcı auth'lu ucu tetikleyemiyor).
        enqueue_price_backfill(conn, 1)
        return []
    done: list[str] = []
    now_ts = time.time()
    for sym, n in rows:
        if _HEAL_SKIP.get(sym, 0.0) > now_ts:
            continue          # yakın zamanda başarısız → bu turda atla
        t1 = time.time()
        behave = behavior_profile(conn, sym, t1 - 60 * 86400, t1)
        if not behave:
            _HEAL_SKIP[sym] = now_ts + HEAL_RETRY_SEC
            continue
        _HEAL_SKIP.pop(sym, None)
        conn.execute(
            """insert into exit_calibration_profiles (symbol, drivers, n_tops, "window", note, source, behavior, updated_at)
               values (%s, '[]'::jsonb, %s, '60d', 'davranis-tamamlama', 'hft-worker', %s::jsonb, now())
               on conflict (symbol) do update set behavior=excluded.behavior, updated_at=now()""",
            (sym, int(behave.get("events") or 0), json.dumps(behave)))
        done.append(sym)
    if done:
        conn.commit()
    if done:
        logger.info("hft worker: davranis profili tamamlandi - %s", ", ".join(done))
    else:
        # Aday VAR ama profilleri üretilemedi (fiyat/veri eksik) → fiyat
        # backfill kuyruğu aç. 2026-12-01: bu çağrı yalnız "aday yok" dalında
        # olduğu için BMTTRY hiç kuyruğa alınmadı ve vwap 0 kaldı.
        enqueue_price_backfill(conn, 1)
    return done
