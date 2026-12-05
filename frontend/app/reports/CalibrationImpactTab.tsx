"use client";

import { useEffect, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatSignedTL } from "../lib/format";

/** Raporlar → 📐 Kalibrasyon Etkisi — backend /api/calibration/impact (2026-12-05). */
type Metrics = {
  n: number;
  win_rate_pct: number | null;
  avg_net_pnl_pct: number | null;
  total_net_pnl_try: number;
  avg_mfe_capture_pct: number | null;
  max_drawdown_try: number;
  insufficient: boolean;
};

type ImpactRun = {
  id: number;
  kind: "exit_mfe" | "meta_label" | "threshold";
  kind_label: string;
  applied_at: number;
  rolled_back_at: number | null;
  applied: boolean;
  before_values: Record<string, unknown> | null;
  after_values: Record<string, unknown> | null;
  window: { mode: "days" | "trades"; days: number | null; n_trades: number | null; before_since: number; after_until: number; after_complete: boolean };
  before: Metrics;
  after: Metrics;
  diff: Partial<Record<keyof Metrics, number | null>>;
  significance: {
    diff_mean: number | null;
    p_value: number | null;
    ci_low: number | null;
    ci_high: number | null;
    verdict: string;
    insufficient: boolean;
  };
  confounded_by: number[];
};

type ImpactResponse = { window_days: number; n_trades: number | null; min_samples: number; runs: ImpactRun[] };

