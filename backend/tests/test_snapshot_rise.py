"""Tarama snapshot "YÜKSELİR'e yeni geçiş" → kapısız otonom PAPER (2026-12-10)."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app import snapshot_rise as sr
from app.routers import auto_paper


T0 = 1_700_000_000_000
NOW_MS = T0 + 10_000 * 300_000


def _klines(closes, qv_last=200.0, spread=0.001, taker=0.5):
    rows = []
    for i, c in enumerate(closes):
        t = T0 + i * 300_000
        rows.append([t, c, c * (1 + spread), c * (1 - spread), c, 10.0, t + 299_999, 100.0, 5, 0, 100.0 * taker, 0])
    rows[-1][7] = qv_last
    return rows


RISING = [100.0 + i * 0.1 for i in range(120)]
FALLING = [100.0 - i * 0.1 for i in range(120)]


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    sr._LAST_HIGH_AT.clear()
    sr._LAST_OPEN_AT.clear()
    sr._RECENT.clear()
    sr._LAST_ROWS.clear()
    monkeypatch.setattr(sr, "_WARMED", False)
    sr.STATS["blocked"].clear()
    for name in ("SNAPSHOT_RISE_ENABLED", "SNAPSHOT_RISE_GAP_MIN", "SNAPSHOT_RISE_COOLDOWN_MIN"):
        monkeypatch.delenv(name, raising=False)


# scan_snapshots.csv'den gerçek satırlar: (dist_ema, r15, r1h, r4h, g_buy, f_ratio, dist_high20, vol_ratio) → skor.
REAL_ROWS = [
    ((-0.58, -0.95, -0.39, -0.2, 39.2, 0.37, -1.17, 0.63), -4),   # HYPETRY 09.12 02:54
    ((1.26, 0.0, 0.89, 3.51, 57.5, None, -2.93, 0.02), 6),        # CKBTRY 11.12 00:00
    ((-0.57, -0.5, -0.5, -0.84, 4.7, None, -1.33, 0.0), -3),      # AIGENSYNTRY 11.12 00:00
]


@pytest.mark.parametrize("args,score", REAL_ROWS)
def test_subscores_match_real_snapshots(args, score):
    assert sr.subscores(*args)["score"] == score


def test_subscore_thresholds():
    base = dict(dist_ema=1.0, r15=1.0, r1h=1.0, r4h=1.0, g_buy=None, f_ratio=None, dist_high20=-1.0, vol_ratio=1.0)
    full = sr.subscores(**base)
    assert (full["s_trend"], full["s_mom"], full["s_high"], full["s_vol"], full["score"]) == (2, 2, 2, 1, 7)
    assert sr.subscores(**{**base, "dist_ema": 5.0})["s_trend"] == 1
    assert sr.subscores(**{**base, "dist_ema": 0.0})["s_trend"] == -1
    assert sr.subscores(**{**base, "vol_ratio": 0.99})["s_vol"] == 0
    assert [sr.subscores(**{**base, "g_buy": g})["s_global"] for g in (55, 45, 42, 38, 37.9)] == [2, 1, 0, -1, -2]
    assert [sr.subscores(**{**base, "f_ratio": f})["s_fut"] for f in (1.6, 1.3, 0.8, 0.6, 0.59)] == [2, 1, 0, -1, -2]
    assert sr.subscores(**{**base, "g_buy": 44.0, "f_ratio": 1.45})["s_trap"] == -2
    assert sr.subscores(**{**base, "g_buy": 52.0, "f_ratio": 1.3})["s_trap"] == 2
    assert [sr.subscores(**{**base, "dist_high20": h})["s_high"] for h in (-2.0, -5.0, -8.0)] == [1, 0, -1]


def test_evaluate_and_flow_inputs():
    usd = _klines([1.0] * 6, taker=0.6)
    fut = _klines([1.0] * 6, taker=0.6)
    now = usd[-1][6] - 1  # son mum açık → kapalı son 2 mum kullanılır
    up = sr.evaluate("XTRY", _klines(RISING), 8.0, usd, fut, now)
    assert up["g_buy"] == pytest.approx(60.0) and up["f_ratio"] == pytest.approx(1.5)
    assert (up["s_trend"], up["s_mom"], up["s_global"], up["s_fut"], up["s_trap"], up["s_high"], up["s_vol"]) == (
        2, 2, 2, 1, 2, 2, 1)
    assert up["score_v1"] == 12 and 0 <= up["score"] <= 100 and up["dir"] == sr.direction(up["score"])
    bare = sr.evaluate("XTRY", _klines(RISING), 8.0)
    assert bare["g_buy"] is None and bare["f_ratio"] is None and bare["score_v1"] == 7
    down = sr.evaluate("XTRY", _klines(FALLING, qv_last=50.0), 8.0)
    assert (down["s_trend"], down["s_mom"], down["s_vol"]) == (-1, -2, 0)
    assert sr.evaluate("XTRY", _klines(RISING[:60]), 8.0) is None


def test_vol_regime_percentiles():
    calm = [100.0] * 150
    quiet = sr.evaluate("XTRY", _klines(calm), 8.0)
    assert quiet["vol_regime"] == "HIGH"  # sabit ATR: atr14 ≥ p66 (scanner ile aynı eşitlik kuralı)
    rows = _klines(calm)
    for r in rows[-10:]:
        r[2], r[3] = 100.0 * 1.02, 100.0 * 0.98
    assert sr.evaluate("XTRY", rows, 8.0)["vol_regime"] == "HIGH"
    rows = _klines(calm, spread=0.02)
    for r in rows[-40:]:
        r[2], r[3] = 100.0 * 1.0005, 100.0 * 0.9995
    assert sr.evaluate("XTRY", rows, 8.0)["vol_regime"] == "LOW"


FEATS = {"r4h": 0.0, "dist_high20": -10.0, "dist_ema": 1.0, "ch24": 9.0, "score": 75, "atr14_pct": 1.5, "chop14": 50.0, "rsi14": 65.0, "minus_di14": 15.0,
         "supertrend_bull": True, "ichi_cloud_pos": "ABOVE", "vpvr_pos": "ABOVE_VA", "ema_ribbon_bull": True,
         "cvd_20_pct": 5.0, "h60_prob": 61.0, "h60_up": 1.6, "basis_pct": 0.0, "btc_ratio_4h_pct": 3.5,
         "is_trap": False, "r15": 1.5, "adx14": 30.0, "ob_imbalance_20": 0.0, "adr_used_pct": 80.0}


def _badge(**over):
    return sr.classify({**FEATS, **over})["badge"]


def test_badges_follow_scanner_priority():
    # main.rs sırası: ERKEN ROKET > TEMİZ A++ > A+ ROKET > ELİT SKOR > A+ YÜKSELİR
    assert _badge() == "ERKEN_ROKET"
    assert _badge(btc_ratio_4h_pct=2.9) == "TEMIZ"
    assert _badge(minus_di14=20.0) == "TEMIZ"
    not_clean = {"ch24": 14.0, "btc_ratio_4h_pct": 0.0, "h60_prob": 57.0}  # TEMİZ değil
    # sade ROKET kaldırıldı: ham roket A+ değilse rozet yok
    assert _badge(**not_clean) is None
    a_plus_rocket = sr.classify({**FEATS, "ch24": 14.0, "btc_ratio_4h_pct": 0.0, "h60_prob": 60.0,
                                 "vpvr_pos": "ABOVE_VA", "basis_pct": 0.0})
    assert a_plus_rocket["is_clean_trend"] and a_plus_rocket["badge"] == "TEMIZ"  # TEMİZ, A+ ROKET'i kapsar
    assert _badge(ch24=14.0, btc_ratio_4h_pct=0.0, vpvr_pos="IN_VA") == "A_PLUS"
    assert _badge(ch24=14.0, btc_ratio_4h_pct=0.0, vpvr_pos="IN_VA", score=84) == "ELIT"  # ELİT, A+'dan önce
    assert _badge(ch24=14.0, btc_ratio_4h_pct=0.0, vpvr_pos="IN_VA", rsi14=61.9) is None
    assert _badge(**not_clean, score=84) == "ELIT"
    assert _badge(**not_clean, score=83) is None


def test_every_badge_needs_score_70_and_no_trap():
    assert _badge(score=69) is None and _badge(btc_ratio_4h_pct=0.0, score=69) is None
    assert _badge(is_trap=True) is None and _badge(is_trap=True, score=95) is None
    assert sr.classify({**FEATS, "score": 95, "chop14": 62.0})["is_elite_score"] is False


def test_active_move_gate():
    # 1 sa hedef < %1,2: TEMİZ, ELİT ve roket rozeti yok; A+ zaten %1,5 ister
    assert _badge(h60_up=1.19) is None and _badge(h60_up=1.19, score=95) is None
    assert _badge(h60_up=1.2, btc_ratio_4h_pct=0.0) == "TEMIZ"
    assert _badge(h60_up=1.2) == "ERKEN_ROKET"
    assert _badge(h60_up=1.2, ch24=14.0, btc_ratio_4h_pct=0.0, h60_prob=57.0, score=84) == "ELIT"
    flags = sr.classify({**FEATS, "h60_up": 1.4})
    assert not flags["is_a_plus"] and not flags["is_rocket"] and flags["is_clean_trend"]


WAVE = {"r4h": 4.0, "dist_high20": -3.5, "dist_ema": 3.0, "macd_hist_rising": True}


def test_second_wave_badge_has_top_priority():
    assert _badge(**WAVE) == "DALGA2"  # ERKEN ROKET ve TEMİZ şartları da tutuyor, 2. DALGA önce
    for over in ({"r4h": 3.99}, {"dist_high20": -3.51}, {"dist_ema": 3.01}, {"dist_ema": -0.01},
                 {"macd_hist_rising": False}, {"ch24": 18.0}, {"ema_ribbon_bull": False}):
        assert sr.classify({**FEATS, **WAVE, **over})["is_second_wave"] is False, over
    for over in ({"supertrend_bull": False}, {"vpvr_pos": "IN_VA"}, {"score": 69}, {"h60_up": 1.19},
                 {"is_trap": True}, {"chop14": 62.0}):
        assert sr.classify({**FEATS, **WAVE, **over})["is_second_wave"] is False, over
    assert _badge() == "ERKEN_ROKET"  # 2. DALGA girdileri yoksa eski sıra


def test_macd_hist_rising_and_new_exclusions():
    assert sr.macd_hist_rising([100.0] * 40 + [100.0 + i for i in range(1, 6)])
    assert not sr.macd_hist_rising([100.0] * 40 + [100.0 - i for i in range(1, 6)])
    row = sr.evaluate("XTRY", _klines(RISING), 8.0)
    assert isinstance(row["macd_hist_rising"], bool) and row["r4h"] > 0 and "is_second_wave" in row

    def t(sym):
        return {"symbol": sym, "priceChangePercent": "50", "quoteVolume": "9e9"}

    assert sr.pick_universe([t(x) for x in ("MAVTRY", "MAVUSDT", "SOPHTRY", "SOPHUSDT", "FOGOTRY", "FOGOUSDT")]) == []


OVER = {"ch24": 20.0, "chop14": 40.0, "atr14_pct": 1.5}


def test_parabolic_vs_overextended():
    para = sr.classify({**FEATS, **OVER, "g_buy": 55.0})
    assert (para["badge"], para["warn"], para["is_parabolic"]) == ("PARABOLIK", None, True)
    assert sr.classify({**FEATS, **WAVE, **OVER, "g_buy": 60.0, "ch24": 16.0})["badge"] == "PARABOLIK"  # en önde
    # skor ve 1 sa hedef şartı yok
    assert sr.classify({**FEATS, **OVER, "g_buy": 55.0, "score": 10, "h60_up": 0.1})["badge"] == "PARABOLIK"
    for over in ({"g_buy": 54.9}, {"g_buy": None}, {"cvd_20_pct": 0.0}, {"supertrend_bull": False},
                 {"is_trap": True}, {"basis_pct": -1.0}):
        res = sr.classify({**FEATS, **OVER, "g_buy": 55.0, **over})
        assert (res["badge"], res["warn"]) == (None, "SISMIS"), over


def test_basis_safe_blocks_entry_badges():
    # baz ≤ −%1: A+ ve ELİT dahil hiçbir giriş rozeti yok (baz > −%0,1 istemeyenler de)
    assert _badge(basis_pct=-0.5) == "A_PLUS" and _badge(basis_pct=-0.5, score=84) == "ELIT"
    assert _badge(basis_pct=-1.0) is None and _badge(basis_pct=-1.0, score=95) is None
    assert _badge(basis_pct=-1.0, **WAVE) is None


def test_plain_yukselir_is_not_a_signal():
    plain = sr.classify({**FEATS, "vpvr_pos": "IN_VA", "h60_prob": 55.0})
    assert plain["badge"] is None and plain["warn"] is None
    assert not sr.is_high({"score": 9, "badge": None})
    assert sr.is_high({"score": 2, "badge": "TEMIZ", "ml_ok": True})


def test_warnings_block_every_badge():
    over = sr.classify({**FEATS, "ch24": 15.0, "chop14": 41.9, "atr14_pct": 1.2})
    assert (over["warn"], over["badge"], over["badge_label"]) == ("SISMIS", None, "ŞİŞMİŞ")
    assert not (over["is_a_plus"] or over["is_rocket"] or over["is_clean_trend"] or over["is_early_ignition"])
    chop = sr.classify({**FEATS, "chop14": 62.0})
    assert (chop["warn"], chop["badge"]) == ("TESTERE", None)


def test_trap_and_basis_rules():
    assert _badge(basis_pct=-0.1) == "A_PLUS"
    assert _badge(basis_pct=None) == "ERKEN_ROKET"  # vadeli yoksa baz şartı geçer


# signals.db'den gerçek satırlar (11.12.2026 06:00–07:08, masaüstü skoru; V2.5 terimleri bu satırlarda net 0).
def _v2row(vals, score):
    keys = ("ema_ribbon_bull dist_ema supertrend_bull ichi_cloud_pos mtf_aligned_bull mtf_15m_supertrend_bull "
            "vpvr_pos donchian_breakout_up dist_high20 vol_ratio cvd_20_pct g_buy f_ratio rsi14 h60_prob basis_pct "
            "funding_rate_pct is_trap ch24 chop14 atr14_pct spread_pct ob_imbalance_20 upper_wick_pct hma16_rising "
            "adr_used_pct btc_ratio_1h_pct linreg_r2_20 linreg_slope_20_pct kc_squeeze").split()
    assert len(keys) == len(vals)
    return dict(zip(keys, vals)), score


F, T = False, True
V2_ROWS = [
    _v2row((F, -1.3, F, "BELOW", F, F, "BELOW_VA", F, -2.83, 4.68, 28.38, 56.4, 0.97, 34.16, 38.8875, -0.5532,
            -0.4387, F, 21.8, 38.6, 0.72, 0.3336, 5.17, 16.67, F, 177.77, -2.05, 0.2678, -0.0709, F), 15),  # UMATRY
    _v2row((F, -0.67, F, "BELOW", F, T, "BELOW_VA", F, -2.1, 0.0, -17.47, 36.8, None, 29.21, 33.53125, 0.1157,
            0.0, F, 2.0, 22.76, 0.24, 0.2857, 3.85, 0.0, T, 11.32, -1.2, 0.8212, -0.1284, F), 30),  # RADTRY
    _v2row((F, -0.66, F, "BELOW", F, T, "IN_VA", F, -1.44, 0.0, -65.39, 59.9, 1.84, 39.23, 44.19375, -0.0183,
            -0.0014, F, 1.4, 34.95, 0.31, 0.1087, 25.16, 0.0, F, 18.36, 0.22, 0.3846, -0.045, F), 45),  # LTCTRY
    _v2row((F, 0.19, T, "INSIDE", F, F, "BELOW_VA", F, -0.72, 0.56, -19.35, 14.5, 1.0, 53.71, 54.65, -0.0248,
            0.005, F, 3.7, 37.95, 0.35, 0.1456, 19.59, 0.0, F, 19.67, 1.29, 0.5687, 0.0562, F), 60),  # BBTRY
    _v2row((F, 0.15, F, "ABOVE", T, T, "IN_VA", F, -0.59, 0.0, 6.07, 51.9, 1.17, 52.26, 44.94375, -0.0825,
            0.0007, F, 2.0, 39.26, 0.33, 0.1077, 37.65, 0.0, T, 25.34, 0.64, 0.2307, -0.0313, F), 75),  # LTCTRY
    _v2row((F, 0.06, T, "ABOVE", F, F, "IN_VA", F, -0.22, 1.22, 19.26, 78.1, 1.6, 52.02, 49.18125, -0.0744,
            0.005, F, 2.9, 30.12, 0.11, 0.1004, 6.42, 0.0, T, 15.7, 1.16, 0.4388, -0.0242, F), 94),  # ACTTRY
]


@pytest.mark.parametrize("feats,score", V2_ROWS)
def test_score_v2_matches_desktop_rows(feats, score):
    assert sr.score_v2(feats) == score


def test_score_v2_missing_inputs_and_bounds():
    base = V2_ROWS[4][0]  # 75
    sc = lambda **over: sr.score_v2({**base, **over})  # noqa: E731
    # alıcı payı +2, baz +7, fonlama +3, defter dengesizliği +2 düşer
    assert sc(g_buy=None, f_ratio=None, basis_pct=None, funding_rate_pct=None, spread_pct=None,
              ob_imbalance_20=None) == 75 - 14
    assert sc(ch24=15.0, atr14_pct=1.2) == 75 - 15 - 3  # şişmiş (sakin trend +3 de düşer)
    assert sc(chop14=62.0) == 75 - 12 - 3
    assert sc(upper_wick_pct=45.0, hma16_rising=False) == 70
    assert [sr.direction(x) for x in (70, 69, 58, 57, 45, 44, 32, 31)] == [
        "YÜKSELİR", "YÜKSELİR*", "YÜKSELİR*", "YATAY", "YATAY", "DÜŞER*", "DÜŞER*", "DÜŞER"]


def test_score_adr_and_v25_layer():
    base = V2_ROWS[4][0]  # 75; ADR kullanımı %25 (+4), V2.5 terimleri 0
    sc = lambda **over: sr.score_v2({**base, **over})  # noqa: E731
    assert (sc(adr_used_pct=None), sc(adr_used_pct=60.0), sc(adr_used_pct=150.0), sc(adr_used_pct=200.0)) == (
        71, 71, 65, 62)
    assert sc(ch24=-1.0, adr_used_pct=0.0) == 71  # düşen günde düşük kullanım primi yok
    assert (sc(btc_ratio_1h_pct=2.0), sc(btc_ratio_1h_pct=-2.0)) == (79, 73)
    assert (sc(linreg_r2_20=0.6, linreg_slope_20_pct=0.1), sc(linreg_r2_20=0.6), sc(linreg_r2_20=0.19)) == (
        79, 75, 72)
    assert sc(kc_squeeze=True) == 69
    assert sc(vol_ratio=1.5) == 75 + 3 + 2 + 2  # <0,25 cezası kalkar, ≥1,2 ve ≥1,5 primleri
    assert sc(vpvr_pos="ABOVE_VA") == 75 + 10 + 4  # VPVR üstü + baz > −0,10 + chop < 45 sinerjisi
    assert sc(vpvr_pos="ABOVE_VA", chop14=45.0) == 75 + 10 - 3


def test_linreg_squeeze_adr_helpers():
    slope, r2 = sr.linreg(RISING, 20)
    assert r2 == pytest.approx(1.0) and slope == pytest.approx(0.1 / (sum(RISING[-20:]) / 20) * 100)
    assert sr.linreg(RISING[:10], 20) == (0.0, 0.0)
    flat = [100.0, 100.1] * 10
    assert sr.kc_squeeze(flat, 100.05, 1.0) and not sr.kc_squeeze(flat, 100.05, 0.01)
    day = lambda h, lo: [0, 0, h, lo, 0]  # noqa: E731
    assert sr.adr14_from_daily([day(110, 100)] * 14 + [day(500, 100)]) == pytest.approx(10.0)  # son (açık) gün hariç
    assert sr.adr14_from_daily([day(110, 100)] * 6) is None
    row = sr.evaluate("XTRY", _klines(RISING), 8.0, btc_r1h=0.5, adr14_pct=10.0)
    assert row["adr_used_pct"] == 80.0 and row["btc_ratio_1h_pct"] == pytest.approx(row["r1h"] - 0.5)
    assert row["linreg_r2_20"] == pytest.approx(1.0) and row["score"] == sr.score_v2(row)


def test_a_plus_needs_v2_rise():
    a = {**FEATS, "ch24": 14.0, "btc_ratio_4h_pct": 0.0, "vpvr_pos": "IN_VA"}
    assert sr.classify({**a, "score": 70})["is_a_plus"] and not sr.classify({**a, "score": 69})["is_a_plus"]


def test_v2_inputs_from_klines_and_book():
    assert sr.hma16_rising(RISING) and not sr.hma16_rising(FALLING) and not sr.hma16_rising(RISING[:21])
    hi, lo = [c * 1.001 for c in RISING], [c * 0.999 for c in RISING]
    assert sr.mtf_context(hi, lo, RISING) == (True, True)
    assert sr.mtf_context([c * 1.001 for c in FALLING], [c * 0.999 for c in FALLING], FALLING)[1] is False
    book = {"bids": [["100", "3"], ["99", "1"]], "asks": [["101", "1"], ["102", "1"]]}
    spread, imb = sr.spread_and_imbalance(book)
    assert spread == pytest.approx(1.0) and imb == pytest.approx((399 - 203) / 602 * 100)
    assert sr.spread_and_imbalance(None) == (None, None)
    row = sr.evaluate("XTRY", _klines(RISING), 8.0, funding_rate_pct=0.01, book=book)
    assert row["spread_pct"] == pytest.approx(1.0) and row["funding_rate_pct"] == 0.01
    assert not row["donchian_breakout_up"] and row["hma16_rising"] and row["upper_wick_pct"] == pytest.approx(50.0)
    assert row["score"] == sr.score_v2(row)


def test_horizon_closed_form():
    prob, up = sr.horizon_stat(0.01, 0.0, 12)
    assert prob == pytest.approx(49.31, abs=0.05)
    assert up == pytest.approx(2.76, abs=0.05)
    prob_up, _ = sr.horizon_stat(0.01, 0.002, 12)
    assert prob_up > 70.0
    assert sr.horizon_stat(0.0, 0.001, 12)[0] == 100.0 and sr.horizon_stat(0.0, -0.001, 12) == (0.0, 0.0)


def test_indicator_ports():
    up = _klines(RISING)
    hi, lo, cl, qv = ([float(k[i]) for k in up] for i in (2, 3, 4, 7))
    assert sr.rsi_last(cl) == 100.0 and sr.rsi_last(cl[:10]) == 50.0
    assert sr.rsi_last(FALLING) == pytest.approx(0.0)
    assert sr.minus_di_last(hi, lo, cl) == 0.0
    assert sr.supertrend_bull(hi, lo, cl, sr._atr_series(hi, lo, cl)) is True
    dn = _klines(FALLING)
    dhi, dlo, dcl = ([float(k[i]) for k in dn] for i in (2, 3, 4))
    assert sr.supertrend_bull(dhi, dlo, dcl, sr._atr_series(dhi, dlo, dcl)) is False
    assert sr.minus_di_last(dhi, dlo, dcl) > 20.0
    assert sr.ichimoku_cloud_pos(hi, lo, cl) == "ABOVE" and sr.ichimoku_cloud_pos(dhi, dlo, dcl) == "BELOW"
    assert sr.choppiness(hi, lo, cl) < 42.0  # düz trend
    flat = _klines([100.0, 100.3] * 60)
    fhi, flo, fcl = ([float(k[i]) for k in flat] for i in (2, 3, 4))
    assert sr.choppiness(fhi, flo, fcl) >= 62.0  # testere
    # Hacmin tamamı dipte, fiyat tepede → değer alanının üstü
    base = [100.0] * 110 + [100.0 + i for i in range(1, 11)]
    rows = _klines(base)
    for r in rows[-10:]:
        r[7] = 0.001
    bhi, blo, bcl, bqv = ([float(k[i]) for k in rows] for i in (2, 3, 4, 7))
    assert sr.vpvr_pos(bhi, blo, bcl, bqv) == "ABOVE_VA"
    assert sr.vpvr_pos(hi, lo, cl[:-1] + [cl[0]], qv) == "BELOW_VA"


def test_evaluate_carries_badge_fields():
    row = sr.evaluate("XTRY", _klines(RISING, taker=0.7), 8.0, basis_pct=0.02, btc_r4h=0.5)
    for key in ("badge", "badge_label", "warn", "chop14", "rsi14", "vpvr_pos", "h60_prob", "h60_up",
                "ema_ribbon_bull", "cvd_20_pct", "btc_ratio_4h_pct", "is_trap", "ichi_cloud_pos"):
        assert key in row
    assert row["cvd_20_pct"] == pytest.approx(100.0 / 3.0)
    assert row["btc_ratio_4h_pct"] == pytest.approx(row["r4h"] - 0.5)
    assert row["ema_ribbon_bull"] is True and row["basis_pct"] == 0.02


def test_badge_in_key_and_source(opener):
    row = {**ROW, "badge": "TEMIZ", "badge_label": "TEMİZ A++"}
    asyncio.run(sr.dispatch([row]))
    notif = opener.call_args.args[0]
    assert notif["notification_key"] == f"sr:ATRY:V4.2.TEMIZ:{T0}"
    assert "TEMİZ A++" in notif["title"] and notif["scan_evidence"]["badge"] == "TEMIZ"
    assert auto_paper._entry_source_of(notif["notification_key"]) == ("snapshot_rise", "TEMIZ")
    assert sr.badge_of_key("sr:ATRY:1700000000000") is None  # eski anahtar
    assert sr.badge_of_key("sr:ATRY:TEMIZ:1700000000000") is None  # V3 öncesi rozet anahtarı
    assert sr.badge_of_key("sr:ATRY:V4.2.ELIT:1700000000000") == "ELIT"
    assert sr.badge_of_key("sr:ATRY:V3.TEMIZ:1700000000000") is None  # V3.0 (hareketlilik şartı öncesi)
    assert sr.badge_of_key("sr:ATRY:V3.1.TEMIZ:1700000000000") is None  # 2. DALGA öncesi
    assert sr.badge_of_key("sr:ATRY:V4.2.DALGA2:1700000000000") == "DALGA2"
    assert sr.badge_of_key("sr:ATRY:V3.2.DALGA2:1700000000000") is None  # PARABOLİK öncesi
    assert sr.badge_of_key("sr:ATRY:V4.2.PARABOLIK:1700000000000") == "PARABOLIK"
    assert sr.badge_of_key("sr:ATRY:V4.2.ROKET:1700000000000") is None  # sade ROKET artık yok


def test_universe_matches_scanner():
    def t(sym, ch, qv):
        return {"symbol": sym, "priceChangePercent": str(ch), "quoteVolume": str(qv)}

    tickers = [t("ATRY", 30, 9e6), t("AUSDT", 1, 1), t("BTRY", 50, 4e6), t("BUSDT", 1, 1),
               t("CTRY", 40, 9e6), t("USDTTRY", 1, 9e9), t("DUPTRY", 60, 9e6), t("DUPUSDT", 1, 1),
               t("ETRY", -3, 9e6), t("EUSDT", 1, 1)]
    assert sr.pick_universe(tickers) == [("ATRY", "AUSDT", 30.0), ("ETRY", "EUSDT", -3.0)]
    # stabil, altın endeksli ve yavaş majörler tarama dışı (scanner.rs listesi)
    out = ["USDE", "RLUSD", "USD1", "PAXG", "XAUT", "BTC", "ETH", "BNB", "TRX", "LTC", "WBETH", "BNSOL"]
    extra = [t(f"{b}TRY", 90, 9e9) for b in out] + [t(f"{b}USDT", 1, 1) for b in out]
    assert sr.pick_universe(tickers + extra) == [("ATRY", "AUSDT", 30.0), ("ETRY", "EUSDT", -3.0)]
    many = [t(f"S{i}TRY", i, 9e6) for i in range(30)] + [t(f"S{i}USDT", 1, 1) for i in range(30)]
    picked = sr.pick_universe(many)
    assert len(picked) == 16 and picked[0][0] == "S29TRY"


ROW = {"symbol": "ATRY", "price": 10.0, "ch24": 8.0, "score": 7, "vol_regime": "HIGH", "atr14_pct": 1.0,
       "g_buy": None, "f_ratio": None, "r15": 0.3, "r1h": 1.0, "r4h": 2.0, "dist_ema": 1.0, "dist_high20": -0.5,
       "vol_ratio": 1.2, "bar_ms": T0, "s_trend": 2, "s_mom": 2, "s_global": 0, "s_fut": 0, "s_trap": 0,
       "s_high": 2, "s_vol": 1, "badge": "A_PLUS", "badge_label": "A+ YÜKSELİR", "ml_ok": True, "ml_prob": 55.0}


def test_transitions_warmup_gap_and_new_symbol(monkeypatch):
    monkeypatch.setenv("SNAPSHOT_RISE_GAP_MIN", "10")  # eski "yeni geçiş" kuralı yalnız env ile
    row = dict(ROW)
    low = {**row, "badge": None}
    # İlk tarama yalnız tohumlar.
    assert sr.pick_transitions([row], now=1000.0) == []
    # Kesintisiz yüksek → geçiş değil.
    assert sr.pick_transitions([row], now=1060.0) == []
    # 10 dk'dan kısa düşüş sonrası dönüş → geçiş değil.
    assert sr.pick_transitions([low], now=1120.0) == []
    assert sr.pick_transitions([row], now=1400.0) == []
    # 10 dk'dan uzun sinyalsiz kalıp dönüş → geçiş.
    assert sr.pick_transitions([low], now=1500.0) == []
    assert [r["symbol"] for r in sr.pick_transitions([row], now=2100.0)] == ["ATRY"]
    # Isınmadan sonra ilk kez görülen sembol → geçiş.
    assert [r["symbol"] for r in sr.pick_transitions([{**row, "symbol": "BTRY"}], now=2160.0)] == ["BTRY"]


@pytest.fixture
def opener(monkeypatch):
    monkeypatch.setattr(auto_paper, "_atr_pct_15m_cached", lambda s, p: 1.0)
    mock = AsyncMock(return_value={"status": "opened", "trade_id": 1})
    monkeypatch.setattr(auto_paper, "try_open_from_notification", mock)
    return mock


def test_dispatch_envelope_and_cooldown(opener, monkeypatch):
    monkeypatch.setenv("SNAPSHOT_RISE_COOLDOWN_MIN", "60")
    row = dict(ROW)
    assert asyncio.run(sr.dispatch([row])) == {"ATRY"}
    notif = opener.call_args.args[0]
    assert notif["source"] == "snapshot_rise" == auto_paper.UNGATED_SOURCE
    assert notif["notification_key"].startswith("sr:ATRY:")
    assert notif["scan_evidence"]["ungated"] is True
    assert asyncio.run(sr.dispatch([row])) == set()
    assert opener.await_count == 1
    # Varsayılan: sembol beklemesi yok, yeni geçiş hemen yeniden açar.
    monkeypatch.delenv("SNAPSHOT_RISE_COOLDOWN_MIN")
    assert sr.cooldown_sec() == 0.0
    assert asyncio.run(sr.dispatch([row])) == {"ATRY"}


def test_disabled_flag(opener, monkeypatch):
    monkeypatch.setenv("SNAPSHOT_RISE_ENABLED", "0")
    row = dict(ROW)
    assert asyncio.run(sr.dispatch([row])) == set()
    assert opener.await_count == 0


def test_source_prefix():
    assert auto_paper._entry_source_of("sr:ATRY:1700000000000") == ("snapshot_rise", None)


@pytest.fixture
def ungated(monkeypatch):
    """Kapı fonksiyonları çağrılırsa test düşer; yalnız yapısal yol çalışmalı."""
    def boom(*a, **k):
        raise AssertionError("kapı çağrıldı")

    for name in ("_push_gate", "_try_open_impl", "_entry_context", "_compute_entry_gates", "_cooldown_gate",
                 "_resolve_entry_price", "_reopen_gate", "_max_open_gate", "_sizing_gate", "_dispatch_entry"):
        monkeypatch.setattr(auto_paper, name, boom)
    monkeypatch.setattr(auto_paper, "_note_scan_log", lambda n, r: None)
    monkeypatch.setattr(auto_paper, "get_auto_paper_settings",
                        AsyncMock(return_value={"enabled": True, "min_score": 99, "max_open_positions": 1}))
    monkeypatch.setattr(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value=None))
    monkeypatch.setattr(auto_paper.market, "get_ticker", lambda s: {"last_price": 12.5})
    monkeypatch.setattr(auto_paper.database, "get_wallet_balance", AsyncMock(return_value=10_000.0))
    auto_paper._PENDING_MAKER.clear()
    opened = AsyncMock(return_value={"status": "opened", "trade_id": 7, "symbol": "ATRY"})
    monkeypatch.setattr(auto_paper, "_open_new_trade", opened)
    monkeypatch.setattr(auto_paper, "_badge_recent_loss", AsyncMock(return_value=False))
    monkeypatch.setattr(auto_paper, "_apply_badge_exit_plan", AsyncMock(return_value=None))
    return opened


NOTIF = {"symbol": "ATRY", "source": "snapshot_rise", "score": 10.0, "price": 12.0, "target_pct": 2.0,
         "scan_evidence": {"ml_ok": True, "ml_prob": 55.0}}


def test_ungated_path_skips_all_gates(ungated):
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert res["status"] == "opened"
    args = ungated.call_args.args
    assert args[0] == "ATRY" and args[2] == 12.5
    assert args[3]["max_open_positions"] == 0  # DB içi tavan da kalkar
    assert args[1]["_paper_diagnostics"]["ungated"] is True


def test_ungated_low_balance_falls_back_to_min_order(ungated, monkeypatch):
    settings = {"enabled": True, "balance_pct": 10.0, "min_order_try": 100.0}
    monkeypatch.setattr(auto_paper, "get_auto_paper_settings", AsyncMock(return_value=settings))
    monkeypatch.setattr(auto_paper.database, "get_wallet_balance", AsyncMock(return_value=400.0))
    asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert ungated.call_args.kwargs == {"order_value": 100.0, "balance": 400.0}  # 400×%10=40 < min → min emir
    monkeypatch.setattr(auto_paper.database, "get_wallet_balance", AsyncMock(return_value=5000.0))
    asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert ungated.call_args.kwargs["order_value"] == 500.0


def test_ungated_already_open_writes_no_entry_blocked(ungated, monkeypatch):
    monkeypatch.setattr(auto_paper, "_blocked", lambda *a, **k: pytest.fail("ENTRY_BLOCKED yazıldı"))
    monkeypatch.setattr(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value={"id": 1}))
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert (res["status"], res["reason"]) == ("blocked", "already_open")


def test_ungated_structural_limits(ungated, monkeypatch):
    monkeypatch.setattr(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value={"id": 1}))
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert (res["status"], res["reason"]) == ("blocked", "already_open")
    monkeypatch.setattr(auto_paper, "get_auto_paper_settings", AsyncMock(return_value={"enabled": False}))
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert res["reason"] == "auto_paper_disabled"
    assert ungated.await_count == 0


def test_other_sources_still_gated(monkeypatch):
    seen = []
    monkeypatch.setattr(auto_paper, "_push_gate", AsyncMock(side_effect=lambda n: seen.append("push") or None))
    monkeypatch.setattr(auto_paper, "_try_open_impl", AsyncMock(return_value={"status": "blocked", "reason": "x"}))
    monkeypatch.setattr(auto_paper, "_note_scan_log", lambda n, r: None)
    asyncio.run(auto_paper.try_open_from_notification({**NOTIF, "source": "tarama_target"}))
    assert seen == ["push"]


def test_monitor_snapshot_lists_recent_signals(opener, monkeypatch):
    monkeypatch.setenv("SNAPSHOT_RISE_COOLDOWN_MIN", "60")
    asyncio.run(sr.dispatch([dict(ROW)]))
    asyncio.run(sr.dispatch([dict(ROW)]))  # ikinci deneme bekleme süresine takılır
    snap = sr.monitor_snapshot()
    assert snap["rows"] == []
    assert [(s["symbol"], s["status"], s["reason"]) for s in snap["recent_signals"]] == [
        ("ATRY", "blocked", "cooldown"), ("ATRY", "opened", "opened")]


def test_report_filters_source_and_summarises(monkeypatch):
    seen = {}

    class Conn:
        def execute(self, sql, args):
            seen["sql"], seen["args"] = sql, list(args)
            return self

        def fetchall(self):
            base = {"symbol": "ATRY", "entry_price": 10.0, "entry_time": 1.0, "order_value_try": 1000.0,
                    "notification_key": "sr:ATRY:V4.2.TEMIZ:1700000000000"}
            return [
                # eski kural (rozetsiz anahtar) rapora ve toplamlara girmez
                {**base, "id": 9, "status": "closed", "pnl": -50.0, "pnl_pct": -5.0, "exit_reason": "time_stop",
                 "notification_key": "sr:ATRY:1700000000000"},
                {**base, "id": 8, "status": "closed", "pnl": -40.0, "pnl_pct": -4.0, "exit_reason": "stop_loss",
                 "notification_key": "sr:ATRY:ROKET:1700000000000"},  # V3 öncesi rozet sistemi
                {**base, "id": 1, "status": "closed", "pnl": 20.0, "pnl_pct": 2.0, "exit_reason": "take_profit"},
                {**base, "id": 2, "status": "closed", "pnl": -10.0, "pnl_pct": -1.0, "exit_reason": "stop_loss"},
                {**base, "id": 3, "status": "open", "pnl": None, "pnl_pct": None, "exit_reason": None},
            ]

    async def run_db(op):
        return op(Conn())

    monkeypatch.setattr(sr_database(), "_run_db", run_db)
    monkeypatch.setattr(sr_database(), "_report_floor_sync", lambda conn: 100.0)
    rep = asyncio.run(sr.report())
    assert seen["args"][0] == "sr:%" and "notification_key LIKE ?" in seen["sql"]
    assert 100.0 in seen["args"]
    s = rep["summary"]
    assert (s["total"], s["open"], s["closed"], s["wins"]) == (3, 1, 2, 1)
    assert s["win_rate"] == 50.0 and s["net_pnl_try"] == 10.0 and s["profit_factor"] == 2.0
    assert {b["reason"] for b in rep["by_exit_reason"]} == {"take_profit", "stop_loss"}
    assert len(rep["trades"]) == 3 and all(t["badge"] == "TEMIZ" for t in rep["trades"])
    assert [(b["badge"], b["total"]) for b in rep["by_badge"]] == [("TEMIZ", 3)]


def sr_database():
    from app import database

    return database


# 2026-12-10: borsadan kalkmış semboller (EOSTRY/MKRTRY/BAKETRY, status=BREAK) 24s ticker'da
# donmuş hacim/değişimle duruyor; evrene girip YÜKSELİR sayılıyordu.
def test_universe_drops_non_trading_symbols():
    def t(sym, ch, qv):
        return {"symbol": sym, "priceChangePercent": str(ch), "quoteVolume": str(qv)}

    tickers = [t("ATRY", 30, 9e6), t("AUSDT", 1, 1), t("EOSTRY", 40, 9e6), t("EOSUSDT", 1, 1)]
    assert sr.pick_universe(tickers, {"ATRY"}) == [("ATRY", "AUSDT", 30.0)]
    # işlem listesi alınamadıysa (None) eski davranış: süzme yok
    assert [u[0] for u in sr.pick_universe(tickers, None)] == ["EOSTRY", "ATRY"]


def test_stale_klines_detected():
    now_ms = 1_800_000_000_000
    fresh = [[now_ms - 60_000, 1, 1, 1, 1, 1, 0, 1]]
    dead = [[now_ms - 200 * 86_400_000, 1, 1, 1, 1, 1, 0, 1]]
    assert not sr.klines_stale(fresh, now_ms)
    assert sr.klines_stale(dead, now_ms)
    assert sr.klines_stale([], now_ms)


def test_r5_and_r1_display_fields():
    row = sr.evaluate("XTRY", _klines(RISING), 8.0)
    assert row["r5"] == pytest.approx((RISING[-1] / RISING[-2] - 1) * 100)
    sr._PREV_PRICE.clear()
    rows = [{"symbol": "ATRY", "price": 100.0}]
    sr.stamp_r1(rows, now=1000.0)
    assert rows[0]["r1"] is None  # ilk tarama: önceki fiyat yok
    rows = [{"symbol": "ATRY", "price": 101.0}]
    sr.stamp_r1(rows, now=1060.0)
    assert rows[0]["r1"] == pytest.approx(1.0)
    rows = [{"symbol": "ATRY", "price": 102.0}]
    sr.stamp_r1(rows, now=1300.0)
    assert rows[0]["r1"] == pytest.approx(100 * (102 / 101 - 1)) and rows[0]["r1_age_sec"] == 240  # geç tarama
    rows = [{"symbol": "ATRY", "price": 103.0}]
    sr.stamp_r1(rows, now=5000.0)
    assert rows[0]["r1"] is None  # önceki fiyat bayat


def test_state_survives_restart(monkeypatch):
    monkeypatch.setenv("SNAPSHOT_RISE_GAP_MIN", "10")
    row = dict(ROW)
    sr.pick_transitions([row], now=1000.0)  # ATRY rozetli (tohum)
    saved = sr.dump_state(now=1000.0)
    # yeniden başlatma: bellek boş, kayıt taze → ATRY devam ediyor (açılmaz), BTRY yeni geçiş (açılır)
    sr._LAST_HIGH_AT.clear()
    monkeypatch.setattr(sr, "_WARMED", False)
    assert sr.restore_state(saved, now=1200.0) is True
    assert [r["symbol"] for r in sr.pick_transitions([row, {**row, "symbol": "BTRY"}], now=1260.0)] == ["BTRY"]
    # uzun kesinti: kayıt bayat → eski davranış (ilk tarama yalnız tohumlar)
    sr._LAST_HIGH_AT.clear()
    monkeypatch.setattr(sr, "_WARMED", False)
    assert sr.restore_state(saved, now=1000.0 + 601.0) is False
    assert sr.pick_transitions([row], now=1700.0) == []
    assert sr.restore_state(None) is False and sr.restore_state("bozuk") is False


PARA = {"ch24": 20.0, "chop14": 40.0, "g_buy": 60.0}


def test_v34_orderbook_gate_applies_to_every_badge():
    assert _badge(**PARA) == "PARABOLIK" and _badge(**PARA, ob_imbalance_20=-10.0) is None
    assert sr.classify({**FEATS, **PARA, "ob_imbalance_20": -10.0})["warn"] == "SISMIS"
    for over in ({}, WAVE, {"btc_ratio_4h_pct": 0.0}, {"score": 84, "vpvr_pos": "IN_VA"}):
        assert _badge(**over) is not None, over
        assert _badge(**over, ob_imbalance_20=-10.0) is None, over
        assert _badge(**over, ob_imbalance_20=-9.99) is not None, over
        assert _badge(**over, ob_imbalance_20=None) is not None, over  # veri yoksa geçer


def test_v34_adr_gate_spares_only_parabolic():
    assert _badge(**PARA, adr_used_pct=200.0) == "PARABOLIK"
    for over in ({}, WAVE, {"btc_ratio_4h_pct": 0.0}, {"score": 84, "vpvr_pos": "IN_VA"}):
        assert _badge(**over, adr_used_pct=130.0) is None, over
        assert _badge(**over, adr_used_pct=129.9) is not None, over
        assert _badge(**over, adr_used_pct=None) is not None, over


def test_v34_adx_gate_spares_clean_and_parabolic():
    assert _badge(**PARA, adx14=10.0) == "PARABOLIK"
    assert _badge(adx14=24.9) == "TEMIZ" and _badge(**WAVE, adx14=24.9) == "TEMIZ"  # roket/2. dalga düşer, TEMİZ kalır
    assert _badge(score=84, vpvr_pos="IN_VA") == "ELIT" and _badge(score=84, vpvr_pos="IN_VA", adx14=24.9) is None
    a_plus = {"vpvr_pos": "IN_VA"}
    assert _badge(**a_plus) == "A_PLUS" and _badge(**a_plus, adx14=24.9) is None and _badge(**a_plus, adx14=25.0) == "A_PLUS"


def test_adx_last_matches_scanner_formula():
    flat = [100.0] * 80
    assert sr.adx_last(flat, flat, flat) == 0.0
    cl = [100.0 + i for i in range(80)]
    hi, lo = [c + 0.5 for c in cl], [c - 0.5 for c in cl]
    assert sr.adx_last(hi, lo, cl) == pytest.approx(100.0)  # tek yönlü trend: DX hep 100
    assert sr.adx_last(hi[:10], lo[:10], cl[:10]) == 0.0


def test_v35_reversal_start_blocks_every_badge():
    cases = (PARA, {}, WAVE, {"btc_ratio_4h_pct": 0.0}, {"score": 84, "vpvr_pos": "IN_VA"}, {"vpvr_pos": "IN_VA"})
    for over in cases:
        assert _badge(**over) is not None, over
        assert _badge(**over, upper_wick_pct=35.0) is None, over  # uzun üst fitil
        assert _badge(**over, upper_wick_pct=34.9) is not None, over
    pulled = {"dist_high20": -2.5}  # tepeden geri çekilmiş
    for over in ({}, {"btc_ratio_4h_pct": 0.0}, {"score": 84, "vpvr_pos": "IN_VA"}, PARA):
        assert _badge(**over, **pulled, macd_hist_rising=True, taker_buy_pct_last=40.0) is not None, over
        assert _badge(**over, **pulled, macd_hist_rising=False, taker_buy_pct_last=60.0) is None, over
        assert _badge(**over, **pulled, macd_hist_rising=True, taker_buy_pct_last=39.9) is None, over
    # tepeye yakınken (> −%2,5) zayıf MACD/taker tek başına engellemez
    assert _badge(dist_high20=-2.49, macd_hist_rising=False, taker_buy_pct_last=10.0) is not None
    assert sr.classify({**FEATS, **PARA, "upper_wick_pct": 35.0})["warn"] == "SISMIS"


def test_v36_global_buyer_floor_spares_only_parabolic():
    for over in ({}, WAVE, {"btc_ratio_4h_pct": 0.0}, {"score": 84, "vpvr_pos": "IN_VA"}, {"vpvr_pos": "IN_VA"}):
        assert _badge(**over, g_buy=51.9) is None, over
        assert _badge(**over, g_buy=52.0) is not None, over
        assert _badge(**over, g_buy=None) is not None, over  # veri yoksa geçer
    assert _badge(**{**PARA, "g_buy": 54.9}) is None and _badge(**PARA) == "PARABOLIK"


def test_v36_elite_needs_volatility_and_momentum():
    elite = {"score": 84, "vpvr_pos": "IN_VA", "h60_prob": 50.0}
    assert _badge(**elite) == "ELIT" and _badge(**elite, atr14_pct=1.0, r15=1.0) == "ELIT"
    assert _badge(**elite, atr14_pct=0.99) is None and _badge(**elite, r15=0.99) is None
    assert _badge(r15=0.0) == "ERKEN_ROKET"  # r15 şartı yalnız ELİT'te


def test_v36_paper_levels_and_envelope():
    assert sr.paper_levels(0.5, 0.8) == (1.5, 1.5)
    assert sr.paper_levels(2.0, 3.0) == (pytest.approx(2.4), 3.0)
    assert sr.paper_levels(5.0, 9.0) == (3.0, 6.0)
    assert sr.paper_levels(None, None) == (1.5, 1.5)
    notif = sr.build_envelope({**ROW, "atr14_pct": 2.0, "h60_up": 3.0})
    assert notif["badge_exit"] == {"sl_pct": pytest.approx(2.4), "tp_pct": 3.0}


def test_ungated_open_uses_vip1_fee_and_badge_exit_plan(ungated):
    seen = {}
    ungated.side_effect = lambda *a, **k: seen.update(auto_paper._entry_fill_override.get()) or {
        "status": "opened", "trade_id": 7, "symbol": "ATRY"}
    notif = {**NOTIF, "badge_exit": {"sl_pct": 2.4, "tp_pct": 3.0}}
    assert asyncio.run(auto_paper.try_open_from_notification(notif))["status"] == "opened"
    assert seen == {"slippage": 0.0, "commission_pct": 0.0015}
    plan = auto_paper._apply_badge_exit_plan
    assert plan.await_args.args[0] == 7 and plan.await_args.args[1]["badge_exit"]["tp_pct"] == 3.0


def test_ungated_loss_cooldown_blocks_quietly(ungated, monkeypatch):
    monkeypatch.setattr(auto_paper, "_blocked", lambda *a, **k: pytest.fail("ENTRY_BLOCKED yazıldı"))
    monkeypatch.setattr(auto_paper, "_badge_recent_loss", AsyncMock(return_value=True))
    res = asyncio.run(auto_paper.try_open_from_notification(dict(NOTIF)))
    assert (res["status"], res["reason"]) == ("blocked", "loss_cooldown") and ungated.await_count == 0


ML_OK = {"spread_pct": 0.3, "last_bar_vol_try": 30_000.0}


def _ml(monkeypatch, hakem, base):
    monkeypatch.setattr(sr.snapshot_rise_ml, "predict_meta_hakem", lambda f, tag: hakem)
    monkeypatch.setattr(sr.snapshot_rise_ml, "predict_90d", lambda f: base)


def _overlay(**over):
    f = {**FEATS, **over}
    return sr.ml_overlay(f, sr.classify(f))


def test_hakem_gate_decides_badge_entry(monkeypatch):
    _ml(monkeypatch, 49.9, 80.0)
    out = _overlay()
    assert out["badge"] == "ERKEN_ROKET" and out["ml_ok"] is False and out["ml_prob"] == 49.9
    assert not sr.is_high(out) and not sr.is_high({"badge": "TEMIZ"})  # Hakem sonucu yoksa giriş yok
    _ml(monkeypatch, 50.0, 0.0)
    out = _overlay()
    assert out["ml_ok"] is True and sr.is_high(out) and out["ml_90d_prob"] == 0.0


def test_hakem_gets_desktop_badge_tag(monkeypatch):
    seen = []
    monkeypatch.setattr(sr.snapshot_rise_ml, "predict_meta_hakem", lambda f, tag: seen.append(tag) or 55.0)
    monkeypatch.setattr(sr.snapshot_rise_ml, "predict_90d", lambda f: 0.0)
    for over in ({}, WAVE, {"btc_ratio_4h_pct": 0.0}, {"score": 84, "vpvr_pos": "IN_VA", "h60_prob": 50.0},
                 {"vpvr_pos": "IN_VA"}, PARA, {"h60_up": 0.5}):
        _overlay(**over)
    assert seen == ["ERKEN", "2.DALGA", "TEMİZ", "ELİT", "A+", "PARABOLİK", ""]


def test_dual_ml_channel_opens_without_badge(monkeypatch):
    plain = {"vpvr_pos": "IN_VA", "h60_prob": 50.0, **ML_OK}  # rozet yok, hareket var
    _ml(monkeypatch, 50.0, 30.0)
    out = _overlay(**plain)
    assert (out["badge"], out["badge_label"], out["ml_ok"]) == ("CIFT_ML", "ÇİFT ML", True) and sr.is_high(out)
    _ml(monkeypatch, 59.9, 29.9)
    assert _overlay(**plain)["badge"] is None
    _ml(monkeypatch, 60.0, 0.0)  # Hakem tek başına
    assert _overlay(**plain)["badge"] == "CIFT_ML"
    for over in ({"spread_pct": 0.41}, {"spread_pct": None}, {"last_bar_vol_try": 24_999.0}, {"h60_up": 1.19},
                 {"ob_imbalance_20": -10.0}, {"upper_wick_pct": 35.0}, {"is_trap": True}, {"chop14": 62.0}):
        assert _overlay(**{**plain, **over})["badge"] is None, over
    _ml(monkeypatch, 49.0, 90.0)  # rozet var ama Hakem onaylamıyor: ÇİFT ML'e düşmez
    out = _overlay(**ML_OK)
    assert out["badge"] == "ERKEN_ROKET" and out["ml_ok"] is False


def test_dual_ml_paper_levels_and_key():
    assert sr.paper_levels(1.0, 9.0, "CIFT_ML") == (2.0, 4.0)
    assert sr.paper_levels(4.0, 0.5, "CIFT_ML") == (3.0, 4.0)
    assert sr.paper_levels(1.0, 9.0, "TEMIZ") == (1.5, 6.0)
    assert sr.KEY_TAG == "V4.2." and sr.badge_of_key("sr:ATRY:V4.2.CIFT_ML:1") == "CIFT_ML"
    assert sr.badge_of_key("sr:ATRY:V3.6.TEMIZ:1") is None  # eski sistem raporda görünmez


def test_ml_feature_ports():
    up = _klines(RISING)
    hi, lo, cl, bv = ([float(k[i]) for k in up] for i in (2, 3, 4, 5))
    atr = sr._atr_series(hi, lo, cl)
    bull, dist = sr.supertrend_state(hi, lo, cl, atr)
    assert bull is True and dist > 0 and bull == sr.supertrend_bull(hi, lo, cl, atr)
    assert sr.plus_di_last(hi, lo, cl) > 20.0 and sr.mfi_last(hi, lo, cl, bv) == 100.0
    assert sr.cci_last(hi, lo, cl) > 100.0 and sr.cci_last([1.0] * 30, [1.0] * 30, [1.0] * 30) == 0.0
    assert sr.mfi_last(hi[:10], lo[:10], cl[:10], bv[:10]) == 50.0
    rsi15, rsi1h = sr.mtf_rsi(hi, lo, cl)
    assert rsi15 == 100.0 and rsi1h == 100.0
    row = sr.evaluate("ATRY", up, 9.0, h24=cl[-1] * 1.1, qv24_try=2.4e7, btc_ch24=1.0)
    assert row["up24h"] == pytest.approx(10.0) and row["quote_vol_24h_try"] == 2.4e7 and row["rs_vs_btc_24h"] == 8.0
    assert row["mom_accel"] == pytest.approx(row["r15"] - row["r1h"] / 4.0) and row["btc_ch24"] == 1.0
    assert 0.0 <= row["ml_prob"] <= 99.0 and 0.0 <= row["ml_90d_prob"] <= 99.0 and "ml_ok" in row
    from app import snapshot_rise_ml as ml
    assert ml.PORTED - {"vpvr_above", "ichi_above"} <= set(row), ml.PORTED - set(row)


def test_every_hakem_approved_row_tries_to_open_each_scan():
    # Masaüstü main.rs: "yeni geçiş" şartı yok; Hakem onaylı her rozet satırı her taramada denenir.
    row = dict(ROW)
    assert [r["symbol"] for r in sr.pick_transitions([row], now=1000.0)] == ["ATRY"]  # ilk taramada da
    assert [r["symbol"] for r in sr.pick_transitions([row], now=1060.0)] == ["ATRY"]
    assert sr.pick_transitions([{**row, "ml_ok": False}], now=1120.0) == []
    assert sr.pick_transitions([{k: v for k, v in row.items() if k != "ml_ok"}], now=1180.0) == []


def test_dispatch_never_opens_without_hakem_and_stays_quiet_when_open(monkeypatch):
    opener = AsyncMock(return_value={"status": "blocked", "reason": "already_open", "symbol": "ATRY"})
    monkeypatch.setattr(auto_paper, "try_open_from_notification", opener)
    asyncio.run(sr.dispatch([{**ROW, "ml_ok": False}, {k: v for k, v in ROW.items() if k != "ml_ok"}]))
    assert opener.await_count == 0
    asyncio.run(sr.dispatch([dict(ROW)]))
    assert opener.await_count == 1 and list(sr._RECENT) == []  # açık pozisyon her dakika listeye yazılmaz


def test_ungated_requires_hakem_approval_in_envelope(ungated, monkeypatch):
    monkeypatch.setattr(auto_paper, "_blocked", lambda *a, **k: pytest.fail("ENTRY_BLOCKED yazıldı"))
    for ev in ({}, {"ml_ok": False}, None):
        res = asyncio.run(auto_paper.try_open_from_notification({**NOTIF, "scan_evidence": ev}))
        assert (res["status"], res["reason"]) == ("blocked", "hakem_onayi_yok")
    assert ungated.await_count == 0
