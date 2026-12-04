"""Kalan Sunucu Tabloları Madenciliği:
- trades (1.382): strategy bazlı gerçek PnL
- ma_buy_signals (4.238): rules & timeframe bazlı +15dk gerçek getiri
- macd_monitor_alerts (1.250): kind & score bazlı +15dk / +30dk getiri
- large_move_paper (289) & combined_paper_trades (242) & chat_predictions (652)
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import psycopg

ROOT = Path(r"d:\PROJELLER\sclpragnt\backend")
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "remaining_tables_mining.md"


def _load_db_url() -> str:
    for l in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found")


def main() -> None:
    db_url = _load_db_url()
    lines = ["# Kalan Sunucu Tabloları Madenciliği", ""]

    with psycopg.connect(db_url, connect_timeout=15) as conn:
        # 1) trades
        tr_rows = conn.execute(
            """
            SELECT strategy, COUNT(*),
                   ROUND(AVG(CASE WHEN pnl_pct > 0 THEN 100.0 ELSE 0.0 END)::numeric, 1),
                   ROUND(AVG(pnl_pct * 100.0)::numeric, 1),
                   ROUND(SUM(pnl)::numeric, 1)
            FROM trades
            WHERE pnl_pct IS NOT NULL
            GROUP BY strategy
            ORDER BY SUM(pnl) DESC
            """
        ).fetchall()
        lines.append("## 1. `trades` Tablosu — Strateji Bazlı Performans")
        lines.append("")
        lines.append("| Strateji | N | WR% | Ort Net (bps) | Toplam TRY |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for st, n, wr, bps, p_try in tr_rows:
            lines.append(f"| {st or 'NA'} | {n:,} | {wr}% | {float(bps):+.1f} | {float(p_try):+.1f} ₺ |")
        lines.append("")

        # 2) ma_buy_signals
        ma_rows = conn.execute(
            """
            SELECT rules, timeframe, COUNT(*),
                   ROUND(AVG(CASE WHEN close_15m_pct > 0.30 THEN 100.0 ELSE 0.0 END)::numeric, 1),
                   ROUND(AVG((close_15m_pct - 0.30) * 100.0)::numeric, 1),
                   ROUND(AVG(max_rise_15m_pct)::numeric, 2)
            FROM ma_buy_signals
            WHERE close_15m_pct IS NOT NULL
            GROUP BY rules, timeframe
            HAVING COUNT(*) >= 10
            ORDER BY AVG(close_15m_pct) DESC
            """
        ).fetchall()
        lines.append("## 2. `ma_buy_signals` (4.2k) — 15dk Net Getiri (30 bps Düşülmüş)")
        lines.append("")
        lines.append("| Kural | TF | N | Net>0% | Ort 15dk Net (bps) | Ort Tepe15m% |")
        lines.append("| --- | --- | ---: | ---: | ---: | ---: |")
        for rl, tf, n, wr, bps, rise in ma_rows:
            lines.append(f"| {rl} | {tf} | {n:,} | {wr}% | {float(bps or 0):+.1f} | {float(rise or 0):.2f}% |")
        lines.append("")

        # 3) macd_monitor_alerts
        macd_rows = conn.execute(
            """
            SELECT kind, COUNT(*),
                   ROUND(AVG(CASE WHEN outcome_15m_pct > 0.30 THEN 100.0 ELSE 0.0 END)::numeric, 1),
                   ROUND(AVG((outcome_15m_pct - 0.30) * 100.0)::numeric, 1),
                   ROUND(AVG((outcome_30m_pct - 0.30) * 100.0)::numeric, 1),
                   ROUND(AVG(mfe_pct)::numeric, 2)
            FROM macd_monitor_alerts
            WHERE outcome_15m_pct IS NOT NULL
            GROUP BY kind
            ORDER BY COUNT(*) DESC
            """
        ).fetchall()
        lines.append("## 3. `macd_monitor_alerts` — 15dk & 30dk Net Getiri (30 bps Düşülmüş)")
        lines.append("")
        lines.append("| Tür (`kind`) | N | 15dk Net>0% | 15dk Net (bps) | 30dk Net (bps) | Ort MFE% |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
        for knd, n, wr, bps15, bps30, mfe in macd_rows:
            lines.append(
                f"| {knd} | {n:,} | {wr}% | {float(bps15 or 0):+.1f} | {float(bps30 or 0):+.1f} | {float(mfe or 0):.2f}% |"
            )
        lines.append("")

        # 4) combined_paper_trades & large_move_paper
        lm = conn.execute(
            "SELECT COUNT(*), ROUND(AVG(CASE WHEN net_pnl_pct > 0 THEN 100.0 ELSE 0.0 END)::numeric, 1), "
            "ROUND(AVG(net_pnl_pct * 100.0)::numeric, 1), ROUND(SUM(net_pnl_try)::numeric, 1) "
            "FROM large_move_paper WHERE net_pnl_pct IS NOT NULL"
        ).fetchone()
        cp = conn.execute(
            "SELECT COUNT(*), ROUND(AVG(CASE WHEN pnl_pct > 0 THEN 100.0 ELSE 0.0 END)::numeric, 1), "
            "ROUND(AVG(pnl_pct * 100.0)::numeric, 1), ROUND(SUM(pnl)::numeric, 1) "
            "FROM combined_paper_trades WHERE pnl_pct IS NOT NULL"
        ).fetchone()
        lines.append("## 4. Diğer İzole Paper Defterleri")
        lines.append("")
        lines.append(
            f"- `large_move_paper`: N={lm[0]}, WR={lm[1]}%, Ort={float(lm[2] or 0):+.1f} bps, Toplam={float(lm[3] or 0):+.1f} ₺"
        )
        lines.append(
            f"- `combined_paper_trades`: N={cp[0]}, WR={cp[1]}%, Ort={float(cp[2] or 0):+.1f} bps, Toplam={float(cp[3] or 0):+.1f} ₺"
        )
        lines.append("")

    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH}")


if __name__ == "__main__":
    main()
