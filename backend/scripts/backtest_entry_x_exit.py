#!/usr/bin/env python
"""TUR 3 — Tepe Kovalamayan (Pullback / Retest / Maker-Limit) Giriş × Kazanan Çıkış OOS Testi.

Amaç: Tur 1 & Tur 2'de belirlenen en güçlü çıkış adaylarını (`P3`, `P4`, `P4C_EDGE_GATED`)
tepe kovalamayan giriş kurallarıyla eşleştirerek net pozitif (`net > 0` ve `%95 CI > 0`)
bir aday çıkıp çıkmadığını sıfır look-ahead, %60 Train / %40 OOS Test, 3-Fold Walk-Forward
ve Top-2 sembol hariç yoğunlaşma kontrolüyle test etmek.

Dürüstlük Kuralı (Pasif Maker Limit Giriş):
  * `P_bid` seviyesine bırakılan Maker alış emri, yalnızca izleyen `TTL` bar içinde
    `low < P_bid` görülürse (fiyat emrin içinden geçerse) Maker komisyonuyla
    (%0.075 BNB / %0.10 standart) ve sıfır alış kaymasıyla dolmuş sayılır;
    aksi halde işlem hiç açılmaz.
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
OUT_MD = REPORTS_DIR / "backtest_entry_x_exit.md"
OUT_CSV = REPORTS_DIR / "backtest_entry_x_exit.csv"

sys.path.insert(0, str(SCRIPTS))
import backtest_kademeli_cikis_onerileri as R1  # noqa: E402
import backtest_round2_ablation as R2  # noqa: E402

EXIT_POLICIES = [
    "B2_TRAIL_1.0xATR5m",
    "B4_LIVE_SIGNAL_1.2",
    "P3_EARLY_BE_LEADLAG",
    "P4_CUSUM_MAKER",
    "P4C_EDGE_GATED",
]


def _vwap_30(bars: list[dict], idx: int) -> float:
    win = bars[max(0, idx - 29) : idx + 1]
    v_sum = sum(b["qv"] for b in win)
    if v_sum <= 0:
        return bars[idx]["c"]
    return sum(((b["h"] + b["l"] + b["c"]) / 3.0) * b["qv"] for b in win) / v_sum


def _run_exit_on_entry(
    ev: dict,
    entry_idx: int,
    entry_px_override: float | None,
    is_maker_entry: bool,
    horizon: int,
    pol: str,
    q50: float,
    q70: float,
    sym_lam_med: float,
) -> dict:
    bars = ev["bars"]
    feats = ev["feats"]
    sym = ev["symbol"]
    slip_buy = 0.0 if is_maker_entry else ev.get("slip_buy", 0.03)
    slip_sell = ev.get("slip_sell", 0.08)
    half_spread = ev.get("half_spread", 0.05)

    orig_c = bars[entry_idx]["c"]
    if entry_px_override is not None:
        bars[entry_idx]["c"] = entry_px_override
    try:
        if pol == "P3_EARLY_BE_LEADLAG":
            res = R1.simulate_trade(
                bars,
                feats,
                entry_idx,
                horizon,
                "P3_ELASTIC_PLUS_LEADLAG",
                q50,
                q70,
                sym_lam_med,
                slip_buy,
                slip_sell,
                half_spread,
            )
        elif pol == "P4_CUSUM_MAKER":
            res = R1.simulate_trade(
                bars,
                feats,
                entry_idx,
                horizon,
                "P4_FULL_HYBRID_CUSUM_MAKER",
                q50,
                q70,
                sym_lam_med,
                slip_buy,
                slip_sell,
                half_spread,
            )
        elif pol == "P4C_EDGE_GATED":
            res = R2.simulate_round2(
                bars,
                feats,
                entry_idx,
                horizon,
                "P4C_EDGE_GATED",
                q50,
                q70,
                sym_lam_med,
                slip_buy,
                slip_sell,
                half_spread,
                sym,
            )
        else:
            res = R1.simulate_trade(
                bars,
                feats,
                entry_idx,
                horizon,
                pol,
                q50,
                q70,
                sym_lam_med,
                slip_buy,
                slip_sell,
                half_spread,
            )
    finally:
        bars[entry_idx]["c"] = orig_c

    if not res:
        return {}

    # Giriş komisyonu düzeltmesi:
    # R1/R2 içinde taker_taker_040 girişi 0.200%, maker_hybrid_bnb_015 girişi 0.075% sayar.
    # Eğer giriş TAKER (piyasa/teyit) ise: BNB'li gerçek giriş 0.150% (0.200 * 0.75) olmalı;
    # Eğer giriş MAKER (pasif limit) ise: standart taker_taker'a göre 0.100% tasarruf, BNB'li 0.075% kalır.
    gross = res["gross"]
    net_bnb_base = res["nets"]["maker_hybrid_bnb_015"]
    if not is_maker_entry:
        # Taker giriş (BNB %25 indirimle %0.150, yani baz %0.075'ten +0.075 daha pahalı)
        net_bnb = net_bnb_base - 0.075
    else:
        net_bnb = net_bnb_base
    net_std = res["nets"]["taker_taker_040"] + (0.100 if is_maker_entry else 0.0)

    return {
        "symbol": sym,
        "gross": gross,
        "net_bnb": net_bnb,
        "net_std": net_std,
        "mfe": res["mfe"],
        "maker_attempts": res.get("maker_attempts", 0),
        "maker_fills": res.get("maker_fills", 0),
    }


def _find_limit_fill(bars: list[dict], i0: int, dip_pct: float, ttl: int) -> tuple[int, float] | None:
    p_bid = bars[i0]["c"] * (1.0 - dip_pct / 100.0)
    end_k = min(len(bars) - 35, i0 + ttl)
    for k in range(i0 + 1, end_k + 1):
        if bars[k]["l"] < p_bid:
            return k, p_bid
    return None


def _summarize(section: str, entry_name: str, exit_pol: str, outs: list[dict], signals_total: int) -> dict:
    n = len(outs)
    nb = [x["net_bnb"] for x in outs]
    ns = [x["net_std"] for x in outs]
    ci_lo, ci_hi = R1._boot_ci(nb)
    wins = sum(1 for x in nb if x > 0)
    sw = sum(x for x in nb if x > 0)
    sl = abs(sum(x for x in nb if x < 0))
    pf = (sw / sl) if sl > 0 else float("inf")
    return {
        "section": section,
        "entry": entry_name,
        "exit": exit_pol,
        "signals": signals_total,
        "n": n,
        "fill_pct": (n / signals_total * 100.0) if signals_total > 0 else 0.0,
        "gross_avg": statistics.fmean(x["gross"] for x in outs),
        "net_std": statistics.fmean(ns),
        "net_bnb": statistics.fmean(nb),
        "ci_lo": ci_lo,
        "ci_hi": ci_hi,
        "median_bnb": statistics.median(nb),
        "win_rate": wins / n * 100.0,
        "pf": pf,
        "p05_bnb": R1._percentile(nb, 0.05),
    }


def run_layer_a(ev_a: list[dict]) -> tuple[list[dict], list[dict]]:
    """Katman 1: Track A gerçek girişler üzerinde tepe-kovalamayan süzgeçler ve Limit-Dip."""
    ev_sorted = sorted(ev_a, key=lambda e: e["entry_ts"])
    sp = int(len(ev_sorted) * 0.60)
    tr_ev, te_ev = ev_sorted[:sp], ev_sorted[sp:]
    sq50, sq70, slam, gq50, gq70 = R2._train_stats(tr_ev, 240)

    # ATR5m alt yarısı eşiği YALNIZCA Train'den
    atr_tr = [e["feats"]["atr5m"][e["i0"]] for e in tr_ev if e["feats"]["atr5m"][e["i0"]] > 0]
    atr_med = R1._percentile(atr_tr, 0.50)

    def _prep_entries(subset: list[dict], mode: str) -> list[tuple[dict, int, float | None, bool]]:
        out = []
        for e in subset:
            bars, feats, i0 = e["bars"], e["feats"], e["i0"]
            if mode == "E0_ALL":
                out.append((e, i0, None, False))
            elif mode == "E1_NO_OVEREXT_VWAP":
                if feats["z_vwap"][i0] <= 1.5:
                    out.append((e, i0, None, False))
            elif mode == "E2_COOL_PULLBACK":
                if i0 >= 60:
                    pk15 = max(bars[j]["h"] for j in range(i0 - 15, i0 + 1))
                    dd15 = (pk15 - bars[i0]["c"]) / pk15 * 100.0 if pk15 > 0 else 0.0
                    if 0.3 <= dd15 <= 1.5 and bars[i0]["c"] > bars[i0 - 60]["c"]:
                        out.append((e, i0, None, False))
            elif mode == "E3_LOW_ATR_SQUEEZE":
                a5 = feats["atr5m"][i0]
                if 0 < a5 < atr_med:
                    out.append((e, i0, None, False))
            elif mode == "E4_MAKER_LIMIT_DIP_030":
                fill = _find_limit_fill(bars, i0, 0.30, 5)
                if fill:
                    out.append((e, fill[0], fill[1], True))
            elif mode == "E5_MAKER_LIMIT_DIP_060":
                fill = _find_limit_fill(bars, i0, 0.60, 10)
                if fill:
                    out.append((e, fill[0], fill[1], True))
            elif mode == "E6_COMBO_SQUEEZE_LIMIT":
                if feats["z_vwap"][i0] <= 1.5:
                    fill = _find_limit_fill(bars, i0, 0.30, 5)
                    if fill:
                        out.append((e, fill[0], fill[1], True))
        return out

    modes = [
        "E0_ALL",
        "E1_NO_OVEREXT_VWAP",
        "E2_COOL_PULLBACK",
        "E3_LOW_ATR_SQUEEZE",
        "E4_MAKER_LIMIT_DIP_030",
        "E5_MAKER_LIMIT_DIP_060",
        "E6_COMBO_SQUEEZE_LIMIT",
    ]
    pols = ["B2_TRAIL_1.0xATR5m", "B4_LIVE_SIGNAL_1.2", "P3_EARLY_BE_LEADLAG", "P4_CUSUM_MAKER"]

    rows = []
    candidates = []
    for mname in modes:
        prepared = _prep_entries(te_ev, mname)
        for pol in pols:
            outs = []
            for e, idx_ent, px_ov, is_mk in prepared:
                s = e["symbol"]
                r = _run_exit_on_entry(
                    e,
                    idx_ent,
                    px_ov,
                    is_mk,
                    240,
                    pol,
                    sq50.get(s, gq50),
                    sq70.get(s, gq70),
                    slam.get(s, 0.0),
                )
                if r:
                    outs.append(r)
            if len(outs) >= 15:
                row = _summarize("Track_A_EntryXExit", mname, pol, outs, len(te_ev))
                rows.append(row)
                if row["n"] >= 40:
                    candidates.append((row["net_bnb"], mname, pol, outs))

    # En iyi 2 kombinasyon için Walk-Forward + Top-2 sembol hariç kontrol
    extra_checks = []
    candidates.sort(key=lambda x: x[0], reverse=True)
    for _, best_m, best_p, best_outs in candidates[:2]:
        # Top-2 sembol hariç
        sym_sum = defaultdict(float)
        for o in best_outs:
            sym_sum[o["symbol"]] += o["net_bnb"]
        top2 = {s for s, _ in sorted(sym_sum.items(), key=lambda x: x[1], reverse=True)[:2]}
        no_top2 = [o for o in best_outs if o["symbol"] not in top2]
        if no_top2:
            r_nt = _summarize("Check_Top2_Excluded_A", best_m, best_p, no_top2, len(te_ev))
            extra_checks.append(r_nt)

        # 3-Fold Walk-Forward
        n_all = len(ev_sorted)
        bounds = [(0, n_all // 3), (n_all // 3, (2 * n_all) // 3), ((2 * n_all) // 3, n_all)]
        for fi, (a, b) in enumerate(bounds, start=1):
            f_ev = ev_sorted[a:b]
            cal_ev = ev_sorted[:a] if a > 0 else f_ev[: max(20, len(f_ev) // 2)]
            f_sq50, f_sq70, f_slam, f_gq50, f_gq70 = R2._train_stats(cal_ev, 240)
            f_atr = R1._percentile(
                [e["feats"]["atr5m"][e["i0"]] for e in cal_ev if e["feats"]["atr5m"][e["i0"]] > 0], 0.50
            )
            # Re-prepare using fold calibration
            prep_f = []
            for e in f_ev:
                bars, feats, i0 = e["bars"], e["feats"], e["i0"]
                if best_m == "E0_ALL":
                    prep_f.append((e, i0, None, False))
                elif best_m == "E1_NO_OVEREXT_VWAP" and feats["z_vwap"][i0] <= 1.5:
                    prep_f.append((e, i0, None, False))
                elif best_m == "E3_LOW_ATR_SQUEEZE" and 0 < feats["atr5m"][i0] < f_atr:
                    prep_f.append((e, i0, None, False))
                elif best_m == "E4_MAKER_LIMIT_DIP_030":
                    fl = _find_limit_fill(bars, i0, 0.30, 5)
                    if fl:
                        prep_f.append((e, fl[0], fl[1], True))
                elif best_m == "E5_MAKER_LIMIT_DIP_060":
                    fl = _find_limit_fill(bars, i0, 0.60, 10)
                    if fl:
                        prep_f.append((e, fl[0], fl[1], True))
                elif best_m == "E6_COMBO_SQUEEZE_LIMIT" and feats["z_vwap"][i0] <= 1.5:
                    fl = _find_limit_fill(bars, i0, 0.30, 5)
                    if fl:
                        prep_f.append((e, fl[0], fl[1], True))
            f_outs = [
                _run_exit_on_entry(
                    e,
                    idx_ent,
                    px_ov,
                    is_mk,
                    240,
                    best_p,
                    f_sq50.get(e["symbol"], f_gq50),
                    f_sq70.get(e["symbol"], f_gq70),
                    f_slam.get(e["symbol"], 0.0),
                )
                for e, idx_ent, px_ov, is_mk in prep_f
            ]
            f_outs = [x for x in f_outs if x]
            if f_outs:
                extra_checks.append(_summarize(f"WF_Fold{fi}_A", best_m, best_p, f_outs, len(f_ev)))

    return rows, extra_checks


def run_layer_bc(sec_name: str, ev_raw: list[dict], pols: list[str]) -> list[dict]:
    """Katman 2: Track B / Track C üzerinde S0 (Kırılım) vs S1 (Pullback+Retest) vs S2 (Limit Retest)."""
    ev_sorted = sorted(ev_raw, key=lambda e: e["entry_ts"])
    sp = int(len(ev_sorted) * 0.60)
    tr_ev, te_ev = ev_sorted[:sp], ev_sorted[sp:]
    sq50, sq70, slam, gq50, gq70 = R2._train_stats(tr_ev, 120)

    def _prep_s(subset: list[dict], mode: str) -> list[tuple[dict, int, float | None, bool]]:
        out = []
        for e in subset:
            bars, i0 = e["bars"], e["i0"]
            if mode == "S0_BREAKOUT_CHASE":
                out.append((e, i0, None, False))
            elif mode == "S1_PULLBACK_RETEST_CONFIRM":
                pk = bars[i0]["h"]
                pulled = False
                end_k = min(len(bars) - 125, i0 + 15)
                for k in range(i0 + 1, end_k + 1):
                    pk = max(pk, bars[k]["h"])
                    if (pk - bars[k]["l"]) / pk * 100.0 >= 0.60:
                        pulled = True
                    if pulled and k - i0 >= 3:
                        vw = _vwap_30(bars, k)
                        if bars[k]["c"] > vw and bars[k]["c"] > bars[k]["o"] and bars[k]["c"] > bars[k - 1]["c"]:
                            out.append((e, k, None, False))
                            break
            elif mode == "S2_LIMIT_RETEST_MAKER":
                fl = _find_limit_fill(bars, i0, 0.50, 10)
                if fl:
                    out.append((e, fl[0], fl[1], True))
        return out

    rows = []
    for mode in ["S0_BREAKOUT_CHASE", "S1_PULLBACK_RETEST_CONFIRM", "S2_LIMIT_RETEST_MAKER"]:
        prep = _prep_s(te_ev, mode)
        for pol in pols:
            outs = []
            for e, idx_ent, px_ov, is_mk in prep:
                s = e["symbol"]
                r = _run_exit_on_entry(
                    e,
                    idx_ent,
                    px_ov,
                    is_mk,
                    120,
                    pol,
                    sq50.get(s, gq50),
                    sq70.get(s, gq70),
                    slam.get(s, 0.0),
                )
                if r:
                    outs.append(r)
            if len(outs) >= 10:
                rows.append(_summarize(sec_name, mode, pol, outs, len(te_ev)))
    return rows


def write_outputs(rows: list[dict], checks: list[dict]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    all_r = rows + checks
    if all_r:
        with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(all_r[0].keys()))
            w.writeheader()
            w.writerows(all_r)

    lines = [
        "# Tur 3 — Tepe Kovalamayan (Pullback / Retest / Maker-Limit) Giriş × Kazanan Çıkış OOS Testi",
        "",
        f"Tarih: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Protokol: Kronolojik %60 Train / %40 OOS Test | Sıfır look-ahead",
        "",
    ]

    def _emit(title: str, data: list[dict]):
        lines.append(f"## {title}")
        lines.append("")
        lines.append(
            "| Grup | Giriş | Çıkış | Sinyal | n (Dolum%) | Brüt Ort | Net (Taker/Std) | Net (Maker+BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` |"
        )
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|")
        for r in sorted(data, key=lambda x: x["net_bnb"], reverse=True):
            ci = f"[{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}]" if not math.isnan(r["ci_lo"]) else "-"
            lines.append(
                f"| `{r['section']}` | `{r['entry']}` | `{r['exit']}` | {r['signals']} | "
                f"{r['n']} ({r['fill_pct']:.0f}%) | {r['gross_avg']:+.3f}% | {r['net_std']:+.3f}% | "
                f"**{r['net_bnb']:+.3f}%** | {ci} | {r['median_bnb']:+.3f}% | {r['win_rate']:.1f}% | "
                f"{r['pf']:.2f} | {r['p05_bnb']:+.2f}% |"
            )
        lines.append("")

    _emit(
        "Katman 1: Track A — Gerçek İşlemler Üzerinde Tepe-Kovalamayan Giriş × Çıkış (OOS Test)",
        [r for r in rows if r["section"] == "Track_A_EntryXExit"],
    )
    _emit(
        "Katman 2A: Track B (HFT 6 Sembol) — Pullback/Retest/Maker-Limit × Çıkış (OOS Test)",
        [r for r in rows if r["section"] == "Track_B_EntryXExit"],
    )
    _emit(
        "Katman 2B: Track C (Global Lead-Lag 10 Sembol) — Pullback/Retest/Maker-Limit × Çıkış (OOS Test)",
        [r for r in rows if r["section"] == "Track_C_EntryXExit"],
    )
    if checks:
        _emit("Walk-Forward (3-Fold) ve Top-2 Sembol Hariç Dayanıklılık Kontrolü", checks)

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def main():
    conn = R1.connect()
    print("[1/3] Track A yükleniyor...", flush=True)
    ev_a, _ = R1.load_track_a(conn)
    print("[2/3] Track B yükleniyor...", flush=True)
    ev_b, _ = R1.load_track_b(conn)
    conn.close()
    print("[3/3] Track C yükleniyor...", flush=True)
    ev_c, _ = R1.load_track_c()

    rows_a, checks_a = run_layer_a(ev_a)
    rows_b = run_layer_bc("Track_B_EntryXExit", ev_b, ["B2_TRAIL_1.0xATR5m", "B4_LIVE_SIGNAL_1.2", "P4C_EDGE_GATED"])
    rows_c = run_layer_bc(
        "Track_C_EntryXExit",
        ev_c,
        ["B2_TRAIL_1.0xATR5m", "B4_LIVE_SIGNAL_1.2", "P3_EARLY_BE_LEADLAG", "P4_CUSUM_MAKER"],
    )

    write_outputs(rows_a + rows_b + rows_c, checks_a)
    print(f"Tur 3 Tamamlandı -> {OUT_MD} & {OUT_CSV}", flush=True)


if __name__ == "__main__":
    main()
