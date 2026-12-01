#!/usr/bin/env python
"""TUR 2 ABLASYON (`continue-testing`) — Breakeven Tuzağı, exit_edge Kapısı ve Giriş×Çıkış.

Test edilen 4 hipotez (kronolojik %60 Eğitim / %40 OOS Test, sıfır look-ahead):
  H1: Erken `net_floor` (+0.55%) kilidini kaldırmak veya Q50 sonrasına ötelemek
      Profit Factor ve net beklentiyi artırır mı? (`P1_OLD` vs `P1B_NO_EARLY_BE` vs `P1C_LATE_BE_Q50`)
  H2: Üst kademe (`Q50+`) odaklı Proaktif Maker Chase + Lead-Lag/OI (`P3B`, `P4B`)
      gerçek dolum altında net katkı sağlar mı?
  H3: Track B (HFT) kohortunda `exit_edge=True` (`ACETRY, CHIPTRY, PUMPTRY, BERATRY`)
      ve `exit_edge=False` (`NILTRY, EULTRY`) segmentasyonu + `P4C_EDGE_GATED` sonucu.
  H4: Track A'da giriş seçiciliği (taker5, ATR5m, notification_score) × en iyi çıkış
      etkileşimi ve 3-Fold kronolojik Walk-Forward kararlılığı.
"""

from __future__ import annotations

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
OUT_MD = REPORTS_DIR / "backtest_round2_ablation.md"
OUT_CSV = REPORTS_DIR / "backtest_round2_ablation.csv"

sys.path.insert(0, str(SCRIPTS))
import backtest_kademeli_cikis_onerileri as R1  # noqa: E402

EXIT_EDGE_TRUE = {"ACETRY", "CHIPTRY", "PUMPTRY", "BERATRY"}
EXIT_EDGE_FALSE = {"NILTRY", "EULTRY"}

R2_POLICIES = [
    "B2_TRAIL_1.0xATR5m",
    "B4_LIVE_SIGNAL_1.2",
    "P1_OLD",
    "P1B_NO_EARLY_BE",
    "P1C_LATE_BE_Q50",
    "P3B_NO_EARLY_BE_LEADLAG",
    "P4B_TIERED_CUSUM_MAKER",
    "P4C_EDGE_GATED",
]


