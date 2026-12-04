import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.routers import auto_paper as ap  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


def _settings():
    return {
        "enabled": True,
        "min_score": 65.0,
        "allowed_modes": ["trend_devam"],
        "min_atr_pct": 1.0,
        "trailing_enabled": True,
    }


def test_llm_second_eye_autonomous_entry_blocked(monkeypatch):
    monkeypatch.setattr(ap.config, "SUPER_SCAN_ONLY", False)
    with patch.object(ap, "get_auto_paper_settings", AsyncMock(return_value=_settings())):
        _s, block, _sym, _rule = _run(ap._entry_context({"symbol": "OPGTRY", "source": "llm_second_eye", "score": 95}))
    assert block is not None
    assert block["reason"] == "llm_entry_disabled"


def test_short_squeeze_without_macd_or_momentum_blocked(monkeypatch):
    monkeypatch.setattr(ap.config, "SUPER_SCAN_ONLY", True)
    with patch.object(ap, "get_auto_paper_settings", AsyncMock(return_value=_settings())):
        _s, block, _sym, _rule = _run(
            ap._entry_context(
                {
                    "symbol": "OPGTRY",
                    "source": "super_scan",
                    "score": 82,
                    "atr_pct": 1.5,
                    "scan_evidence": {"sources": ["short_squeeze", "velocity"]},
                }
            )
        )
        assert block is not None
        assert block["reason"] == "unprofitable_source_short_squeeze"

        # macd_mtf teyidi varsa geçebilmeli
        _s2, block2, _sym2, _rule2 = _run(
            ap._entry_context(
                {
                    "symbol": "OPGTRY",
                    "source": "super_scan",
                    "score": 82,
                    "atr_pct": 1.5,
                    "scan_evidence": {"sources": ["short_squeeze", "macd_mtf", "velocity"]},
                }
            )
        )
        assert block2 is None
