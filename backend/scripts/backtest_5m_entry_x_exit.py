#!/usr/bin/env python
"""TUR 4 — 5 Dakikalık (5m) Yapısal Giriş × Dinamik Çıkış OOS & Walk-Forward Testi.

Evren: `auto_paper_trades` içinde en çok işlem görmüş ilk 40 TRY sembolü + BTCTRY (rejim),
son 90 günlük `historical_candles` (timeframe='5m') + eşleşen `futures_metrics` (OI).
Protokol: Kronolojik %60 Eğitim / %40 OOS Test, sıfır look-ahead, önce STOP kuralı,
gerçekçi Pasif Maker Limit alış (`low < P_bid`) ve satış (`high > P_ask`) dolumu.
"""

from __future__ import annotations

import bisect
import csv
import math
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_5m_entry_x_exit.md"
OUT_CSV = REPORTS_DIR / "backtest_5m_entry_x_exit.csv"

sys.path.insert(0, str(SCRIPTS))
import backtest_kademeli_cikis_onerileri as R1  # noqa: E402

HORIZON_5M = 72  # 72 × 5m = 6 saat

ENTRY_ARCHETYPES = [
    "E5M_TREND_PULLBACK",
    "E5M_BREAKOUT_RETEST",
    "E5M_VOL_SQUEEZE_BREAK",
    "E5M_PULLBACK_MAKER_LIMIT",
]

EXIT_POLICIES_5M = [
    "X0_FIXED_SLTP_5M",
    "X1_TRAIL_1.5xATR",
    "X2_ELASTIC_RATCHET",
    "X3_ELASTIC_OI",
    "X4_HYBRID_CUSUM_MAKER",
]


def load_5m_universe(conn) -> tuple[dict[str, list[dict]], dict[str, dict], list[int], list[float]]:
    """En aktif 40 TRY sembolü + BTCTRY 5m mumlarını ve OI serilerini yükler."""
    top_syms = [
        r[0]
        for r in conn.execute(
            """select symbol from auto_paper_trades
               where status='closed' and symbol like '%TRY'
               group by symbol order by count(*) desc limit 40"""
        ).fetchall()
    ]
    all_syms = sorted(set(top_syms) | {"BTCTRY"})
    max_ms = conn.execute(
        "select max(open_time) from historical_candles where timeframe='5m' and symbol='BTCTRY'"
    ).fetchone()[0]
    min_ms = int(max_ms) - 90 * 86400 * 1000

    print(f"  [5m] {len(all_syms)} sembol için 90 günlük 5m mumlar yükleniyor...", flush=True)
    bars_by_sym: dict[str, list[dict]] = defaultdict(list)
    cur = conn.cursor(name="candles_5m")
    cur.itersize = 30000
    cur.execute(
        """select symbol, open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
           from historical_candles
           where timeframe='5m' and symbol = ANY(%s) and open_time >= %s and open_time <= %s
           order by symbol, open_time""",
        (all_syms, min_ms, int(max_ms)),
    )
    for sym, ot, o, h, l, c, qv, tbq in cur:
        qv_f = float(qv or 0.0)
        tb_f = float(tbq or 0.0)
        bars_by_sym[sym].append(
            {
                "t": int(ot) // 1000,
                "o": float(o),
                "h": float(h),
                "l": float(l),
                "c": float(c),
                "qv": qv_f,
                "tb": tb_f,
                "tr": (tb_f / qv_f) if qv_f > 0 else 0.5,
            }
        )
    cur.close()

    # OI eşleşmesi
    fmap = dict(
        conn.execute("select try_symbol, perp_symbol from futures_symbol_map where perp_symbol is not null").fetchall()
    )
    perp_syms = sorted({fmap[s] for s in top_syms if s in fmap})
    oi_by_perp: dict[str, tuple[list[int], list[float]]] = {}
    if perp_syms:
        cur2 = conn.cursor(name="oi_5m")
        cur2.itersize = 20000
        cur2.execute(
            """select fut_symbol, ts, oi_value
               from futures_metrics
               where fut_symbol = ANY(%s) and ts >= %s and ts <= %s and oi_value is not null
               order by fut_symbol, ts""",
            (perp_syms, min_ms, int(max_ms)),
        )
        tmp_ts: dict[str, list[int]] = defaultdict(list)
        tmp_v: dict[str, list[float]] = defaultdict(list)
        for fs, ts, oiv in cur2:
            tmp_ts[fs].append(int(ts))
            tmp_v[fs].append(float(oiv))
        cur2.close()
        for fs in tmp_ts:
            oi_by_perp[fs] = (tmp_ts[fs], tmp_v[fs])

    # BTCTRY 24s getiri serisi (rejim etiketi için)
    btc_bars = bars_by_sym.get("BTCTRY", [])
    btc_ts = [b["t"] for b in btc_bars]
    btc_ret24 = [0.0] * len(btc_bars)
    for i in range(288, len(btc_bars)):
        c0 = btc_bars[i - 288]["c"]
        if c0 > 0:
            btc_ret24[i] = (btc_bars[i]["c"] - c0) / c0 * 100.0

    feats_by_sym: dict[str, dict] = {}
    for sym in top_syms:
        blist = bars_by_sym.get(sym, [])
        if len(blist) < 400:
            continue
        oi_ser = oi_by_perp.get(fmap.get(sym, ""))
        feats_by_sym[sym] = compute_5m_features(blist, oi_ser)

    return bars_by_sym, feats_by_sym, btc_ts, btc_ret24