def simulate_round2(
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
    symbol: str,
) -> dict:
    """Tur 2 politikalarını (P1B, P1C, P3B, P4B, P4C) veya Tur 1 referanslarını çalıştırır."""
    if policy in ("B2_TRAIL_1.0xATR5m", "B4_LIVE_SIGNAL_1.2"):
        return R1.simulate_trade(
            bars,
            feats,
            i0,
            horizon,
            policy,
            q50,
            q70,
            sym_lam_med,
            slip_buy_pct,
            slip_sell_pct,
            half_spread_pct,
        )
    if policy == "P1_OLD":
        return R1.simulate_trade(
            bars,
            feats,
            i0,
            horizon,
            "P1_ELASTIC_RATCHET",
            q50,
            q70,
            sym_lam_med,
            slip_buy_pct,
            slip_sell_pct,
            half_spread_pct,
        )

    raw_entry = bars[i0]["c"]
    entry = raw_entry * (1.0 + slip_buy_pct / 100.0)
    end_idx = min(i0 + horizon, len(bars) - 1)
    if end_idx <= i0 or entry <= 0:
        return {}

    mfe_pct = max((bars[k]["h"] - entry) / entry * 100.0 for k in range(i0 + 1, end_idx + 1))
    peak = entry
    peak_bar = i0
    stop_price = entry * (1.0 - 0.020)
    cusum = 0.0

    rem_qty = 1.0
    legs: list[tuple[float, float, str]] = []
    maker_pending = False
    maker_ask = 0.0
    maker_ttl = 0
    maker_attempts = 0
    maker_fills = 0

    def _add_taker(qty: float, px: float, tag: str) -> str:
        sell_px = px * (1.0 - slip_sell_pct / 100.0)
        legs.append((qty, (sell_px / entry - 1.0) * 100.0, "taker"))
        return tag

    def _add_maker(qty: float, px: float) -> None:
        legs.append((qty, (px / entry - 1.0) * 100.0, "maker"))

    exit_reason = "horizon"
    exit_bar = end_idx
    use_hft_edge = symbol in EXIT_EDGE_TRUE

    for k in range(i0 + 1, end_idx + 1):
        b = bars[k]
        atr5 = max(0.25, feats["atr5m"][k] or 0.6)

        if maker_pending:
            if b["l"] <= stop_price:
                exit_reason = _add_taker(rem_qty, stop_price, "maker_fail_stop")
                rem_qty = 0.0
                exit_bar = k
                break
            if b["h"] > maker_ask:
                _add_maker(rem_qty, maker_ask)
                maker_fills += 1
                rem_qty = 0.0
                exit_reason = "maker_fill"
                exit_bar = k
                break
            maker_ttl -= 1
            if maker_ttl <= 0:
                exit_reason = _add_taker(rem_qty, b["c"], "maker_timeout_taker")
                rem_qty = 0.0
                exit_bar = k
                break

        if b["h"] > peak:
            peak = b["h"]
            peak_bar = k
        cur_mfe = (peak - entry) / entry * 100.0
        close_pnl = (b["c"] - entry) / entry * 100.0
        dd_from_peak = (peak - b["c"]) / b["c"] * 100.0 if b["c"] > 0 else 0.0
        stall_bars = k - peak_bar

        if k == i0 + 1:
            init_stop_pct = min(2.5, max(1.2, 1.2 * atr5))
            stop_price = entry * (1.0 - init_stop_pct / 100.0)

        if b["l"] <= stop_price:
            exit_reason = _add_taker(rem_qty, stop_price, "elastic_stop")
            rem_qty = 0.0
            exit_bar = k
            break

        if dd_from_peak >= 5.0:
            exit_reason = _add_taker(rem_qty, b["c"], "hard_retreat")
            rem_qty = 0.0
            exit_bar = k
            break

        # H1: Geç BE veya BE'siz elastik kademe
        if policy == "P1C_LATE_BE_Q50":
            if cur_mfe >= max(1.2, 0.75 * q50):
                stop_price = max(stop_price, entry * 1.0040)

        # Q50+ kademesinde daralan elastik ratchet
        if cur_mfe >= max(1.0, 0.85 * q50):
            u_norm = cur_mfe / max(1.0, q50)
            gap_pct = max(0.45 * atr5, (1.15 * atr5) / (1.0 + 0.30 * u_norm))
            stop_price = max(stop_price, peak * (1.0 - gap_pct / 100.0))

        if policy in ("P1B_NO_EARLY_BE", "P1C_LATE_BE_Q50"):
            if b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break
            continue

        lead_sig = feats["gl_lead_bear"][k] or feats["oi_exhaust"][k]

        if policy == "P3B_NO_EARLY_BE_LEADLAG":
            if close_pnl >= 1.0 and lead_sig:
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

        # P4B & P4C: Üst kademe (Q50+) odaklı CUSUM + Post-Only Maker
        kin_decel = (feats["vel"][k] > -0.05 and feats["acc"][k] < -0.03) or (stall_bars >= 2)
        wick_rej = feats["wick_ratio"][k] >= 0.50
        lam_val = feats["lam_buy"][k]
        abs_weak = lam_val is not None and sym_lam_med > 0 and lam_val < 0.45 * sym_lam_med

        hft_bad = False
        if policy == "P4B_TIERED_CUSUM_MAKER" or (policy == "P4C_EDGE_GATED" and use_hft_edge):
            hft_bad = (
                (feats["hft_imb"][k] is not None and feats["hft_imb"][k] < -0.10)
                or (feats["hft_depth_ratio"][k] is not None and feats["hft_depth_ratio"][k] < 0.70)
                or feats["hft_big_neg"][k]
            )

        # Eğer P4C ve sürücüsüz sembolse: yalnızca Lead-Lag + saf P1B elastik ratchet çalışır
        if policy == "P4C_EDGE_GATED" and not use_hft_edge:
            if close_pnl >= 1.0 and lead_sig:
                exit_reason = _add_taker(rem_qty, b["c"], "leadlag_exit")
                rem_qty = 0.0
                exit_bar = k
                break
            if b["c"] <= stop_price:
                exit_reason = _add_taker(rem_qty, b["c"], "elastic_ratchet")
                rem_qty = 0.0
                exit_bar = k
                break
            continue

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

        tier_w = 0.0
        if close_pnl >= q70:
            tier_w = 1.6
        elif close_pnl >= max(1.2, 0.85 * q50):
            tier_w = 1.15

        cusum = max(0.0, 0.72 * cusum + tier_w * z_sum)

        if not maker_pending and close_pnl >= max(1.2, 0.85 * q50) and cusum >= 2.1:
            maker_pending = True
            maker_ask = b["c"] * (1.0 + half_spread_pct / 100.0)
            maker_ttl = 2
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
    for rname, fees in R1.FEE_REGIMES.items():
        cost = fees["entry"] + sum(
            q * (fees["maker_exit"] if ex == "maker" else fees["taker_exit"]) for q, _, ex in legs
        )
        net_by_regime[rname] = gross_ret - cost

    return {
        "gross": gross_ret,
        "nets": net_by_regime,
        "mfe": mfe_pct,
        "maker_attempts": maker_attempts,
        "maker_fills": maker_fills,
        "reason": exit_reason,
    }


