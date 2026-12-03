#!/usr/bin/env python
"""M5 Squeeze (V3_SQUEEZE_STOCH_CROSS) — 90 Günlük PostgreSQL Verisinde Çıkış Politikası Karşılaştırması.

Aynı 90 günlük PostgreSQL `historical_candles` (5m) verisi ve aynı V3 giriş sinyalleri üzerinde
orijinal `%4 TP` (`C0_ORIG_4PCT`) ile uzun runner çıkışlarını (`C1_8PCT`, `C2_12PCT`, `C3_10PCT`)
elma-elma IS (%60) ve OOS (%40) olarak karşılaştırır.
"""

from __future__ import annotations

import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "reports"
OUT_MD = REPORTS_DIR / "backtest_m5_squeeze_exit_compare.md"

sys.path.insert(0, str(SCRIPTS))
from backtest_m5_bb_squeeze_stoch_reset import (  # noqa: E402
    _btc_regime,
    _check_entry,
    _compute_indicators,
    _load_5m_data,
    _summarize,
)


def _simulate_exit_policy(
    bars: list[dict], ind: dict, entry_i: int, policy: str
) -> tuple[int, float, float, float, str]:
    entry = bars[entry_i]["o"]
    if entry <= 0:
        return entry_i, 0.0, 0.0, 0.0, "bad_entry"

    sig_i = entry_i - 1
    bb_lo = ind["bb_lower"][sig_i] or (entry * 0.985)
    sma20_ref = ind["sma20"][sig_i] or (entry * 0.985)
    struct_sl = min(float(bb_lo), float(sma20_ref) * 0.992)
    sl_pct = max(0.012, min(0.025, (entry - struct_sl) / entry))
    stop_price = entry * (1.0 - sl_pct)

    if policy == "C0_ORIG_4PCT":
        tp_price, be_trig, be_px, trail_trig, trail_keep, max_hold = (
            entry * 1.040,
            0.015,
            entry * 1.001,
            0.015,
            0.990,
            48,
        )
    elif policy == "C1_RUNNER_8PCT":
        tp_price, be_trig, be_px, trail_trig, trail_keep, max_hold = (
            entry * 1.080,
            0.015,
            entry * 1.001,
            0.020,
            0.988,
            72,
        )
    elif policy == "C2_RUNNER_12PCT":
        tp_price, be_trig, be_px, trail_trig, trail_keep, max_hold = (
            entry * 1.120,
            0.015,
            entry * 1.001,
            0.025,
            0.985,
            96,
        )
    else:  # C3_HYBRID_10PCT
        tp_price, be_trig, be_px, trail_trig, trail_keep, max_hold = (
            entry * 1.100,
            0.015,
            entry * 1.001,
            0.020,
            0.990,
            72,
        )

    peak = entry
    mfe = 0.0
    mae = 0.0
    trail_armed = False
    end_i = min(len(bars) - 1, entry_i + max_hold - 1)

    for j in range(entry_i, end_i + 1):
        hi = bars[j]["h"]
        lo = bars[j]["l"]
        mfe = max(mfe, (hi - entry) / entry)
        mae = min(mae, (lo - entry) / entry)

        if lo <= stop_price:
            reason = "trailing_stop" if trail_armed else "structural_stop"
            return j, (stop_price - entry) / entry, mfe, mae, reason

        if hi >= tp_price:
            return j, (tp_price - entry) / entry, mfe, mae, "take_profit"

        if hi > peak:
            peak = hi
        peak_ret = (peak - entry) / entry
        if peak_ret >= be_trig:
            stop_price = max(stop_price, be_px)
        if peak_ret >= trail_trig:
            trail_armed = True
            stop_price = max(stop_price, peak * trail_keep)

    return end_i, (bars[end_i]["c"] - entry) / entry, mfe, mae, "time_exit"


