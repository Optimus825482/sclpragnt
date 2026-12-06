"""Akıllı eşik + çıkış ölçümü (2026-12-06, Erkan onayı "A + B")."""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import trailing_guard as tg  # noqa: E402


@pytest.fixture(autouse=True)
def _reset():
    tg.reset_for_tests()
    yield
    tg.reset_for_tests()


def _guard(atr=0.0, giveback=None):
    st = tg.enable(1, "X_TRY", 100.0, giveback_pct=giveback, arm_profit_pct=1.0)
    st.giveback_source = "atr"
    tg.apply_atr(st, atr, now=1.0)
    return st


def test_oynak_coinde_silahlanma_atr_ile_ertelenir():
    st = _guard(atr=4.0)  # eşik max(1, 0,5×4) = %2
    assert tg.evaluate(st, 101.5) is None
    assert not st.armed
    tg.evaluate(st, 102.1)
    assert st.armed


def test_sakin_coinde_eski_esik():
    st = _guard(atr=1.0)  # 0,5×1 < 1 → %1
    tg.evaluate(st, 101.1)
    assert st.armed


def test_komisyon_tabani():
    st = tg.enable(1, "Y_TRY", 100.0, giveback_pct=50, arm_profit_pct=0.5)
    tg.evaluate(st, 100.8)  # kâr kuralı 100,32 < taban 100,35
    assert st.trigger_price == pytest.approx(100.0 * (1 + tg.BREAKEVEN_PCT / 100))


def test_taban_kucuk_kar_da_aninda_tetik_uretmez():
    st = tg.enable(1, "Z_TRY", 100.0, giveback_pct=50, arm_profit_pct=0.2)
    assert tg.evaluate(st, 100.3) is None  # tepe < 2×taban → taban devrede değil


def test_kademeli_sikilasma():
    st = _guard(atr=3.0)  # giveback 3,6
    tg.evaluate(st, 108.0)  # kâr %8 < 3×3 → henüz sıkılaşma yok
    assert st.trigger_price == pytest.approx(108.0 * (1 - 0.036))
    tg.evaluate(st, 110.0)  # kâr %10 ≥ 9 → 3,6×0,75 = 2,7
    assert st.trigger_price == pytest.approx(110.0 * (1 - 0.027))


def test_sikilasma_alt_siniri_yuzde_iki():
    st = _guard(atr=2.0)  # 2,4×0,75 = 1,8 → en az %2
    tg.evaluate(st, 107.0)
    assert st.trigger_price == pytest.approx(107.0 * 0.98)


def test_tetik_yalniz_yukari_gider():
    st = _guard(atr=2.0)
    tg.evaluate(st, 104.0)
    once = st.trigger_price
    tg.apply_atr(st, 10.0, now=10_000.0)  # ATR genişledi → giveback 12
    tg.evaluate(st, 103.5)
    assert st.trigger_price == pytest.approx(once)


def test_atr_yoksa_default_kaynak_atr_ye_doner():
    st = tg.enable(1, "W_TRY", 100.0, arm_profit_pct=1.0)
    st.giveback_source = "default"
    tg.apply_atr(st, 3.0, now=5.0)
    assert st.giveback_source == "atr"
    assert st.giveback_pct == pytest.approx(3.6)


def test_manuel_giveback_atr_ile_ezilmez():
    st = tg.enable(1, "M_TRY", 100.0, giveback_pct=7, arm_profit_pct=1.0)
    st.giveback_source = "manual"
    tg.apply_atr(st, 3.0, now=5.0)
    assert st.giveback_pct == 7
    assert st.atr_pct == 3.0


def test_atr_tazeleme_zamani():
    st = _guard(atr=2.0)
    assert not tg.atr_refresh_due(st, now=1.0 + tg.ATR_REFRESH_SEC - 1)
    assert tg.atr_refresh_due(st, now=1.0 + tg.ATR_REFRESH_SEC)


def test_atr_kalici_kayitta():
    st = _guard(atr=2.5)
    rec = tg.to_record(st)
    assert rec["atr_pct"] == 2.5
    tg.reset_for_tests()
    back = tg.restore(rec)
    assert back.atr_pct == 2.5


def test_cikis_olcumu():
    row = {
        "entry_price": 100.0, "peak_price": 105.0, "decision_price": 103.0,
        "fill_price": 102.9, "post_high_30m": 108.0,
    }
    m = tg.exit_metrics(row)
    assert m["peak_gain_pct"] == pytest.approx(5.0)
    assert m["realized_gross_pct"] == pytest.approx(2.9)
    assert m["captured_ratio"] == pytest.approx(0.58)
    assert m["slippage_pct"] == pytest.approx(-0.097, abs=1e-3)
    assert m["missed_after_exit_pct"] == pytest.approx(4.956, abs=1e-3)
    s = tg.summarize_exits([row, {"entry_price": 100.0, "peak_price": 0}])
    assert s["count"] == 2
    assert s["avg_peak_gain_pct"] == pytest.approx(5.0)
