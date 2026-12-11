"use client";

import { useEffect, useState } from "react";
import SymbolLink from "../components/SymbolLink";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatFixed, formatPrice, formatSignedTL } from "../lib/format";

type Trade = {
  id: number;
  symbol: string;
  status: string;
  entry_price: number;
  exit_price: number | null;
  entry_time: number;
  exit_time: number | null;
  order_value_try: number | null;
  pnl: number | null;
  pnl_pct: number | null;
  exit_reason: string | null;
  max_favorable_pct: number | null;
  max_adverse_pct: number | null;
  badge?: string | null;
  badge_label?: string | null;
};

type Report = {
  status: { enabled: boolean; cooldown_min: number };
  summary: {
    total: number;
    open: number;
    closed: number;
    wins: number;
    win_rate: number;
    net_pnl_try: number;
    avg_pnl_pct: number;
    best_pct: number;
    worst_pct: number;
    profit_factor: number | null;
  };
  by_badge?: { badge: string | null; label: string; total: number; closed: number; wins: number; win_rate: number; pnl: number; avg_pnl_pct: number }[];
  outcomes?: {
    watch_minutes: number;
    watching: number;
    by_badge: {
      badge: string; label: string; total: number; success: number; partial: number; failed: number;
      success_rate: number; in_profit_rate: number; avg_gain_pct: number | null; avg_loss_pct: number | null;
    }[];
  };
  by_exit_reason: { reason: string; n: number; pnl: number }[];
  trades: Trade[];
};

function cls(v: number | null | undefined): string {
  if (v == null || v === 0) return "text-white";
  return v > 0 ? "text-neon-green" : "text-neon-red";
}

