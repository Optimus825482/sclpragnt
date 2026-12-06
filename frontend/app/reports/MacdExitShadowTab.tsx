"use client";

import { useEffect, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatSignedTL } from "../lib/format";

/** Gölge M1 MACD çıkışı — backend /api/auto-paper/macd-exit-shadow/summary (2026-12-06). */
type Agg = {
  n: number | null;
  avg_shadow_net_pct: number | null;
  avg_actual_pnl_pct: number | null;
  avg_diff_pp: number | null;
  diff_try: number | null;
  better_rate: number | null;
};

type RecentRow = {
  trade_id: number;
  symbol: string;
  signal_ts: number;
  shadow_net_pct: number | null;
  partial_sold: boolean | null;
  actual_pnl_pct: number | null;
  exit_reason: string | null;
  status: string | null;
};

type Summary = {
  mode: "off" | "shadow";
  arm_pct: number;
  days: number;
  summary: Agg;
  recent: RecentRow[];
};

function pct(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const s = v.toFixed(digits).replace(".", ",");
  return v > 0 ? `+%${s}` : `%${s}`;
}

function pp(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const s = v.toFixed(2).replace(".", ",");
  return `${v > 0 ? "+" : ""}${s} puan`;
}

function tone(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v) || v === 0) return "text-white";
  return v > 0 ? "text-neon-green" : "text-neon-red";
}

function Stat({ label, value, cls = "text-white", hint }: { label: string; value: string; cls?: string; hint?: string }) {
  return (
    <div className="rounded-lg border border-bunker-800 bg-bunker-950 p-3">
      <p className="text-[10px] uppercase font-mono text-bunker-muted">{label}</p>
      <p className={`font-mono text-lg font-bold tabular-nums ${cls}`}>{value}</p>
      {hint && <p className="text-[10px] font-mono text-bunker-muted mt-0.5">{hint}</p>}
    </div>
  );
}

