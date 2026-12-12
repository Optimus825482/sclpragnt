"""Tarama snapshot rozet sinyali (TEMİZ A++ / ROKET / A+) → KAPISIZ otonom PAPER (2026-12-10, Erkan).

BinanceTRMonitor masaüstü uygulamasının tarama skorunun birebir Python kopyası
(`binance-tr-app/src/scanner.rs::run_scan` + `analyze_candidate`). Evren ve
skor aynen:

  Evren  : global Binance TRY çiftleri (stabil/kaldıraçlı hariç), 24s hacim
           ≥ 5M TRY, USDT karşılığı olan; 24s değişime göre ilk 16.
  Veri   : TRY 5 dk mum ×200 (son mum açık), USDT spot 5 dk ×6, vadeli 5 dk ×6.
  trend  : fiyat EMA20 üstünde +2 (≥ %5 uzaksa +1), değilse −1
  mom    : r15 / r1h / r4h içinde pozitif sayısı 3→+2, 2→+1, 1→−1, 0→−2
  global : g_buy (USDT spot son 2 kapalı mumda alıcı payı %) ≥55→+2, ≥45→+1,
           ≥42→0, ≥38→−1, yoksa −2; veri yoksa 0
  fut    : f_ratio (vadeli son kapalı mum alıcı/satıcı) ≥1,6→+2, ≥1,3→+1,
           ≥0,8→0, ≥0,6→−1, yoksa −2; veri yoksa 0
  trap   : f_ratio ≥1,45 ve g_buy <45 → −2; f_ratio ≥1,3 ve g_buy ≥52 → +2
  high   : 20 mum tepesine uzaklık > −%2 → +2, > −%5 → +1, > −%8 → 0, yoksa −1
  vol    : son mum hacmi / önceki mum hacmi ≥ 1 → +1
  skor_v1: toplam (eski skor; yalnız gösterim)

Skor V2.5 (`score`, 0–100, taban 48; `score_v2`): trend/yapı, hacim profili, alıcı
akışı + 1 sa olasılık, vadeli baz/fonlama, tuzak, ADR kullanımı ve emir defteri
cezaları + devamlılık katmanı (BTC'ye göre 1 sa güç, LinReg R², sıkışma, hacim).
≥ 70 YÜKSELİR, ≥ 82 altın, 58–69 YÜKSELİR*.
  vol_regime : ATR14% son 100 mumun ATR% dağılımında ≥ p66 HIGH, ≤ p33 LOW

Giriş: yalnız masaüstü uygulamasının V3 tek çatı rozet kuralları (scanner.rs
"V3 Unified Badge System", `main.rs` rozet sırası) paper açar; düz YÜKSELİR açmaz.
Her rozet: uyarı yok, tuzak yok, Skor V2.5 ≥ 70. Sade ROKET kaldırıldı.
V3.1: TEMİZ A++, ELİT SKOR ve ham roket için 1 sa hedef (h60 yukarı) ≥ %1,2 şartı.

  şişme koşulu : ch24 ≥ 15 ve chop14 < 42 ve atr14% ≥ 1,2
  PARABOLİK    : şişme koşulu + tuzak yok, baz > −%1, SuperTrend boğa, CVD20 > 0,
                 alıcı payı ≥ %55 (gerçek ralli devamı; giriş rozeti, en yüksek öncelik)
  uyarı        : ŞİŞMİŞ  = şişme koşulu ve PARABOLİK değil
                 TESTERE = chop14 ≥ 62            → uyarılı satır HİÇ açmaz
  ortak        : giriş rozetlerinde baz > −%1 (aşırı negatif baz dump tuzağı)
  ham roket    : atr14% ≥ 1,4, VPVR ABOVE_VA, EMA dizilimi boğa, baz > −%0,1
  2. DALGA     : 1 sa hedef ≥ %1,2, 4 sa getiri ≥ %4, EMA dizilimi ve SuperTrend boğa,
                 20 mum zirvesine uzaklık ≥ −%3,5, EMA20'ye uzaklık 0–%3, ch24 < 18,
                 VPVR ABOVE_VA, MACD histogramı yükseliyor (yüksek bayrak kırılımı)
  ERKEN ROKET  : ham roket ve ch24 < 18 ve Ichimoku ABOVE ve −DI14 < 20 ve
                 BTC'ye göre 4 sa fark ≥ %3
  TEMİZ A++    : VPVR ABOVE_VA, baz > −%0,1 ve (ch24 < 12 veya h60 olasılık ≥ %58)
  A+ ROKET     : ham roket ve A+ birlikte
  ELİT SKOR    : skor ≥ 84 (uyarı ve tuzak yok)
  A+ YÜKSELİR  : h60 olasılık ≥ %60, h60 yukarı ≥ %1,5, RSI14 ≥ 62, CVD20 > 0,
                 SuperTrend boğa, Ichimoku INSIDE değil

h60 (1 sa ufuk): scanner 16.000 yollu Monte Carlo koşturur; burada aynı
GBM'in kapalı formu kullanılır (aynı beklenti, örnekleme gürültüsü yok).
Sembol en az 10 dk rozetsizken rozete geçince paper açılır. Rozet
`notification_key` (`sr:<SEMBOL>:V4.2.<ROZET>:<ms>`) ve kanıtta saklanır.
`scan_snapshots.csv` (45 saat) üzerinde: 333 rozet geçişi, 60 dk ileri getiri
ort. +%0,90 (TEMİZ 171 olay +%0,74; A+ 136 olay +%1,35; ROKET 19 ve ERKEN 7
olay eksi, örnek çok küçük). Komisyon/kayma hariç, tek piyasa dönemi.

Erkan'ın isteği: hiçbir giriş kapısına takılmadan paper açsın. Bu kaynak
`auto_paper.try_open_from_notification` içinde `_open_ungated` yoluna gider:
skor / ATR / dedup / rejim / LLM / sessiz saat / cooldown / küme / tazelik /
MTF / max açık pozisyon / likidite / hacim bandı / 1 dk teyit / maker
kapılarının HİÇBİRİ uygulanmaz. Kalan yalnız yapısal sınırlar: otonom paper
ana şalteri, sembolde zaten açık pozisyon, min emir tutarı.
Yalnız PAPER — gerçek emir göndermez.

Bayraklar (os.getenv):
  SNAPSHOT_RISE_ENABLED         vars. 1
  SNAPSHOT_RISE_GAP_MIN         vars. 10   ("yeni geçiş" için sinyalsiz süre)
  SNAPSHOT_RISE_COOLDOWN_MIN    vars. 60   (sembol başına, açılış sonrası)
  (paper TP = clamp(1 sa hedef, 1,5, 6,0), SL = clamp(1,2×ATR14%, 1,5, 3,0); bkz. paper_levels)
"""

from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
import math
import os
from statistics import NormalDist
import time
import urllib.request

from app import snapshot_rise_ml

logger = logging.getLogger("scalper.snapshot_rise")

SOURCE = "snapshot_rise"
SCAN_INTERVAL_SEC = 60.0
KLINE_LIMIT = 200
MIN_BARS = 65
CONCURRENCY = 4

_LAST_HIGH_AT: dict[str, float] = {}
_LAST_OPEN_AT: dict[str, float] = {}
_WARMED = False
STATS: dict = {"scans": 0, "scored": 0, "high": 0, "signals": 0, "attempted": 0, "opened": 0,
               "blocked": {}, "last_scan": None, "last": None, "top": []}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return str(os.getenv("SNAPSHOT_RISE_ENABLED", "1")).strip().lower() not in {"0", "false", "no", "off", ""}


def gap_sec() -> float:
    # 2026-12-12 (Erkan: "Hakem onaylarsa açılması lazım, README'ye göre ayarla"): masaüstünde "yeni geçiş"
    # şartı yok; Hakem onaylı her satır her taramada denenir. Varsayılan 0 = şart kapalı.
    return max(0.0, _env_float("SNAPSHOT_RISE_GAP_MIN", 0.0) * 60.0)


def cooldown_sec() -> float:
    # 2026-12-11 (Erkan: "herhangi bir gate'e maruz kalmayacaklar"): sembol beklemesi varsayılan KAPALI.
    return max(0.0, _env_float("SNAPSHOT_RISE_COOLDOWN_MIN", 0.0) * 60.0)


# ---------------------------------------------------------------------------
# Skor (scanner.rs birebir; saf fonksiyonlar)
# ---------------------------------------------------------------------------
def _ema_last(values: list[float], period: int) -> float:
    """scanner.rs::ema_series son değeri (ilk değer tohum)."""
    k = 2.0 / (period + 1)
    e = values[0]
    for x in values[1:]:
        e = x * k + e * (1 - k)
    return e


def _atr_series(hi: list[float], lo: list[float], cl: list[float], period: int = 14) -> list[float]:
    """scanner.rs::compute_atr_and_adx ATR serisi (Wilder toplamı)."""
    n = len(cl)
    atr = [0.0] * n
    if n < period + 2:
        return atr
    tr = [0.0] * n
    for i in range(1, n):
        tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
    s_tr = sum(tr[1:period + 1])
    atr[period] = s_tr / period
    for i in range(period + 1, n):
        s_tr = s_tr - (s_tr / period) + tr[i]
        atr[i] = s_tr / period
    return atr


