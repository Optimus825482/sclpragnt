"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import SymbolLink from "../components/SymbolLink";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatPrice } from "../lib/format";

type MonitorItem = {
  symbol: string;
  stage: "SIGNAL" | "WATCH" | "SQUEEZE";
  signal_bar_ts: number;
  price: number;
  sma7: number;
  sma20: number;
  sma99: number;
  bb_upper: number;
  bb_lower: number;
  bb_width_pct: number;
  max_bb_width_pct: number;
  vwap: number;
  vwap_dist_pct: number;
  macd_line: number | null;
  macd_hist: number | null;
  stoch_k: number | null;
  stoch_d: number | null;
};

type OpenPosition = {
  symbol: string;
  signal_bar_ts: number;
  opened_at: number;
  entry_price: number;
  notional_try: number;
  initial_stop_price: number;
  tp_price: number;
  peak_price: number;
  peak_net_pct: number;
  trailing_stop_price: number;
  be_armed: number;
  mark_price: number;
  mark_net_pct: number;
};

type MonitorSnapshot = {
  enabled: boolean;
  scanned_at: number | null;
  scanned_count: number;
  open_positions: OpenPosition[];
  signals: MonitorItem[];
  watch: MonitorItem[];
  squeezes: MonitorItem[];
  summary: {
    open_count: number;
    max_open_positions: number;
    signal_count: number;
    watch_count: number;
    squeeze_count: number;
  };
};

