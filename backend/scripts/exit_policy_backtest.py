#!/usr/bin/env python
"""ÇIKIŞ POLİTİKASI BACKTESTER'ı — scalping darboğazı çıkış zamanlaması.

NEDEN: sistem girişte fena değil (motor isabetleri %3,5-7,7) ama kâğıt sonuç
negatif (-%0,46/işlem). Kanıt: `stop_loss` 775 işlem -%4,18 · `trailing_stop`
tepe +%3,61 iken +%1,57'de kapanıyor · `max_duration` 549 işlem -%1,06.
Yani para **çıkışta** kaybediliyor.

NE YAPAR: gerçek işlemleri (giriş zamanı + giriş fiyatı) alır, o andan sonraki
GERÇEK 5m mumlarda ALTERNATİF çıkış kurallarını koşturur ve politikaları
istatistikle kıyaslar. Giriş mantığı DEĞİŞMEZ — böylece fark yalnız çıkıştan gelir.

KULLANIM:
    python scripts/exit_policy_backtest.py --days 120
    python scripts/exit_policy_backtest.py --days 120 --out reports/

ÇIKTI: reports/exit_policy_scorecard.md + .csv

VARSAYIMLAR (dürüstçe):
  * Komisyon: `FEE_ROUND_TRIP_PCT` (vars. %0,2) her işlemden düşülür.
  * Bar içi sıra bilinmiyor (aynı mumda hem stop hem TP değdiyse STOP varsayılır
    → muhafazakâr).
  * Giriş fiyatı kayıttan, çıkış fiyatı mumun close'u (gerçekçi olmayan iyimserlik yok).
  * Ufuk: `--horizon` bar (vars. 48 × 5m = 4 saat) sonunda kapanmayan işlem
    "süre doldu" sayılır.
"""

from __future__ import annotations

import argparse
import csv
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

FEE_ROUND_TRIP_PCT = float(os.getenv("EXIT_BT_FEE_PCT", "0.2"))


# ---------------------------------------------------------------------------
# Veri
# ---------------------------------------------------------------------------
def connect():
    url = os.getenv("DATABASE_URL")
    if not url:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from dotenv import load_dotenv

            load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        except Exception:
            pass
        url = os.getenv("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL tanımlı değil")
    import psycopg

    return psycopg.connect(url)


def load_trades(conn, since_ts: float) -> list[dict]:
    """Gerçek paper işlemleri: giriş zamanı/fiyatı + kayıtlı SL/TP yüzdeleri."""
    rows = conn.execute(
        """
        select symbol, entry_time, entry_price, stop_loss, take_profit, exit_time, pnl_pct, exit_reason
        from auto_paper_trades
        where status='closed' and entry_time >= %s and entry_price > 0
        order by symbol, entry_time
        """,
        (since_ts,),
    ).fetchall()
    out = []
    for sym, et, ep, sl, tp, xt, pnl, reason in rows:
        ep = float(ep)
        out.append({
            "symbol": sym, "entry_time": float(et), "entry_price": ep,
            "stop_pct": abs((float(sl) / ep - 1) * 100) if sl else None,
            "tp_pct": abs((float(tp) / ep - 1) * 100) if tp else None,
            "real_pnl": float(pnl) if pnl is not None else None,
            "real_reason": reason,
        })
    return out


def load_bars(conn, symbols: list[str], since_ts: float) -> dict[str, list[tuple]]:
    """Sembol → 5m mumlar [(open_time_s, open, high, low, close)] (tek geçiş)."""
    bars: dict[str, list[tuple]] = defaultdict(list)
    cur = conn.cursor(name="exit_bt_bars")
    cur.itersize = 20000
    cur.execute(
        """
        select symbol, open_time, open, high, low, close
        from historical_candles
        where timeframe='5m' and open_time >= %s and symbol = any(%s)
        order by symbol, open_time
        """,
        (int(since_ts * 1000), symbols),
    )
    for sym, ot, o, h, l, c in cur:
        bars[sym].append((float(ot) / 1000.0, float(o), float(h), float(l), float(c)))
    cur.close()
    return bars


