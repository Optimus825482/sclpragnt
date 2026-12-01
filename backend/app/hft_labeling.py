"""Düzeltme mi tepe mi? — otomatik etiketleme ve sembol davranış profili.

AMAÇ (kullanıcı sorusu 2026-12-01): yeni sembollerde de veri toplandıktan sonra
sistem **arka planda kendi kendine** etiketlesin: "bu geri çekilme düzeltme miydi,
tepe miydi?" ve buna göre o sembolün çıkış eşiğini belirlesin.

ÖLÇÜLEN GERÇEK (6 sembol, 60 gün): çekilmelerin **%60-77'si düzeltme** (fiyat
devam ediyor). Bu yüzden "her çekilmede çık" yanlış; eşik sembole göre seçilmeli.

YÖNTEM:
  1. `detect_events` — 1m fiyattan tepeleri ve **%0,8'lik ilk geri çekilme anını**
     bulur; sonucu etiketler: yeni tepe geldiyse DUZELTME(0), %2+ düştüyse TEPE(1).
  2. `policy_scan` — aday geri çekilme eşikleri (T) için "T aşıldığında çık"
     politikasının değerini ölçer: **karar anından 45 dk sonraki getiri**
     (exit = 0, hold = hold_ret). En negatif getiriyi veren T = en iyi çıkış eşiği.
  3. `build_behavior_profile` — sembolün davranış profili (taban tepe oranı,
     seçilen eşik, en iyi ayırt edici sürücü + J).
"""

from __future__ import annotations

import statistics

RETREAT_PCT = 0.8
LOOKBACK = 30
HORIZON = 45
REVERSAL_EXTRA_PCT = 2.0
MIN_EVENTS = 20

CANDIDATE_RETREATS = [0.8, 1.2, 1.6, 2.0, 2.5, 3.5, 5.0]
DRIVERS = ["depth_imbalance", "cvd", "buy_ratio", "big_net", "vol_ratio"]


def detect_events(px: dict[int, tuple], ft: dict[int, tuple]) -> list[dict]:
    """Tepeleri bul, ilk geri çekilme anını yakala, sonucu etiketle.

    px: {dakika: (high, low, close)} · ft: {dakika: (imb, cvd, buy_ratio, big_net, qv)}
    """
    ms = sorted(px)
    out: list[dict] = []
    for i in range(LOOKBACK + 15, len(ms) - HORIZON, 3):
        m = ms[i]
        high = px[m][0]
        prev = [px[x] for x in ms[i - LOOKBACK:i]]
        if not prev:
            continue
        lo = min(p[1] for p in prev)
        run_pct = (high / lo - 1) * 100
        if run_pct < 2.0 or high < max(p[0] for p in prev):
            continue
        j = None
        for k in range(i + 1, min(i + 40, len(ms))):
            if (high - px[ms[k]][1]) / high * 100 >= RETREAT_PCT:
                j = k
                break
        if j is None:
            continue
        mk = ms[j]
        wins = [ft[x] for x in ms[j - 5:j] if x in ft] if ft else []
        base = [ft[x] for x in ms[j - 30:j - 5] if x in ft] if ft else []
        # 2026-12-01: sürücü verisi SEYREK olabiliyor (20.160 dakikada 3.978 satır)
        # → "5 dakikada 3 özellik" şartı hiç sağlanmıyor ve HİÇ olay bulunamıyordu.
        # Etiketleme FİYAT ile yapılır; sürücüler yalnız elde varsa eklenir
        # (yoksa None → profil "yalnız fiyat" olur).
        fut = [px[x] for x in ms[j + 1:j + 1 + HORIZON]]
        if not fut:
            continue
        new_high = max(p[0] for p in fut) > high
        low_after = min(p[1] for p in fut)
        deeper = (high - low_after) / high * 100 >= RETREAT_PCT + REVERSAL_EXTRA_PCT
        if new_high and deeper:
            continue        # belirsiz olay
        label = 1 if (deeper and not new_high) else (0 if new_high else None)
        if label is None:
            continue
        hold_ret = (px[ms[min(j + HORIZON, len(ms) - 1)]][2] / px[mk][2] - 1) * 100
        cvd5 = sum((w[1] or 0) for w in wins) if wins else None
        br = [w[2] for w in wins if w[2] is not None]
        imb = [w[0] for w in wins if w[0] is not None]
        v5 = sum((w[4] or 0) for w in wins) if wins else None
        vb = (sum((w[4] or 0) for w in base) / max(1, len(base)) * 5) if base else 0.0
        out.append({
            "minute": mk, "peak": high, "label": label, "hold_ret": hold_ret,
            "run_pct": run_pct,
            "ret_pct": (high - px[mk][2]) / high * 100,
            "cvd_5m": cvd5,
            "buy_ratio": statistics.mean(br) if br else None,
            "depth_imbalance": statistics.mean(imb) if imb else None,
            "big_net_5m": sum((w[3] or 0) for w in wins) if wins else None,
            "vol_ratio": (v5 / vb) if (vb and v5 is not None) else None,
        })
    return out