def main() -> None:
    print("[1/3] 90 günlük 5m mumlar PostgreSQL'den yükleniyor...", flush=True)
    bars_by_sym, btc_ts, btc_1h_ret = _load_5m_data()
    if not btc_ts:
        raise RuntimeError("BTCTRY 5m verisi bulunamadı")

    min_t = min(b["t"] for bars in bars_by_sym.values() for b in bars)
    max_t = max(b["t"] for bars in bars_by_sym.values() for b in bars)
    split_t = int(min_t + (max_t - min_t) * 0.60)

    print(
        f"[2/3] {len(bars_by_sym)} sembol için indikatörler hesaplanıyor | "
        f"Split: {datetime.fromtimestamp(split_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        flush=True,
    )
    indicators = {sym: _compute_indicators(bars) for sym, bars in bars_by_sym.items()}

    policies = ["C0_ORIG_4PCT", "C1_RUNNER_8PCT", "C2_RUNNER_12PCT", "C3_HYBRID_10PCT"]
    results = []

    print("[3/3] V3_SQUEEZE_STOCH_CROSS × 4 çıkış politikası simüle ediliyor...", flush=True)
    for pol in policies:
        is_trades = []
        oos_trades = []
        reasons: Counter[str] = Counter()
        for sym, bars in bars_by_sym.items():
            if sym == "BTCTRY" or len(bars) < 150:
                continue
            ind = indicators[sym]
            i = 110
            while i < len(bars) - 2:
                if _check_entry("V3_SQUEEZE_STOCH_CROSS", bars, ind, i):
                    entry_i = i + 1
                    exit_i, gross, mfe, mae, reason = _simulate_exit_policy(bars, ind, entry_i, pol)
                    rec = {
                        "symbol": sym,
                        "ts": bars[entry_i]["t"],
                        "gross": gross,
                        "mfe": mfe,
                        "mae": mae,
                        "reason": reason,
                        "regime": _btc_regime(bars[entry_i]["t"], btc_ts, btc_1h_ret),
                    }
                    if bars[entry_i]["t"] < split_t:
                        is_trades.append(rec)
                    else:
                        oos_trades.append(rec)
                        reasons[reason] += 1
                    i = exit_i + 6
                else:
                    i += 1

        is_trades.sort(key=lambda x: x["ts"])
        oos_trades.sort(key=lambda x: x["ts"])
        results.append(
            {
                "policy": pol,
                "is_30": _summarize(is_trades, 30.0),
                "oos_30": _summarize(oos_trades, 30.0),
                "oos_40": _summarize(oos_trades, 40.0),
                "oos_10": _summarize(oos_trades, 10.0),
                "oos_btc_up": _summarize([t for t in oos_trades if t["regime"] == "BTC_UP"], 30.0),
                "oos_btc_dn": _summarize([t for t in oos_trades if t["regime"] == "BTC_DOWN"], 30.0),
                "reasons": dict(reasons),
            }
        )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# M5 Squeeze (V3_SQUEEZE_STOCH_CROSS) — 90 Günlük Çıkış Politikası Karşılaştırması",
        "",
        f"- **Veri:** PostgreSQL `historical_candles` (5m), {len(bars_by_sym)} sembol",
        f"- **Pencere:** {datetime.fromtimestamp(min_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} → {datetime.fromtimestamp(max_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- **IS / OOS (%60 / %40):** Split = {datetime.fromtimestamp(split_t, tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "## IS & OOS Karşılaştırma Tablosu",
        "",
        "| Çıkış Politikası | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(results, key=lambda x: x["oos_30"]["net_bps"], reverse=True):
        i3, o3, o4, o1 = r["is_30"], r["oos_30"], r["oos_40"], r["oos_10"]
        lines.append(
            f"| {r['policy']} | {i3['n']} | {i3['net_bps']:+.1f} | {o3['n']} | {o3['wr']:.1f}% | "
            f"{o3['net_bps']:+.1f} | {o4['net_bps']:+.1f} | {o1['net_bps']:+.1f} | {o3['pf']:.2f} | {o3['max_dd_pct']:.1f}% |"
        )

    lines.extend(
        [
            "",
            "## OOS BTC Rejim Kırılımı ve Çıkış Nedenleri (30 bps)",
            "",
            "| Çıkış Politikası | BTC_UP N | BTC_UP Net | BTC_DOWN N | BTC_DOWN Net | Çıkış Dağılımı |",
            "|---|---:|---:|---:|---:|---|",
        ]
    )
    for r in results:
        bu, bd = r["oos_btc_up"], r["oos_btc_dn"]
        reason_str = ", ".join(f"{k}:{v}" for k, v in sorted(r["reasons"].items())) or "—"
        lines.append(
            f"| {r['policy']} | {bu['n']} | {bu['net_bps']:+.1f} | {bd['n']} | {bd['net_bps']:+.1f} | {reason_str} |"
        )

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines))
    print(f"\nTam rapor yazıldı: {OUT_MD}")


if __name__ == "__main__":
    main()
