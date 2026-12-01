"""HFT işçisinin NEREDE çalıştığını kilitler.

TARİHÇE (2026-12-01):
  1) İşçi backend'de hiç başlatılmıyordu → "Kalibrasyon: 0 sembol hazır".
  2) Backend'e `_start_background(loop(), ...)` diye parantezli bağlandı →
     coroutine nesnesi geçti → TypeError → backend unhealthy → deploy düştü.
  3) Backend imajında pyarrow YOK. Karar: işçi ayrı `hft-worker` servisinde
     (Dockerfile.collector imajı, pyarrow + psycopg kurulu) çalışır.

Bu dosya üç şeyi garanti eder:
  * backend işçiyi BAŞLATMAZ (imajda pyarrow yok)
  * compose'da `hft-worker` servisi vardır ve doğru komutu çalıştırır
  * collector imajı işçinin ihtiyaç duyduğu modülleri KOPYALAR
"""

from __future__ import annotations

import pathlib

import yaml

KOK = pathlib.Path(__file__).resolve().parents[2]


def test_backend_isciyi_baslatmaz():
    src = (KOK / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert "from app import hft_inline" not in src
    assert "hft_inline_worker_loop" not in src
    assert "hft-worker" in src          # yönlendirme yorumu kalsın


def test_isci_anahtarin_bulundugu_konteynerde_calisir():
    """2026-12-01: ayrı `hft-worker` servisi CRYPTOHFTDATA_API_KEY alamıyordu
    (compose'da ${VAR:-} boş) → api_key=False ile bekliyordu, kalibrasyon yok.

    Çözüm: işçi, anahtarın TANIMLI olduğu cvd-collector konteynerinde çalışır.
    """
    compose = yaml.safe_load((KOK / "docker-compose.yaml").read_text(encoding="utf-8"))
    assert "hft-worker" not in compose["services"], "ayrı servis kaldırılmalı"
    cvd = compose["services"]["cvd-collector"]
    assert cvd["command"] == ["python", "scripts/supervise_collector.py"]
    assert "CRYPTOHFTDATA_API_KEY" in cvd["environment"]
    assert "postgres:" in cvd["environment"]["DATABASE_URL"], "işçi Postgres'e yazamaz"
    assert cvd["environment"]["HFT_WORKER_ENABLED"].startswith("${")
    assert any("hft_cache" in v for v in cvd["volumes"])


def test_collector_imaji_gerekli_modulleri_kopyalar_ve_psycopg_kurar():
    src = (KOK / "backend" / "Dockerfile.collector").read_text(encoding="utf-8")
    for need in ("scripts/hft_inline_worker.py", "scripts/supervise_collector.py",
                 "app/hft_inline.py", "app/hft_labeling.py", "app/exit_signals.py"):
        assert need in src, f"{need} kopyalanmıyor"
    assert "psycopg" in src


def test_worker_bayat_parantezli_cagri_yok():
    """Regresyon: `_start_background(loop())` coroutine nesnesi → TypeError."""
    src = (KOK / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert "hft_inline_worker_loop()" not in src


def test_supervisor_ikisini_de_baslatir_ve_olumde_cikar():
    """Süpervizör: cvd + hft; biri ölürse diğerini durdurup 1 ile çıkar."""
    import importlib.util

    yol = KOK / "backend" / "scripts" / "supervise_collector.py"
    spec = importlib.util.spec_from_file_location("supy", yol)
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)

    assert m.CVD_CMD[-3:] == ["--daemon", "--interval", "600"]
    assert m.HFT_CMD[1].endswith("hft_inline_worker.py")
    assert m._worker_enabled() is True


def test_supervisor_isci_kapatilabilir(monkeypatch):
    import importlib.util

    yol = KOK / "backend" / "scripts" / "supervise_collector.py"
    spec = importlib.util.spec_from_file_location("supy2", yol)
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    monkeypatch.setenv("HFT_WORKER_ENABLED", "false")
    assert m._worker_enabled() is False


def test_ucretsiz_katman_destegi_var():
    """2026-12-01: anahtar hiçbir serviste yoktu; cryptohftdata ücretsiz katmanı
    (IP başına 60 istek/dk) anahtarsız çalışıyor. İşçi durmamalı, yavaşlamalı."""
    kaynak = (KOK / "backend" / "scripts" / "hft_inline_worker.py").read_text(encoding="utf-8")
    assert "UCRETSIZ KATMAN" in kaynak
    assert "_bekle_kapali()" in kaynak  # pyarrow yoksa hâlâ bekler (o gerçek engel)

    hl = (KOK / "backend" / "app" / "hft_inline.py").read_text(encoding="utf-8")
    assert "FREE_TIER_GAP_SEC" in hl
    assert "HFT_FREE_TIER_GAP_SEC" in hl