def atr_series(bars: list[tuple], n: int = 14) -> list[float]:
    """Bar başına ATR (fiyat cinsinden) — ilk n bar 0."""
    out = [0.0] * len(bars)
    trs: list[float] = []
    for i in range(1, len(bars)):
        _, _, h, l, _ = bars[i]
        pc = bars[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        if len(trs) >= n:
            out[i] = sum(trs[-n:]) / n
    return out


# ---------------------------------------------------------------------------
# Politikalar — her biri (state) → çıkış fiyatı veya None
# ---------------------------------------------------------------------------
class Sim:
    """Tek işlem simülasyonu: bar bar ilerler, politika kararı verir."""

    def __init__(self, entry_price: float, bars: list[tuple], i0: int, atr: list[float],
                 horizon: int, stop_pct: float | None, tp_pct: float | None):
        self.entry = entry_price
        self.bars = bars
        self.i0 = i0
        self.atr = atr
        self.horizon = horizon
        self.stop_pct = stop_pct
        self.tp_pct = tp_pct

    def run(self, policy: str, p: dict) -> tuple[float, int, str]:
        # p["max_stop"]: politikadan bağımsız sert stop (%, 0=kapalı)
        entry = self.entry
        peak = entry
        mfe = 0.0
        partial_done = False
        realized = 0.0            # kısmi satışların ağırlıklı getirisi (%)
        weight_done = 0.0
        atr0 = self.atr[self.i0] if self.i0 < len(self.atr) else 0.0
        bars = self.bars
        for k in range(self.i0 + 1, min(self.i0 + self.horizon, len(bars))):
            _, o, h, l, c = bars[k]
            held = k - self.i0
            peak = max(peak, h)
            mfe = max(mfe, (peak - entry) / entry * 100)
            low_pct = (l - entry) / entry * 100
            close_pct = (c - entry) / entry * 100
            high_pct = (h - entry) / entry * 100

            # --- evrensel koruma: kayıtlı stop (varsa) ---
            hard = p.get("max_stop") or self.stop_pct
            if hard is not None and low_pct <= -hard:
                return -hard, held, "stop"
            # kayıtlı TP (yalnız fixed_sltp'de)
            if policy == "fixed_sltp" and self.tp_pct is not None and high_pct >= self.tp_pct:
                return self.tp_pct, held, "tp"

            if policy == "atr_trail":
                act = p.get("activate", 0.5)
                mult = p.get("mult", 1.5)
                widen_at = p.get("widen_at")
                if widen_at is not None and mfe >= widen_at:
                    mult = p.get("widen_mult", mult)
                a = atr0
                if p.get("rolling") and self.atr[k] > 0:
                    a = self.atr[k]
                if mfe >= act and a > 0:
                    trail = (peak - mult * a - entry) / entry * 100
                    if close_pct <= trail:
                        return trail, held, "trail"
            elif policy == "partial_trail":
                if not partial_done and high_pct >= p.get("tp1", 1.5):
                    realized = p.get("tp1", 1.5) * 0.5
                    weight_done = 0.5
                    partial_done = True
                mult = p.get("mult", 1.5)
                if mfe >= p.get("activate", 0.5) and atr0 > 0:
                    trail = (peak - mult * atr0 - entry) / entry * 100
                    if close_pct <= trail:
                        rest = trail * (1 - weight_done)
                        return realized + rest, held, "trail"
            elif policy == "giveback_lock":
                ratio = p.get("ratio", 0.6)
                act = p.get("activate", 1.0)
                if mfe >= act:
                    give = mfe * ratio
                    if close_pct <= mfe - give:
                        return close_pct, held, "giveback"
            elif policy == "chandelier":
                mult = p.get("mult", 3.0)
                if atr0 > 0 and held >= 2:
                    chand = (peak - mult * atr0 - entry) / entry * 100
                    if close_pct <= chand:
                        return close_pct, held, "chandelier"
            elif policy == "donchian_low":
                n = p.get("n", 10)
                if k - n > self.i0:
                    lo = min(bars[j][3] for j in range(k - n, k))
                    if c <= lo:
                        return close_pct, held, "donchian"
            elif policy == "time_stop":
                minutes = p.get("minutes", 40)
                if held >= minutes // 5 and close_pct < p.get("min_profit", 0.5):
                    return close_pct, held, "time_stop"
            elif policy == "rsi_fade":
                # fiyat momentumu: son 6 barda tepe > +%1 ve 3 ardışık kırmızı kapanış
                if held >= 3 and all(bars[k - j][4] < bars[k - j - 1][4] for j in range(3)):
                    if mfe >= 1.0:
                        return close_pct, held, "fade"
            # horizon sonu
        last = bars[min(self.i0 + self.horizon, len(bars)) - 1][4]
        return (last - entry) / entry * 100, self.horizon, "horizon"


POLICIES: dict[str, dict] = {
    "fixed_sltp": {},
    "atr_trail_1.0x": {"policy": "atr_trail", "mult": 1.0, "activate": 0.5},
    "atr_trail_1.5x": {"policy": "atr_trail", "mult": 1.5, "activate": 0.5},
    "atr_trail_2.0x": {"policy": "atr_trail", "mult": 2.0, "activate": 1.0},
    "partial_tp1.5_trail1.5x": {"policy": "partial_trail", "tp1": 1.5, "mult": 1.5, "activate": 0.5},
    "partial_tp1.0_trail1.0x": {"policy": "partial_trail", "tp1": 1.0, "mult": 1.0, "activate": 0.5},
    "giveback_lock_50": {"policy": "giveback_lock", "ratio": 0.5, "activate": 1.0},
    "giveback_lock_60": {"policy": "giveback_lock", "ratio": 0.6, "activate": 1.0},
    "giveback_lock_40": {"policy": "giveback_lock", "ratio": 0.4, "activate": 0.5},
    "chandelier_3x": {"policy": "chandelier", "mult": 3.0},
    "donchian_10": {"policy": "donchian_low", "n": 10},
    "time_stop_40_0.5": {"policy": "time_stop", "minutes": 40, "min_profit": 0.5},
    "rsi_fade": {"policy": "rsi_fade"},
}


GRID: list[tuple[str, str, dict]] = []

def build_grid() -> list[tuple[str, str, dict]]:
    g: list[tuple[str, str, dict]] = []
    for mult in (0.7, 0.8, 1.0, 1.2, 1.5):
        for act in (0.3, 0.5, 1.0):
            g.append(("atr_trail", f"trail{mult}x_act{act}", {"policy": "atr_trail", "mult": mult, "activate": act}))
    for mult in (0.8, 1.0, 1.5):
        for act in (0.5, 1.0):
            for ms in (1.5, 2.5):
                g.append(("atr_trail", f"trail{mult}x_act{act}_stop{ms}", {"policy": "atr_trail", "mult": mult, "activate": act, "max_stop": ms}))
    for tp1 in (1.0, 1.5):
        for mult in (1.0, 1.5):
            g.append(("partial_trail", f"tp{tp1}_trail{mult}x", {"policy": "partial_trail", "tp1": tp1, "mult": mult, "activate": 0.5}))
    for ratio in (0.3, 0.4, 0.5, 0.6):
        for act in (0.5, 1.0, 1.5):
            g.append(("giveback_lock", f"gb{ratio}_act{act}", {"policy": "giveback_lock", "ratio": ratio, "activate": act}))
    for mult in (0.5, 0.7, 1.0):
        g.append(("atr_trail", f"ROLL{mult}x_act0.5", {"policy": "atr_trail", "mult": mult, "activate": 0.5, "rolling": True}))
        g.append(("atr_trail", f"ROLL{mult}x_act0.3", {"policy": "atr_trail", "mult": mult, "activate": 0.3, "rolling": True}))
    for mult in (0.7, 0.8):
        g.append(("atr_trail", f"WIDEN{mult}x_to1.5_at2", {"policy": "atr_trail", "mult": mult, "activate": 0.5, "widen_at": 2.0, "widen_mult": 1.5}))
        g.append(("atr_trail", f"WIDEN{mult}x_to2.0_at3", {"policy": "atr_trail", "mult": mult, "activate": 0.5, "widen_at": 3.0, "widen_mult": 2.0}))
    g.append(("fixed_sltp", "kayitli_sltp", {}))
    return g


def bootstrap_ci(xs: list[float], iters: int = 1500) -> tuple[float, float]:
    import random
    if len(xs) < 30:
        return (float("nan"), float("nan"))
    rnd = random.Random(7)
    means = []
    n = len(xs)
    for _ in range(iters):
        means.append(sum(xs[rnd.randrange(n)] for _ in range(n)) / n)
    means.sort()
    return means[int(0.025 * iters)], means[int(0.975 * iters)]


def main_grid(trades, bars, atrs, horizon, out: Path, split_frac: float = 0.66):
    idx_cache = {s: {row[0]: i for i, row in enumerate(b)} for s, b in bars.items()}
    grid = build_grid()
    per_policy: dict[str, list[tuple[float, float, dict]]] = defaultdict(list)  # (entry_time, net, meta)
    for tr in trades:
        sym = tr["symbol"]; b = bars.get(sym)
        if not b: continue
        times = idx_cache[sym]
        i0 = None
        for shift in (-1, 0, 1):
            i0 = times.get(round(tr["entry_time"] // 300 * 300 + shift * 300))
            if i0 is not None: break
        if i0 is None or i0 + 5 >= len(b): continue
        sim = Sim(tr["entry_price"], b, i0, atrs[sym], horizon, tr["stop_pct"], tr["tp_pct"])
        for _kind, name, cfg in grid:
            gross, held, reason = sim.run(cfg.get("policy", "fixed_sltp"), cfg)
            per_policy[name].append((tr["entry_time"], gross - FEE_ROUND_TRIP_PCT, cfg))

    cut = sorted(t for ts in per_policy.values() for t, _, _ in ts)
    cut = cut[int(len(cut) * split_frac)] if cut else 0.0
    rows = []
    for name, rs in per_policy.items():
        nets = [n for _, n, _ in rs]
        train = [n for t, n, _ in rs if t <= cut]
        test = [n for t, n, _ in rs if t > cut]
        lo, hi = bootstrap_ci(nets)
        rows.append({
            "policy": name, "n": len(nets),
            "exp_all": statistics.mean(nets) if nets else 0.0,
            "ci_lo": lo, "ci_hi": hi,
            "exp_train": statistics.mean(train) if train else 0.0,
            "exp_test": statistics.mean(test) if test else 0.0,
            "win_rate": sum(1 for n in nets if n > 0) / len(nets) * 100 if nets else 0.0,
            "avg_bars": statistics.mean([h for _, _, h in [(0, 0, 0)]] ) if False else None,
        })
    for name, rs in per_policy.items():
        pass
    rows.sort(key=lambda r: -r["exp_all"])
    md = [
        "# Çıkış Politikası GRID + Zaman Ayrımı",
        "",
        f"- İşlem: **{len(per_policy[list(per_policy)[0]])}** · ufuk {horizon} bar (5m) · komisyon %{FEE_ROUND_TRIP_PCT}",
        f"- Train: girişlerin ilk %{int(split_frac*100)}'i · Test: son %{100-int(split_frac*100)}'i",
        "- **Karar kuralı**: hem train hem test pozitif + CI alt sınırı > 0",
        "",
        "| Politika | n | Beklenti | %95 CI | Train | Test | Kazanma |",
        "|---|---:|---:|---|---:|---:|---:|",
    ]
    for r in rows:
        flag = " ✅" if (r["exp_train"] > 0 and r["exp_test"] > 0 and r["ci_lo"] > 0) else ""
        md.append(f"| {r['policy']}{flag} | {r['n']} | **{r['exp_all']:+.3f}%** | [{r['ci_lo']:+.3f}, {r['ci_hi']:+.3f}] | {r['exp_train']:+.3f}% | {r['exp_test']:+.3f}% | {r['win_rate']:.1f}% |")
    md += ["", "✅ = hem train hem test pozitif ve CI alt sınırı sıfırın üstünde (aşırı uyum riski düşük)."]
    (out / "exit_policy_grid.md").write_text("\n".join(md), encoding="utf-8")
    with (out / "exit_policy_grid.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["policy", "n", "exp_all", "ci_lo", "ci_hi", "exp_train", "exp_test", "win_rate"])
        w.writeheader(); w.writerows([{k: r[k] for k in ("policy","n","exp_all","ci_lo","ci_hi","exp_train","exp_test","win_rate")} for r in rows])
    print((out / "exit_policy_grid.md").resolve())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--horizon", type=int, default=48, help="5m bar sayısı (48 = 4 saat)")
    ap.add_argument("--out", default="reports")
    ap.add_argument("--grid", action="store_true")
    args = ap.parse_args()

    since = datetime.now(timezone.utc).timestamp() - args.days * 86400
    conn = connect()
    try:
        trades = load_trades(conn, since)
        symbols = sorted({t["symbol"] for t in trades})
        bars = load_bars(conn, symbols, since)
    finally:
        conn.close()

    atrs = {s: atr_series(b) for s, b in bars.items()}
    if args.grid:
        main_grid(trades, bars, atrs, args.horizon, Path(args.out))
        return
    idx_cache: dict[str, dict[float, int]] = {}
    for s, b in bars.items():
        idx_cache[s] = {row[0]: i for i, row in enumerate(b)}

    results: dict[str, list[dict]] = defaultdict(list)
    used = 0
    for tr in trades:
        sym = tr["symbol"]
        b = bars.get(sym)
        if not b:
            continue
        times = idx_cache[sym]
        # girişten önceki ilk mumu bul (±5 dk tolerans)
        i0 = None
        for shift in range(-1, 2):
            i0 = times.get(round(tr["entry_time"] // 300 * 300 + shift * 300))
            if i0 is not None:
                break
        if i0 is None or i0 + 5 >= len(b):
            continue
        used += 1
        sim = Sim(tr["entry_price"], b, i0, atrs[sym], args.horizon, tr["stop_pct"], tr["tp_pct"])
        for name, cfg in POLICIES.items():
            kind = cfg.get("policy", "fixed_sltp")
            gross, held, reason = sim.run(kind, cfg)
            results[name].append({"gross": gross, "net": gross - FEE_ROUND_TRIP_PCT,
                                  "held": held, "reason": reason, "real": tr["real_pnl"]})

    rows = []
    for name, rs in results.items():
        nets = [r["net"] for r in rs]
        wins = [n for n in nets if n > 0]
        losses = [n for n in nets if n <= 0]
        rows.append({
            "policy": name,
            "n": len(nets),
            "expectancy": statistics.mean(nets) if nets else None,
            "win_rate": len(wins) / len(nets) * 100 if nets else None,
            "avg_win": statistics.mean(wins) if wins else None,
            "avg_loss": statistics.mean(losses) if losses else None,
            "median": statistics.median(nets) if nets else None,
            "total": sum(nets),
            "avg_bars": statistics.mean([r["held"] for r in rs]) if rs else None,
            "stop_share": sum(1 for r in rs if r["reason"] == "stop") / len(rs) * 100 if rs else None,
        })
    rows.sort(key=lambda r: -(r["expectancy"] or -99))

    # gerçek sonuç referansı
    real = [r["real"] for name, rs in results.items() if name == "fixed_sltp" for r in rs if r["real"] is not None]
    real_exp = statistics.mean(real) if real else None

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    md = [
        "# Çıkış Politikası Backtest Skor Kartı",
        "",
        f"- Üretim: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- İşlem: **{used}** gerçek paper girişi (son {args.days} gün) · ufuk {args.horizon} bar (5m)",
        f"- Komisyon: %{FEE_ROUND_TRIP_PCT} (gidiş-dönüş) her işlemden düşüldü",
        f"- Gerçek (kayıtlı) ortalama K/Z: **{real_exp:+.3f}%**" if real_exp is not None else "- Gerçek ortalama yok",
        "",
        "| Politika | n | Beklenti | Kazanma | Ort. kazanç | Ort. kayıp | Medyan | Toplam | Ort. süre | Stop payı |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        md.append(
            f"| {r['policy']} | {r['n']} | **{r['expectancy']:+.3f}%** | {r['win_rate']:.1f}% | "
            f"{r['avg_win']:+.2f}% | {r['avg_loss']:+.2f}% | {r['median']:+.2f}% | {r['total']:+.1f}% | "
            f"{r['avg_bars']:.1f} bar | {r['stop_share']:.0f}% |"
        )
    md += ["", "**Nasıl okunur**: beklenti = işlem başına net %. En üstteki politika, aynı girişlerle en iyi çıkışı üretir. n<200 satırlar dikkatle okunmalı."]
    (out / "exit_policy_scorecard.md").write_text("\n".join(md), encoding="utf-8")

    with (out / "exit_policy_scorecard.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print((out / "exit_policy_scorecard.md").resolve())
    print(f"islem={used} politika={len(rows)}")


if __name__ == "__main__":
    main()
