"""Masaüstü ml_engine.rs taşıması: ağaç değerlendirici, 90g TRY ML ve Meta-ML Hakemi."""
import math

import pytest

from app import snapshot_rise_ml as ml

NAN = float("nan")
TREE = [[[0, 1.0, 1, 2, 1], [0.5], [-0.5]]]  # [özellik, eşik, sol, sağ, eksikse sol]


def _sig(x):
    return 1.0 / (1.0 + math.exp(-x))


def test_tree_walk_matches_rust_semantics():
    assert ml.eval_trees(TREE, 0.2, [1.0]) == pytest.approx(_sig(0.7))  # değer <= eşik → sol
    assert ml.eval_trees(TREE, 0.2, [1.01]) == pytest.approx(_sig(-0.3))
    assert ml.eval_trees(TREE, 0.0, [NAN]) == pytest.approx(_sig(0.5))  # eksik → missing_left
    right = [[[0, 1.0, 1, 2, 0], [0.5], [-0.5]]]
    assert ml.eval_trees(right, 0.0, [NAN]) == pytest.approx(_sig(-0.5))
    assert ml.eval_trees(right, 0.0, []) == pytest.approx(_sig(-0.5))  # dizide olmayan özellik de eksik
    assert ml.eval_trees([[]], 0.0, [1.0]) == 0.5


def test_isotonic_interpolation():
    xs, ys = [0.1, 0.3, 0.5], [0.0, 0.2, 0.8]
    assert ml.iso(0.05, xs, ys) == 0.0 and ml.iso(0.9, xs, ys) == 0.8
    assert ml.iso(0.2, xs, ys) == pytest.approx(0.1) and ml.iso(0.4, xs, ys) == pytest.approx(0.5)
    assert ml.iso(0.4, [], []) == 0.4


def test_embedded_models_match_desktop_assets():
    assert len(ml.META_FEATURES) == 76 and len(ml.BASE_FEATURES) == 18
    meta, base = ml.meta_model(), ml.base_model()
    assert (len(meta["trees"]), len(meta["features"])) == (80, 81) and (len(base["trees"]), len(base["features"])) == (100, 18)
    assert [n.replace("spot_fut_basis_pct", "basis_pct") for n in meta["features"][:76]] == list(ml.META_FEATURES)
    assert ml.thresholds() == (50.0, 60.0)
    used = {nd[0] for t in meta["trees"] for nd in t if len(nd) >= 5}
    missing = {ml.META_FEATURES[i] for i in used if i < 76} - ml.PORTED
    assert not missing, f"model taşınmamış özellik kullanıyor: {missing}"


def test_predictions_are_bounded_and_use_features():
    empty = ml.predict_meta_hakem({}, "")
    assert 0.0 <= empty <= 99.0
    strong = {"minus_di14": 10.0, "cvd_20_pct": 30.0, "ch24": 9.0, "mom_accel": 2.0, "adx14": 35.0}
    weak = {"minus_di14": 35.0, "cvd_20_pct": -30.0, "ch24": 9.0, "mom_accel": -2.0, "adx14": 10.0}
    assert ml.predict_meta_hakem(strong, "TEMİZ") != ml.predict_meta_hakem(weak, "TEMİZ")
    p90 = ml.predict_90d({"r15": 1.0, "atr14_pct": 1.5, "taker_buy_pct_last": 60.0, "quote_vol_24h_try": 2.4e7})
    assert 0.0 <= p90 <= 99.0 and 0.0 <= ml.predict_90d({}) <= 99.0


def test_feature_vectors_follow_rust_order():
    v = ml.meta_vector({"ch24": 1.0, "up24h": 2.0, "g_buy": None, "ema_ribbon_bull": True, "vpvr_pos": "ABOVE_VA",
                        "ichi_cloud_pos": "BELOW", "h60_up": 3.0, "h60_prob": 55.0, "basis_pct": -0.2}, "2.DALGA")
    assert len(v) == 81 and v[:2] == [1.0, 2.0] and math.isnan(v[49]) and v[52] == -0.2 and v[64] == 1.0
    assert v[72:76] == [3.0, 55.0, 1.0, 0.0] and v[76:] == [0.0, 0.0, 0.0, 1.0, 0.0]
    assert ml.meta_vector({}, "A+")[80] == 1.0 and ml.meta_vector({}, "A+ ROKET")[80] == 0.0
    b = ml.base_vector({"taker_buy_pct_last": 150.0, "g_buy": None, "quote_vol_24h_try": 2400.0, "r15": 0.5})
    assert len(b) == 18 and b[0] == 0.5 and b[8] == 100.0 and math.isnan(b[14]) and b[15] == 1.0 and b[17] == 100.0