def vol_regime(atr: list[float], cl: list[float]) -> tuple[str, float]:
    """ATR14% ve son 100 mumun ATR% dağılımına göre rejim. Dönüş: (rejim, atr14_pct)."""
    n = len(cl)
    atr14_pct = atr[-1] / cl[-1] * 100.0 if cl[-1] > 0 else 0.0
    pcts = sorted(atr[i] / cl[i] * 100.0 for i in range(max(0, n - 100), n) if cl[i] > 0 and atr[i] > 0)
    if len(pcts) < 20:
        return "NORMAL", atr14_pct
    p33, p66 = pcts[len(pcts) // 3], pcts[(len(pcts) * 2) // 3]
    return ("HIGH" if atr14_pct >= p66 else "LOW" if atr14_pct <= p33 else "NORMAL"), atr14_pct


def subscores(dist_ema: float, r15: float, r1h: float, r4h: float, g_buy: float | None,
              f_ratio: float | None, dist_high20: float, vol_ratio: float) -> dict:
    """7 alt skor + toplam (scanner.rs satır 1377–1398 birebir)."""
    s_trend = (2 if dist_ema < 5.0 else 1) if dist_ema > 0.0 else -1
    s_mom = {3: 2, 2: 1, 1: -1}.get((r15 > 0.0) + (r1h > 0.0) + (r4h > 0.0), -2)
    s_global = 0 if g_buy is None else (2 if g_buy >= 55.0 else 1 if g_buy >= 45.0 else 0 if g_buy >= 42.0
                                        else -1 if g_buy >= 38.0 else -2)
    s_fut = 0 if f_ratio is None else (2 if f_ratio >= 1.6 else 1 if f_ratio >= 1.3 else 0 if f_ratio >= 0.8
                                       else -1 if f_ratio >= 0.6 else -2)
    s_trap = 0
    if g_buy is not None and f_ratio is not None:
        s_trap = -2 if (f_ratio >= 1.45 and g_buy < 45.0) else 2 if (f_ratio >= 1.3 and g_buy >= 52.0) else 0
    s_high = 2 if dist_high20 > -2.0 else 1 if dist_high20 > -5.0 else 0 if dist_high20 > -8.0 else -1
    s_vol = 1 if vol_ratio >= 1.0 else 0
    return {"s_trend": s_trend, "s_mom": s_mom, "s_global": s_global, "s_fut": s_fut, "s_trap": s_trap,
            "s_high": s_high, "s_vol": s_vol,
            "score": s_trend + s_mom + s_global + s_fut + s_trap + s_high + s_vol}


def g_buy_from(usd_klines: list | None, now_ms: float) -> float | None:
    """USDT spot son 2 KAPALI 5 dk mumda alıcı (taker buy) payı ortalaması, %."""
    closed = [k for k in (usd_klines or []) if float(k[6]) < now_ms]
    if len(closed) < 2:
        return None
    vals = []
    for k in closed[-2:]:
        q, tb = float(k[7]), float(k[10])
        vals.append(tb / q * 100.0 if q > 0 else 0.0)
    return sum(vals) / 2.0


def f_ratio_from(fut_klines: list | None, now_ms: float) -> float | None:
    """Vadeli son KAPALI 5 dk mumda alıcı / satıcı hacim oranı."""
    closed = [k for k in (fut_klines or []) if float(k[6]) < now_ms]
    if not closed:
        return None
    qv, t = float(closed[-1][7]), float(closed[-1][10])
    return t / (qv - t) if qv > t else None


# ---------------------------------------------------------------------------
# Rozet göstergeleri (scanner.rs birebir)
# ---------------------------------------------------------------------------
def _ema_series(values: list[float], period: int) -> list[float]:
    k = 2.0 / (period + 1)
    e = values[0]
    out = [e]
    for x in values[1:]:
        e = x * k + e * (1 - k)
        out.append(e)
    return out


def rsi_last(cl: list[float], period: int = 14) -> float:
    """scanner.rs::rsi_series son değeri (Wilder)."""
    if len(cl) <= period:
        return 50.0
    gain = loss = 0.0
    for i in range(1, period + 1):
        d = cl[i] - cl[i - 1]
        if d > 0:
            gain += d
        else:
            loss -= d
    avg_g, avg_l = gain / period, loss / period
    for i in range(period + 1, len(cl)):
        d = cl[i] - cl[i - 1]
        avg_g = (avg_g * (period - 1) + (d if d > 0 else 0.0)) / period
        avg_l = (avg_l * (period - 1) + (-d if d < 0 else 0.0)) / period
    return 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)


def minus_di_last(hi: list[float], lo: list[float], cl: list[float], period: int = 14) -> float:
    """scanner.rs::compute_atr_and_adx içindeki son −DI."""
    n = len(cl)
    if n < period + 2:
        return 0.0
    tr, mdm = [0.0] * n, [0.0] * n
    for i in range(1, n):
        tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
        up, dn = hi[i] - hi[i - 1], lo[i - 1] - lo[i]
        if dn > up and dn > 0:
            mdm[i] = dn
    s_tr, s_mdm = sum(tr[1:period + 1]), sum(mdm[1:period + 1])
    last = 0.0
    for i in range(period + 1, n):
        s_tr = s_tr - (s_tr / period) + tr[i]
        s_mdm = s_mdm - (s_mdm / period) + mdm[i]
        if s_tr > 0:
            last = 100.0 * s_mdm / s_tr
    return last


def adx_last(hi: list[float], lo: list[float], cl: list[float], period: int = 14) -> float:
    """scanner.rs::compute_atr_and_adx içindeki ADX (Wilder)."""
    n = len(cl)
    if n < period + 2:
        return 0.0
    tr, pdm, mdm = [0.0] * n, [0.0] * n, [0.0] * n
    for i in range(1, n):
        tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
        up, dn = hi[i] - hi[i - 1], lo[i - 1] - lo[i]
        if up > dn and up > 0:
            pdm[i] = up
        if dn > up and dn > 0:
            mdm[i] = dn
    s_tr, s_pdm, s_mdm = sum(tr[1:period + 1]), sum(pdm[1:period + 1]), sum(mdm[1:period + 1])
    dx = []
    for i in range(period + 1, n):
        s_tr = s_tr - (s_tr / period) + tr[i]
        s_pdm = s_pdm - (s_pdm / period) + pdm[i]
        s_mdm = s_mdm - (s_mdm / period) + mdm[i]
        if s_tr > 0:
            pdi, mdi = 100.0 * s_pdm / s_tr, 100.0 * s_mdm / s_tr
            if pdi + mdi > 0:
                dx.append(100.0 * abs(pdi - mdi) / (pdi + mdi))
    if len(dx) >= period:
        a = sum(dx[:period]) / period
        for d in dx[period:]:
            a = (a * (period - 1) + d) / period
        return a
    return sum(dx) / len(dx) if dx else 0.0


def supertrend_state(hi: list[float], lo: list[float], cl: list[float], atr: list[float],
                     mult: float = 3.0) -> tuple[bool, float]:
    """scanner.rs::compute_supertrend → (boğa mı, fiyatın supertrend çizgisine uzaklığı %)."""
    n = len(cl)
    if n < 15:
        return True, 0.0
    bull = True
    final_upper = (hi[14] + lo[14]) / 2.0 + mult * atr[14]
    final_lower = (hi[14] + lo[14]) / 2.0 - mult * atr[14]
    for i in range(15, n):
        hl2 = (hi[i] + lo[i]) / 2.0
        basic_upper, basic_lower = hl2 + mult * atr[i], hl2 - mult * atr[i]
        if basic_upper < final_upper or cl[i - 1] > final_upper:
            final_upper = basic_upper
        if basic_lower > final_lower or cl[i - 1] < final_lower:
            final_lower = basic_lower
        if bull and cl[i] < final_lower:
            bull = False
        elif not bull and cl[i] > final_upper:
            bull = True
    line = final_lower if bull else final_upper
    return bull, ((cl[-1] - line) / cl[-1] * 100.0 if cl[-1] > 0 else 0.0)


def supertrend_bull(hi: list[float], lo: list[float], cl: list[float], atr: list[float], mult: float = 3.0) -> bool:
    return supertrend_state(hi, lo, cl, atr, mult)[0]


def plus_di_last(hi: list[float], lo: list[float], cl: list[float], period: int = 14) -> float:
    """scanner.rs::compute_atr_and_adx içindeki son +DI."""
    n = len(cl)
    if n < period + 2:
        return 0.0
    tr, pdm = [0.0] * n, [0.0] * n
    for i in range(1, n):
        tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
        up, dn = hi[i] - hi[i - 1], lo[i - 1] - lo[i]
        if up > dn and up > 0:
            pdm[i] = up
    s_tr, s_pdm = sum(tr[1:period + 1]), sum(pdm[1:period + 1])
    last = 0.0
    for i in range(period + 1, n):
        s_tr = s_tr - (s_tr / period) + tr[i]
        s_pdm = s_pdm - (s_pdm / period) + pdm[i]
        if s_tr > 0:
            last = 100.0 * s_pdm / s_tr
    return last


def mfi_last(hi: list[float], lo: list[float], cl: list[float], vol: list[float], period: int = 14) -> float:
    """scanner.rs::compute_mfi (baz hacimle)."""
    n = len(cl)
    if n <= period:
        return 50.0
    pos = neg = 0.0
    for i in range(n - period, n):
        tp, tp_prev = (hi[i] + lo[i] + cl[i]) / 3.0, (hi[i - 1] + lo[i - 1] + cl[i - 1]) / 3.0
        if tp > tp_prev:
            pos += tp * vol[i]
        elif tp < tp_prev:
            neg += tp * vol[i]
    return 100.0 if neg <= 0 else 100.0 - 100.0 / (1.0 + pos / neg)


