"""R11: canlı/paper sapma izleme. YALNIZ UYARI — işlem durumunu asla değiştirmez."""
import asyncio
import logging
import os
import time

import numpy as np

from app import database, validation_stats

log = logging.getLogger(__name__)


def _f(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


def execution_drift(trades, modeled_slippage_pct=None, ratio=1.5):
    """Beklenen vs gerçekleşen giriş fiyatı farkı (bps, long: realized-expected; + = kötü)."""
    if modeled_slippage_pct is None:
        from app import config
        modeled_slippage_pct = float(getattr(config, "ESTIMATED_SLIPPAGE_PCT", 0.00025))
    vals = []
    for t in trades or []:
        try:
            exp = float(t.get("notification_expected_price") or 0)
            real = float(t.get("entry_price") or 0)
        except (TypeError, ValueError):
            continue
        if exp > 0 and real > 0:
            vals.append((real - exp) / exp * 1e4)
    if not vals:
        return {"available": False, "alert": False, "reason": "veri yok"}
    med = float(np.median(vals))
    modeled_bps = modeled_slippage_pct * 1e4
    return {"available": True, "n": len(vals), "median_bps": med, "modeled_bps": modeled_bps,
            "alert": bool(med > ratio * modeled_bps)}


def score_psi(reference, recent, threshold=0.2, min_n=30):
    if len(reference) < min_n or len(recent) < min_n:
        return {"available": False, "alert": False, "reason": "örnek yetersiz"}
    v = validation_stats.psi(reference, recent)
    return {"available": True, "psi": v, "alert": bool(v == v and v > threshold)}


def performance_drift(recent_pnl, reference_pnl, window=30, min_ref=50):
    """Son `window` işlemin ortalama net PnL'i, referans (aynı boyutlu pencere ortalamalarının)
    5. yüzdeliğinin altındaysa alarm."""
    ref = np.asarray(reference_pnl, dtype=float)
    rec = np.asarray(recent_pnl, dtype=float)
    if len(rec) < window or len(ref) < max(min_ref, window * 2):
        return {"available": False, "alert": False, "reason": "örnek yetersiz"}
    rec_mean = float(rec[:window].mean())
    means = np.array([ref[i:i + window].mean() for i in range(0, len(ref) - window + 1)])
    p5 = float(np.percentile(means, 5))
    return {"available": True, "recent_mean": rec_mean, "p5": p5, "alert": bool(rec_mean < p5)}


async def run_checks() -> dict:
    """Salt okunur; tüm kontrolleri çalıştırır."""
    trades = await database.list_auto_paper_trades(
        status="closed", limit=1000, apply_reports_baseline=False)  # yeni -> eski
    out = {"execution": execution_drift(trades[:200])}
    scores = [float(t["notification_score"]) for t in trades if t.get("notification_score") is not None]
    out["score_psi"] = score_psi(scores[200:], scores[:100]) if len(scores) > 230 else \
        {"available": False, "alert": False, "reason": "örnek yetersiz"}
    pnl = [float(t["pnl_pct"]) for t in trades if t.get("pnl_pct") is not None]
    out["performance"] = performance_drift(pnl[:30], pnl[30:])
    return out


async def _notify(msg: str):
    try:
        from app import alerting
        await alerting.deliver_alert_push(msg, title="Drift uyarısı", tag="drift-monitor")
    except Exception as exc:
        log.debug("drift push gönderilemedi: %s", exc)


async def check_once() -> dict:
    res = await run_checks()
    for name, r in res.items():
        if r.get("alert"):
            msg = f"[Drift] {name}: {r}"
            log.warning(msg)
            await _notify(msg)
    return res


async def drift_monitor_loop():
    from app import metrics
    await asyncio.sleep(120)
    while True:
        if os.getenv("DRIFT_MONITOR_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no"):
            try:
                await check_once()
                metrics.beat("drift_monitor_loop")
            except Exception as exc:
                metrics.beat_error("drift_monitor_loop")
                log.warning("[Drift] kontrol hatası: %s", exc)
        await asyncio.sleep(max(60.0, _f("DRIFT_MONITOR_INTERVAL_SEC", 3600)))
