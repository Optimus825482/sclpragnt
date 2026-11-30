#!/usr/bin/env python
"""Tarama motorlarının geriye dönük başarı ölçümü (SALT OKUNUR).

NEDEN: sistemde 48 arka plan döngüsü var; hangisinin gerçekten işe yaradığı
ölçülmüyordu. Şans eseri iyi görünen bir motor, ölçülmediği sürece maliyettir.

NE YAPAR: DB'de ZATEN biriken sonuç kolonlarını okur (yeniden hesap yapmaz,
hiçbir tabloya yazmaz):

  * `auto_paper_trades`            → gerçek paper K/Z, çıkış nedeni dağılımı
  * `unified_candidate_outcomes`   → `sources` alanına göre MOTOR MOTOR
                                     isabet oranı, MFE/MAE, hedefe göre lift
  * `macd_monitor_alerts`          → jump/early bazında 5/15/30 dk getiri
  * `ma_buy_signals`               → 5/10/15 dk maksimum yükseliş/düşüş
  * `rising_alerts`                → bildirime dönüşme oranı
  * `signal_eta_samples`           → kaynak bazında isabet / ön-MAE
  * `monitoring_notifications`     → mod bazında bildirim/push oranı

KULLANIM:
    python scripts/scan_engine_scorecard.py                  # son 90 gün
    python scripts/scan_engine_scorecard.py --days 365
    python scripts/scan_engine_scorecard.py --json           # sadece JSON
    python scripts/scan_engine_scorecard.py --out reports/

ÇIKTI: `reports/scan_engine_scorecard.md`, `..._engines.csv`, `..._paper.csv`

ÖNEMLİ YORUM NOTU: küçük örneklemde isabet oranı gürültüdür; bu yüzden her
satırda n ve %95 Wilson güven aralığı yazılır. n < 20 satırlar "ölçülemez"
sayılmalıdır.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

MIN_SAMPLE = 20  # altında güven aralığı çok geniş → "ölçülemez"


def connect():
    url = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    if not url:
        # Uygulamanın kendi ayar yükleyicisi (Coolify/container ortamında env zaten dolu).
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from dotenv import load_dotenv

            load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        except Exception:
            pass
        url = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    if not url:
        sys.exit("DATABASE_URL tanımlı değil")
    import psycopg

    return psycopg.connect(url)


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """%95 Wilson aralığı — küçük n'de normal yaklaşımdan doğru."""
    if n <= 0:
        return (0.0, 0.0)
    p = hits / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d
    return (max(0.0, centre - half) * 100, min(1.0, centre + half) * 100)


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


def _fmt(v, unit="", nd=2):
    return "—" if v is None else f"{v:.{nd}f}{unit}"


# --------------------------------------------------------------------------
# 1) Motor bazında aday sonuçları
# --------------------------------------------------------------------------
def engine_stats(conn, since_ts: float) -> list[dict]:
    rows = conn.execute(
        """
        select sources, horizon_minutes, scan_score, target_pct, mfe_pct, mae_pct, hit
        from unified_candidate_outcomes
        where detected_at >= %s
        """,
        (since_ts,),
    ).fetchall()

    buckets: dict[str, dict] = {}
    for sources, horizon, score, target, mfe, mae, hit in rows:
        try:
            srcs = json.loads(sources) if isinstance(sources, str) else (sources or [])
        except Exception:
            srcs = []
        srcs = [str(s).strip() for s in srcs if str(s).strip()]
        if not srcs:
            srcs = ["(kaynaksız)"]
        for engine in srcs:
            b = buckets.setdefault(engine, {"engine": engine, "n": 0, "scored": 0, "hits": 0,
                                            "mfe": [], "mae": [], "target": [], "score": [],
                                            "horizons": {}})
            b["n"] += 1
            s = _num(score)
            if s is not None:
                b["score"].append(s)
            if _num(target) is not None:
                b["target"].append(_num(target))
            if hit is not None:
                b["scored"] += 1
                if hit:
                    b["hits"] += 1
                if _num(mfe) is not None:
                    b["mfe"].append(_num(mfe))
                if _num(mae) is not None:
                    b["mae"].append(_num(mae))
            h = int(_num(horizon) or 0)
            if h > 0:
                b["horizons"][h] = b["horizons"].get(h, 0) + 1

    out = []
    for b in buckets.values():
        n_scored = b["scored"]
        rate = (b["hits"] / n_scored * 100) if n_scored else None
        lo, hi = wilson(b["hits"], n_scored) if n_scored else (0.0, 0.0)
        out.append({
            "engine": b["engine"],
            "n": b["n"],
            "n_scored": n_scored,
            "hit_rate": rate,
            "ci_low": lo if n_scored else None,
            "ci_high": hi if n_scored else None,
            "mfe": _avg(b["mfe"]),
            "mfe_med": _median(b["mfe"]),
            "mae": _avg(b["mae"]),
            "target": _avg(b["target"]),
            "score": _avg(b["score"]),
            "horizons": dict(sorted(b["horizons"].items())),
        })
    out.sort(key=lambda r: (-(r["n_scored"] or 0), -(r["n"] or 0)))
    return out


