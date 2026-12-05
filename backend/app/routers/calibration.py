"""Kalibrasyon merkezi API'si (2026-12-05) — yalnız yönetici.

* ``POST /api/calibration/run``                 {kind, params} → arka planda koşu başlatır
* ``GET  /api/calibration/runs``                koşu geçmişi + tür başına etkin değerler
* ``POST /api/calibration/runs/{id}/apply``     sonucu canlıya al (exit_mfe / meta_label)
* ``POST /api/calibration/runs/{id}/rollback``  etkin koşuyu geri al (önceki uygulanan geri gelir)
* ``GET  /api/calibration/impact``              uygulanmış koşuların önce/sonra metrikleri

Ayrıntı: ``app/calibration_runner.py``.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app import calibration_runner as cr
from app import database

router = APIRouter()


class CalibrationRunPayload(BaseModel):
    kind: str
    params: dict = Field(default_factory=dict)


def _admin(request: Request) -> dict:
    from app.api_common import require_admin

    return require_admin(request) or {}


def _http(exc: cr.CalibrationError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _public_run(run: dict) -> dict:
    """Liste yanıtı: meta-label model katsayılarını taşıma (büyük ve gereksiz)."""
    out = dict(run)
    res = out.get("result")
    if isinstance(res, dict) and isinstance(res.get("model"), dict):
        model = res["model"]
        out["result"] = {**res, "model": {k: model.get(k) for k in ("version", "trained_at", "n", "oos")}}
    return out


@router.post("/api/calibration/run")
async def start_calibration_run(request: Request, payload: CalibrationRunPayload):
    user = _admin(request)
    try:
        run_id = await cr.start_run(payload.kind, payload.params,
                                    triggered_by=str(user.get("username") or user.get("sub") or "admin"))
    except cr.CalibrationError as exc:
        raise _http(exc) from None
    return {"id": run_id, "kind": payload.kind, "status": "running"}


@router.get("/api/calibration/runs")
async def list_calibration_runs(request: Request, kind: str | None = None, limit: int = 30):
    _admin(request)
    if kind is not None and kind not in cr.KINDS:
        raise HTTPException(status_code=400, detail="geçersiz kalibrasyon türü")
    runs = await database.list_calibration_runs(kind=kind, limit=limit)
    return {
        "runs": [_public_run(r) for r in runs],
        "running": cr.running_kinds(),
        "current": {k: cr.current_values(k) for k in cr.APPLICABLE_KINDS},
        "labels": cr.KIND_LABELS,
    }


@router.post("/api/calibration/runs/{run_id}/apply")
async def apply_calibration_run(request: Request, run_id: int):
    _admin(request)
    try:
        return await cr.apply_run(run_id)
    except cr.CalibrationError as exc:
        raise _http(exc) from None


@router.post("/api/calibration/runs/{run_id}/rollback")
async def rollback_calibration_run(request: Request, run_id: int):
    _admin(request)
    try:
        return await cr.rollback_run(run_id)
    except cr.CalibrationError as exc:
        raise _http(exc) from None


@router.get("/api/calibration/impact")
async def get_calibration_impact(request: Request, window_days: float = 7.0, n_trades: int | None = None):
    _admin(request)
    window_days = min(90.0, max(0.5, float(window_days)))
    if n_trades is not None:
        n_trades = min(5000, max(5, int(n_trades)))
    return await cr.compute_impact(window_days=window_days, n_trades=n_trades)
