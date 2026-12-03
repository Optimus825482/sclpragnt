"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import SymbolLink from "../components/SymbolLink";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatPrice } from "../lib/format";

type IgnitionStage = "IGNITION" | "BUILDING" | "WATCH";

type IgnitionItem = {
  symbol: string;
  usdt_symbol: string;
  stage: IgnitionStage;
  price_try: number;
  change_24h_pct: number;
  volume_24h_try: number;
  bsr_now: number;
  bsr_prev: number;
  global_tbr_pct: number | null;
  vol_ratio_5m: number | null;
  ret_5m_pct: number | null;
  ret_15m_pct: number | null;
  above_ema20: boolean;
  upper_wick_ratio: number;
  bar_ts: number;
};

type IgnitionSnapshot = {
  enabled: boolean;
  paper_only: boolean;
  auto_trade: boolean;
  scanned_at: number | null;
  scanned_count: number;
  futures_universe_count: number;
  ignitions: IgnitionItem[];
  building: IgnitionItem[];
  watch: IgnitionItem[];
  summary: {
    ignition_count: number;
    building_count: number;
    watch_count: number;
  };
  note?: string;
};

const STAGE_BADGE: Record<IgnitionStage, { label: string; cls: string }> = {
  IGNITION: {
    label: "🔥 ATEŞLEME",
    cls: "border-orange-400/60 bg-orange-500/15 text-orange-300",
  },
  BUILDING: {
    label: "⚡ KIVILCIM",
    cls: "border-amber-400/50 bg-amber-400/15 text-amber-300",
  },
  WATCH: {
    label: "👀 İZLEME",
    cls: "border-sky-400/40 bg-sky-400/10 text-sky-300",
  },
};

