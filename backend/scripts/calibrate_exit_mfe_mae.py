"""R2 (2026-12-05): MFE/MAE ile CHANDELIER k ve TP1 kalibrasyonu (walk-forward).

NEDEN: auto_paper işlemleri ort. MFE +%3,4'e ulaşıp net PnL negatif kapanıyor
(MFE'nin çoğu geri veriliyor). Sabit BE/trailing yüzdeleri yerine, kapanmış
işlemlerin MFE/MAE dağılımı ATR15 birimine çevrilip chandelier k'si ve TP1
(ATR katı) maliyet sonrası net PnL'i en çoklayacak şekilde seçilir.

GİRDİ (biri):
  * --csv DOSYA : sütunlar `symbol, entry_price, exit_price, pnl_pct,
    max_favorable_pct, max_adverse_pct, entry_atr15_pct, entry_time,
    order_value_try` (+ opsiyonel `bars`: JSON mum listesi
    [{"open_time","high","low","close"}], `sl_pct`). Çevrimdışı çalışır.
  * (varsayılan) DB: `database.get_closed_auto_paper_trades_for_exit_calibration`.

SİMÜLASYON:
  * `bars` varsa: `paper_sim.simulate_exit` (kısmi bacak + chandelier) ile mum
    mum oynatılır (kötümser bar-içi sıra).
  * Yoksa YAKLAŞIM (belgeli): yol bilinmez; yalnız MFE (tepe) ve gerçekleşen
    çıkış bilinir. Varsayım: tepe, gerçekleşen çıkıştan ÖNCE görüldü.
      - MFE < TP1 → işlem bugünkü gibi kapanır (TP1 öncesi kurallar değişmedi).
      - MFE ≥ TP1 → `f` pay TP1'de satılır; kalan için: tepeden geri çekilme
        (MFE − çıkış) ≥ k ise chandelier stopu `max(BE, MFE − k)`'da tetiklenir,
        değilse kalan bugünkü çıkışta (en az BE+maliyet stopunda) kapanır.
    Bu yaklaşım TP1 sonrası yeniden yükselişleri göremez (kötümser değil,
    nötr-iyimser olabilir) → sonucu canlıya almadan önce 1m replay ile teyit edin.
  * Maliyet: gidiş-dönüş `--cost-pct` (vars. %0,25) net'ten düşülür.

YÖNTEM: işlemler zamana göre sıralanır, `--folds` parçaya bölünür; her parça
için önceki TÜM parçalarda (genişleyen pencere) en iyi (k, tp1) seçilip o parçada
ölçülür (örneklem dışı). OOS toplamı bugünkü çıkıştan iyi değilse sonuç
`accepted=false` yazılır ve TP1 YAZILMAZ (canlı TP1 kuralı değişmez).

KULLANIM:
    python backend/scripts/calibrate_exit_mfe_mae.py --csv trades.csv --out /tmp/x.json
    python backend/scripts/calibrate_exit_mfe_mae.py            # DB'den, app/data'ya yazar
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

K_GRID = (1.5, 2.0, 2.5, 3.0)
TP1_GRID = (1.0, 1.5, 2.0)
DEFAULT_OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "data",
                           "exit_mfe_calibration.json")


def _f(v, default=None):
    try:
        if v is None or v == "":
            return default
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def normalize(rows: list[dict], atr_default_pct: float | None = None) -> list[dict]:
    """Satırları ATR15 birimine çevirir; ATR'siz/eksik satırlar atlanır."""
    out = []
    for r in rows:
        entry = _f(r.get("entry_price"))
        atr = _f(r.get("entry_atr15_pct"), atr_default_pct)
        mfe = _f(r.get("max_favorable_pct"))
        mae = _f(r.get("max_adverse_pct"), 0.0)
        exit_price = _f(r.get("exit_price"))
        if not entry or entry <= 0 or not atr or atr <= 0 or mfe is None:
            continue
        if exit_price and exit_price > 0:
            exit_pct = (exit_price / entry - 1.0) * 100.0
        else:
            exit_pct = _f(r.get("pnl_pct"))
            if exit_pct is None:
                continue
        bars = r.get("bars")
        if isinstance(bars, str) and bars.strip():
            try:
                bars = json.loads(bars)
            except ValueError:
                bars = None
        out.append({
            "symbol": str(r.get("symbol") or "").upper(),
            "entry_time": _f(r.get("entry_time"), 0.0),
            "entry": entry,
            "atr_pct": atr,
            "mfe_atr": max(0.0, mfe) / atr,
            "mae_atr": abs(min(0.0, mae)) / atr,
            "exit_atr": exit_pct / atr,
            "order_value": _f(r.get("order_value_try"), 100.0) or 100.0,
            "bars": bars if isinstance(bars, list) and bars else None,
            "sl_pct": _f(r.get("sl_pct"), 2.0),
        })
    out.sort(key=lambda x: x["entry_time"])
    return out


