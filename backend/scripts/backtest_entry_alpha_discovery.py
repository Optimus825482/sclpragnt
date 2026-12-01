#!/usr/bin/env python
"""TUR 5 — Gerçek Giriş Alfası Keşfi: 5 Ortogonal Ekonomik Alfa × Dinamik Çıkış.

Test edilen 5 ortogonal alfa ailesi (15m / 1h nedensel barlar, sıfır look-ahead):
  1. A1_CS_RS_BREADTH     : Kesitsel göreli güç (Top-3 RS_z) + Piyasa genişliği (>=%55 artı & BTC>EMA20) [1h, 12h ufuk]
  2. A2_FUT_SQUEEZE_FUEL  : Vadeli OI artışı (>=+2.5%) + Kalabalık short/akıllı para + spot yeşil teyit [1h, 12h ufuk]
  3. A3_PANIC_MEAN_REV    : Panik satış aşırı satım (z_vwap_4h <= -2.2, ret_4h in [-15,-4]%) + dönüş teyidi [15m, 6h ufuk]
     + A3B_PANIC_MAKER_LIMIT (teyit mumu -%0.35 altına TTL=2 bar Pasif Maker Limit alış)
  4. A4_BTC_BETA_LAG      : BTC 1h kırılımı (>=+0.7%) + geride kalmış altcoin yeşil teyidi [15m, 4h ufuk]
  5. A5_MULTI_FACTOR_VOTE : Yukarıdaki 4 faktörden >=2 tanesinin aynı 1h barda birleşimi [1h, 12h ufuk]

Çıkış kıyaslaması: HOLD_HORIZON | X2_ELASTIC_RATCHET | X4_HYBRID_CUSUM_MAKER.
5 Şartlı Adaylık Kapısı: OOS n>=40, Net(BNB)>0, CI95_lo>0, 3-Fold WF>=2/3 pozitif, Top-2 hariç>0.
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
OUT_MD = REPORTS_DIR / "backtest_entry_alpha_discovery.md"
OUT_CSV = REPORTS_DIR / "backtest_entry_alpha_discovery.csv"

sys.path.insert(0, str(SCRIPTS))
import backtest_kademeli_cikis_onerileri as R1  # noqa: E402

EXIT_MODES = ["HOLD_HORIZON", "X2_ELASTIC_RATCHET", "X4_HYBRID_CUSUM_MAKER"]


def _aggregate_bars(bars_5m: list[dict], bucket_sec: int) -> list[dict]:
    """5m mumları yalnızca tamamlanmış kovalara (bucket_sec = 900 veya 3600) toplar."""
    out: list[dict] = []
    cur_b = None
    acc: list[dict] = []
    expected_cnt = bucket_sec // 300
    for b in bars_5m:
        bk = b["t"] // bucket_sec
        if cur_b is None:
            cur_b = bk
        if bk != cur_b:
            if len(acc) >= max(2, expected_cnt - 2):
                qv = sum(x["qv"] for x in acc)
                tb = sum(x["tb"] for x in acc)
                out.append(
                    {
                        "t": cur_b * bucket_sec,
                        "o": acc[0]["o"],
                        "h": max(x["h"] for x in acc),
                        "l": min(x["l"] for x in acc),
                        "c": acc[-1]["c"],
                        "qv": qv,
                        "tb": tb,
                        "tr": (tb / qv) if qv > 0 else 0.5,
                    }
                )
            cur_b = bk
            acc = [b]
        else:
            acc.append(b)
    return out


def _compute_tf_feats(bars: list[dict], bars_per_4h: int, bars_per_6h: int) -> dict:
    n = len(bars)
    atr = [0.0] * n
    ema20 = [0.0] * n
    z_vwap_4h = [0.0] * n
    ret_1h = [0.0] * n
    ret_4h = [0.0] * n
    ret_6h = [0.0] * n
    vol_6h = [1.0] * n
    vel = [0.0] * n
    acc = [0.0] * n
    wick_ratio = [0.0] * n
    lam_buy = [None] * n

    trs: list[float] = []
    e20 = bars[0]["c"] if n else 0.0
    e5 = e20
    prev_e5 = e5
    prev_v = 0.0
    b1h = max(1, bars_per_4h // 4)

    for i, b in enumerate(bars):
        c = b["c"]
        if i > 0:
            pc = bars[i - 1]["c"]
            trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
            if len(trs) >= 14:
                atr[i] = (sum(trs[-14:]) / 14.0) / c * 100.0 if c > 0 else 0.0
        e20 = (2.0 / 21.0) * c + (1.0 - 2.0 / 21.0) * e20
        ema20[i] = e20

        prev_e5 = e5
        e5 = (2.0 / 6.0) * c + (1.0 - 2.0 / 6.0) * e5
        v_cur = ((e5 - prev_e5) / prev_e5 * 100.0) if prev_e5 > 0 else 0.0
        vel[i] = v_cur
        acc[i] = v_cur - prev_v
        prev_v = v_cur

        rng = b["h"] - b["l"]
        if rng > 0:
            wick_ratio[i] = (b["h"] - max(b["o"], c)) / rng

        if i >= b1h and bars[i - b1h]["c"] > 0:
            ret_1h[i] = (c / bars[i - b1h]["c"] - 1.0) * 100.0
        if i >= bars_per_4h and bars[i - bars_per_4h]["c"] > 0:
            ret_4h[i] = (c / bars[i - bars_per_4h]["c"] - 1.0) * 100.0
            win = bars[i - bars_per_4h + 1 : i + 1]
            vs = sum(x["qv"] for x in win)
            if vs > 0:
                tps = [(x["h"] + x["l"] + x["c"]) / 3.0 for x in win]
                vw = sum(tp * x["qv"] for tp, x in zip(tps, win)) / vs
                var = sum(x["qv"] * (tp - vw) ** 2 for tp, x in zip(tps, win)) / vs
                sd = max(math.sqrt(max(0.0, var)), c * 0.0015)
                z_vwap_4h[i] = (c - vw) / sd
        if i >= bars_per_6h and bars[i - bars_per_6h]["c"] > 0:
            ret_6h[i] = (c / bars[i - bars_per_6h]["c"] - 1.0) * 100.0
            rets = [
                (bars[j]["c"] / bars[j - 1]["c"] - 1.0) * 100.0
                for j in range(i - bars_per_6h + 1, i + 1)
                if bars[j - 1]["c"] > 0
            ]
            if len(rets) >= 3:
                vol_6h[i] = max(0.3, statistics.pstdev(rets))
        if i >= 3:
            c3 = bars[i - 3]["c"]
            dp = ((c - c3) / c3 * 100.0) if c3 > 0 else 0.0
            tb3 = sum(bars[j]["tb"] for j in range(i - 2, i + 1))
            if tb3 > 0:
                lam_buy[i] = dp / (tb3 / 10000.0)

    return {
        "atr": atr,
        "ema20": ema20,
        "z_vwap_4h": z_vwap_4h,
        "ret_1h": ret_1h,
        "ret_4h": ret_4h,
        "ret_6h": ret_6h,
        "vol_6h": vol_6h,
        "vel": vel,
        "acc": acc,
        "wick_ratio": wick_ratio,
        "lam_buy": lam_buy,
    }


def load_universe(conn) -> dict:
    top_syms = [
        r[0]
        for r in conn.execute(
            """select symbol from auto_paper_trades
               where status='closed' and symbol like '%TRY'
               group by symbol order by count(*) desc limit 40"""
        ).fetchall()
    ]
    all_syms = sorted(set(top_syms) | {"BTCTRY"})
    max_ms = int(
        conn.execute(
            "select max(open_time) from historical_candles where timeframe='5m' and symbol='BTCTRY'"
        ).fetchone()[0]
    )
    min_ms = max_ms - 120 * 86400 * 1000

    print(f"  [Veri] {len(all_syms)} sembol için 120 günlük 5m mumlar yükleniyor...", flush=True)
    raw5: dict[str, list[dict]] = defaultdict(list)
    cur = conn.cursor(name="alpha_5m")
    cur.itersize = 35000
    cur.execute(
        """select symbol, open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
           from historical_candles
           where timeframe='5m' and symbol = ANY(%s) and open_time >= %s and open_time <= %s
           order by symbol, open_time""",
        (all_syms, min_ms, max_ms),
    )
    for sym, ot, o, h, l, c, qv, tbq in cur:
        qv_f = float(qv or 0.0)
        tb_f = float(tbq or 0.0)
        raw5[sym].append(
            {
                "t": int(ot) // 1000,
                "o": float(o),
                "h": float(h),
                "l": float(l),
                "c": float(c),
                "qv": qv_f,
                "tb": tb_f,
            }
        )
    cur.close()

    # Vadeli metrikler ve funding (2026-07-23 -> 2026-10-20 penceresi)
    fmap = dict(
        conn.execute("select try_symbol, perp_symbol from futures_symbol_map where perp_symbol is not null").fetchall()
    )
    perp_syms = sorted({fmap[s] for s in top_syms if s in fmap})
    fut_oi: dict[str, tuple[list[int], list[float], list[float], list[float]]] = {}
    fut_fund: dict[str, tuple[list[int], list[float]]] = {}
    if perp_syms:
        cur2 = conn.cursor(name="alpha_fut")
        cur2.itersize = 20000
        cur2.execute(
            """select fut_symbol, ts, oi_value, top_ls_pos, ls_acc
               from futures_metrics
               where fut_symbol = ANY(%s) and ts >= %s and ts <= %s and oi_value is not null
               order by fut_symbol, ts""",
            (perp_syms, min_ms, max_ms),
        )
        t_ts, t_oi, t_tlp, t_lsa = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
        for fs, ts, oiv, tlp, lsa in cur2:
            t_ts[fs].append(int(ts) // 1000)
            t_oi[fs].append(float(oiv))
            t_tlp[fs].append(float(tlp) if tlp is not None else 1.0)
            t_lsa[fs].append(float(lsa) if lsa is not None else 1.0)
        cur2.close()
        for fs in t_ts:
            fut_oi[fs] = (t_ts[fs], t_oi[fs], t_tlp[fs], t_lsa[fs])

        cur3 = conn.cursor(name="alpha_fund")
        cur3.itersize = 10000
        cur3.execute(
            """select fut_symbol, ts, rate
               from futures_funding
               where fut_symbol = ANY(%s) and ts >= %s and ts <= %s and rate is not null
               order by fut_symbol, ts""",
            (perp_syms, min_ms, max_ms),
        )
        f_ts, f_rt = defaultdict(list), defaultdict(list)
        for fs, ts, rt in cur3:
            f_ts[fs].append(int(ts) // 1000)
            f_rt[fs].append(float(rt))
        cur3.close()
        for fs in f_ts:
            fut_fund[fs] = (f_ts[fs], f_rt[fs])

    b15, f15, b1h, f1h = {}, {}, {}, {}
    for sym, blist in raw5.items():
        if len(blist) < 500:
            continue
        x15 = _aggregate_bars(blist, 900)
        x1h = _aggregate_bars(blist, 3600)
        if len(x15) >= 60:
            b15[sym] = x15
            f15[sym] = _compute_tf_feats(x15, bars_per_4h=16, bars_per_6h=24)
        if len(x1h) >= 30:
            b1h[sym] = x1h
            f1h[sym] = _compute_tf_feats(x1h, bars_per_4h=4, bars_per_6h=6)

    return {
        "syms": [s for s in top_syms if s in b1h and s in b15],
        "b15": b15,
        "f15": f15,
        "b1h": b1h,
        "f1h": f1h,
        "fmap": fmap,
        "fut_oi": fut_oi,
        "fut_fund": fut_fund,
    }


def _build_1h_panel(u: dict) -> tuple[list[int], dict[str, dict[int, int]]]:
    """1h zaman damgaları ve her sembolün (ts -> bar_idx) eşlemesi."""
    ts_set = set()
    idx_map: dict[str, dict[int, int]] = {}
    for s in u["syms"] + ["BTCTRY"]:
        if s not in u["b1h"]:
            continue
        mp = {b["t"]: i for i, b in enumerate(u["b1h"][s])}
        idx_map[s] = mp
        if s != "BTCTRY":
            ts_set.update(mp.keys())
    return sorted(ts_set), idx_map


def generate_alpha_events(u: dict) -> dict[str, tuple[list[dict], int]]:
    """Her alfa ailesi için (olaylar, ufuk_bar_sayısı) üretir."""
    syms = u["syms"]
    ts_all, idx_1h = _build_1h_panel(u)
    btc_1h_mp = idx_1h.get("BTCTRY", {})
    btc_15_mp = {b["t"]: i for i, b in enumerate(u["b15"].get("BTCTRY", []))}

    # Her 1h timestamp'te aktif sinyalleri çıkar (A1, A2, A5 için)
    a1_events, a2_events, a5_events = [], [], []
    last_pos_end: dict[tuple[str, str], int] = {}

    for t in ts_all:
        bi_btc = btc_1h_mp.get(t)
        if bi_btc is None or bi_btc < 25:
            continue
        btc_b = u["b1h"]["BTCTRY"][bi_btc]
        btc_f = u["f1h"]["BTCTRY"]
        btc_risk_on = btc_b["c"] > btc_f["ema20"][bi_btc]
        btc_ret6 = btc_f["ret_6h"][bi_btc]
        btc_lead_1h = btc_f["ret_1h"][bi_btc] >= 0.70 and btc_b["tr"] >= 0.53

        # Kesitsel tarama (A1 & A5)
        avail = []
        pos_6h = 0
        for s in syms:
            si = idx_1h[s].get(t)
            if si is None or si < 25 or si + 13 >= len(u["b1h"][s]):
                continue
            r6 = u["f1h"][s]["ret_6h"][si]
            v6 = u["f1h"][s]["vol_6h"][si]
            if r6 > 0:
                pos_6h += 1
            rs_z = (r6 - btc_ret6) / max(0.5, v6)
            avail.append((s, si, r6, rs_z))

        breadth = (pos_6h / len(avail)) if avail else 0.0
        rs_ranked = sorted([x for x in avail if x[2] < 15.0], key=lambda x: x[3], reverse=True)
        top3_set = {x[0] for x in rs_ranked[:3]}
        top5_set = {x[0] for x in rs_ranked[:5]}

        for s, si, r6, _ in avail:
            b = u["b1h"][s][si]
            f = u["f1h"][s]

            # A1: Kesitsel RS Top-3 + Breadth >= 55% + BTC risk-on
            f_a1 = breadth >= 0.55 and btc_risk_on and s in top3_set
            if f_a1 and t >= last_pos_end.get(("A1", s), 0):
                a1_events.append(
                    {
                        "symbol": s,
                        "entry_ts": float(t),
                        "bars": u["b1h"][s],
                        "feats": f,
                        "i0": si,
                        "entry_px": b["c"],
                        "is_maker_entry": False,
                    }
                )
                last_pos_end[("A1", s)] = t + 12 * 3600

            # A2: Vadeli OI artışı + kalabalık short / akıllı para
            f_a2 = False
            perp = u["fmap"].get(s)
            if perp and perp in u["fut_oi"]:
                oi_ts, oi_v, tlp_v, lsa_v = u["fut_oi"][perp]
                j1 = bisect.bisect_right(oi_ts, t) - 1
                j0 = bisect.bisect_right(oi_ts, t - 4 * 3600) - 1
                if j1 >= 0 and j0 >= 0 and j1 != j0 and (t - oi_ts[j1]) <= 1800 and oi_v[j0] > 0:
                    doi_4h = (oi_v[j1] / oi_v[j0] - 1.0) * 100.0
                    smart_ok = tlp_v[j1] > lsa_v[j1] * 1.05
                    fund_ok = False
                    if perp in u["fut_fund"]:
                        ft, fv = u["fut_fund"][perp]
                        kf = bisect.bisect_right(ft, t) - 1
                        if kf >= 0 and (t - ft[kf]) <= 8 * 3600 and fv[kf] <= 0.0:
                            fund_ok = True
                    r4 = f["ret_4h"][si]
                    if (
                        (-3.0 <= r4 <= 4.0)
                        and doi_4h >= 2.5
                        and (fund_ok or smart_ok)
                        and b["c"] > b["o"]
                        and b["tr"] >= 0.52
                    ):
                        f_a2 = True

            if f_a2 and t >= last_pos_end.get(("A2", s), 0):
                a2_events.append(
                    {
                        "symbol": s,
                        "entry_ts": float(t),
                        "bars": u["b1h"][s],
                        "feats": f,
                        "i0": si,
                        "entry_px": b["c"],
                        "is_maker_entry": False,
                    }
                )
                last_pos_end[("A2", s)] = t + 12 * 3600

            # A5: Çoklu-Faktör Oyu (>=2/4 faktör)
            f_top5 = breadth >= 0.55 and btc_risk_on and s in top5_set
            f_mr_1h = f["z_vwap_4h"][si] <= -1.5 and b["c"] > b["o"]
            votes = int(f_top5) + int(f_a2) + int(f_mr_1h) + int(btc_lead_1h and b["c"] > b["o"])
            if votes >= 2 and t >= last_pos_end.get(("A5", s), 0):
                a5_events.append(
                    {
                        "symbol": s,
                        "entry_ts": float(t),
                        "bars": u["b1h"][s],
                        "feats": f,
                        "i0": si,
                        "entry_px": b["c"],
                        "is_maker_entry": False,
                    }
                )
                last_pos_end[("A5", s)] = t + 12 * 3600

    # 15m Alfalar: A3_PANIC_MEAN_REV, A3B_PANIC_MAKER_LIMIT, A4_BTC_BETA_LAG
    a3_events, a3b_events, a4_events = [], [], []
    for s in syms:
        bars = u["b15"][s]
        f = u["f15"][s]
        n = len(bars)
        i3, i3b, i4 = 30, 30, 30
        while i3 < n - 26:
            b = bars[i3]
            bi_b = btc_15_mp.get(b["t"])
            btc_ok = True
            if bi_b is not None and bi_b >= 1 and u["b15"]["BTCTRY"][bi_b - 1]["c"] > 0:
                btc_r15 = (u["b15"]["BTCTRY"][bi_b]["c"] / u["b15"]["BTCTRY"][bi_b - 1]["c"] - 1.0) * 100.0
                btc_ok = btc_r15 > -0.40
            rng = max(b["h"] - b["l"], 1e-9)
            low_wick = (min(b["o"], b["c"]) - b["l"]) / rng
            if (
                f["z_vwap_4h"][i3] <= -2.2
                and -15.0 <= f["ret_4h"][i3] <= -4.0
                and b["c"] > b["o"]
                and (low_wick >= 0.25 or b["tr"] >= 0.54)
                and btc_ok
            ):
                a3_events.append(
                    {
                        "symbol": s,
                        "entry_ts": float(b["t"]),
                        "bars": bars,
                        "feats": f,
                        "i0": i3,
                        "entry_px": b["c"],
                        "is_maker_entry": False,
                    }
                )
                i3 += 24
            else:
                i3 += 1

        while i3b < n - 28:
            b = bars[i3b]
            rng = max(b["h"] - b["l"], 1e-9)
            low_wick = (min(b["o"], b["c"]) - b["l"]) / rng
            if (
                f["z_vwap_4h"][i3b] <= -2.2
                and -15.0 <= f["ret_4h"][i3b] <= -4.0
                and b["c"] > b["o"]
                and (low_wick >= 0.25 or b["tr"] >= 0.54)
            ):
                p_bid = b["c"] * (1.0 - 0.0035)
                filled = False
                for k in range(i3b + 1, min(n - 25, i3b + 3)):
                    if bars[k]["l"] < p_bid:
                        a3b_events.append(
                            {
                                "symbol": s,
                                "entry_ts": float(bars[k]["t"]),
                                "bars": bars,
                                "feats": f,
                                "i0": k,
                                "entry_px": p_bid,
                                "is_maker_entry": True,
                            }
                        )
                        i3b = k + 24
                        filled = True
                        break
                if not filled:
                    i3b += 1
            else:
                i3b += 1

        while i4 < n - 18:
            b = bars[i4]
            bi_b = btc_15_mp.get(b["t"])
            if bi_b is not None and bi_b >= 4:
                btc_f = u["f15"]["BTCTRY"]
                btc_r1h = btc_f["ret_1h"][bi_b]
                btc_tr_1h = sum(u["b15"]["BTCTRY"][j]["tb"] for j in range(bi_b - 3, bi_b + 1)) / max(
                    1e-9, sum(u["b15"]["BTCTRY"][j]["qv"] for j in range(bi_b - 3, bi_b + 1))
                )
                alt_r1h = f["ret_1h"][i4]
                if (
                    btc_r1h >= 0.70
                    and btc_tr_1h >= 0.53
                    and -0.50 <= alt_r1h <= 0.35 * btc_r1h
                    and b["c"] > b["o"]
                    and b["tr"] >= 0.52
                ):
                    a4_events.append(
                        {
                            "symbol": s,
                            "entry_ts": float(b["t"]),
                            "bars": bars,
                            "feats": f,
                            "i0": i4,
                            "entry_px": b["c"],
                            "is_maker_entry": False,
                        }
                    )
                    i4 += 16
                    continue
            i4 += 1

    return {
        "A1_CS_RS_BREADTH": (a1_events, 12),
        "A2_FUT_SQUEEZE_FUEL": (a2_events, 12),
        "A3_PANIC_MEAN_REV": (a3_events, 24),
        "A3B_PANIC_MAKER_LIMIT": (a3b_events, 24),
        "A4_BTC_BETA_LAG": (a4_events, 16),
        "A5_MULTI_FACTOR_VOTE": (a5_events, 12),
    }


def simulate_alpha(ev: dict, horizon: int, mode: str, q50: float, q70: float, sym_lam: float) -> dict:
    bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
    is_mk_in = ev["is_maker_entry"]
    slip_buy = 0.0 if is_mk_in else 0.03
    slip_sell = 0.08
    entry = ev["entry_px"] * (1.0 + slip_buy / 100.0)
    end_idx = min(i0 + horizon, len(bars) - 1)
    if end_idx <= i0 or entry <= 0:
        return {}

    atr_init = max(0.50, feats["atr"][i0] or 1.0)
    stop_price = entry * (1.0 - min(4.0, 1.8 * atr_init) / 100.0)
    peak = entry
    peak_bar = i0
    cusum = 0.0
    maker_pending = False
    maker_ask = 0.0
    maker_ttl = 0
    maker_attempts = 0
    maker_fills = 0
    exit_px = bars[end_idx]["c"]
    exit_type = "taker"
    closed = False

    if mode != "HOLD_HORIZON":
        for k in range(i0 + 1, end_idx + 1):
            b = bars[k]
            atr = max(0.50, feats["atr"][k] or atr_init)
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

            if b["l"] <= stop_price:
                exit_px = stop_price
                exit_type = "taker"
                closed = True
                break
            if cur_mfe >= max(1.5, 1.2 * atr):
                stop_price = max(stop_price, entry * 1.0040)
            if cur_mfe >= q50:
                u_norm = cur_mfe / max(1.0, q50)
                gap_pct = max(0.65 * atr, (1.50 * atr) / (1.0 + 0.30 * u_norm))
                stop_price = max(stop_price, peak * (1.0 - gap_pct / 100.0))

            if mode == "X2_ELASTIC_RATCHET":
                if b["c"] <= stop_price:
                    exit_px = b["c"]
                    exit_type = "taker"
                    closed = True
                    break
            else:
                kin_decel = (feats["vel"][k] > -0.05 and feats["acc"][k] < -0.05) or (stall >= 2)
                wick_rej = feats["wick_ratio"][k] >= 0.50
                lv = feats["lam_buy"][k]
                abs_weak = lv is not None and sym_lam > 0 and lv < 0.45 * sym_lam
                z_sum = (0.75 if kin_decel else 0.0) + (0.85 if abs_weak else 0.0) + (0.65 if wick_rej else 0.0)
                tier_w = 1.6 if close_pnl >= q70 else (1.15 if close_pnl >= max(1.5, 0.85 * q50) else 0.0)
                cusum = max(0.0, 0.72 * cusum + tier_w * z_sum)
                if not maker_pending and close_pnl >= max(1.5, 0.85 * q50) and cusum >= 2.0:
                    maker_pending = True
                    maker_ask = b["c"] * 1.0005
                    maker_ttl = 2
                    maker_attempts += 1
                elif b["c"] <= stop_price:
                    exit_px = b["c"]
                    exit_type = "taker"
                    closed = True
                    break

    sell_final = exit_px if exit_type == "maker" else exit_px * (1.0 - slip_sell / 100.0)
    gross = (sell_final / entry - 1.0) * 100.0
    c_in_bnb = 0.075 if is_mk_in else 0.150
    c_out_bnb = 0.075 if exit_type == "maker" else 0.150
    c_in_std = 0.100 if is_mk_in else 0.200
    c_out_std = 0.100 if exit_type == "maker" else 0.200
    return {
        "symbol": ev["symbol"],
        "gross": gross,
        "net_bnb": gross - (c_in_bnb + c_out_bnb),
        "net_std": gross - (c_in_std + c_out_std),
        "maker_attempts": maker_attempts,
        "maker_fills": maker_fills,
    }


def _train_stats_alpha(tr_ev: list[dict], horizon: int) -> tuple[dict, dict, dict, float, float]:
    mfes, lams = defaultdict(list), defaultdict(list)
    all_m = []
    for ev in tr_ev:
        bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
        ep = ev["entry_px"]
        end_i = min(i0 + horizon, len(bars) - 1)
        mfe = max((bars[k]["h"] - ep) / ep * 100.0 for k in range(i0 + 1, end_i + 1))
        mfes[ev["symbol"]].append(mfe)
        all_m.append(mfe)
        lv = [
            feats["lam_buy"][k]
            for k in range(max(0, i0 - 24), i0 + 1)
            if feats["lam_buy"][k] is not None and feats["lam_buy"][k] > 0
        ]
        if lv:
            lams[ev["symbol"]].extend(lv)
    gq50 = max(1.8, R1._percentile(all_m, 0.50))
    gq70 = max(3.2, R1._percentile(all_m, 0.70))
    sq50 = {s: max(1.8, R1._percentile(v, 0.50)) if len(v) >= 6 else gq50 for s, v in mfes.items()}
    sq70 = {s: max(3.2, R1._percentile(v, 0.70)) if len(v) >= 6 else gq70 for s, v in mfes.items()}
    slam = {s: statistics.median(v) if len(v) >= 10 else 0.0 for s, v in lams.items()}
    return sq50, sq70, slam, gq50, gq70


def _agg_alpha(alpha: str, mode: str, outs: list[dict]) -> dict:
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
        "alpha": alpha,
        "exit": mode,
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
    u = load_universe(conn)
    conn.close()
    print(f"  [Veri] Hazır sembol: {len(u['syms'])}", flush=True)

    alpha_map = generate_alpha_events(u)
    main_rows = []
    robust_rows = []
    pool = []

    for aname, (evs, horizon) in alpha_map.items():
        evs = sorted(evs, key=lambda e: e["entry_ts"])
        print(f"  [Alfa] {aname}: toplam {len(evs)} olay (ufuk={horizon} bar)", flush=True)
        if len(evs) < 30:
            continue
        sp = int(len(evs) * 0.60)
        tr_ev, te_ev = evs[:sp], evs[sp:]
        sq50, sq70, slam, gq50, gq70 = _train_stats_alpha(tr_ev, horizon)
        for mode in EXIT_MODES:
            outs = [
                simulate_alpha(
                    e,
                    horizon,
                    mode,
                    sq50.get(e["symbol"], gq50),
                    sq70.get(e["symbol"], gq70),
                    slam.get(e["symbol"], 0.0),
                )
                for e in te_ev
            ]
            outs = [x for x in outs if x]
            if outs:
                r = _agg_alpha(aname, mode, outs)
                main_rows.append(r)
                pool.append((r["net_bnb"], aname, mode, horizon, evs, outs, r))

    # En iyi 4 + tüm net_bnb > 0 adaylar için Walk-Forward ve Top-2 Hariç kontrolü
    pool.sort(key=lambda x: x[0], reverse=True)
    checked = set()
    targets = [x for x in pool if x[0] > 0 or x in pool[:4]]
    for _, aname, mode, horizon, all_evs, oos_outs, base_r in targets:
        key = (aname, mode)
        if key in checked:
            continue
        checked.add(key)
        sym_sum = defaultdict(float)
        for o in oos_outs:
            sym_sum[o["symbol"]] += o["net_bnb"]
        top2 = {s for s, _ in sorted(sym_sum.items(), key=lambda x: x[1], reverse=True)[:2]}
        nt2 = [o for o in oos_outs if o["symbol"] not in top2]
        nt2_bnb = statistics.fmean(x["net_bnb"] for x in nt2) if nt2 else float("nan")

        n_all = len(all_evs)
        bounds = [(0, n_all // 3), (n_all // 3, (2 * n_all) // 3), ((2 * n_all) // 3, n_all)]
        wf_nets = []
        for fi, (a, b) in enumerate(bounds, start=1):
            f_ev = all_evs[a:b]
            cal_ev = all_evs[:a] if a > 0 else f_ev[: max(15, len(f_ev) // 2)]
            f_sq50, f_sq70, f_slam, f_gq50, f_gq70 = _train_stats_alpha(cal_ev, horizon)
            f_outs = [
                simulate_alpha(
                    e,
                    horizon,
                    mode,
                    f_sq50.get(e["symbol"], f_gq50),
                    f_sq70.get(e["symbol"], f_gq70),
                    f_slam.get(e["symbol"], 0.0),
                )
                for e in f_ev
            ]
            f_outs = [x for x in f_outs if x]
            wf_nets.append(statistics.fmean(x["net_bnb"] for x in f_outs) if f_outs else float("nan"))

        pos_folds = sum(1 for x in wf_nets if not math.isnan(x) and x > 0)
        passed = (
            base_r["n"] >= 40
            and base_r["net_bnb"] > 0
            and not math.isnan(base_r["ci_lo"])
            and base_r["ci_lo"] > 0
            and pos_folds >= 2
            and not math.isnan(nt2_bnb)
            and nt2_bnb > 0
        )
        verdict = "PAPER-CANDIDATE" if passed else ("CONTINUE-TESTING" if base_r["net_bnb"] > 0 else "REJECT")
        robust_rows.append(
            {
                "alpha": aname,
                "exit": mode,
                "n_oos": base_r["n"],
                "net_bnb": base_r["net_bnb"],
                "ci_lo": base_r["ci_lo"],
                "ci_hi": base_r["ci_hi"],
                "no_top2_bnb": nt2_bnb,
                "wf1": wf_nets[0],
                "wf2": wf_nets[1],
                "wf3": wf_nets[2],
                "pos_folds": pos_folds,
                "verdict": verdict,
            }
        )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if main_rows:
        with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(main_rows[0].keys()))
            w.writeheader()
            w.writerows(main_rows)

    lines = [
        "# Tur 5 — 5 Ortogonal Giriş Alfası × Dinamik Çıkış OOS Keşif Sonuçları",
        "",
        f"Tarih: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Evren: {len(u['syms'])} TRY sembolü (120 gün, 15m/1h)",
        "",
        "## OOS Test Sonuçları (%60 Train / %40 OOS Test)",
        "",
        "| Giriş Alfası | Çıkış | n | Brüt Ort | Net (BNB'siz) | Net (BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` | Maker Dolum |",
        "|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(main_rows, key=lambda x: x["net_bnb"], reverse=True):
        ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
        mi = f"{r['maker_rate']:.1f}% ({r['maker_fil']}/{r['maker_att']})" if r["maker_att"] > 0 else "-"
        lines.append(
            f"| `{r['alpha']}` | `{r['exit']}` | {r['n']} | {r['gross_avg']:+.3f}% | {r['net_std']:+.3f}% | "
            f"**{r['net_bnb']:+.3f}%** | {ci} | {r['median_bnb']:+.3f}% | {r['win_rate']:.1f}% | "
            f"{r['pf']:.2f} | {r['p05_bnb']:+.2f}% | {mi} |"
        )
    lines.append("")
    if robust_rows:
        lines.append("## 5-Şart Adaylık Kapısı (Walk-Forward + Top-2 Hariç Kontrol)")
        lines.append("")
        lines.append(
            "| Alfa | Çıkış | n_OOS | Net (BNB) | %95 CI | Top-2 Hariç | WF Fold1 | WF Fold2 | WF Fold3 | Karar |"
        )
        lines.append("|---|---|---:|---:|---|---:|---:|---:|---:|---|")
        for r in robust_rows:
            ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
            lines.append(
                f"| `{r['alpha']}` | `{r['exit']}` | {r['n_oos']} | **{r['net_bnb']:+.3f}%** | {ci} | "
                f"{r['no_top2_bnb']:+.3f}% | {r['wf1']:+.3f}% | {r['wf2']:+.3f}% | {r['wf3']:+.3f}% | **{r['verdict']}** |"
            )
        lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"Tur 5 Tamamlandı -> {OUT_MD} & {OUT_CSV}", flush=True)


if __name__ == "__main__":
    main()