const num = (v: unknown, digits = 2): string => {
  const n = Number(v);
  if (v == null || !Number.isFinite(n)) return "—";
  return n.toLocaleString("tr-TR", { maximumFractionDigits: digits });
};
const signed = (v: number | null | undefined, digits = 2, suffix = "") => {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v > 0 ? "+" : ""}${num(v, digits)}${suffix}`;
};
const tone = (v: number | null | undefined, higherIsBetter = true) => {
  if (v == null || !Number.isFinite(v) || v === 0) return "text-white";
  return (v > 0) === higherIsBetter ? "text-neon-green" : "text-neon-red";
};

const VERDICT_STYLE: Record<string, string> = {
  "anlamlı iyileşme": "border-neon-green/50 bg-neon-green/10 text-neon-green",
  "anlamlı kötüleşme": "border-neon-red/50 bg-neon-red/10 text-neon-red",
  "anlamlı fark yok": "border-bunker-700 text-bunker-muted",
  "örneklem yetersiz": "border-yellow-400/50 bg-yellow-400/10 text-yellow-300",
};

function valueSummary(kind: string, v: Record<string, unknown> | null): string {
  if (!v) return "—";
  if (kind === "exit_mfe") {
    const k = v.active_k ?? v.k;
    return `k ${num(k, 3)} · TP1 ${v.tp1_atr != null ? `${num(v.tp1_atr, 2)}×ATR` : "kural"}`;
  }
  if (kind === "meta_label") return v.present ? `model ${String(v.trained_at || "").slice(0, 10)} (n=${v.n ?? "—"})` : "model yok";
  return "—";
}

const ROWS: { key: keyof Metrics; label: string; fmt: (v: number | null) => string; better: boolean }[] = [
  { key: "n", label: "Kapanan işlem", fmt: (v) => num(v, 0), better: true },
  { key: "win_rate_pct", label: "İsabet %", fmt: (v) => (v == null ? "—" : `%${num(v, 1)}`), better: true },
  { key: "avg_net_pnl_pct", label: "Ort. net PnL %", fmt: (v) => signed(v, 3, "%"), better: true },
  { key: "total_net_pnl_try", label: "Toplam net PnL", fmt: (v) => formatSignedTL(v), better: true },
  { key: "avg_mfe_capture_pct", label: "Ort. MFE yakalama", fmt: (v) => (v == null ? "—" : `%${num(v, 1)}`), better: true },
  { key: "max_drawdown_try", label: "Maks. düşüş (TL)", fmt: (v) => num(v, 2), better: false },
];

function RunImpact({ run, minSamples }: { run: ImpactRun; minSamples: number }) {
  const sig = run.significance;
  return (
    <section className="card p-4 rounded-xl border border-bunker-800 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="eyebrow text-neon-green">
            #{run.id} · {run.kind_label}
          </p>
          <p className="font-mono text-xs text-bunker-muted mt-1">
            Uygulandı <span className="text-white">{fmtDateTime(run.applied_at)}</span>
            {run.rolled_back_at ? <> · geri alındı <span className="text-orange-300">{fmtDateTime(run.rolled_back_at)}</span></> : null}
            {run.applied ? <span className="text-neon-green"> · ● ETKİN</span> : null}
          </p>
          <p className="font-mono text-[11px] text-bunker-muted">
            Önce: <span className="text-white">{valueSummary(run.kind, run.before_values)}</span> → Sonra:{" "}
            <span className="text-white">{valueSummary(run.kind, run.after_values)}</span>
          </p>
        </div>
        <span className={`rounded-full border px-3 py-1 font-mono text-xs font-bold ${VERDICT_STYLE[sig.verdict] ?? "border-bunker-700 text-bunker-muted"}`}>
          {sig.verdict.toLocaleUpperCase("tr-TR")}
        </span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full font-mono text-xs tabular-nums">
          <thead>
            <tr className="text-bunker-muted text-left border-b border-bunker-800">
              <th className="py-1 pr-3 font-normal">Metrik</th>
              <th className="py-1 pr-3 font-normal">Önce</th>
              <th className="py-1 pr-3 font-normal">Sonra</th>
              <th className="py-1 font-normal">Fark</th>
            </tr>
          </thead>
          <tbody>
            {ROWS.map((row) => {
              const d = row.key === "n" ? run.after.n - run.before.n : (run.diff[row.key] as number | null | undefined);
              return (
                <tr key={row.key} className="border-b border-bunker-800/50">
                  <td className="py-1 pr-3 text-bunker-muted">{row.label}</td>
                  <td className="py-1 pr-3 text-white">{row.fmt(run.before[row.key] as number | null)}</td>
                  <td className="py-1 pr-3 text-white">{row.fmt(run.after[row.key] as number | null)}</td>
                  <td className={`py-1 ${row.key === "n" ? "text-bunker-muted" : tone(d, row.better)}`}>
                    {row.key === "n" ? signed(d, 0) : signed(d ?? null, row.key === "avg_net_pnl_pct" ? 3 : 2)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="font-mono text-[11px] text-bunker-muted space-y-0.5">
        <p>
          Ort. net % farkı: <span className={tone(sig.diff_mean)}>{signed(sig.diff_mean, 3, "%")}</span>
          {" · "}Welch p: <span className="text-white">{num(sig.p_value, 4)}</span>
          {" · "}Bootstrap %95 GA: <span className="text-white">[{signed(sig.ci_low, 3)} ; {signed(sig.ci_high, 3)}]</span>
        </p>
        <p>
          Pencere: {fmtDateTime(run.window.before_since)} → {fmtDateTime(run.window.after_until)}
          {run.window.mode === "trades" ? ` · her iki yanda en çok ${run.window.n_trades} işlem` : ` · ±${run.window.days} gün`}
          {!run.window.after_complete && <span className="text-yellow-300"> · sonra penceresi henüz dolmadı</span>}
        </p>
        {(run.before.insufficient || run.after.insufficient) && (
          <p className="text-yellow-300">⚠ Örneklem yetersiz: anlamlı karar için her iki yanda en az {minSamples} kapanmış işlem gerekir.</p>
        )}
        {run.confounded_by.length > 0 && (
          <p className="text-orange-300">
            ⚠ Aynı pencerede başka kalibrasyon da uygulandı (#{run.confounded_by.join(", #")}); fark tek nedene bağlanamaz.
          </p>
        )}
      </div>
    </section>
  );
}

export default function CalibrationImpactTab() {
  const [mode, setMode] = useState<"days" | "trades">("days");
  const [windowDays, setWindowDays] = useState(7);
  const [nTrades, setNTrades] = useState(50);
  const [data, setData] = useState<ImpactResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const qs = mode === "days" ? `window_days=${windowDays}` : `n_trades=${nTrades}`;
    apiRequest(`${API_BASE}/api/calibration/impact?${qs}`)
      .then(async (res) => {
        const body = await res.json();
        if (!res.ok) throw new Error(body?.detail || "Kalibrasyon etkisi alınamadı");
        if (active) {
          setData(body as ImpactResponse);
          setError(null);
        }
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Kalibrasyon etkisi alınamadı");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mode, windowDays, nTrades]);

  return (
    <div className="space-y-4">
      <div className="card bg-bunker-950 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow text-neon-green">KALİBRASYON ETKİSİ · ÖNCE / SONRA</p>
          <h2 className="font-mono text-lg font-bold text-white mt-0.5">📐 Kalibrasyon Etkisi</h2>
          <p className="text-xs text-bunker-muted mt-1 max-w-2xl">
            Ayarlar → 🎯 Kalibrasyon sekmesinden uygulanan her kalibrasyon için, uygulama anından önceki ve sonraki eşit
            pencerede kapanan otonom paper işlemleri karşılaştırılır. Fark Welch t-testi ve bootstrap güven aralığıyla sınanır.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
          <select
            aria-label="Pencere türü"
            value={mode}
            onChange={(e) => setMode(e.target.value as "days" | "trades")}
            className="rounded-xl border border-bunker-700 bg-bunker-900 px-2.5 py-1 text-white"
          >
            <option value="days">Gün penceresi</option>
            <option value="trades">İşlem sayısı</option>
          </select>
          {mode === "days" ? (
            <select
              aria-label="Gün"
              value={windowDays}
              onChange={(e) => setWindowDays(Number(e.target.value))}
              className="rounded-xl border border-bunker-700 bg-bunker-900 px-2.5 py-1 text-white"
            >
              {[1, 3, 7, 14, 30].map((d) => (
                <option key={d} value={d}>±{d} gün</option>
              ))}
            </select>
          ) : (
            <select
              aria-label="İşlem sayısı"
              value={nTrades}
              onChange={(e) => setNTrades(Number(e.target.value))}
              className="rounded-xl border border-bunker-700 bg-bunker-900 px-2.5 py-1 text-white"
            >
              {[30, 50, 100, 200].map((n) => (
                <option key={n} value={n}>{n} işlem</option>
              ))}
            </select>
          )}
        </div>
      </div>

      {loading && <p role="status" className="py-8 text-center font-mono text-xs text-bunker-muted">Kalibrasyon etkisi yükleniyor…</p>}
      {error && (
        <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red font-mono">
          {error}
        </div>
      )}
      {data && data.runs.length === 0 && (
        <div className="card p-4 font-mono text-xs text-bunker-muted">
          Henüz uygulanmış kalibrasyon yok. Ayarlar → 🎯 Kalibrasyon sekmesinden bir koşu çalıştırıp &quot;Uygula&quot;ya
          bastığınızda etkisi burada izlenir.
        </div>
      )}

      {data && data.runs.length > 0 && (
        <>
          <section className="card p-4 rounded-xl border border-bunker-800">
            <p className="eyebrow text-bunker-muted mb-2">ZAMAN ÇİZELGESİ</p>
            <ol className="space-y-1 font-mono text-xs">
              {[...data.runs].sort((a, b) => a.applied_at - b.applied_at).map((r) => (
                <li key={r.id} className="flex flex-wrap items-center gap-2">
                  <span className={`inline-block w-2 h-2 rounded-full ${r.applied ? "bg-neon-green" : r.rolled_back_at ? "bg-orange-400" : "bg-bunker-700"}`} />
                  <span className="text-white">{fmtDateTime(r.applied_at)}</span>
                  <span className="text-bunker-muted">#{r.id} {r.kind_label}</span>
                  <span className="text-bunker-muted">{valueSummary(r.kind, r.after_values)}</span>
                  {r.rolled_back_at ? <span className="text-orange-300">↩ {fmtDateTime(r.rolled_back_at)}</span> : null}
                </li>
              ))}
            </ol>
          </section>
          {data.runs.map((run) => (
            <RunImpact key={run.id} run={run} minSamples={data.min_samples} />
          ))}
        </>
      )}
    </div>
  );
}
