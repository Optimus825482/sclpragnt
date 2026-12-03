"use client";

/**
 * Çıkış Sinyali Akışı — yukarı doğru akan canlı pencere.
 *
 * NEDEN: kullanıcı gerçek hesabında pozisyon açtığında, çıkış kararlarını
 * (TUT / ÇIK) anlık görmek ve bu kararların KAYDINI tutmak istiyor.
 * Kararlar sunucuda `exit_signal_log` tablosuna yazılıyor (main.py
 * exit_signal_loop); bu bileşen onları 5 sn'de bir okur.
 *
 * UI kararları (Emil Kowalski design-eng):
 *  - Akış yönü: yeni kayıt ALTTA doğar, eskiler YUKARI kayar (sohbet/terminal hissi).
 *  - Giriş animasyonu: translateY(6px) + opacity, 180ms ease-out; scale(0) YOK.
 *  - Sadece transform/opacity animate edilir (composite-only, jank yok).
 *  - `prefers-reduced-motion` açıksa animasyon kapanır.
 *  - Renk: TUT yeşil · KISMİ amber · ÇIK kırmızı; skor aynı ölçekte.
 */

import { useEffect, useRef, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";

export type ExitSignal = {
  id: number;
  symbol: string;
  ts: string;
  price: number | null;
  pnl_pct: number | null;
  dd_pct: number | null;
  decision: "TUT" | "KISMI" | "CIK" | string;
  reason: string | null;
  score: number | null;
  need: number | null;
  depth_imbalance: number | null;
  cvd: number | null;
  buy_ratio: number | null;
  global_tbr?: number | null;
  futures_bsr?: number | null;
  upper_wick_ratio?: number | null;
  outcome: string | null;
  followup_pct: number | null;
  profile_source: string | null;
};

const DECISION_STYLE: Record<string, { chip: string; dot: string; label: string }> = {
  TUT: { chip: "border-neon-green/40 bg-neon-green/10 text-neon-green", dot: "bg-neon-green", label: "TUT" },
  KISMI: { chip: "border-amber-400/40 bg-amber-400/10 text-amber-300", dot: "bg-amber-400", label: "KISMİ" },
  CIK: { chip: "border-neon-red/40 bg-neon-red/10 text-neon-red", dot: "bg-neon-red", label: "ÇIK" },
};

const OUTCOME_LABEL: Record<string, string> = {
  dogru: "✓ doğru çıkış",
  erken: "✗ erken çıktı",
  notr: "~ nötr",
  tut_dogru: "✓ tut doğru",
  tut_gec: "✗ geç kaldı",
};

function fmtTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--";
  return d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function fmtCompact(v: number | null): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  const abs = Math.abs(v);
  if (abs >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (abs >= 1_000) return `${(v / 1_000).toFixed(0)}k`;
  return v.toFixed(0);
}

function humanizeReason(raw: string | null, hasBadges: boolean): string {
  if (!raw) return "";
  let text = raw.trim();
  if (hasBadges) {
    text = text
      .replace(/\s*·\s*(?:Global Alım %\d+|Vadeli Alıcı [0-9.]+×|Üst Fitil %\d+|GL %\d+|BSR [0-9.]+|Fitil [0-9.]+|Global\/Vadeli veri yok|GL\/BSR —).*$/u, "")
      .trim();
  }
  text = text
    .replace(/eşik altı \(geri çekilme %([0-9.]+) \/ eşik %([0-9.]+)\)/g, "Tepeden %$1 düştü, çıkış sınırı %$2")
    .replace(/geri çekilme %([0-9.]+) < eşik %([0-9.]+)/g, "Tepeden %$1 düştü, çıkış sınırı %$2")
    .replace(/geri çekilme %([0-9.]+) ≥ eşik %([0-9.]+) \(yalnız fiyat\)/g, "Tepeden %$1 düştü, çıkış sınırı (%$2) aşıldı")
    .replace(/geri çekilme var ama sürücü onayı yok/g, "Fiyat düştü ama satıcı onayı henüz yok")
    .replace(/eşik fiyatı ([0-9.]+)/g, "Çıkış fiyatı: ₺$1")
    .replace(/sert çıkış ([0-9.]+)/g, "Sert çıkış fiyatı: ₺$1")
    .replace(/sürücü sağlam/g, "göstergeler sağlam")
    .replace(/sürücü bozuk/g, "gösterge bozuldu");
  return text;
}

type PipelineStatus = {
  profiles: { symbol: string; n_tops: number | null; window: string | null; retreat_pct: number | null; exit_edge: boolean | null }[];
  queue_counts: Record<string, number>;
  coverage: { symbol: string; minutes: number }[];
  signal_count: number;
  last_signal_at: string | null;
};

/** Boş durumda "sistem ne yapıyor" satırları — veri toplama / kalibrasyon durumu. */
function PipelineHint({ st }: { st: PipelineStatus | null }) {
  if (!st) {
    return <p className="px-2 pb-2 text-[11px] text-bunker-muted">Pozisyon açtığında kararlar burada yukarı doğru akacak.</p>;
  }
  const mins = st.coverage.reduce((a, c) => a + c.minutes, 0);
  const running = st.queue_counts["running"] || 0;
  const queued = st.queue_counts["queued"] || 0;
  const withBehavior = st.profiles.filter((p) => p.retreat_pct != null);
  const ready = st.profiles.filter((p) => p.retreat_pct != null || (p.n_tops ?? 0) > 0);
  return (
    <div className="space-y-1 px-2 pb-2 font-mono text-[11px] leading-relaxed text-bunker-muted">
      <p>
        <span className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-cyan-400/70" />
        Veri toplanıyor: <span className="text-bunker-100">{st.coverage.length}</span> sembol ·{" "}
        <span className="text-bunker-100">{(mins / 1000).toFixed(0)}k</span> dakika
      </p>
      <p>
        Kalibrasyon: <span className="text-bunker-100">{ready.length}</span> sembol hazır
        {ready.slice(0, 3).map((p) => (
          <span key={p.symbol} className="ml-1 text-cyan-300">
            {p.symbol}
            {p.retreat_pct != null ? `%${p.retreat_pct}` : "·"}
          </span>
        ))}
        {ready.length > 0 && withBehavior.length === 0 ? (
          <span className="ml-1 text-bunker-muted">(davranış etiketi hesaplanıyor)</span>
        ) : null}
      </p>
      {(running > 0 || queued > 0) && (
        <p>
          Kuyruk: <span className="text-amber-300">{running} çalışıyor</span> · {queued} bekliyor
        </p>
      )}
      <p className="pt-0.5">
        {st.signal_count > 0
          ? "Son kararlar için pozisyon açık olmalı — kararlar burada yukarı doğru akacak."
          : "Pozisyon açtığında kararlar burada yukarı doğru akacak."}
      </p>
    </div>
  );
}

export default function ExitSignalFeed({ symbol, limit = 40 }: { symbol?: string; limit?: number }) {
  const [signals, setSignals] = useState<ExitSignal[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [lastAt, setLastAt] = useState<number>(0);
  const seen = useRef<Set<number>>(new Set());
  const listRef = useRef<HTMLDivElement | null>(null);
  const [pipeline, setPipeline] = useState<PipelineStatus | null>(null);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const qs = new URLSearchParams({ limit: String(limit) });
        if (symbol) qs.set("symbol", symbol);
        const r = await apiRequest(`${API_BASE}/api/binance/exit-signals?${qs.toString()}`, { cache: "no-store" });
        if (!r.ok) throw new Error(String(r.status));
        const data = (await r.json()) as { signals?: ExitSignal[] };
        const rows = (data.signals || []).slice().reverse(); // eski → yeni (üstten alta)
        if (!alive) return;
        setSignals(rows);
        setError(null);
        setLastAt(Date.now());
      } catch (e) {
        if (alive) setError("Sinyal akışı alınamadı");
      }
    };
    load();
    const t = setInterval(load, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [symbol, limit]);

  // Akış boşken hattın ne yaptığını göster (15 sn'de bir, yalnız boşken yoklama).
  useEffect(() => {
    if (signals.length > 0) return;
    let alive = true;
    const load = async () => {
      try {
        const r = await apiRequest(`${API_BASE}/api/hft/pipeline`, { cache: "no-store" });
        if (!r.ok) return;
        const data = (await r.json()) as PipelineStatus;
        if (alive) setPipeline(data);
      } catch {
        /* durum bilgisi kritik değil */
      }
    };
    load();
    const t = setInterval(load, 15000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [signals.length]);

  const isNew = (id: number) => !seen.current.has(id);

  useEffect(() => {
    signals.forEach((s) => seen.current.add(s.id));
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [signals]);

  return (
    <section className="card overflow-hidden border-bunker-700/60">
      <header className="flex items-center justify-between gap-2 border-b border-bunker-800 px-3 py-2">
        <div className="flex items-center gap-2">
          <span className="relative flex h-2 w-2">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-cyan-400/60" />
            <span className="relative inline-flex h-2 w-2 rounded-full bg-cyan-400" />
          </span>
          <h3 className="text-xs font-semibold tracking-wide text-bunker-100">ÇIKIŞ SİNYALLERİ</h3>
          {symbol ? <span className="font-mono text-[10px] text-cyan-300">{symbol}</span> : null}
        </div>
        <span className="font-mono text-[10px] text-bunker-muted">
          {error ? <span className="text-neon-red">{error}</span> : lastAt ? "canlı · 5sn" : "yükleniyor"}
        </span>
      </header>

      <div
        ref={listRef}
        className="max-h-[360px] overflow-y-auto divide-y divide-bunker-800/80 px-2 py-1"
      >
        {signals.length === 0 ? (
          <PipelineHint st={pipeline} />
        ) : (
          signals.map((s) => {
            const style = DECISION_STYLE[s.decision] || DECISION_STYLE.TUT;
            const fresh = isNew(s.id);
            const hasBadges =
              (s.global_tbr !== null && s.global_tbr !== undefined) ||
              (s.futures_bsr !== null && s.futures_bsr !== undefined);
            const explanation = humanizeReason(s.reason, hasBadges);
            return (
              <div
                key={s.id}
                className="exit-feed-row flex flex-col gap-1 px-2 py-2 font-mono text-[11px] hover:bg-bunker-900/50 transition-colors"
                data-fresh={fresh ? "1" : "0"}
              >
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="shrink-0 text-bunker-muted tabular-nums">{fmtTime(s.ts)}</span>
                  <span className={`flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-bold ${style.chip}`}>
                    <span className={`h-1.5 w-1.5 rounded-full ${style.dot}`} />
                    {style.label}
                  </span>
                  <span className="shrink-0 text-bunker-100 tabular-nums">
                    {s.price ? `₺${s.price.toFixed(4)}` : "-"}
                  </span>
                  {s.pnl_pct !== null && s.pnl_pct !== undefined ? (
                    <span
                      className={`shrink-0 tabular-nums ${
                        s.pnl_pct > 0 ? "text-neon-green" : s.pnl_pct < 0 ? "text-neon-red" : "text-bunker-muted"
                      }`}
                    >
                      {`${s.pnl_pct > 0 ? "+" : ""}${s.pnl_pct.toFixed(2)}%`}
                    </span>
                  ) : null}
                  <span className="shrink-0 text-bunker-muted tabular-nums" title="Bozulan gösterge / gereken onay sayısı">
                    Onay {s.score ?? 0}/{s.need ?? 0}
                  </span>
                  {s.cvd !== null && s.cvd !== undefined ? (
                    <span className="shrink-0 text-bunker-muted tabular-nums" title="Net alış-satış hacim farkı (CVD)">
                      Akış {fmtCompact(s.cvd)}
                    </span>
                  ) : null}
                  {s.depth_imbalance !== null && s.depth_imbalance !== undefined ? (
                    <span className="shrink-0 text-bunker-muted tabular-nums" title="Emir defteri alıcı/satıcı dengesi (-1 satıcı, +1 alıcı)">
                      Defter {s.depth_imbalance.toFixed(2)}
                    </span>
                  ) : null}
                  {s.global_tbr !== null && s.global_tbr !== undefined ? (
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] tabular-nums ${
                        s.global_tbr >= 0.6
                          ? "border-neon-green/40 bg-neon-green/10 text-neon-green"
                          : s.global_tbr < 0.38
                            ? "border-neon-red/40 bg-neon-red/10 text-neon-red"
                            : "border-bunker-700 bg-bunker-900/60 text-bunker-muted"
                      }`}
                      title="Binance Global spot işlemlerinde alıcı payı (%60+ güçlü, %38 altı zayıf)"
                    >
                      Global Alım %{(s.global_tbr * 100).toFixed(0)}
                    </span>
                  ) : null}
                  {s.futures_bsr !== null && s.futures_bsr !== undefined ? (
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] tabular-nums ${
                        s.futures_bsr >= 1.2
                          ? "border-neon-green/40 bg-neon-green/10 text-neon-green"
                          : s.futures_bsr < 0.8
                            ? "border-neon-red/40 bg-neon-red/10 text-neon-red"
                            : "border-bunker-700 bg-bunker-900/60 text-bunker-muted"
                      }`}
                      title="Vadeli piyasada alıcı/satıcı gücü (1.20× üstü alıcı güçlü, 0.80× altı satıcı baskın)"
                    >
                      Vadeli Alıcı {s.futures_bsr.toFixed(2)}×
                    </span>
                  ) : null}
                  {s.upper_wick_ratio !== null && s.upper_wick_ratio !== undefined && s.upper_wick_ratio >= 0.55 ? (
                    <span
                      className="shrink-0 rounded border border-amber-400/40 bg-amber-400/10 px-1.5 py-0.5 text-[10px] tabular-nums text-amber-300"
                      title="Mumun tepesinden gelen satış reddi oranı (%55 üstü satış baskısı)"
                    >
                      Üst Fitil %{(s.upper_wick_ratio * 100).toFixed(0)}
                    </span>
                  ) : null}
                  {s.outcome && s.outcome !== "-" ? (
                    <span
                      className={`ml-auto shrink-0 text-[10px] ${
                        s.outcome.startsWith("dogru") || s.outcome.startsWith("tut_dogru")
                          ? "text-neon-green"
                          : s.outcome.startsWith("erken") || s.outcome.startsWith("tut_gec")
                            ? "text-neon-red"
                            : "text-bunker-muted"
                      }`}
                    >
                      {OUTCOME_LABEL[s.outcome] || s.outcome}
                      {s.followup_pct !== null && s.followup_pct !== undefined
                        ? ` ${s.followup_pct > 0 ? "+" : ""}${s.followup_pct.toFixed(1)}%`
                        : ""}
                    </span>
                  ) : null}
                </div>
                {explanation ? (
                  <p className="whitespace-normal break-words text-[11px] leading-relaxed text-bunker-200">
                    {explanation}
                  </p>
                ) : null}
              </div>
            );
          })
        )}
      </div>

      <style jsx>{`
        .exit-feed-row[data-fresh="1"] {
          animation: exitFeedIn 180ms cubic-bezier(0.23, 1, 0.32, 1);
        }
        @keyframes exitFeedIn {
          from {
            opacity: 0;
            transform: translateY(6px);
          }
          to {
            opacity: 1;
            transform: translateY(0);
          }
        }
        @media (prefers-reduced-motion: reduce) {
          .exit-feed-row[data-fresh="1"] {
            animation: none;
          }
        }
      `}</style>
    </section>
  );
}
