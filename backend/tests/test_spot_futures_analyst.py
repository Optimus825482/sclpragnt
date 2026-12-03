import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import database  # noqa: E402
from app.routers import llm_chat  # noqa: E402
from app.spot_futures_analyst import (  # noqa: E402
    classify_spot_futures_signals,
    compute_position_plan,
)


def test_classify_spot_futures_signals():
    aligned = classify_spot_futures_signals(
        {
            "futures_bsr_5m_last5": [1.10, 1.45],
            "global_5m_tbr_last4": [54.0, 59.0],
            "global_vol_usdt_m": 25.0,
            "dist_ema20_pct": 1.4,
            "wick_5m_curr_pct": 15.0,
            "wick_5m_prev_pct": 10.0,
        }
    )
    assert aligned == ["SPOT_FUTURES_ALIGNED"]

    diverged = classify_spot_futures_signals(
        {
            "futures_bsr_5m_last5": [1.18, 2.43],
            "global_5m_tbr_last4": [49.1, 34.5],
            "global_vol_usdt_m": 2.51,
            "dist_ema20_pct": 4.1,
            "wick_5m_curr_pct": 62.0,
            "wick_5m_prev_pct": 0.0,
        }
    )
    assert set(diverged) == {
        "FUTURES_ONLY_DIVERGENCE",
        "THIN_LIQUIDITY",
        "OVEREXTENDED",
        "UPPER_WICK_REJECTION",
        "BUYER_EXHAUSTION",
    }


def test_compute_position_plan_tiers():
    early = compute_position_plan(7.22, 7.25, 7.18)
    assert early is not None
    assert early["breakeven_stop_try"] is None
    assert early["trailing_stop_try"] is None

    be = compute_position_plan(7.29, 7.31, 7.18)
    assert be is not None
    assert be["breakeven_stop_try"] == round(7.18 * 1.0015, 6)
    assert be["trailing_stop_try"] is None

    trail = compute_position_plan(7.40, 7.47, 7.18)
    assert trail is not None
    assert trail["breakeven_stop_try"] == round(7.18 * 1.0015, 6)
    assert trail["trailing_stop_try"] == round(7.47 * 0.985, 6)


def test_llm_skill_and_tool_wired():
    assert database.SPOT_FUTURES_SKILL_NAME == "Spot-Vadeli Uyumsuzluk & Karşılaştırma Analisti"
    assert "compare_spot_futures_symbols" in database.SPOT_FUTURES_SKILL_INSTRUCTIONS
    assert llm_chat.LLM_SPOT_FUTURES_COMPARE_TOOL["function"]["name"] == "compare_spot_futures_symbols"
    assert "compare_spot_futures_symbols" in llm_chat.LLM_NON_ADMIN_TOOL_ALLOWLIST
