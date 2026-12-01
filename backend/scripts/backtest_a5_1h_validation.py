#!/usr/bin/env python
"""TUR 6 — A5_MULTI_FACTOR_VOTE (1h) Geniş Ölçekli Çıkış & PAPER-CANDIDATE Doğrulaması.

Hem orijinal 40 sembol hem 80 aktif TRY sembolü evreninde `A5_MULTI_FACTOR_VOTE`
sinyali üzerinde 1h ölçeğine uygun (erken net_floor boğması olmayan) 6 çıkış varyantı,
3-Fold Walk-Forward, Top-2 Sembol Hariç ve 500 turlu Rastgele-Giriş Permütasyon Testi.
"""

from __future__ import annotations

import bisect
import csv
import math
import random
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_a5_1h_validation.md"
OUT_CSV = REPORTS_DIR / "backtest_a5_1h_validation.csv"

sys.path.insert(0, str(SCRIPTS))
import backtest_kademeli_cikis_onerileri as R1  # noqa: E402
import backtest_entry_alpha_discovery as AD  # noqa: E402

VARIANTS = [
    "H12_HOLD",
    "H24_HOLD",
    "W1_WIDE_TRAIL_2.5xATR",
    "W2_WIDE_ELASTIC_ATR",
    "W3_CATASTROPHE_STOP_ONLY",
    "W4_WIDE_ELASTIC_MAKER",
]


def load_universe_n(conn, top_n: int) -> dict:
    top_syms = [
        r[0]
        for r in conn.execute(
            """select symbol from auto_paper_trades
               where status='closed' and symbol like '%%TRY'
               group by symbol order by count(*) desc limit %s""",
            (top_n,),
        ).fetchall()
    ]
    all_syms = sorted(set(top_syms) | {"BTCTRY"})
    max_ms = int(
        conn.execute(
            "select max(open_time) from historical_candles where timeframe='5m' and symbol='BTCTRY'"
        ).fetchone()[0]
    )
    min_ms = max_ms - 120 * 86400 * 1000

    print(f"  [Veri-{top_n}] {len(all_syms)} sembol için 120 günlük 5m mumlar yükleniyor...", flush=True)
    raw5: dict[str, list[dict]] = defaultdict(list)
    cur = conn.cursor(name=f"a5_5m_{top_n}")
    cur.itersize = 40000
    cur.execute(
        """select symbol, open_time, open, high, low, close, quote_volume, taker_buy_quote_volume
           from historical_candles
           where timeframe='5m' and symbol = ANY(%s) and open_time >= %s and open_time <= %s
           order by symbol, open_time""",
        (all_syms, min_ms, max_ms),
    )
    for sym, ot, o, h, l, c, qv, tbq in cur:
        raw5[sym].append(
            {
                "t": int(ot) // 1000,
                "o": float(o),
                "h": float(h),
                "l": float(l),
                "c": float(c),
                "qv": float(qv or 0.0),
                "tb": float(tbq or 0.0),
            }
        )
    cur.close()

    fmap = dict(
        conn.execute("select try_symbol, perp_symbol from futures_symbol_map where perp_symbol is not null").fetchall()
    )
    perp_syms = sorted({fmap[s] for s in top_syms if s in fmap})
    fut_oi, fut_fund = {}, {}
    if perp_syms:
        cur2 = conn.cursor(name=f"a5_fut_{top_n}")
        cur2.itersize = 25000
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

        cur3 = conn.cursor(name=f"a5_fund_{top_n}")
        cur3.itersize = 15000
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

    b1h, f1h = {}, {}
    for sym, blist in raw5.items():
        if len(blist) < 500:
            continue
        x1h = AD._aggregate_bars(blist, 3600)
        if len(x1h) >= 55:
            b1h[sym] = x1h
            f1h[sym] = AD._compute_tf_feats(x1h, bars_per_4h=4, bars_per_6h=6)

    return {
        "syms": [s for s in top_syms if s in b1h],
        "b1h": b1h,
        "f1h": f1h,
        "fmap": fmap,
        "fut_oi": fut_oi,
        "fut_fund": fut_fund,
    }