def compute_5m_features(bars: list[dict], oi_ser: tuple[list[int], list[float]] | None) -> dict:
    """5m barlar üzerinde yalnızca geçmişe bakan (causal) teknik ve OI özellikleri."""
    n = len(bars)
    atr5m = [0.0] * n
    ema20 = [0.0] * n
    ema50 = [0.0] * n
    ema20_1h = [0.0] * n
    ema50_1h = [0.0] * n
    z_vwap = [0.0] * n
    vel = [0.0] * n
    acc = [0.0] * n
    wick_ratio = [0.0] * n
    lam_buy = [None] * n
    oi_exhaust = [False] * n
    med_qv24 = [0.0] * n
    atr_p35_48 = [0.0] * n

    trs: list[float] = []
    e20 = bars[0]["c"]
    e50 = bars[0]["c"]
    e5 = bars[0]["c"]
    prev_e5 = e5
    prev_v = 0.0

    # 1h EMA'lar (her 12 adet 5m bar tamamlandığında güncellenir)
    h_e20 = bars[0]["c"]
    h_e50 = bars[0]["c"]
    last_hr = bars[0]["t"] // 3600

    oi_ts, oi_vals = oi_ser if oi_ser else ([], [])

    for i, b in enumerate(bars):
        c = b["c"]
        if i > 0:
            pc = bars[i - 1]["c"]
            trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
            if len(trs) >= 14:
                atr5m[i] = (sum(trs[-14:]) / 14.0) / c * 100.0 if c > 0 else 0.0

        e20 = (2.0 / 21.0) * c + (1.0 - 2.0 / 21.0) * e20
        e50 = (2.0 / 51.0) * c + (1.0 - 2.0 / 51.0) * e50
        ema20[i] = e20
        ema50[i] = e50

        cur_hr = b["t"] // 3600
        if cur_hr != last_hr and i > 0:
            prev_c = bars[i - 1]["c"]
            h_e20 = (2.0 / 21.0) * prev_c + (1.0 - 2.0 / 21.0) * h_e20
            h_e50 = (2.0 / 51.0) * prev_c + (1.0 - 2.0 / 51.0) * h_e50
            last_hr = cur_hr
        ema20_1h[i] = h_e20
        ema50_1h[i] = h_e50

        prev_e5 = e5
        e5 = (2.0 / 6.0) * c + (1.0 - 2.0 / 6.0) * e5
        v_cur = ((e5 - prev_e5) / prev_e5 * 100.0) if prev_e5 > 0 else 0.0
        vel[i] = v_cur
        acc[i] = v_cur - prev_v
        prev_v = v_cur

        rng = b["h"] - b["l"]
        if rng > 0:
            wick_ratio[i] = (b["h"] - max(b["o"], c)) / rng

        if i >= 24:
            win = bars[i - 23 : i + 1]
            v_sum = sum(x["qv"] for x in win)
            if v_sum > 0:
                tps = [(x["h"] + x["l"] + x["c"]) / 3.0 for x in win]
                vw = sum(tp * x["qv"] for tp, x in zip(tps, win)) / v_sum
                var = sum(x["qv"] * (tp - vw) ** 2 for tp, x in zip(tps, win)) / v_sum
                sd = max(math.sqrt(max(0.0, var)), c * 0.001)
                z_vwap[i] = (c - vw) / sd
            med_qv24[i] = statistics.median(x["qv"] for x in win)

        if i >= 48:
            a_win = [x for x in atr5m[i - 47 : i + 1] if x > 0]
            if len(a_win) >= 20:
                atr_p35_48[i] = R1._percentile(a_win, 0.35)

        if i >= 3:
            c3 = bars[i - 3]["c"]
            dp = ((c - c3) / c3 * 100.0) if c3 > 0 else 0.0
            tb3 = sum(bars[j]["tb"] for j in range(i - 2, i + 1))
            if tb3 > 0:
                lam_buy[i] = dp / (tb3 / 10000.0)

        if oi_ts and i >= 3:
            t_ms = b["t"] * 1000
            idx_now = bisect.bisect_right(oi_ts, t_ms) - 1
            idx_prev = bisect.bisect_right(oi_ts, t_ms - 15 * 60 * 1000) - 1
            if idx_now >= 0 and idx_prev >= 0 and idx_now != idx_prev:
                if (t_ms - oi_ts[idx_now]) <= 25 * 60 * 1000:
                    oi0, oi1 = oi_vals[idx_prev], oi_vals[idx_now]
                    c3 = bars[i - 3]["c"]
                    dp3 = ((c - c3) / c3 * 100.0) if c3 > 0 else 0.0
                    if oi0 > 0 and dp3 >= 0.8 and (oi1 - oi0) / oi0 * 100.0 <= -0.8:
                        oi_exhaust[i] = True

    return {
        "atr5m": atr5m,
        "ema20": ema20,
        "ema50": ema50,
        "ema20_1h": ema20_1h,
        "ema50_1h": ema50_1h,
        "z_vwap": z_vwap,
        "vel": vel,
        "acc": acc,
        "wick_ratio": wick_ratio,
        "lam_buy": lam_buy,
        "oi_exhaust": oi_exhaust,
        "med_qv24": med_qv24,
        "atr_p35_48": atr_p35_48,
    }


