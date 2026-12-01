"use client";

import { useEffect, useState } from "react";
import SymbolLink from "../components/SymbolLink";
import { API_BASE, apiRequest } from "../lib/api";
import { formatPrice } from "../lib/format";

type A5Row = {
  symbol: string;
  signal_bar_ts: number;
  votes: number;
  factors: string[];
  breadth_pct: number | null;
  btc_risk_on: number | null;
  rs_z: number | null;
  oi_delta_4h: number | null;
  funding_rate: number | null;
  z_vwap_4h: number | null;
  status: "open" | "closed" | "blocked";
  block_reason: string | null;
  opened_at: number | null;
  entry_price: number | null;
  notional_try: number | null;
  atr_1h_pct: number | null;
  initial_stop_price: number | null;
  peak_price: number | null;
  peak_net_pct: number | null;
  trailing_stop_price: number | null;
  cusum_score: number | null;
  maker_ask_price: number | null;
  mark_price: number | null;
  mark_net_pct: number | null;
  marked_at: number | null;
  closed_at: number | null;
  exit_price: number | null;
  exit_reason: string | null;
  exit_exec_type: string | null;
  net_pnl_pct: number | null;
  net_pnl_try: number | null;
};

type FactorStat = {
  factor: string;
  label: string;
  signals: number;
  closed: number;
  win_rate_pct: number | null;
  avg_net_pct: number | null;
};

type A5Report = {
  paper_only: boolean;
  enabled: boolean;
  initial_cash: number;
  notional: number;
  max_open_positions: number;
  hold_hours: number;
  fee_taker_pct: number;
  fee_maker_pct: number;
  summary: {
    signals: number;
    opened: number;
    closed: number;
    blocked: number;
    wins: number;
    win_rate_pct: number;
    avg_net_pct: number;
    net_try: number;
    maker_exits: number;
    profit_factor: number;
  };
  by_factor: FactorStat[];
  rows: A5Row[];
};

const STATUS_LABELS: Record<A5Row["status"], string> = {
  open: "Açık",
  closed: "Kapandı",
  blocked: "Açılmadı",
};

const REASON_LABELS: Record<string, string> = {
  wide_elastic_maker: "Maker Zirve Çıkış",
  wide_elastic_stop: "Geniş Elastik Stop",
  maker_fail_stop: "Maker İptal (Stop)",
  maker_timeout_taker: "Maker Süre → Taker",
  time_24h: "24s Süre Dolumu",
  already_open: "Paritede açık işlem var",
  max_open_positions: "Azami açık pozisyon sınırı",
  cooldown: "12s bekleme süresi",
  insufficient_cash: "Yetersiz sanal bakiye",
};

const FACTOR_BADGE: Record<string, { short: string; cls: string }> = {
  top5_rs_breadth: { short: "Top5-RS", cls: "border-neon-green/40 bg-neon-green/10 text-neon-green" },
  futures_squeeze: { short: "Vadeli-OI", cls: "border-sky-400/40 bg-sky-400/10 text-sky-300" },
  mr_recovery: { short: "4s-MR", cls: "border-violet-400/40 bg-violet-400/10 text-violet-300" },
  btc_lead: { short: "BTC-Lider", cls: "border-amber-400/40 bg-amber-400/10 text-amber-300" },
};