export default function MacdExitShadowTab() {
  const [days, setDays] = useState(14);
  const [data, setData] = useState<Summary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    apiRequest(`${API_BASE}/api/auto-paper/macd-exit-shadow/summary?days=${days}`, { cache: "no-store" })
      .then(async (res) => {
        const body = await res.json();
        if (!res.ok) throw new Error(body?.detail || "MACD çıkış özeti alınamadı");
        if (active) setData(body as Summary);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "MACD çıkış özeti alınamadı");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [days]);

  if (loading && !data) return <p role="status" className="py-8 text-center font-mono text-xs text-bunker-muted">MACD çıkış kaydı yükleniyor…</p>;
  if (error) {
    return (
      <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red font-mono">
        {error}
      </div>
    );
  }
  if (!data) return null;

  const s = data.summary ?? ({} as Agg);
  const n = Number(s.n ?? 0);
  const arm = data.arm_pct.toString().replace(".", ",");

  return (
    <div className="space-y-4">
      <div className="card bg-bunker-950 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow text-neon-green">GÖLGE KAYIT · İŞLEMİ KAPATMAZ</p>
          <h2 className="font-mono text-lg font-bold text-white mt-0.5">📉 MACD Çıkışı (M1)</h2>
          <p className="text-xs text-bunker-muted mt-1">
            Fiyat girişten +%{arm} tepe yaptıktan sonra M1 MACD(12/26/9) histogramı ilk kez kırmızıya döndüğünde çıkılsaydı
            ne olurdu? Gerçek çıkışla karşılaştırma (komisyon ve %0,05 kayma dahil).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`rounded-full border px-3 py-1 font-mono text-xs font-bold ${
              data.mode === "shadow" ? "border-yellow-400/50 bg-yellow-400/10 text-yellow-300" : "border-bunker-700 text-bunker-muted"
            }`}
          >
            {data.mode === "shadow" ? "GÖLGE" : "KAPALI"}
          </span>
          <select
            aria-label="Dönem"
            className="rounded border border-bunker-700 bg-bunker-900 px-2 py-1 font-mono text-xs text-white"
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
          >
            {[1, 3, 7, 14, 30].map((d) => (
              <option key={d} value={d}>
                Son {d} gün
              </option>
            ))}
          </select>
        </div>
      </div>

      <section className="card p-4 rounded-xl border border-bunker-800">
        <p className="eyebrow text-neon-green mb-2">MACD ÇIKIŞI vs GERÇEK ÇIKIŞ (kapanmış işlemler)</p>
        {n === 0 ? (
          <p className="font-mono text-xs text-bunker-muted">Henüz kapanmış ve MACD sinyali almış işlem yok.</p>
        ) : (
          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            <Stat label="İşlem" value={String(n)} />
            <Stat label="MACD ile ort. net" value={pct(s.avg_shadow_net_pct)} cls={tone(s.avg_shadow_net_pct)} />
            <Stat label="Gerçek ort. net" value={pct(s.avg_actual_pnl_pct)} cls={tone(s.avg_actual_pnl_pct)} />
            <Stat
              label="Fark"
              value={formatSignedTL(Number(s.diff_try ?? 0))}
              cls={tone(s.diff_try)}
              hint={`işlem başı ${pp(s.avg_diff_pp)}`}
            />
            <Stat
              label="MACD daha iyi"
              value={s.better_rate == null ? "—" : `%${(s.better_rate * 100).toFixed(0)}`}
              hint="işlemlerin oranı"
            />
          </div>
        )}
      </section>

      <section className="card p-4 rounded-xl border border-bunker-800 overflow-x-auto">
        <p className="eyebrow text-neon-green mb-2">SON SİNYALLER (en fazla 60)</p>
        {data.recent.length === 0 ? (
          <p className="font-mono text-xs text-bunker-muted">Bu dönemde kayıt yok.</p>
        ) : (
          <table className="w-full font-mono text-[11px] text-bunker-muted">
            <thead>
              <tr className="text-left text-[10px] uppercase">
                <th className="pb-2 pr-2">Zaman</th>
                <th className="pb-2 pr-2">Sembol</th>
                <th className="pb-2 pr-2">TP1 sonrası</th>
                <th className="pb-2 pr-2 text-right">MACD net</th>
                <th className="pb-2 pr-2 text-right">Gerçek net</th>
                <th className="pb-2 pr-2 text-right">Fark</th>
                <th className="pb-2">Gerçek çıkış</th>
              </tr>
            </thead>
            <tbody>
              {data.recent.map((r) => {
                const closed = r.status === "closed" && r.actual_pnl_pct != null;
                const diff = closed && r.shadow_net_pct != null ? r.shadow_net_pct - (r.actual_pnl_pct as number) : null;
                return (
                  <tr key={r.trade_id} className="border-t border-bunker-800">
                    <td className="py-1.5 pr-2 whitespace-nowrap">{fmtDateTime(r.signal_ts)}</td>
                    <td className="py-1.5 pr-2 text-white">{r.symbol}</td>
                    <td className="py-1.5 pr-2">{r.partial_sold ? "evet" : "hayır"}</td>
                    <td className={`py-1.5 pr-2 text-right tabular-nums ${tone(r.shadow_net_pct)}`}>{pct(r.shadow_net_pct)}</td>
                    <td className={`py-1.5 pr-2 text-right tabular-nums ${tone(r.actual_pnl_pct)}`}>
                      {closed ? pct(r.actual_pnl_pct) : "açık"}
                    </td>
                    <td className={`py-1.5 pr-2 text-right tabular-nums ${tone(diff)}`}>{diff == null ? "—" : pp(diff)}</td>
                    <td className="py-1.5">{r.exit_reason ?? "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </section>

      <p className="font-mono text-[11px] text-bunker-muted">
        Kayıt işlem başına bir kez yazılır; işlem akışı değişmez. Geçmiş simülasyon (1445 işlem): iki dönemde de artı ama küçük
        (+223 / +147 TL / 15 gün). Eşik: <code className="text-white">MACD_EXIT_ARM_PCT</code>, kapatmak için{" "}
        <code className="text-white">MACD_EXIT_SHADOW_MODE=off</code>.
      </p>
    </div>
  );
}