def generate_5m_entries(
    bars_by_sym: dict[str, list[dict]],
    feats_by_sym: dict[str, dict],
    btc_ts: list[int],
    btc_ret24: list[float],
    archetype: str,
) -> list[dict]:
    """Seçilen 5m giriş arketipi için çakışmasız (min 24 bar ara) olayları üretir."""
    events = []
    for sym, feats in feats_by_sym.items():
        bars = bars_by_sym[sym]
        n = len(bars)
        i = 60
        while i < n - HORIZON_5M - 10:
            b = bars[i]
            atr = feats["atr5m"][i]
            if atr <= 0:
                i += 1
                continue

            entry_idx = None
            entry_px = None
            is_maker = False

            if archetype in ("E5M_TREND_PULLBACK", "E5M_PULLBACK_MAKER_LIMIT"):
                up_trend = (feats["ema20_1h"][i] > feats["ema50_1h"][i]) and (b["c"] > feats["ema50"][i])
                if up_trend:
                    pk12 = max(bars[j]["h"] for j in range(i - 12, i + 1))
                    dd_pct = (pk12 - b["c"]) / pk12 * 100.0 if pk12 > 0 else 0.0
                    if dd_pct >= 0.8 * atr and feats["z_vwap"][i] <= 0.4:
                        if b["c"] > b["o"] and b["tr"] >= 0.52:
                            if archetype == "E5M_TREND_PULLBACK":
                                entry_idx = i
                                entry_px = b["c"]
                            else:
                                p_bid = b["c"] * (1.0 - (0.35 * atr) / 100.0)
                                for k in range(i + 1, min(n - HORIZON_5M - 1, i + 4)):
                                    if bars[k]["l"] < p_bid:
                                        entry_idx = k
                                        entry_px = p_bid
                                        is_maker = True
                                        break

            elif archetype == "E5M_BREAKOUT_RETEST":
                hi24 = max(bars[j]["h"] for j in range(i - 24, i))
                mqv = feats["med_qv24"][i]
                if mqv > 0 and b["c"] > hi24 and b["qv"] >= 1.5 * mqv:
                    # Kırılımda girme; 2-8 bar içinde retest + yeşil devam bekle
                    for k in range(i + 2, min(n - HORIZON_5M - 1, i + 9)):
                        pulled = min(bars[j]["l"] for j in range(i + 1, k + 1)) <= hi24 * 1.004
                        if (
                            pulled
                            and bars[k]["c"] >= hi24 * 0.997
                            and bars[k]["c"] > bars[k]["o"]
                            and bars[k]["c"] > bars[k - 1]["c"]
                        ):
                            entry_idx = k
                            entry_px = bars[k]["c"]
                            break

            elif archetype == "E5M_VOL_SQUEEZE_BREAK":
                p35 = feats["atr_p35_48"][i]
                if p35 > 0 and atr <= p35 and b["c"] > feats["ema50"][i]:
                    hi12 = max(bars[j]["h"] for j in range(i - 12, i))
                    if b["c"] > hi12 and b["tr"] >= 0.55 and feats["z_vwap"][i] <= 2.0:
                        entry_idx = i
                        entry_px = b["c"]

            if entry_idx is not None and entry_px is not None:
                bi = bisect.bisect_right(btc_ts, bars[entry_idx]["t"]) - 1
                btc_r = btc_ret24[bi] if bi >= 0 else 0.0
                events.append(
                    {
                        "symbol": sym,
                        "entry_ts": float(bars[entry_idx]["t"]),
                        "bars": bars,
                        "feats": feats,
                        "i0": entry_idx,
                        "entry_px": entry_px,
                        "is_maker_entry": is_maker,
                        "btc_up": btc_r >= 0.0,
                    }
                )
                i = entry_idx + 24  # Çakışmasız minimum 2 saat ara
            else:
                i += 1

    return events


