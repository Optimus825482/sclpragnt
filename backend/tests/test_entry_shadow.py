"""Giriş gölge kaydı (2026-12-06) birim testleri."""

import asyncio

from app import entry_shadow


def test_volume_pass_and_modes(monkeypatch):
    monkeypatch.setenv("ENTRY_VOLUME_RATIO_MIN", "0.85")
    assert entry_shadow.volume_pass(None) is None
    assert entry_shadow.volume_pass(0.84) is False
    assert entry_shadow.volume_pass(0.85) is True
    monkeypatch.setenv("ENTRY_VOLUME_RATIO_MAX", "2.5")
    assert entry_shadow.volume_pass(2.5) is True
    assert entry_shadow.volume_pass(2.51) is False
    monkeypatch.setenv("ENTRY_VOLUME_RATIO_MAX", "0")
    assert entry_shadow.volume_pass(50.0) is True
    monkeypatch.setenv("ENTRY_VOLUME_RATIO_MAX", "2.5")

    monkeypatch.setenv("ENTRY_VOLUME_FILTER_MODE", "shadow")
    assert entry_shadow.should_block_volume(0.5) is False
    monkeypatch.setenv("ENTRY_VOLUME_FILTER_MODE", "enforce")
    assert entry_shadow.should_block_volume(0.5) is True
    assert entry_shadow.should_block_volume(None) is False  # bilinmiyorsa açık
    assert entry_shadow.should_block_volume(1.2) is False
    assert entry_shadow.should_block_volume(9.0) is True
    monkeypatch.setenv("ENTRY_VOLUME_FILTER_MODE", "garbage")
    assert entry_shadow.volume_filter_mode() == "enforce"
    monkeypatch.delenv("ENTRY_VOLUME_FILTER_MODE")
    assert entry_shadow.volume_filter_mode() == "enforce"
    monkeypatch.delenv("ENTRY_CONFIRM_MODE", raising=False)
    assert entry_shadow.confirm_mode() == "enforce"


def test_summarize_path():
    s = entry_shadow.summarize_path(100.0, [101.0, 99.0, 102.0, 98.0])
    assert s["mfe_pct"] == 2.0
    assert s["mae_pct"] == -2.0
    assert s["ret_end_pct"] == -2.0
    assert round(s["confirmed_ret_end_pct"], 4) == round((98 / 101 - 1) * 100, 4)

    # 1. dakika sinyal altında → teyit yok
    s2 = entry_shadow.summarize_path(100.0, [99.5, 103.0])
    assert s2["confirmed_ret_end_pct"] is None
    assert s2["mfe_pct"] == 3.0

    assert entry_shadow.summarize_path(0, [1.0])["mfe_pct"] is None
    assert entry_shadow.summarize_path(100.0, [])["mfe_pct"] is None


def test_record_disabled_noop(monkeypatch):
    monkeypatch.setenv("ENTRY_SHADOW_ENABLED", "0")
    called = []

    async def fake_insert(row):
        called.append(row)
        return 1

    monkeypatch.setattr(entry_shadow, "_insert", fake_insert)
    asyncio.run(entry_shadow.record("XTRY", 1.0, source="super_scan", score=90, volume_ratio=0.5, blocked=False))
    assert called == []


def test_record_starts_tracker(monkeypatch):
    monkeypatch.setenv("ENTRY_SHADOW_ENABLED", "1")
    rows = []

    async def fake_insert(row):
        rows.append(row)
        return 7

    tracked = []

    async def fake_track(row_id, symbol, price, started):
        tracked.append((row_id, symbol, price))

    monkeypatch.setattr(entry_shadow, "_insert", fake_insert)
    monkeypatch.setattr(entry_shadow, "_track", fake_track)
    monkeypatch.setenv("ENTRY_VOLUME_FILTER_MODE", "shadow")
    monkeypatch.setenv("ENTRY_VOLUME_RATIO_MIN", "0.85")

    async def go():
        await entry_shadow.record("XTRY", 2.0, source="super_scan", score=91, volume_ratio=0.6, blocked=False)
        await asyncio.sleep(0)

    asyncio.run(go())
    assert rows[0]["volume_pass"] is False and rows[0]["volume_mode"] == "shadow"
    assert tracked == [(7, "XTRY", 2.0)]


def test_decision_label():
    assert entry_shadow.decision_label({"status": "blocked", "reason": "x"}) == "blocked:x"
    assert entry_shadow.decision_label({"status": "opened"}) == "opened"
    assert entry_shadow.decision_label(None) is None