def combo_stats(conn, since_ts: float) -> list[dict]:
    """Kaynak KOMBİNASYONU bazında: tek başına velocity vs velocity+ek motorlar.

    Asıl soru: ek motorlar isabeti artırıyor mu, seyreltiyor mu?
    """
    rows = conn.execute(
        """
        select sources, count(*) as n,
               sum(case when hit then 1 else 0 end) as hits,
               count(hit) as scored,
               avg(mfe_pct) as mfe, avg(mae_pct) as mae, avg(target_pct) as tgt
        from unified_candidate_outcomes
        where detected_at >= %s
        group by sources
        """,
        (since_ts,),
    ).fetchall()
    out = []
    for sources, n, hits, scored, mfe, mae, tgt in rows:
        out.append({"sources": sources, "n": n, "n_scored": scored or 0,
                    "hit_rate": (hits / scored * 100) if scored else None,
                    "mfe": _num(mfe), "mae": _num(mae), "target": _num(tgt)})
    out.sort(key=lambda r: (-(r["n_scored"] or 0), -(r["n"] or 0)))
    return out


# --------------------------------------------------------------------------
# 2) Paper trade performansı
# --------------------------------------------------------------------------
def paper_stats(conn, since_ts: float) -> dict:
    row = conn.execute(
        """
        select count(*), sum(case when pnl_pct > 0 then 1 else 0 end),
               avg(pnl_pct), percentile_cont(0.5) within group (order by pnl_pct),
               sum(pnl), avg((exit_time - entry_time)/60)
        from auto_paper_trades
        where status = 'closed' and entry_time >= %s and pnl_pct is not null
        """,
        (since_ts,),
    ).fetchone()
    n, wins, avg, med, total, dur = row
    exits = conn.execute(
        """
        select exit_reason, count(*), avg(pnl_pct)
        from auto_paper_trades
        where status = 'closed' and entry_time >= %s and pnl_pct is not null
        group by 1 order by 2 desc
        """,
        (since_ts,),
    ).fetchall()
    return {
        "n": n or 0,
        "win_rate": (wins / n * 100) if n else None,
        "avg_pnl": _num(avg),
        "med_pnl": _num(med),
        "total_pnl": _num(total),
        "avg_minutes": _num(dur),
        "exits": [{"reason": r, "n": c, "avg": _num(a)} for r, c, a in exits],
    }


def paper_by_mode(conn, since_ts: float) -> list[dict]:
    rows = conn.execute(
        """
        select coalesce(n.mode, '(modsuz)'), count(*) as n,
               sum(case when t.pnl_pct > 0 then 1 else 0 end) as wins,
               avg(t.pnl_pct)
        from auto_paper_trades t
        left join monitoring_notifications n on n.id = t.notification_id
        where t.status = 'closed' and t.entry_time >= %s and t.pnl_pct is not null
        group by 1 order by 2 desc
        """,
        (since_ts,),
    ).fetchall()
    return [{"mode": m, "n": n, "win_rate": (w / n * 100) if n else None, "avg_pnl": _num(a)}
            for m, n, w, a in rows]



