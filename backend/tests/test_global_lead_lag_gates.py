import asyncio
import types
from unittest import mock

from app import global_lead_lag
from app.config import config


def _run(coro):
    return asyncio.run(coro)


def test_super_scan_only_blocks_paper_open(monkeypatch):
    monkeypatch.setattr(config, "SUPER_SCAN_ONLY", True, raising=False)
    monkeypatch.delenv("GLOBAL_LEAD_LAG_PAPER_BYPASS_SUPER_SCAN", raising=False)
    an = types.SimpleNamespace(positions={})
    r = _run(global_lead_lag._open_tr_paper_trade(an, "ABCTRY", 1.0, 2.0, 10, {}, 80.0))
    assert r == {"status": "blocked", "reason": "super_scan_only"}


def test_regime_gate_blocks_when_bypass_on(monkeypatch):
    monkeypatch.setattr(config, "SUPER_SCAN_ONLY", True, raising=False)
    monkeypatch.setenv("GLOBAL_LEAD_LAG_PAPER_BYPASS_SUPER_SCAN", "1")
    an = types.SimpleNamespace(positions={})
    with mock.patch("app.regime_gate.regime_block_reason", return_value="REGIME_BTC_PANIC"):
        r = _run(global_lead_lag._open_tr_paper_trade(an, "ABCTRY", 1.0, 2.0, 10, {}, 80.0))
    assert r["status"] == "blocked" and "REGIME_BTC_PANIC" in r["reason"]
