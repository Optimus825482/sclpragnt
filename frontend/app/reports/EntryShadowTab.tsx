"use client";

import { useEffect, useMemo, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatSignedTL } from "../lib/format";

/** Giriş filtresi (gölge) — backend /api/auto-paper/entry-shadow/summary (2026-12-06). */
type Band = "low" | "in" | "high" | "unknown";

type Bucket = {
  band: Band;
  confirm_pass: boolean | null;
  n: number;
  n_done: number;
  avg_ret_end_pct: number | null;
  avg_confirmed_ret_end_pct: number | null;
  avg_mfe_pct: number | null;
  avg_mae_pct: number | null;
  dead_rate: number | null;
  n_trades: number;
  trade_win_rate: number | null;
  trade_pnl_try: number | null;
  trade_avg_pnl_pct: number | null;
};

type RecentRow = {
  id: number;
  symbol: string;
  source: string | null;
  signal_ts: number;
  score: number | null;
  volume_ratio: number | null;
  band: Band;
  confirm_pass: boolean | null;
  decision: string | null;
  blocked: boolean;
  mfe_pct: number | null;
  mae_pct: number | null;
  ret_end_pct: number | null;
  confirmed_ret_end_pct: number | null;
  trade_pnl_try: number | null;
  trade_pnl_pct: number | null;
  exit_reason: string | null;
};

type Summary = {
  enabled: boolean;
  days: number;
  volume_mode: "off" | "shadow" | "enforce";
  confirm_mode?: "off" | "shadow" | "enforce";
  volume_ratio_min: number;
  volume_ratio_max: number;
  buckets: Bucket[];
  recent: RecentRow[];
};

type Agg = {
  n: number;
  nDone: number;
  dead: number;
  retSum: number;
  retN: number;
  trades: number;
  wins: number;
  pnl: number;
};

const EMPTY: Agg = { n: 0, nDone: 0, dead: 0, retSum: 0, retN: 0, trades: 0, wins: 0, pnl: 0 };

function addBucket(a: Agg, b: Bucket): Agg {
  return {
    n: a.n + b.n,
    nDone: a.nDone + b.n_done,
    dead: a.dead + (b.dead_rate ?? 0) * b.n_done,
    retSum: a.retSum + (b.avg_ret_end_pct ?? 0) * b.n_done,
    retN: a.retN + (b.avg_ret_end_pct != null ? b.n_done : 0),
    trades: a.trades + b.n_trades,
    wins: a.wins + (b.trade_win_rate ?? 0) * b.n_trades,
    pnl: a.pnl + (b.trade_pnl_try ?? 0),
  };
}

function pct(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const s = v.toFixed(digits).replace(".", ",");
  return v > 0 ? `+%${s}` : `%${s}`;
}

function tone(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v) || v === 0) return "text-white";
  return v > 0 ? "text-neon-green" : "text-neon-red";
}

const BAND_LABEL: Record<Band, string> = {
  low: "Düşük hacim (eler)",
  in: "Bant içi (geçer)",
  high: "Aşırı hacim (eler)",
  unknown: "Hacim bilinmiyor (geçer)",
};

function AggRow({ label, a, hint }: { label: string; a: Agg; hint?: string }) {
  const avgRet = a.retN ? a.retSum / a.retN : null;
  const deadRate = a.nDone ? (a.dead / a.nDone) * 100 : null;
  const winRate = a.trades ? (a.wins / a.trades) * 100 : null;
  return (
    <tr className="border-t border-bunker-800">
      <td className="py-2 pr-3 text-white">
        {label}
        {hint && <span className="block text-[10px] text-bunker-muted">{hint}</span>}
      </td>
      <td className="py-2 pr-3 text-right tabular-nums">{a.n}</td>
      <td className={`py-2 pr-3 text-right tabular-nums ${tone(avgRet)}`}>{pct(avgRet)}</td>
      <td className="py-2 pr-3 text-right tabular-nums">{deadRate == null ? "—" : `%${deadRate.toFixed(0)}`}</td>
      <td className="py-2 pr-3 text-right tabular-nums">{a.trades}</td>
      <td className="py-2 pr-3 text-right tabular-nums">{winRate == null ? "—" : `%${winRate.toFixed(0)}`}</td>
      <td className={`py-2 text-right tabular-nums ${tone(a.pnl)}`}>{a.trades ? formatSignedTL(a.pnl) : "—"}</td>
    </tr>
  );
}