def paper_diagnostics(conn, since_ts: float) -> dict:
    """NEDEN negatif beklenti? Kazanç/kayıp asimetrisi, komisyon, MAE-MFE, süreler."""
    row = conn.execute(
        """
        select avg(case when pnl_pct > 0 then pnl_pct end)   as avg_win,
               avg(case when pnl_pct <= 0 then pnl_pct end)  as avg_loss,
               avg(case when pnl_pct > 0 then 1.0 else 0.0 end) as win_rate,
               avg((entry_commission_pct + exit_commission_pct)) as fee_pct,
               avg(max_adverse_pct), avg(max_favorable_pct),
               percentile_cont(0.5) within group (order by max_adverse_pct),
               percentile_cont(0.8) within group (order by max_adverse_pct),
               avg(case when pnl_pct > 0 then (exit_time - entry_time)/60 end) as win_min,
               avg(case when pnl_pct <= 0 then (exit_time - entry_time)/60 end) as loss_min
        from auto_paper_trades
        where status='closed' and entry_time >= %s and pnl_pct is not null
        """,
        (since_ts,),
    ).fetchone()
    (avg_win, avg_loss, win_rate, fee_pct, mae, mfe, mae_p50, mae_p80,
     win_min, loss_min) = row

    # "Kâra geçip sonra stop olanlar": trailing/breakeven yetersizliği göstergesi
    flip = conn.execute(
        """
        select count(*),
               sum(case when max_favorable_pct >= 0.5 then 1 else 0 end),
               sum(case when max_favorable_pct >= 1.0 then 1 else 0 end)
        from auto_paper_trades
        where status='closed' and entry_time >= %s and exit_reason = 'stop_loss'
        """,
        (since_ts,),
    ).fetchone()

    per_exit = conn.execute(
        """
        select exit_reason, count(*), avg(pnl_pct), avg(max_favorable_pct), avg(max_adverse_pct),
               avg((exit_time - entry_time)/60)
        from auto_paper_trades
        where status='closed' and entry_time >= %s and pnl_pct is not null
        group by 1 order by 2 desc
        """,
        (since_ts,),
    ).fetchall()

    payoff = (abs(_num(avg_win) or 0) / abs(_num(avg_loss) or 1)) if avg_loss else None
    breakeven_wr = (1 / (1 + payoff) * 100) if payoff else None
    return {
        "avg_win": _num(avg_win), "avg_loss": _num(avg_loss),
        "win_rate": (_num(win_rate) * 100) if win_rate is not None else None,
        "payoff": _num(payoff), "breakeven_win_rate": _num(breakeven_wr),
        "fee_pct": _num(fee_pct),
        "mae_avg": _num(mae), "mfe_avg": _num(mfe),
        "mae_p50": _num(mae_p50), "mae_p80": _num(mae_p80),
        "win_minutes": _num(win_min), "loss_minutes": _num(loss_min),
        "stop_n": flip[0] or 0,
        "stop_was_up_05": flip[1] or 0,
        "stop_was_up_10": flip[2] or 0,
        "per_exit": [{"reason": r, "n": n, "avg_pnl": _num(a), "avg_mfe": _num(m),
                      "avg_mae": _num(d), "minutes": _num(t)} for r, n, a, m, d, t in per_exit],
    }


# --------------------------------------------------------------------------
# 3) Diğer motorların kendi sonuç kolonları
# --------------------------------------------------------------------------
def macd_stats(conn, since_ts: float) -> list[dict]:
    rows = conn.execute(
        """
        select kind, count(*),
               avg(outcome_5m_pct), avg(outcome_15m_pct), avg(outcome_30m_pct),
               sum(case when outcome_15m_pct > 0 then 1 else 0 end),
               count(outcome_15m_pct), avg(mfe_pct), avg(mae_pct)
        from macd_monitor_alerts
        where created_at >= %s
        group by 1 order by 2 desc
        """,
        (since_ts,),
    ).fetchall()
    out = []
    for kind, n, a5, a15, a30, w15, s15, mfe, mae in rows:
        out.append({"kind": kind, "n": n, "avg_5m": _num(a5), "avg_15m": _num(a15),
                    "avg_30m": _num(a30),
                    "up_rate_15m": (w15 / s15 * 100) if s15 else None,
                    "n_scored": s15 or 0, "mfe": _num(mfe), "mae": _num(mae)})
    return out


def ma_buy_stats(conn, since_ts: float) -> dict:
    row = conn.execute(
        """
        select count(*), avg(max_rise_15m_pct), avg(max_drop_15m_pct),
               sum(case when max_rise_15m_pct >= 1 then 1 else 0 end),
               count(max_rise_15m_pct), avg(peak_bar_minutes)
        from ma_buy_signals
        where detected_at >= %s
        """,
        (since_ts,),
    ).fetchone()
    n, up, down, hits, scored, peak = row
    return {"n": n or 0, "avg_rise_15m": _num(up), "avg_drop_15m": _num(down),
            "reach_1pct_rate": (hits / scored * 100) if scored else None,
            "n_scored": scored or 0, "avg_peak_min": _num(peak)}


