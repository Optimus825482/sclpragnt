"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import SymbolLink from "../components/SymbolLink";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatFixed, formatPrice } from "../lib/format";

type ScanRow = {
  symbol: string;
  price: number;
  ch24: number;
  score: number;
  score_v1?: number | null;
  vol_regime: string;
  atr14_pct: number | null;
  g_buy: number | null;
  f_ratio: number | null;
  r1?: number | null;
  r1_age_sec?: number | null;
  r5?: number | null;
  r15: number;
  r1h: number;
  r4h: number;
  dist_ema: number;
  dist_high20: number;
  vol_ratio: number;
  is_high: boolean;
  badge?: string | null;
  badge_label?: string | null;
  warn?: string | null;
  h60_prob?: number | null;
  h60_up?: number | null;
  chop14?: number | null;
  vpvr_pos?: string | null;
  ml_prob?: number | null;
  ml_90d_prob?: number | null;
};

type RecentSignal = {
  symbol: string;
  score: number;
  ch24: number;
  price: number;
  vol_regime: string;
  badge?: string | null;
  badge_label?: string | null;
  status: string | null;
  reason: string | null;
  at: number;
};

type Monitor = {
  enabled: boolean;
  gap_min: number;
  cooldown_min: number;
  warmed: boolean;
  scans?: number;
  scored?: number;
  high?: number;
  signals?: number;
  opened?: number;
  last_scan?: number | null;
  rows: ScanRow[];
  recent_signals: RecentSignal[];
};

const REASON_LABELS: Record<string, string> = {
  opened: "Paper açıldı",
  cooldown: "Sembol bekleme süresinde",
  position_already_open: "Sembolde açık pozisyon var",
  paper_error: "Paper hatası",
  paper_not_opened: "Paper açılmadı",
};

const BADGE_CLS: Record<string, string> = {
  PARABOLIK: "border-rose-400/60 bg-rose-500/15 text-rose-300",
  DALGA2: "border-sky-400/60 bg-sky-500/15 text-sky-300",
  ERKEN_ROKET: "border-yellow-400/60 bg-yellow-500/15 text-yellow-300",
  TEMIZ: "border-emerald-400/60 bg-emerald-500/15 text-emerald-300",
  A_PLUS_ROKET: "border-fuchsia-400/60 bg-fuchsia-500/15 text-fuchsia-300",
  ELIT: "border-amber-400/60 bg-amber-500/15 text-amber-300",
  A_PLUS: "border-lime-400/60 bg-lime-500/15 text-lime-300",
  CIFT_ML: "border-violet-400/60 bg-violet-500/15 text-violet-300",
};
const BADGE_ICON: Record<string, string> = { ERKEN_ROKET: "⚡", TEMIZ: "★", A_PLUS_ROKET: "★", ELIT: "★", A_PLUS: "★" };