def extract_a5_events(u: dict) -> list[dict]:
    syms = u["syms"]
    ts_set = set()
    idx_1h: dict[str, dict[int, int]] = {}
    for s in syms + ["BTCTRY"]:
        if s not in u["b1h"]:
            continue
        mp = {b["t"]: i for i, b in enumerate(u["b1h"][s])}
        idx_1h[s] = mp
        if s != "BTCTRY":
            ts_set.update(mp.keys())
    ts_all = sorted(ts_set)
    btc_mp = idx_1h.get("BTCTRY", {})

    events = []
    last_end: dict[str, int] = {}
    for t in ts_all:
        bi = btc_mp.get(t)
        if bi is None or bi < 25:
            continue
        btc_b = u["b1h"]["BTCTRY"][bi]
        btc_f = u["f1h"]["BTCTRY"]
        btc_risk_on = btc_b["c"] > btc_f["ema20"][bi]
        btc_ret6 = btc_f["ret_6h"][bi]
        btc_lead = btc_f["ret_1h"][bi] >= 0.70 and btc_b["tr"] >= 0.53

        avail = []
        pos_6h = 0
        for s in syms:
            si = idx_1h[s].get(t)
            if si is None or si < 25 or si + 25 >= len(u["b1h"][s]):
                continue
            r6 = u["f1h"][s]["ret_6h"][si]
            v6 = u["f1h"][s]["vol_6h"][si]
            if r6 > 0:
                pos_6h += 1
            avail.append((s, si, r6, (r6 - btc_ret6) / max(0.5, v6)))

        breadth = (pos_6h / len(avail)) if avail else 0.0
        top5 = {x[0] for x in sorted([x for x in avail if x[2] < 15.0], key=lambda x: x[3], reverse=True)[:5]}

        for s, si, _, _ in avail:
            b = u["b1h"][s][si]
            f = u["f1h"][s]
            f_top5 = breadth >= 0.55 and btc_risk_on and s in top5
            f_mr = f["z_vwap_4h"][si] <= -1.5 and b["c"] > b["o"]
            f_btc = btc_lead and b["c"] > b["o"]
            f_fut = False
            perp = u["fmap"].get(s)
            if perp and perp in u["fut_oi"]:
                oi_ts, oi_v, tlp_v, lsa_v = u["fut_oi"][perp]
                j1 = bisect.bisect_right(oi_ts, t) - 1
                j0 = bisect.bisect_right(oi_ts, t - 4 * 3600) - 1
                if j1 >= 0 and j0 >= 0 and j1 != j0 and (t - oi_ts[j1]) <= 1800 and oi_v[j0] > 0:
                    doi = (oi_v[j1] / oi_v[j0] - 1.0) * 100.0
                    smart = tlp_v[j1] > lsa_v[j1] * 1.05
                    fund = False
                    if perp in u["fut_fund"]:
                        ft, fv = u["fut_fund"][perp]
                        kf = bisect.bisect_right(ft, t) - 1
                        if kf >= 0 and (t - ft[kf]) <= 8 * 3600 and fv[kf] <= 0.0:
                            fund = True
                    if (
                        (-3.0 <= f["ret_4h"][si] <= 4.0)
                        and doi >= 2.5
                        and (fund or smart)
                        and b["c"] > b["o"]
                        and b["tr"] >= 0.52
                    ):
                        f_fut = True

            if (int(f_top5) + int(f_fut) + int(f_mr) + int(f_btc)) >= 2 and t >= last_end.get(s, 0):
                events.append(
                    {
                        "symbol": s,
                        "entry_ts": float(t),
                        "bars": u["b1h"][s],
                        "feats": f,
                        "i0": si,
                        "entry_px": b["c"],
                    }
                )
                last_end[s] = t + 12 * 3600
    return sorted(events, key=lambda e: e["entry_ts"])


