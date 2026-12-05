"""Doğrulama istatistikleri (R8): purged K-fold, walk-forward, PSR/DSR, PBO (CSCV), PSI.

Saf numpy; veri tabanı/IO yok.
"""
import itertools
import math

import numpy as np

_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam yaklaşımı (hata < 1.2e-9)."""
    p = min(max(float(p), 1e-12), 1 - 1e-12)
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    if p < 0.02425:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > 1 - 0.02425:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


def purged_kfold_indices(event_start_times, event_end_times, n_splits=5, embargo_frac=0.01):
    """(train_idx, test_idx) listesi. Test penceresiyle zaman olarak örtüşen
    eğitim olayları atılır; test sonrası embargo (toplam süre * embargo_frac) uygulanır.
    Olaylar başlangıç zamanına göre sıralı olmak zorunda değildir."""
    start = np.asarray(event_start_times, dtype=float)
    end = np.asarray(event_end_times, dtype=float)
    n = len(start)
    if n != len(end):
        raise ValueError("start/end uzunlukları farklı")
    if n_splits < 2 or n < n_splits:
        raise ValueError("n_splits geçersiz")
    order = np.argsort(start, kind="stable")
    span = float(end.max() - start.min()) if n else 0.0
    embargo = span * max(0.0, float(embargo_frac))
    folds = np.array_split(order, n_splits)
    out = []
    for test in folds:
        t0, t1 = start[test].min(), end[test].max()
        # eğitim olayı [s,e] testle örtüşüyorsa (s<=t1 ve e>=t0) ya da embargoda ise at
        overlap = (start <= t1) & (end >= t0)
        embargoed = (start > t1) & (start <= t1 + embargo)
        mask = ~(overlap | embargoed)
        train = np.where(mask)[0]
        out.append((train, np.sort(test)))
    return out


def walk_forward_splits(n, n_splits=5, min_train_frac=0.3, embargo=0, anchored=True):
    """Kronolojik (train_idx, test_idx) listesi. Eğitim ile test arasında `embargo` örnek boşluk."""
    n = int(n)
    first = int(n * min_train_frac)
    if n_splits < 1 or first < 1 or first >= n:
        raise ValueError("walk-forward parametreleri geçersiz")
    edges = np.linspace(first, n, n_splits + 1).astype(int)
    out = []
    for i in range(n_splits):
        a, b = edges[i], edges[i + 1]
        if b <= a:
            continue
        tr_end = max(0, a - int(embargo))
        tr_start = 0 if anchored else max(0, tr_end - first)
        out.append((np.arange(tr_start, tr_end), np.arange(a, b)))
    return out


def probabilistic_sharpe_ratio(sr, sr_benchmark=0.0, skew=0.0, kurt=3.0, n_obs=100):
    """PSR (Bailey & LdP 2012). sr dönem-başı (annualize edilmemiş) Sharpe; kurt = ham basıklık (normal=3)."""
    if n_obs is None or n_obs < 2:
        return float("nan")
    denom = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr * sr
    if denom <= 0:
        return float("nan")
    z = (sr - sr_benchmark) * math.sqrt(n_obs - 1) / math.sqrt(denom)
    return _norm_cdf(z)


def expected_max_sharpe(n_trials, sr_variance):
    """N bağımsız denemede beklenen maksimum Sharpe (H0 altında)."""
    if n_trials <= 1 or sr_variance <= 0:
        return 0.0
    n = float(n_trials)
    return math.sqrt(sr_variance) * (
        (1 - _EULER_GAMMA) * _norm_ppf(1 - 1.0 / n) + _EULER_GAMMA * _norm_ppf(1 - 1.0 / (n * math.e)))


def deflated_sharpe_ratio(sr, n_trials, skew=0.0, kurt=3.0, n_obs=100, sr_variance_across_trials=None):
    """DSR = PSR(sr | benchmark = beklenen maksimum Sharpe). Bailey & LdP 2014.
    sr_variance_across_trials verilmezse 1/(n_obs-1) varsayılır (tek deneme gürültüsü)."""
    if sr_variance_across_trials is None:
        sr_variance_across_trials = 1.0 / max(1, n_obs - 1)
    bench = expected_max_sharpe(int(n_trials), float(sr_variance_across_trials))
    return probabilistic_sharpe_ratio(sr, bench, skew, kurt, n_obs)


def sharpe_stats(returns):
    """(sr, skew, ham_kurt, n) — dönem-başı."""
    x = np.asarray(returns, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return 0.0, 0.0, 3.0, n
    sd = x.std(ddof=1)
    if sd <= 0:
        return 0.0, 0.0, 3.0, n
    z = (x - x.mean()) / sd
    return float(x.mean() / sd), float((z ** 3).mean()), float((z ** 4).mean()), n


def pbo_cscv(perf_matrix, n_partitions=8, max_combos=2000, seed=0):
    """Backtest aşırı uyum olasılığı (CSCV, Bailey vd.). perf_matrix [T x N] (satır=zaman, sütun=strateji).
    Dönüş: {"pbo", "n_combos", "logits"}. IS'te en iyi stratejinin OOS medyan altında kalma oranı."""
    m = np.asarray(perf_matrix, dtype=float)
    t, n = m.shape
    s = int(n_partitions)
    if s % 2:
        s -= 1
    if n < 2 or s < 2 or t < s:
        return {"pbo": float("nan"), "n_combos": 0, "logits": []}
    blocks = np.array_split(np.arange(t), s)
    combos = list(itertools.combinations(range(s), s // 2))
    if len(combos) > max_combos:
        rng = np.random.default_rng(seed)
        combos = [combos[i] for i in rng.choice(len(combos), max_combos, replace=False)]
    logits = []
    for c in combos:
        is_idx = np.concatenate([blocks[i] for i in c])
        oos_idx = np.concatenate([blocks[i] for i in range(s) if i not in c])
        is_perf = m[is_idx].mean(axis=0)
        oos_perf = m[oos_idx].mean(axis=0)
        best = int(np.argmax(is_perf))
        rank = (oos_perf < oos_perf[best]).sum() + 0.5 * ((oos_perf == oos_perf[best]).sum() - 1)
        w = (rank + 1) / (n + 1)
        logits.append(math.log(w / (1 - w)))
    arr = np.asarray(logits)
    return {"pbo": float((arr <= 0).mean()), "n_combos": len(combos), "logits": logits}


def psi(expected, actual, bins=10, eps=1e-4):
    """Population Stability Index; kovalar referansın (expected) yüzdeliklerinden."""
    e = np.asarray(expected, dtype=float)
    a = np.asarray(actual, dtype=float)
    e, a = e[np.isfinite(e)], a[np.isfinite(a)]
    if len(e) < 2 or len(a) < 2:
        return float("nan")
    edges = np.unique(np.quantile(e, np.linspace(0, 1, bins + 1)))
    if len(edges) < 3:
        return 0.0
    edges[0], edges[-1] = -np.inf, np.inf
    pe = np.histogram(e, edges)[0] / len(e)
    pa = np.histogram(a, edges)[0] / len(a)
    pe, pa = np.clip(pe, eps, None), np.clip(pa, eps, None)
    return float(np.sum((pa - pe) * np.log(pa / pe)))