def _train_stats(train_ev: list[dict], horizon: int) -> tuple[dict, dict, dict, float, float]:
    train_mfes: dict[str, list[float]] = defaultdict(list)
    train_lams: dict[str, list[float]] = defaultdict(list)
    all_mfes: list[float] = []
    for ev in train_ev:
        bars, feats, i0 = ev["bars"], ev["feats"], ev["i0"]
        e_px = bars[i0]["c"]
        end_i = min(i0 + horizon, len(bars) - 1)
        mfe = max((bars[k]["h"] - e_px) / e_px * 100.0 for k in range(i0 + 1, end_i + 1))
        train_mfes[ev["symbol"]].append(mfe)
        all_mfes.append(mfe)
        lv = [
            feats["lam_buy"][k]
            for k in range(max(0, i0 - 120), i0 + 1)
            if feats["lam_buy"][k] is not None and feats["lam_buy"][k] > 0
        ]
        if lv:
            train_lams[ev["symbol"]].extend(lv)
    gq50 = max(1.2, R1._percentile(all_mfes, 0.50))
    gq70 = max(2.2, R1._percentile(all_mfes, 0.70))
    sq50 = {s: max(1.2, R1._percentile(v, 0.50)) if len(v) >= 8 else gq50 for s, v in train_mfes.items()}
    sq70 = {s: max(2.2, R1._percentile(v, 0.70)) if len(v) >= 8 else gq70 for s, v in train_mfes.items()}
    slam = {s: statistics.median(v) if len(v) >= 15 else 0.0 for s, v in train_lams.items()}
    return sq50, sq70, slam, gq50, gq70


def _agg_metrics(outs: list[dict]) -> dict:
    n = len(outs)
    net_bnb = [x["nets"]["maker_hybrid_bnb_015"] for x in outs]
    net_taker = [x["nets"]["taker_taker_040"] for x in outs]
    ci_lo, ci_hi = R1._boot_ci(net_bnb)
    wins = sum(1 for x in net_bnb if x > 0)
    sw = sum(x for x in net_bnb if x > 0)
    sl = abs(sum(x for x in net_bnb if x < 0))
    pf = (sw / sl) if sl > 0 else float("inf")
    ma = sum(x["maker_attempts"] for x in outs)
    mf = sum(x["maker_fills"] for x in outs)
    return {
        "n": n,
        "gross_avg": statistics.fmean(x["gross"] for x in outs),
        "net_taker_040": statistics.fmean(net_taker),
        "net_bnb_015": statistics.fmean(net_bnb),
        "ci_lo": ci_lo,
        "ci_hi": ci_hi,
        "median_bnb": statistics.median(net_bnb),
        "win_rate": wins / n * 100.0,
        "pf": pf,
        "p05_bnb": R1._percentile(net_bnb, 0.05),
        "maker_att": ma,
        "maker_fil": mf,
        "maker_rate": (mf / ma * 100.0) if ma > 0 else 0.0,
    }


