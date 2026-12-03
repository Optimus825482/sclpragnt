"use client";

import { useEffect, useState } from "react";
import SymbolLink from "../components/SymbolLink";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatPrice, formatSignedTL } from "../lib/format";

type M5Row = {
  symbol: string;
  signal_bar_ts: number;
  bb_width_pct: number | null;
  max_bb_width_pct: number | null;
  stoch_k: number | null;
  stoch_d: number | null;
  macd_line: number | null;
  vwap_dist_pct: number | null;
  status: "open" | "closed" | "blocked";
  block_reason: string | null;
  opened_at: number | null;
  entry_price: number | null;
  notional_try: number | null;
  initial_stop_price: number | null;
  tp_price: number | null;
  peak_price: number | null;
  peak_net_pct: number | null;
  trailing_stop_price: number | null;
  be_armed: number | null;
  mark_price: number | null;
  mark_net_pct: number | null;
  closed_at: number | null;
  exit_price: number | null;
  exit_reason: string | null;
  net_pnl_pct: number | null;
  net_pnl_try: number | null;
};

type M5Report = {
  paper_only: boolean;
  enabled: boolean;
  initial_cash: number;
  notional: number;
  max_open_positions: number;
  hold_hours: number;
  fee_taker_pct: number;
  summary: {
    signals: number;
    opened: number;
    open: number;
    closed: number;
    blocked: number;
    wins: number;
    win_rate_pct: number;
    avg_net_pct: number;
    net_try: number;
    profit_factor: number;
  };
  by_exit_reason: Array<{
    reason: string;
    count: number;
    wins: number;
    net_try: number;
  }>;
  learning?: {
    m5_evaluations: number;
    m5_instincts: number;
    total_evaluations: number;
    total_instincts: number;
    last_eval_at?: string | null;
  };
  rows: M5Row[];
};

const STATUS_LABELS: Record<M5Row["status"], string> = {
  open: "Açık",
  closed: "Kapandı",
  blocked: "Açılmadı",
};

const REASON_LABELS: Record<string, string> = {
  trailing_stop: "Trailing Stop (+BE)",
  structural_stop: "Yapısal Stop",
  take_profit_4pct: "Hedef (+%4)",
  take_profit_12pct: "Hedef (+%12)",
  time_4h: "4s Süre Dolumu",
  time_8h: "8s Süre Dolumu",
  already_open: "Paritede açık işlem var",
  max_open_positions: "Azami açık pozisyon sınırı",
  cooldown: "30dk bekleme süresi",
};