def cci_last(hi: list[float], lo: list[float], cl: list[float], period: int = 20) -> float:
    """scanner.rs::compute_cci."""
    n = len(cl)
    if n < period:
        return 0.0
    tps = [(hi[i] + lo[i] + cl[i]) / 3.0 for i in range(n - period, n)]
    mean = sum(tps) / period
    mad = sum(abs(x - mean) for x in tps) / period
    return 0.0 if mad <= 0 else (tps[-1] - mean) / (0.015 * mad)


def ichimoku_cloud_pos(hi: list[float], lo: list[float], cl: list[float]) -> str:
    def mid(period: int) -> float:
        return (max(hi[-period:]) + min(lo[-period:])) / 2.0

    span_a, span_b = (mid(9) + mid(26)) / 2.0, mid(52)
    price = cl[-1]
    return "ABOVE" if price > max(span_a, span_b) else "BELOW" if price < min(span_a, span_b) else "INSIDE"


def vpvr_pos(hi: list[float], lo: list[float], cl: list[float], qv: list[float], bins_n: int = 24) -> str:
    """Hacim profili (24 kova, POC çevresinde %70 değer alanı) → fiyatın konumu."""
    n = len(cl)
    p_min, p_max = min(lo), max(hi)
    if n < 10 or p_max <= p_min:
        return "IN_VA"
    step = (p_max - p_min) / bins_n
    bins = [0.0] * bins_n
    for i in range(n):
        tp = (hi[i] + lo[i] + cl[i]) / 3.0
        bins[min(bins_n - 1, max(0, int(math.floor((tp - p_min) / step))))] += qv[i]
    poc = 0
    for i, v in enumerate(bins):
        if v > bins[poc]:
            poc = i
    target = sum(bins) * 0.70
    acc, lo_i, hi_i = bins[poc], poc, poc
    while acc < target and (lo_i > 0 or hi_i + 1 < bins_n):
        left_v = bins[lo_i - 1] if lo_i > 0 else -1.0
        right_v = bins[hi_i + 1] if hi_i + 1 < bins_n else -1.0
        if right_v >= left_v and hi_i + 1 < bins_n:
            hi_i += 1
            acc += bins[hi_i]
        elif lo_i > 0:
            lo_i -= 1
            acc += bins[lo_i]
        else:
            break
    vah, val = p_min + (hi_i + 1.0) * step, p_min + lo_i * step
    return "ABOVE_VA" if cl[-1] > vah else "BELOW_VA" if cl[-1] < val else "IN_VA"


def choppiness(hi: list[float], lo: list[float], cl: list[float], period: int = 14) -> float:
    n = len(cl)
    if n <= period:
        return 50.0
    sum_tr = sum(max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])) for i in range(n - period, n))
    rng = max(hi[-period:]) - min(lo[-period:])
    if rng <= 0 or sum_tr <= 0:
        return 50.0
    return min(100.0, max(0.0, 100.0 * math.log10(sum_tr / rng) / math.log10(period)))


def _wma_last(v: list[float], period: int) -> float:
    if len(v) < period or period == 0:
        return v[-1] if v else 0.0
    den = period * (period + 1) / 2.0
    return sum(x * (i + 1) for i, x in enumerate(v[-period:])) / den


def hma16_rising(cl: list[float]) -> bool:
    """scanner.rs::compute_hma16: HMA16 son değeri bir öncekinden büyük mü."""
    n = len(cl)
    if n < 22:
        return False
    raw = [2.0 * _wma_last(cl[:end], 8) - _wma_last(cl[:end], 16) for end in range(n - 5, n + 1)]
    return _wma_last(raw, 4) > _wma_last(raw[:-1], 4)


