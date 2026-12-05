"use client";

import { useCallback, useEffect, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime } from "../lib/format";
import { useVisibleInterval } from "../lib/useVisibleInterval";

/**
 * Ayarlar → 🎯 Kalibrasyon (2026-12-05).
 * Üç betiği (çıkış kalibrasyonu, eşik doğrulama, sinyal filtre modeli) uygulama içinde
 * çalıştırır; sonuçlar `calibration_runs` tablosuna kaydedilir. Uygulama OTOMATİK DEĞİL:
 * yönetici "Uygula" ile canlıya alır, "Geri al" ile önceki duruma döner.
 * Etki ölçümü: Raporlar → 📐 Kalibrasyon Etkisi.
 */
type Kind = "exit_mfe" | "threshold" | "meta_label";
type RunStatus = "running" | "ok" | "rejected" | "error";

type Run = {
  id: number;
  kind: Kind;
  started_at: number;
  finished_at: number | null;
  status: RunStatus;
  params: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  before_values: Record<string, unknown> | null;
  after_values: Record<string, unknown> | null;
  applied: boolean;
  applied_at: number | null;
  rolled_back_at: number | null;
  n_samples: number | null;
  note: string | null;
  triggered_by: string | null;
};

type RunsResponse = {
  runs: Run[];
  running: Kind[];
  current: Partial<Record<Kind, LiveValues>>;
};

/** Koşu `result` alanının panelde okunan kısmı (tür başına farklı alanlar dolar). */
type RunResult = {
  global?: { k?: number; tp1_atr?: number };
  symbols?: Record<string, unknown>;
  walk_forward?: { oos_net_try?: number; oos_baseline_try?: number };
  per_threshold?: Array<{ threshold: number; n_oos_trades: number; oos_net_pnl: number; sharpe: number }>;
  recommended_threshold?: number;
  dsr?: number;
  pbo?: number;
  reason?: string | null;
  oos?: { precision?: number | null; net_all?: number; net_selected?: number } | null;
};

type LiveValues = { source?: string; active_k?: number; tp1_atr?: number | null; present?: boolean; mode?: string };

type FieldDef = { key: string; label: string; placeholder: string; hint?: string };

const CARDS: { kind: Kind; title: string; icon: string; desc: string; applicable: boolean; fields: FieldDef[] }[] = [
  {
    kind: "exit_mfe",
    title: "Çıkış kalibrasyonu",
    icon: "🎚️",
    desc: "Kapanmış otonom paper işlemlerin MFE/MAE dağılımından chandelier k ve TP1 (ATR katı) seçer (genişleyen pencere walk-forward). Dönem dışı net kâr bugünkü çıkışı geçmezse reddedilir.",
    applicable: true,
    fields: [
      { key: "folds", label: "Katman", placeholder: "4" },
      { key: "fraction", label: "TP1 satış payı", placeholder: "0.5" },
      { key: "cost_pct", label: "Maliyet %", placeholder: "0.25" },
      { key: "atr_default_pct", label: "Varsayılan ATR15 %", placeholder: "boş = atla", hint: "ATR kaydı olmayan işlemler için" },
    ],
  },
  {
    kind: "threshold",
    title: "Eşik doğrulama",
    icon: "📏",
    desc: "Bildirim/süper tarama skoru eşik ızgarasını sızıntısız walk-forward ile sınar; en iyi eşiğin Deflated Sharpe (DSR) ve aşırı uyum olasılığını (PBO) raporlar. Yalnız rapordur, hiçbir şeyi değiştirmez.",
    applicable: false,
    fields: [
      { key: "grid", label: "Izgara (başla:bitiş:adım)", placeholder: "60:95:5" },
      { key: "min_rows", label: "En az satır", placeholder: "50" },
    ],
  },
  {
    kind: "meta_label",
    title: "Sinyal filtre modeli",
    icon: "🧪",
    desc: "Giriş anı tarama özelliklerinden \"bu sinyale girilmeli mi?\" olasılığını öğrenen modeli eğitir (purged k-fold). Seçtiği işlemlerin dönem dışı net kârı tüm işlemlerinkini geçmezse reddedilir.",
    applicable: true,
    fields: [
      { key: "min_n", label: "En az örnek", placeholder: "300" },
      { key: "threshold", label: "Olasılık eşiği", placeholder: "boş = META_LABEL_MIN_PROB" },
      { key: "folds", label: "Katman", placeholder: "5" },
    ],
  },
];

const STATUS_STYLE: Record<RunStatus, string> = {
  running: "border-yellow-400/50 bg-yellow-400/10 text-yellow-300",
  ok: "border-neon-green/50 bg-neon-green/10 text-neon-green",
  rejected: "border-orange-400/50 bg-orange-400/10 text-orange-300",
  error: "border-neon-red/50 bg-neon-red/10 text-neon-red",
};
const STATUS_LABEL: Record<RunStatus, string> = {
  running: "SÜRÜYOR",
  ok: "BAŞARILI",
  rejected: "REDDEDİLDİ",
  error: "HATA",
};