def sim_variant(ev: dict, var: str, q50: float, q70: float) -> dict:
    bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
    slip_buy = 0.03
    slip_sell = 0.08
    entry = ev["entry_px"] * (1.0 + slip_buy / 100.0)
    horizon = 12 if var == "H12_HOLD" else 24
    end_idx = min(i0 + horizon, len(bars) - 1)
    if end_idx <= i0 or entry <= 0:
        return {}

    atr_init = max(0.60, feats["atr"][i0] or 1.2)
    stop_price = entry * (1.0 - min(8.0, 3.0 * atr_init) / 100.0)
    if var == "W3_CATASTROPHE_STOP_ONLY":
        stop_price = entry * (1.0 - 0.060)

    peak = entry
    peak_bar = i0
    trail_on = False
    cusum = 0.0
    maker_pending = False
    maker_ask = 0.0
    maker_ttl = 0
    maker_att = 0
    maker_fil = 0

    exit_px = bars[end_idx]["c"]
    exit_type = "taker"

    if var not in ("H12_HOLD", "H24_HOLD"):
        for k in range(i0 + 1, end_idx + 1):
            b = bars[k]
            atr = max(0.60, feats["atr"][k] or atr_init)

            if maker_pending:
                if b["l"] <= stop_price:
                    exit_px = stop_price
                    exit_type = "taker"
                    break
                if b["h"] > maker_ask:
                    exit_px = maker_ask
                    exit_type = "maker"
                    maker_fil += 1
                    break
                maker_ttl -= 1
                if maker_ttl <= 0:
                    exit_px = b["c"]
                    exit_type = "taker"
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
                break

            if var == "W3_CATASTROPHE_STOP_ONLY":
                continue

            if var == "W1_WIDE_TRAIL_2.5xATR":
                if cur_mfe >= 2.0 * atr:
                    trail_on = True
                if trail_on:
                    stop_price = max(stop_price, peak * (1.0 - 2.5 * atr / 100.0))
                    if b["c"] <= stop_price:
                        exit_px = b["c"]
                        exit_type = "taker"
                        break
            else:
                # W2 & W4: erken net_floor YOK; Q50 sonrası 2.5 -> 1.2 ATR daralan geniş elastik
                if cur_mfe >= q50:
                    u_norm = cur_mfe / max(1.5, q50)
                    mult = max(1.2, 2.5 / (1.0 + 0.35 * (u_norm - 1.0)))
                    stop_price = max(stop_price, peak * (1.0 - mult * atr / 100.0))

                if var == "W2_WIDE_ELASTIC_ATR":
                    if b["c"] <= stop_price:
                        exit_px = b["c"]
                        exit_type = "taker"
                        break
                elif var == "W4_WIDE_ELASTIC_MAKER":
                    kin_decel = (feats["vel"][k] > -0.05 and feats["acc"][k] < -0.06) or (stall >= 2)
                    wick_rej = feats["wick_ratio"][k] >= 0.50
                    z_sum = (0.8 if kin_decel else 0.0) + (0.8 if wick_rej else 0.0)
                    tier_w = 1.5 if close_pnl >= q70 else 0.0
                    cusum = max(0.0, 0.70 * cusum + tier_w * z_sum)
                    if not maker_pending and close_pnl >= q70 and cusum >= 1.8:
                        maker_pending = True
                        maker_ask = b["c"] * 1.0005
                        maker_ttl = 2
                        maker_att += 1
                    elif b["c"] <= stop_price:
                        exit_px = b["c"]
                        exit_type = "taker"
                        break

    sell_final = exit_px if exit_type == "maker" else exit_px * (1.0 - slip_sell / 100.0)
    gross = (sell_final / entry - 1.0) * 100.0
    c_bnb = 0.150 + (0.075 if exit_type == "maker" else 0.150)
    c_std = 0.200 + (0.100 if exit_type == "maker" else 0.200)
    return {
        "symbol": ev["symbol"],
        "gross": gross,
        "net_bnb": gross - c_bnb,
        "net_std": gross - c_std,
        "maker_att": maker_att,
        "maker_fil": maker_fil,
    }


def _train_q(tr_ev: list[dict], horizon: int) -> tuple[dict, dict, float, float]:
    mfes = defaultdict(list)
    all_m = []
    for ev in tr_ev:
        bars, i0, ep = ev["bars"], ev["i0"], ev["entry_px"]
        end_i = min(i0 + horizon, len(bars) - 1)
        mfe = max((bars[k]["h"] - ep) / ep * 100.0 for k in range(i0 + 1, end_i + 1))
        mfes[ev["symbol"]].append(mfe)
        all_m.append(mfe)
    gq50 = max(2.2, R1._percentile(all_m, 0.50))
    gq70 = max(4.0, R1._percentile(all_m, 0.70))
    sq50 = {s: max(2.2, R1._percentile(v, 0.50)) if len(v) >= 6 else gq50 for s, v in mfes.items()}
    sq70 = {s: max(4.0, R1._percentile(v, 0.70)) if len(v) >= 6 else gq70 for s, v in mfes.items()}
    return sq50, sq70, gq50, gq70