def _resample(hi: list[float], lo: list[float], cl: list[float], step: int):
    n = len(cl)
    off = n - (n // step) * step
    idx = range(off, n, step)
    return ([max(hi[i:i + step]) for i in idx], [min(lo[i:i + step]) for i in idx], [cl[i + step - 1] for i in idx])


def mtf_context(hi: list[float], lo: list[float], cl: list[float]) -> tuple[bool, bool]:
    """scanner.rs::compute_mtf_context → (15 dk supertrend yukarı, 15 dk + 1 sa hizalı)."""
    h15, l15, c15 = _resample(hi, lo, cl, 3)
    ema15_bull = _ema_last(c15, 9) > _ema_last(c15, 20)
    st15 = supertrend_bull(h15, l15, c15, _atr_series(h15, l15, c15, 14), 3.0)
    _, _, c1h = _resample(hi, lo, cl, 12)
    e9_1h = _ema_last(c1h, 9) if c1h else 0.0
    ema1h_above = bool(c1h) and c1h[-1] > e9_1h > 0.0
    return st15, ema15_bull and st15 and ema1h_above


def mtf_rsi(hi: list[float], lo: list[float], cl: list[float]) -> tuple[float, float]:
    """scanner.rs::compute_mtf_context → (15 dk RSI14, 1 sa RSI7)."""
    _, _, c15 = _resample(hi, lo, cl, 3)
    _, _, c1h = _resample(hi, lo, cl, 12)
    return rsi_last(c15, 14), rsi_last(c1h, 7)


def spread_and_imbalance(book: dict | None) -> tuple[float | None, float | None]:
    """İlk 20 kademe: (spread %, alış−satış TRY dengesizliği %)."""
    try:
        bids = [(float(p), float(q)) for p, q, *_ in (book or {}).get("bids") or []][:20]
        asks = [(float(p), float(q)) for p, q, *_ in (book or {}).get("asks") or []][:20]
    except (TypeError, ValueError):
        return None, None
    if not bids or not asks:
        return None, None
    sum_b, sum_a = sum(p * q for p, q in bids), sum(p * q for p, q in asks)
    spread = (asks[0][0] - bids[0][0]) / bids[0][0] * 100.0 if bids[0][0] > 0 and asks[0][0] > 0 else None
    return spread, ((sum_b - sum_a) / (sum_b + sum_a) * 100.0 if sum_b + sum_a > 0 else None)


def linreg(cl: list[float], period: int = 20) -> tuple[float, float]:
    """scanner.rs::compute_linreg → (eğim %/mum, R²)."""
    if len(cl) < period or period < 3:
        return 0.0, 0.0
    y = cl[-period:]
    mx, my = (period - 1) / 2.0, sum(y) / period
    sxy = sum((i - mx) * (v - my) for i, v in enumerate(y))
    sxx = sum((i - mx) ** 2 for i in range(period))
    syy = sum((v - my) ** 2 for v in y)
    slope = sxy / sxx if sxx > 0 else 0.0
    return (slope / my * 100.0 if my > 0 else 0.0), (sxy * sxy / (sxx * syy) if sxx > 0 and syy > 0 else 0.0)


def kc_squeeze(cl: list[float], e20: float, atr14: float) -> bool:
    """TTM sıkışması: Bollinger(20, 2) bandı Keltner(EMA20 ± 1,5×ATR14) içinde mi."""
    win = cl[-20:]
    mid = sum(win) / 20.0
    sd = math.sqrt(sum((x - mid) ** 2 for x in win) / 20.0)
    return mid + 2.0 * sd < e20 + 1.5 * atr14 and mid - 2.0 * sd > e20 - 1.5 * atr14


def adr14_from_daily(daily: list | None) -> float | None:
    """Tamamlanmış son 14 günlük mumun ortalama (yüksek−düşük)/düşük %'si; yetersiz veri → None."""
    rows = list(daily or [])
    if len(rows) >= 15:
        rows = rows[:-1]
    rng = []
    for k in rows:
        try:
            h, lo = float(k[2]), float(k[3])
        except (TypeError, ValueError, IndexError):
            continue
        if h > 0 and lo > 0 and h >= lo:
            rng.append((h - lo) / lo * 100.0)
    if len(rng) < 7:
        return None
    adr = sum(rng) / len(rng)
    return adr if adr > 0.1 else None


def macd_hist_rising(cl: list[float]) -> bool:
    """MACD(12, 26, 9) histogramı son mumda bir öncekinden büyük mü (scanner.rs ile aynı)."""
    if len(cl) < 2:
        return False
    line = [a - b for a, b in zip(_ema_series(cl, 12), _ema_series(cl, 26))]
    sig = _ema_series(line, 9)
    return line[-1] - sig[-1] > line[-2] - sig[-2]


def direction(score: int) -> str:
    return ("YÜKSELİR" if score >= 70 else "YÜKSELİR*" if score >= 58 else "YATAY" if score >= 45
            else "DÜŞER*" if score >= 32 else "DÜŞER")


RISE_SCORE = 70
GOLD_SCORE = 82


def score_v2(f: dict) -> int:
    """Skor V2 (0–100, taban 48; scanner.rs "Quantitative Score V2" birebir). Eksik girdi → o terim 0."""
    sc = 48
    # 1) Trend ve yapı
    sc += 4 if f["ema_ribbon_bull"] else 2 if f["dist_ema"] > 0.0 else -4
    sc += 5 if f["supertrend_bull"] else -5
    sc += {"ABOVE": 5, "INSIDE": -2, "BELOW": -5}.get(f["ichi_cloud_pos"], 0)
    sc += 4 if f.get("mtf_aligned_bull") else 2 if f.get("mtf_15m_supertrend_bull") else 0
    # 2) Hacim profili ve kırılım
    sc += {"ABOVE_VA": 10, "BELOW_VA": -3}.get(f["vpvr_pos"], 0)
    sc += 5 if f.get("donchian_breakout_up") else 0
    sc += 2 if f["dist_high20"] > -2.5 else -2 if f["dist_high20"] < -8.0 else 0
    sc += 2 if f["vol_ratio"] >= 1.2 else -3 if f["vol_ratio"] < 0.25 else 0
    # 3) Alıcı akışı ve 1 sa olasılık
    cvd = f["cvd_20_pct"]
    sc += 6 if cvd > 5.0 else 4 if cvd > 0.0 else -8 if cvd < -12.0 else -4 if cvd < -5.0 else 0
    gb, fr = f.get("g_buy"), f.get("f_ratio")
    if gb is not None:
        sc += 5 if gb >= 55.0 else 2 if gb >= 50.0 else -5 if gb < 44.0 else 0
    rsi = f["rsi14"]
    sc += 3 if 55.0 <= rsi <= 72.0 else -2 if rsi > 78.0 else -3 if rsi < 45.0 else 0
    hp = f["h60_prob"]
    sc += 7 if hp >= 62.0 else 4 if hp >= 58.0 else -5 if hp < 48.0 else 0
    # 4) Vadeli: baz ve fonlama
    basis = f.get("basis_pct")
    if basis is not None:
        sc += 9 if basis > 0.0 else 7 if basis > -0.10 else -10 if basis < -0.60 else -6 if basis < -0.25 else 0
    fund = f.get("funding_rate_pct")
    if fund is not None:
        sc += 3 if -0.03 <= fund <= 0.02 else -6 if fund < -0.05 else 0
    if f.get("is_trap"):
        sc -= 7
    if fr is not None and gb is not None and fr >= 1.25 and gb >= 52.0:
        sc += 2
    # 5) Tuzak, şişme ve emir defteri cezaları
    ch24, chop = f["ch24"], f["chop14"]
    if ch24 >= 15.0 and chop < 42.0 and f["atr14_pct"] >= 1.2:
        sc -= 15
    if chop >= 62.0:
        sc -= 12
    elif chop < 42.0 and ch24 < 12.0:
        sc += 3
    sc += -5 if ch24 >= 22.0 else 2 if 3.0 <= ch24 < 12.0 else 0
    sp, obi = f.get("spread_pct"), f.get("ob_imbalance_20")
    if sp is not None:
        sc += -6 if sp >= 0.50 else -3 if sp >= 0.30 else 0
    if obi is not None:
        sc += -3 if obi <= -15.0 else 2 if obi >= 15.0 else 0
    if f.get("upper_wick_pct", 0.0) >= 45.0 and not f.get("hma16_rising"):
        sc -= 5
    used = f.get("adr_used_pct")  # 24s değişim / ADR(14)
    if used is not None:
        sc += 4 if (used < 60.0 and ch24 > 0.0) else -9 if used >= 200.0 else -6 if used >= 150.0 else 0
    # 6) Skor V2.5: trend devamlılığı ve sıkışma filtresi
    rs1h = f.get("btc_ratio_1h_pct")
    if rs1h is not None:
        sc += 4 if rs1h >= 2.0 else -2 if rs1h <= -2.0 else 0
    r2 = f.get("linreg_r2_20")
    if r2 is not None:
        sc += 4 if (r2 >= 0.60 and f.get("linreg_slope_20_pct", 0.0) > 0.0) else -3 if r2 < 0.20 else 0
    if f.get("kc_squeeze"):
        sc -= 6
    if f["vol_ratio"] >= 1.5:
        sc += 2
    if f["vpvr_pos"] == "ABOVE_VA" and basis is not None and basis > -0.10 and chop < 45.0:
        sc += 4
    return max(0, min(100, sc))


_NORM = NormalDist()


def horizon_stat(sd: float, mu: float, steps: int) -> tuple[float, float]:
    """scanner.rs::horizon'un kapalı formu: (pozitif kapanış olasılığı %, pozitifken ort. getiri %).

    Log-getiri ~ N(steps·(mu − sd²/2), sd²·steps)."""
    if sd <= 0:
        r = (math.exp(steps * mu) - 1.0) * 100.0
        return (100.0, r) if r > 0 else (0.0, 0.0)
    m, s = steps * (mu - 0.5 * sd * sd), sd * math.sqrt(steps)
    p = _NORM.cdf(m / s)
    if p <= 0:
        return 0.0, 0.0
    return p * 100.0, (math.exp(m + s * s / 2.0) * _NORM.cdf((m + s * s) / s) / p - 1.0) * 100.0


#: Rozet anahtarı → etiket (main.rs sırası: uyarılar, PARABOLİK, 2. DALGA, ERKEN, TEMİZ, A+ ROKET, ELİT, A+).
BADGE_LABELS = {"PARABOLIK": "PARABOLİK", "DALGA2": "2. DALGA", "ERKEN_ROKET": "ERKEN ROKET", "TEMIZ": "TEMİZ A++", "A_PLUS_ROKET": "A+ ROKET",
                "ELIT": "ELİT SKOR", "A_PLUS": "A+ YÜKSELİR", "CIFT_ML": "ÇİFT ML"}
#: Rozet → Meta-ML Hakemi'ne verilen etiket (scanner.rs `primary_badge_tag`).
ML_TAGS = {"PARABOLIK": "PARABOLİK", "DALGA2": "2.DALGA", "ERKEN_ROKET": "ERKEN", "TEMIZ": "TEMİZ",
           "A_PLUS_ROKET": "A+ ROKET", "ELIT": "ELİT", "A_PLUS": "A+"}
ML_BADGE = "CIFT_ML"
ML_MAX_SPREAD_PCT = 0.40
ML_MIN_LAST_BAR_TRY = 25_000.0
ML_BASE_MIN_PCT = 30.0
WARN_LABELS = {"SISMIS": "ŞİŞMİŞ", "TESTERE": "TESTERE"}
ELITE_SCORE = 84
#: 1 sa hedef (h60 yukarı) tabanı: altındaki ölü/yavaş coinler TEMİZ, ELİT ve roket rozeti alamaz (V3.1).
ACTIVE_MOVE_PCT = 1.2
#: Güncel rozet sistemiyle açılan işlemlerin anahtar işareti (`sr:<SEMBOL>:V4.2.<ROZET>:<ms>`).
KEY_TAG = "V4.2."


def classify(f: dict) -> dict:
    """V4.2 tek çatı rozet sistemi (scanner.rs birebir) + gösterilecek rozet (main.rs sırası).

    PARABOLİK dışındakiler Global alıcı payı ≥ %52 (veri yoksa geçer), ELİT ayrıca ATR ≥ %1 ve 15 dk ≥ %1 ister.
    Tüm rozetler "dönüş başladı" durumunda verilmez (üst fitil ≥ %35 ya da 20 mum tepesine ≤ −%2,5
    uzaklıkta MACD histogramı düşüyor / son mum taker alış < %40) ve emir defteri dengesi > −%10 ister; PARABOLİK dışındakiler ADR kullanımı < %130,
    TEMİZ ve PARABOLİK dışındakiler ADX ≥ 25 (veri yoksa defter/ADR şartı geçer).
    Giriş rozetleri uyarısız, tuzaksız, baz > −%1 (basis_safe) ve Skor V2.5 ≥ 70 ister; TEMİZ, ELİT,
    2. DALGA ve ham roket ayrıca 1 sa hedef ≥ %1,2. Şişmiş koşulu alıcı akışı güçlüyken PARABOLİK
    (giriş rozeti), değilken ŞİŞMİŞ (uyarı) olur."""
    basis = f.get("basis_pct")
    basis_ok = True if basis is None else basis > -0.1
    basis_safe = True if basis is None else basis > -1.0
    # V4.2 başarısızlık önleme kapıları: L2 satış duvarı, ADR tüketimi, trend gücü
    obi, used = f.get("ob_imbalance_20"), f.get("adr_used_pct")
    ob_ok = True if obi is None else obi > -10.0
    adr_fresh = True if used is None else used < 130.0
    adx_active = f["adx14"] >= 25.0
    # V4.2 dönüş başladı engeli: uzun üst fitil ya da tepeden geri çekilmişken zayıf MACD/taker
    reversal = (f.get("upper_wick_pct", 0.0) >= 35.0
                or (f["dist_high20"] <= -2.5
                    and (not f.get("macd_hist_rising", True) or f.get("taker_buy_pct_last", 50.0) < 40.0)))
    no_reversal = not reversal
    is_trap = bool(f.get("is_trap"))
    # V4.2: Binance Global alıcı baskısı tabanı (veri yoksa geçer); PARABOLİK kendi ≥55 şartını taşır
    g_buy_ok = f.get("g_buy") is None or f["g_buy"] >= 52.0
    raw_over = f["ch24"] >= 15.0 and f["chop14"] < 42.0 and f["atr14_pct"] >= 1.2
    g_buy = f.get("g_buy")
    parabolic = (raw_over and not is_trap and basis_safe and ob_ok and no_reversal
                 and f["supertrend_bull"] and f["cvd_20_pct"] > 0.0
                 and g_buy is not None and g_buy >= 55.0)
    overextended = raw_over and not parabolic
    chop_trap = f["chop14"] >= 62.0
    has_warn = overextended or chop_trap
    # TEMİZ A++ düşük ADX'li kırılım öncesi sıkışmayı korur: yalnız ob_ok + adr_fresh
    safe = not has_warn and not is_trap and basis_safe and ob_ok and adr_fresh and no_reversal and g_buy_ok
    trend = safe and adx_active
    a_plus = (trend and f["score"] >= RISE_SCORE and f["h60_prob"] >= 60.0 and f["h60_up"] >= 1.5 and f["rsi14"] >= 62.0
              and f["cvd_20_pct"] > 0.0 and f["supertrend_bull"] and f["ichi_cloud_pos"] != "INSIDE")
    active = f["h60_up"] >= ACTIVE_MOVE_PCT
    raw_rocket = (trend and f["score"] >= RISE_SCORE and active and f["atr14_pct"] >= 1.4
                  and f["vpvr_pos"] == "ABOVE_VA" and f["ema_ribbon_bull"] and basis_ok)
    rocket = raw_rocket and a_plus
    early = (raw_rocket and f["ch24"] < 18.0 and f["ichi_cloud_pos"] == "ABOVE" and f["minus_di14"] < 20.0
             and f["btc_ratio_4h_pct"] >= 3.0)
    clean = (safe and f["score"] >= RISE_SCORE and active and f["vpvr_pos"] == "ABOVE_VA" and basis_ok
             and (f["ch24"] < 12.0 or f["h60_prob"] >= 58.0))
    elite = trend and f["score"] >= ELITE_SCORE and active and f["atr14_pct"] >= 1.0 and f["r15"] >= 1.0
    # Yüksek bayrak / 2. dalga kırılımı
    wave2 = (trend and f["score"] >= RISE_SCORE and active and f["r4h"] >= 4.0 and f["ema_ribbon_bull"] and f["supertrend_bull"]
             and f["dist_high20"] >= -3.5 and 0.0 <= f["dist_ema"] <= 3.0 and f["ch24"] < 18.0
             and f["vpvr_pos"] == "ABOVE_VA" and bool(f.get("macd_hist_rising")))
    warn = "SISMIS" if overextended else "TESTERE" if chop_trap else None
    badge = ("PARABOLIK" if parabolic else "DALGA2" if wave2 else "ERKEN_ROKET" if early else "TEMIZ" if clean
             else "A_PLUS_ROKET" if rocket else "ELIT" if elite else "A_PLUS" if a_plus else None)
    return {"is_a_plus": bool(a_plus), "is_rocket": bool(rocket), "is_early_ignition": bool(early),
            "is_clean_trend": bool(clean), "is_elite_score": bool(elite), "is_second_wave": bool(wave2),
            "is_parabolic": bool(parabolic), "warn": warn, "badge": badge,
            "ml_base": bool(not has_warn and not is_trap and ob_ok and no_reversal and active),
            "badge_label": BADGE_LABELS.get(badge) if badge else WARN_LABELS.get(warn) if warn else None}


def ml_overlay(f: dict, cls: dict) -> dict:
    """Çift ML katmanı (scanner.rs + main.rs): Hakem rozet girişini onaylar, rozet yokken ÇİFT ML kanalı açar.

    Rozet varsa giriş yalnız Hakem ≥ onay eşiği (%50) ile olur. Rozet yoksa temiz ve likit adayda
    (uyarı/tuzak/dönüş yok, defter dengesi iyi, 1 sa hedef ≥ %1,2, spread ≤ %0,40, son mum hacmi ≥ 25 bin TL)
    90g ML ≥ %30 + Hakem ≥ %50 ya da tek başına Hakem ≥ %60 ise ÇİFT ML rozeti verilir."""
    badge = cls.get("badge")
    ml_prob = snapshot_rise_ml.predict_meta_hakem(f, ML_TAGS.get(badge, ""))
    ml_90d = snapshot_rise_ml.predict_90d(f)
    gate, direct = snapshot_rise_ml.thresholds()
    spread = f.get("spread_pct")
    is_ml = bool(cls.get("ml_base") and spread is not None and spread <= ML_MAX_SPREAD_PCT
                 and float(f.get("last_bar_vol_try") or 0.0) >= ML_MIN_LAST_BAR_TRY
                 and ((ml_90d >= ML_BASE_MIN_PCT and ml_prob >= gate) or ml_prob >= direct))
    out = {**cls, "ml_prob": round(ml_prob, 1), "ml_90d_prob": round(ml_90d, 1), "is_ml_signal": is_ml,
           "ml_ok": ml_prob >= gate if badge else is_ml}
    if not badge and is_ml:
        out["badge"], out["badge_label"] = ML_BADGE, BADGE_LABELS[ML_BADGE]
    return out


def evaluate(symbol: str, klines: list, ch24: float, usd_klines: list | None = None,
             fut_klines: list | None = None, now_ms: float | None = None,
             basis_pct: float | None = None, btc_r4h: float = 0.0,
             funding_rate_pct: float | None = None, book: dict | None = None,
             btc_r1h: float = 0.0, adr14_pct: float | None = None, h24: float | None = None,
             qv24_try: float | None = None, btc_ch24: float = 0.0) -> dict | None:
    """Tek sembol: 5 dk TRY mumları (son mum açık) + USDT spot + vadeli mumlar. Yetersiz veri → None.

    `basis_pct`: vadeli mark fiyatının USDT spot fiyatına farkı (%); `btc_r4h`: BTCUSDT 4 sa getirisi (%);
    `funding_rate_pct`: vadeli fonlama oranı (%); `book`: TRY emir defteri (ilk 20 kademe).
    `score` = Skor V2 (0–100); eski 7 bileşenli toplam `score_v1` olarak kalır."""
    if not klines or len(klines) < MIN_BARS:
        return None
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    try:
        op = [float(k[1]) for k in klines]
        hi = [float(k[2]) for k in klines]
        lo = [float(k[3]) for k in klines]
        cl = [float(k[4]) for k in klines]
        qv = [float(k[7]) for k in klines]
        bv = [float(k[5]) for k in klines]
        tbq = [float(k[10]) for k in klines]
        g_buy = g_buy_from(usd_klines, now_ms)
        f_ratio = f_ratio_from(fut_klines, now_ms)
    except (TypeError, ValueError, IndexError):
        return None
    n = len(cl)
    s0 = cl[-1]
    if s0 <= 0:
        return None

    def ret(back: int) -> float:
        prev = cl[n - 1 - back] if n > back else 0.0
        return (s0 - prev) / prev * 100.0 if prev > 0 else 0.0

    r5, r15, r1h, r4h = ret(1), ret(3), ret(12), ret(48)
    e9, e20, e50 = _ema_last(cl, 9), _ema_last(cl, 20), _ema_last(cl, 50)
    sma99 = sum(cl[-99:]) / 99.0 if n >= 99 else sum(cl) / n
    dist_ema = (s0 - e20) / e20 * 100.0 if e20 > 0 else 0.0
    high20 = max(hi[-20:])
    dist_high20 = (s0 - high20) / high20 * 100.0 if high20 > 0 else 0.0
    vol_ratio = qv[-1] / qv[-2] if qv[-2] > 0 else 0.0
    atr = _atr_series(hi, lo, cl, 14)
    regime, atr14_pct = vol_regime(atr, cl)
    sub = subscores(dist_ema, r15, r1h, r4h, g_buy, f_ratio, dist_high20, vol_ratio)

    # 1 sa ufuk (scanner: sd = son 60 log-getiri, mu = 0,25 × son 12 ortalaması).
    lr = [math.log(cl[i] / cl[i - 1]) for i in range(1, n) if cl[i] > 0 and cl[i - 1] > 0]
    if len(lr) < 60:
        return None
    samp = lr[-60:]
    mean = sum(samp) / 60.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in samp) / 60.0)
    mu = 0.25 * (sum(lr[-12:]) / 12.0)
    h60_prob, h60_up = horizon_stat(sd, mu, 12)

    sum_qv20 = sum(qv[-20:])
    c_rng = max(hi[-1] - lo[-1], 1e-12)
    st15, mtf_aligned = mtf_context(hi, lo, cl)
    spread_pct, ob_imb = spread_and_imbalance(book)
    lr_slope, lr_r2 = linreg(cl, 20)
    st_bull, st_dist = supertrend_state(hi, lo, cl, atr, 3.0)
    rsi15, rsi1h_7 = mtf_rsi(hi, lo, cl)
    bb_mid = sum(cl[-20:]) / 20.0
    bb_sd = math.sqrt(sum((x - bb_mid) ** 2 for x in cl[-20:]) / 20.0)
    v_mean = sum_qv20 / 20.0
    v_sd = math.sqrt(sum((x - v_mean) ** 2 for x in qv[-20:]) / 20.0)
    feats = {
        # Çift ML girdileri (ml_engine.rs)
        "r1h": r1h, "up24h": (float(h24) - s0) / s0 * 100.0 if h24 and h24 > 0 else 0.0,
        "quote_vol_24h_try": None if qv24_try is None else float(qv24_try), "last_bar_vol_try": qv[-1],
        "dist_sma99": (s0 - sma99) / sma99 * 100.0 if sma99 > 0 else 0.0,
        "plus_di14": plus_di_last(hi, lo, cl, 14), "supertrend_dist_pct": st_dist,
        "mfi14": mfi_last(hi, lo, cl, bv, 14), "cci20": cci_last(hi, lo, cl, 20), "mom_accel": r15 - r1h / 4.0,
        "bb_width_pct": 4.0 * bb_sd / bb_mid * 100.0 if bb_mid > 0 else 0.0,
        "vol_zscore_20": (qv[-1] - v_mean) / v_sd if v_sd > 0 else 0.0,
        "rs_vs_btc_24h": float(ch24) - float(btc_ch24 or 0.0), "btc_ch24": float(btc_ch24 or 0.0),
        "mtf_15m_rsi14": rsi15, "mtf_1h_rsi7": rsi1h_7,
        "r4h": r4h, "r15": r15, "macd_hist_rising": macd_hist_rising(cl),
        "taker_buy_pct_last": tbq[-1] / qv[-1] * 100.0 if qv[-1] > 0 else 50.0,
        "btc_ratio_1h_pct": r1h - float(btc_r1h or 0.0), "linreg_slope_20_pct": lr_slope, "linreg_r2_20": lr_r2,
        "kc_squeeze": kc_squeeze(cl, e20, atr[-1]),
        "adr14_pct": None if adr14_pct is None else round(adr14_pct, 2),
        "adr_used_pct": None if adr14_pct is None else round(max(float(ch24), 0.0) / adr14_pct * 100.0, 1),
        "ch24": float(ch24), "atr14_pct": atr14_pct, "dist_ema": dist_ema, "dist_high20": dist_high20,
        "vol_ratio": vol_ratio, "g_buy": g_buy, "f_ratio": f_ratio,
        "mtf_15m_supertrend_bull": st15, "mtf_aligned_bull": mtf_aligned,
        "donchian_breakout_up": s0 > max(hi[-21:-1]),
        "upper_wick_pct": (hi[-1] - max(s0, op[-1])) / c_rng * 100.0, "hma16_rising": hma16_rising(cl),
        "funding_rate_pct": None if funding_rate_pct is None else round(funding_rate_pct, 4),
        "spread_pct": None if spread_pct is None else round(spread_pct, 4),
        "ob_imbalance_20": None if ob_imb is None else round(ob_imb, 2),
        "chop14": choppiness(hi, lo, cl, 14), "rsi14": rsi_last(cl, 14),
        "minus_di14": minus_di_last(hi, lo, cl, 14), "adx14": adx_last(hi, lo, cl, 14),
        "supertrend_bull": st_bull,
        "ichi_cloud_pos": ichimoku_cloud_pos(hi, lo, cl),
        "vpvr_pos": vpvr_pos(hi, lo, cl, qv),
        "ema_ribbon_bull": e9 > e20 > e50 > sma99,
        "cvd_20_pct": (2.0 * sum(tbq[-20:]) - sum_qv20) / sum_qv20 * 100.0 if sum_qv20 > 0 else 0.0,
        "h60_prob": h60_prob, "h60_up": h60_up,
        "basis_pct": None if basis_pct is None else round(basis_pct, 4),
        "btc_ratio_4h_pct": r4h - float(btc_r4h or 0.0),
        "is_trap": g_buy is not None and f_ratio is not None and f_ratio >= 1.45 and g_buy < 45.0,
    }
    feats["score"] = score_v2(feats)
    return {"symbol": symbol, "price": s0, **sub, "score_v1": sub["score"], "vol_regime": regime,
            "r5": r5, "r15": r15, "r1h": r1h, **feats, "dir": direction(feats["score"]),
            **ml_overlay(feats, classify(feats)), "bar_ms": int(float(klines[-1][0]))}