function RowBadge({ badge, label, warn }: { badge?: string | null; label?: string | null; warn?: string | null }) {
  if (badge) {
    return (
      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-bold whitespace-nowrap ${BADGE_CLS[badge] ?? BADGE_CLS.A_PLUS}`}>
        {BADGE_ICON[badge] ?? "★"} {label ?? badge}
      </span>
    );
  }
  if (warn) {
    return (
      <span className="rounded border border-neon-red/50 bg-neon-red/10 px-1.5 py-0.5 text-[10px] font-bold text-neon-red whitespace-nowrap">
        ⚠ {label ?? warn}
      </span>
    );
  }
  return <span className="text-bunker-muted">—</span>;
}

function pctCls(v: number | null | undefined): string {
  if (v == null) return "text-bunker-muted";
  return v > 0 ? "text-neon-green" : v < 0 ? "text-neon-red" : "text-white";
}

function pct(v: number | null | undefined, digits = 2): string {
  return v == null ? "—" : `%${formatFixed(v, digits)}`;
}

export default function SnapshotRiseMonitorTab() {
  const [data, setData] = useState<Monitor | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/auto-paper/snapshot-rise/monitor`, { cache: "no-store" });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Rozet taraması verisi alınamadı");
      setData(body as Monitor);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Rozet taraması verisi alınamadı");
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => window.clearInterval(timer);
  }, [load]);

  const rows = data?.rows ?? [];
  const recent = data?.recent_signals ?? [];

  return (
    <section className="space-y-4">
      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 shadow-xl space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-bunker-800/80 pb-3">
          <div>
            <h2 className="font-mono text-lg font-black text-lime-300 flex items-center gap-2">
              <span>📈</span> ROZET TARAMASI
              {data && !data.enabled && (
                <span className="rounded border border-neon-red/40 bg-neon-red/10 px-2 py-0.5 text-[10px] text-neon-red">KAPALI</span>
              )}
            </h2>
            <p className="text-xs text-bunker-muted mt-1">
              24s değişime göre ilk 16 TRY çifti dakikada bir puanlanır. PARABOLİK, 2. DALGA, TEMİZ A++, ELİT SKOR, ERKEN ROKET, A+ ROKET
              ya da A+ YÜKSELİR rozeti taşıyan sembollerde, Meta-ML Hakemi %50 ve üstü onay verdiği anda otonom paper işlem açılır. Rozet yokken
              temiz ve likit adayda 90g ML %30+ ve Hakem %50+ (ya da tek başına Hakem %60+) ÇİFT ML girişi açar. Düz YÜKSELİR ve uyarılı
              (ŞİŞMİŞ, TESTERE) satırlar işlem açmaz.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Link
              href="/reports"
              className="px-3 py-1.5 rounded-lg border border-lime-400/40 text-lime-200 hover:bg-lime-400/10 font-mono text-xs transition-colors"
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
            <p className="text-[10px] text-bunker-muted">PUANLANAN SEMBOL</p>
            <p className="text-lg font-bold text-white mt-0.5">{data?.scored ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">ŞU AN ROZETLİ</p>
            <p className="text-lg font-bold text-neon-green mt-0.5">{data?.high ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">ROZET SİNYALİ</p>
            <p className="text-lg font-bold text-yellow-300 mt-0.5">{data?.signals ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">AÇILAN PAPER</p>
            <p className="text-lg font-bold text-lime-300 mt-0.5">{data?.opened ?? 0}</p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[10px] text-bunker-muted">SON TARAMA</p>
            <p className="text-xs font-semibold text-white mt-1.5">
              {data?.last_scan ? fmtDateTime(data.last_scan) : "Bekleniyor..."}
            </p>
          </div>
        </div>
        <p className="text-[10px] text-bunker-muted font-mono">Sayaçlar sunucunun son yeniden başlatılmasından itibarendir.</p>
      </div>

      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <h3 className="font-mono text-sm font-bold text-white">SON TARAMA SATIRLARI</h3>
        {rows.length === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-3">Henüz tarama sonucu yok.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">SKOR</th>
                  <th className="py-2 pr-3">ROZET</th>
                  <th className="py-2 pr-3" title="Meta-ML Hakemi: sinyalin hedefe ulaşma olasılığı. Rozet girişi için %50 ve üstü gerekir.">HAKEM</th>
                  <th className="py-2 pr-3" title="90 günlük TRY ML olasılığı (ÇİFT ML girişinde %30 ve üstü aranır)">90G ML</th>
                  <th className="py-2 pr-3">FİYAT</th>
                  <th className="py-2 pr-3" title="Önceki taramaya göre değişim (yaklaşık 1 dakika)">1DK</th>
                  <th className="py-2 pr-3">5DK</th>
                  <th className="py-2 pr-3">15DK</th>
                  <th className="py-2 pr-3">1SA</th>
                  <th className="py-2 pr-3">4SA</th>
                  <th className="py-2 pr-3" title="Son 24 saatlik değişim">1G</th>
                  <th className="py-2 pr-3">1SA OLASILIK</th>
                  <th className="py-2 pr-3">REJİM</th>
                  <th className="py-2 pr-3">ALICI PAYI</th>
                  <th className="py-2">VADELİ ORAN</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {rows.map((r) => (
                  <tr key={r.symbol} className={r.is_high ? "bg-lime-500/5" : ""}>
                    <td className="py-2 pr-3 font-bold"><SymbolLink symbol={r.symbol} /></td>
                    <td className={`py-2 pr-3 font-bold ${r.score >= 82 ? "text-amber-300" : r.score >= 70 ? "text-neon-green" : r.score >= 58 ? "text-lime-200" : "text-white"}`} title={`Skor V2.5 (0–100): 70+ YÜKSELİR, 82+ altın, 86+ süper elit · eski skor ${r.score_v1 ?? "—"}`}>{r.score}</td>
                    <td className="py-2 pr-3"><RowBadge badge={r.badge} label={r.badge_label} warn={r.warn} /></td>
                    <td className={`py-2 pr-3 font-bold ${r.ml_prob == null ? "text-bunker-muted" : r.ml_prob >= 60 ? "text-amber-300" : r.ml_prob >= 50 ? "text-neon-green" : "text-neon-red"}`}>
                      {r.ml_prob == null ? "—" : `%${r.ml_prob.toFixed(0)}`}
                    </td>
                    <td className={`py-2 pr-3 ${r.ml_90d_prob != null && r.ml_90d_prob >= 30 ? "text-neon-green" : "text-bunker-muted"}`}>
                      {r.ml_90d_prob == null ? "—" : `%${r.ml_90d_prob.toFixed(0)}`}
                    </td>
                    <td className="py-2 pr-3 text-white">{formatPrice(r.price)}</td>
                    <td
                      className={`py-2 pr-3 ${pctCls(r.r1)}`}
                      title={r.r1_age_sec == null ? "Önceki tarama fiyatı henüz yok" : `Önceki taramaya göre (${r.r1_age_sec} sn önce)`}
                    >
                      {pct(r.r1)}
                    </td>
                    <td className={`py-2 pr-3 ${pctCls(r.r5)}`}>{pct(r.r5)}</td>
                    <td className={`py-2 pr-3 ${pctCls(r.r15)}`}>{pct(r.r15)}</td>
                    <td className={`py-2 pr-3 ${pctCls(r.r1h)}`}>{pct(r.r1h)}</td>
                    <td className={`py-2 pr-3 ${pctCls(r.r4h)}`}>{pct(r.r4h)}</td>
                    <td className={`py-2 pr-3 ${pctCls(r.ch24)}`}>{pct(r.ch24, 1)}</td>
                    <td className="py-2 pr-3 text-white">{pct(r.h60_prob, 0)}</td>
                    <td className={`py-2 pr-3 ${r.vol_regime === "HIGH" ? "text-orange-300" : "text-bunker-muted"}`}>{r.vol_regime}</td>
                    <td className="py-2 pr-3 text-white">{pct(r.g_buy, 1)}</td>
                    <td className="py-2 text-white">{r.f_ratio == null ? "—" : formatFixed(r.f_ratio, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card p-5 rounded-2xl border border-bunker-800 bg-bunker-950/60 space-y-3">
        <h3 className="font-mono text-sm font-bold text-white">SON ROZET SİNYALLERİ</h3>
        {recent.length === 0 ? (
          <p className="text-xs text-bunker-muted font-mono py-3">Sunucu açıldığından beri rozet sinyali yok.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">ZAMAN</th>
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">ROZET</th>
                  <th className="py-2 pr-3">SKOR</th>
                  <th className="py-2 pr-3">FİYAT</th>
                  <th className="py-2 pr-3">24S</th>
                  <th className="py-2">SONUÇ</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {recent.map((s) => (
                  <tr key={`${s.symbol}-${s.at}`}>
                    <td className="py-2 pr-3 text-bunker-muted">{fmtDateTime(s.at)}</td>
                    <td className="py-2 pr-3 font-bold"><SymbolLink symbol={s.symbol} /></td>
                    <td className="py-2 pr-3"><RowBadge badge={s.badge} label={s.badge_label} /></td>
                    <td className="py-2 pr-3 text-white">{s.score}</td>
                    <td className="py-2 pr-3 text-white">{formatPrice(s.price)}</td>
                    <td className={`py-2 pr-3 ${pctCls(s.ch24)}`}>{pct(s.ch24, 1)}</td>
                    <td className={`py-2 ${s.status === "opened" ? "text-neon-green" : "text-yellow-300"}`}>
                      {REASON_LABELS[s.reason ?? ""] ?? s.reason ?? "—"}
                    </td>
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