def policy_scan(events: list[dict], thresholds: list[float] | None = None) -> dict:
    """Hangi geri çekilme eşiğinde çıkmak en iyi? (tut getirisi en negatif olan)."""
    ths = thresholds or CANDIDATE_RETREATS
    rows = []
    for t in ths:
        sel = [e for e in events if e["ret_pct"] >= t]
        if len(sel) < MIN_EVENTS:
            continue
        hold = statistics.mean(e["hold_ret"] for e in sel)
        tepe = 100 * sum(1 for e in sel if e["label"] == 1) / len(sel)
        rows.append({"retreat_pct": t, "n": len(sel),
                     "hold_ret": round(hold, 3), "tepe_orani": round(tepe, 1)})
    if not rows:
        return {"best": None, "rows": [], "base_tepe_orani": None}
    best = min(rows, key=lambda r: r["hold_ret"])
    # ÖNERİLEN eşik = tutmanın ZARAR olduğu **en küçük** geri çekilme.
    # (En negatif değil: daha erken çıkmak kârı daha çok korur.)
    negative = [r for r in rows if r["hold_ret"] < -0.05]
    rec = min(negative, key=lambda r: r["retreat_pct"]) if negative else None
    base = 100 * sum(1 for e in events if e["label"] == 1) / max(1, len(events))
    return {"best": best, "rows": rows, "recommended": rec,
            "base_tepe_orani": round(base, 1)}


def _youden(samples: list[tuple[float, int]], thr: float) -> float:
    pos = [v for v, y in samples if y == 1]
    neg = [v for v, y in samples if y == 0]
    if not pos or not neg:
        return 0.0
    tp = sum(1 for v, y in samples if y == 1 and v < thr) / len(pos)
    fp = sum(1 for v, y in samples if y == 0 and v < thr) / len(neg)
    return tp - fp


def build_behavior_profile(events: list[dict]) -> dict | None:
    """Sembol davranış profili: taban tepe oranı, en iyi çıkış eşiği, ayırt edici sürücü."""
    if len(events) < MIN_EVENTS:
        return None
    scan = policy_scan(events)
    best_driver = None
    for d in DRIVERS:
        sm = [(float(e[d]), e["label"]) for e in events if e.get(d) is not None]
        if len(sm) < MIN_EVENTS:
            continue
        vals = sorted({round(v, 4) for v, _ in sm})
        if len(vals) > 40:
            step = max(1, len(vals) // 40)
            vals = vals[::step]
        best = max(((_youden(sm, v), v) for v in vals), default=None)
        if best and (best_driver is None or best[0] > best_driver["j"]):
            best_driver = {"name": d, "threshold": best[1], "j": round(best[0], 3)}
    rec = scan.get("recommended")
    return {
        "events": len(events),
        "base_tepe_orani": scan["base_tepe_orani"],
        # Çıkış kenarı var mı? (tutmanın zarar olduğu bir eşik bulundu mu)
        "exit_edge": bool(rec),
        "best_retreat_pct": rec["retreat_pct"] if rec else (scan["best"]["retreat_pct"] if scan["best"] else None),
        "hold_ret_at_best": rec["hold_ret"] if rec else (scan["best"]["hold_ret"] if scan["best"] else None),
        "driver": best_driver,
        "rows": scan["rows"],
    }
