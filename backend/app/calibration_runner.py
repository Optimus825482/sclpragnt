"""Kalibrasyon merkezi (2026-12-05): koşu, uygula/geri al ve ETKİ ölçümü.

Ayarlar → 🎯 Kalibrasyon sekmesi üç betiği UYGULAMA İÇİNDE çalıştırır:

* ``exit_mfe``  : ``scripts/calibrate_exit_mfe_mae.calibrate`` (chandelier k + TP1/ATR)
* ``threshold`` : ``scripts/validate_thresholds.validate`` (yalnız RAPOR: önerilen eşik, DSR, PBO)
* ``meta_label``: ``scripts/train_meta_label.train`` (sinyal filtre modeli)

Girdi her zaman DB'deki kapanmış otonom paper işlemleridir (CSV yok). CPU işi
``asyncio.to_thread`` ile olay döngüsü dışında koşar; tür başına aynı anda tek
koşu. Her koşu ``calibration_runs`` tablosuna yazılır.

UYGULAMA OTOMATİK DEĞİLDİR: ``exit_mfe`` ve ``meta_label`` sonuçları yönetici
"Uygula"ya basınca etkin olur. Etkin artefakt DB'de (koşunun ``result`` alanı)
durur ve canlı yükleyicilere bellek içi override ile verilir
(``exit_calibration_mfe.set_active_override`` / ``meta_label.set_active_override``);
açılışta ``load_active_artifacts`` yeniden kurar. ``app/data`` dosyası yalnız
yedektir (DB'de uygulanmış koşu yoksa).

ETKİ: her uygulanmış koşu için uygulama anından ÖNCEKİ ve SONRAKİ eşit
pencerede (vars. 7 gün ya da N işlem) kapanmış işlemler karşılaştırılır.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any

import numpy as np

from app import database

logger = logging.getLogger("scalper.calibration")

KINDS = ("exit_mfe", "threshold", "meta_label")
APPLICABLE_KINDS = ("exit_mfe", "meta_label")
KIND_LABELS = {
    "exit_mfe": "Çıkış kalibrasyonu (chandelier k / TP1)",
    "threshold": "Eşik doğrulama",
    "meta_label": "Sinyal filtre modeli",
}
MIN_IMPACT_SAMPLES = 30

_TASKS: dict[str, asyncio.Task] = {}


class CalibrationError(Exception):
    """Kullanıcıya gösterilecek iş kuralı hatası (HTTP 409/400'e çevrilir)."""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Parametreler (beyaz liste + sınırlar)
# ---------------------------------------------------------------------------
def _num(params: dict, key: str, default, lo, hi, cast=float):
    v = params.get(key, default)
    if v is None or v == "":
        return default
    try:
        v = cast(v)
    except (TypeError, ValueError):
        raise CalibrationError(f"geçersiz parametre: {key}", 400) from None
    if isinstance(v, float) and not math.isfinite(v):
        raise CalibrationError(f"geçersiz parametre: {key}", 400)
    return min(hi, max(lo, v))


def sanitize_params(kind: str, params: dict | None) -> dict:
    p = dict(params or {})
    if kind == "exit_mfe":
        atr_default = p.get("atr_default_pct")
        return {
            "folds": _num(p, "folds", 4, 2, 10, int),
            "fraction": _num(p, "fraction", 0.5, 0.1, 0.9),
            "cost_pct": _num(p, "cost_pct", 0.25, 0.0, 2.0),
            "atr_default_pct": (None if atr_default in (None, "") else _num(p, "atr_default_pct", None, 0.05, 20.0)),
            "per_symbol": bool(p.get("per_symbol", False)),
            "min_symbol_trades": _num(p, "min_symbol_trades", 40, 10, 1000, int),
            "limit": _num(p, "limit", 5000, 50, 50000, int),
        }
    if kind == "threshold":
        grid = str(p.get("grid") or "60:95:5").strip()
        from scripts import validate_thresholds as vt

        try:
            ths = vt.parse_grid(grid)
        except ValueError:
            raise CalibrationError("geçersiz eşik ızgarası (başla:bitiş:adım)", 400) from None
        if not 2 <= len(ths) <= 60:
            raise CalibrationError("eşik ızgarası 2-60 değer üretmeli", 400)
        return {"grid": grid, "min_rows": _num(p, "min_rows", 50, 20, 10000, int),
                "limit": _num(p, "limit", 20000, 50, 50000, int)}
    if kind == "meta_label":
        thr = p.get("threshold")
        return {
            "min_n": _num(p, "min_n", 300, 50, 100000, int),
            "threshold": None if thr in (None, "") else _num(p, "threshold", None, 0.05, 0.95),
            "folds": _num(p, "folds", 5, 3, 10, int),
        }
    raise CalibrationError(f"geçersiz kalibrasyon türü: {kind}", 400)


# ---------------------------------------------------------------------------
# Hesaplama (tür başına)
# ---------------------------------------------------------------------------
def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def net_pnl_pct(row: dict) -> float | None:
    """İşlem başı net PnL %: pnl / order_value × 100 (yoksa pnl_pct)."""
    pnl, ov = _f(row.get("pnl")), _f(row.get("order_value_try"))
    if pnl is not None and ov and ov > 0:
        return pnl / ov * 100.0
    return _f(row.get("pnl_pct"))


def _score_of(row: dict) -> float | None:
    sc = _f(row.get("notification_score"))
    if sc is not None:
        return sc
    ev = row.get("entry_evidence")
    if isinstance(ev, str):
        import json

        try:
            ev = json.loads(ev)
        except ValueError:
            ev = None
    scan = ev.get("scan") if isinstance(ev, dict) else None
    if isinstance(scan, dict):
        for key in ("super_score", "score"):
            v = _f(scan.get(key))
            if v is not None:
                return v
    return None


def threshold_rows(rows: list[dict]) -> list[tuple[float, float, float]]:
    out = []
    for r in rows:
        t, sc, p = _f(r.get("entry_time")), _score_of(r), net_pnl_pct(r)
        if t is None or sc is None or p is None:
            continue
        out.append((t, sc, p))
    return out


async def _compute_exit_mfe(params: dict) -> tuple[str, dict, int, str | None]:
    from app import exit_calibration_mfe as ecm
    from scripts import calibrate_exit_mfe_mae as cal

    rows = await database.get_closed_auto_paper_trades_for_exit_calibration(limit=params["limit"])
    result = await asyncio.to_thread(
        cal.calibrate, rows, folds=params["folds"], fraction=params["fraction"], cost_pct=params["cost_pct"],
        atr_default_pct=params["atr_default_pct"], per_symbol=params["per_symbol"],
        min_symbol_trades=params["min_symbol_trades"], default_k=ecm.env_default_k(),
    )
    status = "ok" if result.get("accepted") else "rejected"
    return status, result, int(result.get("n_trades") or 0), result.get("note")


async def _compute_threshold(params: dict) -> tuple[str, dict, int, str | None]:
    from scripts import validate_thresholds as vt

    rows = await database.get_closed_auto_paper_trades_for_threshold_validation(limit=params["limit"])
    triples = threshold_rows(rows)
    data = vt.rows_to_array(triples)
    ths = vt.parse_grid(params["grid"])
    result = await asyncio.to_thread(vt.validate, data, ths, params["min_rows"])
    result["source_rows"] = len(rows)
    status = "ok" if result.get("status") == "ok" else "rejected"
    note = result.get("reason")
    if status == "ok":
        note = (f"Önerilen eşik {result['recommended_threshold']:g} · DSR {result['dsr']:.3f} · "
                f"PBO {result['pbo']:.3f} (yalnız rapor; otomatik uygulanmaz)")
    return status, result, int(result.get("n_rows") or 0), note


async def _compute_meta_label(params: dict) -> tuple[str, dict, int, str | None]:
    from scripts import train_meta_label as tml

    rows = await tml.load_db_rows()
    result = await asyncio.to_thread(
        tml.train, rows, min_n=params["min_n"], threshold=params["threshold"], folds=params["folds"],
    )
    status = "ok" if result.get("status") == "ok" else "rejected"
    return status, result, int(result.get("n") or 0), result.get("reason")


_COMPUTE = {"exit_mfe": _compute_exit_mfe, "threshold": _compute_threshold, "meta_label": _compute_meta_label}


# ---------------------------------------------------------------------------
# Koşu yaşam döngüsü
# ---------------------------------------------------------------------------
def is_running(kind: str) -> bool:
    task = _TASKS.get(kind)
    return bool(task and not task.done())


def running_kinds() -> list[str]:
    return [k for k in KINDS if is_running(k)]


async def execute_run(run_id: int, kind: str, params: dict) -> dict:
    """Koşuyu hesapla ve sonucu `calibration_runs`'a yaz. Hata → status=error (yükseltmez)."""
    try:
        status, result, n, note = await _COMPUTE[kind](params)
    except Exception as exc:  # noqa: BLE001 — koşu hatası kayda geçer, servis düşmez
        logger.exception("kalibrasyon koşusu hata verdi (%s #%s)", kind, run_id)
        status, result, n, note = "error", {"error": f"{type(exc).__name__}: {exc}"}, None, str(exc)[:500]
    try:
        await database.finish_calibration_run(run_id, status, result=result, n_samples=n, note=note)
    except Exception:  # noqa: BLE001
        logger.exception("kalibrasyon koşusu kaydedilemedi (#%s)", run_id)
    return {"id": run_id, "status": status, "n_samples": n, "note": note}


async def start_run(kind: str, params: dict | None = None, triggered_by: str | None = None) -> int:
    """Arka planda koşu başlat; koşu id'si döner. Aynı türde koşu sürüyorsa 409."""
    if kind not in KINDS:
        raise CalibrationError(f"geçersiz kalibrasyon türü: {kind}", 400)
    if is_running(kind):
        raise CalibrationError("Bu tür için bir koşu zaten sürüyor", 409)
    clean = sanitize_params(kind, params)
    run_id = await database.insert_calibration_run(kind, clean, triggered_by=triggered_by)
    task = asyncio.create_task(execute_run(run_id, kind, clean), name=f"calibration-{kind}-{run_id}")
    _TASKS[kind] = task
    return run_id


# ---------------------------------------------------------------------------
# Etkin artefakt: özetler, uygula, geri al
# ---------------------------------------------------------------------------
def artifact_of(run: dict) -> dict | None:
    res = run.get("result") if isinstance(run.get("result"), dict) else None
    if not res:
        return None
    if run.get("kind") == "exit_mfe":
        return res
    if run.get("kind") == "meta_label":
        return res.get("model") if isinstance(res.get("model"), dict) else None
    return None


def summarize_exit(data: dict | None) -> dict:
    from app import exit_calibration_mfe as ecm

    data = data if isinstance(data, dict) else {}
    glob = data.get("global") if isinstance(data.get("global"), dict) else {}
    return {
        "k": _f(glob.get("k")),
        "tp1_atr": _f(glob.get("tp1_atr")),
        "symbol_count": len(data.get("symbols") or {}) if isinstance(data.get("symbols"), dict) else 0,
        "accepted": data.get("accepted"),
        "n_trades": data.get("n_trades"),
        "generated_at": data.get("generated_at"),
        "env_default_k": ecm.env_default_k(),
    }


def summarize_meta(model: dict | None) -> dict:
    from app import meta_label as ml

    model = model if isinstance(model, dict) else None
    oos = (model or {}).get("oos") if isinstance((model or {}).get("oos"), dict) else {}
    return {
        "present": model is not None,
        "trained_at": (model or {}).get("trained_at"),
        "n": (model or {}).get("n"),
        "oos_precision": _f(oos.get("precision")),
        "oos_net_all": _f(oos.get("net_all")),
        "oos_net_selected": _f(oos.get("net_selected")),
        "mode": ml.mode(),
        "min_prob": ml.min_prob(),
    }


def current_values(kind: str) -> dict:
    """Şu an CANLIDA etkin olan değerlerin özeti (+ kaynak)."""
    if kind == "exit_mfe":
        from app import exit_calibration_mfe as ecm

        out = summarize_exit(ecm.load_calibration())
        out["active_k"] = ecm.k_for(None)
        out["source"] = ecm.active_source()
        return out
    if kind == "meta_label":
        from app import meta_label as ml

        out = summarize_meta(ml.load_model())
        out["source"] = ml.active_source()
        return out
    return {}


def _install(kind: str, artifact: dict | None, *, clear: bool = False) -> None:
    if kind == "exit_mfe":
        from app import exit_calibration_mfe as ecm

        ecm.set_active_override(artifact, clear=clear)
    elif kind == "meta_label":
        from app import meta_label as ml

        ml.set_active_override(artifact, clear=clear)


async def apply_run(run_id: int) -> dict:
    run = await database.get_calibration_run(run_id)
    if not run:
        raise CalibrationError("koşu bulunamadı", 404)
    kind = run["kind"]
    if kind not in APPLICABLE_KINDS:
        raise CalibrationError("Eşik doğrulama yalnız rapordur; uygulanamaz", 400)
    if run.get("status") != "ok":
        raise CalibrationError("Yalnız başarılı (kabul edilmiş) koşu uygulanabilir", 409)
    if run.get("applied"):
        raise CalibrationError("Bu koşu zaten etkin", 409)
    artifact = artifact_of(run)
    if not artifact:
        raise CalibrationError("Koşuda uygulanacak artefakt yok", 409)
    if kind == "meta_label":
        from app import meta_label as ml

        if not ml.valid_model(artifact):
            raise CalibrationError("Model artefaktı geçersiz", 409)
    before = current_values(kind)
    after = summarize_exit(artifact) if kind == "exit_mfe" else summarize_meta(artifact)
    await database.mark_calibration_run_applied(run_id, kind, before, after)
    _install(kind, artifact)
    after_live = current_values(kind)
    logger.info("kalibrasyon uygulandı: %s #%s", kind, run_id)
    return {"id": run_id, "kind": kind, "before": before, "after": after_live}


async def rollback_run(run_id: int) -> dict:
    """Etkin koşuyu geri al; aynı türde daha önce uygulanmış bir önceki koşu varsa onu
    yeniden etkinleştir, yoksa DB override kaldırılır (dosya yedeği / env varsayılanı)."""
    run = await database.get_calibration_run(run_id)
    if not run:
        raise CalibrationError("koşu bulunamadı", 404)
    if not run.get("applied"):
        raise CalibrationError("Yalnız etkin koşu geri alınabilir", 409)
    kind = run["kind"]
    await database.mark_calibration_run_rolled_back(run_id)
    history = await database.list_calibration_runs(kind=kind, limit=200, ever_applied=True)
    applied_at = _f(run.get("applied_at")) or time.time()
    prev = next(
        (r for r in sorted(history, key=lambda r: _f(r.get("applied_at")) or 0.0, reverse=True)
         if r["id"] != run_id and r.get("status") == "ok" and (_f(r.get("applied_at")) or 0.0) < applied_at
         and artifact_of(r)),
        None,
    )
    if prev:
        await database.mark_calibration_run_applied(prev["id"], kind, None, None, keep_applied_at=True)
        _install(kind, artifact_of(prev))
    else:
        _install(kind, None, clear=True)
    logger.info("kalibrasyon geri alındı: %s #%s → %s", kind, run_id, prev["id"] if prev else "yedek")
    return {"id": run_id, "kind": kind, "restored_run_id": prev["id"] if prev else None,
            "current": current_values(kind)}


async def load_active_artifacts() -> dict:
    """Açılışta: DB'de etkin koşu varsa canlı yükleyicilere kur; yoksa dosya yedeği.

    Önceki süreçte yarıda kalan `running` koşular `error` olarak kapatılır.
    """
    out: dict[str, Any] = {"stale_failed": await database.fail_stale_calibration_runs()}
    for kind in APPLICABLE_KINDS:
        rows = await database.list_calibration_runs(kind=kind, limit=1, applied_only=True)
        art = artifact_of(rows[0]) if rows else None
        if art:
            _install(kind, art)
            out[kind] = rows[0]["id"]
        else:
            _install(kind, None, clear=True)
            out[kind] = None
    return out


# ---------------------------------------------------------------------------
# ETKİ ÖLÇÜMÜ
# ---------------------------------------------------------------------------
def trade_metrics(trades: list[dict]) -> dict:
    """n, isabet, ort. net %, toplam net TL, ort. MFE yakalama, maks. düşüş (TL)."""
    pcts = [p for p in (net_pnl_pct(t) for t in trades) if p is not None]
    pnls = [_f(t.get("pnl")) or 0.0 for t in trades]
    n = len(trades)
    wins = sum(1 for p in pnls if p > 0)
    captures = []
    for t in trades:
        mfe = _f(t.get("max_favorable_pct"))
        p = net_pnl_pct(t)
        if mfe and mfe > 0 and p is not None:
            captures.append(max(-2.0, min(1.5, p / mfe)))
    equity, peak, mdd = 0.0, 0.0, 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        mdd = max(mdd, peak - equity)
    return {
        "n": n,
        "win_rate_pct": round(wins / n * 100.0, 2) if n else None,
        "avg_net_pnl_pct": round(float(np.mean(pcts)), 4) if pcts else None,
        "total_net_pnl_try": round(sum(pnls), 4),
        "avg_mfe_capture_pct": round(float(np.mean(captures)) * 100.0, 2) if captures else None,
        "max_drawdown_try": round(mdd, 4),
        "insufficient": n < MIN_IMPACT_SAMPLES,
    }


def significance(before: list[float], after: list[float], n_boot: int = 2000, seed: int = 0) -> dict:
    """Welch t-testi + bootstrap %95 GA (ortalama farkı, sonra − önce)."""
    a, b = np.asarray(before, float), np.asarray(after, float)
    out: dict[str, Any] = {"diff_mean": None, "t_stat": None, "p_value": None, "ci_low": None, "ci_high": None,
                           "verdict": "örneklem yetersiz", "insufficient": True}
    if len(a) < 2 or len(b) < 2:
        return out
    diff = float(b.mean() - a.mean())
    va, vb = a.var(ddof=1) / len(a), b.var(ddof=1) / len(b)
    se = math.sqrt(va + vb)
    if se <= 0:  # iki grup da sabit: fark ya kesin ya hiç
        t = math.copysign(1e9, diff) if diff else 0.0
        p = 0.0 if diff else 1.0
    else:
        t = diff / se
        dof = (va + vb) ** 2 / (((va ** 2) / (len(a) - 1) + (vb ** 2) / (len(b) - 1)) or 1e-12)
        try:
            from scipy import stats

            p = float(2 * stats.t.sf(abs(t), dof))
        except Exception:  # noqa: BLE001 — scipy yoksa normal yaklaşım
            p = float(math.erfc(abs(t) / math.sqrt(2)))
    rng = np.random.default_rng(seed)
    boots = rng.choice(b, (n_boot, len(b))).mean(axis=1) - rng.choice(a, (n_boot, len(a))).mean(axis=1)
    lo, hi = (float(x) for x in np.percentile(boots, [2.5, 97.5]))
    insufficient = min(len(a), len(b)) < MIN_IMPACT_SAMPLES
    if insufficient:
        verdict = "örneklem yetersiz"
    elif p < 0.05 and lo > 0:
        verdict = "anlamlı iyileşme"
    elif p < 0.05 and hi < 0:
        verdict = "anlamlı kötüleşme"
    else:
        verdict = "anlamlı fark yok"
    out.update(diff_mean=round(diff, 4), t_stat=round(t, 4), p_value=round(p, 4), ci_low=round(lo, 4),
               ci_high=round(hi, 4), verdict=verdict, insufficient=insufficient)
    return out


def _diff(before: dict, after: dict) -> dict:
    keys = ("win_rate_pct", "avg_net_pnl_pct", "total_net_pnl_try", "avg_mfe_capture_pct", "max_drawdown_try")
    return {k: (round(after[k] - before[k], 4) if before.get(k) is not None and after.get(k) is not None else None)
            for k in keys}


async def impact_for_run(run: dict, all_applied: list[dict], *, window_days: float = 7.0,
                         n_trades: int | None = None, now: float | None = None) -> dict | None:
    applied_at = _f(run.get("applied_at"))
    if applied_at is None:
        return None
    now = float(now if now is not None else time.time())
    win = max(0.5, float(window_days)) * 86400.0
    # "Sonra" penceresi: aynı türün bir sonraki uygulamasında ya da geri almada biter.
    caps = [now]
    if _f(run.get("rolled_back_at")):
        caps.append(_f(run["rolled_back_at"]))
    caps += [_f(r["applied_at"]) for r in all_applied
             if r["kind"] == run["kind"] and r["id"] != run["id"] and (_f(r.get("applied_at")) or 0) > applied_at]
    cap = min(c for c in caps if c is not None)
    if n_trades:
        n = max(1, int(n_trades))
        lookback = 90 * 86400.0
        before = (await database.get_closed_auto_paper_trades_between(applied_at - lookback, applied_at))[-n:]
        after = (await database.get_closed_auto_paper_trades_between(applied_at, cap))[:n]
        after_complete = len(after) >= n
        b_since = _f(before[0]["exit_time"]) if before else applied_at
        a_until = _f(after[-1]["exit_time"]) if after else applied_at
    else:
        b_since, a_until = applied_at - win, min(applied_at + win, cap)
        before = await database.get_closed_auto_paper_trades_between(b_since, applied_at)
        after = await database.get_closed_auto_paper_trades_between(applied_at, a_until)
        after_complete = (applied_at + win) <= cap
    mb, ma = trade_metrics(before), trade_metrics(after)
    sig = significance([p for p in (net_pnl_pct(t) for t in before) if p is not None],
                       [p for p in (net_pnl_pct(t) for t in after) if p is not None])
    # Aynı pencerede uygulanmış BAŞKA tür kalibrasyonlar etkiyi karıştırır.
    confounded = [r["id"] for r in all_applied
                  if r["id"] != run["id"] and r["kind"] != run["kind"]
                  and b_since <= (_f(r.get("applied_at")) or -1) <= a_until]
    return {
        "id": run["id"], "kind": run["kind"], "kind_label": KIND_LABELS.get(run["kind"], run["kind"]),
        "applied_at": applied_at, "rolled_back_at": _f(run.get("rolled_back_at")), "applied": run.get("applied"),
        "before_values": run.get("before_values"), "after_values": run.get("after_values"),
        "window": {"mode": "trades" if n_trades else "days", "days": None if n_trades else window_days,
                   "n_trades": n_trades, "before_since": b_since, "after_until": a_until,
                   "after_complete": after_complete},
        "before": mb, "after": ma, "diff": _diff(mb, ma), "significance": sig, "confounded_by": confounded,
    }


async def compute_impact(*, window_days: float = 7.0, n_trades: int | None = None, limit: int = 50,
                         now: float | None = None) -> dict:
    runs = await database.list_calibration_runs(limit=limit, ever_applied=True)
    out = []
    for run in runs:
        item = await impact_for_run(run, runs, window_days=window_days, n_trades=n_trades, now=now)
        if item:
            out.append(item)
    return {"window_days": window_days, "n_trades": n_trades, "min_samples": MIN_IMPACT_SAMPLES, "runs": out}
