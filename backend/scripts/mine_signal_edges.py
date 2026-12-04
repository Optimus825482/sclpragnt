"""166k / 287k Sinyal Madenciliği: velocity_candidates + unified_candidate_outcomes.

Chronological IS (%60) vs OOS (%40) ayrımıyla:
  - Saat (TR UTC+3) bazlı getiri
  - ATR%, Hacim Oranı, Skor bantları
  - Unified kaynak ve rejim kombinasyonları
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "signal_mining_report.md"


def _load_db_url() -> str:
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found in backend/.env")


def _bucket_atr(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < 0.5:
        return "<0.5%"
    if v < 1.0:
        return "0.5-1.0%"
    if v < 2.0:
        return "1.0-2.0%"
    if v < 3.5:
        return "2.0-3.5%"
    return "3.5%+"


def _bucket_vr(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < 1.2:
        return "<1.2x"
    if v < 2.0:
        return "1.2-2.0x"
    if v < 4.0:
        return "2.0-4.0x"
    return "4.0x+"


def _bucket_score(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < 60:
        return "<60"
    if v < 70:
        return "60-70"
    if v < 80:
        return "70-80"
    if v < 90:
        return "80-90"
    return "90+"


def _hour_tr(ts: float | None) -> str:
    if not ts:
        return "NA"
    dt = datetime.fromtimestamp(float(ts), tz=timezone(timedelta(hours=3)))
    return f"{dt.hour:02d}:00"


def _agg_vel(rows: list[tuple]) -> dict:
    groups: dict[str, list[tuple[float, float, bool]]] = defaultdict(list)
    for key, net_pct, mfe_pct, touched in rows:
        groups[str(key)].append((float(net_pct), float(mfe_pct or 0.0), bool(touched)))
    out = {}
    for k, vals in groups.items():
        n = len(vals)
        avg_net = sum(x[0] for x in vals) / n
        avg_mfe = sum(x[1] for x in vals) / n
        wr = sum(1 for x in vals if x[0] > 0) / n * 100.0
        touch_r = sum(1 for x in vals if x[2]) / n * 100.0
        out[k] = {
            "n": n,
            "wr_pct": round(wr, 1),
            "touch_pct": round(touch_r, 1),
            "avg_net_bps": round(avg_net * 100.0, 1),
            "avg_mfe_pct": round(avg_mfe, 2),
        }
    return out


def _agg_uni(rows: list[tuple]) -> dict:
    groups: dict[str, list[tuple[float, float, bool]]] = defaultdict(list)
    for key, mfe, mae, hit in rows:
        groups[str(key)].append((float(mfe or 0.0), float(mae or 0.0), bool(hit)))
    out = {}
    for k, vals in groups.items():
        n = len(vals)
        hit_r = sum(1 for x in vals if x[2]) / n * 100.0
        avg_mfe = sum(x[0] for x in vals) / n
        avg_mae = sum(x[1] for x in vals) / n
        edge = avg_mfe - abs(avg_mae)
        out[k] = {
            "n": n,
            "hit_pct": round(hit_r, 1),
            "avg_mfe": round(avg_mfe, 2),
            "avg_mae": round(avg_mae, 2),
            "mfe_minus_mae": round(edge, 2),
        }
    return out


def main() -> None:
    db_url = _load_db_url()
    with psycopg.connect(db_url, connect_timeout=15) as conn:
        vel_rows = conn.execute(
            """
            SELECT created_at, atr_pct, volume_ratio, velocity_score, passes,
                   net_pct, mfe_pct, touched_target
            FROM velocity_candidates
            WHERE net_pct IS NOT NULL AND created_at IS NOT NULL
            ORDER BY created_at ASC
            """
        ).fetchall()

        uni_rows = conn.execute(
            """
            SELECT detected_at, sources, regime_badge, scan_score,
                   mfe_pct, mae_pct, hit
            FROM unified_candidate_outcomes
            WHERE hit IS NOT NULL AND detected_at IS NOT NULL
            ORDER BY detected_at ASC
            """
        ).fetchall()

    split_v = int(len(vel_rows) * 0.6)
    vel_is, vel_oos = vel_rows[:split_v], vel_rows[split_v:]

    split_u = int(len(uni_rows) * 0.6)
    uni_is, uni_oos = uni_rows[:split_u], uni_rows[split_u:]

    lines: list[str] = []
    lines.append("# Sinyal Madenciliği Raporu (`velocity_candidates` + `unified_candidate_outcomes`)")
    lines.append("")
    lines.append(
        f"- `velocity_candidates` (sonuçlu): **{len(vel_rows):,}** (IS: {len(vel_is):,}, OOS: {len(vel_oos):,})"
    )
    lines.append(
        f"- `unified_candidate_outcomes` (sonuçlu): **{len(uni_rows):,}** (IS: {len(uni_is):,}, OOS: {len(uni_oos):,})"
    )
    lines.append("")

    def add_vel_section(title: str, fn) -> None:
        is_m = _agg_vel([(fn(r), r[5], r[6], r[7]) for r in vel_is])
        oos_m = _agg_vel([(fn(r), r[5], r[6], r[7]) for r in vel_oos])
        lines.append(f"## {title}")
        lines.append("")
        lines.append("| Grup | IS N | IS WR% | IS Net (bps) | OOS N | OOS WR% | OOS Net (bps) | OOS MFE% |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        keys = sorted(set(is_m) | set(oos_m), key=lambda k: oos_m.get(k, {}).get("avg_net_bps", -9999), reverse=True)
        for k in keys:
            a = is_m.get(k, {"n": 0, "wr_pct": 0, "avg_net_bps": 0})
            b = oos_m.get(k, {"n": 0, "wr_pct": 0, "avg_net_bps": 0, "avg_mfe_pct": 0})
            lines.append(
                f"| {k} | {a['n']:,} | {a['wr_pct']}% | {a['avg_net_bps']:+.1f} | "
                f"{b['n']:,} | {b['wr_pct']}% | {b['avg_net_bps']:+.1f} | {b['avg_mfe_pct']:.2f}% |"
            )
        lines.append("")

    add_vel_section("1. `passes` Kapısı (Geçen vs Elenen)", lambda r: "PASS" if r[4] else "FAIL")
    add_vel_section("2. ATR% Bantları", lambda r: _bucket_atr(r[1]))
    add_vel_section("3. Hacim Oranı Bantları", lambda r: _bucket_vr(r[2]))
    add_vel_section("4. Velocity Skor Bantları", lambda r: _bucket_score(r[3]))
    add_vel_section("5. Saat Dilimi (TR UTC+3)", lambda r: _hour_tr(r[0]))

    def add_uni_section(title: str, fn, min_n: int = 30) -> None:
        is_m = _agg_uni([(fn(r), r[4], r[5], r[6]) for r in uni_is])
        oos_m = _agg_uni([(fn(r), r[4], r[5], r[6]) for r in uni_oos])
        lines.append(f"## {title}")
        lines.append("")
        lines.append("| Grup | IS N | IS Hit% | IS MFE-MAE | OOS N | OOS Hit% | OOS MFE% | OOS MAE% | OOS MFE-MAE |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        keys = sorted(
            (
                k
                for k in set(is_m) | set(oos_m)
                if (is_m.get(k, {}).get("n", 0) + oos_m.get(k, {}).get("n", 0)) >= min_n
            ),
            key=lambda k: oos_m.get(k, {}).get("hit_pct", -1),
            reverse=True,
        )[:20]
        for k in keys:
            a = is_m.get(k, {"n": 0, "hit_pct": 0, "mfe_minus_mae": 0})
            b = oos_m.get(k, {"n": 0, "hit_pct": 0, "avg_mfe": 0, "avg_mae": 0, "mfe_minus_mae": 0})
            lines.append(
                f"| {k} | {a['n']:,} | {a['hit_pct']}% | {a['mfe_minus_mae']:+.2f} | "
                f"{b['n']:,} | {b['hit_pct']}% | {b['avg_mfe']:.2f}% | {b['avg_mae']:.2f}% | {b['mfe_minus_mae']:+.2f} |"
            )
        lines.append("")

    def _norm_src(s: str | None) -> str:
        if not s:
            return "NA"
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return "+".join(sorted(str(x) for x in parsed))
        except Exception:
            pass
        return str(s)

    add_uni_section("6. Unified Kaynak Birleşimleri (En Az 30 Örnek)", lambda r: _norm_src(r[1]), min_n=30)
    add_uni_section("7. Rejim Rozeti (`regime_badge`)", lambda r: r[2] or "NA", min_n=20)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