def rising_stats(conn, since_ts: float) -> list[dict]:
    rows = conn.execute(
        """
        select kind, source, count(*), sum(case when notified then 1 else 0 end),
               avg(score), avg(target_pct)
        from rising_alerts where created_at >= %s group by 1,2 order by 3 desc
        """,
        (since_ts,),
    ).fetchall()
    return [{"kind": k, "source": s, "n": n, "notified_rate": (nt / n * 100) if n else None,
             "avg_score": _num(sc), "avg_target": _num(t)} for k, s, n, nt, sc, t in rows]


def eta_stats(conn, since_ts: float) -> list[dict]:
    rows = conn.execute(
        """
        select source_kind, count(*),
               sum(case when jsonb_typeof(hits) = 'array'
                         and jsonb_array_length(hits) > 0 then 1 else 0 end)
        from signal_eta_samples where signal_ts >= %s group by 1 order by 2 desc
        """,
        (since_ts,),
    ).fetchall()
    # `mae_before` jsonb olduğu için burada sayısal ortalama alınmıyor.
    return [{"source": k, "n": n, "hit_rate": (h / n * 100) if n else None, "avg_mae": None}
            for k, n, h in rows]


def notif_stats(conn, since_ts: float) -> list[dict]:
    rows = conn.execute(
        """
        select coalesce(mode,'(modsuz)'), count(*),
               sum(case when sent_via_push then 1 else 0 end), avg(score),
               avg(target_pct), avg(horizon_minutes)
        from monitoring_notifications where detected_at >= %s group by 1 order by 2 desc
        """,
        (since_ts,),
    ).fetchall()
    return [{"mode": m, "n": n, "push_rate": (p / n * 100) if n else None,
             "avg_score": _num(s), "avg_target": _num(t), "avg_horizon": _num(h)}
            for m, n, p, s, t, h in rows]


