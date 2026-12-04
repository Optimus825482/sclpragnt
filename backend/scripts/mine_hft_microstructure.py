"""Aşama 2: Mikro-Yapı Madenciliği (hft_minute_features 555k + auto_paper_trades + exit_signal_log)."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import psycopg

ROOT = Path(r"d:\PROJELLER\sclpragnt\backend")
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "hft_microstructure_mining.md"


def _load_db_url() -> str:
    for l in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found")


def _b_buy_ratio(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < 0.40:
        return "<40%"
    if v < 0.50:
        return "40-50%"
    if v < 0.60:
        return "50-60%"
    if v < 0.70:
        return "60-70%"
    return "70%+"


def _b_imb(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < -0.20:
        return "<-0.20"
    if v < 0.0:
        return "-0.20..0"
    if v < 0.25:
        return "0..+0.25"
    return "+0.25+"


def _agg_trades(rows: list[tuple]) -> dict:
    grp = defaultdict(list)
    for k, net in rows:
        grp[k].append(float(net))
    out = {}
    for k, vals in grp.items():
        n = len(vals)
        wr = sum(1 for x in vals if x > 0) / n * 100.0
        avg_bps = sum(vals) / n * 100.0
        out[k] = {"n": n, "wr": round(wr, 1), "avg_bps": round(avg_bps, 1)}
    return out


def main() -> None:
    db_url = _load_db_url()
    with psycopg.connect(db_url, connect_timeout=15) as conn:
        # 1) auto_paper_trades joined with hft_minute_features at entry minute
        trade_rows = conn.execute(
            """
            SELECT t.entry_time, t.symbol, t.pnl_pct, t.exit_reason,
                   h.buy_ratio, h.depth_imbalance, h.cvd, h.big_net, h.qv
            FROM auto_paper_trades t
            JOIN hft_minute_features h
              ON h.symbol = t.symbol
             AND h.minute_ts = FLOOR(t.entry_time / 60.0)::bigint
            WHERE t.pnl_pct IS NOT NULL AND t.entry_time IS NOT NULL
            ORDER BY t.entry_time ASC
            """
        ).fetchall()

        # 2) exit_signal_log outcome breakdown
        exit_rows = conn.execute(
            """
            SELECT decision, outcome, COUNT(*), ROUND(AVG(followup_pct)::numeric, 3),
                   ROUND(AVG(dd_pct)::numeric, 3), ROUND(AVG(depth_imbalance)::numeric, 3)
            FROM exit_signal_log
            WHERE outcome IS NOT NULL AND outcome <> '-'
            GROUP BY decision, outcome
            ORDER BY COUNT(*) DESC
            """
        ).fetchall()

        total_trades = conn.execute("SELECT COUNT(*) FROM auto_paper_trades WHERE pnl_pct IS NOT NULL").fetchone()[0]

    split = int(len(trade_rows) * 0.6)
    tr_is, tr_oos = trade_rows[:split], trade_rows[split:]

    lines = [
        "# HFT Mikro-Yapı Madenciliği (`hft_minute_features` + `auto_paper_trades` + `exit_signal_log`)",
        "",
        f"- Toplam kapalı `auto_paper_trades`: **{total_trades:,}** | HFT dakikasıyla eşleşen: **{len(trade_rows):,}** (IS: {len(tr_is):,}, OOS: {len(tr_oos):,})",
        "",
    ]

    def add_sec(title: str, fn) -> None:
        is_m = _agg_trades([(fn(r), r[2]) for r in tr_is])
        oos_m = _agg_trades([(fn(r), r[2]) for r in tr_oos])
        lines.append(f"## {title}")
        lines.append("")
        lines.append("| Bant | IS N | IS WR% | IS Ort (bps) | OOS N | OOS WR% | OOS Ort (bps) |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for k in sorted(set(is_m) | set(oos_m), key=lambda x: oos_m.get(x, {}).get("avg_bps", -9999), reverse=True):
            a = is_m.get(k, {"n": 0, "wr": 0, "avg_bps": 0})
            b = oos_m.get(k, {"n": 0, "wr": 0, "avg_bps": 0})
            lines.append(
                f"| {k} | {a['n']:,} | {a['wr']}% | {a['avg_bps']:+.1f} | "
                f"{b['n']:,} | {b['wr']}% | {b['avg_bps']:+.1f} |"
            )
        lines.append("")

    add_sec("1. Giriş Anı Alıcı Oranı (`buy_ratio`)", lambda r: _b_buy_ratio(r[4]))
    add_sec("2. Giriş Anı Emir Defteri Dengesi (`depth_imbalance`)", lambda r: _b_imb(r[5]))
    add_sec("3. Giriş Anı CVD Yönü", lambda r: "CVD>0" if (r[6] or 0) > 0 else "CVD<=0")
    add_sec("4. Giriş Anı Balina Net Akış (`big_net`)", lambda r: "BIG>0" if (r[7] or 0) > 0 else "BIG<=0")

    lines.append("## 5. `exit_signal_log` Gerçekleşen Çıkış İsabeti (15dk Sonrası)")
    lines.append("")
    lines.append("| Karar | Sonuç | Adet | Ort 15dk% | Ort DD% | Ort Defter |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: |")
    for dec, outc, cnt, avg_f, avg_dd, avg_imb in exit_rows:
        lines.append(f"| {dec} | {outc} | {cnt:,} | {avg_f or 0:+.3f}% | {avg_dd or 0:.2f}% | {avg_imb or 0:+.2f} |")
    lines.append("")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
