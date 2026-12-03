"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime } from "../lib/format";

type EmbeddingModel = {
  id: number;
  name: string;
  dimensions: number | null;
  enabled: boolean;
  provider_id: number;
  provider_name: string;
  provider_base_url?: string;
  provider_enabled: boolean;
  is_voyage?: boolean;
};

type TokenUsage = {
  total_tokens: number;
  requests: number;
  reset_at: number | null;
  updated_at: number | null;
  imported_at?: number | null;
  is_voyage: boolean;
  free_quota_tokens: number | null;
  remaining_estimated_tokens: number | null;
  dashboard_url: string | null;
};

type OverviewItem = {
  id?: number;
  source: "trade" | "signal";
  source_type?: string;
  source_id?: string | null;
  symbol?: string | null;
  strategy?: string | null;
  ts?: number | null;
  status: string;
  attempts?: number;
  error?: string | null;
  summary?: string | null;
};

type OverviewData = {
  enabled: boolean;
  db_error?: string | null;
  models: EmbeddingModel[];
  selected_model_id: number | null;
  token_usage?: TokenUsage;
  counts: {
    trades_total: number;
    trades_embedded: number;
    signals_total: number;
    signals_embedded: number;
    documents: number;
    ready: number;
  };
  jobs: {
    pending: number;
    queued: number;
    processing: number;
    completed: number;
    failed: number;
    active: number;
    last_error: string | null;
  };
  progress: {
    total_sources: number;
    total_embedded: number;
    total_missing: number;
    percent: number;
    active: boolean;
  };
  worker: {
    queued?: number;
    processed?: number;
    failed?: number;
    pending?: number;
    batch_size?: number;
    concurrency?: number;
    running?: boolean;
    last_error?: string | null;
  };
  backfill: {
    status: string;
    queued: number;
    total_candidates?: number;
    model_id?: number | null;
    message?: string | null;
  };
  items: OverviewItem[];
  items_total: number;
  limit: number;
  offset: number;
};

type TabKey = "missing" | "ready" | "jobs";
type SourceFilter = "all" | "trade" | "signal";
type BackfillScope = "trades_only" | "signals_30d" | "all";

const PAGE_SIZE = 50;