export default function FuturesIgnitionTab({
  compact = false,
  onOpenTab,
}: {
  compact?: boolean;
  onOpenTab?: () => void;
}) {
  const [data, setData] = useState<IgnitionSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (force = false) => {
    setError(null);
    if (force) setRefreshing(true);
    try {
      const qs = force ? "?force=true" : "";
      const res = await apiRequest(`${API_BASE}/api/monitoring/futures-ignition${qs}`, {
        cache: "no-store",
        timeoutMs: 25_000,
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Vadeli Ateşleme verisi alınamadı");
      setData(body as IgnitionSnapshot);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Vadeli Ateşleme verisi alınamadı");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void load(false);
    const timer = window.setInterval(() => void load(false), compact ? 45_000 : 30_000);
    return () => window.clearInterval(timer);
  }, [load, compact]);

  const ignitions = data?.ignitions ?? [];
  const building = data?.building ?? [];
  const watch = data?.watch ?? [];
  const hotRows = [...ignitions, ...building];

  if (compact) {
    if (loading || error || hotRows.length === 0) return null;
    return (
      <section
        aria-labelledby="futures-ignition-compact-title"
        className="card p-5 rounded-2xl border border-orange-400/40 bg-bunker-950/60 shadow-xl space-y-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-bunker-800/80 pb-3">
          <div>
            <h2
              id="futures-ignition-compact-title"
              className="font-mono text-lg font-black text-orange-300 flex flex-wrap items-center gap-2"
            >
              <span>🔥</span> VADELİ ATEŞLEME — ERKEN SIÇRAMA RADARI
              <span className="rounded-md border border-orange-400/50 bg-orange-500/15 px-2 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wider text-orange-300">
                SADECE UYARI
              </span>
            </h2>
            <p className="mt-1 text-xs text-bunker-muted">
              5dk Binance Futures agresif alıcı oranı (BSR) + Global Spot TBR patlaması yakalanan semboller. Otonom alım açmaz.
            </p>
          </div>
          {onOpenTab ? (
            <button
              type="button"
              onClick={onOpenTab}
              className="px-3 py-1.5 rounded-lg border border-orange-400/40 text-orange-200 hover:bg-orange-400/10 font-mono text-xs transition-colors active:scale-[0.97]"
            >
              Detay Sekmesi →
            </button>
          ) : null}
        </div>

        <ul className="space-y-1.5">
          {hotRows.slice(0, 6).map((item) => {
            const badge = STAGE_BADGE[item.stage];
            return (
              <li
                key={item.symbol}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-bunker-800 bg-bunker-900/40 px-3 py-2 font-mono text-xs"
              >
                <span className={`shrink-0 rounded-md border px-2 py-0.5 text-[10px] font-bold ${badge.cls}`}>
                  {badge.label}
                </span>
                <SymbolLink symbol={item.symbol} className="font-mono text-sm font-black text-white" />
                <span className="text-orange-300 tabular-nums">
                  BSR: <b>{item.bsr_prev.toFixed(2)} → {item.bsr_now.toFixed(2)}</b>
                </span>
                <span className="text-neon-green tabular-nums">
                  GL TBR: <b>%{item.global_tbr_pct != null ? item.global_tbr_pct.toFixed(0) : "—"}</b>
                </span>
                <span className="text-bunker-muted tabular-nums">
                  {item.vol_ratio_5m != null ? `${item.vol_ratio_5m.toFixed(1)}× hacim` : "—"}
                </span>
                <span className={`tabular-nums ${(item.ret_15m_pct ?? 0) >= 0 ? "text-neon-green" : "text-neon-red"}`}>
                  15dk: {item.ret_15m_pct != null ? `${item.ret_15m_pct >= 0 ? "+" : ""}${item.ret_15m_pct.toFixed(2)}%` : "—"}
                </span>
                <span className="ml-auto text-white tabular-nums">₺{formatPrice(item.price_try)}</span>
                <Link
                  href={`/charts?symbol=${encodeURIComponent(item.symbol)}`}
                  className="ui-button ui-button-secondary shrink-0 min-h-[32px] py-1 px-2.5 text-[11px]"
                >
                  GRAFİKTE AÇ
                </Link>
              </li>
            );
          })}
        </ul>
      </section>
    );
  }

  const allRows = [...ignitions, ...building, ...watch];

  return (
    <section className="space-y-4">
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 shadow-xl space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-bunker-800/80 pb-3">
          <div>
            <h2 className="font-mono text-lg font-black text-orange-300 flex flex-wrap items-center gap-2">
              <span>🔥</span> VADELİ ATEŞLEME (5DK FUTURES BSR + GLOBAL TBR)
              <span className="rounded-md border border-orange-400/50 bg-orange-500/15 px-2 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wider text-orange-300">
                İZLEME RADARI
              </span>
            </h2>
            <p className="text-xs text-bunker-muted mt-1">
              Binance Futures 5dk taker BSR ≥ 1.60 (2 bar) + Global Spot TBR ≥ %60 + 5dk Hacim ≥ 2× + 15dk +%0.5..+%4.5 + EMA20 üstü büyük sıçrama başlangıçlarını yakalar. Otonom alım açmaz.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void load(true)}
              disabled={refreshing}
              className="px-3 py-1.5 rounded-lg border border-bunker-700 text-white hover:border-bunker-500 font-mono text-xs active:scale-[0.97] transition-transform disabled:opacity-50"
            >
              {refreshing ? "TARANIYOR…" : "YENİLE"}
            </button>
          </div>
        </div>

        {error ? (
          <div className="rounded-xl border border-neon-red/40 bg-neon-red/10 px-4 py-3 text-xs font-mono text-neon-red">
            {error}
          </div>
        ) : null}

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="rounded-xl border border-orange-400/30 bg-orange-500/10 p-3">
            <div className="text-[11px] font-mono text-orange-300">🔥 ATEŞLEME</div>
            <div className="mt-1 font-mono text-xl font-black text-white tabular-nums">
              {data?.summary.ignition_count ?? 0}
            </div>
          </div>
          <div className="rounded-xl border border-amber-400/30 bg-amber-400/10 p-3">
            <div className="text-[11px] font-mono text-amber-300">⚡ KIVILCIM</div>
            <div className="mt-1 font-mono text-xl font-black text-white tabular-nums">
              {data?.summary.building_count ?? 0}
            </div>
          </div>
          <div className="rounded-xl border border-sky-400/30 bg-sky-400/10 p-3">
            <div className="text-[11px] font-mono text-sky-300">👀 İZLEME</div>
            <div className="mt-1 font-mono text-xl font-black text-white tabular-nums">
              {data?.summary.watch_count ?? 0}
            </div>
          </div>
          <div className="rounded-xl border border-bunker-800 bg-bunker-900/50 p-3">
            <div className="text-[11px] font-mono text-bunker-muted">TARANAN HAVUZ</div>
            <div className="mt-1 font-mono text-xl font-black text-white tabular-nums">
              {data?.scanned_count ?? 0}
              <span className="ml-1 text-[11px] font-normal text-bunker-muted">
                / {data?.futures_universe_count ?? 0} vadeli
              </span>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-bunker-muted">
          <span>
            Son tarama: {data?.scanned_at ? fmtDateTime(data.scanned_at * 1000) : "—"}
          </span>
          <span>60sn önbellek · 30sn otomatik yenileme</span>
        </div>

        {loading && !data ? (
          <div className="rounded-xl border border-bunker-800 bg-bunker-900/30 px-4 py-8 text-center font-mono text-xs text-bunker-muted">
            Vadeli BSR & Global TBR taranıyor…
          </div>
        ) : allRows.length === 0 ? (
          <div className="rounded-xl border border-bunker-800 bg-bunker-900/30 px-4 py-8 text-center font-mono text-xs text-bunker-muted">
            Şu anda eşik üstünde 5dk Futures BSR ateşlemesi yok (BSR ≥ 1.35 ve GL TBR ≥ %53 bekleniyor).
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left font-mono text-xs">
              <thead>
                <tr className="border-b border-bunker-800 text-[11px] text-bunker-muted">
                  <th className="py-2 pr-3">AŞAMA</th>
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3 text-right">FİYAT (TRY)</th>
                  <th className="py-2 pr-3 text-right">BSR (Önce → Şimdi)</th>
                  <th className="py-2 pr-3 text-right">GL TBR</th>
                  <th className="py-2 pr-3 text-right">5DK HACİM</th>
                  <th className="py-2 pr-3 text-right">15DK / 24S</th>
                  <th className="py-2 pr-3 text-right">FİTİL</th>
                  <th className="py-2 text-right">GRAFİK</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-800/70">
                {allRows.map((item) => {
                  const badge = STAGE_BADGE[item.stage];
                  return (
                    <tr key={item.symbol} className="hover:bg-bunker-900/40 transition-colors">
                      <td className="py-2.5 pr-3 whitespace-nowrap">
                        <span className={`inline-block rounded-md border px-2 py-0.5 text-[10px] font-bold ${badge.cls}`}>
                          {badge.label}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 whitespace-nowrap">
                        <SymbolLink symbol={item.symbol} className="font-bold text-white" />
                        <span className="ml-1.5 text-[10px] text-bunker-muted">{item.usdt_symbol}</span>
                      </td>
                      <td className="py-2.5 pr-3 text-right text-white tabular-nums">
                        ₺{formatPrice(item.price_try)}
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums">
                        <span className="text-bunker-muted">{item.bsr_prev.toFixed(2)} → </span>
                        <span className={item.bsr_now >= 1.6 ? "font-bold text-orange-300" : "font-bold text-amber-300"}>
                          {item.bsr_now.toFixed(2)}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums">
                        <span className={(item.global_tbr_pct ?? 0) >= 60 ? "font-bold text-neon-green" : "text-white"}>
                          %{item.global_tbr_pct != null ? item.global_tbr_pct.toFixed(0) : "—"}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-right text-white tabular-nums">
                        {item.vol_ratio_5m != null ? `${item.vol_ratio_5m.toFixed(2)}×` : "—"}
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums whitespace-nowrap">
                        <span className={(item.ret_15m_pct ?? 0) >= 0 ? "text-neon-green" : "text-neon-red"}>
                          {item.ret_15m_pct != null ? `${item.ret_15m_pct >= 0 ? "+" : ""}${item.ret_15m_pct.toFixed(2)}%` : "—"}
                        </span>
                        <span className="text-bunker-muted"> / </span>
                        <span className={item.change_24h_pct >= 0 ? "text-neon-green" : "text-neon-red"}>
                          {item.change_24h_pct >= 0 ? "+" : ""}{item.change_24h_pct.toFixed(1)}%
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums">
                        <span className={item.upper_wick_ratio >= 0.55 ? "text-amber-300" : "text-bunker-muted"}>
                          {item.upper_wick_ratio.toFixed(2)}
                        </span>
                      </td>
                      <td className="py-2.5 text-right whitespace-nowrap">
                        <Link
                          href={`/charts?symbol=${encodeURIComponent(item.symbol)}`}
                          className="ui-button ui-button-secondary inline-flex min-h-[30px] items-center px-2.5 py-1 text-[11px]"
                        >
                          GRAFİK
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