export default function EntryShadowTab() {
  const [days, setDays] = useState(14);
  const [data, setData] = useState<Summary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    apiRequest(`${API_BASE}/api/auto-paper/entry-shadow/summary?days=${days}`, { cache: "no-store" })
      .then(async (res) => {
        const body = await res.json();
        if (!res.ok) throw new Error(body?.detail || "Giriş filtresi özeti alınamadı");
        if (active) setData(body as Summary);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Giriş filtresi özeti alınamadı");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [days]);

  const view = useMemo(() => {
    const byBand: Record<Band, Agg> = { low: EMPTY, in: EMPTY, high: EMPTY, unknown: EMPTY };
    let volPass = EMPTY;
    let volFail = EMPTY;
    let confYes = EMPTY;
    let confNo = EMPTY;
    let both = EMPTY;
    let all = EMPTY;
    let confRetSum = 0;
    let confRetN = 0;
    for (const b of data?.buckets ?? []) {
      all = addBucket(all, b);
      byBand[b.band] = addBucket(byBand[b.band] ?? EMPTY, b);
      const vp = b.band === "in" || b.band === "unknown";
      if (vp) volPass = addBucket(volPass, b);
      else volFail = addBucket(volFail, b);
      if (b.confirm_pass === true) {
        confYes = addBucket(confYes, b);
        if (vp) both = addBucket(both, b);
        if (b.avg_confirmed_ret_end_pct != null) {
          confRetSum += b.avg_confirmed_ret_end_pct * b.n_done;
          confRetN += b.n_done;
        }
      } else if (b.confirm_pass === false) confNo = addBucket(confNo, b);
    }
    return { byBand, volPass, volFail, confYes, confNo, both, all, confRet: confRetN ? confRetSum / confRetN : null };
  }, [data]);

  if (loading && !data) return <p role="status" className="py-8 text-center font-mono text-xs text-bunker-muted">Giriş filtresi yükleniyor…</p>;
  if (error) {
    return (
      <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red font-mono">
        {error}
      </div>
    );
  }
  if (!data) return null;

  const lo = data.volume_ratio_min.toString().replace(".", ",");
  const hi = data.volume_ratio_max > 0 ? data.volume_ratio_max.toString().replace(".", ",") : "∞";

  return (
    <div className="space-y-4">
      <div className="card bg-bunker-950 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow text-neon-green">
            {data.volume_mode === "enforce" || data.confirm_mode === "enforce" ? "CANLI FİLTRE · KAYIT SÜRÜYOR" : "GÖLGE KAYIT · GİRİŞİ DEĞİŞTİRMEZ"}
          </p>
          <h2 className="font-mono text-lg font-bold text-white mt-0.5">🛡 Giriş Filtresi</h2>
          <p className="text-xs text-bunker-muted mt-1">
            Her otonom giriş adayı için hacim bandı ({lo}–{hi}×) ve 1 dk teyit kaydı; sinyalden sonraki 15 dk fiyat yolu
            ve eşleşen gerçek işlemin sonucu.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`rounded-full border px-3 py-1 font-mono text-xs font-bold ${
              data.volume_mode === "enforce"
                ? "border-neon-green/50 bg-neon-green/10 text-neon-green"
                : data.volume_mode === "shadow"
                  ? "border-yellow-400/50 bg-yellow-400/10 text-yellow-300"
                  : "border-bunker-700 text-bunker-muted"
            }`}
          >
            HACİM: {data.volume_mode === "enforce" ? "ELER" : data.volume_mode === "shadow" ? "GÖLGE" : "KAPALI"}
          </span>
          <span
            className={`rounded-full border px-3 py-1 font-mono text-xs font-bold ${
              data.confirm_mode === "enforce"
                ? "border-neon-green/50 bg-neon-green/10 text-neon-green"
                : data.confirm_mode === "shadow"
                  ? "border-yellow-400/50 bg-yellow-400/10 text-yellow-300"
                  : "border-bunker-700 text-bunker-muted"
            }`}
          >
            TEYİT: {data.confirm_mode === "enforce" ? "ELER" : data.confirm_mode === "shadow" ? "GÖLGE" : "KAPALI"}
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

      {!data.enabled && (
        <p className="card text-xs font-mono text-yellow-300">Gölge kayıt kapalı (ENTRY_SHADOW_ENABLED=0).</p>
      )}

      <section className="card p-4 rounded-xl border border-bunker-800 overflow-x-auto">
        <p className="eyebrow text-neon-green mb-2">FİLTRE ELESEYDİ NE OLURDU?</p>
        <table className="w-full font-mono text-xs text-bunker-muted">
          <thead>
            <tr className="text-left text-[10px] uppercase">
              <th className="pb-2 pr-3">Grup</th>
              <th className="pb-2 pr-3 text-right">Aday</th>
              <th className="pb-2 pr-3 text-right">15 dk getiri</th>
              <th className="pb-2 pr-3 text-right">Hiç yükselmedi</th>
              <th className="pb-2 pr-3 text-right">Gerçek işlem</th>
              <th className="pb-2 pr-3 text-right">İsabet</th>
              <th className="pb-2 text-right">Net PnL</th>
            </tr>
          </thead>
          <tbody>
            <AggRow label="Tümü" a={view.all} />
            <AggRow label="Hacim filtresi: geçer" a={view.volPass} hint={`${lo}–${hi}× veya bilinmiyor`} />
            <AggRow label="Hacim filtresi: eler" a={view.volFail} />
            <AggRow label="1 dk teyit: geçer" a={view.confYes} hint="60 sn sonra fiyat > sinyal fiyatı" />
            <AggRow label="1 dk teyit: eler" a={view.confNo} />
            <AggRow label="İkisi birden geçer" a={view.both} />
          </tbody>
        </table>
        <p className="mt-2 font-mono text-[11px] text-bunker-muted">
          Teyitli girilseydi ort. 15 dk getiri (1. dakikadan itibaren):{" "}
          <span className={tone(view.confRet)}>{pct(view.confRet)}</span>. &quot;Hiç yükselmedi&quot; = 15 dk içinde en yüksek
          getiri %0,15&apos;in altında.
        </p>
      </section>

      <section className="card p-4 rounded-xl border border-bunker-800 overflow-x-auto">
        <p className="eyebrow text-neon-green mb-2">HACİM BANDI KIRILIMI</p>
        <table className="w-full font-mono text-xs text-bunker-muted">
          <thead>
            <tr className="text-left text-[10px] uppercase">
              <th className="pb-2 pr-3">Bant</th>
              <th className="pb-2 pr-3 text-right">Aday</th>
              <th className="pb-2 pr-3 text-right">15 dk getiri</th>
              <th className="pb-2 pr-3 text-right">Hiç yükselmedi</th>
              <th className="pb-2 pr-3 text-right">Gerçek işlem</th>
              <th className="pb-2 pr-3 text-right">İsabet</th>
              <th className="pb-2 text-right">Net PnL</th>
            </tr>
          </thead>
          <tbody>
            {(["low", "in", "high", "unknown"] as Band[]).map((b) => (
              <AggRow key={b} label={BAND_LABEL[b]} a={view.byBand[b]} />
            ))}
          </tbody>
        </table>
      </section>

      <section className="card p-4 rounded-xl border border-bunker-800 overflow-x-auto">
        <p className="eyebrow text-neon-green mb-2">SON ADAYLAR (en fazla 60)</p>
        {data.recent.length === 0 ? (
          <p className="font-mono text-xs text-bunker-muted">Bu dönemde kayıt yok.</p>
        ) : (
          <table className="w-full font-mono text-[11px] text-bunker-muted">
            <thead>
              <tr className="text-left text-[10px] uppercase">
                <th className="pb-2 pr-2">Zaman</th>
                <th className="pb-2 pr-2">Sembol</th>
                <th className="pb-2 pr-2 text-right">Skor</th>
                <th className="pb-2 pr-2 text-right">Hacim ×</th>
                <th className="pb-2 pr-2">Hacim</th>
                <th className="pb-2 pr-2">Teyit</th>
                <th className="pb-2 pr-2 text-right">MFE / MAE</th>
                <th className="pb-2 pr-2 text-right">15 dk</th>
                <th className="pb-2 pr-2">Karar</th>
                <th className="pb-2 text-right">İşlem PnL</th>
              </tr>
            </thead>
            <tbody>
              {data.recent.map((r) => (
                <tr key={r.id} className="border-t border-bunker-800">
                  <td className="py-1.5 pr-2 whitespace-nowrap">{fmtDateTime(r.signal_ts)}</td>
                  <td className="py-1.5 pr-2 text-white">{r.symbol}</td>
                  <td className="py-1.5 pr-2 text-right tabular-nums">{r.score != null ? r.score.toFixed(0) : "—"}</td>
                  <td className="py-1.5 pr-2 text-right tabular-nums">
                    {r.volume_ratio != null ? r.volume_ratio.toFixed(2).replace(".", ",") : "—"}
                  </td>
                  <td className={`py-1.5 pr-2 ${r.band === "low" || r.band === "high" ? "text-neon-red" : "text-neon-green"}`}>
                    {r.band === "low" ? "düşük" : r.band === "high" ? "aşırı" : r.band === "in" ? "geçer" : "?"}
                  </td>
                  <td
                    className={`py-1.5 pr-2 ${
                      r.confirm_pass === true ? "text-neon-green" : r.confirm_pass === false ? "text-neon-red" : ""
                    }`}
                  >
                    {r.confirm_pass === true ? "geçer" : r.confirm_pass === false ? "eler" : "bekliyor"}
                  </td>
                  <td className="py-1.5 pr-2 text-right tabular-nums whitespace-nowrap">
                    {r.mfe_pct != null ? `${pct(r.mfe_pct)} / ${pct(r.mae_pct)}` : "izleniyor"}
                  </td>
                  <td className={`py-1.5 pr-2 text-right tabular-nums ${tone(r.ret_end_pct)}`}>{pct(r.ret_end_pct)}</td>
                  <td className="py-1.5 pr-2">{r.blocked ? "engellendi" : r.decision ?? "—"}</td>
                  <td className={`py-1.5 text-right tabular-nums ${tone(r.trade_pnl_try)}`}>
                    {r.trade_pnl_try != null ? formatSignedTL(r.trade_pnl_try) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <p className="font-mono text-[11px] text-bunker-muted">
        Gerçek işlem, aynı sembolde sinyalden sonraki 5 dk içinde açılıp kapanmış otonom paper işlemdir. Filtreler ELER
        modundayken elenen adayların gerçek işlemi olmaz; onların sonucu yalnız 15 dk fiyat yolundan okunur. Kapatmak için{" "}
        <code className="text-white">ENTRY_VOLUME_FILTER_MODE</code> / <code className="text-white">ENTRY_CONFIRM_MODE</code>{" "}
        = shadow veya off.
      </p>
    </div>
  );
}
