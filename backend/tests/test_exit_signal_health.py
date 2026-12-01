"""`signal_count: 0` sessiz kalmasın (canlı /api/hft/pipeline).

Panel "0 sinyal" gösteriyordu; sebep gerçek hesapta açık pozisyon olmamasıydı
ama bunu gösteren hiçbir alan yoktu (loglar INFO → LOG_LEVEL=warn'da görünmez).
Artık döngü her turda sayaç + atlama nedenini bırakır ve iki uç yayınlar.
"""

from __future__ import annotations

import pathlib

KOK = pathlib.Path(__file__).resolve().parents[1]


def test_saglik_sozlugu_ve_yayin():
    m = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    assert "_EXIT_SIGNAL_HEALTH" in m
    assert "def exit_signal_health()" in m
    i = m.index("async def exit_signal_loop")
    blok = m[i:i + 9000]
    for alan in ('"tick"', '"users"', '"with_keys"', '"holdings"',
                 '"candidates"', '"logged"', '"skip"'):
        assert alan in blok, f"döngü {alan} sayacını yazmalı"
    assert '"signal_loop": exit_signal_health()' in m


def test_atlama_nedenleri_metinleri():
    m = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    i = m.index("async def exit_signal_loop")
    blok = m[i:i + 9000]
    assert "binance anahtarı yok" in blok
    assert "gerçek hesapta açık pozisyon yok" in blok
    assert "pozisyon yok" in blok


def test_diag_ucu_sembol_sizdirmaz():
    d = (KOK / "app" / "routers" / "_diag.py").read_text(encoding="utf-8")
    assert "def _signal_loop_public" in d
    i = d.index("def _signal_loop_public")
    blok = d[i:i + 1200]
    assert "symbol" not in blok, "auth'suz uçta sembol/isim olmamalı"
    assert "tick" in blok and "skip" in blok


def test_posisyon_degiskeni_korunur():
    """`h` yerine `_poz`: sağlık sözlüğü pozisyon değişkenini gölgelememeli."""
    m = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    i = m.index("async def exit_signal_loop")
    blok = m[i:i + 9000]
    assert "for _poz in holdings:" in blok
    assert "_hlt[" in blok


def test_atlama_nedeni_okunamayan_pozisyonu_pozisyon_yok_diye_yazmaz():
    """"pozisyon okunamadı" ile "gerçekten pozisyon yok" AYRI olmalı.

    Canlı: with_keys=1, holdings=0, skip="pozisyon yok" görünüyordu; meğer
    pozisyon çağrısı/anahtar çözme hata verip sessizce `continue` ediyordu.
    """
    m = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    i = m.index("async def exit_signal_loop")
    blok = m[i:i + 9000]
    assert "anahtar çözülemedi" in blok
    assert "pozisyon okunamadı" in blok
    # sessiz continue kalmamalı (decrypt/pozisyon hatalarında log + skip yazılır)
    assert 'logger.warning("exit_signal user=%s pozisyon okunamadi' in blok
