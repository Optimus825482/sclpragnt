"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useState } from "react";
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
  auto_paper?: {
    enabled: boolean;
    stages: string[];
    cooldown_min: number;
    target_pct: number;
    attempted: number;
    opened: number;
    blocked: Record<string, number>;
  };
  background_active?: boolean;
  scan_interval_sec?: number;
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

function explainCandidate(item: IgnitionItem): { text: string; cls: string } {
  const bsr = item.bsr_now.toFixed(2);
  const tbr = item.global_tbr_pct != null ? `%${item.global_tbr_pct.toFixed(0)}` : "—";
  const vol = item.vol_ratio_5m != null ? `${item.vol_ratio_5m.toFixed(2)}×` : "—";
  const wickPct = Math.round(item.upper_wick_ratio * 100);

  if (item.upper_wick_ratio >= 0.55) {
    return {
      text: `Alıcı baskısı var ama mum tepesinden sert satış geliyor (üst fitil %${wickPct}) — acele etme, satışın durmasını bekle.`,
      cls: "text-amber-300",
    };
  }
  if (item.stage === "IGNITION") {
    if (item.change_24h_pct <= -5) {
      return {
        text: `Düşüş sonrası sert tepki ateşlemesi (24s ${item.change_24h_pct.toFixed(1)}%): Vadeli alıcı (${bsr}×) ve hacim (${vol}) çok güçlü ama ana yön eksi — yakın direnç ve kısa stopla grafiğe bak.`,
        cls: "text-orange-300",
      };
    }
    return {
      text: `Temiz ateşleme: Vadeli alıcı 2 mumdur güçlü (${bsr}×), Global alım ${tbr} ve hacim ${vol} — grafiği açıp giriş seviyesi kontrol edilebilir.`,
      cls: "text-neon-green",
    };
  }
  if (item.stage === "BUILDING") {
    return {
      text: `Kıvılcım aşaması: Vadeli alıcı (${bsr}×) ve hacim (${vol}) hızlanıyor — bir sonraki 5dk mumda devam ederse ateşlemeye geçer.`,
      cls: "text-amber-200",
    };
  }
  if (item.vol_ratio_5m == null || item.vol_ratio_5m < 1.2) {
    return {
      text: `Erken izleme: Alıcılar uyanıyor (Global ${tbr}) ama 5dk hacim henüz zayıf (${vol}) — hacim artışı gelmeden erken.`,
      cls: "text-sky-200/80",
    };
  }
  if (!item.above_ema20) {
    return {
      text: `İzleme listesinde: Alıcı hareketi başladı (Vadeli ${bsr}×) ama fiyat henüz 5dk ortalamanın altında — teyit bekleniyor.`,
      cls: "text-bunker-muted",
    };
  }
  return {
    text: `İzleme listesinde: Vadeli alıcı hafif üstün (${bsr}×), henüz tam sıçrama teyidi yok — takipte kalsın.`,
    cls: "text-bunker-muted",
  };
}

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
    const timer = window.setInterval(() => void load(false), compact ? 30_000 : 15_000);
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
                {data?.auto_trade ? "OTONOM PAPER" : "SADECE UYARI"}
              </span>
            </h2>
            <p className="mt-1 text-xs text-bunker-muted">
              5dk vadeli piyasada agresif alıcı baskısı + Global spot alım patlaması yakalanan semboller.{" "}
              {data?.auto_trade
                ? "KIVILCIM ve ATEŞLEME geçişleri sanal portföyde otonom paper işlem açar."
                : "Otonom paper kapalı (yalnız uyarı)."}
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
            const note = explainCandidate(item);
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
                  Vadeli Alıcı: <b>{item.bsr_prev.toFixed(2)} → {item.bsr_now.toFixed(2)}×</b>
                </span>
                <span className="text-neon-green tabular-nums">
                  Global Alım: <b>%{item.global_tbr_pct != null ? item.global_tbr_pct.toFixed(0) : "—"}</b>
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
                <p className={`w-full pt-0.5 text-[11px] leading-relaxed whitespace-normal break-words ${note.cls}`}>
                  ↳ {note.text}
                </p>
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
              <span>🔥</span> VADELİ ATEŞLEME (5DK VADELİ &amp; GLOBAL ALIM RADARI)
              <span className="rounded-md border border-orange-400/50 bg-orange-500/15 px-2 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wider text-orange-300">
                {data?.auto_trade ? "OTONOM PAPER" : "İZLEME RADARI"}
              </span>
            </h2>
            <p className="text-xs text-bunker-muted mt-1">
              Vadeli piyasada alıcılar satıcıların 1.6 katını geçtiğinde (2 mum üst üste), Global spot alımı %60 üstüne çıktığında ve 5dk hacim 2 katına fırladığında sıçrama başlangıçlarını yakalar.{" "}
              {data?.auto_trade
                ? `KIVILCIM/ATEŞLEME geçişleri sanal portföyde otonom paper işlem açar (tüm risk kuralları geçerli; açılan ${data?.auto_paper?.opened ?? 0} / denenen ${data?.auto_paper?.attempted ?? 0}).`
                : "Otonom paper kapalı (yalnız uyarı)."}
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
          <span className="flex items-center gap-2">
            <span className="relative flex h-2 w-2">
              <span
                className={`absolute inline-flex h-full w-full rounded-full motion-safe:animate-ping ${
                  data?.background_active ? "bg-neon-green/60" : "bg-orange-400/60"
                }`}
              />
              <span
                className={`relative inline-flex h-2 w-2 rounded-full ${
                  data?.background_active ? "bg-neon-green" : "bg-orange-400"
                }`}
              />
            </span>
            Son tarama: {data?.scanned_at ? fmtDateTime(data.scanned_at * 1000) : "—"}
          </span>
          <span>
            Arka plan taraması · {data?.scan_interval_sec ?? 45}sn · ekran 15sn otomatik tazelenir
          </span>
        </div>

        <details className="rounded-xl border border-bunker-800 bg-bunker-900/40 px-3 py-2 text-[11px] font-mono text-bunker-muted">
          <summary className="cursor-pointer font-bold text-bunker-100">Sütunlar ne demek?</summary>
          <ul className="mt-2 space-y-1 leading-relaxed">
            <li><span className="text-orange-300 font-bold">Vadeli Alıcı Gücü:</span> Vadeli piyasada alıcıların satıcılara oranı (eski adıyla BSR). 1.00× dengeli, 1.60× üstü çok güçlü alıcı baskısıdır.</li>
            <li><span className="text-neon-green font-bold">Global Alım %:</span> Binance Global spot işlemlerinde alıcıların payı. %60 ve üzeri güçlü gerçek alım desteğidir.</li>
            <li><span className="text-white font-bold">5dk Hacim Artışı:</span> Son 5dk hacmin ortalamaya oranı (2.0× ve üzeri ciddi para girişi).</li>
            <li><span className="text-white font-bold">15dk / 24s Değişim:</span> Son 15 dakikalık taze hareket ve 24 saatlik ana yön.</li>
            <li><span className="text-amber-300 font-bold">Üst Satış (Fitil):</span> Mumun tepesinden gelen satış reddi. %0–%25 temiz, %55+ yukarıdan satış geliyor.</li>
          </ul>
        </details>

        {loading && !data ? (
          <div className="rounded-xl border border-bunker-800 bg-bunker-900/30 px-4 py-8 text-center font-mono text-xs text-bunker-muted">
            Vadeli alıcı gücü &amp; Global alım taranıyor…
          </div>
        ) : allRows.length === 0 ? (
          <div className="rounded-xl border border-bunker-800 bg-bunker-900/30 px-4 py-8 text-center font-mono text-xs text-bunker-muted">
            Şu anda eşik üstünde vadeli ateşleme yok (Vadeli Alıcı ≥ 1.35× ve Global Alım ≥ %53 bekleniyor).
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left font-mono text-xs">
              <thead>
                <tr className="border-b border-bunker-800 text-[11px] text-bunker-muted">
                  <th className="py-2 pr-3">AŞAMA</th>
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3 text-right">FİYAT (TRY)</th>
                  <th className="py-2 pr-3 text-right">VADELİ ALICI GÜCÜ</th>
                  <th className="py-2 pr-3 text-right">GLOBAL ALIM %</th>
                  <th className="py-2 pr-3 text-right">5DK HACİM ARTIŞI</th>
                  <th className="py-2 pr-3 text-right">15DK / 24S DEĞİŞİM</th>
                  <th className="py-2 pr-3 text-right">ÜST SATIŞ (FİTİL)</th>
                  <th className="py-2 text-right">GRAFİK</th>
                </tr>
              </thead>
              <tbody>
                {allRows.map((item) => {
                  const badge = STAGE_BADGE[item.stage];
                  const note = explainCandidate(item);
                  return (
                    <Fragment key={item.symbol}>
                      <tr className="hover:bg-bunker-900/40 transition-colors">
                        <td className="pt-2.5 pb-1 pr-3 whitespace-nowrap">
                          <span className={`inline-block rounded-md border px-2 py-0.5 text-[10px] font-bold ${badge.cls}`}>
                            {badge.label}
                          </span>
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 whitespace-nowrap">
                          <SymbolLink symbol={item.symbol} className="font-bold text-white" />
                          <span className="ml-1.5 text-[10px] text-bunker-muted">{item.usdt_symbol}</span>
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 text-right text-white tabular-nums">
                          ₺{formatPrice(item.price_try)}
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 text-right tabular-nums">
                          <span className="text-bunker-muted">{item.bsr_prev.toFixed(2)} → </span>
                          <span className={item.bsr_now >= 1.6 ? "font-bold text-orange-300" : "font-bold text-amber-300"}>
                            {item.bsr_now.toFixed(2)}×
                          </span>
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 text-right tabular-nums">
                          <span className={(item.global_tbr_pct ?? 0) >= 60 ? "font-bold text-neon-green" : "text-white"}>
                            %{item.global_tbr_pct != null ? item.global_tbr_pct.toFixed(0) : "—"}
                          </span>
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 text-right text-white tabular-nums">
                          {item.vol_ratio_5m != null ? `${item.vol_ratio_5m.toFixed(2)}×` : "—"}
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 text-right tabular-nums whitespace-nowrap">
                          <span className={(item.ret_15m_pct ?? 0) >= 0 ? "text-neon-green" : "text-neon-red"}>
                            {item.ret_15m_pct != null ? `${item.ret_15m_pct >= 0 ? "+" : ""}${item.ret_15m_pct.toFixed(2)}%` : "—"}
                          </span>
                          <span className="text-bunker-muted"> / </span>
                          <span className={item.change_24h_pct >= 0 ? "text-neon-green" : "text-neon-red"}>
                            {item.change_24h_pct >= 0 ? "+" : ""}{item.change_24h_pct.toFixed(1)}%
                          </span>
                        </td>
                        <td className="pt-2.5 pb-1 pr-3 text-right tabular-nums">
                          <span className={item.upper_wick_ratio >= 0.55 ? "text-amber-300" : "text-bunker-muted"}>
                            %{(item.upper_wick_ratio * 100).toFixed(0)}
                          </span>
                        </td>
                        <td className="pt-2.5 pb-1 text-right whitespace-nowrap">
                          <Link
                            href={`/charts?symbol=${encodeURIComponent(item.symbol)}`}
                            className="ui-button ui-button-secondary inline-flex min-h-[30px] items-center px-2.5 py-1 text-[11px]"
                          >
                            GRAFİK
                          </Link>
                        </td>
                      </tr>
                      <tr className="border-b border-bunker-800/80">
                        <td colSpan={9} className={`pb-2.5 pt-0 text-[11px] leading-relaxed whitespace-normal break-words ${note.cls}`}>
                          ↳ {note.text}
                        </td>
                      </tr>
                    </Fragment>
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