def eval_policies_oos(
    section: str, events: list[dict], horizon: int, policies: list[str], train_ref: list[dict] | None = None
) -> list[dict]:
    events_sorted = sorted(events, key=lambda e: e["entry_ts"])
    if train_ref is None:
        split = int(len(events_sorted) * 0.60)
        tr_ev, te_ev = events_sorted[:split], events_sorted[split:]
    else:
        tr_ev, te_ev = train_ref, events_sorted

    sq50, sq70, slam, gq50, gq70 = _train_stats(tr_ev, horizon)
    out_rows = []
    for pol in policies:
        outs = []
        for ev in te_ev:
            s = ev["symbol"]
            res = simulate_round2(
                ev["bars"],
                ev["feats"],
                ev["i0"],
                horizon,
                pol,
                sq50.get(s, gq50),
                sq70.get(s, gq70),
                slam.get(s, 0.0),
                ev.get("slip_buy", 0.03),
                ev.get("slip_sell", 0.08),
                ev.get("half_spread", 0.05),
                s,
            )
            if res:
                outs.append(res)
        if outs:
            m = _agg_metrics(outs)
            m["section"] = section
            m["policy"] = pol
            out_rows.append(m)
    return out_rows


def attach_entry_features_track_a(conn, ev_a: list[dict]) -> None:
    """Track A olaylarına notification_score, giriş öncesi taker5 ve atr5m ekler."""
    rows = conn.execute(
        "select symbol, entry_time, notification_score from auto_paper_trades where status='closed' and entry_price > 0"
    ).fetchall()
    score_map = {(r[0], round(float(r[1]), 3)): (float(r[2]) if r[2] is not None else None) for r in rows}
    for ev in ev_a:
        ev["score"] = score_map.get((ev["symbol"], round(ev["entry_ts"], 3)))
        i0 = ev["i0"]
        win = ev["bars"][max(0, i0 - 4) : i0 + 1]
        qv_sum = sum(b["qv"] for b in win)
        tb_sum = sum(b["tb"] for b in win)
        ev["taker5"] = (tb_sum / qv_sum) if qv_sum > 0 else None
        ev["atr5_entry"] = ev["feats"]["atr5m"][i0] or None