# --------------------------------------------------------------------------
# Rapor
# --------------------------------------------------------------------------
def render_md(data: dict) -> str:
    L = []
    L.append("# Tarama Motorları — Geriye Dönük Skor Kartı")
    L.append("")
    L.append(f"- Üretim: {data['generated_at']} (son {data['days']} gün)")
    L.append(f"- Kaynak: `{data['db']}` (salt okunur)")
    L.append(f"- Yorum kuralı: n < {MIN_SAMPLE} → ölçülemez; isabet oranı her zaman %95 Wilson aralığıyla okunur.")
    L.append("")

    p = data["paper"]
    L.append("## 1) Uçtan uca paper sonuçları (`auto_paper_trades`)")
    L.append("")
    L.append(f"- Kapanmış işlem: **{p['n']}** · kazanma oranı **{_fmt(p['win_rate'], '%', 1)}**"
             f" · ort. K/Z **{_fmt(p['avg_pnl'], '%')}** · medyan **{_fmt(p['med_pnl'], '%')}**")
    L.append(f"- Toplam K/Z: **{_fmt(p['total_pnl'], '', 0)}** · ortalama süre **{_fmt(p['avg_minutes'], ' dk', 0)}**")
    L.append("")
    if p["exits"]:
        L.append("| Çıkış nedeni | n | ort. K/Z |")
        L.append("|---|---:|---:|")
        for e in p["exits"]:
            L.append(f"| {e['reason']} | {e['n']} | {_fmt(e['avg'], '%')} |")
        L.append("")


    d = data["paper_diag"]
    L.append("### 1b) Teşhis — beklenti neden negatif?")
    L.append("")
    L.append(f"- Ortalama kazanç **{_fmt(d['avg_win'], '%')}** · ortalama kayıp **{_fmt(d['avg_loss'], '%')}**"
             f" → kazanç/kayıp oranı **{_fmt(d['payoff'], '', 2)}**")
    L.append(f"- Gerçek kazanma oranı **{_fmt(d['win_rate'], '%', 1)}** · başabaş için gereken "
             f"**{_fmt(d['breakeven_win_rate'], '%', 1)}** → fark: {_fmt((d['win_rate'] or 0) - (d['breakeven_win_rate'] or 0), ' puan', 1)}")
    L.append(f"- Komisyon yükü: işlem başına **{_fmt(d['fee_pct'], '%', 3)}** (giriş+çıkış)")
    L.append(f"- MAE (giriş sonrası en kötü): ort **{_fmt(d['mae_avg'], '%')}** · medyan **{_fmt(d['mae_p50'], '%')}**"
             f" · p80 **{_fmt(d['mae_p80'], '%')}** · MFE ort **{_fmt(d['mfe_avg'], '%')}**")
    L.append(f"- Süre: kazananlar **{_fmt(d['win_minutes'], ' dk', 0)}** · kaybedenler **{_fmt(d['loss_minutes'], ' dk', 0)}**")
    L.append(f"- `stop_loss` ile kapanan {d['stop_n']} işlemin **{d['stop_was_up_05']}** tanesi önce ≥%0.5,"
             f" **{d['stop_was_up_10']}** tanesi ≥%1.0 kâra geçmişti")
    L.append("")
    L.append("| Çıkış | n | ort. K/Z | ort. MFE | ort. MAE | süre (dk) |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for e in d["per_exit"]:
        L.append(f"| {e['reason']} | {e['n']} | {_fmt(e['avg_pnl'], '%')} | {_fmt(e['avg_mfe'], '%')} | "
                 f"{_fmt(e['avg_mae'], '%')} | {_fmt(e['minutes'], '', 0)} |")
    L.append("")
    L.append("## 2) Motor bazında aday isabeti (`unified_candidate_outcomes.sources`)")
    L.append("")
    L.append("| Motor | n | ölçülen | isabet | %95 aralık | ort. MFE | ort. MAE | ort. hedef | ort. skor | ufuklar |")
    L.append("|---|---:|---:|---:|---|---:|---:|---:|---:|---|")
    for e in data["engines"]:
        flag = "" if (e["n_scored"] or 0) >= MIN_SAMPLE else " ⚠"
        hz = ", ".join(f"{k}dk:{v}" for k, v in (e["horizons"] or {}).items())
        L.append(f"| {e['engine']}{flag} | {e['n']} | {e['n_scored']} | {_fmt(e['hit_rate'], '%', 1)} | "
                 f"{_fmt(e['ci_low'], '', 1)}–{_fmt(e['ci_high'], '%', 1)} | {_fmt(e['mfe'], '%')} | "
                 f"{_fmt(e['mae'], '%')} | {_fmt(e['target'], '%')} | {_fmt(e['score'], '', 1)} | {hz or '—'} |")
    L.append("")
    L.append("## 3) Kaynak kombinasyonları (ek motorlar isabeti artırıyor mu?)")
    L.append("")
    L.append("| Kaynaklar | n | ölçülen | isabet | ort. MFE | ort. MAE |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for c in data["combos"]:
        L.append(f"| {c['sources']} | {c['n']} | {c['n_scored']} | {_fmt(c['hit_rate'], '%', 1)} | "
                 f"{_fmt(c['mfe'], '%')} | {_fmt(c['mae'], '%')} |")
    L.append("")

    L.append("## 4) MACD monitör (jump / early)")
    L.append("")
    L.append("| Tür | n | ölçülen | 5dk | 15dk | 30dk | 15dk artış oranı | MFE | MAE |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for m in data["macd"]:
        L.append(f"| {m['kind']} | {m['n']} | {m['n_scored']} | {_fmt(m['avg_5m'], '%')} | "
                 f"{_fmt(m['avg_15m'], '%')} | {_fmt(m['avg_30m'], '%')} | {_fmt(m['up_rate_15m'], '%', 1)} | "
                 f"{_fmt(m['mfe'], '%')} | {_fmt(m['mae'], '%')} |")
    L.append("")

    mb = data["ma_buy"]
    L.append("## 5) MA alım sinyalleri")
    L.append("")
    L.append(f"- n **{mb['n']}** · 15 dk ort. yükseliş **{_fmt(mb['avg_rise_15m'], '%')}** · "
             f"ort. düşüş **{_fmt(mb['avg_drop_15m'], '%')}** · ≥%1'e ulaşma **{_fmt(mb['reach_1pct_rate'], '%', 1)}** "
             f"(ölçülen {mb['n_scored']}) · tepe ort. **{_fmt(mb['avg_peak_min'], ' dk', 0)}**")
    L.append("")

    L.append("## 6) Rising alerts (bildirime dönüşme)")
    L.append("")
    L.append("| Tür | Kaynak | n | bildirim oranı | ort. skor | ort. hedef |")
    L.append("|---|---|---:|---:|---:|---:|")
    for r in data["rising"]:
        L.append(f"| {r['kind']} | {r['source']} | {r['n']} | {_fmt(r['notified_rate'], '%', 1)} | "
                 f"{_fmt(r['avg_score'], '', 1)} | {_fmt(r['avg_target'], '%')} |")
    L.append("")

    if data["eta"]:
        L.append("## 7) Signal ETA (kaynak bazında isabet)")
        L.append("")
        L.append("| Kaynak | n | isabet | ort. ön-MAE |")
        L.append("|---|---:|---:|---:|")
        for e in data["eta"]:
            L.append(f"| {e['source']} | {e['n']} | {_fmt(e['hit_rate'], '%', 1)} | {_fmt(e['avg_mae'], '%')} |")
        L.append("")

    L.append("## 8) Bildirim modları")
    L.append("")
    L.append("| Mod | n | push oranı | ort. skor | ort. hedef | ort. ufuk |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for n_ in data["notifs"]:
        L.append(f"| {n_['mode']} | {n_['n']} | {_fmt(n_['push_rate'], '%', 1)} | "
                 f"{_fmt(n_['avg_score'], '', 1)} | {_fmt(n_['avg_target'], '%')} | "
                 f"{_fmt(n_['avg_horizon'], ' dk', 0)} |")
    L.append("")

    if data["paper_modes"]:
        L.append("## 9) Mod bazında paper performansı")
        L.append("")
        L.append("| Mod | n | kazanma | ort. K/Z |")
        L.append("|---|---:|---:|---:|")
        for m in data["paper_modes"]:
            L.append(f"| {m['mode']} | {m['n']} | {_fmt(m['win_rate'], '%', 1)} | {_fmt(m['avg_pnl'], '%')} |")
        L.append("")

    L.append("---")
    L.append("")
    L.append("**Nasıl okunur**")
    L.append("1. `isabet` = hedefe ufuk içinde ulaşma (kayıtlı `hit`); `MFE` ulaşılan en yüksek, `MAE` en düşük seviye.")
    L.append("2. Aynı sinyal birden çok motorda görünür → motor tabloları TOPLAMSAL DEĞİL; `sources` kombinasyon tablosu hangi ek motorun katma değer sağladığını gösterir.")
    L.append("3. Gerçek para karşılığı tek tablo: **paper** (komisyon ve stop dâhil).")
    L.append("4. Bir motoru kapatmaya karar vermek için: n ≥ 20, isabet aralığının ALT sınırı baseline'ın altında ve ort. MFE < hedef.")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--out", default="reports")
    ap.add_argument("--json", action="store_true", help="yalnız JSON bas")
    args = ap.parse_args()

    since = datetime.now(timezone.utc).timestamp() - args.days * 86400
    conn = connect()
    try:
        data = {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "days": args.days,
            "db": "DATABASE_URL",
            "paper": paper_stats(conn, since),
            "paper_modes": paper_by_mode(conn, since),
            "paper_diag": paper_diagnostics(conn, since),
            "engines": engine_stats(conn, since),
            "combos": combo_stats(conn, since),
            "macd": macd_stats(conn, since),
            "ma_buy": ma_buy_stats(conn, since),
            "rising": rising_stats(conn, since),
            "eta": eta_stats(conn, since),
            "notifs": notif_stats(conn, since),
        }
    finally:
        conn.close()

    if args.json:
        print(json.dumps(data, indent=2, default=str))
        return

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "scan_engine_scorecard.md").write_text(render_md(data), encoding="utf-8")

    with (out / "scan_engine_scorecard_engines.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["engine", "n", "n_scored", "hit_rate", "ci_low", "ci_high",
                                           "mfe", "mfe_med", "mae", "target", "score"])
        w.writeheader()
        for e in data["engines"]:
            w.writerow({k: e[k] for k in w.fieldnames})

    with (out / "scan_engine_scorecard_paper.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["reason", "n", "avg"])
        w.writeheader()
        for e in data["paper"]["exits"]:
            w.writerow(e)

    print((out / "scan_engine_scorecard.md").resolve())
    print(f"motor satiri: {len(data['engines'])} · paper kapanan: {data['paper']['n']}")


if __name__ == "__main__":
    main()