#: sembol → (zaman, fiyat): önceki taramadaki fiyat (yalnız gösterim; 1 dk değişim).
_PREV_PRICE: dict[str, tuple[float, float]] = {}


R1_MAX_AGE_SEC = 600.0


def stamp_r1(rows: list[dict], now: float | None = None) -> None:
    """Her satıra `r1` (bir önceki taramadaki fiyata göre değişim, %) ve `r1_age_sec` yazar.

    Taramalar ~60 sn arayla koşar; tarama uzarsa da değer boş kalmasın diye önceki fiyat
    10 dakikaya kadar kabul edilir, yaşı ayrıca verilir. Skoru ve rozeti etkilemez."""
    now = time.time() if now is None else now
    for row in rows:
        prev = _PREV_PRICE.get(row["symbol"])
        row["r1"] = row["r1_age_sec"] = None
        if prev and 0.0 < now - prev[0] <= R1_MAX_AGE_SEC and prev[1] > 0:
            row["r1"] = (row["price"] / prev[1] - 1.0) * 100.0
            row["r1_age_sec"] = round(now - prev[0])
        _PREV_PRICE[row["symbol"]] = (now, row["price"])


def is_high(row: dict | None) -> bool:
    """Giriş durumu: uyarısız bir rozet (ya da ÇİFT ML) taşıyor ve Meta-ML Hakemi onaylıyor mu."""
    return bool(row and row.get("badge") and row.get("ml_ok") is True)


