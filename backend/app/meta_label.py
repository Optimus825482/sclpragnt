"""Meta-labeling (R7): triple-barrier etiketi + ikincil lojistik model (gir/girme olasılığı).

Saf fonksiyonlar; ağ/DB yok. Model JSON (pickle yok): katsayı/kesim/scaler/özellik adları.
BTC rejim özelliği/kapısı KULLANILMAZ (kullanıcı kararı). Varsayılan mod "shadow":
yalnız olasılık hesaplanır/loglanır, karar vermez.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

MODEL_PATH = Path(__file__).resolve().parent / "data" / "meta_label_model.json"

# (ad, boş olabilir mi → *_missing göstergesi eklenir)
BASE_FEATURES = (
    "score", "super_score", "family_count", "atr_pct", "ret3", "ret_8h_pct", "slope_15m",
    "mtf_direction", "spread_pct", "taker_buy_ratio", "book_imbalance", "volume_ratio",
    "hour_sin", "hour_cos",
)
MISSING_FEATURES = tuple(f for f in BASE_FEATURES if f not in ("hour_sin", "hour_cos"))
FEATURE_NAMES = BASE_FEATURES + tuple(f + "_missing" for f in MISSING_FEATURES)


def _f(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def triple_barrier_label(path: Sequence[Any], entry: float, atr_pct: float, k_up: float,
                         k_dn: float, horizon_min: int, cost_pct: float = 0.0) -> tuple[int, float]:
    """(label, net_getiri_%). path: kapanış sayıları VEYA (high, low, close) / {high,low,close}
    1 dk mumları. Aynı mumda iki bariyer da değerse muhafazakâr: alt bariyer. Etiket: net > 0."""
    entry = float(entry)
    if not (entry > 0) or not path:
        return 0, -abs(float(cost_pct))
    up = entry * (1 + k_up * atr_pct / 100.0)
    dn = entry * (1 - k_dn * atr_pct / 100.0)
    last = entry
    exit_px = None
    for bar in list(path)[: max(1, int(horizon_min))]:
        if isinstance(bar, dict):
            hi, lo, cl = bar.get("high"), bar.get("low"), bar.get("close")
        elif isinstance(bar, (tuple, list)):
            hi, lo, cl = bar[0], bar[1], bar[2]
        else:
            hi = lo = cl = bar
        hi, lo, cl = _f(hi), _f(lo), _f(cl)
        if cl is None:
            continue
        hi = cl if hi is None else hi
        lo = cl if lo is None else lo
        last = cl
        if lo <= dn:
            exit_px = dn
            break
        if hi >= up:
            exit_px = up
            break
    if exit_px is None:
        exit_px = last
    net = (exit_px / entry - 1.0) * 100.0 - float(cost_pct)
    return (1 if net > 0 else 0), net


def extract_features(c: dict | None, now_ts: float | None = None) -> dict[str, float | None]:
    """Süper tarama adayı → ham özellikler (eksik = None). Asla raise etmez."""
    c = c if isinstance(c, dict) else {}
    radar = c.get("radar") if isinstance(c.get("radar"), dict) else {}
    ev = c.get("scan_evidence") if isinstance(c.get("scan_evidence"), dict) else {}

    def pick(*keys: str) -> float | None:
        for src in (c, ev, radar):
            for k in keys:
                v = _f(src.get(k))
                if v is not None:
                    return v
        return None

    fams = c.get("source_families") or ev.get("source_families")
    fam_n = float(len(fams)) if isinstance(fams, (list, tuple, set, dict)) else _f(fams)
    mtf = c.get("mtf_direction")
    mtf_n = {"up": 1.0, "long": 1.0, "bull": 1.0, "down": -1.0, "short": -1.0, "bear": -1.0}.get(
        str(mtf).lower()) if isinstance(mtf, str) else _f(mtf)
    if mtf_n is None and isinstance(mtf, str) and mtf:
        mtf_n = 0.0
    ts = now_ts if now_ts is not None else (_f(c.get("detected_at")) or datetime.now(timezone.utc).timestamp())
    hour = datetime.fromtimestamp(ts, timezone.utc).hour
    return {
        "score": pick("score"), "super_score": pick("super_score"), "family_count": fam_n,
        "atr_pct": pick("atr_pct", "atr_pct_15m"), "ret3": pick("ret3_pct", "ret3"),
        "ret_8h_pct": pick("ret_8h_pct"), "slope_15m": pick("slope_15m"), "mtf_direction": mtf_n,
        "spread_pct": pick("spread_pct"), "taker_buy_ratio": pick("taker_buy_ratio"),
        "book_imbalance": pick("book_imbalance"), "volume_ratio": pick("volume_ratio"),
        "hour_sin": math.sin(2 * math.pi * hour / 24), "hour_cos": math.cos(2 * math.pi * hour / 24),
    }


def vectorize(raw: dict, names: Sequence[str] = FEATURE_NAMES, mean: Sequence[float] | None = None,
              scale: Sequence[float] | None = None) -> list[float]:
    """Ham özellik → sayı vektörü. Eksik değer = ortalama (z=0) + *_missing göstergesi."""
    out = []
    for i, n in enumerate(names):
        if n.endswith("_missing"):
            v = 1.0 if raw.get(n[:-8]) is None else 0.0
        else:
            v = _f(raw.get(n))
            if v is None:
                v = mean[i] if mean is not None else 0.0
        if mean is not None and scale is not None:
            s = scale[i] if scale[i] else 1.0
            v = (v - mean[i]) / s
        out.append(float(v))
    return out


def save_model(model: dict, path: Path | str | None = None) -> None:
    p = Path(path or MODEL_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(model, indent=1), encoding="utf-8")
    _cache.clear()


_cache: dict = {}
# DB-kaynaklı etkin model (Ayarlar → Kalibrasyon "Uygula"). "set"=False → dosya yedeği.
_OVERRIDE: dict = {"set": False, "model": None}


def valid_model(m: Any) -> bool:
    try:
        n = len(m["feature_names"])
        assert len(m["coef"]) == len(m["mean"]) == len(m["scale"]) == n
        float(m["intercept"])
        return True
    except Exception:
        return False


def set_active_override(model: dict | None, *, clear: bool = False) -> None:
    """Etkin modeli bellekte kur. `model=None` → model yok (filtre/gölge pasif); `clear` → dosya yedeği."""
    if clear:
        _OVERRIDE.update(set=False, model=None)
        return
    _OVERRIDE.update(set=True, model=model if valid_model(model) else None)


def active_source() -> str:
    if _OVERRIDE["set"]:
        return "db" if _OVERRIDE["model"] else "none"
    return "file" if Path(os.getenv("META_LABEL_MODEL_PATH") or MODEL_PATH).exists() else "none"


def load_model(path: Path | str | None = None) -> dict | None:
    """Etkin model: DB override (varsa) → JSON dosyası (mtime önbellekli). Yok/bozuk → None."""
    if path is None and _OVERRIDE["set"]:
        return _OVERRIDE["model"]
    p = Path(path or os.getenv("META_LABEL_MODEL_PATH") or MODEL_PATH)
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    hit = _cache.get(str(p))
    if hit and hit[0] == mt:
        return hit[1]
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
        n = len(m["feature_names"])
        assert len(m["coef"]) == len(m["mean"]) == len(m["scale"]) == n
        float(m["intercept"])
    except Exception:
        return None
    _cache[str(p)] = (mt, m)
    return m


def predict_proba(raw: dict, model: dict | None = None) -> float | None:
    model = model or load_model()
    if not model:
        return None
    x = vectorize(raw, model["feature_names"], model["mean"], model["scale"])
    z = float(model["intercept"]) + sum(w * v for w, v in zip(model["coef"], x))
    z = max(-30.0, min(30.0, z))
    return 1.0 / (1.0 + math.exp(-z))


def mode() -> str:
    m = os.getenv("META_LABEL_MODE", "shadow").strip().lower()
    return m if m in {"off", "shadow", "filter"} else "shadow"


def min_prob() -> float:
    return _f(os.getenv("META_LABEL_MIN_PROB", "0.55")) or 0.55


def decide(candidate: dict | None) -> tuple[float | None, bool]:
    """(olasılık, izin). off/model yok → (None, True); shadow → izin her zaman True."""
    try:
        md = mode()
        if md == "off":
            return None, True
        prob = predict_proba(extract_features(candidate))
        if prob is None:
            return None, True
        if md == "filter":
            return prob, prob >= min_prob()
        return prob, True
    except Exception:
        return None, True
