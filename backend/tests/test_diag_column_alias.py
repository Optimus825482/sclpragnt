"""Teşhis uçları: sütun ALIAS zorunlu (canlı 500: IndexError).

KÖK NEDEN (2026-12-01): `_HybridRow` satırı sütun ADIYLA saklar. İki
`count(*)` ifadesi de "count" adını aldığı için sözlükte BİRLEŞİYOR:
  select count(*), count(*) filter (...)  →  tek anahtar
Sonuç: 5 sütunluk satır 4 değere düşüyor → r[4] IndexError → /api/hft/pipeline
ve /api/diag/hft 500 döndü.
"""

from __future__ import annotations

import pathlib

import pytest

from app.database import _HybridRow

KOK = pathlib.Path(__file__).resolve().parents[1]


def test_hybrid_row_ayni_adi_birlestirir():
    """Hatayı belgeleyen davranış: aynı adlı sütunlar tek anahtara düşer."""
    row = _HybridRow(zip(["sembol", "count", "count"], [1, 2, 3]))
    assert len(row) == 2, "aynı adlı sütunlar birleşir (alias şart)"
    assert row["count"] == 3


def test_pipeline_kapsama_alias_kullanir():
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    assert "as fiyatli" in src
    assert "as toplam" in src
    # indeksleme değil alias ile okunmalı
    assert 'r.get("fiyatli")' in src
    assert "int(r[4] or 0)" not in src


def test_diag_alias_ve_dayaniklilik():
    src = (KOK / "app" / "routers" / "_diag.py").read_text(encoding="utf-8")
    assert "as sembol" in src and "as toplam" in src and "as fiyatli" in src
    assert 'ozet.get("toplam")' in src
    # vwap/behavior kolonu yoksa 500 yerine 0 (migration gecikmesi)
    assert "except Exception:" in src


def test_cakisan_sutun_warning_ve_anlasilir_hata(caplog):
    """Alias'sız ifadeler → '?column?' birleşmesi sessiz kalmamalı.

    Canlı 500 (2026-12-01, /api/hft/pipeline): `select symbol, n_tops, "window",
    (behavior->>'best_retreat_pct')::float, (behavior->>'base_tepe_orani')::float,
    (behavior->>'exit_edge')::boolean, updated_at` → Postgres alias'sız üç
    ifadeye aynı adı verdi → 7 sütun 5 anahtara düştü → r[6] IndexError.
    """
    import logging

    from app.database import _hybrid_row_factory

    class _D:                      # cursor.description taklidi
        name = "?column?"

    class _C:
        description = [type("C", (), {"name": n})()
                       for n in ("symbol", "n_tops", "?column?", "?column?", "updated_at")]

    build = _hybrid_row_factory(_C())
    with caplog.at_level(logging.WARNING, logger="scalper.database"):
        row = build(("TRUMPTRY", 43, 0.8, 16.3, "2026-12-01"))
    assert "çakışması" in caplog.text
    assert row["symbol"] == "TRUMPTRY"
    assert row[0] == "TRUMPTRY"
    assert row._n_kolon == 5
    with pytest.raises(IndexError) as e:
        row[6]
    assert "ALIAS" in str(e.value)