def trade_net_pct(t: dict, k: float | None, tp1_atr: float | None, fraction: float, cost_pct: float) -> float:
    """Tek işlemin net %'i. k/tp1 None → bugünkü çıkış (taban çizgi)."""
    a = t["atr_pct"]
    if k is None or tp1_atr is None:
        return t["exit_atr"] * a - cost_pct
    if t.get("bars"):
        from app.paper_sim import simulate_exit

        res = simulate_exit(
            t["bars"], t["entry"], entry_time=0.0, tp_pct=0.0, sl_pct=t["sl_pct"],
            trail_trigger_pct=0.0, no_profit_min=0.0, max_hold_min=0.0,
            commission_pct=cost_pct / 200.0, partial_tp_pct=tp1_atr * a, partial_fraction=fraction,
            chandelier_atr=t["entry"] * a / 100.0, chandelier_k=k,
        )
        return float(res["sim_pct"] or 0.0)
    if t["mfe_atr"] < tp1_atr:
        return t["exit_atr"] * a - cost_pct
    be_atr = cost_pct / a
    if t["mfe_atr"] - t["exit_atr"] >= k:
        runner = max(be_atr, t["mfe_atr"] - k)
    else:
        runner = max(be_atr, t["exit_atr"])
    gross_atr = fraction * tp1_atr + (1.0 - fraction) * runner
    return gross_atr * a - cost_pct


def total_net_try(trades, k, tp1, fraction, cost_pct) -> float:
    return sum(trade_net_pct(t, k, tp1, fraction, cost_pct) * t["order_value"] / 100.0 for t in trades)


def best_params(trades, fraction, cost_pct, k_grid=K_GRID, tp1_grid=TP1_GRID):
    best = None
    for k in k_grid:
        for tp1 in tp1_grid:
            v = total_net_try(trades, k, tp1, fraction, cost_pct)
            if best is None or v > best[0] + 1e-12:
                best = (v, k, tp1)
    return best