export default function M5SqueezePaperTab({
  day = "all",
  includeArchived = false,
}: {
  day?: string;
  includeArchived?: boolean;
}) {
  const [data, setData] = useState<M5Report | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<"all" | "open" | "closed" | "blocked">("all");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    const params = new URLSearchParams();
    if (day && day !== "all") params.set("day", day);
    if (includeArchived) params.set("include_archived", "true");
    const qs = params.toString();
    apiRequest(`${API_BASE}/api/reports/m5-squeeze-paper${qs ? `?${qs}` : ""}`, { cache: "no-store" })
      .then(async (res) => {
        const body = await res.json();
        if (!res.ok) throw new Error(body?.detail || "M5 Squeeze paper raporu alınamadı");
        if (active) setData(body as M5Report);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "M5 Squeeze paper raporu alınamadı");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [day, includeArchived]);

  if (loading && !data) {
    return <p className="py-8 text-center font-mono text-xs text-bunker-muted">M5 Squeeze raporu yükleniyor…</p>;
  }
  if (error) {
    return (
      <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red font-mono">
        {error}
      </div>
    );
  }
  if (!data) return null;

  const s = data.summary;
  const rows = data.rows.filter((r) => (filter === "all" ? true : r.status === filter));

  return (
    <div className="space-y-4">
      <div className="card bg-bunker-950 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow text-purple-300">İZOLASYONLU OTONOM PAPER DEFTERİ</p>
          <h2 className="font-mono text-lg font-bold text-white mt-0.5">🌀 M5 Bollinger Squeeze + Stoch RSI Reset</h2>
          <p className="text-xs text-bunker-muted mt-1">
            İşlem başı {data.notional.toLocaleString("tr-TR")} TL · Max {data.max_open_positions} açık pozisyon ·{" "}
            {data.hold_hours}s zaman sınırı · Taker komisyon %{data.fee_taker_pct}
          </p>
        </div>
        <span
          className={`rounded-full border px-3 py-1 font-mono text-xs font-bold ${
            data.enabled
              ? "border-neon-green/50 bg-neon-green/10 text-neon-green"
              : "border-bunker-700 text-bunker-muted"
          }`}
        >
          {data.enabled ? "MOTOR AKTİF" : "MOTOR PASİF"}
        </span>
      </div>

      {/* KPI Kartları */}
      <div className="grid grid-cols-2 md:grid-cols-6 gap-3 font-mono tabular-nums">
        <div className="card bg-bunker-950">
          <p className="text-[11px] text-bunker-muted">SİNYAL / AÇILAN</p>
          <p className="text-xl font-bold text-white mt-1">
            {s.signals} <span className="text-xs text-bunker-muted">/ {s.opened}</span>
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="text-[11px] text-bunker-muted">AÇIK / KAPALI</p>
          <p className="text-xl font-bold text-purple-300 mt-1">
            {s.open} <span className="text-xs text-bunker-muted">/ {s.closed}</span>
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="text-[11px] text-bunker-muted">KAZANMA ORANI</p>
          <p className="text-xl font-bold text-neon-green mt-1">%{s.win_rate_pct.toFixed(1)}</p>
        </div>
        <div className="card bg-bunker-950">
          <p className="text-[11px] text-bunker-muted">ORT. NET %</p>
          <p className={`text-xl font-bold mt-1 ${s.avg_net_pct >= 0 ? "text-neon-green" : "text-neon-red"}`}>
            {s.avg_net_pct >= 0 ? "+" : ""}
            {s.avg_net_pct.toFixed(2)}%
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="text-[11px] text-bunker-muted">NET KÂR / ZARAR</p>
          <p className={`text-xl font-bold mt-1 ${s.net_try >= 0 ? "text-neon-green" : "text-neon-red"}`}>
            {formatSignedTL(s.net_try)}
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="text-[11px] text-bunker-muted">PROFIT FACTOR</p>
          <p className="text-xl font-bold text-sky-300 mt-1">{s.profit_factor.toFixed(2)}</p>
        </div>
      </div>

      {/* Öğrenme & Değerlendirme Sayacı */}
      {data.learning && (
        <div className="card bg-bunker-950 flex flex-wrap items-center justify-between gap-3 border-sky-400/25">
          <div className="flex flex-wrap items-center gap-4 font-mono text-xs">
            <span className="text-sky-300 font-semibold">🧠 ÖĞRENME & DEĞERLENDİRME</span>
            <span className="text-bunker-muted">
              M5 Eval:{" "}
              <strong className="text-white tabular-nums">{data.learning.m5_evaluations}</strong>
            </span>
            <span className="text-bunker-muted">
              M5 Instinct:{" "}
              <strong className="text-purple-300 tabular-nums">{data.learning.m5_instincts}</strong>
            </span>
            <span className="text-bunker-muted">
              Sistem Toplamı:{" "}
              <strong className="text-neon-green tabular-nums">{data.learning.total_evaluations}</strong> eval ·{" "}
              <strong className="text-neon-green tabular-nums">{data.learning.total_instincts}</strong> instinct
            </span>
          </div>
          {data.learning.last_eval_at && (
            <span className="font-mono text-[11px] text-bunker-muted">
              Son kayıt: {data.learning.last_eval_at}
            </span>
          )}
        </div>
      )}

      {/* Çıkış nedenleri */}
      {data.by_exit_reason.length > 0 && (
        <div className="card bg-bunker-950 flex flex-wrap gap-2 font-mono text-xs tabular-nums">
          {data.by_exit_reason.map((item) => (
            <div key={item.reason} className="rounded-lg border border-bunker-800 bg-bunker-900/50 px-3 py-2">
              <span className="text-bunker-muted">{REASON_LABELS[item.reason] || item.reason}: </span>
              <span className="text-white font-bold">{item.count}</span>{" "}
              <span className={item.net_try >= 0 ? "text-neon-green" : "text-neon-red"}>
                ({formatSignedTL(item.net_try)})
              </span>
            </div>
          ))}
        </div>
      )}

      {/* İşlem Tablosu */}
      <div className="card bg-bunker-950 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-bunker-800 pb-3">
          <h3 className="font-mono text-sm font-bold text-white">İŞLEM &amp; SİNYAL KAYITLARI</h3>
          <div className="flex gap-1.5 font-mono text-xs">
            {(
              [
                ["all", `Tümü (${data.rows.length})`],
                ["open", `Açık (${s.open})`],
                ["closed", `Kapandı (${s.closed})`],
                ["blocked", `Açılmadı (${s.blocked})`],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setFilter(k)}
                className={`px-2.5 py-1 rounded border transition-colors ${
                  filter === k
                    ? "border-purple-400/60 bg-purple-400/15 text-purple-200"
                    : "border-bunker-800 text-bunker-muted hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {rows.length === 0 ? (
          <p className="py-6 text-center font-mono text-xs text-bunker-muted">Bu filtrede kayıt bulunamadı.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">DURUM</th>
                  <th className="py-2 pr-3">BB% / STOCH</th>
                  <th className="py-2 pr-3">GİRİŞ</th>
                  <th className="py-2 pr-3">ÇIKIŞ / ANLIK</th>
                  <th className="py-2 pr-3">NET %</th>
                  <th className="py-2 pr-3">NET TL</th>
                  <th className="py-2 pr-3">NEDEN</th>
                  <th className="py-2">SİNYAL ZAMANI</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {rows.map((r) => {
                  const pct = r.status === "closed" ? r.net_pnl_pct : r.mark_net_pct;
                  return (
                    <tr key={`${r.symbol}-${r.signal_bar_ts}`}>
                      <td className="py-2 pr-3">
                        <SymbolLink symbol={r.symbol} timeframe="5m" className="font-bold text-white hover:text-neon-green" />
                      </td>
                      <td className="py-2 pr-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] border ${
                            r.status === "open"
                              ? "border-purple-400/50 text-purple-300"
                              : r.status === "closed"
                                ? "border-neon-green/50 text-neon-green"
                                : "border-bunker-700 text-bunker-muted"
                          }`}
                        >
                          {STATUS_LABELS[r.status]}
                        </span>
                      </td>
                      <td className="py-2 pr-3 text-bunker-muted">
                        %{r.bb_width_pct?.toFixed(2) ?? "—"} · {r.stoch_k ?? "—"}/{r.stoch_d ?? "—"}
                      </td>
                      <td className="py-2 pr-3 text-white">{r.entry_price ? formatPrice(r.entry_price) : "—"}</td>
                      <td className="py-2 pr-3 text-white">
                        {r.exit_price
                          ? formatPrice(r.exit_price)
                          : r.mark_price
                            ? formatPrice(r.mark_price)
                            : "—"}
                      </td>
                      <td
                        className={`py-2 pr-3 font-bold ${
                          pct == null ? "text-bunker-muted" : pct >= 0 ? "text-neon-green" : "text-neon-red"
                        }`}
                      >
                        {pct == null ? "—" : `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`}
                      </td>
                      <td
                        className={`py-2 pr-3 ${
                          r.net_pnl_try == null
                            ? "text-bunker-muted"
                            : r.net_pnl_try >= 0
                              ? "text-neon-green"
                              : "text-neon-red"
                        }`}
                      >
                        {r.net_pnl_try == null ? "—" : formatSignedTL(r.net_pnl_try)}
                      </td>
                      <td className="py-2 pr-3 text-bunker-muted">
                        {r.exit_reason
                          ? REASON_LABELS[r.exit_reason] || r.exit_reason
                          : r.block_reason
                            ? REASON_LABELS[r.block_reason] || r.block_reason
                            : "—"}
                      </td>
                      <td className="py-2 text-bunker-muted">{fmtDateTime(r.signal_bar_ts)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