def simulate_5m(ev: dict, pol: str, q50: float, q70: float, sym_lam: float) -> dict:
    bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
    is_mk_in = ev["is_maker_entry"]
    slip_buy = 0.0 if is_mk_in else 0.03
    slip_sell = 0.08
    entry = ev["entry_px"] * (1.0 + slip_buy / 100.0)
    end_idx = min(i0 + HORIZON_5M, len(bars) - 1)
    if end_idx <= i0 or entry <= 0:
        return {}

    mfe_pct = max((bars[k]["h"] - entry) / entry * 100.0 for k in range(i0 + 1, end_idx + 1))
    atr_init = max(0.35, feats["atr5m"][i0] or 0.8)
    sl_pct = min(3.5, 1.8 * atr_init) if pol == "X0_FIXED_SLTP_5M" else min(3.0, 1.5 * atr_init)
    tp_pct = min(8.0, 3.0 * atr_init)

    peak = entry
    peak_bar = i0
    stop_price = entry * (1.0 - sl_pct / 100.0)
    trail_active = False
    cusum = 0.0
    maker_pending = False
    maker_ask = 0.0
    maker_ttl = 0
    maker_attempts = 0
    maker_fills = 0

    exit_px = bars[end_idx]["c"]
    exit_type = "taker"
    closed = False

    for k in range(i0 + 1, end_idx + 1):
        b = bars[k]
        atr = max(0.35, feats["atr5m"][k] or atr_init)

        if maker_pending:
            if b["l"] <= stop_price:
                exit_px = stop_price
                exit_type = "taker"
                closed = True
                break
            if b["h"] > maker_ask:
                exit_px = maker_ask
                exit_type = "maker"
                maker_fills += 1
                closed = True
                break
            maker_ttl -= 1
            if maker_ttl <= 0:
                exit_px = b["c"]
                exit_type = "taker"
                closed = True
                break

        if b["h"] > peak:
            peak = b["h"]
            peak_bar = k
        cur_mfe = (peak - entry) / entry * 100.0
        close_pnl = (b["c"] - entry) / entry * 100.0
        stall = k - peak_bar

        if pol == "X0_FIXED_SLTP_5M":
            if b["l"] <= stop_price:
                exit_px = stop_price
                exit_type = "taker"
                closed = True
                break
            tp_px = entry * (1.0 + tp_pct / 100.0)
            if b["h"] >= tp_px:
                exit_px = tp_px
                exit_type = "maker"
                maker_attempts += 1
                maker_fills += 1
                closed = True
                break
            continue

        if b["l"] <= stop_price:
            exit_px = stop_price
            exit_type = "taker"
            closed = True
            break

        if pol == "X1_TRAIL_1.5xATR":
            if cur_mfe >= 1.0 * atr:
                trail_active = True
            if trail_active:
                stop_price = max(stop_price, peak * (1.0 - 1.5 * atr / 100.0))
                if b["c"] <= stop_price:
                    exit_px = b["c"]
                    exit_type = "taker"
                    closed = True
                    break
            continue

        # X2, X3, X4 ortak elastik ratchet zemin
        if cur_mfe >= max(1.2, 1.2 * atr):
            stop_price = max(stop_price, entry * 1.0040)
        if cur_mfe >= q50:
            u_norm = cur_mfe / max(1.0, q50)
            gap_pct = max(0.60 * atr, (1.50 * atr) / (1.0 + 0.30 * u_norm))
            stop_price = max(stop_price, peak * (1.0 - gap_pct / 100.0))

        if pol == "X2_ELASTIC_RATCHET":
            if b["c"] <= stop_price:
                exit_px = b["c"]
                exit_type = "taker"
                closed = True
                break
            continue

        if pol == "X3_ELASTIC_OI":
            if close_pnl >= 1.2 and feats["oi_exhaust"][k]:
                exit_px = b["c"]
                exit_type = "taker"
                closed = True
                break
            if b["c"] <= stop_price:
                exit_px = b["c"]
                exit_type = "taker"
                closed = True
                break
            continue

        # X4_HYBRID_CUSUM_MAKER
        kin_decel = (feats["vel"][k] > -0.05 and feats["acc"][k] < -0.04) or (stall >= 2)
        wick_rej = feats["wick_ratio"][k] >= 0.50
        lv = feats["lam_buy"][k]
        abs_weak = lv is not None and sym_lam > 0 and lv < 0.45 * sym_lam
        oi_ex = feats["oi_exhaust"][k]

        z_sum = (
            (0.7 if kin_decel else 0.0)
            + (0.8 if abs_weak else 0.0)
            + (0.6 if wick_rej else 0.0)
            + (1.1 if oi_ex else 0.0)
        )
        tier_w = 1.6 if close_pnl >= q70 else (1.15 if close_pnl >= max(1.2, 0.85 * q50) else 0.0)
        cusum = max(0.0, 0.72 * cusum + tier_w * z_sum)

        if not maker_pending and close_pnl >= max(1.2, 0.85 * q50) and cusum >= 2.0:
            maker_pending = True
            maker_ask = b["c"] * 1.0005
            maker_ttl = 2
            maker_attempts += 1
        elif b["c"] <= stop_price:
            exit_px = b["c"]
            exit_type = "taker"
            closed = True
            break

    if not closed:
        exit_px = bars[end_idx]["c"]
        exit_type = "taker"

    sell_final = exit_px if exit_type == "maker" else exit_px * (1.0 - slip_sell / 100.0)
    gross = (sell_final / entry - 1.0) * 100.0

    # Gerçekçi komisyon (Bronz tarife):
    # BNB'li: Maker %0.075, Taker %0.150
    # Standart (BNB'siz): Maker %0.100, Taker %0.200
    c_in_bnb = 0.075 if is_mk_in else 0.150
    c_out_bnb = 0.075 if exit_type == "maker" else 0.150
    c_in_std = 0.100 if is_mk_in else 0.200
    c_out_std = 0.100 if exit_type == "maker" else 0.200

    return {
        "symbol": ev["symbol"],
        "btc_up": ev["btc_up"],
        "gross": gross,
        "net_bnb": gross - (c_in_bnb + c_out_bnb),
        "net_std": gross - (c_in_std + c_out_std),
        "mfe": mfe_pct,
        "maker_attempts": maker_attempts,
        "maker_fills": maker_fills,
    }