function StatusBadge({ status }: { status: RunStatus }) {
  return (
    <span className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-bold ${STATUS_STYLE[status] ?? ""}`}>
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

const fmtNum = (v: unknown, digits = 3): string => {
  const n = Number(v);
  if (v == null || v === "" || !Number.isFinite(n)) return "—";
  return n.toLocaleString("tr-TR", { maximumFractionDigits: digits });
};

function ResultSummary({ run }: { run: Run }) {
  const r = (run.result || {}) as RunResult;
  if (run.status === "running") return <p className="text-bunker-muted">Hesaplanıyor…</p>;
  if (run.status === "error") return <p className="text-neon-red break-words">{run.note || "Hata"}</p>;
  if (run.kind === "exit_mfe") {
    const wf = r.walk_forward || {};
    return (
      <div className="space-y-0.5">
        <p>
          İşlem: <span className="text-white">{run.n_samples ?? "—"}</span>
          {" · "}k: <span className="text-white">{fmtNum(r.global?.k)}</span>
          {" · "}TP1 (ATR): <span className="text-white">{fmtNum(r.global?.tp1_atr)}</span>
          {" · "}Sembol: <span className="text-white">{Object.keys(r.symbols || {}).length}</span>
        </p>
        {wf.oos_net_try != null && (
          <p>
            Dönem dışı net: <span className="text-white">{fmtNum(wf.oos_net_try, 2)} TL</span>
            {" · "}Bugünkü çıkış: <span className="text-white">{fmtNum(wf.oos_baseline_try, 2)} TL</span>
          </p>
        )}
        {run.note && <p className="text-yellow-300">{run.note}</p>}
      </div>
    );
  }
  if (run.kind === "threshold") {
    if (run.status !== "ok") return <p className="text-yellow-300">{run.note || r.reason || "Reddedildi"}</p>;
    const per = r.per_threshold || [];
    return (
      <div className="space-y-1">
        <p>
          Satır: <span className="text-white">{run.n_samples}</span>
          {" · "}Önerilen eşik: <span className="text-neon-green font-bold">{fmtNum(r.recommended_threshold, 1)}</span>
          {" · "}DSR: <span className={Number(r.dsr) >= 0.95 ? "text-neon-green" : "text-yellow-300"}>{fmtNum(r.dsr)}</span>
          {" · "}PBO: <span className={Number(r.pbo) <= 0.2 ? "text-neon-green" : "text-yellow-300"}>{fmtNum(r.pbo)}</span>
        </p>
        <p className="text-[10px] text-bunker-muted">DSR ≥ 0,95 ve PBO ≤ 0,20 güvenilir kabul edilir. Eşik otomatik uygulanmaz.</p>
        {per.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-[11px] tabular-nums">
              <thead>
                <tr className="text-bunker-muted text-left">
                  <th className="pr-3 font-normal">Eşik</th>
                  <th className="pr-3 font-normal">n (OOS)</th>
                  <th className="pr-3 font-normal">Net %</th>
                  <th className="font-normal">Sharpe</th>
                </tr>
              </thead>
              <tbody>
                {per.map((p) => (
                  <tr key={p.threshold} className={p.threshold === r.recommended_threshold ? "text-neon-green" : "text-white"}>
                    <td className="pr-3">{fmtNum(p.threshold, 1)}</td>
                    <td className="pr-3">{p.n_oos_trades}</td>
                    <td className="pr-3">{fmtNum(p.oos_net_pnl, 2)}</td>
                    <td>{fmtNum(p.sharpe)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  }
  const oos = r.oos || {};
  return (
    <div className="space-y-0.5">
      <p>
        Örnek: <span className="text-white">{run.n_samples ?? "—"}</span>
        {r.oos && (
          <>
            {" · "}Seçilen isabet: <span className="text-white">{oos.precision != null ? `%${fmtNum(oos.precision * 100, 1)}` : "—"}</span>
            {" · "}Net tüm/seçilen: <span className="text-white">{fmtNum(oos.net_all, 2)} / {fmtNum(oos.net_selected, 2)}</span>
          </>
        )}
      </p>
      {run.note && <p className="text-yellow-300">{run.note}</p>}
    </div>
  );
}

function CurrentValues({ kind, values }: { kind: Kind; values?: LiveValues }) {
  if (!values) return null;
  const src = String(values.source || "");
  const srcLabel = src === "db" ? "uygulanmış koşu (DB)" : src === "file" ? "dosya (app/data)" : "varsayılan";
  if (kind === "exit_mfe") {
    return (
      <p>
        Canlı k: <span className="text-white">{fmtNum(values.active_k)}</span>
        {" · "}TP1 (ATR): <span className="text-white">{fmtNum(values.tp1_atr)}</span>
        {" · "}Kaynak: <span className="text-white">{srcLabel}</span>
      </p>
    );
  }
  if (kind === "meta_label") {
    return (
      <p>
        Model: <span className={values.present ? "text-neon-green" : "text-bunker-muted"}>{values.present ? "VAR" : "YOK"}</span>
        {" · "}Mod: <span className="text-white">{String(values.mode || "—")}</span>
        {" · "}Kaynak: <span className="text-white">{src === "none" ? "yok" : srcLabel}</span>
      </p>
    );
  }
  return null;
}

function CalibrationCard({
  card,
  runs,
  running,
  current,
  busy,
  onRun,
  onApply,
  onRollback,
}: {
  card: (typeof CARDS)[number];
  runs: Run[];
  running: boolean;
  current?: LiveValues;
  busy: boolean;
  onRun: (kind: Kind, params: Record<string, string>) => void;
  onApply: (run: Run) => void;
  onRollback: (run: Run) => void;
}) {
  const [params, setParams] = useState<Record<string, string>>({});
  const [showHistory, setShowHistory] = useState(false);
  const last = runs[0];
  const active = runs.find((r) => r.applied);

  return (
    <section className="card bg-bunker-950 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="eyebrow text-neon-green">{card.applicable ? "ÖNERİ → ONAY → CANLI" : "YALNIZ RAPOR"}</p>
          <h3 className="font-mono text-base font-bold text-white mt-0.5">
            {card.icon} {card.title}
          </h3>
        </div>
        {last && <StatusBadge status={last.status} />}
      </div>
      <p className="text-xs text-bunker-muted">{card.desc}</p>

      {card.applicable && (
        <div className="rounded-lg border border-bunker-800 bg-bunker-900/40 p-2 font-mono text-[11px] text-bunker-muted">
          <p className="eyebrow text-bunker-muted mb-0.5">ŞU AN CANLIDA</p>
          <CurrentValues kind={card.kind} values={current} />
          {active && (
            <p>
              Etkin koşu: <span className="text-white">#{active.id}</span> · uygulandı {fmtDateTime(active.applied_at)}
            </p>
          )}
        </div>
      )}

      <div className="grid grid-cols-2 gap-2">
        {card.fields.map((f) => (
          <label key={f.key} className="text-[11px] font-mono text-bunker-muted space-y-1">
            <span>{f.label}</span>
            <input
              className="input w-full text-xs"
              placeholder={f.placeholder}
              title={f.hint}
              value={params[f.key] ?? ""}
              onChange={(e) => setParams((p) => ({ ...p, [f.key]: e.target.value }))}
            />
          </label>
        ))}
      </div>

      <button
        type="button"
        disabled={running || busy}
        onClick={() => onRun(card.kind, params)}
        className="w-full px-3 py-2 border border-neon-green/40 text-neon-green rounded-lg font-mono text-xs font-bold disabled:opacity-40 disabled:cursor-not-allowed"
      >
        {running ? "ÇALIŞIYOR…" : "▶ ÇALIŞTIR"}
      </button>

      {last && (
        <div className="rounded-lg border border-bunker-800 p-2 font-mono text-[11px] text-bunker-muted space-y-1">
          <p className="eyebrow text-bunker-muted">
            SON KOŞU #{last.id} · {fmtDateTime(last.started_at)}
            {last.triggered_by ? ` · ${last.triggered_by}` : ""}
          </p>
          <ResultSummary run={last} />
          {card.applicable && (
            <div className="flex flex-wrap gap-2 pt-1">
              {last.status === "ok" && !last.applied && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onApply(last)}
                  className="px-3 py-1.5 border border-neon-green/50 bg-neon-green/10 text-neon-green rounded-lg text-xs font-bold disabled:opacity-40"
                >
                  ✓ Uygula
                </button>
              )}
              {active && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onRollback(active)}
                  className="px-3 py-1.5 border border-orange-400/50 bg-orange-400/10 text-orange-300 rounded-lg text-xs font-bold disabled:opacity-40"
                >
                  ↩ Geri al (#{active.id})
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {runs.length > 0 && (
        <div>
          <button
            type="button"
            onClick={() => setShowHistory((v) => !v)}
            className="font-mono text-[11px] text-bunker-muted hover:text-white"
            aria-expanded={showHistory}
          >
            {showHistory ? "▾" : "▸"} Koşu geçmişi ({runs.length})
          </button>
          {showHistory && (
            <ul className="mt-2 space-y-1 font-mono text-[11px] text-bunker-muted">
              {runs.map((r) => (
                <li key={r.id} className="flex flex-wrap items-center gap-2 border-b border-bunker-800/60 pb-1">
                  <span className="text-white">#{r.id}</span>
                  <StatusBadge status={r.status} />
                  <span>{fmtDateTime(r.started_at)}</span>
                  <span>n={r.n_samples ?? "—"}</span>
                  {r.applied && <span className="text-neon-green">● ETKİN</span>}
                  {r.applied_at && !r.applied && (
                    <span>uygulandı {fmtDateTime(r.applied_at)}{r.rolled_back_at ? ` · geri alındı ${fmtDateTime(r.rolled_back_at)}` : ""}</span>
                  )}
                  {card.applicable && r.status === "ok" && !r.applied && r.id !== last?.id && (
                    <button type="button" disabled={busy} onClick={() => onApply(r)} className="text-neon-green hover:underline disabled:opacity-40">
                      uygula
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

export default function CalibrationPanel() {
  const [data, setData] = useState<RunsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await apiRequest(`${API_BASE}/api/calibration/runs?limit=60`);
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Kalibrasyon koşuları alınamadı");
      setData(body as RunsResponse);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kalibrasyon koşuları alınamadı");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);
  const anyRunning = (data?.running?.length ?? 0) > 0 || (data?.runs ?? []).some((r) => r.status === "running");
  useVisibleInterval(load, anyRunning ? 3_000 : 30_000);

  const post = async (url: string, body?: unknown, okMsg?: string) => {
    setBusy(true);
    setMessage(null);
    try {
      const res = await apiRequest(`${API_BASE}${url}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(json?.detail || `İşlem başarısız (${res.status})`);
      setMessage(okMsg || "Tamam");
      await load();
    } catch (err) {
      setMessage(err instanceof Error ? `Hata: ${err.message}` : "Hata");
    } finally {
      setBusy(false);
    }
  };

  const onRun = (kind: Kind, params: Record<string, string>) => {
    const clean = Object.fromEntries(Object.entries(params).filter(([, v]) => v.trim() !== "").map(([k, v]) => [k, v.trim()]));
    void post("/api/calibration/run", { kind, params: clean }, "Koşu başlatıldı; sonuç birkaç saniye içinde görünecek.");
  };
  const onApply = (run: Run) => {
    if (!window.confirm(`#${run.id} numaralı kalibrasyon canlıya alınsın mı? Etkisi Raporlar → Kalibrasyon Etkisi'nde izlenir.`)) return;
    void post(`/api/calibration/runs/${run.id}/apply`, undefined, `#${run.id} uygulandı.`);
  };
  const onRollback = (run: Run) => {
    if (!window.confirm(`#${run.id} geri alınsın mı? Önceki uygulanan kalibrasyon (yoksa varsayılan) geri gelir.`)) return;
    void post(`/api/calibration/runs/${run.id}/rollback`, undefined, `#${run.id} geri alındı.`);
  };

  return (
    <div className="space-y-4">
      <div className="card bg-bunker-950">
        <p className="eyebrow text-neon-green">KALİBRASYON MERKEZİ</p>
        <h2 className="font-mono text-lg font-bold text-white mt-0.5">🎯 Kalibrasyon ve eşik doğrulama</h2>
        <p className="text-xs text-bunker-muted mt-1">
          Betikler kapanmış otonom paper işlemleri üzerinde sunucuda çalışır ve her koşu kayda geçer. Sonuçlar
          kendiliğinden uygulanmaz: &quot;Uygula&quot; ile canlıya alınır, &quot;Geri al&quot; ile önceki duruma dönülür.
          Uygulanan her kalibrasyonun öncesi/sonrası performansı <span className="text-white">Raporlar → 📐 Kalibrasyon Etkisi</span>{" "}
          sekmesinde ölçülür.
        </p>
      </div>
      {error && (
        <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red font-mono">
          {error}
        </div>
      )}
      {message && (
        <p role="status" className={`font-mono text-xs ${message.startsWith("Hata") ? "text-neon-red" : "text-neon-green"}`}>
          {message}
        </p>
      )}
      {!data && !error && <p role="status" className="text-sm text-bunker-muted">Kalibrasyon koşuları yükleniyor…</p>}
      {data && (
        <div className="grid gap-4 lg:grid-cols-3">
          {CARDS.map((card) => (
            <CalibrationCard
              key={card.kind}
              card={card}
              runs={data.runs.filter((r) => r.kind === card.kind)}
              running={data.running.includes(card.kind)}
              current={data.current[card.kind]}
              busy={busy}
              onRun={onRun}
              onApply={onApply}
              onRollback={onRollback}
            />
          ))}
        </div>
      )}
    </div>
  );
}