export default function M5SqueezeMonitorTab() {
  const [data, setData] = useState<MonitorSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/reports/m5-squeeze-monitor`, { cache: "no-store" });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "M5 Squeeze tarama verisi alınamadı");
      setData(body as MonitorSnapshot);
    } catch (err) {
      setError(err instanceof Error ? err.message : "M5 Squeeze tarama verisi alınamadı");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => window.clearInterval(timer);
  }, [load]);

  const summary = data?.summary;
  const openPositions = data?.open_positions ?? [];
  const signalsAndWatch = [...(data?.signals ?? []), ...(data?.watch ?? [])];
  const squeezes = data?.squeezes ?? [];

  return (
    <section className="space-y-4">
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 shadow-xl space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-bunker-800/80 pb-3">
          <div>
            <h2 className="font-mono text-lg font-black text-purple-300 flex items-center gap-2">
              <span>🌀</span> M5 BOLLINGER SQUEEZE + STOCH RSI RESET
            </h2>
            <p className="text-xs text-bunker-muted mt-1">
              5 dakikalık yükseliş trendinde (SMA7 ≥ SMA20 &gt; SMA99, VWAP üstü) daralan ve Stoch RSI dibinden K &gt; D yukarı kesişimi veren sembollerde otonom paper işlem açar.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Link
              href="/reports"
              className="px-3 py-1.5 rounded-lg border border-purple-400/40 text-purple-200 hover:bg-purple-400/10 font-mono text-xs transition-colors"
            >
              Raporlar →
            </Link>
            <button
              type="button"
              onClick={() => void load()}
              className="px-3 py-1.5 rounded-lg border border-bunker-700 text-white hover:border-bunker-500 font-mono text-xs active:scale-[0.97] transition-transform"
            >
              YENİLE
            </button>
          </div>
        </div>

        {error && (
          <p role="alert" className="rounded-lg border border-neon-red/40 bg-neon-red/10 px-3 py-2 text-xs text-neon-red font-mono">
            {error}
          </p>
        )}

        <div className="grid grid-cols-2 md:grid-cols-5 gap-3 font-mono tabular-nums">
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">TARANAN SEMBOL</p>
            <p className="text-lg font-bold text-white mt-0.5">{data?.scanned_count ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">CANLI SİNYAL</p>
            <p className="text-lg font-bold text-neon-green mt-0.5">{summary?.signal_count ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">KESİŞİM BEKLEYEN</p>
            <p className="text-lg font-bold text-yellow-300 mt-0.5">{summary?.watch_count ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">AÇIK PAPER İŞLEM</p>
            <p className="text-lg font-bold text-purple-300 mt-0.5">
              {summary?.open_count ?? 0} / {summary?.max_open_positions ?? 5}
            </p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">SON TARAMA</p>
            <p className="text-xs font-semibold text-white mt-1.5">
              {data?.scanned_at ? fmtDateTime(data.scanned_at) : "Bekleniyor..."}
            </p>
          </div>
        </div>
      </div>

      {/* Açık Otonom Paper Pozisyonlar */}
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <h3 className="font-mono text-sm font-bold text-white">AÇIK OTONOM PAPER POZİSYONLAR</h3>
        {openPositions.length === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-3">Şu an açık M5 Squeeze paper pozisyonu yok.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">GİRİŞ</th>
                  <th className="py-2 pr-3">ANLIK</th>
                  <th className="py-2 pr-3">NET %</th>
                  <th className="py-2 pr-3">ZİRVE %</th>
                  <th className="py-2 pr-3">STOP / TRAIL</th>
                  <th className="py-2 pr-3">HEDEF (+%12)</th>
                  <th className="py-2">AÇILIŞ</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {openPositions.map((p) => {
                  const net = Number(p.mark_net_pct ?? 0);
                  return (
                    <tr key={`${p.symbol}-${p.signal_bar_ts}`}>
                      <td className="py-2 pr-3">
                        <SymbolLink symbol={p.symbol} timeframe="5m" className="font-bold text-neon-green hover:text-white" />
                      </td>
                      <td className="py-2 pr-3 text-white">{formatPrice(p.entry_price)}</td>
                      <td className="py-2 pr-3 text-white">{formatPrice(p.mark_price)}</td>
                      <td className={`py-2 pr-3 font-bold ${net >= 0 ? "text-neon-green" : "text-neon-red"}`}>
                        {net >= 0 ? "+" : ""}
                        {net.toFixed(2)}%
                      </td>
                      <td className="py-2 pr-3 text-sky-300">+{Number(p.peak_net_pct ?? 0).toFixed(2)}%</td>
                      <td className="py-2 pr-3 text-yellow-300">
                        {formatPrice(p.trailing_stop_price)}{" "}
                        {p.be_armed ? <span className="text-[10px] text-neon-green">[BE+TRAIL]</span> : ""}
                      </td>
                      <td className="py-2 pr-3 text-purple-300">{formatPrice(p.tp_price)}</td>
                      <td className="py-2 text-bunker-muted">{fmtDateTime(p.opened_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Canlı Sinyaller & Kesişim Bekleyenler */}
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <h3 className="font-mono text-sm font-bold text-white">CANLI SİNYALLER &amp; KESİŞİM BEKLEYENLER</h3>
        {loading && !data ? (
          <p className="text-xs text-bunker-muted font-mono py-4">Tarama sonuçları yükleniyor...</p>
        ) : signalsAndWatch.length === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-4">
            Şu an M5 sinyal veya kesişim eşiğinde sembol yok.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">DURUM</th>
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">FİYAT</th>
                  <th className="py-2 pr-3">BB WIDTH %</th>
                  <th className="py-2 pr-3">STOCH K / D</th>
                  <th className="py-2 pr-3">MACD</th>
                  <th className="py-2">VWAP FARK</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {signalsAndWatch.map((item) => (
                  <tr key={`${item.stage}-${item.symbol}-${item.signal_bar_ts}`}>
                    <td className="py-2 pr-3">
                      <span
                        className={`rounded px-2 py-0.5 text-[10px] font-bold border ${
                          item.stage === "SIGNAL"
                            ? "border-neon-green/50 bg-neon-green/15 text-neon-green"
                            : "border-yellow-400/50 bg-yellow-400/10 text-yellow-300"
                        }`}
                      >
                        {item.stage === "SIGNAL" ? "SİNYAL" : "KESİŞİM BEKLİYOR"}
                      </span>
                    </td>
                    <td className="py-2 pr-3">
                      <SymbolLink symbol={item.symbol} timeframe="5m" className="font-bold text-white hover:text-neon-green" />
                    </td>
                    <td className="py-2 pr-3 text-white">{formatPrice(item.price)}</td>
                    <td className="py-2 pr-3 text-purple-300">
                      %{item.bb_width_pct.toFixed(2)} <span className="text-bunker-muted">(max %{item.max_bb_width_pct.toFixed(1)})</span>
                    </td>
                    <td className="py-2 pr-3 text-sky-300">
                      {item.stoch_k ?? "—"} / {item.stoch_d ?? "—"}
                    </td>
                    <td className="py-2 pr-3 text-neon-green">{item.macd_line ?? "—"}</td>
                    <td className="py-2 text-bunker-muted">+{item.vwap_dist_pct.toFixed(2)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Sıkışan Adaylar (SQUEEZE) */}
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <h3 className="font-mono text-sm font-bold text-white">TREND İÇİNDE SIKIŞAN ADAYLAR ({squeezes.length})</h3>
        {squeezes.length === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-3">Şu an sıkışma kriterini karşılayan ekstra aday yok.</p>
        ) : (
          <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-2 font-mono text-xs tabular-nums">
            {squeezes.map((item) => (
              <div
                key={`sq-${item.symbol}-${item.signal_bar_ts}`}
                className="flex items-center justify-between rounded-lg border border-bunker-800 bg-bunker-900/40 px-3 py-2"
              >
                <SymbolLink symbol={item.symbol} timeframe="5m" className="font-bold text-white hover:text-neon-green" />
                <span className="text-purple-300">BB %{item.bb_width_pct.toFixed(2)}</span>
                <span className="text-bunker-muted">Stoch {item.stoch_k ?? "—"}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
