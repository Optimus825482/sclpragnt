"""Derin Çok-Boyutlu Sinyal Madenciliği:
1) auto_paper_trades (2.8k kapalı işlem): exit_reason, tutma süresi, sembol bazlı kâr/zarar
2) velocity_candidates (286k): ATR x Hacim x ret3_pct (kovalama tuzağı) kombinasyonları
3) hft_minute_features (555k) x historical_candles (1m): gerçek 5dk/15dk ileri getiri
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import psycopg

ROOT = Path(r"d:\PROJELLER\sclpragnt\backend")
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "deep_signal_mining_report.md"


def _load_db_url() -> str:
    for l in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found")


def _b_hold(sec: float | None) -> str:
    if sec is None or sec < 0:
        return "NA"
    m = sec / 60.0
    if m < 5:
        return "<5dk"
    if m < 15:
        return "5-15dk"
    if m < 60:
        return "15-60dk"
    if m < 240:
        return "1-4s"
    return "4s+"


def _b_ret3(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < 0:
        return "<0%"
    if v < 1.0:
        return "0-1%"
    if v < 2.5:
        return "1-2.5%"
    return "2.5%+"


def main() -> None:
    db_url = _load_db_url()
    lines = ["# Derin Çok-Boyutlu Sinyal Madenciliği Raporu", ""]

    with psycopg.connect(db_url, connect_timeout=20) as conn:
        # 1) auto_paper_trades (2.8k)
        ap_rows = conn.execute(
            """
            SELECT entry_time, exit_time, symbol, pnl_pct, pnl, exit_reason,
                   notification_score, max_favorable_pct, max_adverse_pct
            FROM auto_paper_trades
            WHERE pnl_pct IS NOT NULL AND entry_time IS NOT NULL
            ORDER BY entry_time ASC
            """
        ).fetchall()

        sp_ap = int(len(ap_rows) * 0.6)
        ap_is, ap_oos = ap_rows[:sp_ap], ap_rows[sp_ap:]
        lines.append(
            f"## 1. `auto_paper_trades` Gerçek İşlem Anatomisi (N={len(ap_rows):,}, IS={len(ap_is):,}, OOS={len(ap_oos):,})"
        )
        lines.append("")

        def add_ap_table(title: str, fn, min_n: int = 10, limit: int = 15) -> None:
            def agg(sub):
                g = defaultdict(list)
                for r in sub:
                    g[str(fn(r))].append((float(r[3]), float(r[4] or 0.0)))
                return {
                    k: (
                        len(v),
                        sum(1 for x in v if x[0] > 0) / len(v) * 100.0,
                        sum(x[0] for x in v) / len(v) * 100.0,
                        sum(x[1] for x in v),
                    )
                    for k, v in g.items()
                }

            m_is, m_oos = agg(ap_is), agg(ap_oos)
            lines.append(f"### {title}")
            lines.append("")
            lines.append("| Grup | IS N | IS WR% | IS Ort (bps) | OOS N | OOS WR% | OOS Ort (bps) | Toplam TRY |")
            lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
            keys = sorted(
                (k for k in set(m_is) | set(m_oos) if (m_is.get(k, (0,))[0] + m_oos.get(k, (0,))[0]) >= min_n),
                key=lambda k: m_oos.get(k, (0, 0, -9999, 0))[2],
                reverse=True,
            )[:limit]
            for k in keys:
                a = m_is.get(k, (0, 0.0, 0.0, 0.0))
                b = m_oos.get(k, (0, 0.0, 0.0, 0.0))
                lines.append(
                    f"| {k} | {a[0]:,} | {a[1]:.1f}% | {a[2]:+.1f} | {b[0]:,} | {b[1]:.1f}% | {b[2]:+.1f} | {a[3] + b[3]:+.1f} ₺ |"
                )
            lines.append("")

        add_ap_table("1a. Çıkış Nedenine Göre (`exit_reason`)", lambda r: r[5] or "NA", min_n=10)
        add_ap_table("1b. Tutma Süresine Göre", lambda r: _b_hold((r[1] - r[0]) if r[1] and r[0] else None), min_n=10)
        add_ap_table("1c. En İyi Semboller (N ≥ 15)", lambda r: r[2], min_n=15, limit=10)

        # Worst symbols
        g_sym = defaultdict(list)
        for r in ap_rows:
            g_sym[r[2]].append((float(r[3]), float(r[4] or 0.0)))
        worst_syms = sorted(
            (
                (
                    k,
                    len(v),
                    sum(1 for x in v if x[0] > 0) / len(v) * 100.0,
                    sum(x[0] for x in v) / len(v) * 100.0,
                    sum(x[1] for x in v),
                )
                for k, v in g_sym.items()
                if len(v) >= 15
            ),
            key=lambda x: x[3],
        )[:10]
        lines.append("### 1d. En Çok Kaybettiren Semboller (N ≥ 15)")
        lines.append("")
        lines.append("| Sembol | N | WR% | Ort (bps) | Toplam TRY |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for k, n, wr, bps, try_p in worst_syms:
            lines.append(f"| {k} | {n:,} | {wr:.1f}% | {bps:+.1f} | {try_p:+.1f} ₺ |")
        lines.append("")

        # 2) velocity_candidates multi-factor: ATR >= 1.0 x VR x ret3
        vel_rows = conn.execute(
            """
            SELECT created_at, atr_pct, volume_ratio, ret3_pct, net_pct
            FROM velocity_candidates
            WHERE net_pct IS NOT NULL AND created_at IS NOT NULL
              AND atr_pct IS NOT NULL AND volume_ratio IS NOT NULL AND ret3_pct IS NOT NULL
            ORDER BY created_at ASC
            """
        ).fetchall()
        sp_v = int(len(vel_rows) * 0.6)
        v_is, v_oos = vel_rows[:sp_v], vel_rows[sp_v:]

        def v_combo(r):
            atr_b = "ATR>=1%" if r[1] >= 1.0 else "ATR<1%"
            vr_b = "VR>=2x" if r[2] >= 2.0 else "VR<2x"
            ret_b = f"ret3:{_b_ret3(r[3])}"
            return f"{atr_b} | {vr_b} | {ret_b}"

        def agg_v(sub):
            g = defaultdict(list)
            for r in sub:
                g[v_combo(r)].append(float(r[4]))
            return {
                k: (len(v), sum(1 for x in v if x > 0) / len(v) * 100.0, sum(v) / len(v) * 100.0) for k, v in g.items()
            }

        mv_is, mv_oos = agg_v(v_is), agg_v(v_oos)
        lines.append(f"## 2. `velocity_candidates` Çok-Boyutlu Matris (`ATR × Hacim × ret3`, N={len(vel_rows):,})")
        lines.append("")
        lines.append("| Kombinasyon | IS N | IS WR% | IS Net (bps) | OOS N | OOS WR% | OOS Net (bps) |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for k in sorted(set(mv_is) | set(mv_oos), key=lambda x: mv_oos.get(x, (0, 0, -9999))[2], reverse=True):
            a = mv_is.get(k, (0, 0.0, 0.0))
            b = mv_oos.get(k, (0, 0.0, 0.0))
            if a[0] + b[0] < 100:
                continue
            lines.append(f"| {k} | {a[0]:,} | {a[1]:.1f}% | {a[2]:+.1f} | {b[0]:,} | {b[1]:.1f}% | {b[2]:+.1f} |")
        lines.append("")

        # 3) hft_minute_features (555k) x historical_candles (1m -> +15m return)
        # Fast SQL aggregation on recent matched 1m candles
        hft_agg = conn.execute(
            """
            WITH hft_fwd AS (
                SELECT h.symbol, h.minute_ts, h.buy_ratio, h.depth_imbalance, h.cvd, h.big_net,
                       c0.close AS p0, c15.close AS p15
                FROM hft_minute_features h
                JOIN historical_candles c0
                  ON c0.symbol = h.symbol AND c0.timeframe = '1m'
                 AND c0.open_time = (h.minute_ts * 60000)
                JOIN historical_candles c15
                  ON c15.symbol = h.symbol AND c15.timeframe = '1m'
                 AND c15.open_time = ((h.minute_ts + 15) * 60000)
                WHERE c0.close > 0 AND c15.close > 0
                  AND h.buy_ratio IS NOT NULL AND h.depth_imbalance IS NOT NULL
            )
            SELECT
                CASE
                    WHEN buy_ratio >= 0.65 AND depth_imbalance >= 0.20 AND big_net > 0 THEN 'GUCLU_ALIM_VE_BALINA'
                    WHEN buy_ratio >= 0.60 AND depth_imbalance >= 0.15 THEN 'ALICI_BASKISI_POZITIF'
                    WHEN buy_ratio < 0.40 AND depth_imbalance < -0.15 THEN 'SATICI_BASKISI_NEGATIF'
                    WHEN buy_ratio >= 0.65 AND depth_imbalance < -0.20 THEN 'ALIS_AMA_SATIS_DUVARI'
                    ELSE 'NOTR_DIGER'
                END AS bucket,
                COUNT(*) AS n,
                ROUND((AVG((p15 / p0 - 1.0) * 10000.0))::numeric, 1) AS avg_15m_bps,
                ROUND((AVG(CASE WHEN p15 > p0 THEN 100.0 ELSE 0.0 END))::numeric, 1) AS up_15m_pct
            FROM hft_fwd
            GROUP BY 1
            ORDER BY avg_15m_bps DESC
            """
        ).fetchall()

        lines.append("## 3. 555k HFT Dakika × 49M Mum (`+15dk` Gerçek İleri Getiri)")
        lines.append("")
        lines.append("| Mikro-Yapı Rejimi | Eşleşen Dakika | +15dk Yön Yukarı% | +15dk Ort Getiri (bps) |")
        lines.append("| --- | ---: | ---: | ---: |")
        for bkt, n, bps, up in hft_agg:
            lines.append(f"| {bkt} | {n:,} | {up}% | {float(bps):+.1f} |")
        lines.append("")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
