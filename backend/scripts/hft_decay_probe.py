#!/usr/bin/env python
"""CryptoHFTData ile GERÇEK emir defteri üzerinden tükeniş ölçümü.

NEDEN: 1m mumlarda ölçtüğümüz tükeniş sinyalleri (hacim, taker oranı) yalnız
bar kapanışında görülüyor; asıl sürücüler **emir defteri dengesi**, **CVD** ve
**büyük işlem (whale) akışı**. Bunlar tick verisinde mevcut:
  trades/*.parquet    : her işlem + `is_buyer_maker` (agresör tarafı) → CVD/whale
  orderbook/*.parquet : snapshot + tüm artımlı güncellemeler → dakikalık derinlik

Bu script tek tek gerçek işlemleri alır, giriş saatinden sonraki dakikalarda
sürücüleri **dakika dakika** hesaplar ve tepeden kaç dakika önce bozulduklarını
ölçer. Hiçbir işlem yapmaz; yalnız ölçüm.

KULLANIM: python scripts/hft_decay_probe.py --limit 20
"""

from __future__ import annotations

import argparse
import io
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

BASE = "https://api.cryptohftdata.com/v1"
CACHE = Path(os.getenv("HFT_CACHE", ".tmp/hftcache"))


def api_key() -> str:
    key = os.getenv("CRYPTOHFTDATA_API_KEY", "")
    if key:
        return key
    env = Path(__file__).resolve().parents[1] / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("CRYPTOHFTDATA_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("CRYPTOHFTDATA_API_KEY yok")


KEY = None


def _parquet_ok(path: Path) -> bool:
    """Geçerli parquet mi? (PAR1 sihirli baytı + makul boyut)."""
    try:
        if path.stat().st_size < 1024:
            return False
        with path.open("rb") as fh:
            return fh.read(4) == b"PAR1"
    except OSError:
        return False


def fetch(date: str, hour: int, symbol: str, kind: str) -> Path | None:
    """Saatlik parquet dosyasını diske önbellekleyerek indirir.

    2026-11-30 (üretim): sağlayıcı bazen 0 bayt / hata gövdesi döndürüyor
    ("404: Not Found", "Parquet magic bytes not found"). Bu yüzden indirme
    **doğrulanır** (PAR1 sihirli baytı) ve atomik yazılır (geçici dosya + rename);
    bozuk dosya önbellekte kalmaz. 404 kalıcıdır (o saatte veri yok).
    """
    path = CACHE / f"{date}_{hour:02d}_{symbol}_{kind}.parquet"
    if path.exists():
        if _parquet_ok(path):
            return path
        try:
            path.unlink()
        except OSError:
            return None
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    rel = f"binance_spot/{date}/{hour:02d}/{symbol}_{kind}.parquet"
    url = f"{BASE}/download?api_key={KEY}&file={urllib.parse.quote(rel)}"
    for attempt in range(2):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                data = r.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if attempt == 1:
                return None
            time.sleep(1.0)
            continue
        except Exception:
            if attempt == 1:
                return None
            time.sleep(1.0)
            continue
        if len(data) < 1024 or data[:4] != b"PAR1":
            if attempt == 1:
                return None
            time.sleep(1.0)
            continue
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            return None
        return path
    return None


def minute_trades(path: Path) -> pd.DataFrame:
    """İşlemleri dakikaya indirger: alıcı/satıcı hacmi, CVD, büyük işlem payı."""
    df = pq.read_table(path, columns=["price", "quantity", "trade_time", "is_buyer_maker"]).to_pandas()
    df["notional"] = df["price"].astype(float) * df["quantity"].astype(float)
    df["min"] = df["trade_time"] // 60_000  # epoch DAKİKA (orderbook ile aynı ölçek)
    big = df["notional"].quantile(0.99) if len(df) > 100 else float("inf")
    df["is_big"] = df["notional"] >= big
    buy = df[df["is_buyer_maker"] == False]  # noqa: E712 — aggressor alıcı
    sell = df[df["is_buyer_maker"] == True]  # noqa: E712
    g = df.groupby("min")
    out = pd.DataFrame({
        "qv": g["notional"].sum(),
        "n": g["notional"].size(),
        "buy_qv": buy.groupby("min")["notional"].sum(),
        "sell_qv": sell.groupby("min")["notional"].sum(),
        "big_buy": df[df["is_big"] & ~df["is_buyer_maker"]].groupby("min")["notional"].sum(),
        "big_sell": df[df["is_big"] & df["is_buyer_maker"]].groupby("min")["notional"].sum(),
        "last_price": g["price"].last().astype(float),
        "high": g["price"].max().astype(float),
        "low": g["price"].min().astype(float),
    }).fillna(0.0)
    out["cvd"] = out["buy_qv"] - out["sell_qv"]
    out["buy_ratio"] = out["buy_qv"] / out["qv"].replace(0, pd.NA)
    out["big_net"] = out["big_buy"] - out["big_sell"]
    return out


def minute_depth(path: Path, levels: int = 5) -> pd.DataFrame:
    """Order book snapshot + deltaları uygulayıp dakika sonu derinlik dengesizliği."""
    df = pq.read_table(path, columns=["event_time", "event_type", "side", "price", "quantity"]).to_pandas()
    df["price"] = df["price"].astype(float)
    df["quantity"] = df["quantity"].astype(float)
    bids: dict[float, float] = {}
    asks: dict[float, float] = {}
    rows = []
    cur_min = None
    snap_ts = None
    for et, typ, side, px, qty in zip(df["event_time"].values, df["event_type"].values,
                                      df["side"].values, df["price"].values, df["quantity"].values):
        m = int(et) // 60_000
        if cur_min is None:
            cur_min = m
        if m != cur_min:
            rows.append(_depth_row(cur_min, bids, asks, levels, snap_ts))
            cur_min = m
        if typ == "snapshot":
            if side == "bid":
                bids[px] = qty
            else:
                asks[px] = qty
            snap_ts = et
        else:
            book = bids if side == "bid" else asks
            if qty == 0:
                book.pop(px, None)
            else:
                book[px] = qty
    if cur_min is not None:
        rows.append(_depth_row(cur_min, bids, asks, levels, snap_ts))
    out = pd.DataFrame(rows).set_index("min")
    return out


def _depth_row(minute, bids, asks, levels, snap_ts) -> dict:
    b = sorted(bids.items(), reverse=True)[:levels]
    a = sorted(asks.items())[:levels]
    bq = sum(q for _, q in b)
    aq = sum(q for _, q in a)
    bnot = sum(p * q for p, q in b)
    anot = sum(p * q for p, q in a)
    imb = (bnot - anot) / (bnot + anot) if (bnot + anot) > 0 else None
    return {"min": minute, "bid_qty": bq, "ask_qty": aq,
            "depth_imbalance": imb, "depth_try": bnot + anot, "snapshot_ts": snap_ts}


def features(symbol: str, start_ts: float, hours: int = 4) -> pd.DataFrame | None:
    """Giriş saatinden itibaren saatlik dosyaları birleştirip dakikalık tablo üretir."""
    frames = []
    t0 = datetime.fromtimestamp(start_ts, timezone.utc)
    for h in range(hours + 1):
        ts = start_ts + h * 3600
        d = datetime.fromtimestamp(ts, timezone.utc)
        date = d.strftime("%Y-%m-%d")
        hour = d.hour
        tp = fetch(date, hour, symbol, "trades")
        if tp is None:
            continue
        try:
            mt = minute_trades(tp)
        except Exception:
            continue
        op = fetch(date, hour, symbol, "orderbook")
        try:
            md = minute_depth(op) if op else None
        except Exception:
            md = None
        if md is not None and not md.empty:
            mt = mt.join(md[["depth_imbalance", "depth_try"]], how="outer")
        frames.append(mt)
    if not frames:
        return None
    df = pd.concat(frames).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    df.attrs["start_min"] = int(t0.timestamp()) // 60
    return df


def signal_score(row, prev) -> tuple[int, dict]:
    """Dakikalık sürücü bozulması: kaç sürücü satıcı lehine döndü."""
    score = 0
    d = {}
    if row.get("depth_imbalance") is not None and not pd.isna(row.get("depth_imbalance")):
        d["kitap"] = float(row["depth_imbalance"])
        score += d["kitap"] < -0.15
    d["cvd"] = float(row.get("cvd") or 0)
    score += d["cvd"] < 0
    br = row.get("buy_ratio")
    if br is not None and not pd.isna(br):
        d["alici_orani"] = float(br)
        score += d["alici_orani"] < 0.45
    d["buyuk_net"] = float(row.get("big_net") or 0)
    score += d["buyuk_net"] < 0
    return int(score), d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--symbol-mode", default="try-first", choices=["try-first", "usdt", "try"])
    ap.add_argument("--out", default="reports")
    args = ap.parse_args()
    global KEY
    KEY = api_key()

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from exit_exhaustion_backtest import connect  # noqa: E402

    conn = connect()
    rows = conn.execute(
        """select symbol, entry_time, entry_price, peak_price, max_favorable_pct
           from auto_paper_trades
           where status='closed' and entry_time > %s and max_favorable_pct >= 3
           order by random() limit %s""",
        (time.time() - 90 * 86400, args.limit * 3)).fetchall()
    conn.close()

    results = []
    used = 0
    for sym, et, ep, peak, mfe in rows:
        if used >= args.limit:
            break
        cand = []
        if args.symbol_mode == "try-first":
            cand = [sym] if sym.endswith("TRY") else [sym, sym[:-4] + "TRY"]
        elif args.symbol_mode == "usdt":
            cand = [sym.replace("TRY", "USDT")] if sym.endswith("TRY") else [sym]
        else:
            cand = [sym]
        df = None
        used_sym = None
        for c in cand:
            df = features(c, float(et), hours=2)
            if df is not None and len(df) > 30:
                used_sym = c
                break
            df = None
        if df is None:
            continue
        used += 1
        start_min = df.attrs["start_min"]
        window = df[df.index >= start_min].head(180)
        if len(window) < 40:
            continue
        pk = int(window["high"].values.argmax())
        peak_price = float(window["high"].values[pk])
        # tepe sonrası 15 dakikadaki düşüş
        post = window.iloc[pk + 1:pk + 16]
        drop = (peak_price - float(post["low"].min())) / peak_price * 100 if len(post) else None
        # tepe öncesi sürücüler: son 5 dakika vs önceki 10 dakika
        pre = window.iloc[max(0, pk - 5):pk]
        base = window.iloc[max(0, pk - 15):max(0, pk - 5)]
        rec = {"symbol": used_sym, "peak_min": pk, "peak_mfe": float(mfe or 0),
               "post_drop": drop,
               "cvd_pre": float(pre["cvd"].sum()), "cvd_base": float(base["cvd"].sum()),
               "br_pre": float(pre["buy_ratio"].mean()) if pre["buy_ratio"].notna().any() else None,
               "br_base": float(base["buy_ratio"].mean()) if base["buy_ratio"].notna().any() else None,
               "big_pre": float(pre["big_net"].sum()), "big_base": float(base["big_net"].sum()),
               "imb_pre": float(pre["depth_imbalance"].mean()) if pre["depth_imbalance"].notna().any() else None,
               "imb_base": float(base["depth_imbalance"].mean()) if base["depth_imbalance"].notna().any() else None}
        # canlı bayrak: tepeye kadar ilk skor>=3 anı
        first = None
        for k in range(15, pk + 1):
            row = window.iloc[k]
            sc, _ = signal_score(row, window.iloc[k - 1])
            if sc >= 3:
                first = k
                break
        rec["lead_min"] = (pk - first) if first is not None else None
        results.append(rec)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(results)
    if df.empty:
        print("veri yok")
        return
    df.to_csv(out / "hft_decay_probe.csv", index=False)
    leads = [x for x in df["lead_min"].dropna().tolist()]
    md = ["# CryptoHFTData ile gerçek emir defteri tükeniş ölçümü", "",
          f"- İşlem: **{len(df)}** (MFE ≥ %3 olanlar, rastgele) · tick veri: işlemler + L2 emir defteri",
          f"- Sembol modu: {args.symbol_mode}", "",
          "## Tepe öncesi 5 dakika vs önceki 10 dakika", "",
          "| Sürücü | Tepe öncesi | Önceki taban | Fark | Bozulma oranı |",
          "|---|---:|---:|---:|---:|"]
    for label, a, b, better in (
            ("CVD (net alıcı notional)", "cvd_pre", "cvd_base", "low"),
            ("Alıcı oranı", "br_pre", "br_base", "low"),
            ("Büyük işlem net akışı", "big_pre", "big_base", "low"),
            ("Emir defteri dengesi", "imb_pre", "imb_base", "low")):
        if df[a].notna().any() and df[b].notna().any():
            pre_m, base_m = df[a].mean(), df[b].mean()
            if better == "low":
                share = (df[a] < df[b]).mean() * 100
            md.append(f"| {label} | {pre_m:,.0f} | {base_m:,.0f} | {pre_m - base_m:+,.0f} | %{share:.0f} |")
    md += ["", "## Tepe sonrası düşüş", ""]
    if df["post_drop"].notna().any():
        md.append(f"- Medyan: **{df['post_drop'].median():.2f}** puan · ortalama {df['post_drop'].mean():.2f}")
    md += ["", "## Tükeniş bayrağı (skor ≥3) tepeye kaç dakika önce?", ""]
    if leads:
        md += [f"- Sinyal veren: **{len(leads)}/{len(df)}** · medyan **{statistics.median(leads):.0f} dk**",
               f"- Erken (≥5 dk) yakalayan: **%{(sum(1 for x in leads if x >= 5) / len(leads) * 100):.0f}**"]
    else:
        md.append("- Sinyal yok")
    (out / "hft_decay_probe.md").write_text("\n".join(md), encoding="utf-8")
    print((out / "hft_decay_probe.md").resolve())
    print(f"islem={len(df)}")


if __name__ == "__main__":
    main()
