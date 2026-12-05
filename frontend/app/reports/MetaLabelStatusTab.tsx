"use client";

import { useEffect, useState } from "react";
import { API_BASE, apiRequest } from "../lib/api";
import { fmtDateTime, formatSignedTL } from "../lib/format";

/** Sinyal filtre modeli (meta-label) hazırlık durumu — backend /api/reports/meta-label-status. */
type ExitCalibration = {
  present: boolean;
  accepted: boolean | null;
  global_k: number | null;
  global_tp1_atr: number | null;
  active_k: number;
  env_default_k: number;
  chandelier_enabled: boolean;
  symbol_count: number;
  generated_at: number | null;
  n_trades: number | null;
  note: string | null;
};

type MetaLabelStatus = {
  closed_trades: number;
  usable_trades: number;
  target: number;
  remaining: number;
  progress_pct: number;
  ready: boolean;
  wins: number;
  losses: number;
  win_rate_pct: number | null;
  avg_net_pnl: number | null;
  total_net_pnl: number;
  shadow_scored: number;
  closed_last_7d: number;
  usable_last_7d: number;
  daily_rate: number;
  eta_days: number | null;
  mode: "off" | "shadow" | "filter";
  min_prob: number;
  model_present: boolean;
  model: {
    version?: number;
    trained_at?: string;
    n?: number;
    feature_count?: number;
    oos?: { threshold?: number; precision?: number; net_all?: number; net_selected?: number };
  } | null;
  exit_calibration: ExitCalibration | null;
};

const MODE_LABEL: Record<MetaLabelStatus["mode"], string> = {
  off: "KAPALI",
  shadow: "GÖLGE (yalnız ölçer)",
  filter: "FİLTRE (eler)",
};

function Kpi({ label, value, tone = "text-white", sub }: { label: string; value: React.ReactNode; tone?: string; sub?: string }) {
  return (
    <section className="card p-4 rounded-xl border border-bunker-800 bg-bunker-900/40">
      <p className="eyebrow text-bunker-muted">{label}</p>
      <p className={`mt-1.5 font-mono text-xl sm:text-2xl font-black tabular-nums ${tone}`}>{value}</p>
      {sub && <p className="mt-1 font-mono text-[11px] text-bunker-muted">{sub}</p>}
    </section>
  );
}

function etaText(d: MetaLabelStatus): string {
  if (d.ready) return "Hedefe ulaşıldı";
  if (d.eta_days == null) return "Son 7 günde yeni veri yok";
  if (d.eta_days < 1) return "1 günden az";
  return `~${d.eta_days.toLocaleString("tr-TR")} gün`;
}

