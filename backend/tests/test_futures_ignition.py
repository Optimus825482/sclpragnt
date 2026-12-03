import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.futures_ignition import _compute_bar_metrics, classify_ignition  # noqa: E402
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
        "Global Alım %62 · Vadeli Alıcı 1.31× · Üst Fitil %18"
    )
    assert _format_exit_telemetry({"global_tbr": 0.55, "futures_bsr": None, "upper_wick_ratio": None}) == (
        "Global Alım %55"
    )
    assert _format_exit_telemetry({}) == "Global/Vadeli veri yok"


def test_compute_bar_metrics_no_candle_open_drop():
    base_ts = 1_700_000_000_000
    klines = []
    for i in range(22):
        # İlk 21 bar normal hacim=100, kapalı bar (-2) patlama hacmi=300 (TBR %65, fitil 0.20)
        vol = 300.0 if i == 21 else 100.0
        tbv = vol * 0.65
        klines.append(
            [
                base_ts + i * 300_000,
                10.0,
                10.5,
                9.5,
                10.3,
                vol / 10.0,
                base_ts + (i + 1) * 300_000 - 1,
                vol,
                50,
                tbv / 10.0,
                tbv,
                0,
            ]
        )
    # Yeni açılan 5m mum (30 saniye geçmiş, hacim 10, sahte fitil 1.00)
    open_ms = base_ts + 22 * 300_000
    klines.append([open_ms, 10.3, 10.4, 10.3, 10.3, 1.0, open_ms + 299_999, 10.0, 2, 0.5, 5.0, 0])

    m = _compute_bar_metrics(klines, now_ms=open_ms + 30_000)
    assert m is not None
    assert abs(m["vol_ratio_5m"] - 3.0) < 1e-6
    assert abs(m["global_tbr"] - ((195.0 + 5.0) / 310.0)) < 1e-6
    assert abs(m["upper_wick_ratio"] - 0.20) < 1e-6
