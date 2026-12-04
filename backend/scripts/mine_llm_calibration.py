"""Aşama 3: LLM İsabet Kalibrasyonu (chart_forecasts 20k + llm_forecasts 2.3k)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import psycopg

ROOT = Path(r"d:\PROJELLER\sclpragnt\backend")
ENV_PATH = ROOT / ".env"
REPORT_PATH = ROOT / "reports" / "llm_calibration_mining.md"


def _load_db_url() -> str:
    for l in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL not found")


def _b_prob(v: float | None) -> str:
    if v is None:
        return "NA"
    if v < 0.55:
        return "<55%"
    if v < 0.70:
        return "55-70%"
    if v < 0.85:
        return "70-85%"
    return "85%+"


def _agg(rows: list[tuple]) -> dict:
    grp = defaultdict(list)
    for k, ok, ret in rows:
        grp[str(k)].append((bool(ok), float(ret or 0.0)))
    out = {}
    for k, vals in grp.items():
        n = len(vals)
        acc = sum(1 for x in vals if x[0]) / n * 100.0
        avg_ret = sum(x[1] for x in vals) / n
        out[k] = {"n": n, "acc": round(acc, 1), "avg_ret": round(avg_ret, 2)}
    return out


def main() -> None:
    db_url = _load_db_url()
    with psycopg.connect(db_url, connect_timeout=15) as conn:
        cf_rows = conn.execute(
            """
            SELECT created_at, timeframe, horizon_minutes, hit_probability,
                   direction_correct, outcome_return_pct
            FROM chart_forecasts
            WHERE direction_correct IS NOT NULL AND created_at IS NOT NULL
            ORDER BY created_at ASC
            """
        ).fetchall()

        lf_rows = conn.execute(
            """
            SELECT created_at, direction, confidence, regime,
                   direction_correct, outcome_return_pct
            FROM llm_forecasts
            WHERE direction_correct IS NOT NULL AND created_at IS NOT NULL
            ORDER BY created_at ASC
            """
        ).fetchall()

    lines = [
        "# LLM & Tahmin İsabet Kalibrasyonu (`chart_forecasts` + `llm_forecasts`)",
        "",
        f"- `chart_forecasts` (sonuçlu): **{len(cf_rows):,}**",
        f"- `llm_forecasts` (sonuçlu): **{len(lf_rows):,}**",
        "",
    ]

    if cf_rows:
        sp = int(len(cf_rows) * 0.6)
        cf_is, cf_oos = cf_rows[:sp], cf_rows[sp:]

        def add_cf(title: str, fn) -> None:
            is_m = _agg([(fn(r), r[4], r[5]) for r in cf_is])
            oos_m = _agg([(fn(r), r[4], r[5]) for r in cf_oos])
            lines.append(f"## {title}")
            lines.append("")
            lines.append("| Grup | IS N | IS İsabet% | IS Ort% | OOS N | OOS İsabet% | OOS Ort% |")
            lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
            for k in sorted(set(is_m) | set(oos_m), key=lambda x: oos_m.get(x, {}).get("acc", -1), reverse=True):
                a = is_m.get(k, {"n": 0, "acc": 0, "avg_ret": 0})
                b = oos_m.get(k, {"n": 0, "acc": 0, "avg_ret": 0})
                lines.append(
                    f"| {k} | {a['n']:,} | {a['acc']}% | {a['avg_ret']:+.2f}% | "
                    f"{b['n']:,} | {b['acc']}% | {b['avg_ret']:+.2f}% |"
                )
            lines.append("")

        add_cf("1. `chart_forecasts` — Timeframe & Horizon", lambda r: f"{r[1]} / {r[2]}dk")
        add_cf("2. `chart_forecasts` — Güven Bandı (`hit_probability`)", lambda r: _b_prob(r[3]))

    if lf_rows:
        sp2 = int(len(lf_rows) * 0.6)
        lf_is, lf_oos = lf_rows[:sp2], lf_rows[sp2:]

        def add_lf(title: str, fn) -> None:
            is_m = _agg([(fn(r), r[4], r[5]) for r in lf_is])
            oos_m = _agg([(fn(r), r[4], r[5]) for r in lf_oos])
            lines.append(f"## {title}")
            lines.append("")
            lines.append("| Grup | IS N | IS İsabet% | IS Ort% | OOS N | OOS İsabet% | OOS Ort% |")
            lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
            for k in sorted(set(is_m) | set(oos_m), key=lambda x: oos_m.get(x, {}).get("acc", -1), reverse=True):
                a = is_m.get(k, {"n": 0, "acc": 0, "avg_ret": 0})
                b = oos_m.get(k, {"n": 0, "acc": 0, "avg_ret": 0})
                lines.append(
                    f"| {k} | {a['n']:,} | {a['acc']}% | {a['avg_ret']:+.2f}% | "
                    f"{b['n']:,} | {b['acc']}% | {b['avg_ret']:+.2f}% |"
                )
            lines.append("")

        add_lf("3. `llm_forecasts` — Yön (`direction`)", lambda r: r[1] or "NA")
        add_lf("4. `llm_forecasts` — Güven (`confidence`)", lambda r: _b_prob(r[2]))
        add_lf("5. `llm_forecasts` — Rejim (`regime`)", lambda r: r[3] or "NA")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {REPORT_PATH} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
