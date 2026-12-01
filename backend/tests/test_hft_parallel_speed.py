"""Hattı hızlandırma (2026-12-01): kline tekrar indirme + atomik paralel claim.

ÖLÇÜM: kline indirmesi 21 istek ≈ 20-25 sn/iş. Aynı sembol yeniden denenirken
bu süre tamamen israftı (kuyruk: 77 done / 18 error). Mumlar `historical_candles`
içinde varsa indirme atlanır ve profil DB'den üretilir.

PARALELLİK: eski `claim()` önce `select` sonra ayrı `update` yapıyordu → iki
thread aynı satırı işleyebilirdi. Artık tek ifadede `for update skip locked`.
Varsayılan HFT_QUEUE_PARALLEL=1 (davranış değişmez); önce kapasite ölçülür.
"""

from __future__ import annotations

import pathlib

KOK = pathlib.Path(__file__).resolve().parents[1]
KAYNAK = KOK / "scripts" / "hft_inline_worker.py"


def _m() -> str:
    return KAYNAK.read_text(encoding="utf-8")


def test_claim_atomik_skip_locked():
    m = _m()
    i = m.index("def claim(conn):")
    blok = m[i:i + 1200]
    assert "for update skip locked" in blok
    assert "returning id, symbol, hours_from, hours_to, detail" in blok
    assert "select id, symbol, hours_from, hours_to, detail from hft_backfill_queue" not in blok


def test_kline_hazirsa_indirme_atlanir():
    m = _m()
    assert "KLINE_HAZIR_MUM" in m
    assert "yeniden indirilmedi" in m
    assert "behavior_profile(conn, symbol, t0f, t1f)" in m


def test_paralel_runner_var_ve_varsayilan_1():
    m = _m()
    assert "def run_parallel(" in m
    assert 'QUEUE_PARALLEL = env_int("HFT_QUEUE_PARALLEL", 1)' in m
    assert "if QUEUE_PARALLEL > 1:" in m
    # her thread kendi baglantisini acmali
    i = m.index("def _worker_turn()")
    assert "with connect() as c:" in m[i:i + 400]


def test_kapasite_araci_sunucuda_calisir():
    """Script /proc okur (Linux sunucu), Windows'ta zarifçe düşer."""
    s = (KOK / "scripts" / "server_capacity.py").read_text(encoding="utf-8")
    assert "/proc/loadavg" in s and "/proc/meminfo" in s
    assert "for update skip locked" not in s  # salt okunur araç
    assert "HFT_QUEUE_PARALLEL" in s


def test_kline_her_iste_cekilir():
    """Canlı: AUDIOTRY "fiyat yok · 1m mum=0" (kaynak='exit-signal' işi).

    Kline bloğu yalnız `detail == 'vwap-backfill'` iken çalışıyordu; 'manual' /
    'exit-signal' işlerinde fiyat hiç çekilmiyordu → kalibrasyon imkânsız,
    satır sonsuza kadar error. Artık her işte denenir (mumlar varsa atlanır).
    """
    m = _m()
    assert "kline her işte gerekli" in m
    assert 'if detail_isim == "vwap-backfill":' not in m