def pick_transitions(rows: list[dict], now: float | None = None) -> list[dict]:
    """Giriş denenecek satırlar: Hakem onaylı rozet/ÇİFT ML satırlarının hepsi (masaüstü main.rs gibi).

    `SNAPSHOT_RISE_GAP_MIN` > 0 verilirse eski kural: yalnız o kadar dakika sinyalsiz kalıp dönen ("yeni
    geçiş") satırlar ve ilk tarama yalnız tohumlar."""
    global _WARMED
    now = time.time() if now is None else now
    out = []
    for row in rows:
        if not is_high(row):
            continue
        last = _LAST_HIGH_AT.get(row["symbol"])
        _LAST_HIGH_AT[row["symbol"]] = now
        if gap_sec() <= 0 or (_WARMED and (last is None or now - last > gap_sec())):
            out.append(row)
    _WARMED = True
    return sorted(out, key=lambda r: r["score"], reverse=True)


# ---------------------------------------------------------------------------
# Veri (scanner.rs::run_scan evreni)
# ---------------------------------------------------------------------------
#: Tarama dışı (scanner.rs::run_scan `excluded` birebir). BTCUSDT yalnız BTC'ye göre güç referansı.
_STABLE = frozenset({
    # stabil ve fiat
    "USDT", "FDUSD", "USDC", "TUSD", "EUR", "EURI", "AEUR", "TRY", "BRL", "GBP", "BIDR",
    "IDRT", "BKRW", "USDP", "DAI", "USDE", "RLUSD", "USD1", "XUSD", "BUSD", "BFUSD",
    # altın endeksli
    "PAXG", "XAUT",
    # yavaş majörler ve sarılı/stake türevleri
    "BTC", "ETH", "BNB", "TRX", "LTC", "WBTC", "WETH", "BETH", "WBETH", "BNSOL",
    # Erkan'ın hariç tuttukları
    "MAV", "SOPH", "FOGO",
})
MIN_QUOTE_TRY = 5_000_000.0
TOP_N = 16


# Son 5 dk mumunun açılışı bundan eskiyse sembol işlem görmüyor sayılır (3 mum).
STALE_BAR_MS = 15 * 60 * 1000


def klines_stale(klines: list | None, now_ms: float | None = None) -> bool:
    """Son mum bayat mı? Borsadan kalkmış sembollerde mumlar aylar önce biter."""
    if not klines:
        return True
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    try:
        return now_ms - float(klines[-1][0]) > STALE_BAR_MS
    except (TypeError, ValueError, IndexError):
        return True


