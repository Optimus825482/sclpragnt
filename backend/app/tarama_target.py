"""TARAMA hedef modeli (pT) → otonom PAPER girişi (2026-12-08, Erkan).

D:\\TARAMA panelinin ana sinyal modelinin Python kopyası (`lib/target-live.ts`
+ `lib/ml.ts::buildVector`). Model: 60 dk içinde brüt +%1,65'e (net +%1,35,
maliyet %0,30) değme olasılığı (pT, izotonik kalibre GBDT) ve işlem başına
net beklenti (netEv, ayrı GBDT). Eğitim verisi TRY spot 5 dk mumları + vadeli
fonlama oranı; model dosyası `data/tarama/target_live_model.json` TARAMA'daki
dosyanın birebir kopyasıdır (yeniden eğitimde ikisi birlikte güncellenir).

Akış: her yeni 5 dk mumda (kapanıştan ~20 sn sonra) likit TRY evreni
(TARAMA eğitim evreni ∩ 24s hacim ≥ 5M TRY) bir kez puanlanır. TARAMA'nın
kaydettiği "ana sinyal" kuralı aynen: pT ≥ %50, model eşiği (pT ≥ minHit,
netEv ≥ minEv) ve fiyat şu an düşmüyor. Geçenler
`auto_paper.try_open_from_notification` ile açılır (source="tarama_target");
hacim bandı, 1 dk teyit, ATR stop/tavan, risk boyutu, dedup ve açık pozisyon
tavanı auto_paper içinde aynen uygulanır. BTC rejim kapısı YOKTUR.
Yalnız PAPER — gerçek emir göndermez.

TARAMA batch testi (30 Kas–5 Ara, örneklem dışı): eşik üstü %50+ sinyal
+%0,54/sinyal net, günde ~128 sinyal (60 dk tutma, stop yok varsayımıyla).
Paper'da auto_paper'ın kendi çıkışlarıyla çalıştığı için sonuç farklı olabilir;
raporlarda "TARAMA" rozetiyle ayrışır.

Bayraklar (os.getenv):
  TARAMA_TARGET_ENABLED        vars. 1
  TARAMA_TARGET_MIN_P          vars. 0.5   (ana sinyal olasılık tabanı)
  TARAMA_TARGET_COOLDOWN_MIN   vars. 60    (sembol başına, açılış sonrası)
  TARAMA_TARGET_MIN_QUOTE_TRY  vars. 5e6   (24s TRY hacim tabanı)
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import struct
import time
import urllib.request
from pathlib import Path

logger = logging.getLogger("scalper.tarama_target")

SOURCE = "tarama_target"
BAR_MS = 5 * 60_000
BAR_DELAY_SEC = 20.0
KLINE_LIMIT = 240
CONCURRENCY = 4

_DATA = Path(__file__).resolve().parent / "data" / "tarama"
_MODEL: dict | None = None
_FUT_MAP: dict[str, str] | None = None

_LAST_OPEN_AT: dict[str, float] = {}
STATS: dict = {"bars": 0, "scored": 0, "signals": 0, "attempted": 0, "opened": 0,
               "blocked": {}, "last_bar": None, "last": None, "top": []}


# ---------------------------------------------------------------------------
# Ayarlar
# ---------------------------------------------------------------------------
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return str(os.getenv("TARAMA_TARGET_ENABLED", "1")).strip().lower() not in {"0", "false", "no", "off", ""}


def min_p() -> float:
    return _env_float("TARAMA_TARGET_MIN_P", 0.5)


def cooldown_sec() -> float:
    return max(0.0, _env_float("TARAMA_TARGET_COOLDOWN_MIN", 60.0) * 60.0)


def min_quote_try() -> float:
    return _env_float("TARAMA_TARGET_MIN_QUOTE_TRY", 5e6)


# ---------------------------------------------------------------------------
# Model (target-live.ts birebir)
# ---------------------------------------------------------------------------
def _check_ensemble(name: str, ens: dict, n_feat: int) -> None:
    if not math.isfinite(float(ens.get("baseline", float("nan")))) or not ens.get("trees"):
        raise ValueError(f"tarama model {name}: ağaç yok")
    for tree in ens["trees"]:
        for node in tree:
            if len(node) == 1:
                continue
            fi, _thr, left, right = node[0], node[1], node[2], node[3]
            if fi < 0 or fi >= n_feat or left >= len(tree) or right >= len(tree):
                raise ValueError(f"tarama model {name}: geçersiz düğüm")


def model() -> dict:
    global _MODEL
    if _MODEL is None:
        m = json.loads((_DATA / "target_live_model.json").read_text(encoding="utf-8"))
        n = len(m["features"])
        _check_ensemble("hit", m["hit"], n)
        _check_ensemble("ev", m["ev"], n)
        if not m.get("isoX") or len(m["isoX"]) != len(m.get("isoY") or []):
            raise ValueError("tarama model: izotonik tablo eksik")
        _MODEL = m
    return _MODEL


def futures_map() -> dict[str, str]:
    global _FUT_MAP
    if _FUT_MAP is None:
        _FUT_MAP = json.loads((_DATA / "futures_map.json").read_text(encoding="utf-8"))
    return _FUT_MAP


_F32_MAX = 3.4028234663852886e38


def _fround(v: float) -> float:
    """JS Math.fround eşdeğeri; sonlu olmayan değer NaN (= eksik) olur."""
    if not math.isfinite(v):
        return math.nan
    if abs(v) > _F32_MAX:
        return math.copysign(math.inf, v)
    return struct.unpack("f", struct.pack("f", v))[0]


def _predict(ens: dict, x: list[float]) -> float:
    value = float(ens["baseline"])
    for tree in ens["trees"]:
        node = tree[0]
        while len(node) != 1:
            fi, thr, left, right, missing_left = node
            f = x[fi]
            go_left = missing_left if math.isnan(f) else f <= thr
            node = tree[left if go_left else right]
        value += node[0]
    return value


def _calibrate(p: float) -> float:
    m = model()
    xs, ys = m["isoX"], m["isoY"]
    lo, hi = 0, len(xs) - 1
    if p <= xs[lo]:
        return ys[lo]
    if p >= xs[hi]:
        return ys[hi]
    while hi - lo > 1:
        mid = (hi + lo) >> 1
        if xs[mid] <= p:
            lo = mid
        else:
            hi = mid
    span = xs[hi] - xs[lo]
    return ys[lo] + (ys[hi] - ys[lo]) * (p - xs[lo]) / span if span > 0 else ys[lo]


def predict_target(vector: list[float]) -> dict:
    m = model()
    if len(vector) != len(m["features"]):
        raise ValueError(f"tarama model: {len(m['features'])} özellik bekleniyordu, {len(vector)} geldi")
    x = [_fround(float(v)) for v in vector]
    raw = 1.0 / (1.0 + math.exp(-_predict(m["hit"], x)))
    p = _calibrate(raw)
    net_ev = _predict(m["ev"], x)
    return {"p": p, "net_ev": net_ev, "eta": m["eta"],
            "qualified": p >= m["minHit"] and net_ev >= m["minEv"]}


# ---------------------------------------------------------------------------
# Özellikler (ml.ts::indicators + buildVector, spot yolu → gerçek ADX)
# ---------------------------------------------------------------------------
def _ema(v: list[float], p: int) -> float:
    k = 2.0 / (p + 1)
    e = v[0]
    for x in v[1:]:
        e = x * k + e * (1 - k)
    return e


def _sma(v: list[float], p: int) -> float:
    s = v[-p:]
    return sum(s) / len(s)


def _stdev_last(v: list[float], p: int) -> float:
    w = v[-p:]
    m = sum(w) / len(w)
    return math.sqrt(sum((a - m) ** 2 for a in w) / len(w))


def _rma(v: list[float], p: int) -> float:
    o = v[0]
    a = 1.0 / p
    for x in v[1:]:
        o = x * a + o * (1 - a)
    return o


def _indicators(h: list[float], l: list[float], c: list[float], v: list[float]) -> dict:
    n = len(c)
    tp = [(h[i] + l[i] + c[i]) / 3 for i in range(n)]
    rmf = [tp[i] * v[i] for i in range(n)]
    pos = neg = 0.0
    for i in range(n - 14, n):
        if rmf[i] > rmf[i - 1]:
            pos += rmf[i]
        elif rmf[i] < rmf[i - 1]:
            neg += rmf[i]
    mfi = 100 - 100 / (1 + pos / neg) if neg > 0 else 100.0
    vm = _sma(v, 20)
    vs = _stdev_last(v, 20)
    volz = (v[n - 1] - vm) / vs if vs > 0 else 0.0
    wh, wl = h[-26:], l[-26:]
    since_hi = len(wh) - 1 - wh.index(max(wh))
    since_lo = len(wl) - 1 - wl.index(min(wl))
    aroon = (100 * (25 - since_hi)) / 25 - (100 * (25 - since_lo)) / 25
    bm, bs = _sma(c, 20), _stdev_last(c, 20)
    bbw = (4 * bs) / bm * 100 if bm > 0 else 0.0
    y = c[-20:]
    xm, ym = 9.5, sum(y) / 20
    num = sum((k - xm) * (y[k] - ym) for k in range(20))
    den = sum((k - xm) ** 2 for k in range(20))
    slope = (num / den) / ym * 100 if den else 0.0
    tr = 0.0
    for k in range(n - 14, n):
        tr += max(h[k] - l[k], abs(h[k] - c[k - 1]), abs(l[k] - c[k - 1]))
    rng = max(h[-14:]) - min(l[-14:])
    chop = (100 * math.log10(tr / rng)) / math.log10(14) if rng > 0 and tr > 0 else 0.0
    trs, pdm, ndm = [0.0], [0.0], [0.0]
    for i in range(1, n):
        trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        ndm.append(dn if dn > up and dn > 0 else 0.0)
    atr = _rma(trs, 14)
    plus = minus = adx = 0.0
    for i in range(1, n):
        plus += (pdm[i] - plus) / 14
        minus += (ndm[i] - minus) / 14
        total = plus + minus
        directional = 100 * abs(plus - minus) / total if total > 0 else 0.0
        adx += (directional - adx) / 14
    atr_pct = (atr / c[n - 1]) * 100 if c[n - 1] else 0.0
    return {"mfi": mfi, "volz": volz, "aroon": aroon, "bbw": bbw, "slope": slope,
            "chop": chop, "adx": adx, "atr_pct": atr_pct}


def _regime(adx: float, chop: float, price: float, e20: float) -> str:
    if adx >= 25 and price > e20:
        return "bull_trend"
    if adx >= 25 and price < e20:
        return "bear_trend"
    if chop >= 50:
        return "range"
    return "transition"


def build_vector(closed: list, funding_pct: float) -> list[float]:
    """Kapalı 5 dk spot mumlarından (Binance kline satırları) model vektörü."""
    cl = [float(k[4]) for k in closed]
    hl = [float(k[2]) for k in closed]
    ll = [float(k[3]) for k in closed]
    vol = [float(k[5]) for k in closed]
    qv = [float(k[7]) for k in closed]
    n = len(cl)
    s0 = cl[-1]

    def ret(back: int) -> float:
        prev = cl[n - 1 - back] if n - 1 - back >= 0 else s0
        return (s0 - prev) / prev * 100

    e20, s99 = _ema(cl, 20), _sma(cl, 99)
    hi20 = max(hl[-20:])
    ind = _indicators(hl, ll, cl, vol)
    lr = [math.log(cl[i] / cl[i - 1]) for i in range(max(1, n - 12), n)]
    if len(lr) > 1:
        mlr = sum(lr) / len(lr)
        rvol = math.sqrt(sum((a - mlr) ** 2 for a in lr) / len(lr)) * 100
    else:
        rvol = 0.0
    vr = qv[n - 1] / qv[n - 2] if qv[n - 2] > 0 and math.isfinite(qv[n - 1]) else 1.0
    cvd = 100 * float(closed[-1][10]) / qv[n - 1] if qv[n - 1] > 0 else 50.0
    regime = _regime(ind["adx"], ind["chop"], s0, e20)
    base = {
        "ret15": ret(3), "ret1h": ret(12), "ret4h": ret(48),
        "ema20_dist": (s0 - e20) / e20 * 100 if e20 else 0.0,
        "sma99_dist": (s0 - s99) / s99 * 100 if s99 else 0.0,
        "high20_dist": (s0 - hi20) / hi20 * 100,
        "vol_ratio": vr, "atr_pct": ind["atr_pct"], "rvol": rvol, "cvd_buy": cvd,
        "funding": funding_pct, "mfi14": ind["mfi"], "vol_z20": ind["volz"], "aroon25": ind["aroon"],
        "bb_width20": ind["bbw"], "struct_slope20": ind["slope"], "choppiness14": ind["chop"],
        "adx14": ind["adx"],
    }
    out = []
    for f in model()["features"]:
        if f.startswith("rg_"):
            out.append(1.0 if regime == f[3:] else 0.0)
        else:
            out.append(float(base.get(f, 0.0)))
    return out


def evaluate(symbol: str, klines: list, funding_pct: float, now_ms: float | None = None) -> dict | None:
    """Tek sembol puanı. Yetersiz veri → None. Saf fonksiyon (ağ yok)."""
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    closed = [k for k in klines if float(k[6]) < now_ms]
    if len(closed) < 99 or not math.isfinite(funding_pct):
        return None
    s0 = float(closed[-1][4])
    live = float(klines[-1][4]) if klines else s0
    live = live if live > 0 else s0
    open_bar_open = float(klines[-1][1]) if klines else s0
    pred = predict_target(build_vector(closed, funding_pct))
    if not (math.isfinite(pred["p"]) and math.isfinite(pred["net_ev"])):
        return None
    live_chg = (live / s0 - 1) * 100 if s0 > 0 else 0.0
    bar_chg = (live / open_bar_open - 1) * 100 if open_bar_open > 0 else 0.0
    # scanner.ts: tek aşağı tick DÜŞER saydırmasın (küçük bant)
    falling = live_chg <= -0.15 or (live_chg <= -0.05 and bar_chg <= -0.05)
    return {"symbol": symbol, "price": live, "p": pred["p"], "net_ev": pred["net_ev"],
            "eta": pred["eta"], "qualified": pred["qualified"], "falling": falling,
            "bar_ms": int(float(closed[-1][0]))}


def is_signal(row: dict) -> bool:
    return bool(row and row["qualified"] and row["p"] >= min_p() and not row["falling"])


# ---------------------------------------------------------------------------
# Veri
# ---------------------------------------------------------------------------
def _funding_all_sync() -> dict[str, float]:
    req = urllib.request.Request("https://fapi.binance.com/fapi/v1/premiumIndex",
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        rows = json.loads(resp.read().decode("utf-8"))
    out: dict[str, float] = {}
    for r in rows or []:
        try:
            out[str(r["symbol"])] = float(r["lastFundingRate"]) * 100
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def _liquid_universe() -> list[str]:
    from app import binance_public

    fmap = futures_map()
    rows = await binance_public.ticker_24h()
    floor = min_quote_try()
    out = []
    for t in rows or []:
        sym = str(t.get("symbol") or "")
        if sym in fmap:
            try:
                if float(t.get("quoteVolume") or 0) >= floor:
                    out.append(sym)
            except (TypeError, ValueError):
                continue
    return sorted(out)


async def scan_bar() -> list[dict]:
    """Likit evreni bir kez puanlar; sinyal satırlarını (pT azalan) döndürür."""
    from app import binance_public

    syms = await _liquid_universe()
    funding = await asyncio.to_thread(_funding_all_sync)
    fmap = futures_map()
    sem = asyncio.Semaphore(CONCURRENCY)
    now_ms = time.time() * 1000

    async def one(sym: str):
        fr = funding.get(fmap[sym])
        if fr is None:
            return None
        async with sem:
            try:
                kl = await binance_public.klines(sym, "5m", KLINE_LIMIT)
                return evaluate(sym, kl, fr, now_ms)
            except Exception as exc:  # noqa: BLE001
                logger.debug("tarama_target %s puanlanamadı: %s", sym, exc)
                return None

    scored = [r for r in await asyncio.gather(*(one(s) for s in syms)) if r]
    STATS["scored"] = len(scored)
    STATS["top"] = [{"symbol": r["symbol"], "p": round(r["p"], 3), "net_ev": round(r["net_ev"], 3)}
                    for r in sorted(scored, key=lambda r: r["net_ev"], reverse=True)[:5]]
    sig = sorted((r for r in scored if is_signal(r)), key=lambda r: r["p"], reverse=True)
    STATS["signals"] += len(sig)
    return sig


# ---------------------------------------------------------------------------
# Paper
# ---------------------------------------------------------------------------
def build_envelope(row: dict) -> dict:
    sym = row["symbol"]
    price = float(row["price"])
    try:
        from app.state import market as _market

        last = float((_market.get_ticker(sym) or {}).get("last_price") or 0.0)
        if last > 0:
            price = last
    except Exception:  # noqa: BLE001
        pass
    atr_pct = None
    try:
        from app.routers import auto_paper as _ap

        atr_pct = _ap._atr_pct_15m_cached(sym, price)
    except Exception:  # noqa: BLE001 — ATR yoksa auto_paper fail-open
        atr_pct = None
    m = model()
    p = float(row["p"])
    # auto_paper min_score kapısı için ölçek: pT %50 → 80, %100 → 100.
    score = round(min(100.0, 80.0 + 40.0 * (p - 0.5)), 1)
    now = time.time()
    evidence = {"sources": [SOURCE], "p_target": round(p, 4), "net_ev_pct": round(float(row["net_ev"]), 4),
                "eta_min": round(float(row["eta"]), 1), "gross_target_pct": m["gross"],
                "bar_ms": row["bar_ms"], "score": score, "price": price, "atr_pct_15m": atr_pct,
                "detected_at": now}
    return {
        "symbol": sym,
        "title": f"🎯 TARAMA · pT %{p * 100:.0f} · {sym}",
        "message": f"60 dk içinde +%{m['gross']} olasılığı %{p * 100:.0f} · net beklenti %{row['net_ev']:.2f}",
        "tag": f"tarama-target-{sym}",
        "url": f"/symbol-analysis?symbol={sym}",
        "score": score,
        "scan_evidence": evidence,
        "target_pct": float(m["gross"]),
        "horizon_minutes": 60,
        "price": price,
        "source": SOURCE,
        "mode": SOURCE,
        "notification_key": f"tt:{sym}:{row['bar_ms']}",
        "detected_at": now,
        "sent_via_push": False,
        "push_skipped_reason": "tarama_target_no_push",
        "atr_pct": atr_pct,
    }


def _bump(reason: str) -> None:
    STATS["blocked"][reason] = STATS["blocked"].get(reason, 0) + 1


async def dispatch(rows: list[dict]) -> set[str]:
    """Sinyal satırları için paper açmayı dener. Açılan sembolleri döndürür. Hata fırlatmaz."""
    opened: set[str] = set()
    if not enabled():
        return opened
    from app.routers import auto_paper

    now = time.time()
    for row in rows or []:
        sym = row["symbol"]
        last = _LAST_OPEN_AT.get(sym)
        if last is not None and now - last < cooldown_sec():
            _bump("cooldown")
            continue
        notif = build_envelope(row)
        STATS["attempted"] += 1
        try:
            result = await auto_paper.try_open_from_notification(notif)
        except Exception as exc:  # noqa: BLE001
            logger.warning("tarama_target paper hatası (%s): %s", sym, exc)
            result = {"status": "blocked", "reason": "paper_error"}
        status = (result or {}).get("status")
        reason = (result or {}).get("reason") or ("opened" if status == "opened" else "paper_not_opened")
        STATS["last"] = {"symbol": sym, "p": round(row["p"], 3), "status": status, "reason": reason, "at": now}
        if status == "opened":
            STATS["opened"] += 1
            _LAST_OPEN_AT[sym] = now
            opened.add(sym)
            logger.info("TARAMA paper AÇILDI %s (pT %.2f, netEv %.2f)", sym, row["p"], row["net_ev"])
        else:
            _bump(reason)
    return opened


async def run_background_loop() -> None:
    """Her yeni 5 dk mumda bir tarama + paper denemesi."""
    await asyncio.sleep(30)
    last_bar = 0
    while True:
        try:
            bar = int(time.time() * 1000 // BAR_MS * BAR_MS)
            if enabled() and bar != last_bar and time.time() * 1000 - bar >= BAR_DELAY_SEC * 1000:
                last_bar = bar
                rows = await scan_bar()
                STATS["bars"] += 1
                STATS["last_bar"] = bar
                await dispatch(rows)
                try:
                    from app import metrics

                    metrics.beat("tarama_target_loop")
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("tarama_target_loop hata: %s", exc)
        await asyncio.sleep(10)


def snapshot() -> dict:
    m = model()
    return {"enabled": enabled(), "min_p": min_p(), "cooldown_min": cooldown_sec() / 60.0,
            "gross_target_pct": m["gross"], "min_hit": m["minHit"], "min_ev": m["minEv"],
            "universe": len(futures_map()), **{k: STATS[k] for k in STATS}}
