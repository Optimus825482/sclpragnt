"""AMPTRY sonsuz döngüsü (canlı, 2026-12-01 21:03–21:08).

Log:
  AMPTRY kline 20160 mum · 20160 yazildi
  davranis verisi az (1m mum=20160, hft dk=116)
  error - kalibrasyon icin yetersiz veri (saat=0, satir=0) · kline: 20160 mum
  fiyat backfill kuyruga alindi - AMPTRY (14 gun)      <- 20 sn sonra yine
  ... 5 tur tekrar

İki kusur:
1) Davranış profili hem fiyat hem HFT sürücü satırı istiyordu (ft>=400) —
   fiyat 20160 mum olsa bile profil üretilmiyordu (etiketleme FİYAT ile).
2) Kuyruk seçimi yalnız `vwap IS NULL` bakıyordu; kline backfill fiyatı
   `historical_candles`'a yazdığı için vwap BOŞ kalıyor → sembol sonsuza
   kadar yeniden kuyruğa giriyordu.
"""

from __future__ import annotations

import pathlib

KAYNAK = pathlib.Path(__file__).resolve().parents[1] / "app" / "hft_inline.py"


def _metin() -> str:
    return KAYNAK.read_text(encoding="utf-8")


def test_davranis_kapisi_yalniz_fiyat_ister():
    """Fiyat varsa davranış profili üretilmeli — HFT sürücü satırı şart DEĞİL."""
    m = _metin()
    i = m.index("def behavior_profile")
    blok = m[i:i + 3000]
    assert "if len(px) < 400 or len(ft) < 400:" not in blok,         "fiyat varken ft şartı yüzünden profil üretilmiyordu (AMPTRY hatası)"
    assert "if len(px) < 400:" in blok
    # behavior_from_rows zaten fiyat-tabanlı; ft kapısı olmamalı
    j = m.index("def behavior_from_rows")
    assert "len(ft) <" not in m[j:j + 1600]


def test_kuyruk_kline_varsa_tekrar_eklemez():
    m = _metin()
    i = m.index("def enqueue_price_backfill")
    blok = m[i:i + 2200]
    assert "historical_candles h" in blok, "kline mevcutsa yeniden kuyruğa alınmamalı"
    assert "interval '1 hour'" in blok, "yeniden deneme aralığı (saat) olmalı"


def test_yeniden_deneme_suresi_env_ile_ayarlanir(monkeypatch):
    import importlib
    import app.hft_inline as hi
    monkeypatch.setenv("HFT_PRICE_BACKFILL_RETRY_HOURS", "12")
    importlib.reload(hi)
    assert hi.PRICE_BACKFILL_RETRY_HOURS == 12.0
    monkeypatch.setenv("HFT_PRICE_BACKFILL_RETRY_HOURS", "")
    importlib.reload(hi)
    assert hi.PRICE_BACKFILL_RETRY_HOURS == 6.0


def test_isci_hata_yerine_done_yazar():
    """Kalibrasyon yok ama davranış profili varsa satır 'done' olmalı."""
    m = _metin()
    i = m.index("def process_row")
    blok = m[i:i + 2600]
    assert 'return "done", (' in blok
    assert "sürücü yok · davranış" in blok


def test_acilista_hatali_isler_kurtarilir():
    """Bug nedeniyle `error` kalan satırlar açılışta yeniden denenmeli."""
    m = (pathlib.Path(__file__).resolve().parents[1] /
         "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert "def reset_fixable_errors" in m
    i = m.index("def reset_fixable_errors")
    blok = m[i:i + 1400]
    assert "attempts < 3" in blok, "sınırsız yeniden deneme olmamalı"
    assert "yetersiz veri" in blok
    # yalnız tur 0'da çağrılmalı (her turda değil)
    assert "if turns == 0:" in m
    assert m.count("reset_fixable_errors(conn)") == 2   # tanım + çağrı


def test_olay_yok_hatasi_error_degil_done():
    """Fiyat var ama tepe/düzeltme olayı yoksa satır 'error' OLMAMALI.

    Canlı (2026-12-01 18:17): 17 satır
      "kalibrasyon icin yetersiz veri (saat=0, satir=0) · kline: 20160 mum"
    Kline yazıldığı halde error yazılıyordu — bu ölçülmüş bir sonuç
    ("olay oluşmadı"), arıza değil; kuyruğu kirletiyordu.
    """
    m = _metin()
    i = m.index("def process_row")
    blok = m[i:i + 3200]
    assert 'return "done", (f"olay yok' in blok
    assert "etiketlenecek tepe/düzeltme" in blok
    assert "if px_n >= 400:" in blok


def test_diag_detay_kirpma_yeterli_uzunlukta():
    d = (pathlib.Path(__file__).resolve().parents[1] /
         "app" / "routers" / "_diag.py").read_text(encoding="utf-8")
    assert '[:110]' in d, "60 karakter kesme sebebi gizliyordu (kline: 20...)"
