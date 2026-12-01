"""Fiyat yedeği: 1m mum yoksa hft tablosundaki vwap/hi/lo kullanılır.

CANLI (2026-12-01): `hft worker: BMTTRY icin davranis verisi az (1m mum=0,
hft dk=6026)` → etiketleme fiyatsız kalıyordu, hiçbir sembol kalibre edilmiyordu.
Fiyat artık aynı trades dosyasından üretilip hft_minute_features'a yazılır.
"""

from __future__ import annotations

import pathlib

from app import hft_inline as H

KOK = pathlib.Path(__file__).resolve().parents[1]


def test_minute_features_fiyat_uretir():
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert '"vwap"' in src and '"hi"' in src and '"lo"' in src
    assert "base_qty" in src


def test_store_fiyat_kolonlarini_yazar():
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert "vwap=excluded.vwap" in src
    assert "hi=excluded.hi" in src


def test_behavior_profile_mum_yoksa_fiyat_yedegi_kullanir():
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    bolum = src.split("def behavior_profile", 1)[1].split("def process_row", 1)[0]
    assert "vwap" in bolum and "px[int(m)]" in bolum, "mum yedeği bağlı değil"


def test_veri_yetersiz_sembol_atlanir():
    """Aynı sembol için 45 sn'de bir tekrar deneme (log spam) engellenir."""
    assert H.HEAL_RETRY_SEC >= 300
    assert "_HEAL_SKIP" in (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")


def test_worker_kendi_ddl_ini_calistirir():
    src = (KOK / "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert "ensure_schema" in src
    assert "add column if not exists vwap" in src


class _FakeConn:
    """enqueue_price_backfill için asgari sahte bağlantı."""

    def __init__(self, semboller, aktif=()):
        self.semboller = semboller
        self.aktif = set(aktif)
        self.inserted: list[tuple] = []
        self.commits = 0

    def execute(self, sql, params=()):
        s = " ".join(sql.split()).lower()
        if s.startswith("select f.symbol"):
            return _Res([(x,) for x in self.semboller])
        if s.startswith("select 1 from hft_backfill_queue"):
            return _Res([(1,)] if params[0] in self.aktif else [])
        if s.startswith("insert into hft_backfill_queue"):
            self.inserted.append(params)
            return _Res([])
        return _Res([])

    def commit(self):
        self.commits += 1


class _Res:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


def test_fiyati_bos_sembol_kuyruga_alinir():
    c = _FakeConn(semboller=["BMTTRY"])
    assert H.enqueue_price_backfill(c, 1) == ["BMTTRY"]
    assert c.inserted and c.commits == 1


def test_zaten_kuyrukta_olan_tekrar_eklenmez():
    c = _FakeConn(semboller=["BMTTRY"], aktif={"BMTTRY"})
    assert H.enqueue_price_backfill(c, 1) == []
    assert c.inserted == []


def test_penceresi_env_ile_ayarlanabilir():
    assert H.PRICE_BACKFILL_DAYS >= 7


def test_vwap_backfill_artik_parquet_indirmez():
    """2026-12-01: HFT ücretsiz katmanı geriye 404 dönüyor → parquet indirme
    tamamen atlanır, fiyat Binance TR kline'ından alınır."""
    w = (KOK / "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert 'is_vwap = detail_isim == "vwap-backfill"' in w
    assert "kline_backfill.fetch_range" in w
    assert "kline_backfill.store_candles" in w
    assert "skip_ingest=is_vwap" in w


class _HealConn:
    """heal_behavior_conn akışı: aday var, profil üretilemiyor → kuyruğa alınmalı."""

    def __init__(self):
        self.queued: list[str] = []
        self.commits = 0

    def execute(self, sql, params=()):
        s = " ".join(sql.split()).lower()
        if "left join exit_calibration_profiles" in s:
            return _Res([("BMTTRY", 6272)])
        if s.startswith("select minute_ts"):
            return _Res([])             # fiyat/özellik yok → profil üretilemez
        if s.startswith("select f.symbol"):
            return _Res([("BMTTRY",)])
        if s.startswith("select 1 from hft_backfill_queue"):
            return _Res([(1,)] if self.queued else [])
        if s.startswith("insert into hft_backfill_queue"):
            self.queued.append(params[0])
            return _Res([])
        return _Res([])

    def commit(self):
        self.commits += 1


def test_aday_var_ama_fiyat_yoksa_kuyruga_alinir(monkeypatch):
    c = _HealConn()
    monkeypatch.setattr(H, "_HEAL_SKIP", {})
    done = H.heal_behavior_conn(c, 1)
    assert done == []
    assert c.queued == ["BMTTRY"], "fiyatı olmayan aday kuyruğa alınmalıydı"


def test_vwap_olcutu_korunuyor():
    """`require_vwap` hâlâ mevcut: parquet yolu kullanılırsa ölçüt 'vwap DOLU'
    olmalı (eski hata: dolu saatler atlanıp hiç indirilmemesi)."""
    hf = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert "require_vwap" in hf
    assert "and vwap is not null" in hf


def test_ingest_imzasi_geriye_uyumlu():
    import inspect

    sig = inspect.signature(H.ingest_symbol)
    assert sig.parameters["want_orderbook"].default is True
    assert sig.parameters["require_vwap"].default is False


def test_bayat_running_isi_yeniden_kuyruga_alinir():
    """2026-12-01 canlı: id=2 BMTTRY 'running' takılı kaldı.

    Konteyner yeniden başlayınca yarıda kalan iş 'running' kalıyordu; claim()
    yalnız 'queued' aldığı için sembol sonsuza kadar bloke oluyordu.
    """
    src = (KOK / "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert "def reset_stale" in src
    assert "HFT_QUEUE_STALE_MIN" in src
    assert "set status='queued'" in src
    # her turda çağrılmalı
    assert src.count("reset_stale(conn)") >= 1


def test_acilista_tum_running_isler_kuyruga_doner():
    """Konteyner yeniden başlayınca yarıda kalan iş sahipsizdir → hepsi queued."""
    src = (KOK / "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert "def reset_all_running" in src
    assert "acilis-kurtarma" in src
    assert src.index("reset_all_running(conn)") < src.index("run_once")


def test_pipeline_ucu_fiyat_ilerlemesini_gosterir():
    """/api/hft/pipeline coverage içinde with_price alanı (backfill ilerlemesi)."""
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    assert "count(*) filter (where vwap is not null)" in src
    assert '"with_price"' in src


def test_surucu_yoksa_davranis_yine_yazilir():
    """2026-12-01: kline 43200 mum geldi ama 'kalibrasyon icin yetersiz veri'
    dönüyordu; kod erken dönüp davranış profilini HİÇ yazmıyordu."""
    src = (KOK / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert "def save_behavior_only" in src
    blok = src.split("def process_row", 1)[1].split("def heal_behavior_conn", 1)[0]
    assert "behavior_profile(conn, symbol, t0, t1)" in blok
    assert "save_behavior_only(conn, symbol, behave)" in blok


def test_save_behavior_only_yazar():
    kaydedildi = {}

    class C:
        def execute(self, sql, params=()):
            kaydedildi["params"] = params
            return _Res([])

        def commit(self):
            kaydedildi["commit"] = True

    H.save_behavior_only(C(), "BMTTRY", {"events": 44, "base_tepe_orani": 38.6,
                                        "best_retreat_pct": 0.8})
    assert kaydedildi["commit"] is True
    assert kaydedildi["params"][0] == "BMTTRY"
    assert kaydedildi["params"][1] == 44          # n_tops = olay sayısı
    assert '"best_retreat_pct": 0.8' in kaydedildi["params"][2]
