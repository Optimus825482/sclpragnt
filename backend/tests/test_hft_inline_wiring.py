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


def test_compose_hft_worker_servisi_var():
    compose = yaml.safe_load((KOK / "docker-compose.yaml").read_text(encoding="utf-8"))
    svc = compose["services"]["hft-worker"]
    assert svc["command"] == ["python", "scripts/hft_inline_worker.py"]
    assert svc["build"]["dockerfile"] == "Dockerfile.collector"
    env = svc["environment"]
    assert "postgres:" in env["DATABASE_URL"]
    assert env["HFT_WORKER_ENABLED"].startswith("${")
    assert "hft_cache" in compose["volumes"]


def test_collector_imaji_gerekli_modulleri_kopyalar_ve_psycopg_kurar():
    src = (KOK / "backend" / "Dockerfile.collector").read_text(encoding="utf-8")
    for need in ("scripts/hft_inline_worker.py", "app/hft_inline.py",
                 "app/hft_labeling.py", "app/exit_signals.py"):
        assert need in src, f"{need} kopyalanmıyor"
    assert "psycopg" in src


def test_worker_bayat_parantezli_cagri_yok():
    """Regresyon: `_start_background(loop())` coroutine nesnesi → TypeError."""
    src = (KOK / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert "hft_inline_worker_loop()" not in src
