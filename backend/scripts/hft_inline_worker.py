#!/usr/bin/env python3
"""HFT veri toplama + kalibrasyon + düzeltme/tepe etiketleme işçisi.

NEDEN AYRI SERVİS (2026-12-01 kararı):
  Backend imajında `pyarrow` YOK. İlk denemede işçi backend içinde çalıştırıldı
  ama pyarrow bulunmadığı için sessizce devre dışı kaldı; ayrıca backend
  startup'ını bozacak şekilde bağlanınca deploy düştü. `cvd-collector` imajında
  pyarrow + cryptohftdata ZATEN var → işçi oraya taşındı. Backend yalnızca
  sonuçları (exit_signal_log / exit_calibration_profiles) okur.

NE YAPAR (döngü, vars. 45 sn):
  1. `hft_backfill_queue`'dan `queued` bir satır alır (running'e çeker)
  2. Saatlik parquet indirir → `hft_minute_features` (dakikalık sürücüler)
  3. Sembolün tepelerinden eşikleri seçer → `exit_calibration_profiles.drivers`
  4. Düzeltme/tepe etiketlemesi → `exit_calibration_profiles.behavior`
  5. Kuyruk boşsa: `behavior`'ı boş kalmış sembolleri mevcut veriden tamamlar

KAPATMA: HFT_WORKER_ENABLED=false veya servisi durdur.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import hft_inline  # noqa: E402
from app.env_num import env_int  # noqa: E402
import kline_backfill  # noqa: E402  (scripts/kline_backfill.py)

logger = logging.getLogger("scalper.hft_worker")

DEFAULT_INTERVAL = 45
MAX_ATTEMPTS = 3

# `LOG_LEVEL` uygulamanın geri kalanında farklı yazımlarla gelebiliyor
# (`warn`, `warning`, `ERROR`...). Python logging yalnızca TAM adları kabul eder;
# `warn` → ValueError('Unknown level') ile işçi daha ilk satırda ölüyordu
# (2026-12-01 canlı hata). Eşleme ile toleranslı hale getirildi.
_LEVELS = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "err": logging.ERROR,
    "fatal": logging.CRITICAL,
    "critical": logging.CRITICAL,
}


def log_level() -> int:
    """Ortam değişkeninden güvenli logging seviyesi (bilinmeyen → INFO)."""
    raw = (os.getenv("LOG_LEVEL") or "INFO").strip().lower()
    return _LEVELS.get(raw, logging.INFO)


def db_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL tanimli degil")
    return url


def connect():
    import psycopg  # yerel import: imajda yoksa net mesaj versin

    return psycopg.connect(db_url(), autocommit=False, connect_timeout=15)


DDL = """
create table if not exists hft_minute_features (
    symbol text not null, minute_ts bigint not null, qv double precision,
    trades integer, buy_qv double precision, sell_qv double precision,
    cvd double precision, buy_ratio double precision, big_net double precision,
    depth_imbalance double precision, depth_try double precision, source_symbol text,
    vwap double precision, hi double precision, lo double precision,
    updated_at timestamptz default now(), primary key (symbol, minute_ts)
);
alter table hft_minute_features add column if not exists vwap double precision;
alter table hft_minute_features add column if not exists hi   double precision;
alter table hft_minute_features add column if not exists lo   double precision;
"""


def ensure_schema(conn) -> None:
    """Fiyat kolonlarını garanti et (yoksa profil üretilemez)."""
    try:
        conn.execute(DDL)
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        logger.warning("hft_worker: sema hazirlanamadi: %s", exc)


#: Bu süreden uzun süre 'running' kalan iş bayat sayılır ve yeniden kuyruğa girer.
#: NEDEN (2026-12-01): konteyner yeniden başlayınca yarıda kalan iş 'running'
#: kalıyordu; claim() yalnız 'queued' aldığı için sembol SONSUZA KADAR bloke
#: oluyordu (canlı: id=2 BMTTRY running — hiç ilerlemedi).
QUEUE_STALE_MIN = env_int("HFT_QUEUE_STALE_MIN", 30)
# 2026-12-01 (hızlandırma): pencere içinde bu kadar 1m mum varsa kline indirmesi
# atlanır (yeniden denemelerde 20-25 sn/iş kazancı).
KLINE_HAZIR_MUM = env_int("HFT_KLINE_HAZIR_MUM", 1000)
# Paralel işçi sayısı (varsayılan 1 = mevcut davranış). Ölçüm için
# `scripts/server_capacity.py` çalıştır: öneriyi oradan al.
QUEUE_PARALLEL = env_int("HFT_QUEUE_PARALLEL", 1)


def reset_stale(conn) -> int:
    """Bayat 'running' işleri yeniden kuyruğa al."""
    try:
        cur = conn.execute(
            """update hft_backfill_queue
               set status='queued', detail='bayat-is-yeniden-kuyruk', updated_at=now()
               where status='running'
                 and updated_at < now() - (%s || ' minutes')::interval
               returning id, symbol""",
            (QUEUE_STALE_MIN,),
        ).fetchall()
        conn.commit()
        for row in cur or []:
            logger.warning("hft_worker: bayat is yeniden kuyruga alindi - id=%s %s", row[0], row[1])
        return len(cur or [])
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        logger.debug("bayat is temizligi atlandi: %s", exc)
        return 0


def reset_all_running(conn) -> int:
    """Açılışta TÜM 'running' işleri kuyruğa geri al.

    Neden: konteyner yeniden başladığında hiçbir indirme hayatta değildir, yani
    'running' satırların hepsi sahipsizdir. 30 dakikalık bayatlık eşiğini
    beklemek sembolü gereksiz bloke ediyordu (canlı: BMTTRY 15+ dk takılı).
    """
    try:
        rows = conn.execute(
            """update hft_backfill_queue
               set status='queued', detail='acilis-kurtarma', updated_at=now()
               where status='running' returning id, symbol"""
        ).fetchall()
        conn.commit()
        for row in rows or []:
            logger.warning("hft_worker: acilista sahipsiz is kuyruga alindi - id=%s %s", row[0], row[1])
        return len(rows or [])
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        logger.debug("acilis kurtarma atlandi: %s", exc)
        return 0


def reset_fixable_errors(conn) -> int:
    """Hatalı ama YENİDEN DENENEBİLİR işleri kuyruğa al (açılışta bir kez).

    2026-12-01 (canlı): `kalibrasyon icin yetersiz veri` hatası, davranış
    profilinin HFT sürücü satırı istemesinden kaynaklanıyordu (bug). Bug
    düzeltildi; o satırlar `error` durumunda kaldığı için semboller bir daha
    denenmiyordu. Burada, yalnız sayılan NEDENLERLE düşmüş ve deneme sayısı
    düşük satırlar kuyruğa geri alınır. Kod hatası dışındaki hatalar
    (ağ, kimlik, sembol yok) DOKUNULMAZ.
    """
    try:
        rows = conn.execute(
            """with candidates as (
                   select distinct on (q.symbol) q.id
                   from hft_backfill_queue q
                   where q.status = 'error'
                     and q.attempts < 3
                     and (q.detail like '%%yetersiz veri%%'
                          or q.detail like '%%davranis verisi az%%')
                     and not exists (
                         select 1 from hft_backfill_queue a
                         where a.symbol = q.symbol
                           and a.status in ('queued', 'running')
                     )
                   order by q.symbol, q.id desc
               )
               update hft_backfill_queue q
                  set status='queued', attempts=0, detail='bug-fix yeniden deneme',
                      updated_at=now()
                 from candidates c
                where q.id = c.id
               returning q.id, q.symbol"""
        ).fetchall()
        conn.commit()
        for row in rows or []:
            logger.warning("hft_worker: hatali is yeniden kuyruga alindi - id=%s %s", row[0], row[1])
        return len(rows or [])
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        logger.debug("hata kurtarma atlandi: %s", exc)
        return 0


def claim(conn):
    """Kuyruktan bir iş al — ATOMİK (paralel işçide çift alma olmaz).

    2026-12-01 (paralelleştirme): eski sürüm `select ... limit 1` + ayrı
    `update` yapıyordu; iki thread aynı satırı seçip ikisi de işleyebilirdi.
    Artık tek ifadede `for update skip locked` ile satır kilitlenir ve
    aynı anda gelen diğer işçi bir SONRAKİ satırı alır.
    """
    row = conn.execute(
        """update hft_backfill_queue q
              set status='running', attempts=attempts+1, updated_at=now()
            where q.id = (select id from hft_backfill_queue
                           where status='queued'
                           order by id
                           for update skip locked
                           limit 1)
        returning id, symbol, hours_from, hours_to, detail"""
    ).fetchone()
    conn.commit()
    return row


def finish(conn, row_id: int, status: str, detail: str) -> None:
    conn.execute(
        "update hft_backfill_queue set status=%s, detail=%s, updated_at=now() where id=%s",
        (status, detail[:400], row_id),
    )
    conn.commit()


def run_once(conn, interval: int) -> bool:
    """Bir iş (veya boşta tamamlama) yap. İş yapıldıysa True."""
    row = claim(conn)
    if row is None:
        done = hft_inline.heal_behavior_conn(conn, 1)
        return bool(done)
    row_id, symbol, t0, t1 = row[0], row[1], row[2], row[3]
    detail_isim = str(row[4] or "") if len(row) > 4 else ""
    t0f = t0.timestamp() if hasattr(t0, "timestamp") else float(t0)
    t1f = t1.timestamp() if hasattr(t1, "timestamp") else float(t1)
    started = time.time()
    try:
        # 'vwap-backfill' işlerinde emir defteri indirilmez (süre yarıya iner).
        is_vwap = detail_isim == "vwap-backfill"
        kline_not = ""
        # 2026-12-01 (canlı: AUDIOTRY "fiyat yok · 1m mum=0" 19 error):
        # kline indirmesi YALNIZ 'vwap-backfill' işlerinde çalışıyordu. 'manual'
        # veya 'exit-signal' kaynaklı işlerde fiyat hiç çekilmiyor, kalibrasyon
        # sonsuza kadar imkânsız kalıyordu. Artık HER işte gerekli (aşağıdaki
        # blok zaten mumlar varsa indirmeyi atlıyor).
        if True:  # noqa: SIM108 - kline her işte gerekli
            # 2026-12-01 (hızlandırma): mumlar elde VARSA yeniden İNDİRME.
            # Ölçüm: indirme 21 istek ≈ 20-25 sn — tekrar denemelerde tamamen
            # israftı (kuyruk: 77 done / 18 error). Profil DB'den üretilebiliyor.
            try:
                hazir = conn.execute(
                    """select count(*) from historical_candles
                       where timeframe='1m' and symbol=%s and open_time between %s and %s""",
                    (symbol, int(t0f * 1000), int(t1f * 1000)),
                ).fetchone()[0]
            except Exception:  # noqa: BLE001
                conn.rollback()
                hazir = 0
            try:
                if hazir and int(hazir) >= KLINE_HAZIR_MUM:
                    kline_not = f"kline: mevcut {int(hazir)} mum (yeniden indirilmedi)"
                    logger.info("hft_worker: %s kline atlandi (mevcut %s mum)", symbol, int(hazir))
                    behave = hft_inline.behavior_profile(conn, symbol, t0f, t1f)
                    if behave:
                        hft_inline.save_behavior_only(conn, symbol, behave)
                        kline_not += (
                            f" · davranis: tepe %{behave.get('base_tepe_orani')}"
                            f" · esik %{behave.get('best_retreat_pct')}"
                            f" · {behave.get('events')} olay"
                        )
                else:
                    mumlar = kline_backfill.fetch_range(symbol, days=hft_inline.PRICE_BACKFILL_DAYS)
                    yazilan = kline_backfill.store_candles(conn, symbol, mumlar)
                    kline_not = f"{len(mumlar)} mum · {yazilan} yazildi"
                    logger.info("hft_worker: %s kline %s mum · %s", symbol, len(mumlar), kline_not)
                    # retained/vwap zincirine GÜVENME — profili doğrudan
                    # elimizdeki mumlardan üret ve yaz.
                    behave = hft_inline.behavior_from_rows(conn, symbol, mumlar)
                    if behave:
                        hft_inline.save_behavior_only(conn, symbol, behave)
                        kline_not += (
                            f" · davranis: tepe %{behave.get('base_tepe_orani')}"
                            f" · esik %{behave.get('best_retreat_pct')}"
                            f" · {behave.get('events')} olay"
                        )
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                kline_not = f"kline hata: {type(exc).__name__}: {exc}"
                logger.warning("hft_worker: %s kline hatasi: %s", symbol, exc)
        # HFT indirmesi atlanır: sürücüler zaten var, fiyatı kline'dan aldık.
        status, detail = hft_inline.process_row(
            conn, symbol, t0f, t1f, want_orderbook=False, require_vwap=False, skip_ingest=is_vwap
        )
        if kline_not:
            detail = f"{detail} · kline: {kline_not}"
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        attempts = conn.execute("select attempts from hft_backfill_queue where id=%s", (row_id,)).fetchone()
        n = int(attempts[0]) if attempts else MAX_ATTEMPTS
        status = "error" if n >= MAX_ATTEMPTS else "queued"
        detail = f"hata: {type(exc).__name__}: {exc}"
    finish(conn, row_id, status, detail)
    logger.info("hft_worker: %s %s - %s (%.1f sn)", symbol, status, detail, time.time() - started)
    return True


def _worker_turn() -> bool:
    """Bir thread: KENDİ bağlantısıyla bir iş yap (psycopg bağlantısı thread-safe değil)."""
    try:
        with connect() as c:
            return run_once(c, 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("hft_worker tur hatasi (%s): %s", type(exc).__name__, exc)
        return False


def run_parallel(n: int) -> bool:
    """`n` işi PARALEL yap. En az biri iş yaptıysa True.

    Neden paralel: her iş kline indirmesi (21 istek) + kalibrasyon içeriyor;
    sıralı turda kuyruk 20+ sembolde dakikalar alıyor. Mumlar elde olduğunda
    iş ~1 sn'ye indiği için paralellik çoğu zaman GEREKMEZ; yine de
    `HFT_QUEUE_PARALLEL` ile açılabilir (önce `scripts/server_capacity.py`).
    """
    from concurrent.futures import ThreadPoolExecutor

    n = max(1, int(n))
    with ThreadPoolExecutor(max_workers=n) as ex:
        sonuclar = [f.result() for f in [ex.submit(_worker_turn) for _ in range(n)]]
    return any(sonuclar)


def _bekle_kapali(interval_sec: int = 300) -> None:
    """Yapılandırma eksikse ÇIKMA — bekle.

    2026-12-01 canlı: konteyner `Restarting (0)` döngüsüne giriyordu. Sebep
    yapılandırma eksikliğinde `return` etmesiydi: Docker yeniden başlatıyor,
    loglar siliniyor ve sorun görünmez oluyordu. Beklemek, hatayı
    `docker logs` üzerinde GÖRÜNÜR tutar.
    """
    while True:
        time.sleep(interval_sec)
        logger.warning(
            "hft_worker: hala yapilandirma bekliyor (pyarrow=%s, api_key=%s)",
            hft_inline.PYARROW_OK,
            bool(hft_inline.api_key()),
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="HFT veri + kalibrasyon işçisi")
    ap.add_argument("--interval", type=int, default=env_int("HFT_INLINE_INTERVAL_SEC", DEFAULT_INTERVAL))
    ap.add_argument("--once", action="store_true", help="tek tur çalış ve çık")
    ap.add_argument("--max-turns", type=int, default=0, help="0 = sonsuz")
    args = ap.parse_args()

    logging.basicConfig(level=log_level(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # İşçinin kendi satırları LOG_LEVEL=warn/error olsa bile görünsün: ilerleme
    # (indirme, kalibrasyon, davranış profili) kullanıcı için tek görünür kanıt.
    logging.getLogger("scalper.hft_worker").setLevel(logging.INFO)
    logging.getLogger("scalper.hft_inline").setLevel(logging.INFO)

    if os.getenv("HFT_WORKER_ENABLED", "true").strip().lower() not in {"1", "true", "yes", "on"}:
        logger.warning("hft_worker: HFT_WORKER_ENABLED=false -> kapali (beklemede kalinir)")
        _bekle_kapali()
        return
    if not hft_inline.PYARROW_OK:
        logger.error(
            "hft_worker: pyarrow YOK -> calisamaz. Imaj Dockerfile.collector olmali "
            "(pip install pyarrow). Beklemede kalinir."
        )
        _bekle_kapali()
        return
    if not hft_inline.api_key():
        # 2026-12-01: anahtar hiçbir serviste tanımlı değil; AMA cryptohftdata
        # ücretsiz katmanı anahtarsız çalışıyor (IP başına 60 istek/dk) ve
        # cvd-collector zaten bu şekilde indiriyor. İşçiyi durdurmak yerine
        # yavaş modda çalıştır: indirmeler sıralı, dakikada 60'ın çok altında.
        logger.warning(
            "hft_worker: CRYPTOHFTDATA_API_KEY yok -> UCRETSIZ KATMAN (IP basina 60 istek/dk). Indirmeler yavaslatildi."
        )

    logger.info(
        "hft_worker basladi · aralik=%ss · paralel=%s · kline-hazir=%s mum · cache=%s · anahtar=%s",
        args.interval,
        QUEUE_PARALLEL,
        KLINE_HAZIR_MUM,
        hft_inline.CACHE_DIR,
        "var" if hft_inline.api_key() else "YOK (ucretsiz katman)",
    )
    if not hft_inline.api_key():
        time.sleep(3)  # ücretsiz katmanda ilk tur öncesi kısa nefes
    turns = 0
    while True:
        try:
            with connect() as conn:
                if turns == 0:
                    ensure_schema(conn)
                    reset_all_running(conn)
                    reset_fixable_errors(conn)  # bug nedeniyle düşen işler
                reset_stale(conn)
                if QUEUE_PARALLEL > 1:
                    busy = run_parallel(QUEUE_PARALLEL)
                else:
                    busy = run_once(conn, args.interval)
        except Exception as exc:  # noqa: BLE001
            logger.warning("hft_worker turu basarisiz: %s: %s", type(exc).__name__, exc)
            busy = False
        turns += 1
        if args.once or (args.max_turns and turns >= args.max_turns):
            return
        time.sleep(2 if busy else args.interval)


if __name__ == "__main__":
    main()
