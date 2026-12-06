"""M1 MACD gölge çıkış (2026-12-06) birim testleri."""

import asyncio

from app import macd_exit_shadow as m


def _rise_then_fall(n_up=50, n_down=6):
    closes = [100.0 + i * 0.5 for i in range(n_up)]
    closes += [closes[-1] - (i + 1) * 1.5 for i in range(n_down)]
    return closes


def test_turned_red_detects_single_flip():
    closes = _rise_then_fall()
    flips = [i for i in range(41, len(closes) + 1) if m.turned_red(closes[:i])]
    assert len(flips) == 1
    assert not m.turned_red([100.0 + i for i in range(60)])
    assert not m.turned_red([1.0] * 10)


def test_est_net_pct_costs():
    r = m.est_net_pct(100.0, 102.0, 0.001125)
    assert round(r, 4) == round((102 * 0.9995 / 100 - 1) * 100 - 0.225, 4)


class _Market:
    def __init__(self):
        self.k = {"timestamps": [], "closes": []}

    def get_ut_kline(self, symbol, tf):
        return self.k


def test_observe_arms_then_records_once(monkeypatch):
    mk = _Market()
    import app.state as state

    monkeypatch.setattr(state, "market", mk, raising=False)
    rows = []

    async def fake_insert(row):
        rows.append(row)

    monkeypatch.setattr(m, "_insert", fake_insert)
    monkeypatch.setenv("MACD_EXIT_ARM_PCT", "1.5")
    m.forget(7)
    trade = {"id": 7, "entry_price": 100.0, "entry_commission_pct": 0.001125}
    closes = _rise_then_fall()
    flip_at = next(i for i in range(41, len(closes) + 1) if m.turned_red(closes[:i]))

    def run(i, price, peak):
        mk.k = {"timestamps": [j * 60000 for j in range(i)], "closes": closes[:i]}
        return asyncio.run(m.observe(trade, "XTRY", price, peak))

    # Tepe eşik altında: silahlanmaz, kayıt yok.
    assert run(flip_at, 101.0, 101.0) is False
    m.forget(7)
    # Silahlanma anındaki mum yalnız referans; sonraki dönüş mumu kaydedilir.
    assert run(flip_at - 1, 110.0, 110.0) is False
    assert run(flip_at, 108.0, 110.0) is True
    assert run(flip_at + 1, 107.0, 110.0) is False
    assert len(rows) == 1 and rows[0]["trade_id"] == 7 and rows[0]["price"] == 108.0


def test_mode_off(monkeypatch):
    monkeypatch.setenv("MACD_EXIT_SHADOW_MODE", "off")
    assert asyncio.run(m.observe({"id": 1, "entry_price": 1.0}, "X", 2.0, 2.0)) is False