export default function SnapshotRiseTab({
  day = "all",
  includeArchived = false,
}: {
  day?: string;
  includeArchived?: boolean;
}) {
  const [data, setData] = useState<Report | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    const params = new URLSearchParams();
    if (day && day !== "all") params.set("day", day);
    if (includeArchived) params.set("include_archived", "true");
    const qs = params.toString();
    apiRequest(`${API_BASE}/api/reports/snapshot-rise${qs ? `?${qs}` : ""}`, { cache: "no-store" })
      .then(async (res) => {
        const body = await res.json();
        if (!res.ok) throw new Error(body?.detail || "YÜKSELİR geçişi raporu alınamadı");
        if (active) setData(body as Report);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "YÜKSELİR geçişi raporu alınamadı");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [day, includeArchived]);

  if (loading && !data) {
    return <p className="py-8 text-center font-mono text-xs text-bunker-muted">YÜKSELİR geçişi raporu yükleniyor…</p>;
  }
  if (error) {
    return (
      <p role="alert" className="rounded-lg border border-neon-red/40 bg-neon-red/10 px-3 py-2 font-mono text-xs text-neon-red">
        {error}
      </p>
    );
  }
  if (!data) return null;
  const s = data.summary;

  return (
    <section className="space-y-4">
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-4">
        <div>
          <h2 className="font-mono text-lg font-black text-lime-300 flex items-center gap-2">
            <span>📈</span> ROZET SİNYALLERİ — OTONOM PAPER
            {!data.status.enabled && (
              <span className="rounded border border-neon-red/40 bg-neon-red/10 px-2 py-0.5 text-[10px] text-neon-red">KAPALI</span>
            )}
          </h2>
          <p className="text-xs text-bunker-muted mt-1">
            Güncel rozet sistemi (V3.3): PARABOLİK, 2. DALGA, TEMİZ A++, ELİT SKOR, ERKEN ROKET, A+ ROKET ya da A+ YÜKSELİR rozetine yeni geçen
            sembollerde giriş kapıları uygulanmadan açılan paper işlemler. Eski kurallarla açılanlar gösterilmez.
            Kâr/zarar komisyon dahil nettir.
          </p>
        </div>
        <div className="grid grid-cols-2 md:grid-cols-6 gap-3 font-mono tabular-nums">
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">İŞLEM (AÇIK / KAPALI)</p>
            <p className="text-lg font-bold text-white mt-0.5">{s.open} / {s.closed}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">KAZANMA ORANI</p>
            <p className="text-lg font-bold text-white mt-0.5">%{formatFixed(s.win_rate, 1)}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">NET K/Z</p>
            <p className={`text-lg font-bold mt-0.5 ${cls(s.net_pnl_try)}`}>{formatSignedTL(s.net_pnl_try)}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">ORT. İŞLEM</p>
            <p className={`text-lg font-bold mt-0.5 ${cls(s.avg_pnl_pct)}`}>%{formatFixed(s.avg_pnl_pct, 2)}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">EN İYİ / EN KÖTÜ</p>
            <p className="text-sm font-bold text-white mt-1.5">
              <span className={cls(s.best_pct)}>%{formatFixed(s.best_pct, 2)}</span> /{" "}
              <span className={cls(s.worst_pct)}>%{formatFixed(s.worst_pct, 2)}</span>
            </p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">KÂR FAKTÖRÜ</p>
            <p className="text-lg font-bold text-white mt-0.5">{s.profit_factor == null ? "—" : formatFixed(s.profit_factor, 2)}</p>
          </div>
        </div>
        {(data.by_badge?.length ?? 0) > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">ROZET</th>
                  <th className="py-2 pr-3">İŞLEM</th>
                  <th className="py-2 pr-3">KAPALI</th>
                  <th className="py-2 pr-3">KAZANMA</th>
                  <th className="py-2 pr-3">ORT. NET %</th>
                  <th className="py-2">NET K/Z</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {data.by_badge!.map((b) => (
                  <tr key={b.badge ?? "eski"}>
                    <td className="py-2 pr-3 font-bold text-lime-300">{b.label}</td>
                    <td className="py-2 pr-3 text-white">{b.total}</td>
                    <td className="py-2 pr-3 text-white">{b.closed}</td>
                    <td className="py-2 pr-3 text-white">{b.closed ? `%${formatFixed(b.win_rate, 1)}` : "—"}</td>
                    <td className={`py-2 pr-3 ${cls(b.avg_pnl_pct)}`}>{b.closed ? `%${formatFixed(b.avg_pnl_pct, 2)}` : "—"}</td>
                    <td className={`py-2 ${cls(b.pnl)}`}>{formatSignedTL(b.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data.by_exit_reason.length > 0 && (
          <div className="flex flex-wrap gap-2 font-mono text-[11px]">
            {data.by_exit_reason.map((b) => (
              <span key={b.reason} className="rounded border border-bunker-800 bg-bunker-900/50 px-2 py-1 text-bunker-muted">
                {b.reason}: <span className="text-white">{b.n}</span> · <span className={cls(b.pnl)}>{formatSignedTL(b.pnl)}</span>
              </span>
            ))}
          </div>
        )}
      </div>

      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <div>
          <h3 className="font-mono text-sm font-bold text-white">
            {data.outcomes?.watch_minutes ?? 30} DK SONUÇ — ROZET BAZLI
          </h3>
          <p className="text-xs text-bunker-muted mt-1">
            Her rozet sinyali {data.outcomes?.watch_minutes ?? 30} dk izlenir. Başarılı: 1 sa hedefe ulaştı. Kısmen: hedef yok ama süre
            sonunda girişin üstünde. Başarısız: girişte ya da altında. Paper işlemin kendi çıkışından bağımsızdır.
            {(data.outcomes?.watching ?? 0) > 0 ? ` Şu an izlenen: ${data.outcomes!.watching}.` : ""}
          </p>
        </div>
        {(data.outcomes?.by_badge.length ?? 0) === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-3">Henüz sonuçlanan sinyal yok.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">ROZET</th>
                  <th className="py-2 pr-3">TOPLAM</th>
                  <th className="py-2 pr-3">BAŞARILI</th>
                  <th className="py-2 pr-3">KISMEN</th>
                  <th className="py-2 pr-3">BAŞARISIZ</th>
                  <th className="py-2 pr-3">BAŞARI %</th>
                  <th className="py-2 pr-3">KÂRDA %</th>
                  <th className="py-2 pr-3">ORT. KAZANÇ</th>
                  <th className="py-2">ORT. KAYIP</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {data.outcomes!.by_badge.map((b) => (
                  <tr key={b.badge}>
                    <td className="py-2 pr-3 font-bold text-lime-300">{b.label}</td>
                    <td className="py-2 pr-3 text-white">{b.total}</td>
                    <td className="py-2 pr-3 text-neon-green">{b.success}</td>
                    <td className="py-2 pr-3 text-amber-300">{b.partial}</td>
                    <td className="py-2 pr-3 text-neon-red">{b.failed}</td>
                    <td className="py-2 pr-3 text-white">%{formatFixed(b.success_rate, 1)}</td>
                    <td className="py-2 pr-3 text-white">%{formatFixed(b.in_profit_rate, 1)}</td>
                    <td className="py-2 pr-3 text-neon-green">{b.avg_gain_pct == null ? "—" : `%${formatFixed(b.avg_gain_pct, 2)}`}</td>
                    <td className="py-2 text-neon-red">{b.avg_loss_pct == null ? "—" : `%${formatFixed(b.avg_loss_pct, 2)}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <h3 className="font-mono text-sm font-bold text-white">İŞLEMLER ({data.trades.length})</h3>
        {data.trades.length === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-3">Bu dönemde rozet sinyali işlemi yok.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">ROZET</th>
                  <th className="py-2 pr-3">DURUM</th>
                  <th className="py-2 pr-3">GİRİŞ</th>
                  <th className="py-2 pr-3">ÇIKIŞ</th>
                  <th className="py-2 pr-3">NET %</th>
                  <th className="py-2 pr-3">NET K/Z</th>
                  <th className="py-2 pr-3">ZİRVE / DİP %</th>
                  <th className="py-2 pr-3">ÇIKIŞ NEDENİ</th>
                  <th className="py-2 pr-3">AÇILIŞ</th>
                  <th className="py-2">KAPANIŞ</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {data.trades.map((t) => (
                  <tr key={t.id}>
                    <td className="py-2 pr-3 font-bold"><SymbolLink symbol={t.symbol} /></td>
                    <td className="py-2 pr-3 text-lime-300 whitespace-nowrap">{t.badge_label ?? "—"}</td>
                    <td className={`py-2 pr-3 ${t.status === "open" ? "text-yellow-300" : "text-bunker-muted"}`}>
                      {t.status === "open" ? "AÇIK" : "KAPALI"}
                    </td>
                    <td className="py-2 pr-3 text-white">{formatPrice(t.entry_price)}</td>
                    <td className="py-2 pr-3 text-white">{t.exit_price == null ? "—" : formatPrice(t.exit_price)}</td>
                    <td className={`py-2 pr-3 font-bold ${cls(t.pnl_pct)}`}>{t.pnl_pct == null ? "—" : `%${formatFixed(t.pnl_pct, 2)}`}</td>
                    <td className={`py-2 pr-3 ${cls(t.pnl)}`}>{t.pnl == null ? "—" : formatSignedTL(t.pnl)}</td>
                    <td className="py-2 pr-3 text-bunker-muted">
                      {t.max_favorable_pct == null ? "—" : `%${formatFixed(t.max_favorable_pct, 2)}`} /{" "}
                      {t.max_adverse_pct == null ? "—" : `%${formatFixed(t.max_adverse_pct, 2)}`}
                    </td>
                    <td className="py-2 pr-3 text-bunker-muted">{t.exit_reason ?? "—"}</td>
                    <td className="py-2 pr-3 text-bunker-muted">{fmtDateTime(t.entry_time)}</td>
                    <td className="py-2 text-bunker-muted">{t.exit_time ? fmtDateTime(t.exit_time) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
