"""Büyük Hareket konsensüs sinyali → otonom PAPER girişi (2026-12-06, kullanıcı).

Üç radar aynı TRY sembolünde kısa bir pencerede buluşursa auto_paper açılır:

  1. Canlı Nabız — Ham Keşif (`state.pulse`, saniyelik ham momentum)
  2. Büyük Hareket tohumu (`large_move_paper.Tracker`: 30 dk medyana göre +%3
     sert kırılım veya 3 saatlik dibe göre +%5 kademeli kırılım)
  3. Vadeli Ateşleme KIVILCIM/ATEŞLEME aşaması

Büyük Hareket'in eski +%15 paper defteri tepeden aldığı için zarar etti
(N=129, −92,8 bps); burada giriş, tohum bazının en fazla +%5 üstünde yapılır
(kovalama tavanı). Hacim bandı, 1 dk teyit ve diğer risk kapıları
`auto_paper.try_open_from_notification` içinde aynen uygulanır. BTC rejim
kapısı YOKTUR. Yalnız PAPER — gerçek emir göndermez.

Bayraklar:
  LARGE_MOVE_CONFLUENCE_ENABLED         vars. 1
  LARGE_MOVE_CONFLUENCE_WINDOW_MIN      vars. 10  (Nabız ve tohum tazeliği)
  LARGE_MOVE_CONFLUENCE_MAX_CHASE_PCT   vars. 5.0 (tohum bazına göre)
  LARGE_MOVE_CONFLUENCE_TARGET_PCT      vars. 2.5
"""

from __future__ import annotations

import logging
import os
import time

logger = logging.getLogger(__name__)

SOURCE = "large_move_confluence"
_STAGES = ("IGNITION", "BUILDING")

#: sembol → son Nabız görülme zamanı (epoch sn)
_PULSE_SEEN: dict[str, float] = {}
#: sembol → {"seed_ms", "base", "seen_at"}
_SEEDS: dict[str, dict] = {}
#: (sembol, seed_ms) → girişi denenmiş tohumlar (tohum başına tek giriş)
_FIRED: set[tuple[str, int]] = set()
STATS: dict = {"attempted": 0, "opened": 0, "blocked": {}, "last": None}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    raw = os.getenv("LARGE_MOVE_CONFLUENCE_ENABLED", "1")
    return str(raw).strip().lower() not in {"0", "false", "no", "off", ""}


def window_sec() -> float:
    return max(60.0, _env_float("LARGE_MOVE_CONFLUENCE_WINDOW_MIN", 10.0) * 60.0)


def max_chase_pct() -> float:
    return _env_float("LARGE_MOVE_CONFLUENCE_MAX_CHASE_PCT", 5.0)


def target_pct() -> float:
    return _env_float("LARGE_MOVE_CONFLUENCE_TARGET_PCT", 2.5)


def _norm(symbol) -> str:
    return str(symbol or "").replace("_", "").replace("-", "").upper()


def _prune(now: float) -> None:
    win = window_sec()
    for sym in [s for s, t in _PULSE_SEEN.items() if now - t > win]:
        _PULSE_SEEN.pop(sym, None)
    for sym in [s for s, d in _SEEDS.items() if now - d["seen_at"] > win]:
        _SEEDS.pop(sym, None)
    if len(_FIRED) > 2000:
        _FIRED.clear()


def note_pulse(symbols, now: float | None = None) -> None:
    """Canlı Nabız listesinde görülen sembolleri kaydeder."""
    now = time.time() if now is None else now
    for raw in symbols or []:
        sym = _norm(raw)
        if sym:
            _PULSE_SEEN[sym] = now


def note_seed(symbol: str, seed_ms: int, base: float, now: float | None = None) -> None:
    """Büyük Hareket tohumu (yeni hareket bölümü) kaydeder."""
    now = time.time() if now is None else now
    sym = _norm(symbol)
    if not sym or not base or base <= 0:
        return
    prev = _SEEDS.get(sym)
    if prev and prev["seed_ms"] == int(seed_ms):
        return
    _SEEDS[sym] = {"seed_ms": int(seed_ms), "base": float(base), "seen_at": now}


def seed_symbols(now: float | None = None) -> list[str]:
    """Vadeli Ateşleme taramasına eklenecek taze tohum sembolleri."""
    now = time.time() if now is None else now
    _prune(now)
    return sorted(_SEEDS)