def run_universe_eval(u_name: str, u: dict, events: list[dict]) -> tuple[list[dict], list[dict]]:
    sp = int(len(events) * 0.60)
    tr_ev, te_ev = events[:sp], events[sp:]
    sq50_24, sq70_24, gq50_24, gq70_24 = _train_q(tr_ev, 24)

    # Rastgele giriş permütasyon referansı (aynı OOS zaman aralığından 500 tur rastgele n_oos giriş)
    t_min_oos = te_ev[0]["entry_ts"]
    t_max_oos = te_ev[-1]["entry_ts"]
    oos_pool = []
    for s in u["syms"]:
        bars = u["b1h"][s]
        for i in range(25, len(bars) - 25):
            if t_min_oos <= bars[i]["t"] <= t_max_oos:
                oos_pool.append((bars, i))

    rows = []
    checks = []
    for var in VARIANTS:
        outs = [
            sim_variant(e, var, sq50_24.get(e["symbol"], gq50_24), sq70_24.get(e["symbol"], gq70_24)) for e in te_ev
        ]
        outs = [x for x in outs if x]
        nb = [x["net_bnb"] for x in outs]
        ns = [x["net_std"] for x in outs]
        ci_lo, ci_hi = R1._boot_ci(nb)
        wins = sum(1 for x in nb if x > 0)
        sw = sum(x for x in nb if x > 0)
        sl = abs(sum(x for x in nb if x < 0))
        pf = (sw / sl) if sl > 0 else float("inf")
        ma = sum(x["maker_att"] for x in outs)
        mf = sum(x["maker_fil"] for x in outs)
        r = {
            "universe": u_name,
            "variant": var,
            "n": len(outs),
            "gross_avg": statistics.fmean(x["gross"] for x in outs),
            "net_std": statistics.fmean(ns),
            "net_bnb": statistics.fmean(nb),
            "ci_lo": ci_lo,
            "ci_hi": ci_hi,
            "median_bnb": statistics.median(nb),
            "win_rate": wins / len(outs) * 100.0,
            "pf": pf,
            "p05_bnb": R1._percentile(nb, 0.05),
            "maker_att": ma,
            "maker_fil": mf,
            "maker_rate": (mf / ma * 100.0) if ma > 0 else 0.0,
        }
        rows.append(r)

        # 5-Şart Kapısı + 3-Fold WF + Top-2 Hariç + Permütasyon (500 tur, 12h/24h ufuk)
        sym_sum = defaultdict(float)
        for o in outs:
            sym_sum[o["symbol"]] += o["net_bnb"]
        top2 = {s for s, _ in sorted(sym_sum.items(), key=lambda x: x[1], reverse=True)[:2]}
        nt2 = [o["net_bnb"] for o in outs if o["symbol"] not in top2]
        nt2_bnb = statistics.fmean(nt2) if nt2 else float("nan")

        n_all = len(events)
        bounds = [(0, n_all // 3), (n_all // 3, (2 * n_all) // 3), ((2 * n_all) // 3, n_all)]
        wf_nets = []
        for a, b in bounds:
            f_ev = events[a:b]
            cal_ev = events[:a] if a > 0 else f_ev[: max(15, len(f_ev) // 2)]
            f_sq50, f_sq70, f_gq50, f_gq70 = _train_q(cal_ev, 24)
            f_outs = [
                sim_variant(e, var, f_sq50.get(e["symbol"], f_gq50), f_sq70.get(e["symbol"], f_gq70)) for e in f_ev
            ]
            f_outs = [x for x in f_outs if x]
            wf_nets.append(statistics.fmean(x["net_bnb"] for x in f_outs) if f_outs else float("nan"))

        # Permütasyon p-değeri: OOS havuzundan rastgele len(outs) giriş çek (500 tur)
        h_perm = 12 if var == "H12_HOLD" else 24
        p_val = float("nan")
        if len(oos_pool) >= len(outs):
            rnd = random.Random(7)
            pool_rets = [
                ((b[idx + h_perm]["c"] * 0.9992) / (b[idx]["c"] * 1.0003) - 1.0) * 100.0 - 0.30 for b, idx in oos_pool
            ]
            beats = 0
            obs = r["net_bnb"]
            for _ in range(500):
                samp = sum(pool_rets[rnd.randrange(len(pool_rets))] for _ in range(len(outs))) / len(outs)
                if samp >= obs:
                    beats += 1
            p_val = beats / 500.0

        pos_folds = sum(1 for x in wf_nets if not math.isnan(x) and x > 0)
        passed = (
            r["n"] >= 40
            and r["net_bnb"] > 0
            and not math.isnan(ci_lo)
            and ci_lo > 0
            and pos_folds >= 2
            and not math.isnan(nt2_bnb)
            and nt2_bnb > 0
        )
        verdict = "PAPER-CANDIDATE" if passed else ("CONTINUE-TESTING" if r["net_bnb"] > 0 else "REJECT")
        checks.append(
            {
                "universe": u_name,
                "variant": var,
                "n_oos": r["n"],
                "net_bnb": r["net_bnb"],
                "ci_lo": ci_lo,
                "ci_hi": ci_hi,
                "no_top2": nt2_bnb,
                "wf1": wf_nets[0],
                "wf2": wf_nets[1],
                "wf3": wf_nets[2],
                "p_perm": p_val,
                "verdict": verdict,
            }
        )
    return rows, checks


def main():
    conn = R1.connect()
    u40 = load_universe_n(conn, 40)
    u80 = load_universe_n(conn, 80)
    conn.close()

    ev40 = extract_a5_events(u40)
    ev80 = extract_a5_events(u80)
    print(f"  [Olaylar] U40={len(ev40)} | U80={len(ev80)}", flush=True)

    r40, c40 = run_universe_eval("U40_TOP40", u40, ev40)
    r80, c80 = run_universe_eval("U80_TOP80", u80, ev80)
    all_rows = r40 + r80
    all_checks = c40 + c80

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    lines = [
        "# Tur 6 — `A5_MULTI_FACTOR_VOTE` (1h) Geniş Çıkış & PAPER-CANDIDATE Doğrulaması",
        "",
        f"Tarih: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Evrenler: U40 ({len(ev40)} olay) & U80 ({len(ev80)} olay)",
        "",
        "## OOS Test Sonuçları (%60 Train / %40 OOS Test)",
        "",
        "| Evren | Çıkış Varyantı | n | Brüt Ort | Net (BNB'siz) | Net (BNB) | %95 CI (BNB) | Kazanma | PF | `p05` | Maker Dolum |",
        "|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|",
    ]
    for r in sorted(all_rows, key=lambda x: (x["universe"], -x["net_bnb"])):
        ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
        mi = f"{r['maker_rate']:.1f}% ({r['maker_fil']}/{r['maker_att']})" if r["maker_att"] > 0 else "-"
        lines.append(
            f"| `{r['universe']}` | `{r['variant']}` | {r['n']} | {r['gross_avg']:+.3f}% | {r['net_std']:+.3f}% | "
            f"**{r['net_bnb']:+.3f}%** | {ci} | {r['win_rate']:.1f}% | {r['pf']:.2f} | {r['p05_bnb']:+.2f}% | {mi} |"
        )
    lines.append("")
    lines.append("## 5-Şart `PAPER-CANDIDATE` Kapısı + Permütasyon Testi (500 Tur)")
    lines.append("")
    lines.append("| Evren | Varyant | n_OOS | Net (BNB) | %95 CI | Top-2 Hariç | WF1 | WF2 | WF3 | `p_perm` | Karar |")
    lines.append("|---|---|---:|---:|---|---:|---:|---:|---:|---:|---|")
    for c in sorted(all_checks, key=lambda x: (x["universe"], -x["net_bnb"])):
        ci = f"[{c['ci_lo']:+.3f}, {c['ci_hi']:+.3f}]" if not math.isnan(c["ci_lo"]) else "-"
        lines.append(
            f"| `{c['universe']}` | `{c['variant']}` | {c['n_oos']} | **{c['net_bnb']:+.3f}%** | {ci} | "
            f"{c['no_top2']:+.3f}% | {c['wf1']:+.3f}% | {c['wf2']:+.3f}% | {c['wf3']:+.3f}% | "
            f"{c['p_perm']:.3f} | **{c['verdict']}** |"
        )
    lines.append("")
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"Tur 6 Tamamlandı -> {OUT_MD} & {OUT_CSV}", flush=True)


if __name__ == "__main__":
    main()