def _train_5m_stats(tr_ev: list[dict]) -> tuple[dict, dict, dict, float, float]:
    mfes: dict[str, list[float]] = defaultdict(list)
    lams: dict[str, list[float]] = defaultdict(list)
    all_m: list[float] = []
    for ev in tr_ev:
        bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
        ep = ev["entry_px"]
        end_i = min(i0 + HORIZON_5M, len(bars) - 1)
        mfe = max((bars[k]["h"] - ep) / ep * 100.0 for k in range(i0 + 1, end_i + 1))
        mfes[ev["symbol"]].append(mfe)
        all_m.append(mfe)
        lv = [
            feats["lam_buy"][k]
            for k in range(max(0, i0 - 48), i0 + 1)
            if feats["lam_buy"][k] is not None and feats["lam_buy"][k] > 0
        ]
        if lv:
            lams[ev["symbol"]].extend(lv)
    gq50 = max(1.5, R1._percentile(all_m, 0.50))
    gq70 = max(2.8, R1._percentile(all_m, 0.70))
    sq50 = {s: max(1.5, R1._percentile(v, 0.50)) if len(v) >= 8 else gq50 for s, v in mfes.items()}
    sq70 = {s: max(2.8, R1._percentile(v, 0.70)) if len(v) >= 8 else gq70 for s, v in mfes.items()}
    slam = {s: statistics.median(v) if len(v) >= 12 else 0.0 for s, v in lams.items()}
    return sq50, sq70, slam, gq50, gq70