export default function MetaLabelStatusTab() {
  const [data, setData] = useState<MetaLabelStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    apiRequest(`${API_BASE}/api/reports/meta-label-status`, { cache: "no-store" })
      .then(async (res) => {
        const body = await res.json();
        if (!res.ok) throw new Error(body?.detail || "Sinyal filtre modeli durumu alınamadı");
        if (active) setData(body as MetaLabelStatus);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Sinyal filtre modeli durumu alınamadı");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading) return <p role="status" className="py-8 text-center font-mono text-xs text-bunker-muted">Model durumu yükleniyor…</p>;
  if (error) {
    return (
      <div role="alert" className="card border-neon-red/40 bg-neon-red/10 text-xs text-neon-red font-mono">
        {error}
      </div>
    );
  }
  if (!data) return null;

  const pct = Math.max(0, Math.min(100, data.progress_pct || 0));
  const ec = data.exit_calibration;

  return (
    <div className="space-y-4">
      <div className="card bg-bunker-950 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow text-neon-green">META-LABEL · İKİNCİL KARAR MODELİ</p>
          <h2 className="font-mono text-lg font-bold text-white mt-0.5">🧪 Sinyal Filtre Modeli</h2>
          <p className="text-xs text-bunker-muted mt-1">
            Süper tarama girişlerinin kapanmış sonuçlarından &quot;bu sinyale girilmeli mi?&quot; olasılığını öğrenecek
            modelin veri hazırlığı.
          </p>
        </div>
        <span
          className={`rounded-full border px-3 py-1 font-mono text-xs font-bold ${
            data.mode === "filter"
              ? "border-neon-green/50 bg-neon-green/10 text-neon-green"
              : data.mode === "shadow"
                ? "border-yellow-400/50 bg-yellow-400/10 text-yellow-300"
                : "border-bunker-700 text-bunker-muted"
          }`}
        >
          MOD: {MODE_LABEL[data.mode] ?? data.mode}
        </span>
      </div>

      {/* İlerleme çubuğu */}
      <section className="card p-4 rounded-xl border border-bunker-800">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="eyebrow text-bunker-muted">EĞİTİM VERİSİ İLERLEMESİ</p>
          <p className="font-mono text-sm font-bold text-white tabular-nums">
            {data.usable_trades} / {data.target} işlem <span className="text-neon-green">(%{pct.toLocaleString("tr-TR")})</span>
          </p>
        </div>
        <div
          className="mt-3 h-3 w-full overflow-hidden rounded-full bg-bunker-800"
          role="progressbar"
          aria-label="Eğitim verisi ilerlemesi"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={pct}
        >
          <div
            className={`h-full rounded-full transition-all ${data.ready ? "bg-neon-green" : "bg-yellow-400"}`}
            style={{ width: `${pct}%` }}
          />
        </div>
        <p className="mt-2 font-mono text-[11px] text-bunker-muted">
          {data.ready
            ? "Hedef doldu: model eğitilebilir."
            : `Kalan ${data.remaining} işlem · son 7 gün hızı ${data.daily_rate.toLocaleString("tr-TR")} işlem/gün · tahmini süre: ${etaText(data)}`}
        </p>
      </section>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Kpi label="KAPANMIŞ İŞLEM" value={data.closed_trades} sub={`Son 7 gün: ${data.closed_last_7d}`} />
        <Kpi
          label="EĞİTİMDE KULLANILABİLİR"
          value={data.usable_trades}
          tone="text-neon-green"
          sub="Giriş anı tarama özellikleri kayıtlı"
        />
        <Kpi
          label="KAZANÇ / ZARAR"
          value={`${data.wins} / ${data.losses}`}
          sub={data.win_rate_pct != null ? `İsabet %${data.win_rate_pct.toLocaleString("tr-TR")}` : "—"}
        />
        <Kpi
          label="ORT. NET PNL"
          value={data.avg_net_pnl != null ? formatSignedTL(data.avg_net_pnl) : "—"}
          tone={data.avg_net_pnl != null && data.avg_net_pnl > 0 ? "text-neon-green" : data.avg_net_pnl != null && data.avg_net_pnl < 0 ? "text-neon-red" : "text-white"}
          sub={`Toplam: ${formatSignedTL(data.total_net_pnl)}`}
        />
        <Kpi label="GÖLGE SKORLANAN" value={data.shadow_scored} sub="Olasılığı (meta_prob) kaydedilen giriş" />
        <Kpi label="TAHMİNİ SÜRE" value={etaText(data)} tone={data.ready ? "text-neon-green" : "text-white"} />
        <Kpi
          label="MODEL DOSYASI"
          value={data.model_present ? "VAR" : "YOK"}
          tone={data.model_present ? "text-neon-green" : "text-bunker-muted"}
          sub={data.model?.trained_at ? `Eğitim: ${data.model.trained_at.slice(0, 16).replace("T", " ")}` : "Henüz eğitilmedi"}
        />
        <Kpi label="EŞİK OLASILIK" value={`%${(data.min_prob * 100).toLocaleString("tr-TR")}`} sub="Filtre modunda bunun altı elenir" />
      </div>

      {data.model && (
        <section className="card p-4 rounded-xl border border-bunker-800 font-mono text-xs text-bunker-muted space-y-1">
          <p className="eyebrow text-neon-green">MODEL ÖZETİ</p>
          <p>Örnek: <span className="text-white">{data.model.n ?? "—"}</span> · Özellik: <span className="text-white">{data.model.feature_count ?? "—"}</span></p>
          {data.model.oos && (
            <p>
              Dönem dışı isabet (seçilenler): <span className="text-white">{data.model.oos.precision != null ? `%${(data.model.oos.precision * 100).toFixed(1)}` : "—"}</span>
              {" · "}Net PnL tüm/seçilen: <span className="text-white">{data.model.oos.net_all?.toFixed(2) ?? "—"} / {data.model.oos.net_selected?.toFixed(2) ?? "—"}</span>
            </p>
          )}
        </section>
      )}

      <section className="card p-4 rounded-xl border border-bunker-800 text-xs text-bunker-muted space-y-2">
        <p className="eyebrow text-neon-green">{data.target} İŞLEMDE NE OLACAK?</p>
        <ul className="list-disc pl-5 space-y-1">
          <li>
            Her kapanan süper tarama işlemi, giriş anındaki tarama özellikleriyle (skor, ATR, momentum, hacim, alıcı oranı…)
            birlikte etiketli bir örnek olur: kâr ettiyse &quot;iyi sinyal&quot;, etmediyse &quot;kötü sinyal&quot;.
          </li>
          <li>
            {data.target} örneğe ulaşınca <code className="text-white">scripts/train_meta_label.py --db</code> ile model
            zaman sıralı (sızıntısız) çapraz doğrulamayla eğitilir. Model, ancak dönem dışı testte seçtiği işlemlerin net
            kârı tüm işlemlerinkinden yüksekse kaydedilir; aksi halde reddedilir.
          </li>
          <li>
            Model önce <span className="text-yellow-300">gölge modda</span> çalışır: her adaya olasılık yazar ama girişi
            engellemez. Gölge sonuçlar iyi görünürse <code className="text-white">META_LABEL_MODE=filter</code> ile düşük
            olasılıklı sinyaller elenir.
          </li>
          <li>BTC rejim özelliği/kapısı modelde kullanılmaz.</li>
        </ul>
      </section>

      {ec && (
        <section className="card p-4 rounded-xl border border-bunker-800 font-mono text-xs text-bunker-muted space-y-1">
          <p className="eyebrow text-neon-green">ÇIKIŞ KALİBRASYONU (CHANDELIER k)</p>
          <p>
            Dosya: <span className={ec.present ? "text-neon-green" : "text-bunker-muted"}>{ec.present ? "VAR" : "YOK"}</span>
            {" · "}Kabul: <span className="text-white">{ec.accepted == null ? "—" : ec.accepted ? "EVET" : "HAYIR"}</span>
            {" · "}Canlı k: <span className="text-white">{ec.active_k}</span>
            {" · "}Varsayılan k: <span className="text-white">{ec.env_default_k}</span>
            {" · "}Chandelier: <span className="text-white">{ec.chandelier_enabled ? "AÇIK" : "KAPALI"}</span>
          </p>
          {ec.present && (
            <p>
              Kalibre k: <span className="text-white">{ec.global_k ?? "—"}</span>
              {" · "}TP1 (ATR): <span className="text-white">{ec.global_tp1_atr ?? "—"}</span>
              {" · "}Örnek: <span className="text-white">{ec.n_trades ?? "—"}</span>
              {" · "}Sembol: <span className="text-white">{ec.symbol_count}</span>
              {ec.generated_at ? <> · Üretim: <span className="text-white">{fmtDateTime(ec.generated_at)}</span></> : null}
            </p>
          )}
          {ec.note && <p className="text-yellow-300">{ec.note}</p>}
          {!ec.present && (
            <p>Kalibrasyon dosyası yok: canlı çıkış varsayılan k ile çalışır (scripts/calibrate_exit_mfe_mae.py henüz çalıştırılmadı).</p>
          )}
        </section>
      )}
    </div>
  );
}