const pct = (n: number | null | undefined) =>
  n == null ? "—" : `%${n.toLocaleString("tr-TR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const px = (n: number | null | undefined) => (n == null ? "—" : `₺${formatPrice(n)}`);
const cash = (n: number | null | undefined) =>
  n == null ? "—" : n.toLocaleString("tr-TR", { style: "currency", currency: "TRY" });
const stamp = (sec: number | null | undefined) =>
  sec == null
    ? "—"
    : new Date(sec * 1000).toLocaleString("tr-TR", {
        timeZone: "Europe/Istanbul",
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      });

export default function A5MultiFactorPaperTab({
  day,
  includeArchived,
}: {
  day: string;
  includeArchived: boolean;
}) {
  const scope = `${day}/${includeArchived}`;
  const [result, setResult] = useState<{ scope: string; data: A5Report | null; error: boolean } | null>(null);
  const data = result?.scope === scope ? result.data : null;
  const error = result?.scope === scope && result.error;

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ include_archived: String(includeArchived) });
    if (day !== "all") params.set("day", day);
    let timer: ReturnType<typeof setTimeout>;

    async function refresh() {
      try {
        const res = await apiRequest(`${API_BASE}/api/reports/a5-multi-factor-paper?${params}`, {
          signal: controller.signal,
        });
        if (!res.ok) throw new Error(String(res.status));
        const next: A5Report = await res.json();
        if (!controller.signal.aborted) {
          setResult({ scope, data: next, error: false });
        }
      } catch {
        if (!controller.signal.aborted) {
          setResult((prev) => ({
            scope,
            data: prev?.scope === scope ? prev.data : null,
            error: true,
          }));
        }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(refresh, 15_000);
      }
    }

    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [day, includeArchived, scope]);

  if (!data) {
    return (
      <p role="status" className="py-8 text-center text-sm text-bunker-muted">
        {error
          ? "A5 Çoklu-Faktör 1s raporu alınamadı. Bağlantı yeniden deneniyor."
          : "A5 Çoklu-Faktör 1s raporu yükleniyor…"}
      </p>
    );
  }

  const s = data.summary;
  const cards = [
    { label: "Sinyal (>=2 Oy)", value: String(s.signals), sub: `${s.blocked} engellendi`, tone: "text-white" },
    { label: "Açık Pozisyon", value: `${s.opened} / ${data.max_open_positions}`, sub: "1s bar takip", tone: "text-sky-300" },
    { label: "Kapanan İşlem", value: String(s.closed), sub: `${s.wins} kazanan`, tone: "text-white" },
    {
      label: "Kazanma / PF",
      value: s.closed ? `%${s.win_rate_pct.toFixed(1)}` : "—",
      sub: s.closed ? `PF ${s.profit_factor.toFixed(2)}` : "Henüz kapanış yok",
      tone: s.win_rate_pct >= 45 ? "text-neon-green" : "text-white",
    },
    {
      label: "Maker Çıkış",
      value: String(s.maker_exits),
      sub: s.closed ? `%${((s.maker_exits / s.closed) * 100).toFixed(0)} oran` : "Q70+ CUSUM",
      tone: "text-amber-300",
    },
    {
      label: "Net Paper K/Z",
      value: cash(s.net_try),
      sub: s.closed ? `Ort. ${pct(s.avg_net_pct)}` : "Sanal bakiye",
      tone: s.net_try >= 0 ? "text-neon-green" : "text-rose-300",
    },
  ];

  return (
    <section className="space-y-4" aria-labelledby="a5-paper-title">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <h2 id="a5-paper-title" className="text-lg font-bold text-white">
              A5 Çoklu-Faktör (1s) + Geniş Elastik Maker Paper
            </h2>
            <span
              className={`rounded-md border px-2 py-0.5 font-mono text-[10px] font-bold uppercase ${
                data.enabled
                  ? "border-neon-green/50 bg-neon-green/15 text-neon-green"
                  : "border-bunker-600 bg-bunker-800/60 text-bunker-muted"
              }`}
            >
              {data.enabled ? "Aktif" : "Pasif"}
            </span>
          </div>
          <p className="mt-1 text-sm text-bunker-muted">
            Her kapanmış 1 saatlik mumda 4 ortogonal faktörden (Top5-RS, Vadeli-OI, 4s-MR, BTC-Lider) en az 2 oy alan
            sembolleri açar. {cash(data.initial_cash)} izole bakiye, işlem başına {cash(data.notional)}, azami{" "}
            {data.hold_hours} saat tutma. Komisyon: Taker {pct(data.fee_taker_pct)} · Maker {pct(data.fee_maker_pct)}.
          </p>
        </div>
      </div>

      {error && (
        <p role="status" className="text-sm text-amber-300">
          Yenileme başarısız. Son alınan veriler gösteriliyor.
        </p>
      )}

      <dl className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
        {cards.map((c) => (
          <div key={c.label} className="rounded-xl border border-bunker-800 bg-bunker-950/70 p-3">
            <dt className="font-mono text-[11px] uppercase tracking-wide text-bunker-muted">{c.label}</dt>
            <dd className={`mt-1 font-mono text-lg font-bold tabular-nums ${c.tone}`}>{c.value}</dd>
            <dd className="mt-0.5 font-mono text-[11px] text-bunker-muted">{c.sub}</dd>
          </div>
        ))}
      </dl>

      {data.by_factor.length > 0 && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {data.by_factor.map((f) => (
            <div key={f.factor} className="rounded-xl border border-bunker-800/80 bg-bunker-900/40 px-3 py-2">
              <div className="font-mono text-xs font-bold text-white">{f.label}</div>
              <div className="mt-1 flex items-center justify-between font-mono text-[11px] tabular-nums text-bunker-muted">
                <span>{f.signals} sinyal / {f.closed} kapalı</span>
                <span className={f.avg_net_pct != null && f.avg_net_pct >= 0 ? "text-neon-green" : "text-rose-300"}>
                  {f.avg_net_pct != null ? pct(f.avg_net_pct) : "—"}
                </span>
              </div>
            </div>
          ))}
        </div>
      )}

      {data.rows.length === 0 ? (
        <p className="rounded-xl border border-bunker-800 p-4 text-sm text-bunker-muted">
          Bu dönem için henüz A5 Çoklu-Faktör 1s sinyali veya paper işlemi kaydedilmedi. İlk saatlik kapanışta tarama otomatik çalışır.
        </p>
      ) : (
        <div
          className="table-scroll max-h-[36rem]"
          role="region"
          aria-label="A5 Çoklu-Faktör 1s paper işlem geçmişi"
          tabIndex={0}
        >
          <table className="data-table table-compact whitespace-nowrap">
            <thead className="sticky top-0 z-10 bg-bunker-950">
              <tr>
                {[
                  "Parite",
                  "1s Sinyal",
                  "Oy & Faktörler",
                  "Durum / Çıkış",
                  "Giriş",
                  "Son / Çıkış",
                  "Zirve (MFE)",
                  "Elastik Stop",
                  "Net K/Z",
                ].map((h) => (
                  <th key={h} scope="col">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {data.rows.map((row) => {
                const net = row.net_pnl_pct ?? row.mark_net_pct;
                const reasonKey = row.exit_reason || row.block_reason || "";
                const reasonText = reasonKey ? REASON_LABELS[reasonKey] ?? reasonKey : "";
                return (
                  <tr key={`${row.symbol}-${row.signal_bar_ts}`}>
                    <th scope="row">
                      <SymbolLink symbol={row.symbol} timeframe="1h" />
                    </th>
                    <td>{stamp(row.signal_bar_ts)}</td>
                    <td>
                      <div className="flex flex-wrap items-center gap-1">
                        <span className="rounded border border-bunker-700 bg-bunker-800 px-1.5 py-0.5 font-mono text-[10px] font-bold text-white">
                          {row.votes}/4
                        </span>
                        {(row.factors || []).map((f) => {
                          const meta = FACTOR_BADGE[f] || { short: f, cls: "border-bunker-700 text-bunker-muted" };
                          return (
                            <span
                              key={f}
                              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-bold ${meta.cls}`}
                            >
                              {meta.short}
                            </span>
                          );
                        })}
                      </div>
                    </td>
                    <td>
                      <span>{STATUS_LABELS[row.status]}</span>
                      {row.exit_exec_type && (
                        <span
                          className={`ml-1.5 rounded border px-1 py-0.5 font-mono text-[9px] font-bold uppercase ${
                            row.exit_exec_type === "maker"
                              ? "border-neon-green/40 bg-neon-green/10 text-neon-green"
                              : "border-bunker-700 bg-bunker-800 text-bunker-muted"
                          }`}
                        >
                          {row.exit_exec_type}
                        </span>
                      )}
                      {reasonText && <span className="block text-xs text-bunker-muted">{reasonText}</span>}
                    </td>
                    <td>{px(row.entry_price)}</td>
                    <td>
                      {px(row.exit_price ?? row.mark_price)}
                      {row.closed_at && <span className="block text-xs text-bunker-muted">{stamp(row.closed_at)}</span>}
                    </td>
                    <td>{pct(row.peak_net_pct)}</td>
                    <td>{px(row.trailing_stop_price)}</td>
                    <td className={net == null ? "text-bunker-muted" : net >= 0 ? "text-neon-green" : "text-rose-300"}>
                      {pct(net)}
                      {row.net_pnl_try != null && <span className="block text-xs">{cash(row.net_pnl_try)}</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