def _agg(section: str, arch: str, pol: str, outs: list[dict]) -> dict:
    n = len(outs)
    nb = [x["net_bnb"] for x in outs]
    ns = [x["net_std"] for x in outs]
    ci_lo, ci_hi = R1._boot_ci(nb)
    wins = sum(1 for x in nb if x > 0)
    sw = sum(x for x in nb if x > 0)
    sl = abs(sum(x for x in nb if x < 0))
    pf = (sw / sl) if sl > 0 else float("inf")
    ma = sum(x["maker_attempts"] for x in outs)
    mf = sum(x["maker_fills"] for x in outs)
    return {
        "section": section,
        "entry": arch,
        "exit": pol,
        "n": n,
        "gross_avg": statistics.fmean(x["gross"] for x in outs),
        "net_std": statistics.fmean(ns),
        "net_bnb": statistics.fmean(nb),
        "ci_lo": ci_lo,
        "ci_hi": ci_hi,
        "median_bnb": statistics.median(nb),
        "win_rate": wins / n * 100.0,
        "pf": pf,
        "p05_bnb": R1._percentile(nb, 0.05),
        "maker_att": ma,
        "maker_fil": mf,
        "maker_rate": (mf / ma * 100.0) if ma > 0 else 0.0,
    }


def main():
    conn = R1.connect()
    print("[1/2] 5m veri evreni yükleniyor...", flush=True)
    bars_by_sym, feats_by_sym, btc_ts, btc_ret24 = load_5m_universe(conn)
    conn.close()
    print(f"  Yüklendi: {len(feats_by_sym)} sembol hazır.", flush=True)

    print("[2/2] 5m Giriş × Çıkış OOS testleri koşuluyor...", flush=True)
    main_rows = []
    extra_rows = []
    candidates = []

    ev_cache: dict[str, list[dict]] = {}
    for arch in ENTRY_ARCHETYPES:
        evs = sorted(
            generate_5m_entries(bars_by_sym, feats_by_sym, btc_ts, btc_ret24, arch), key=lambda e: e["entry_ts"]
        )
        ev_cache[arch] = evs
        if len(evs) < 40:
            continue
        sp = int(len(evs) * 0.60)
        tr_ev, te_ev = evs[:sp], evs[sp:]
        sq50, sq70, slam, gq50, gq70 = _train_5m_stats(tr_ev)
        for pol in EXIT_POLICIES_5M:
            outs = [
                simulate_5m(
                    e, pol, sq50.get(e["symbol"], gq50), sq70.get(e["symbol"], gq70), slam.get(e["symbol"], 0.0)
                )
                for e in te_ev
            ]
            outs = [x for x in outs if x]
            if outs:
                r = _agg("OOS_5M", arch, pol, outs)
                main_rows.append(r)
                if r["n"] >= 30:
                    candidates.append((r["net_bnb"], arch, pol, outs, evs))

    # En iyi 3 aday için Walk-Forward + Top-2 Hariç + BTC Rejim kırılımı
    candidates.sort(key=lambda x: x[0], reverse=True)
    for rank, (_, arch, pol, oos_outs, all_evs) in enumerate(candidates[:3], start=1):
        sym_sum = defaultdict(float)
        for o in oos_outs:
            sym_sum[o["symbol"]] += o["net_bnb"]
        top2 = {s for s, _ in sorted(sym_sum.items(), key=lambda x: x[1], reverse=True)[:2]}
        nt2 = [o for o in oos_outs if o["symbol"] not in top2]
        if nt2:
            extra_rows.append(_agg(f"Top{rank}_NoTop2", arch, pol, nt2))
        b_up = [o for o in oos_outs if o["btc_up"]]
        b_dn = [o for o in oos_outs if not o["btc_up"]]
        if b_up:
            extra_rows.append(_agg(f"Top{rank}_BTC_UP", arch, pol, b_up))
        if b_dn:
            extra_rows.append(_agg(f"Top{rank}_BTC_DOWN", arch, pol, b_dn))

        n_all = len(all_evs)
        bounds = [(0, n_all // 3), (n_all // 3, (2 * n_all) // 3), ((2 * n_all) // 3, n_all)]
        for fi, (a, b) in enumerate(bounds, start=1):
            f_ev = all_evs[a:b]
            cal_ev = all_evs[:a] if a > 0 else f_ev[: max(20, len(f_ev) // 2)]
            f_sq50, f_sq70, f_slam, f_gq50, f_gq70 = _train_5m_stats(cal_ev)
            f_outs = [
                simulate_5m(
                    e,
                    pol,
                    f_sq50.get(e["symbol"], f_gq50),
                    f_sq70.get(e["symbol"], f_gq70),
                    f_slam.get(e["symbol"], 0.0),
                )
                for e in f_ev
            ]
            f_outs = [x for x in f_outs if x]
            if f_outs:
                extra_rows.append(_agg(f"Top{rank}_WF_Fold{fi}", arch, pol, f_outs))

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    all_csv = main_rows + extra_rows
    if all_csv:
        with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(all_csv[0].keys()))
            w.writeheader()
            w.writerows(all_csv)

    lines = [
        "# Tur 4 — 5 Dakikalık (5m) Yapısal Giriş × Dinamik Çıkış OOS & Walk-Forward Testi",
        "",
        f"Tarih: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Evren: {len(feats_by_sym)} TRY sembolü (90 gün, 5m) | Ufuk: 6 saat (72 bar)",
        "",
        "## OOS Test Sonuçları (%60 Train / %40 OOS Test)",
        "",
        "| Giriş Arketipi | Çıkış Politikası | n | Brüt Ort | Net (BNB'siz) | Net (BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` | Maker Dolum |",
        "|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(main_rows, key=lambda x: x["net_bnb"], reverse=True):
        ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
        mi = f"{r['maker_rate']:.1f}% ({r['maker_fil']}/{r['maker_att']})" if r["maker_att"] > 0 else "-"
        lines.append(
            f"| `{r['entry']}` | `{r['exit']}` | {r['n']} | {r['gross_avg']:+.3f}% | {r['net_std']:+.3f}% | "
            f"**{r['net_bnb']:+.3f}%** | {ci} | {r['median_bnb']:+.3f}% | {r['win_rate']:.1f}% | "
            f"{r['pf']:.2f} | {r['p05_bnb']:+.2f}% | {mi} |"
        )
    lines.append("")
    if extra_rows:
        lines.append("## En İyi 3 Aday — Walk-Forward, Top-2 Hariç ve BTC Rejim Kontrolü")
        lines.append("")
        lines.append("| Kontrol | Giriş | Çıkış | n | Brüt Ort | Net (BNB) | %95 CI (BNB) | Kazanma | PF |")
        lines.append("|---|---|---|---:|---:|---:|---|---:|---:|")
        for r in extra_rows:
            ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
            lines.append(
                f"| `{r['section']}` | `{r['entry']}` | `{r['exit']}` | {r['n']} | {r['gross_avg']:+.3f}% | "
                f"**{r['net_bnb']:+.3f}%** | {ci} | {r['win_rate']:.1f}% | {r['pf']:.2f} |"
            )
        lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"Tur 4 Tamamlandı -> {OUT_MD} & {OUT_CSV}", flush=True)


if __name__ == "__main__":
    main()