def run_h4_entry_x_exit(ev_a: list[dict]) -> tuple[list[dict], list[dict]]:
    """H4: Giriş filtreleri × çıkış politikaları + 3-Fold Walk-Forward."""
    ev_sorted = sorted(ev_a, key=lambda e: e["entry_ts"])
    split = int(len(ev_sorted) * 0.60)
    tr_ev, te_ev = ev_sorted[:split], ev_sorted[split:]
    sq50, sq70, slam, gq50, gq70 = _train_stats(tr_ev, 240)

    # Eşik hesaplaması YALNIZCA Train kümesinden
    t5_vals = [e["taker5"] for e in tr_ev if e["taker5"] is not None]
    atr_vals = [e["atr5_entry"] for e in tr_ev if e["atr5_entry"] is not None]
    sc_vals = [e["score"] for e in tr_ev if e["score"] is not None]
    thr_taker5 = R1._percentile(t5_vals, 0.50)
    thr_atr5 = R1._percentile(atr_vals, 0.50)
    thr_score = R1._percentile(sc_vals, 0.50)

    filters = {
        "F0_ALL": lambda e: True,
        "F1_TAKER5_TOP50": lambda e: e["taker5"] is not None and e["taker5"] >= thr_taker5,
        "F2_ATR5M_TOP50": lambda e: e["atr5_entry"] is not None and e["atr5_entry"] >= thr_atr5,
        "F3_SCORE_TOP50": lambda e: e["score"] is not None and e["score"] >= thr_score,
        "F4_TAKER_AND_ATR": lambda e: (
            e["taker5"] is not None
            and e["taker5"] >= thr_taker5
            and e["atr5_entry"] is not None
            and e["atr5_entry"] >= thr_atr5
        ),
    }
    pols = [
        "B2_TRAIL_1.0xATR5m",
        "B4_LIVE_SIGNAL_1.2",
        "P1B_NO_EARLY_BE",
        "P3B_NO_EARLY_BE_LEADLAG",
        "P4B_TIERED_CUSUM_MAKER",
    ]

    h4_rows = []
    best_pair = None
    best_bnb = -999.0
    for fname, fn in filters.items():
        sub_te = [e for e in te_ev if fn(e)]
        for pol in pols:
            outs = [
                simulate_round2(
                    e["bars"],
                    e["feats"],
                    e["i0"],
                    240,
                    pol,
                    sq50.get(e["symbol"], gq50),
                    sq70.get(e["symbol"], gq70),
                    slam.get(e["symbol"], 0.0),
                    e.get("slip_buy", 0.03),
                    e.get("slip_sell", 0.08),
                    e.get("half_spread", 0.05),
                    e["symbol"],
                )
                for e in sub_te
            ]
            if outs:
                m = _agg_metrics(outs)
                m["section"] = f"H4_{fname}"
                m["policy"] = pol
                h4_rows.append(m)
                if m["net_bnb_015"] > best_bnb and m["n"] >= 50:
                    best_bnb = m["net_bnb_015"]
                    best_pair = (fname, pol)

    # 3-Fold Kronolojik Walk-Forward (tüm ev_sorted üzerinde 3 eşit dilim; her dilimde önceki dilimlerden kalibrasyon)
    wf_rows = []
    if best_pair:
        bfname, bpol = best_pair
        n_all = len(ev_sorted)
        bounds = [(0, n_all // 3), (n_all // 3, (2 * n_all) // 3), ((2 * n_all) // 3, n_all)]
        for fold_idx, (a, b) in enumerate(bounds, start=1):
            fold_ev = ev_sorted[a:b]
            cal_ev = ev_sorted[:a] if a > 0 else fold_ev[: max(20, len(fold_ev) // 2)]
            f_sq50, f_sq70, f_slam, f_gq50, f_gq70 = _train_stats(cal_ev, 240)
            f_t5 = R1._percentile([e["taker5"] for e in cal_ev if e["taker5"] is not None], 0.50)
            f_atr = R1._percentile([e["atr5_entry"] for e in cal_ev if e["atr5_entry"] is not None], 0.50)
            f_sc = R1._percentile([e["score"] for e in cal_ev if e["score"] is not None], 0.50)
            if bfname == "F1_TAKER5_TOP50":
                sub = [e for e in fold_ev if e["taker5"] is not None and e["taker5"] >= f_t5]
            elif bfname == "F2_ATR5M_TOP50":
                sub = [e for e in fold_ev if e["atr5_entry"] is not None and e["atr5_entry"] >= f_atr]
            elif bfname == "F3_SCORE_TOP50":
                sub = [e for e in fold_ev if e["score"] is not None and e["score"] >= f_sc]
            elif bfname == "F4_TAKER_AND_ATR":
                sub = [
                    e
                    for e in fold_ev
                    if e["taker5"] is not None
                    and e["taker5"] >= f_t5
                    and e["atr5_entry"] is not None
                    and e["atr5_entry"] >= f_atr
                ]
            else:
                sub = fold_ev
            outs = [
                simulate_round2(
                    e["bars"],
                    e["feats"],
                    e["i0"],
                    240,
                    bpol,
                    f_sq50.get(e["symbol"], f_gq50),
                    f_sq70.get(e["symbol"], f_gq70),
                    f_slam.get(e["symbol"], 0.0),
                    e.get("slip_buy", 0.03),
                    e.get("slip_sell", 0.08),
                    e.get("half_spread", 0.05),
                    e["symbol"],
                )
                for e in sub
            ]
            if outs:
                m = _agg_metrics(outs)
                m["section"] = f"WF_Fold{fold_idx}_{bfname}"
                m["policy"] = bpol
                wf_rows.append(m)

    return h4_rows, wf_rows


def write_report(rows: list[dict], wf_rows: list[dict]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    all_csv = rows + wf_rows
    if all_csv:
        with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(all_csv[0].keys()))
            w.writeheader()
            w.writerows(all_csv)

    lines = [
        "# Tur 2 Ablasyon (`continue-testing`) — Breakeven Tuzağı, `exit_edge` Kapısı ve Giriş×Çıkış",
        "",
        f"Tarih: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Protokol: Kronolojik %60 Train / %40 OOS Test | Sıfır look-ahead",
        "",
    ]

    def _emit_table(title: str, sec_list: list[str]):
        lines.append(f"## {title}")
        lines.append("")
        lines.append(
            "| Grup | Politika | n | Brüt Ort | Net (Taker %0.40) | Net (Maker+BNB %0.15) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` | Maker Dolum |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|")
        sub = [r for r in rows if r["section"] in sec_list]
        for r in sub:
            ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
            mi = f"{r['maker_rate']:.1f}% ({r['maker_fil']}/{r['maker_att']})" if r["maker_att"] > 0 else "-"
            lines.append(
                f"| `{r['section']}` | `{r['policy']}` | {r['n']} | {r['gross_avg']:+.3f}% | "
                f"{r['net_taker_040']:+.3f}% | **{r['net_bnb_015']:+.3f}%** | {ci} | "
                f"{r['median_bnb']:+.3f}% | {r['win_rate']:.1f}% | {r['pf']:.2f} | {r['p05_bnb']:+.2f}% | {mi} |"
            )
        lines.append("")

    _emit_table("H1 & H2: Track A — Erken Breakeven Tuzağı Ablasyonu ve Üst Kademe Maker (OOS Test)", ["Track_A_R2"])
    _emit_table("H1 & H2: Track C — Global Lead-Lag + Gerçek Defter Kohortu (OOS Test)", ["Track_C_R2"])
    _emit_table(
        "H3: Track B (HFT) — `exit_edge=True` vs `exit_edge=False` Segmentasyonu (OOS Test)",
        ["Track_B_ALL", "Track_B_EDGE_TRUE", "Track_B_EDGE_FALSE"],
    )
    _emit_table(
        "H4: Track A — Giriş Seçiciliği × En İyi Çıkış Etkileşimi (OOS Test)",
        ["H4_F0_ALL", "H4_F1_TAKER5_TOP50", "H4_F2_ATR5M_TOP50", "H4_F3_SCORE_TOP50", "H4_F4_TAKER_AND_ATR"],
    )

    if wf_rows:
        lines.append("## H4 Walk-Forward Kararlılık Kontrolü (3 Kronolojik Dilim)")
        lines.append("")
        lines.append("| Dilim | Politika | n | Brüt Ort | Net (Maker+BNB %0.15) | Kazanma | PF | Maker Dolum |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
        for r in wf_rows:
            mi = f"{r['maker_rate']:.1f}% ({r['maker_fil']}/{r['maker_att']})" if r["maker_att"] > 0 else "-"
            lines.append(
                f"| `{r['section']}` | `{r['policy']}` | {r['n']} | {r['gross_avg']:+.3f}% | "
                f"**{r['net_bnb_015']:+.3f}%** | {r['win_rate']:.1f}% | {r['pf']:.2f} | {mi} |"
            )
        lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def main():
    conn = R1.connect()
    print("[1/3] Track A yükleniyor...", flush=True)
    ev_a, _ = R1.load_track_a(conn)
    attach_entry_features_track_a(conn, ev_a)
    print("[2/3] Track B yükleniyor...", flush=True)
    ev_b, _ = R1.load_track_b(conn)
    conn.close()
    print("[3/3] Track C yükleniyor...", flush=True)
    ev_c, _ = R1.load_track_c()

    rows = []
    pols_ac = [p for p in R2_POLICIES if p != "P4C_EDGE_GATED"]
    rows.extend(eval_policies_oos("Track_A_R2", ev_a, 240, pols_ac))
    rows.extend(eval_policies_oos("Track_C_R2", ev_c, 120, pols_ac))

    # Track B: Tümü + exit_edge segmentasyonu
    ev_b_sorted = sorted(ev_b, key=lambda e: e["entry_ts"])
    sp_b = int(len(ev_b_sorted) * 0.60)
    tr_b, te_b = ev_b_sorted[:sp_b], ev_b_sorted[sp_b:]
    rows.extend(eval_policies_oos("Track_B_ALL", te_b, 120, R2_POLICIES, train_ref=tr_b))
    rows.extend(
        eval_policies_oos(
            "Track_B_EDGE_TRUE",
            [e for e in te_b if e["symbol"] in EXIT_EDGE_TRUE],
            120,
            R2_POLICIES,
            train_ref=[e for e in tr_b if e["symbol"] in EXIT_EDGE_TRUE],
        )
    )
    rows.extend(
        eval_policies_oos(
            "Track_B_EDGE_FALSE",
            [e for e in te_b if e["symbol"] in EXIT_EDGE_FALSE],
            120,
            R2_POLICIES,
            train_ref=[e for e in tr_b if e["symbol"] in EXIT_EDGE_FALSE],
        )
    )

    h4_rows, wf_rows = run_h4_entry_x_exit(ev_a)
    rows.extend(h4_rows)
    write_report(rows, wf_rows)
    print(f"Tur 2 Tamamlandı -> {OUT_MD} & {OUT_CSV}", flush=True)


if __name__ == "__main__":
    main()
