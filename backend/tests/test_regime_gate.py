"""Ortak rejim kapısı (app/regime_gate.py) testleri."""

from app.regime_gate import regime_block_reason


def _m(**kw):
    base = {"is_btc_panic": False, "is_btc_above_ema200": True, "btc_trend_state": "SIDEWAYS", "fetch_error": False}
    base.update(kw)
    return base


def test_panic_blocks():
    assert regime_block_reason("ETHTRY", _m(is_btc_panic=True)) == "REGIME_BTC_PANIC"


def test_btc_itself_exempt():
    assert regime_block_reason("BTCTRY", _m(is_btc_panic=True)) is None


def test_bear_pressure_below_ema_blocks():
    assert regime_block_reason("ETHTRY", _m(is_btc_above_ema200=False, btc_trend_state="BEARISH_PRESSURE")) == (
        "REGIME_BEAR_PRESSURE"
    )


def test_below_ema_alone_passes_by_default(monkeypatch):
    monkeypatch.delenv("REGIME_GATE_BLOCK_BELOW_EMA200", raising=False)
    assert regime_block_reason("ETHTRY", _m(is_btc_above_ema200=False)) is None
    monkeypatch.setenv("REGIME_GATE_BLOCK_BELOW_EMA200", "1")
    assert regime_block_reason("ETHTRY", _m(is_btc_above_ema200=False)) == "REGIME_BELOW_EMA200"


def test_missing_data_fail_open_by_default(monkeypatch):
    monkeypatch.delenv("REGIME_GATE_FAIL_CLOSED", raising=False)
    assert regime_block_reason("ETHTRY", _m(fetch_error=True)) is None
    monkeypatch.setenv("REGIME_GATE_FAIL_CLOSED", "1")
    assert regime_block_reason("ETHTRY", _m(fetch_error=True)) == "REGIME_DATA_MISSING"


def test_disabled(monkeypatch):
    monkeypatch.setenv("REGIME_GATE_ENABLED", "0")
    assert regime_block_reason("ETHTRY", _m(is_btc_panic=True)) is None