def pick_universe(tickers: list[dict], tradable: set[str] | None = None) -> list[tuple[str, str, float]]:
    """(TRY sembolü, USDT sembolü, ch24) — 24s değişime göre ilk 16.

    `tradable` verilirse yalnız borsada işlem gören (status=TRADING) semboller alınır:
    kalkmış semboller 24s ticker'da donmuş hacim/değişimle kalıp evrende yer tutuyordu."""
    all_syms = {str(t.get("symbol") or "") for t in tickers or []}
    out = []
    for t in tickers or []:
        sym = str(t.get("symbol") or "")
        if not sym.endswith("TRY") or len(sym) <= 3:
            continue
        base = sym[:-3]
        if base in _STABLE or base.endswith(("UP", "DOWN", "BULL", "BEAR")):
            continue
        if tradable is not None and sym not in tradable:
            continue
        try:
            ch = float(t.get("priceChangePercent") or 0)
            qv = float(t.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            continue
        usd = f"{base}USDT"
        if qv < MIN_QUOTE_TRY or usd not in all_syms:
            continue
        out.append((sym, usd, ch))
    out.sort(key=lambda x: x[2], reverse=True)
    return out[:TOP_N]


def _fut_get_sync(path: str):
    req = urllib.request.Request(f"https://fapi.binance.com{path}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


_FUT_SYMS: dict = {"at": 0.0, "syms": set(), "mark": {}, "fund": {}}
#: sembol → (zaman, emir defteri): scanner ile aynı 90 sn önbellek.
_BOOK_CACHE: dict[str, tuple[float, dict]] = {}
BOOK_TTL_SEC = 90.0


#: sembol → (zaman, ADR14 %): scanner ile aynı 2 sa önbellek.
_ADR_CACHE: dict[str, tuple[float, float | None]] = {}
ADR_TTL_SEC = 7200.0


async def _adr14(sym: str) -> float | None:
    from app import binance_public

    hit = _ADR_CACHE.get(sym)
    if hit and time.time() - hit[0] < ADR_TTL_SEC:
        return hit[1]
    try:
        adr = adr14_from_daily(await binance_public.klines(sym, "1d", 15))
    except Exception as exc:  # noqa: BLE001 — ADR yoksa terim 0
        logger.debug("snapshot_rise %s günlük mumlar alınamadı: %s", sym, exc)
        return None
    _ADR_CACHE[sym] = (time.time(), adr)
    return adr


async def _book(sym: str) -> dict | None:
    from app import binance_public

    hit = _BOOK_CACHE.get(sym)
    if hit and time.time() - hit[0] < BOOK_TTL_SEC:
        return hit[1]
    try:
        book = await binance_public.depth(sym, 20)
    except Exception as exc:  # noqa: BLE001 — defter yoksa spread/dengesizlik terimleri 0
        logger.debug("snapshot_rise %s emir defteri alınamadı: %s", sym, exc)
        return None
    _BOOK_CACHE[sym] = (time.time(), book)
    return book


async def _futures_symbols() -> set[str]:
    """Vadeli karşılığı olan USDT sembolleri (premiumIndex, 60 sn önbellek)."""
    if time.time() - _FUT_SYMS["at"] > 60.0:
        try:
            rows = await asyncio.to_thread(_fut_get_sync, "/fapi/v1/premiumIndex")
            mark, fund = {}, {}
            for r in rows or []:
                try:
                    mark[str(r.get("symbol"))] = float(r.get("markPrice") or 0)
                except (TypeError, ValueError):
                    continue
                try:
                    fund[str(r.get("symbol"))] = float(r["lastFundingRate"]) * 100.0
                except (KeyError, TypeError, ValueError):
                    pass
            _FUT_SYMS.update(at=time.time(), syms={str(r.get("symbol")) for r in rows or []}, mark=mark,
                             fund=fund)
        except Exception as exc:  # noqa: BLE001 — vadeli yoksa s_fut/s_trap 0 (scanner ile aynı)
            logger.debug("snapshot_rise premiumIndex okunamadı: %s", exc)
    return _FUT_SYMS["syms"]


async def scan_once() -> list[dict]:
    """Evreni bir kez puanlar; yeni geçiş satırlarını döndürür."""
    from app import binance_public

    try:
        # /api/market-symbols ile aynı kaynak: Binance TR exchangeInfo, status=TRADING (10 dk önbellek).
        from app import binance_tr_public
        tradable: set[str] | None = set(await binance_tr_public.trading_symbols("TRY")) or None
    except Exception as exc:  # noqa: BLE001 — liste yoksa mum tazeliği kapısı yine korur
        logger.debug("snapshot_rise işlem gören sembol listesi alınamadı: %s", exc)
        tradable = None
    tickers = await binance_public.ticker_24h()
    universe = pick_universe(tickers, tradable)
    fut_syms = await _futures_symbols()
    usd_last: dict[str, float] = {}
    for t in tickers or []:
        try:
            usd_last[str(t.get("symbol") or "")] = float(t.get("lastPrice") or 0)
        except (TypeError, ValueError):
            continue
    day: dict[str, tuple[float, float]] = {}  # TRY sembolü → (24s tepe, 24s TRY hacmi)
    btc_ch24 = 0.0
    for t in tickers or []:
        try:
            name = str(t.get("symbol") or "")
            if name == "BTCUSDT":
                btc_ch24 = float(t.get("priceChangePercent") or 0)
            elif name.endswith("TRY"):
                day[name] = (float(t.get("highPrice") or 0), float(t.get("quoteVolume") or 0))
        except (TypeError, ValueError):
            continue
    btc_r4h = btc_r1h = 0.0
    try:  # scanner: BTCUSDT 5 dk ×70, 4 sa getiri (48 mum)
        bcl = [float(k[4]) for k in await binance_public.klines("BTCUSDT", "5m", 70)]
        if len(bcl) >= 50 and bcl[-1] > 0 and bcl[-49] > 0:
            btc_r4h = (bcl[-1] - bcl[-49]) / bcl[-49] * 100.0
            btc_r1h = (bcl[-1] - bcl[-13]) / bcl[-13] * 100.0 if bcl[-13] > 0 else 0.0
    except Exception as exc:  # noqa: BLE001 — yoksa fark 4 sa getirinin kendisi (scanner ile aynı)
        logger.debug("snapshot_rise BTC mumları alınamadı: %s", exc)
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(sym: str, usd: str, ch: float):
        async with sem:
            try:
                kl = await binance_public.klines(sym, "5m", KLINE_LIMIT)
                if klines_stale(kl):
                    return None
                usd_kl = fut_kl = None
                try:
                    usd_kl = await binance_public.klines(usd, "5m", 6)
                except Exception:  # noqa: BLE001 — g_buy yoksa s_global 0
                    usd_kl = None
                if usd in fut_syms:
                    try:
                        fut_kl = await asyncio.to_thread(
                            _fut_get_sync, f"/fapi/v1/klines?symbol={usd}&interval=5m&limit=6")
                    except Exception:  # noqa: BLE001 — f_ratio yoksa s_fut 0
                        fut_kl = None
                mark, spot = _FUT_SYMS["mark"].get(usd), usd_last.get(usd, 0.0)
                basis = (mark - spot) / spot * 100.0 if mark and mark > 0 and spot > 0 else None
                return evaluate(sym, kl, ch, usd_kl, fut_kl, basis_pct=basis, btc_r4h=btc_r4h,
                                funding_rate_pct=_FUT_SYMS["fund"].get(usd), book=await _book(sym),
                                btc_r1h=btc_r1h, adr14_pct=await _adr14(sym), h24=day.get(sym, (0.0, 0.0))[0],
                                qv24_try=day.get(sym, (0.0, 0.0))[1], btc_ch24=btc_ch24)
            except Exception as exc:  # noqa: BLE001
                logger.debug("snapshot_rise %s puanlanamadı: %s", sym, exc)
                return None

    scored = [r for r in await asyncio.gather(*(one(*u) for u in universe)) if r]
    stamp_r1(scored)
    STATS["scored"] = len(scored)
    STATS["high"] = sum(1 for r in scored if is_high(r))
    STATS["top"] = [{"symbol": r["symbol"], "score": r["score"], "badge": r.get("badge_label"),
                     "ch24": round(r["ch24"], 2)}
                    for r in sorted(scored, key=lambda r: r["score"], reverse=True)[:5]]
    # Radar taraması sekmesi için son taramanın tüm satırları (skora göre).
    _LAST_ROWS[:] = [{**r, "is_high": is_high(r)}
                     for r in sorted(scored, key=lambda r: (not r.get("badge"), -r["score"]))]
    sig = pick_transitions(scored)
    STATS["signals"] += len(sig)
    return sig


# ---------------------------------------------------------------------------
# Paper
# ---------------------------------------------------------------------------
def paper_levels(atr14_pct: float | None, h60_up: float | None, badge: str | None = None) -> tuple[float, float]:
    """Rozet paper işleminin stop ve kâr al yüzdeleri (masaüstü main.rs).

    Rozet: SL = clamp(1,2×ATR14%, 1,5, 3,0), TP = clamp(1 sa hedef, 1,5, 6,0).
    ÇİFT ML: SL = clamp(1,2×ATR14%, 2,0, 3,0), TP = %4."""
    atr_sl = 1.2 * float(atr14_pct or 0.0)
    if badge == ML_BADGE:
        return min(max(atr_sl, 2.0), 3.0), 4.0
    return min(max(atr_sl, 1.5), 3.0), min(max(float(h60_up or 0.0), 1.5), 6.0)


def build_envelope(row: dict) -> dict:
    sym = row["symbol"]
    price = float(row["price"])
    atr_pct = None
    try:
        from app.routers import auto_paper as _ap

        atr_pct = _ap._atr_pct_15m_cached(sym, price)
    except Exception:  # noqa: BLE001 — ATR yoksa çıkış planı varsayılan stopu kullanır
        atr_pct = None
    sl_pct, target = paper_levels(row.get("atr14_pct"), row.get("h60_up"), row.get("badge"))
    now = time.time()
    evidence = {"sources": [SOURCE], "ungated": True, "price": price, "atr_pct_15m": atr_pct, "detected_at": now,
                **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items() if k != "symbol"}}
    return {
        "symbol": sym,
        "title": f"📈 {row.get('badge_label') or 'Rozet'} · skor {row['score']} · {sym}",
        "message": f"24s %{row['ch24']:.1f} · 15dk %{row['r15']:.2f} · 1sa %{row['r1h']:.2f} · 4sa %{row['r4h']:.2f}",
        "tag": f"snapshot-rise-{sym}",
        "url": f"/symbol-analysis?symbol={sym}",
        "score": float(row["score"]),
        "scan_evidence": evidence,
        "target_pct": target,
        "horizon_minutes": 60,
        "price": price,
        "source": SOURCE,
        "mode": SOURCE,
        "notification_key": f"sr:{sym}:{KEY_TAG}{row.get('badge') or 'ROZET'}:{row['bar_ms']}",
        "detected_at": now,
        "sent_via_push": False,
        "push_skipped_reason": "snapshot_rise_no_push",
        "atr_pct": atr_pct,
        "badge_exit": {"sl_pct": sl_pct, "tp_pct": target},
    }


#: Son taramanın satırları ve son geçiş sinyalleri (Radar taraması sekmesi; bellek içi).
_LAST_ROWS: list[dict] = []
_RECENT: deque = deque(maxlen=50)


def _bump(reason: str) -> None:
    STATS["blocked"][reason] = STATS["blocked"].get(reason, 0) + 1


async def dispatch(rows: list[dict]) -> set[str]:
    """Geçiş satırları için kapısız paper açmayı dener. Hata fırlatmaz."""
    opened: set[str] = set()
    if not enabled():
        return opened
    from app.routers import auto_paper

    now = time.time()
    for row in rows or []:
        sym = row["symbol"]
        if row.get("ml_ok") is not True:  # Meta-ML Hakemi onayı olmadan asla
            continue
        last = _LAST_OPEN_AT.get(sym)
        if last is not None and now - last < cooldown_sec():
            _bump("cooldown")
            _RECENT.appendleft({"symbol": sym, "score": row["score"], "ch24": row["ch24"], "price": row["price"],
                                "vol_regime": row["vol_regime"], "badge": row.get("badge"),
                                "badge_label": row.get("badge_label"), "status": "blocked", "reason": "cooldown",
                                "at": now})
            continue
        STATS["attempted"] += 1
        try:
            result = await auto_paper.try_open_from_notification(build_envelope(row))
        except Exception as exc:  # noqa: BLE001
            logger.warning("snapshot_rise paper hatası (%s): %s", sym, exc)
            result = {"status": "blocked", "reason": "paper_error"}
        status = (result or {}).get("status")
        reason = (result or {}).get("reason") or ("opened" if status == "opened" else "paper_not_opened")
        if reason in ("already_open", "loss_cooldown"):
            continue  # her taramada yinelenen yapısal durum: sinyal listesini doldurmasın
        STATS["last"] = {"symbol": sym, "score": row["score"], "status": status, "reason": reason, "at": now}
        _RECENT.appendleft({"symbol": sym, "score": row["score"], "ch24": row["ch24"], "price": row["price"],
                            "vol_regime": row["vol_regime"], "badge": row.get("badge"),
                            "badge_label": row.get("badge_label"), "status": status, "reason": reason, "at": now})
        if status == "opened":
            STATS["opened"] += 1
            _LAST_OPEN_AT[sym] = now
            opened.add(sym)
            logger.info("SNAPSHOT_RISE paper AÇILDI %s (%s, skor %s, 24s %%%.1f)", sym, row.get("badge_label"),
                        row["score"], row["ch24"])
        else:
            _bump(reason)
    return opened


STATE_KEY = "snapshot_rise_last_high"


def restore_state(raw, now: float | None = None) -> bool:
    """Kayıtlı rozet geçmişini yükler. Kayıt en fazla `gap` kadar eskiyse geçerlidir: o zaman
    yeniden başlatma sırasında rozete geçen sembol yeni geçiş sayılır, zaten rozetli olan sayılmaz.
    Daha eskiyse (uzun kesinti) ilk tarama eskisi gibi yalnız tohumlar."""
    global _WARMED
    now = time.time() if now is None else now
    try:
        data = json.loads(raw) if raw else None
        saved_at = float(data["at"])
        last = {str(k): float(v) for k, v in data["last"].items()}
    except (TypeError, ValueError, KeyError, AttributeError):
        return False
    if not 0.0 <= now - saved_at <= gap_sec():
        return False
    _LAST_HIGH_AT.update(last)
    _WARMED = True
    return True


def dump_state(now: float | None = None) -> str:
    now = time.time() if now is None else now
    return json.dumps({"at": now, "last": {k: v for k, v in _LAST_HIGH_AT.items() if now - v <= 3600.0}})


async def run_background_loop() -> None:
    """Dakikada bir tarama + kapısız paper denemesi."""
    from app import database

    await asyncio.sleep(45)
    try:
        STATS["restored"] = restore_state(await database.get_llm_setting(STATE_KEY))
    except Exception as exc:  # noqa: BLE001 — okunamazsa ilk tarama tohumlar
        logger.debug("snapshot_rise durum yüklenemedi: %s", exc)
    while True:
        started = time.time()
        try:
            if enabled():
                rows = await scan_once()
                STATS["scans"] += 1
                STATS["last_scan"] = started
                await dispatch(rows)
                try:
                    await database.set_llm_setting(STATE_KEY, dump_state())
                except Exception as exc:  # noqa: BLE001
                    logger.debug("snapshot_rise durum kaydedilemedi: %s", exc)
                try:
                    from app import metrics

                    metrics.beat("snapshot_rise_loop")
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("snapshot_rise_loop hata: %s", exc)
        await asyncio.sleep(max(5.0, SCAN_INTERVAL_SEC - (time.time() - started)))


def snapshot() -> dict:
    return {"enabled": enabled(), "ungated": True, "entry": "badge", "badges": BADGE_LABELS,
            "gap_min": gap_sec() / 60.0, "cooldown_min": cooldown_sec() / 60.0, "warmed": _WARMED,
            "tracked": len(_LAST_HIGH_AT), **{k: STATS[k] for k in STATS}}


def badge_of_key(notification_key) -> str | None:
    """`sr:<SEMBOL>:V4.2.<ROZET>:<ms>` → rozet anahtarı. Eski sistem anahtarlarında (V3 işaretsiz) None."""
    parts = str(notification_key or "").split(":")
    if len(parts) < 4 or parts[0] != "sr" or not parts[2].startswith(KEY_TAG):
        return None
    badge = parts[2][len(KEY_TAG):]
    return badge if badge in BADGE_LABELS else None


def monitor_snapshot() -> dict:
    """Radar taraması sekmesi: durum + son taramanın tüm satırları + son geçiş sinyalleri."""
    return {**snapshot(), "rows": list(_LAST_ROWS), "recent_signals": list(_RECENT)}


async def report(day: str | None = None, include_archived: bool = False) -> dict:
    """Raporlar sekmesi: rozetle açılan otonom paper işlemleri (`notification_key` = `sr:<SEMBOL>:<ROZET>:<ms>`)."""
    from app import database

    since, until = database._resolve_time_bounds(day=day, default_to_today=False)

    def op(conn):
        floor = 0.0 if include_archived else float(database._report_floor_sync(conn) or 0.0)
        lower = max(floor, since or 0.0)
        clauses = ["notification_key LIKE ?"]
        args: list = ["sr:%"]
        if not include_archived:
            clauses.append("COALESCE(exit_reason, '') <> 'reset'")
        if lower > 0:
            clauses.append("COALESCE(exit_time, entry_time) >= ?")
            args.append(lower)
        if until is not None:
            clauses.append("COALESCE(exit_time, entry_time) < ?")
            args.append(until)
        sql = f"SELECT * FROM auto_paper_trades WHERE {' AND '.join(clauses)} ORDER BY entry_time DESC LIMIT 500"
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    # 2026-12-11 (Erkan: "eskilerini göstermeyelim"): yalnız güncel (V4.2) rozet sistemiyle açılan işlemler;
    # eski kurallarla açılanlar (V3 işaretsiz anahtar) veritabanında kalır, rapora ve toplamlara girmez.
    rows = [r for r in await database._run_db(op) if badge_of_key(r.get("notification_key"))]
    closed = [r for r in rows if r.get("status") == "closed"]
    open_rows = [r for r in rows if r.get("status") == "open"]
    pnls = [float(r.get("pnl") or 0.0) for r in closed]
    pcts = [float(r.get("pnl_pct") or 0.0) for r in closed]
    wins = sum(1 for x in pnls if x > 0)
    gain = sum(x for x in pnls if x > 0)
    loss = -sum(x for x in pnls if x < 0)
    by_reason: dict[str, dict] = {}
    for r in closed:
        b = by_reason.setdefault(str(r.get("exit_reason") or "-"), {"n": 0, "pnl": 0.0})
        b["n"] += 1
        b["pnl"] += float(r.get("pnl") or 0.0)
    by_badge: dict[str, dict] = {}
    for r in rows:
        key = badge_of_key(r.get("notification_key"))
        r["badge"] = key
        r["badge_label"] = BADGE_LABELS.get(key)
        b = by_badge.setdefault(key, {"badge": key, "label": r["badge_label"], "total": 0, "closed": 0,
                                                "wins": 0, "pnl": 0.0, "pct_sum": 0.0})
        b["total"] += 1
        if r.get("status") == "closed":
            b["closed"] += 1
            b["wins"] += 1 if float(r.get("pnl") or 0.0) > 0 else 0
            b["pnl"] += float(r.get("pnl") or 0.0)
            b["pct_sum"] += float(r.get("pnl_pct") or 0.0)
    for b in by_badge.values():
        b["win_rate"] = (b["wins"] / b["closed"] * 100.0) if b["closed"] else 0.0
        b["avg_pnl_pct"] = (b.pop("pct_sum") / b["closed"]) if b["closed"] else b.pop("pct_sum") * 0.0
    keep = ("id", "symbol", "status", "entry_price", "exit_price", "entry_time", "exit_time", "order_value_try",
            "pnl", "pnl_pct", "exit_reason", "stop_loss", "take_profit", "notification_score",
            "max_favorable_pct", "max_adverse_pct", "badge", "badge_label")
    return {
        "paper_only": True,
        "source": SOURCE,
        "status": snapshot(),
        "summary": {
            "total": len(rows),
            "open": len(open_rows),
            "closed": len(closed),
            "wins": wins,
            "win_rate": (wins / len(closed) * 100.0) if closed else 0.0,
            "net_pnl_try": sum(pnls),
            "avg_pnl_pct": (sum(pcts) / len(pcts)) if pcts else 0.0,
            "best_pct": max(pcts) if pcts else 0.0,
            "worst_pct": min(pcts) if pcts else 0.0,
            "profit_factor": (gain / loss) if loss > 0 else None,
        },
        "by_badge": sorted(by_badge.values(), key=lambda b: -b["total"]),
        "by_exit_reason": [{"reason": k, **v} for k, v in sorted(by_reason.items(), key=lambda kv: -kv[1]["n"])],
        "trades": [{k: r.get(k) for k in keep} for r in rows],
    }