def match(row: dict, price: float, now: float | None = None) -> dict | None:
    """Ateşleme satırı için konsensüs kanıtı (yoksa None). Saf fonksiyon (durum okur)."""
    now = time.time() if now is None else now
    _prune(now)
    sym = _norm(row.get("symbol"))
    stage = str(row.get("stage") or "").upper()
    if stage not in _STAGES or sym not in _PULSE_SEEN:
        return None
    seed = _SEEDS.get(sym)
    if not seed or (sym, seed["seed_ms"]) in _FIRED:
        return None
    if price <= 0:
        return None
    rise_pct = (price / seed["base"] - 1.0) * 100.0
    if rise_pct > max_chase_pct():
        return {"blocked": "chase_cap", "rise_pct": round(rise_pct, 2)}
    return {
        "seed_ms": seed["seed_ms"],
        "base": seed["base"],
        "rise_from_base_pct": round(rise_pct, 2),
        "pulse_age_sec": round(now - _PULSE_SEEN[sym], 1),
        "seed_age_sec": round(now - seed["seen_at"], 1),
    }


def _bump(reason: str) -> None:
    STATS["blocked"][reason] = STATS["blocked"].get(reason, 0) + 1


async def dispatch(rows: list[dict], build_envelope) -> set[str]:
    """KIVILCIM/ATEŞLEME satırlarında konsensüs arar, bulduklarında paper açar.

    `build_envelope(row)` Vadeli Ateşleme zarfını kurar; burada kaynak ve skor
    konsensüse çevrilir. Açılan sembolleri döndürür. Hata fırlatmaz."""
    opened: set[str] = set()
    if not enabled():
        return opened
    from app.routers import auto_paper

    now = time.time()
    for row in rows or []:
        if str(row.get("stage") or "").upper() not in _STAGES:
            continue
        sym = _norm(row.get("symbol"))
        if sym not in _PULSE_SEEN or sym not in _SEEDS:
            continue
        notif = build_envelope(row)
        if notif is None:
            continue
        evidence = match(row, float(notif.get("price") or 0.0), now)
        if evidence is None:
            continue
        seed_key = (sym, _SEEDS[sym]["seed_ms"])
        if "blocked" in evidence:
            # Tavan aşıldı: bu tohum bölümü için bir daha deneme.
            _FIRED.add(seed_key)
            _bump("chase_cap")
            STATS["last"] = {"symbol": sym, "status": "blocked", "reason": "chase_cap", "at": now, **evidence}
            continue
        _FIRED.add(seed_key)
        stage = str(row.get("stage") or "").upper()
        score = 88.0 if stage == "IGNITION" else 85.0
        tgt = target_pct()
        ev = dict(notif.get("scan_evidence") or {})
        ev.update({"sources": ["pulse", "large_move", "futures_ignition"], "confluence": evidence,
                   "score": score, "target_pct": tgt})
        notif = {
            **notif,
            "title": f"🎯 Büyük Hareket Konsensüs · {notif.get('stage_label') or stage} · {sym}",
            "message": (f"Nabız + Büyük Hareket tohumu (+%{evidence['rise_from_base_pct']}) + "
                        f"{notif.get('stage_label') or stage}"),
            "tag": f"lm-confluence-{sym}",
            "score": score,
            "target_pct": tgt,
            "scan_evidence": ev,
            "source": SOURCE,
            "mode": SOURCE,
            "notification_key": f"lmc:{sym}:{stage}:{evidence['seed_ms']}",
            "push_skipped_reason": "large_move_confluence_no_push",
        }
        STATS["attempted"] += 1
        try:
            result = await auto_paper.try_open_from_notification(notif)
        except Exception as exc:  # noqa: BLE001
            logger.warning("large_move_confluence paper hatası (%s): %s", sym, exc)
            result = {"status": "blocked", "reason": "paper_error"}
        status = (result or {}).get("status")
        reason = (result or {}).get("reason") or ("opened" if status == "opened" else "paper_not_opened")
        STATS["last"] = {"symbol": sym, "stage": stage, "status": status, "reason": reason, "at": now}
        if status == "opened":
            STATS["opened"] += 1
            opened.add(sym)
            logger.info("Büyük Hareket konsensüs paper AÇILDI %s (%s, +%%%s)", sym, stage,
                        evidence["rise_from_base_pct"])
        else:
            _bump(reason)
    return opened


def snapshot() -> dict:
    return {
        "enabled": enabled(),
        "window_min": round(window_sec() / 60.0, 1),
        "max_chase_pct": max_chase_pct(),
        "target_pct": target_pct(),
        "pulse_count": len(_PULSE_SEEN),
        "seed_count": len(_SEEDS),
        "attempted": STATS["attempted"],
        "opened": STATS["opened"],
        "blocked": dict(STATS["blocked"]),
        "last": STATS["last"],
    }