export default function EmbeddingsPage() {
  const [data, setData] = useState<OverviewData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [selectedModelId, setSelectedModelId] = useState<string>("");
  const [scope, setScope] = useState<BackfillScope>("trades_only");
  const [tab, setTab] = useState<TabKey>("missing");
  const [source, setSource] = useState<SourceFilter>("all");
  const [offset, setOffset] = useState(0);
  const [starting, setStarting] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [clearingQueue, setClearingQueue] = useState(false);
  const [clearingFailed, setClearingFailed] = useState(false);
  const [resettingUsage, setResettingUsage] = useState(false);
  const [importingCsv, setImportingCsv] = useState(false);
  const csvInputRef = useRef<HTMLInputElement | null>(null);

  const loadOverview = useCallback(async (opts?: { silent?: boolean }) => {
    if (!opts?.silent) setError(null);
    try {
      const params = new URLSearchParams({
        tab,
        source,
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (selectedModelId) params.set("model_id", selectedModelId);
      const res = await apiRequest(`${API_BASE}/api/memory/embeddings/overview?${params.toString()}`, {
        cache: "no-store",
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Embedding durumu alınamadı");
      setData(body as OverviewData);
      const modelList: EmbeddingModel[] = Array.isArray(body?.models) ? body.models : [];
      if (modelList.length > 0) {
        const exists = selectedModelId && modelList.some((m) => String(m.id) === selectedModelId);
        if (!exists) {
          setSelectedModelId(String(body?.selected_model_id ?? modelList[0].id));
        }
      }
    } catch (err) {
      if (!opts?.silent) {
        setError(err instanceof Error ? err.message : "Embedding durumu alınamadı");
      }
    } finally {
      setLoading(false);
    }
  }, [tab, source, offset, selectedModelId]);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  const isActive = Boolean(data?.progress?.active);
  useEffect(() => {
    const ms = isActive ? 2500 : 12000;
    const timer = window.setInterval(() => {
      void loadOverview({ silent: true });
    }, ms);
    return () => window.clearInterval(timer);
  }, [isActive, loadOverview]);

  const startMissingBackfill = async () => {
    if (!selectedModelId) return;
    setStarting(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/memory/backfill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model_id: Number(selectedModelId), only_missing: true, scope }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Embedding backfill başlatılamadı");
      setNotice(body?.message || "Yapılmamış kayıtlar arka planda kuyruğa alınıyor.");
      await loadOverview({ silent: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Embedding backfill başlatılamadı");
    } finally {
      setStarting(false);
    }
  };

  const retryFailed = async () => {
    const failedCount = data?.jobs?.failed ?? 0;
    const msg =
      failedCount > 1000
        ? `${failedCount.toLocaleString("tr-TR")} adet hatalı iş tekrar kuyruğa alınacak. Eski/gereksiz hataları silmek için 'HATALILARI TEMİZLE' kullanabilirsiniz. Yine de tekrar denensin mi?`
        : `${failedCount} hatalı iş tekrar kuyruğa alınsın mı?`;
    if (!window.confirm(msg)) return;
    setRetrying(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/memory/embeddings/retry-failed`, { method: "POST" });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Hatalı işler yeniden başlatılamadı");
      setNotice(`${body?.retried ?? 0} hatalı iş yeniden kuyruğa alındı.`);
      await loadOverview({ silent: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Hatalı işler yeniden başlatılamadı");
    } finally {
      setRetrying(false);
    }
  };

  const clearQueue = async () => {
    if (!window.confirm("Bekleyen embedding kuyruğu durdurulup temizlensin mi? Tamamlanmış embedding'ler silinmez.")) return;
    setClearingQueue(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/memory/embeddings/clear-queue`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ include_failed: false }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Kuyruk temizlenemedi");
      setNotice(`Kuyruk durduruldu · ${body?.cleared_queue ?? 0} bekleyen iş temizlendi.`);
      await loadOverview({ silent: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kuyruk temizlenemedi");
    } finally {
      setClearingQueue(false);
    }
  };

  const clearFailed = async () => {
    if (!window.confirm("Tüm hatalı (failed) job kayıtları listeden temizlensin mi?")) return;
    setClearingFailed(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/memory/embeddings/clear-failed`, { method: "POST" });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Hatalı kayıtlar temizlenemedi");
      setNotice(`${body?.deleted ?? 0} hatalı iş kaydı temizlendi.`);
      await loadOverview({ silent: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Hatalı kayıtlar temizlenemedi");
    } finally {
      setClearingFailed(false);
    }
  };

  const resetUsage = async () => {
    if (!window.confirm("Uygulama içi embedding token sayacı sıfırlansın mı?")) return;
    setResettingUsage(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest(`${API_BASE}/api/memory/embeddings/usage/reset`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model_id: selectedModelId ? Number(selectedModelId) : null }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Token sayacı sıfırlanamadı");
      setNotice("Uygulama içi token sayacı sıfırlandı.");
      await loadOverview({ silent: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Token sayacı sıfırlanamadı");
    } finally {
      setResettingUsage(false);
    }
  };

  const onCsvSelected = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setImportingCsv(true);
    setError(null);
    setNotice(null);
    try {
      const csvText = await file.text();
      const res = await apiRequest(`${API_BASE}/api/memory/embeddings/usage/import-csv`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ csv_text: csvText }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body?.detail || "Voyage CSV içe aktarılamadı");
      const matchedEntries = Object.entries(body?.matched || {}) as Array<[string, { total_tokens?: number }]>;
      const unmatchedNames = Object.keys(body?.unmatched || {});
      const matchedText =
        matchedEntries.length > 0
          ? matchedEntries
              .map(([name, info]) => `${name}: ${Number(info?.total_tokens ?? 0).toLocaleString("tr-TR")} token`)
              .join(" · ")
          : "yok";
      setNotice(
        `CSV yüklendi (${body?.rows_parsed ?? 0} satır) · Güncellenen: ${matchedText}${
          unmatchedNames.length ? ` · Sistemde ekli olmayan: ${unmatchedNames.join(", ")}` : ""
        }`,
      );
      await loadOverview();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Voyage CSV içe aktarılamadı");
    } finally {
      setImportingCsv(false);
    }
  };

  const progress = data?.progress ?? {
    total_sources: 0,
    total_embedded: 0,
    total_missing: 0,
    percent: 0,
    active: false,
  };
  const counts = data?.counts ?? {
    trades_total: 0,
    trades_embedded: 0,
    signals_total: 0,
    signals_embedded: 0,
    documents: 0,
    ready: 0,
  };
  const jobs = data?.jobs ?? {
    pending: 0,
    queued: 0,
    processing: 0,
    completed: 0,
    failed: 0,
    active: 0,
    last_error: null,
  };
  const models = data?.models ?? [];
  const items = data?.items ?? [];
  const itemsTotal = data?.items_total ?? 0;
  const totalPages = Math.max(1, Math.ceil(itemsTotal / PAGE_SIZE));
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;
  const pctClamped = Math.max(0, Math.min(100, Number(progress.percent || 0)));
  const tokenUsage = data?.token_usage;
  const quotaPct =
    tokenUsage?.is_voyage && tokenUsage.free_quota_tokens
      ? Math.min(100, Math.max(0, (tokenUsage.total_tokens / tokenUsage.free_quota_tokens) * 100))
      : 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow text-purple-300">PGVECTOR MEMORY</p>
          <h1 className="text-xl font-bold text-white font-mono">EMBEDDING YÖNETİMİ &amp; BACKFILL</h1>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/settings?tab=llm"
            className="px-3 py-2 rounded-lg border border-bunker-700 text-bunker-muted hover:text-white font-mono text-xs transition-colors"
          >
            ← LLM Ayarları
          </Link>
          <button
            type="button"
            onClick={() => void loadOverview()}
            className="px-3 py-2 rounded-lg border border-bunker-700 text-white hover:border-bunker-500 font-mono text-xs active:scale-[0.97] transition-transform"
          >
            YENİLE
          </button>
        </div>
      </div>

      {data && !data.enabled && (
        <div role="alert" className="card border-yellow-400/40 bg-yellow-400/10 text-xs text-yellow-200">
          PostgreSQL memory backend aktif değil. Embedding yönetimi için PostgreSQL bağlantısı gerekir.
        </div>
      )}

      {data?.db_error && (
        <div role="alert" className="card border-yellow-400/40 bg-yellow-400/10 text-xs text-yellow-200 break-all">
          Veritabanı sorgu uyarısı: {data.db_error}
        </div>
      )}

      {error && (
        <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red">
          {error}
        </div>
      )}

      {notice && (
        <div role="status" className="card border-neon-green/40 bg-neon-green/10 text-xs text-neon-green">
          {notice}
        </div>
      )}

      {/* Model seçimi, kapsam ve başlatma kontrolleri */}
      <div className="card bg-bunker-950 space-y-3">
        <div className="grid md:grid-cols-2 gap-3">
          <div className="min-w-0">
            <label htmlFor="emb-model-select" className="block eyebrow mb-2">
              HEDEF EMBEDDING MODELİ
            </label>
            <select
              id="emb-model-select"
              value={selectedModelId}
              onChange={(e) => {
                setSelectedModelId(e.target.value);
                setOffset(0);
              }}
              className="input w-full"
            >
              {models.length === 0 && <option value="">Kayıtlı embedding modeli yok</option>}
              {models.map((m) => (
                <option key={m.id} value={String(m.id)}>
                  {m.name} ({m.dimensions ?? "?"} dim · {m.provider_name}
                  {m.enabled && m.provider_enabled ? "" : " · PASİF"})
                </option>
              ))}
            </select>
          </div>
          <div className="min-w-0">
            <label htmlFor="emb-scope-select" className="block eyebrow mb-2">
              BACKFILL KAPSAMI
            </label>
            <select
              id="emb-scope-select"
              value={scope}
              onChange={(e) => setScope(e.target.value as BackfillScope)}
              className="input w-full"
            >
              <option value="trades_only">Sadece İşlemler (önerilen · hızlı)</option>
              <option value="signals_30d">İşlemler + Son 30 Gün Sinyalleri</option>
              <option value="all">Tümü (İşlemler + Tüm Sinyaller)</option>
            </select>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => void startMissingBackfill()}
            disabled={
              starting ||
              !selectedModelId ||
              (progress.total_missing === 0 && !progress.active) ||
              data?.backfill?.status === "running"
            }
            className="px-4 py-2.5 rounded-lg border border-purple-400/60 bg-purple-400/15 text-purple-200 hover:bg-purple-400/25 font-mono text-xs font-semibold disabled:opacity-40 disabled:cursor-not-allowed active:scale-[0.97] transition-transform"
          >
            {starting || data?.backfill?.status === "running"
              ? "KUYRUĞA ALINIYOR..."
              : scope === "trades_only"
              ? `YAPILMAMIŞLARI BAŞLAT (İşlemler: ${Math.max(0, (data?.counts?.trades_total ?? 0) - (data?.counts?.trades_embedded ?? 0))})`
              : scope === "signals_30d"
              ? "YAPILMAMIŞLARI BAŞLAT (Son 30g)"
              : `YAPILMAMIŞLARI BAŞLAT (${progress.total_missing})`}
          </button>
          {(jobs.active > 0 || data?.backfill?.status === "running") && (
            <button
              type="button"
              onClick={() => void clearQueue()}
              disabled={clearingQueue}
              className="px-4 py-2.5 rounded-lg border border-neon-red/50 bg-neon-red/10 text-neon-red hover:bg-neon-red/20 font-mono text-xs disabled:opacity-40 active:scale-[0.97] transition-transform"
            >
              {clearingQueue ? "TEMİZLENİYOR..." : `KUYRUĞU DURDUR & TEMİZLE (${jobs.active})`}
            </button>
          )}
          {jobs.failed > 0 && (
            <>
              <button
                type="button"
                onClick={() => void clearFailed()}
                disabled={clearingFailed}
                className="px-4 py-2.5 rounded-lg border border-bunker-700 text-bunker-muted hover:text-white hover:border-bunker-500 font-mono text-xs disabled:opacity-40 active:scale-[0.97] transition-transform"
              >
                {clearingFailed ? "TEMİZLENİYOR..." : `HATALILARI TEMİZLE (${jobs.failed})`}
              </button>
              <button
                type="button"
                onClick={() => void retryFailed()}
                disabled={retrying}
                className="px-4 py-2.5 rounded-lg border border-yellow-400/60 bg-yellow-400/10 text-yellow-300 hover:bg-yellow-400/20 font-mono text-xs disabled:opacity-40 active:scale-[0.97] transition-transform"
              >
                {retrying ? "DENENİYOR..." : `HATALILARI TEKRAR DENE (${jobs.failed})`}
              </button>
            </>
          )}
        </div>
      </div>

      {/* Kalıcı ilerleme çubuğu */}
      <div className="card bg-bunker-950 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="eyebrow">İLERLEME DURUMU</span>
            {progress.active ? (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-neon-green/40 bg-neon-green/10 px-2.5 py-0.5 font-mono text-[11px] text-neon-green">
                <span className="h-2 w-2 rounded-full bg-neon-green animate-pulse" aria-hidden="true" />
                ARKA PLANDA İŞLENİYOR
              </span>
            ) : (
              <span className="rounded-full border border-bunker-700 px-2.5 py-0.5 font-mono text-[11px] text-bunker-muted">
                BEKLEMEDE
              </span>
            )}
          </div>
          <p className="font-mono text-sm font-bold text-white tabular-nums">
            %{pctClamped.toFixed(1)} ({progress.total_embedded} / {progress.total_sources})
          </p>
        </div>

        <div
          role="progressbar"
          aria-label="Embedding ilerlemesi"
          aria-valuenow={Math.round(pctClamped)}
          aria-valuemin={0}
          aria-valuemax={100}
          className="h-3 w-full overflow-hidden rounded-full bg-bunker-900 border border-bunker-800"
        >
          <div
            className="h-full rounded-full bg-gradient-to-r from-purple-400 to-neon-green transition-[width] duration-300 ease-out"
            style={{ width: `${pctClamped}%` }}
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-bunker-muted font-mono tabular-nums">
          <span>
            Kuyrukta: {jobs.pending + jobs.queued} · İşleniyor: {jobs.processing} · Batch:{" "}
            {data?.worker?.batch_size ?? 128} · Paralel: {data?.worker?.concurrency ?? 1} · Worker:{" "}
            {data?.worker?.running ? "aktif" : "durgun"}
          </span>
          <span>Sayfa kapatılsa bile arka planda devam eder (PostgreSQL kalıcı kuyruk)</span>
        </div>

        {data?.backfill?.message && (
          <p className="text-xs text-purple-300 font-mono">{data.backfill.message}</p>
        )}

        {(jobs.last_error || data?.worker?.last_error) && (
          <p className="text-xs text-neon-red font-mono break-all">
            Son hata: {jobs.last_error || data?.worker?.last_error}
          </p>
        )}
      </div>

      {/* Token kullanımı ve Voyage Free Kota takibi */}
      <div className="card bg-bunker-950 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <span className="eyebrow text-sky-300">TOKEN KULLANIMI &amp; FREE KOTA</span>
            <p className="text-xs text-bunker-muted mt-1">
              Bu sayaç yalnızca bu uygulamanın yaptığı embedding isteklerinden dönen{" "}
              <code className="text-white">usage.total_tokens</code> değerlerini toplar; kesin bakiye için Voyage
              Dashboard&apos;a bakın.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={csvInputRef}
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => void onCsvSelected(e)}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => csvInputRef.current?.click()}
              disabled={importingCsv}
              className="px-3 py-1.5 rounded-lg border border-purple-400/50 text-purple-200 hover:bg-purple-400/10 font-mono text-xs disabled:opacity-40 active:scale-[0.97] transition-transform"
            >
              {importingCsv ? "YÜKLENİYOR..." : "Voyage CSV Yükle"}
            </button>
            {tokenUsage?.dashboard_url && (
              <a
                href={tokenUsage.dashboard_url}
                target="_blank"
                rel="noopener noreferrer"
                className="px-3 py-1.5 rounded-lg border border-sky-400/50 text-sky-300 hover:bg-sky-400/10 font-mono text-xs transition-colors"
              >
                Voyage Dashboard ↗
              </a>
            )}
            <button
              type="button"
              onClick={() => void resetUsage()}
              disabled={resettingUsage}
              className="px-3 py-1.5 rounded-lg border border-bunker-700 text-bunker-muted hover:text-white hover:border-bunker-500 font-mono text-xs disabled:opacity-40 active:scale-[0.97] transition-transform"
            >
              {resettingUsage ? "SIFIRLANIYOR..." : "SAYACI SIFIRLA"}
            </button>
          </div>
        </div>

        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 font-mono tabular-nums">
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[11px] text-bunker-muted">HARCANAN TOKEN</p>
            <p className="text-lg font-bold text-white mt-0.5">
              {(tokenUsage?.total_tokens ?? 0).toLocaleString("tr-TR")}
            </p>
          </div>
          <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3">
            <p className="text-[11px] text-bunker-muted">İSTEK SAYISI</p>
            <p className="text-lg font-bold text-white mt-0.5">
              {(tokenUsage?.requests ?? 0).toLocaleString("tr-TR")}
            </p>
          </div>
          {tokenUsage?.is_voyage && tokenUsage.free_quota_tokens ? (
            <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3 col-span-2">
              <div className="flex items-center justify-between gap-2 text-[11px] text-bunker-muted">
                <span>TAHMİNİ KALAN FREE KOTA (200M)</span>
                <span className="text-neon-green font-semibold">
                  {(tokenUsage.remaining_estimated_tokens ?? 0).toLocaleString("tr-TR")} /{" "}
                  {tokenUsage.free_quota_tokens.toLocaleString("tr-TR")}
                </span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-bunker-950 border border-bunker-800 mt-2">
                <div
                  className="h-full rounded-full bg-sky-400 transition-[width] duration-300 ease-out"
                  style={{ width: `${quotaPct.toFixed(2)}%` }}
                />
              </div>
              <p className="text-[11px] text-bunker-muted mt-1.5">
                Son sıfırlama: {tokenUsage.reset_at ? fmtDateTime(tokenUsage.reset_at) : "—"}
                {tokenUsage.imported_at ? ` · Son CSV: ${fmtDateTime(tokenUsage.imported_at)}` : ""}
              </p>
            </div>
          ) : (
            <div className="rounded-lg border border-bunker-800 bg-bunker-900/50 p-3 col-span-2">
              <p className="text-[11px] text-bunker-muted">SON SIFIRLAMA</p>
              <p className="text-sm font-semibold text-white mt-1">
                {tokenUsage?.reset_at ? fmtDateTime(tokenUsage.reset_at) : "Henüz sıfırlanmadı"}
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Özet KPI kartları */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 tabular-nums">
        <div className="card bg-bunker-950">
          <p className="eyebrow">YAPILMIŞ</p>
          <p className="text-2xl font-bold font-mono text-neon-green mt-1">{progress.total_embedded}</p>
          <p className="text-xs text-bunker-muted mt-1">
            İşlem: {counts.trades_embedded}/{counts.trades_total} · Sinyal: {counts.signals_embedded}/
            {counts.signals_total}
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="eyebrow">YAPILMAMIŞ</p>
          <p className="text-2xl font-bold font-mono text-yellow-300 mt-1">{progress.total_missing}</p>
          <p className="text-xs text-bunker-muted mt-1">
            İşlem: {Math.max(0, counts.trades_total - counts.trades_embedded)} · Sinyal:{" "}
            {Math.max(0, counts.signals_total - counts.signals_embedded)}
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="eyebrow">KUYRUK / İŞLENEN</p>
          <p className="text-2xl font-bold font-mono text-purple-300 mt-1">{jobs.active}</p>
          <p className="text-xs text-bunker-muted mt-1">
            Bekleyen: {jobs.pending + jobs.queued} · Aktif: {jobs.processing}
          </p>
        </div>
        <div className="card bg-bunker-950">
          <p className="eyebrow">HATALI</p>
          <p className={`text-2xl font-bold font-mono mt-1 ${jobs.failed > 0 ? "text-neon-red" : "text-white"}`}>
            {jobs.failed}
          </p>
          <p className="text-xs text-bunker-muted mt-1">Tamamlanan iş: {jobs.completed}</p>
        </div>
      </div>

      {/* Sekmeler ve filtreler */}
      <div className="card bg-bunker-950 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-bunker-800 pb-3">
          <div className="flex flex-wrap gap-2">
            {(
              [
                ["missing", `Yapılmamışlar (${progress.total_missing})`],
                ["ready", `Yapılmışlar (${progress.total_embedded})`],
                ["jobs", `Kuyruk / Hatalı (${jobs.active + jobs.failed})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => {
                  setTab(key);
                  setOffset(0);
                }}
                className={`px-3 py-1.5 rounded-lg border font-mono text-xs transition-colors ${
                  tab === key
                    ? "border-purple-400/60 bg-purple-400/15 text-purple-200"
                    : "border-bunker-800 text-bunker-muted hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {tab !== "jobs" && (
            <div className="flex gap-1.5">
              {(
                [
                  ["all", "Tümü"],
                  ["trade", "İşlemler"],
                  ["signal", "Sinyaller"],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => {
                    setSource(key);
                    setOffset(0);
                  }}
                  className={`px-2.5 py-1 rounded border font-mono text-[11px] transition-colors ${
                    source === key
                      ? "border-sky-400/60 text-sky-300 bg-sky-400/10"
                      : "border-bunker-800 text-bunker-muted hover:text-white"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
        </div>

        {loading && !data ? (
          <p className="text-xs text-bunker-muted py-6 text-center font-mono">Yükleniyor...</p>
        ) : items.length === 0 ? (
          <p className="text-xs text-bunker-muted py-6 text-center font-mono">
            Bu görünümde kayıt bulunamadı.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono">
              <thead>
                <tr className="border-b border-bunker-800 text-bunker-muted">
                  <th className="py-2 pr-3">KAYNAK</th>
                  <th className="py-2 pr-3">SEMBOL</th>
                  <th className="py-2 pr-3">STRATEJİ</th>
                  <th className="py-2 pr-3">TARİH</th>
                  <th className="py-2 pr-3">DURUM</th>
                  <th className="py-2">DETAY</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bunker-900">
                {items.map((row, idx) => (
                  <tr key={`${row.source}-${row.source_id ?? row.id ?? idx}`} className="hover:bg-bunker-900/40">
                    <td className="py-2 pr-3 whitespace-nowrap">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] border ${
                          row.source === "trade"
                            ? "border-sky-400/40 text-sky-300"
                            : "border-purple-400/40 text-purple-300"
                        }`}
                      >
                        {row.source === "trade" ? "İŞLEM" : "SİNYAL"} #{row.source_id ?? row.id ?? "—"}
                      </span>
                    </td>
                    <td className="py-2 pr-3 text-white font-semibold whitespace-nowrap">
                      {row.symbol || "—"}
                    </td>
                    <td className="py-2 pr-3 text-bunker-muted whitespace-nowrap">{row.strategy || "—"}</td>
                    <td className="py-2 pr-3 text-bunker-muted whitespace-nowrap tabular-nums">
                      {row.ts ? fmtDateTime(row.ts) : "—"}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] border ${
                          row.status === "ready"
                            ? "border-neon-green/50 text-neon-green"
                            : row.status === "failed"
                              ? "border-neon-red/50 text-neon-red"
                              : row.status === "queued" || row.status === "pending" || row.status === "processing"
                                ? "border-purple-400/50 text-purple-300"
                                : "border-yellow-400/50 text-yellow-300"
                        }`}
                      >
                        {row.status === "ready"
                          ? "YAPILDI"
                          : row.status === "failed"
                            ? "HATALI"
                            : row.status === "processing"
                              ? "İŞLENİYOR"
                              : row.status === "queued" || row.status === "pending"
                                ? "KUYRUKTA"
                                : "YAPILMADI"}
                      </span>
                    </td>
                    <td className="py-2 text-bunker-muted max-w-xs truncate" title={row.error || row.summary || ""}>
                      {row.error || row.summary || "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {itemsTotal > PAGE_SIZE && (
          <div className="flex items-center justify-between pt-2 border-t border-bunker-800 text-xs font-mono tabular-nums">
            <span className="text-bunker-muted">
              Sayfa {currentPage} / {totalPages} · Toplam {itemsTotal}
            </span>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={offset === 0}
                onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                className="px-3 py-1 rounded border border-bunker-700 text-white disabled:opacity-40"
              >
                Önceki
              </button>
              <button
                type="button"
                disabled={offset + PAGE_SIZE >= itemsTotal}
                onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                className="px-3 py-1 rounded border border-bunker-700 text-white disabled:opacity-40"
              >
                Sonraki
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
