import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.futures_ignition import classify_ignition  # noqa: E402
from app.main import _format_exit_telemetry  # noqa: E402


def test_classify_ignition_tiers():
    # IGNITION: 2 bar BSR >= 1.60, GL TBR >= 0.60, Vol >= 2.0, 0.5 <= ret15 <= 4.5, above EMA20
    assert classify_ignition(1.85, 1.65, 0.64, 2.4, 1.8, True) == "IGNITION"

    # BUILDING: tek bar BSR >= 1.50, GL TBR >= 0.56, Vol >= 1.5, ret15 >= 0.2, above EMA20
    assert classify_ignition(1.70, 1.15, 0.58, 1.8, 0.9, True) == "BUILDING"

    # WATCH: BSR >= 1.35, GL TBR >= 0.53, ret15 > -0.5
    assert classify_ignition(1.42, 1.10, 0.54, 1.1, 0.0, False) == "WATCH"

    # Overextended (> 4.5%) IGNITION olmaz; BUILDING veya WATCH olabilir
    assert classify_ignition(1.90, 1.70, 0.65, 2.8, 5.2, True) == "BUILDING"

    # EMA20 altı -> IGNITION veya BUILDING olmaz, yalnızca WATCH olabilir
    assert classify_ignition(1.90, 1.70, 0.65, 2.8, 1.5, False) == "WATCH"

    # Zayıf BSR veya zayıf TBR -> None
    assert classify_ignition(1.20, 1.10, 0.60, 2.5, 1.0, True) is None
    assert classify_ignition(1.70, 1.60, 0.49, 2.5, 1.0, True) is None
    assert classify_ignition(None, 1.60, 0.60, 2.5, 1.0, True) is None


def test_format_exit_telemetry():
    assert _format_exit_telemetry({"global_tbr": 0.62, "futures_bsr": 1.31, "upper_wick_ratio": 0.18}) == (
        "GL %62 · BSR 1.31 · Fitil 0.18"
    )
    assert _format_exit_telemetry({"global_tbr": 0.55, "futures_bsr": None, "upper_wick_ratio": None}) == "GL %55"
    assert _format_exit_telemetry({}) == "GL/BSR —"
