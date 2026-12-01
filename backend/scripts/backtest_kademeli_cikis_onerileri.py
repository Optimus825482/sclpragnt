#!/usr/bin/env python
"""Rapor önerilerinin çok katmanlı ampirik backtest doğrulaması.

Test edilen 3 gerçek veri kohortu (kronolojik %60 Eğitim / %40 OOS Test, sıfır look-ahead):
  - Track A: `auto_paper_trades` gerçek girişleri × `historical_candles` (1m) × `futures_metrics` (OI)
  - Track B: `hft_minute_features` (6 sembol, gerçek emir defteri + tick akışı) × `historical_candles` (1m)
  - Track C: 10 TRY sembolü × Global USDT Perp/Spot Lead-Lag × gerçek `/depth` emir defteri kayması

Dürüstlük ve Sızıntı Koruması:
  * Tüm kantil (`Q50`, `Q70`) ve sembol medyan `lambda_buy` eşikleri YALNIZCA ilk %60 (Train)
    olaylarından hesaplanır, son %40 (OOS Test) olaylarına sabit olarak uygulanır.
  * Aynı 1m mumda hem stop hem hedef görülürse önce STOP çalışır.
  * Proaktif Post-Only Maker satış emri (`P_ask = close_k * (1 + half_spread)`), yalnızca
    izleyen `TTL=2` bar içinde stop kırılmadan `high > P_ask` görülürse Maker komisyonu ve
    sıfır negatif kayma ile dolmuş sayılır; aksi halde Taker Fallback ile kapanır.
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import os
import random
import statistics
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
CACHE_DIR = ROOT / ".tmp" / "klines_cache"
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_kademeli_cikis_sonuclari.md"
OUT_CSV = REPORTS_DIR / "backtest_kademeli_cikis_sonuclari.csv"

sys.path.insert(0, str(SCRIPTS))
from exit_exhaustion_backtest import connect  # noqa: E402

BINANCE_TR_API = "https://api.binance.me/api/v3"
BINANCE_FAPI = "https://fapi.binance.com/fapi/v1"
BINANCE_SPOT = "https://api.binance.com/api/v3"

TRACK_B_SYMBOLS = ["PUMPTRY", "CHIPTRY", "BERATRY", "NILTRY", "EULTRY", "ACETRY"]
TRACK_C_SYMBOLS = [
    "ACETRY",
    "TRUMPTRY",
    "BMTTRY",
    "INITTRY",
    "MMTTRY",
    "ONETRY",
    "ERATRY",
    "SENTTRY",
    "REZTRY",
    "ARKTRY",
]

# 4 gerçek Bronz tarife komisyon senaryosu (tek yön yüzdeler)
FEE_REGIMES = {
    "taker_taker_040": {"entry": 0.200, "maker_exit": 0.200, "taker_exit": 0.200},
    "taker_in_hybrid_out": {"entry": 0.200, "maker_exit": 0.100, "taker_exit": 0.200},
    "maker_in_hybrid_out": {"entry": 0.100, "maker_exit": 0.100, "taker_exit": 0.200},
    "maker_hybrid_bnb_015": {"entry": 0.075, "maker_exit": 0.075, "taker_exit": 0.150},
}

POLICIES = [
    "B1_FIXED_SLTP",
    "B2_TRAIL_1.0xATR5m",
    "B3_TRAIL_0.3xATR1m_CLOSE",
    "B4_LIVE_SIGNAL_1.2",
    "B5_NAIVE_PARTIAL_50",
    "P1_ELASTIC_RATCHET",
    "P2_ELASTIC_PLUS_ABSORPTION",
    "P3_ELASTIC_PLUS_LEADLAG",
    "P4_FULL_HYBRID_CUSUM_MAKER",
    "P5_ASYM_PARTIAL_CUSUM_MAKER",
]


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0.0, min(len(s) - 1, (len(s) - 1) * p))
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def _boot_ci(xs: list[float], iters: int = 1000) -> tuple[float, float]:
    if len(xs) < 20:
        return (float("nan"), float("nan"))
    rnd = random.Random(42)
    n = len(xs)
    means = sorted(sum(xs[rnd.randrange(n)] for _ in range(n)) / n for _ in range(iters))
    return means[int(0.025 * iters)], means[int(0.975 * iters)]


def _api_get(url: str) -> list | dict:
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == 3:
                raise
            time.sleep(0.8 * (attempt + 1))
    return []


def _normalize_bars(raw_list: list[dict]) -> list[dict]:
    out = []
    prev_c = None
    for b in raw_list:
        t = int(b["t"])
        if t > 10_000_000_000:
            t //= 1000
        c = float(b["c"])
        o = float(b["o"]) if "o" in b else (prev_c if prev_c is not None else c)
        prev_c = c
        out.append(
            {
                "t": t,
                "o": o,
                "h": float(b["h"]),
                "l": float(b["l"]),
                "c": c,
                "qv": float(b.get("qv", 0.0) or 0.0),
                "tb": float(b.get("tb", 0.0) or 0.0),
            }
        )
    return out


def _fetch_klines_cached(base_url: str, symbol: str, cache_name: str, days: int = 14) -> list[dict]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / cache_name
    if path.exists() and (time.time() - path.stat().st_mtime) < 6 * 3600:
        data = json.loads(path.read_text(encoding="utf-8"))
        if len(data) > 500:
            return _normalize_bars(data)

    end_ms = int(time.time() // 60 * 60 * 1000)
    need = days * 1440
    raw: list[list] = []
    cur_end = end_ms
    while len(raw) < need:
        url = f"{base_url}/klines?symbol={symbol}&interval=1m&limit=1000&endTime={cur_end}"
        batch = _api_get(url)
        if not isinstance(batch, list) or not batch:
            break
        raw = batch + raw
        cur_end = int(batch[0][0]) - 1
        if len(batch) < 1000:
            break
        time.sleep(0.10)
    raw = raw[-need:]
    out = [
        {
            "t": int(k[0]) // 1000,
            "o": float(k[1]),
            "h": float(k[2]),
            "l": float(k[3]),
            "c": float(k[4]),
            "qv": float(k[7]),
            "tb": float(k[10]),
        }
        for k in raw
    ]
    if out:
        path.write_text(json.dumps(out), encoding="utf-8")
    return out


def _fetch_depth_profile(symbol: str, notional_try: float = 2000.0) -> dict:
    try:
        d = _api_get(f"{BINANCE_TR_API}/depth?symbol={symbol}&limit=100")
    except Exception:
        return {"buy_slip": 0.10, "sell_slip": 0.10, "half_spread": 0.05, "source": "fallback"}
    bids = d.get("bids") or []
    asks = d.get("asks") or []
    if not bids or not asks:
        return {"buy_slip": 0.10, "sell_slip": 0.10, "half_spread": 0.05, "source": "empty"}
    bb = float(bids[0][0])
    ba = float(asks[0][0])
    mid = (bb + ba) / 2.0
    if mid <= 0:
        return {"buy_slip": 0.10, "sell_slip": 0.10, "half_spread": 0.05, "source": "invalid"}
    half_spread = max(0.01, (ba - bb) / (2.0 * mid) * 100.0)

    def _walk(levels: list) -> float:
        rem, cost, qty = notional_try, 0.0, 0.0
        for p_s, q_s in levels:
            p, q = float(p_s), float(q_s)
            if p <= 0 or q <= 0:
                continue
            val = p * q
            take = min(rem, val)
            cost += take
            qty += take / p
            rem -= take
            if rem <= 0:
                break
        if qty <= 0:
            return 0.10
        return abs((cost / qty) / mid - 1.0) * 100.0

    return {
        "buy_slip": _walk(asks),
        "sell_slip": _walk(bids),
        "half_spread": half_spread,
        "source": "depth",
    }


def compute_bar_features(
    bars: list[dict],
    hft_map: dict[int, dict] | None = None,
    gl_map: dict[int, dict] | None = None,
    oi_series: tuple[list[int], list[float]] | None = None,
) -> dict:
    """Her bar için yalnızca geçmişe bakan (causal) 6 aile özelliklerini ön-hesaplar."""
    n = len(bars)
    atr1m = [0.0] * n
    atr5m = [0.0] * n
    z_vwap = [0.0] * n
    vel = [0.0] * n
    acc = [0.0] * n
    wick_ratio = [0.0] * n
    lam_buy = [None] * n
    hft_imb = [None] * n
    hft_depth_ratio = [None] * n
    hft_big_neg = [False] * n
    gl_lead_bear = [False] * n
    oi_exhaust = [False] * n

    trs1: list[float] = []
    trs5: list[float] = []
    bucket5: list[dict] = []
    last5_c: float | None = None
    cur_atr5 = 0.0

    # 30 barlık kayan VWAP & std için; 20 barlık lambda_buy penceresi
    lam_hist: list[float] = []
    depth_hist: list[float] = []
    ema_p = bars[0]["c"] if n else 0.0
    prev_ema_p = ema_p
    prev_vel = 0.0

    oi_ts_list, oi_val_list = oi_series if oi_series else ([], [])

    for i in range(n):
        b = bars[i]
        c = b["c"]
        if i > 0:
            pc = bars[i - 1]["c"]
            tr1 = max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc))
            trs1.append(tr1)
            if len(trs1) >= 14:
                atr1m[i] = (sum(trs1[-14:]) / 14.0) / c * 100.0 if c else 0.0

        bucket5.append(b)
        if len(bucket5) == 5:
            h5 = max(x["h"] for x in bucket5)
            l5 = min(x["l"] for x in bucket5)
            ref_c = last5_c if last5_c is not None else bucket5[0]["o"]
            tr5 = max(h5 - l5, abs(h5 - ref_c), abs(l5 - ref_c))
            trs5.append(tr5)
            last5_c = bucket5[-1]["c"]
            if len(trs5) >= 14:
                cur_atr5 = (sum(trs5[-14:]) / 14.0) / last5_c * 100.0 if last5_c else 0.0
            bucket5 = []
        atr5m[i] = cur_atr5 if cur_atr5 > 0 else atr1m[i] * 2.0

        # EMA tabanlı yumuşatılmış kinematik hız & ivme (gürültü patlamasını önler)
        alpha = 2.0 / (5.0 + 1.0)
        prev_ema_p = ema_p
        ema_p = alpha * c + (1.0 - alpha) * ema_p
        cur_vel = ((ema_p - prev_ema_p) / prev_ema_p * 100.0) if prev_ema_p > 0 else 0.0
        vel[i] = cur_vel
        acc[i] = cur_vel - prev_vel
        prev_vel = cur_vel

        # Üst fitil reddi
        rng = b["h"] - b["l"]
        if rng > 0:
            wick_ratio[i] = (b["h"] - max(b["o"], b["c"])) / rng

        # 30 bar VWAP Z-skoru
        if i >= 20:
            win = bars[max(0, i - 29) : i + 1]
            v_sum = sum(x["qv"] for x in win)
            if v_sum > 0:
                tps = [(x["h"] + x["l"] + x["c"]) / 3.0 for x in win]
                vwap = sum(tp * x["qv"] for tp, x in zip(tps, win)) / v_sum
                var = sum(x["qv"] * (tp - vwap) ** 2 for tp, x in zip(tps, win)) / v_sum
                sd = max(math.sqrt(max(0.0, var)), c * 0.0005)
                z_vwap[i] = (c - vwap) / sd

        # Ters Kyle Lambda (birim alıcı hacminin fiyatı yukarı taşıma gücü)
        if i >= 3:
            c3 = bars[i - 3]["c"]
            dp_pct = ((c - c3) / c3 * 100.0) if c3 > 0 else 0.0
            tb_val = sum(bars[j].get("tb", 0.0) for j in range(i - 2, i + 1))
            if tb_val > 0:
                # 10.000 birimlik hacim başına % fiyat ilerlemesi
                raw_lam = dp_pct / (tb_val / 10000.0)
                lam_buy[i] = raw_lam
                lam_hist.append(raw_lam)

        # Track B: Gerçek HFT emir defteri & büyük lot özellikleri
        if hft_map is not None:
            m_ts = b["t"] // 60
            hm = hft_map.get(m_ts)
            if hm:
                hft_imb[i] = hm.get("depth_imbalance")
                d_try = hm.get("depth_try")
                if d_try is not None and d_try > 0:
                    depth_hist.append(d_try)
                    if len(depth_hist) >= 10:
                        med_d = statistics.median(depth_hist[-30:])
                        if med_d > 0:
                            hft_depth_ratio[i] = d_try / med_d
                bn = hm.get("big_net")
                if bn is not None and bn < -15000.0:
                    hft_big_neg[i] = True

        # Track C: Global USDT Perp Lead-Lag ayrışması
        if gl_map is not None and i >= 3:
            t_sec = b["t"]
            g0 = gl_map.get(t_sec)
            g1 = gl_map.get(t_sec - 60)
            g2 = gl_map.get(t_sec - 120)
            g3 = gl_map.get(t_sec - 180)
            if g0 and g1 and g2 and g3:
                gl_peak = max(g1["h"], g2["h"], g3["h"])
                gl_dd = (gl_peak - g0["c"]) / g0["c"] * 100.0 if g0["c"] > 0 else 0.0
                gl_ret1 = (g0["c"] - g1["c"]) / g1["c"] * 100.0 if g1["c"] > 0 else 0.0
                tr_peak = max(bars[i - 1]["h"], bars[i - 2]["h"], bars[i - 3]["h"])
                tr_dd = (tr_peak - c) / c * 100.0 if c > 0 else 0.0
                # Global son 1-3 dk tepesinden >= %0.45 düştü ve son 1m kırmızı, TRY henüz <%0.25 düşmüş
                if gl_dd >= 0.45 and gl_ret1 <= -0.15 and tr_dd <= 0.25:
                    gl_lead_bear[i] = True

        # Track A OI alt kümesi: Fiyat son 15 dk yükselirken OI düşüyorsa (short-covering tükenişi)
        if oi_ts_list and i >= 15:
            t_ms = b["t"] * 1000
            idx_now = bisect.bisect_right(oi_ts_list, t_ms) - 1
            idx_prev = bisect.bisect_right(oi_ts_list, t_ms - 15 * 60 * 1000) - 1
            if idx_now >= 0 and idx_prev >= 0 and idx_now != idx_prev:
                # 25 dk'dan eski bayat OI verisini kullanma
                if (t_ms - oi_ts_list[idx_now]) <= 25 * 60 * 1000:
                    oi0 = oi_val_list[idx_prev]
                    oi1 = oi_val_list[idx_now]
                    c15 = bars[i - 15]["c"]
                    dp15 = (c - c15) / c15 * 100.0 if c15 > 0 else 0.0
                    if oi0 > 0 and dp15 >= 0.8 and (oi1 - oi0) / oi0 * 100.0 <= -0.8:
                        oi_exhaust[i] = True

    return {
        "atr1m": atr1m,
        "atr5m": atr5m,
        "z_vwap": z_vwap,
        "vel": vel,
        "acc": acc,
        "wick_ratio": wick_ratio,
        "lam_buy": lam_buy,
        "hft_imb": hft_imb,
        "hft_depth_ratio": hft_depth_ratio,
        "hft_big_neg": hft_big_neg,
        "gl_lead_bear": gl_lead_bear,
        "oi_exhaust": oi_exhaust,
    }


def simulate_trade(
    bars: list[dict],
    feats: dict,
    i0: int,
    horizon: int,
    policy: str,
    q50: float,
    q70: float,
    sym_lam_med: float,
    slip_buy_pct: float,
    slip_sell_pct: float,
    half_spread_pct: float,
    sl_pct: float = 1.5,
    tp_pct: float = 2.0,
) -> dict:
    """Tek bir giriş üzerinde seçilen çıkış politikasını sıfır look-ahead ile koşturur."""
    raw_entry = bars[i0]["c"]
    entry = raw_entry * (1.0 + slip_buy_pct / 100.0)
    end_idx = min(i0 + horizon, len(bars) - 1)
    if end_idx <= i0 or entry <= 0:
        return {}

    # Gerçek MFE (ufuk sonuna kadar)
    mfe_pct = max((bars[k]["h"] - entry) / entry * 100.0 for k in range(i0 + 1, end_idx + 1))

    peak = entry
    peak_bar = i0
    stop_price = entry * (1.0 - sl_pct / 100.0)
    trail_active = False
    persist_live = 0
    cusum = 0.0

    # Kısmi çıkış takibi
    rem_qty = 1.0
    legs: list[tuple[float, float, str]] = []  # (qty, gross_ret_pct, exec_type: 'maker'|'taker')
    partial_done = False

    # Maker Chase durumu
    maker_pending = False
    maker_ask = 0.0
    maker_ttl = 0
    maker_qty = 1.0
    maker_attempts = 0
    maker_fills = 0

    def _add_taker(qty: float, px: float, reason_tag: str):
        sell_px = px * (1.0 - slip_sell_pct / 100.0)
        ret = (sell_px / entry - 1.0) * 100.0
        legs.append((qty, ret, "taker"))
        return reason_tag

    def _add_maker(qty: float, px: float):
        ret = (px / entry - 1.0) * 100.0
        legs.append((qty, ret, "maker"))

    exit_reason = "horizon"
    exit_bar = end_idx

    for k in range(i0 + 1, end_idx + 1):
        b = bars[k]
        atr5 = max(0.25, feats["atr5m"][k] or 0.6)
        atr1 = max(0.10, feats["atr1m"][k] or 0.3)

        # 1) ÖNCE BEKLEYEN MAKER CHASE EMRİNİ KONTROL ET (Muhafazakâr sıra: önce stop, sonra dolum)
        if maker_pending:
            if b["l"] <= stop_price:
                exit_reason = _add_taker(rem_qty, stop_price, "maker_fail_stop")
                rem_qty = 0.0
                exit_bar = k
                break
            if b["h"] > maker_ask:
                _add_maker(maker_qty, maker_ask)
                maker_fills += 1
                rem_qty -= maker_qty
                maker_pending = False
                if rem_qty <= 1e-6:
                    exit_reason = "maker_fill"
                    exit_bar = k
                    break
            else:
                maker_ttl -= 1
                if maker_ttl <= 0:
                    # Chase süresi doldu -> Taker fallback
                    exit_reason = _add_taker(maker_qty, b["c"], "maker_timeout_taker")
                    rem_qty -= maker_qty
                    maker_pending = False
                    if rem_qty <= 1e-6:
                        exit_bar = k
                        break

        # Tepe güncellemesi
        if b["h"] > peak:
            peak = b["h"]
            peak_bar = k
            persist_live = 0
        cur_mfe = (peak - entry) / entry * 100.0
        close_pnl = (b["c"] - entry) / entry * 100.0
        dd_from_peak = (peak - b["c"]) / b["c"] * 100.0 if b["c"] > 0 else 0.0
        stall_bars = k - peak_bar

        # --- POLİTİKA 1: B1_FIXED_SLTP ---
        if policy == "B1_FIXED_SLTP":
            sl_px = entry * (1.0 - sl_pct / 100.0)
            tp_px = entry * (1.0 + tp_pct / 100.0)
            if b["l"] <= sl_px:
                exit_reason = _add_taker(rem_qty, sl_px, "fixed_sl")
                rem_qty = 0.0
                exit_bar = k
                break
            if b["h"] >= tp_px:
                _add_maker(rem_qty, tp_px)
                maker_attempts += 1
                maker_fills += 1
                exit_reason = "fixed_tp"
                rem_qty = 0.0
                exit_bar = k
                break
            continue

        # --- POLİTİKA 2: B2_TRAIL_1.0xATR5m ---
        if policy == "B2_TRAIL_1.0xATR5m":
            if b["l"] <= stop_price:
                exit_reason = _add_taker(rem_qty, stop_price, "stop_loss")
                rem_qty = 0.0
                exit_bar = k
                break
            if cur_mfe >= 0.5:
                trail_active = True
            if trail_active:
                stop_price = max(stop_price, peak * (1.0 - 1.0 * atr5 / 100.0))
                if b["c"] <= stop_price:
                    exit_reason = _add_taker(rem_qty, b["c"], "atr5_trail")
                    rem_qty = 0.0
                    exit_bar = k
                    break
            continue

        # --- POLİTİKA 3: B3_TRAIL_0.3xATR1m_CLOSE ---
        if policy == "B3_TRAIL_0.3xATR1m_CLOSE":
            if b["l"] <= stop_price:
                exit_reason = _add_taker(rem_qty, stop_price, "stop_loss")
                rem_qty = 0.0
                exit_bar = k
                break
            if cur_mfe >= 0.5:
                trail_active = True
            if trail_active:
                stop_price = max(stop_price, peak * (1.0 - 0.3 * atr1 / 100.0))
                if b["c"] <= stop_price:
                    exit_reason = _add_taker(rem_qty, b["c"], "atr1_tight_close")
                    rem_qty = 0.0
                    exit_bar = k
                    break
            continue

        # --- POLİTİKA 4: B4_LIVE_SIGNAL_1.2 ---
        if policy == "B4_LIVE_SIGNAL_1.2":
            if b["l"] <= stop_price:
                exit_reason = _add_taker(rem_qty, stop_price, "stop_loss")
                rem_qty = 0.0
                exit_bar = k
                break
            if dd_from_peak >= 5.0:
                exit_reason = _add_taker(rem_qty, b["c"], "hard_retreat_5pct")
                rem_qty = 0.0
                exit_bar = k
                break
            thr = max(0.5 * atr1, 1.2)
            if dd_from_peak >= thr:
                persist_live += 1
                if persist_live >= 2:
                    exit_reason = _add_taker(rem_qty, b["c"], "live_signal_1.2")
                    rem_qty = 0.0
                    exit_bar = k
                    break
            else:
                persist_live = 0
            continue

        # --- POLİTİKA 5: B5_NAIVE_PARTIAL_50 ---
        if policy == "B5_NAIVE_PARTIAL_50":
            if b["l"] <= stop_price:
                exit_reason = _add_taker(rem_qty, stop_price, "stop_loss")
                rem_qty = 0.0
                exit_bar = k
                break
            if not partial_done and b["h"] >= entry * (1.0 + q50 / 100.0):
                p_px = entry * (1.0 + q50 / 100.0)
                _add_maker(0.5, p_px)
                maker_attempts += 1
                maker_fills += 1
                rem_qty -= 0.5
                partial_done = True
                stop_price = max(stop_price, entry * 1.003)
            if cur_mfe >= 0.5:
                trail_active = True
            if trail_active:
                stop_price = max(stop_price, peak * (1.0 - 1.0 * atr5 / 100.0))
                if b["c"] <= stop_price:
                    exit_reason = _add_taker(rem_qty, b["c"], "partial_then_trail")
                    rem_qty = 0.0
                    exit_bar = k
                    break
            continue

        # --- P1 .. P5: ÖNERİLEN MİMARİ AİLESİ ---
        # Faz 0 başlangıç geniş nefes alma alanı
        if k == i0 + 1:
            init_stop_pct = min(2.5, max(1.2, 1.2 * atr5))
            stop_price = entry * (1.0 - init_stop_pct / 100.0)

        if b["l"] <= stop_price:
            exit_reason = _add_taker(rem_qty, stop_price, "elastic_stop")
            rem_qty = 0.0
            exit_bar = k
            break

        # Acil devre kesici (Hard retreat %5.0)
        if dd_from_peak >= 5.0:
            exit_reason = _add_taker(rem_qty, b["c"], "hard_retreat")
            rem_qty = 0.0
            exit_bar = k
            break

        # Faz 1: Maliyet üstü kilit
        if cur_mfe >= max(0.5 * atr5, 0.55):
            net_floor = entry * (1.0 + 0.0040)
            stop_price = max(stop_price, net_floor)

        # Faz 2/3: Elastik Kademe-Bağımlı Daralan Ratchet
        if cur_mfe >= max(0.8, 0.6 * q50):
            u_norm = cur_mfe / max(0.8, q50)
            gap_pct = max(0.35 * atr5, (1.10 * atr5) / (1.0 + 0.35 * u_norm))
            stop_price = max(stop_price, peak * (1.0 - gap_pct / 100.0))

        if policy == "P1_ELASTIC_RATCHET":
            if b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break
            continue

        # Sinyal bileşenleri (Aile 2, 3, 4)
        in_upper_tier = (close_pnl >= max(0.8, 0.75 * q50)) or (feats["z_vwap"][k] >= 2.2)
        kin_decel = (feats["vel"][k] > -0.05 and feats["acc"][k] < -0.03) or (stall_bars >= 2)
        wick_rej = feats["wick_ratio"][k] >= 0.50

        lam_val = feats["lam_buy"][k]
        abs_weak = lam_val is not None and sym_lam_med > 0 and lam_val < 0.45 * sym_lam_med
        hft_bad = (
            (feats["hft_imb"][k] is not None and feats["hft_imb"][k] < -0.10)
            or (feats["hft_depth_ratio"][k] is not None and feats["hft_depth_ratio"][k] < 0.70)
            or feats["hft_big_neg"][k]
        )
        absorption_sig = abs_weak or wick_rej or hft_bad

        lead_sig = feats["gl_lead_bear"][k] or feats["oi_exhaust"][k]

        if policy == "P2_ELASTIC_PLUS_ABSORPTION":
            if in_upper_tier and kin_decel and absorption_sig and close_pnl >= 0.5:
                exit_reason = _add_taker(rem_qty, b["c"], "absorption_decel")
                rem_qty = 0.0
                exit_bar = k
                break
            if b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break
            continue

        if policy == "P3_ELASTIC_PLUS_LEADLAG":
            if close_pnl >= 0.5 and lead_sig:
                exit_reason = _add_taker(rem_qty, b["c"], "leadlag_oi_exit")
                rem_qty = 0.0
                exit_bar = k
                break
            if b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break
            continue

        # P4 & P5: Kademe Ağırlıklı Sönümlü CUSUM + Post-Only Maker Chase
        z_sum = 0.0
        if kin_decel:
            z_sum += 0.65
        if abs_weak:
            z_sum += 0.85
        if wick_rej:
            z_sum += 0.55
        if hft_bad:
            z_sum += 0.85
        if lead_sig:
            z_sum += 1.15

        tier_w = 0.4
        if close_pnl >= q70:
            tier_w = 1.6
        elif close_pnl >= q50:
            tier_w = 1.15
        elif close_pnl >= 0.6:
            tier_w = 0.75

        cusum = max(0.0, 0.72 * cusum + tier_w * z_sum)

        if policy == "P4_FULL_HYBRID_CUSUM_MAKER":
            if not maker_pending and close_pnl >= 0.6 and cusum >= 2.1:
                maker_pending = True
                maker_ask = b["c"] * (1.0 + half_spread_pct / 100.0)
                maker_ttl = 2
                maker_qty = rem_qty
                maker_attempts += 1
            elif b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break

        elif policy == "P5_ASYM_PARTIAL_CUSUM_MAKER":
            if not partial_done and not maker_pending and close_pnl >= max(0.6, 0.8 * q50) and cusum >= 1.7:
                maker_pending = True
                maker_ask = b["c"] * (1.0 + half_spread_pct / 100.0)
                maker_ttl = 2
                maker_qty = 0.55
                partial_done = True
                maker_attempts += 1
            elif partial_done and not maker_pending and close_pnl >= q50 and cusum >= 2.6:
                maker_pending = True
                maker_ask = b["c"] * (1.0 + half_spread_pct / 100.0)
                maker_ttl = 2
                maker_qty = rem_qty
                maker_attempts += 1
            elif b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break

    if rem_qty > 1e-6:
        _add_taker(rem_qty, bars[end_idx]["c"], "horizon")

    gross_ret = sum(q * r for q, r, _ in legs)
    net_by_regime = {}
    for rname, fees in FEE_REGIMES.items():
        cost = fees["entry"] + sum(
            q * (fees["maker_exit"] if ex == "maker" else fees["taker_exit"]) for q, _, ex in legs
        )
        net_by_regime[rname] = gross_ret - cost

    # Kapanış sonrası kalan devam (kaçırılan devam)
    if exit_bar < end_idx:
        post_max = max((bars[j]["h"] - entry) / entry * 100.0 for j in range(exit_bar + 1, end_idx + 1))
        missed = max(0.0, post_max - gross_ret)
    else:
        missed = 0.0
    giveback = max(0.0, mfe_pct - gross_ret)
    capture_pct = (gross_ret / mfe_pct * 100.0) if mfe_pct > 0.2 else float("nan")

    return {
        "gross": gross_ret,
        "nets": net_by_regime,
        "mfe": mfe_pct,
        "giveback": giveback,
        "missed": missed,
        "capture": capture_pct,
        "reason": exit_reason,
        "maker_attempts": maker_attempts,
        "maker_fills": maker_fills,
    }


def evaluate_cohort(name: str, events: list[dict], horizon: int) -> list[dict]:
    """Olayları kronolojik %60 Train / %40 OOS Test olarak böler ve 10 politikayı koşturur."""
    events.sort(key=lambda e: e["entry_ts"])
    split = int(len(events) * 0.60)
    train_ev = events[:split]
    test_ev = events[split:]

    # Sadece Train setinden MFE kantilleri ve sembol bazlı lambda medyanı hesapla (Sıfır look-ahead)
    train_mfes_by_sym: dict[str, list[float]] = defaultdict(list)
    train_lams_by_sym: dict[str, list[float]] = defaultdict(list)
    all_train_mfes: list[float] = []

    for ev in train_ev:
        bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
        e_px = bars[i0]["c"]
        end_i = min(i0 + horizon, len(bars) - 1)
        mfe = max((bars[k]["h"] - e_px) / e_px * 100.0 for k in range(i0 + 1, end_i + 1))
        train_mfes_by_sym[ev["symbol"]].append(mfe)
        all_train_mfes.append(mfe)
        l_vals = [
            feats["lam_buy"][k]
            for k in range(max(0, i0 - 120), i0 + 1)
            if feats["lam_buy"][k] is not None and feats["lam_buy"][k] > 0
        ]
        if l_vals:
            train_lams_by_sym[ev["symbol"]].extend(l_vals)

    global_q50 = max(1.2, _percentile(all_train_mfes, 0.50))
    global_q70 = max(2.2, _percentile(all_train_mfes, 0.70))
    sym_q50 = {s: max(1.2, _percentile(v, 0.50)) if len(v) >= 8 else global_q50 for s, v in train_mfes_by_sym.items()}
    sym_q70 = {s: max(2.2, _percentile(v, 0.70)) if len(v) >= 8 else global_q70 for s, v in train_mfes_by_sym.items()}
    sym_lam = {s: statistics.median(v) if len(v) >= 15 else 0.0 for s, v in train_lams_by_sym.items()}

    results_rows: list[dict] = []
    for pol in POLICIES:
        for part_name, subset in [("TRAIN", train_ev), ("OOS_TEST", test_ev)]:
            outs = []
            for ev in subset:
                s = ev["symbol"]
                res = simulate_trade(
                    ev["bars"],
                    ev["feats"],
                    ev["i0"],
                    horizon,
                    pol,
                    sym_q50.get(s, global_q50),
                    sym_q70.get(s, global_q70),
                    sym_lam.get(s, 0.0),
                    ev.get("slip_buy", 0.03),
                    ev.get("slip_sell", 0.08),
                    ev.get("half_spread", 0.05),
                    sl_pct=ev.get("sl_pct", 1.5),
                    tp_pct=ev.get("tp_pct", 2.0),
                )
                if res:
                    outs.append(res)
            if not outs:
                continue
            n_tr = len(outs)
            gross_m = statistics.fmean(x["gross"] for x in outs)
            net_taker = [x["nets"]["taker_taker_040"] for x in outs]
            net_thyb = [x["nets"]["taker_in_hybrid_out"] for x in outs]
            net_mhyb = [x["nets"]["maker_in_hybrid_out"] for x in outs]
            net_bnb = [x["nets"]["maker_hybrid_bnb_015"] for x in outs]

            # Ana kıyas rejimi: taker_in_hybrid_out (canlı giriş + hibrit çıkış gerçekçiliği) ve maker_hybrid_bnb_015
            ci_lo, ci_hi = _boot_ci(net_bnb) if part_name == "OOS_TEST" else (float("nan"), float("nan"))
            wins = sum(1 for x in net_bnb if x > 0)
            sum_win = sum(x for x in net_bnb if x > 0)
            sum_loss = abs(sum(x for x in net_bnb if x < 0))
            pf = (sum_win / sum_loss) if sum_loss > 0 else float("inf")
            caps = [x["capture"] for x in outs if not math.isnan(x["capture"])]
            m_att = sum(x["maker_attempts"] for x in outs)
            m_fil = sum(x["maker_fills"] for x in outs)

            results_rows.append(
                {
                    "cohort": name,
                    "split": part_name,
                    "policy": pol,
                    "n": n_tr,
                    "gross_avg": gross_m,
                    "net_taker_040": statistics.fmean(net_taker),
                    "net_taker_hyb": statistics.fmean(net_thyb),
                    "net_maker_hyb": statistics.fmean(net_mhyb),
                    "net_bnb_015": statistics.fmean(net_bnb),
                    "ci95_lo_bnb": ci_lo,
                    "ci95_hi_bnb": ci_hi,
                    "median_bnb": statistics.median(net_bnb),
                    "win_rate_bnb": wins / n_tr * 100.0,
                    "profit_factor_bnb": pf,
                    "p05_bnb": _percentile(net_bnb, 0.05),
                    "mfe_avg": statistics.fmean(x["mfe"] for x in outs),
                    "mfe_capture_pct": statistics.fmean(caps) if caps else 0.0,
                    "giveback_avg": statistics.fmean(x["giveback"] for x in outs),
                    "missed_avg": statistics.fmean(x["missed"] for x in outs),
                    "maker_attempts": m_att,
                    "maker_fills": m_fil,
                    "maker_fill_rate": (m_fil / m_att * 100.0) if m_att > 0 else 0.0,
                }
            )
    return results_rows


def load_track_a(conn) -> tuple[list[dict], dict]:
    """Track A: auto_paper_trades son 90 gün × 1m mumlar × futures_metrics OI."""
    max_t = conn.execute("select max(entry_time) from auto_paper_trades where status='closed'").fetchone()[0]
    since = float(max_t) - 90 * 86400
    rows = conn.execute(
        """select symbol, entry_time, entry_price, stop_loss, take_profit, pnl_pct
           from auto_paper_trades
           where status='closed' and entry_time >= %s and entry_price > 0
           order by entry_time""",
        (since,),
    ).fetchall()
    trades = []
    for sym, et, ep, sl, tp, pnl in rows:
        ep = float(ep)
        sl_p = abs((float(sl) / ep - 1.0) * 100.0) if sl and float(sl) > 0 else 1.5
        tp_p = abs((float(tp) / ep - 1.0) * 100.0) if tp and float(tp) > 0 else 2.0
        trades.append(
            {
                "symbol": sym,
                "entry_ts": float(et),
                "ep": ep,
                "sl_pct": max(0.5, min(5.0, sl_p)),
                "tp_pct": max(0.8, min(10.0, tp_p)),
                "real_pnl": float(pnl) if pnl is not None else None,
            }
        )
    syms = sorted({t["symbol"] for t in trades})
    min_ms = int((since - 3600) * 1000)
    max_ms = int((float(max_t) + 4 * 3600 + 600) * 1000)

    # İşlem pencerelerini sembol bazında birleştir (25M satır yerine yalnızca ~700k işlem penceresi barı çekilir)
    win_by_sym: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for tr in trades:
        s_ms = int((tr["entry_ts"] - 3600) * 1000)
        e_ms = int((tr["entry_ts"] + 4 * 3600 + 600) * 1000)
        lst = win_by_sym[tr["symbol"]]
        if lst and s_ms <= lst[-1][1]:
            lst[-1] = (lst[-1][0], max(lst[-1][1], e_ms))
        else:
            lst.append((s_ms, e_ms))

    # OI eşleşmesi (futures_symbol_map -> futures_metrics)
    fmap = dict(
        conn.execute("select try_symbol, perp_symbol from futures_symbol_map where perp_symbol is not null").fetchall()
    )
    perp_syms = sorted({fmap[s] for s in syms if s in fmap})
    oi_by_perp: dict[str, tuple[list[int], list[float]]] = {}
    if perp_syms:
        print(f"  [Track A] OI yükleniyor ({len(perp_syms)} perp)...", flush=True)
        cur2 = conn.cursor(name="track_a_oi")
        cur2.itersize = 20000
        cur2.execute(
            """select fut_symbol, ts, oi_value
               from futures_metrics
               where fut_symbol = ANY(%s) and ts >= %s and ts <= %s and oi_value is not null
               order by fut_symbol, ts""",
            (perp_syms, min_ms, max_ms),
        )
        tmp_ts: dict[str, list[int]] = defaultdict(list)
        tmp_v: dict[str, list[float]] = defaultdict(list)
        for fs, ts, oiv in cur2:
            tmp_ts[fs].append(int(ts))
            tmp_v[fs].append(float(oiv))
        cur2.close()
        for fs in tmp_ts:
            oi_by_perp[fs] = (tmp_ts[fs], tmp_v[fs])

    # Her birleştirilmiş pencere için indeksli 1m mum çekimi + lokal özellik hesabı
    print(f"  [Track A] {len(trades)} işlem ({len(syms)} sembol) için 1m mumlar yükleniyor...", flush=True)
    events = []
    real_pnls = []
    # Sembol bazında tüm birleştirilmiş aralıkları tek sorguda çekmek için (symbol, start_ms, end_ms) listesi
    sym_idx_map: dict[str, list[tuple[int, int, list[dict]]]] = defaultdict(list)
    for sym, intervals in win_by_sym.items():
        for w0, w1 in intervals:
            crows = conn.execute(
                """select open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
                   from historical_candles
                   where timeframe='1m' and symbol=%s and open_time >= %s and open_time <= %s
                   order by open_time""",
                (sym, w0, w1),
            ).fetchall()
            if len(crows) < 50:
                continue
            blist = [
                {
                    "t": int(r[0]) // 1000,
                    "o": float(r[1]),
                    "h": float(r[2]),
                    "l": float(r[3]),
                    "c": float(r[4]),
                    "qv": float(r[5] or 0.0),
                    "tb": float(r[6] or 0.0),
                }
                for r in crows
            ]
            oi_ser = oi_by_perp.get(fmap.get(sym, ""))
            feats = compute_bar_features(blist, oi_series=oi_ser)
            ts_arr = [b["t"] for b in blist]
            sym_idx_map[sym].append((w0 // 1000, w1 // 1000, blist, feats, ts_arr))

    for tr in trades:
        sym = tr["symbol"]
        t_sec = int(tr["entry_ts"])
        for w0_s, w1_s, blist, feats, ts_arr in sym_idx_map.get(sym, []):
            if w0_s <= t_sec <= w1_s:
                idx = bisect.bisect_left(ts_arr, t_sec)
                if idx >= 30 and idx + 30 < len(blist):
                    events.append(
                        {
                            "symbol": sym,
                            "entry_ts": tr["entry_ts"],
                            "bars": blist,
                            "feats": feats,
                            "i0": idx,
                            "sl_pct": tr["sl_pct"],
                            "tp_pct": tr["tp_pct"],
                            "slip_buy": 0.03,
                            "slip_sell": 0.08,
                            "half_spread": 0.05,
                        }
                    )
                    if tr["real_pnl"] is not None:
                        real_pnls.append(tr["real_pnl"])
                break

    meta = {
        "n_events": len(events),
        "n_symbols": len({e["symbol"] for e in events}),
        "real_avg_pnl": statistics.fmean(real_pnls) if real_pnls else float("nan"),
        "date_from": datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d"),
        "date_to": datetime.fromtimestamp(float(max_t), timezone.utc).strftime("%Y-%m-%d"),
    }
    return events, meta


def load_track_b(conn) -> tuple[list[dict], dict]:
    """Track B: hft_minute_features (6 sembol) × 1m mumlar, nedensel kırılım girişleri."""
    events = []
    min_ts_all = None
    max_ts_all = None
    for sym in TRACK_B_SYMBOLS:
        hrows = conn.execute(
            """select minute_ts, depth_imbalance, depth_try, big_net, buy_qv
               from hft_minute_features
               where symbol=%s order by minute_ts""",
            (sym,),
        ).fetchall()
        if len(hrows) < 500:
            continue
        hft_map = {
            int(r[0]): {
                "depth_imbalance": float(r[1]) if r[1] is not None else None,
                "depth_try": float(r[2]) if r[2] is not None else None,
                "big_net": float(r[3]) if r[3] is not None else None,
                "buy_qv": float(r[4]) if r[4] is not None else None,
            }
            for r in hrows
        }
        m0 = int(hrows[0][0]) * 60000
        m1 = int(hrows[-1][0]) * 60000
        min_ts_all = m0 if min_ts_all is None else min(min_ts_all, m0)
        max_ts_all = m1 if max_ts_all is None else max(max_ts_all, m1)
        crows = conn.execute(
            """select open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
               from historical_candles
               where timeframe='1m' and symbol=%s and open_time >= %s and open_time <= %s
               order by open_time""",
            (sym, m0, m1),
        ).fetchall()
        blist = [
            {
                "t": int(r[0]) // 1000,
                "o": float(r[1]),
                "h": float(r[2]),
                "l": float(r[3]),
                "c": float(r[4]),
                "qv": float(r[5] or 0.0),
                "tb": float(r[6] or 0.0),
            }
            for r in crows
        ]
        if len(blist) < 200:
            continue
        feats = compute_bar_features(blist, hft_map=hft_map)
        # Kırılım girişi: son 30 dk dibinden >= +%2.0 kapanış, çakışmasız 120 bar ufuk
        i = 30
        while i < len(blist) - 125:
            dip = min(blist[j]["l"] for j in range(i - 30, i + 1))
            if dip > 0 and (blist[i]["c"] / dip - 1.0) * 100.0 >= 2.0:
                events.append(
                    {
                        "symbol": sym,
                        "entry_ts": float(blist[i]["t"]),
                        "bars": blist,
                        "feats": feats,
                        "i0": i,
                        "sl_pct": 1.5,
                        "tp_pct": 2.5,
                        "slip_buy": 0.04,
                        "slip_sell": 0.10,
                        "half_spread": 0.06,
                    }
                )
                i += 120
            else:
                i += 1

    meta = {
        "n_events": len(events),
        "n_symbols": len({e["symbol"] for e in events}),
        "date_from": datetime.fromtimestamp((min_ts_all or 0) / 1000, timezone.utc).strftime("%Y-%m-%d"),
        "date_to": datetime.fromtimestamp((max_ts_all or 0) / 1000, timezone.utc).strftime("%Y-%m-%d"),
    }
    return events, meta


def load_track_c() -> tuple[list[dict], dict]:
    """Track C: 10 TRY sembolü × Global USDT Perp/Spot Lead-Lag × gerçek /depth kayma profili."""
    events = []
    depth_profiles = {}
    for sym in TRACK_C_SYMBOLS:
        tr_bars = _fetch_klines_cached(BINANCE_TR_API, sym, f"{sym}_14d.json", days=14)
        if len(tr_bars) < 300:
            continue
        base = sym[:-3]
        usdt_sym = f"{base}USDT"
        try:
            gl_bars = _fetch_klines_cached(BINANCE_FAPI, usdt_sym, f"{usdt_sym}_perp_14d.json", days=14)
        except Exception:
            try:
                gl_bars = _fetch_klines_cached(BINANCE_SPOT, usdt_sym, f"{usdt_sym}_spot_14d.json", days=14)
            except Exception:
                gl_bars = []
        gl_map = {b["t"]: b for b in gl_bars} if gl_bars else None
        dp = _fetch_depth_profile(sym, notional_try=2000.0)
        depth_profiles[sym] = dp
        feats = compute_bar_features(tr_bars, gl_map=gl_map)

        i = 30
        while i < len(tr_bars) - 125:
            dip = min(tr_bars[j]["l"] for j in range(i - 30, i + 1))
            if dip > 0 and (tr_bars[i]["c"] / dip - 1.0) * 100.0 >= 2.0:
                events.append(
                    {
                        "symbol": sym,
                        "entry_ts": float(tr_bars[i]["t"]),
                        "bars": tr_bars,
                        "feats": feats,
                        "i0": i,
                        "sl_pct": 1.5,
                        "tp_pct": 2.5,
                        "slip_buy": dp["buy_slip"],
                        "slip_sell": dp["sell_slip"],
                        "half_spread": dp["half_spread"],
                    }
                )
                i += 120
            else:
                i += 1

    meta = {
        "n_events": len(events),
        "n_symbols": len({e["symbol"] for e in events}),
        "depth_profiles": depth_profiles,
    }
    return events, meta


def write_outputs(all_rows: list[dict], metas: dict) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if all_rows:
        with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
            w.writeheader()
            w.writerows(all_rows)

    lines = [
        "# Kademeli & Proaktif Çıkış Önerileri — Çok Katmanlı OOS Backtest Sonuçları",
        "",
        f"Tarih: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Protokol: Kronolojik %60 Eğitim / %40 OOS Test | Sıfır look-ahead",
        "",
        "## Veri Kapsamı ve Örneklem",
        f"- **Track A (Gerçek Paper İşlemleri):** `{metas['A']['n_events']}` işlem, `{metas['A']['n_symbols']}` sembol, tarih `{metas['A']['date_from']} -> {metas['A']['date_to']}`, kayıtlı gerçek ort. K/Z: `{metas['A']['real_avg_pnl']:+.3f}%` (ufuk 240 dk)",
        f"- **Track B (HFT Emir Defteri & Tick Verisi):** `{metas['B']['n_events']}` kırılım olayı, `{metas['B']['n_symbols']}` sembol, tarih `{metas['B']['date_from']} -> {metas['B']['date_to']}` (ufuk 120 dk)",
        f"- **Track C (Global USDT Lead-Lag + Gerçek `/depth` Kayma):** `{metas['C']['n_events']}` kırılım olayı, `{metas['C']['n_symbols']}` sembol, son 14 gün (ufuk 120 dk)",
        "",
    ]

    for cname, label in [
        ("Track_A_Real_Trades", "Track A — Gerçek İşlem Kohortu (OOS Test)"),
        ("Track_B_HFT_Orderbook", "Track B — HFT Emir Defteri & Tick Kohortu (OOS Test)"),
        ("Track_C_Global_LeadLag", "Track C — Global USDT Perp Lead-Lag + Gerçek Defter Kohortu (OOS Test)"),
    ]:
        sub = [r for r in all_rows if r["cohort"] == cname and r["split"] == "OOS_TEST"]
        sub.sort(key=lambda r: r["net_bnb_015"], reverse=True)
        lines.append(f"## {label}")
        lines.append("")
        lines.append(
            "| Politika | n | Brüt Ort | Net (Taker %0.40) | Net (Taker+Hyb) | Net (Maker+BNB %0.15) | %95 CI (BNB) | Kazanma | PF | MFE Yakalama | Geri Verilen | Kaçırılan | Maker Dolum |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|")
        for r in sub:
            ci = f"[{r['ci95_lo_bnb']:+.3f}, {r['ci95_hi_bnb']:+.3f}]" if not math.isnan(r["ci95_lo_bnb"]) else "-"
            m_info = (
                f"{r['maker_fill_rate']:.1f}% ({r['maker_fills']}/{r['maker_attempts']})"
                if r["maker_attempts"] > 0
                else "-"
            )
            lines.append(
                f"| `{r['policy']}` | {r['n']} | {r['gross_avg']:+.3f}% | {r['net_taker_040']:+.3f}% | "
                f"{r['net_taker_hyb']:+.3f}% | **{r['net_bnb_015']:+.3f}%** | {ci} | {r['win_rate_bnb']:.1f}% | "
                f"{r['profit_factor_bnb']:.2f} | {r['mfe_capture_pct']:.1f}% | {r['giveback_avg']:.2f}% | "
                f"{r['missed_avg']:.2f}% | {m_info} |"
            )
        lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def main():
    conn = connect()
    print("[1/3] Track A yükleniyor...")
    ev_a, meta_a = load_track_a(conn)
    print(f"  Track A hazır: {meta_a}")
    print("[2/3] Track B yükleniyor...")
    ev_b, meta_b = load_track_b(conn)
    print(f"  Track B hazır: {meta_b}")
    conn.close()
    print("[3/3] Track C yükleniyor (klines + /depth)...")
    ev_c, meta_c = load_track_c()
    print(f"  Track C hazır: n={meta_c['n_events']}, syms={meta_c['n_symbols']}")

    rows = []
    rows.extend(evaluate_cohort("Track_A_Real_Trades", ev_a, horizon=240))
    rows.extend(evaluate_cohort("Track_B_HFT_Orderbook", ev_b, horizon=120))
    rows.extend(evaluate_cohort("Track_C_Global_LeadLag", ev_c, horizon=120))
    write_outputs(rows, {"A": meta_a, "B": meta_b, "C": meta_c})
    print(f"Tamamlandı -> {OUT_MD} & {OUT_CSV}")


if __name__ == "__main__":
    main()