def walk_forward(trades, folds=4, fraction=0.5, cost_pct=0.25, k_grid=K_GRID, tp1_grid=TP1_GRID) -> dict:
    n = len(trades)
    folds = max(2, int(folds))
    size = max(1, n // folds)
    chunks = [trades[i * size:(i + 1) * size] for i in range(folds - 1)] + [trades[(folds - 1) * size:]]
    steps, oos, oos_base = [], 0.0, 0.0
    for i in range(1, len(chunks)):
        train = [t for c in chunks[:i] for t in c]
        test = chunks[i]
        if not train or not test:
            continue
        _, k, tp1 = best_params(train, fraction, cost_pct, k_grid, tp1_grid)
        v = total_net_try(test, k, tp1, fraction, cost_pct)
        b = total_net_try(test, None, None, fraction, cost_pct)
        oos += v
        oos_base += b
        steps.append({"fold": i, "train_n": len(train), "test_n": len(test), "k": k, "tp1_atr": tp1,
                      "oos_net_try": round(v, 4), "oos_baseline_try": round(b, 4)})
    full = best_params(trades, fraction, cost_pct, k_grid, tp1_grid)
    return {"steps": steps, "oos_net_try": round(oos, 4), "oos_baseline_try": round(oos_base, 4),
            "full_k": full[1], "full_tp1_atr": full[2], "full_in_sample_try": round(full[0], 4)}


def calibrate(rows, *, folds=4, fraction=0.5, cost_pct=0.25, atr_default_pct=None,
              per_symbol=False, min_symbol_trades=40, default_k=2.0) -> dict:
    trades = normalize(rows, atr_default_pct)
    result = {
        "generated_at": time.time(),
        "method": "walk_forward_expanding",
        "approximation": "bars_replay" if trades and all(t["bars"] for t in trades) else "mfe_exit_path_approx",
        "n_trades": len(trades),
        "fraction": fraction,
        "cost_pct": cost_pct,
        "grid": {"k": list(K_GRID), "tp1_atr": list(TP1_GRID)},
        "global": {"k": default_k},
        "symbols": {},
        "accepted": False,
    }
    if len(trades) < max(8, folds * 2):
        result["note"] = "yetersiz örnek — yalnız varsayılan k yazıldı"
        return result
    wf = walk_forward(trades, folds, fraction, cost_pct)
    result["walk_forward"] = wf
    accepted = wf["oos_net_try"] > wf["oos_baseline_try"]
    result["accepted"] = accepted
    if accepted:
        result["global"] = {"k": wf["full_k"], "tp1_atr": wf["full_tp1_atr"]}
        if per_symbol:
            by_sym: dict[str, list] = {}
            for t in trades:
                by_sym.setdefault(t["symbol"], []).append(t)
            for sym, ts in by_sym.items():
                if len(ts) < min_symbol_trades:
                    continue
                v, k, _tp1 = best_params(ts, fraction, cost_pct)
                if v > total_net_try(ts, wf["full_k"], wf["full_tp1_atr"], fraction, cost_pct):
                    result["symbols"][sym] = {"k": k, "n": len(ts), "in_sample_try": round(v, 4)}
    else:
        result["note"] = "OOS net taban çizgiyi geçmedi — TP1 yazılmadı, k varsayılan"
    # MAE/MFE özet (ATR birimi) — stop/TP tartışması için.
    mfes = sorted(t["mfe_atr"] for t in trades)
    maes = sorted(t["mae_atr"] for t in trades)

    def q(xs, p):
        return round(xs[min(len(xs) - 1, int(p * (len(xs) - 1)))], 4)

    result["distribution_atr"] = {
        "mfe": {"p25": q(mfes, 0.25), "p50": q(mfes, 0.5), "p75": q(mfes, 0.75), "p90": q(mfes, 0.9)},
        "mae": {"p50": q(maes, 0.5), "p80": q(maes, 0.8), "p90": q(maes, 0.9)},
    }
    return result


def read_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


async def read_db(limit: int) -> list[dict]:
    from app import database

    # Sütun (`entry_atr15_pct`) uygulama açılışındaki göçle oluşur; betik canlı DB'yi okur.
    database._mark_auto_paper_fills_schema_ready(True)
    return await database.get_closed_auto_paper_trades_for_exit_calibration(limit=limit)


def main(argv=None) -> int:
    # Yalnız komut satırı: uygulama içinden (Kalibrasyon sekmesi) içe aktarılınca
    # süreç ortamını DEĞİŞTİRMEZ.
    os.environ.setdefault("SCALPER_ENV", "development")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--csv", help="Çevrimdışı girdi CSV")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--folds", type=int, default=4)
    ap.add_argument("--fraction", type=float, default=0.5)
    ap.add_argument("--cost-pct", type=float, default=0.25)
    ap.add_argument("--atr-default-pct", type=float, default=None,
                    help="entry_atr15_pct boş satırlar için varsayılan ATR15 %% (yoksa atlanır)")
    ap.add_argument("--per-symbol", action="store_true")
    ap.add_argument("--min-symbol-trades", type=int, default=40)
    ap.add_argument("--limit", type=int, default=5000)
    ap.add_argument("--dry-run", action="store_true", help="JSON yazma, yalnız yazdır")
    args = ap.parse_args(argv)
    rows = read_csv(args.csv) if args.csv else asyncio.run(read_db(args.limit))
    result = calibrate(rows, folds=args.folds, fraction=args.fraction, cost_pct=args.cost_pct,
                       atr_default_pct=args.atr_default_pct, per_symbol=args.per_symbol,
                       min_symbol_trades=args.min_symbol_trades)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if not args.dry_run:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        tmp = args.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
