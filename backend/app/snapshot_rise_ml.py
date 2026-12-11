"""Rozet taraması ML katmanı — masaüstü tarayıcının `src/ml_engine.rs` dosyasının birebir taşıması.

İki gömülü model (`app/data/snapshot_rise/`, masaüstü `assets/` kopyaları):
  * `v4_ml_model.json`      — 1. katman, 90 günlük TRY ML (100 ağaç, 18 özellik, izotonik kalibrasyon)
  * `meta_hakem_model.json` — 2. katman, Meta-ML Hakemi (80 ağaç, 81 özellik)

Masaüstünde model yeniden eğitilirse (`scripts/train_meta_hakem.py`) iki JSON buraya da kopyalanmalı.
Özellik sırası Rust dizileriyle aynıdır; satırda olmayan özellik NaN gider (ağaç `missing_left` yolunu izler).
`PORTED`: `snapshot_rise.evaluate` tarafından gerçekten hesaplanan özellikler — yeni model taşınmamış bir
özellik kullanırsa test düşer.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).resolve().parent / "data" / "snapshot_rise"
NAN = float("nan")

#: predict_meta_hakem özellik sırası (ilk 76; ardından 5 rozet bayrağı gelir).
META_FEATURES = (
    "ch24", "up24h", "quote_vol_24h_try", "last_bar_vol_try", "ema9_20_spread_pct", "ema20_50_spread_pct",
    "dist_ema", "dist_ema50", "dist_sma99", "adx14", "plus_di14", "minus_di14", "supertrend_dist_pct", "rsi14",
    "rsi7", "stoch_k", "mfi14", "cci20", "cmf20", "chop14", "aroon_osc", "linreg_slope_20_pct", "linreg_r2_20",
    "kc_pos", "mom_accel", "consec_green", "atr14_pct", "bb_width_pct", "bb_pos", "dist_vwap_pct", "vol_ratio",
    "vol_zscore_20", "cvd_20_pct", "taker_buy_pct_last", "obv_slope_12_pct", "candle_body_pct", "upper_wick_pct",
    "lower_wick_pct", "dist_poc_pct", "dist_high20", "dist_low20", "range_pos_20", "rs_vs_btc_24h",
    "btc_ratio_1h_pct", "btc_ratio_4h_pct", "corr_btc_60", "beta_btc_60", "market_breadth_up_pct", "btc_ch24",
    "g_buy", "f_ratio", "funding_rate_pct", "basis_pct", "oi_change_1h_pct", "top_ls_ratio", "mtf_15m_rsi14",
    "mtf_1h_rsi7", "spread_pct", "ob_imbalance_20", "adr14_pct", "adr_used_pct", "r15", "r1h", "r4h",
    "ema_ribbon_bull", "supertrend_bull", "ichi_tk_bull", "hma16_rising", "macd_hist_rising", "mtf_aligned_bull",
    "has_futures", "donchian_breakout_up", "h60_up", "h60_prob", "vpvr_above", "ichi_above",
)
#: predict_90d_ml özellik sırası (adlar bu modüldeki türetilmiş değerlerdir).
BASE_FEATURES = (
    "r15", "r1h", "r4h", "dist_ema", "dist_sma99", "dist_high20", "vol_ratio", "atr14_pct", "cvd_buy", "mfi14",
    "vol_zscore_20", "bb_width_pct", "chop14", "adx14", "g_tbr15", "tbr_last", "upper_wick_pct", "qv_1h",
)
#: `snapshot_rise.evaluate` satırında bulunan Hakem özellikleri.
PORTED = frozenset({
    "ch24", "up24h", "quote_vol_24h_try", "last_bar_vol_try", "dist_ema", "dist_sma99", "adx14", "plus_di14",
    "minus_di14", "supertrend_dist_pct", "rsi14", "mfi14", "cci20", "chop14", "linreg_slope_20_pct", "linreg_r2_20",
    "mom_accel", "atr14_pct", "bb_width_pct", "vol_ratio", "vol_zscore_20", "cvd_20_pct", "taker_buy_pct_last",
    "upper_wick_pct", "dist_high20", "rs_vs_btc_24h", "btc_ratio_1h_pct", "btc_ratio_4h_pct", "btc_ch24", "g_buy",
    "f_ratio", "funding_rate_pct", "basis_pct", "mtf_15m_rsi14", "mtf_1h_rsi7", "spread_pct", "ob_imbalance_20",
    "adr14_pct", "adr_used_pct", "r15", "r1h", "r4h", "ema_ribbon_bull", "supertrend_bull", "hma16_rising",
    "macd_hist_rising", "mtf_aligned_bull", "donchian_breakout_up", "h60_up", "h60_prob", "vpvr_above", "ichi_above",
})


def _load(name: str) -> dict:
    with open(_DIR / name, encoding="utf-8") as fh:
        return json.load(fh)


@lru_cache(maxsize=1)
def meta_model() -> dict:
    return _load("meta_hakem_model.json")


@lru_cache(maxsize=1)
def base_model() -> dict:
    return _load("v4_ml_model.json")


def thresholds() -> tuple[float, float]:
    """(rozet onay eşiği %, Hakem'in tek başına giriş eşiği %)."""
    m = meta_model()
    return float(m["thr_gate_pct"]), float(m["thr_direct_pct"])


def eval_trees(trees: list, baseline: float, feats: list[float]) -> float:
    """Yaprak `[değer]`, düğüm `[özellik, eşik, sol, sağ, eksikse_sol]`; toplam skorun sigmoid'i."""
    score = float(baseline)
    for tree in trees:
        if not tree:
            continue
        idx = 0
        while True:
            node = tree[idx]
            if len(node) == 1:
                score += float(node[0])
                break
            feat, thr, left, right, missing_left = int(node[0]), float(node[1]), int(node[2]), int(node[3]), node[4]
            value = feats[feat] if feat < len(feats) else NAN
            go_left = (int(missing_left) == 1) if value != value else value <= thr
            idx = left if go_left else right
    return 1.0 / (1.0 + math.exp(-score))


def iso(raw: float, xs: list[float], ys: list[float]) -> float:
    """İzotonik kalibrasyon: düğümler arasında doğrusal, uçlarda sabit."""
    n = len(xs)
    if n == 0 or n != len(ys):
        return raw
    if raw <= xs[0]:
        return ys[0]
    if raw >= xs[-1]:
        return ys[-1]
    lo, hi = 0, n - 1
    while hi - lo > 1:
        mid = (lo + hi) >> 1
        if xs[mid] <= raw:
            lo = mid
        else:
            hi = mid
    span = xs[hi] - xs[lo]
    return ys[lo] + (ys[hi] - ys[lo]) * (raw - xs[lo]) / span if span > 0 else ys[lo]


def _num(value) -> float:
    if value is None:
        return NAN
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return NAN


def _clamp(value: float, low: float, high: float) -> float:
    return value if value != value else min(max(value, low), high)


def meta_vector(f: dict, badge_tag: str) -> list[float]:
    row = {**f, "vpvr_above": f.get("vpvr_pos") == "ABOVE_VA" if "vpvr_pos" in f else None,
           "ichi_above": f.get("ichi_cloud_pos") == "ABOVE" if "ichi_cloud_pos" in f else None}
    tag = badge_tag or ""
    flags = ["TEMİZ" in tag, "ELİT" in tag, "ERKEN" in tag, "2.DALGA" in tag, tag == "A+"]
    return [_num(row.get(name)) for name in META_FEATURES] + [1.0 if x else 0.0 for x in flags]


def base_vector(f: dict) -> list[float]:
    taker = _num(f.get("taker_buy_pct_last"))
    qv24 = _num(f.get("quote_vol_24h_try"))
    row = {**f, "cvd_buy": _clamp(taker, 0.0, 100.0), "g_tbr15": _clamp(_num(f.get("g_buy")), 0.0, 100.0),
           "tbr_last": _clamp(taker / 100.0, 0.0, 1.0), "qv_1h": qv24 if qv24 != qv24 else max(qv24 / 24.0, 0.0)}
    return [_num(row.get(name)) for name in BASE_FEATURES]


def predict_meta_hakem(f: dict, badge_tag: str) -> float:
    """2. katman: adayın/rozetin hedefe ulaşma olasılığı (0–99 %)."""
    m = meta_model()
    return min(max(eval_trees(m["trees"], m["baseline"], meta_vector(f, badge_tag)) * 100.0, 0.0), 99.0)


def predict_90d(f: dict) -> float:
    """1. katman: 90 günlük TRY ML (0–99 %), izotonik kalibrasyon + %8 ham karışım."""
    m = base_model()
    raw = eval_trees(m["trees"], m["baseline"], base_vector(f))
    cal = iso(raw, m.get("iso_x") or [], m.get("iso_y") or [])
    return min(max(min(max(cal + 0.08 * (raw - cal), 0.0), 0.99) * 100.0, 0.0), 99.0)
