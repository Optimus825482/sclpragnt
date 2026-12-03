"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { API_BASE, apiRequest, getJSON } from "../lib/api";
import { toMs } from "../lib/format";
import { inspectTtsSettings, TTS_PERSIST_WARNING } from "../lib/ttsSettings";
import { useVisibleInterval } from "../lib/useVisibleInterval";
import MarkdownMessage from "../components/MarkdownMessage";
import SymbolLink from "../components/SymbolLink";
import { streamChat, numOrNull } from "../lib/streamChat";
import { useLiveMessages } from "../lib/liveSocket";
import Link from "next/link";
import { Badge, Button, Card } from "../components/ui";
import { useAuth } from "../lib/auth";
import AppLoader from "../components/AppLoader";

type ScoutCandidate = {
  symbol: string;
  current_price: number;
  horizon_minutes: number;
  best_profile_minutes?: number;
  profiles?: Record<
    string,
    {
      horizon_minutes: number;
      target_pct: number;
      target_price: number | null;
      velocity_score?: number | null;
      upside_rank?: number | null;
      passes?: boolean;
      mode?: string | null;
      available?: boolean;
    }
  >;
  target_pct: number;
  target_price: number | null;
  ml_target_pct?: number | null;
  ml_hit_probability?: number | null;
  upside_rank: number;
  velocity_score: number;
};

type ScoutResult = {
  symbols: string[];
  candidates: ScoutCandidate[];
  generated_at?: number;
  journal_saved?: number;
};

type FastRiseRow = {
  symbol?: string;
  price?: number | null;
  upside_rank?: number | null;
  velocity_score?: number | null;
  horizon_minutes?: number | null;
  target_pct?: number | null;
  touch_rate?: number | null;
  ret3_pct?: number | null;
  atr_pct?: number | null;
};

type FastRiseResult = {
  velocity_top?: FastRiseRow[];
  discovery_top?: Array<{
    symbol?: string;
    return_1m_pct?: number | null;
    return_20s_pct?: number | null;
    volume_burst?: number | null;
    sample_age_sec?: number | null;
  }>;
  lead_lag_active?: Array<{
    symbol?: string;
    residual_pct?: number | null;
    panel_score?: number | null;
    age_sec?: number | null;
  }>;
  risk_off?: boolean;
  radar_age_sec?: number | null;
  generated_at?: number;
  journal_saved?: number;
};

type Message = {
  role: "user" | "assistant";
  content: string;
  scout?: ScoutResult;
  fast_rise?: FastRiseResult;
  time?: string;
};

type Skill = { id: string; name: string; description: string; enabled: boolean };
type ToolLog = { id: number; tool: string; duration_ms: number; success: boolean; created_at: number };
type AgentEvaluation = { trace_id: string; passed: boolean; score: number; checks: Record<string, boolean>; created_at: number };
type AgentTrace = { trace_id: string; session_id: string; intent: string; status: string; created_at: number };
type LivePriceWatch = {
  symbol: string;
  price?: number;
  startPrice?: number;
  changePct?: number;
  high?: number;
  low?: number;
  samples?: number;
  status: "connecting" | "live" | "completed" | "stopped";
};

const TOOL_GROUPS: readonly [string, readonly string[]][] = [
  [
    "Piyasa Araştırması",
    [
      "scan_market_snapshots",
      "detect_15m_upside_candidates",
      "detect_5m_upside_candidates",
      "deep_analyze_symbol",
      "get_data_quality",
      "get_microstructure_snapshot",
      "get_regime_snapshot",
      "calculate_trade_economics",
      "get_symbol_outcome_profile",
      "get_realtime_flow",
      "get_symbol_behavior",
      "get_subminute_microstructure",
      "get_historical_slippage",
      "validate_trade_plan",
      "run_pattern_universe_research",
      "get_pattern_research_runs",
      "save_research_pattern",
      "list_research_patterns",
      "list_indicator_research_catalog",
      "activate_coin",
      "place_paper_order",
      "open_llm_paper_trade",
    ],
  ],
  [
    "Sistem & Hesap",
    [
      "get_auto_paper_status",
      "get_dashboard_summary",
      "get_monitoring_status",
      "get_real_account",
    ],
  ],
  [
    "Canlı kontrol",
    [
      "create_market_alert",
      "update_market_alert",
      "remove_market_alert",
      "list_market_alerts",
      "get_llm_open_position",
      "update_llm_position_plan",
      "close_llm_position",
      "set_llm_symbol_guard",
      "remove_llm_symbol_guard",
      "list_llm_symbol_guards",
      "get_order_status",
      "cancel_paper_order",
      "modify_paper_order",
      "reconcile_portfolio",
      "deactivate_coin",
    ],
  ],
] as const;

const ALL_TOOLS = TOOL_GROUPS.flatMap(([, names]) => names);

const QUICK_PROMPTS = [
  {
    icon: "🚀",
    label: "En Hızlı Hangisi?",
    prompt: "En kısa sürede en hızlı ve en çok yükselebilecek sembol veya semboller hangileri? Hız kısa listesindeki adayları upside_rank sırasına göre gerekçeleriyle karşılaştır; bayat veri varsa söyle.",
  },
  {
    icon: "📈",
    label: "Piyasa Özeti & Trendler",
    prompt: "Binance TR piyasasındaki güncel görünümü, güçlü yükseliş trendinde olan sembolleri ve genel piyasa yapısını bir trader gözüyle özetle.",
  },
  {
    icon: "⚡",
    label: "Hacim & Momentum Liderleri",
    prompt: "Şu anda en belirgin hacim artışı ve momentum gösteren TRY işlem çiftleri hangileri? Destek/direnç seviyeleriyle açıkla.",
  },
  {
    icon: "🎯",
    label: "Kritik Destek & Dirençler",
    prompt: "BTC/TRY ve piyasayı sürükleyen coinlerdeki kritik destek, direnç ve olası kırılım seviyeleri nerelerde?",
  },
  {
    icon: "🛡️",
    label: "Risk & İptal Seviyeleri",
    prompt: "Potansiyel işlem senaryolarını risk/kazanç (R:R) ve geçersizlik (invalidation) seviyeleri açısından değerlendir.",
  },
  {
    icon: "📊",
    label: "Strateji İstatistikleri",
    prompt: "Aktif bot stratejilerinin net PnL, başarı oranı ve genel performans durumunu özetle.",
  },
] as const;

const starter: Message[] = [
  {
    role: "assistant",
    content: "Hazır. Binance TR piyasası, trend yönü, kritik seviyeler veya strateji analizi hakkında ne araştırmak istersin?",
    time: "Şimdi",
  },
];

const CHAT_STORAGE_KEY = "scalperagent:chat:main:v1";
const CHAT_SESSION_KEY = "scalperagent:chat:session:v1";
const CONTEXT_WINDOW_TOKENS = 1_000_000;

const estimateTokens = (items: Message[]) =>
  Math.ceil(
    items.reduce(
      (total, item) => total + (item.content?.length || 0) + item.role.length + 12,
      0,
    ) / 4,
  );

const newSessionId = () =>
  `chat:main:${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

const fmtScoutPrice = (value: number | null | undefined) =>
  Number.isFinite(Number(value)) && value !== null && value !== undefined
    ? Number(value) >= 100
      ? Number(value).toFixed(2)
      : Number(value) >= 1
        ? Number(value).toFixed(4)
        : Number(value).toFixed(6)
    : "—";

function UpsideScoutCard({ scout }: { scout: ScoutResult }) {
  const candidates = scout.candidates || [];
  if (!candidates.length && !scout.symbols.length) return null;
  return (
    <div className="card mb-3 border-emerald-500/30 bg-emerald-950/20 p-3 text-xs font-mono">
      <div className="flex items-center justify-between gap-2 border-b border-bunker-700/60 pb-2">
        <span className="font-bold text-neon-green flex items-center gap-1.5">
          <span>🎯</span>
          <span>EN HIZLI YÜKSELİŞ TESPİTLERİ (5DK + 15DK HARMAN)</span>
        </span>
        {scout.generated_at && (
          <span className="text-[10px] text-bunker-muted">
            {new Date(toMs(scout.generated_at)).toLocaleTimeString("tr-TR")}
          </span>
        )}
      </div>
      <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
        {candidates.map((candidate) => {
          const m5 = candidate.profiles?.["5m"];
          const m15 = candidate.profiles?.["15m"];
          return (
            <div
              key={candidate.symbol}
              className="rounded border border-bunker-700/80 bg-bunker-900/60 p-2 text-[11px]"
            >
              <div className="flex items-center justify-between">
                <span className="font-bold text-white">
                  <SymbolLink symbol={candidate.symbol} />
                </span>
                <span className="rounded bg-neon-green/10 px-1.5 py-0.5 text-neon-green font-bold">
                  {Number(candidate.upside_rank || 0).toFixed(1)} puan
                </span>
              </div>
              <div className="mt-1 flex items-center justify-between text-bunker-muted">
                <span>Anlık: ₺{fmtScoutPrice(candidate.current_price)}</span>
                <span>Hedef: +%{Number(candidate.target_pct || 0).toFixed(2)}</span>
              </div>
              <div className="mt-1 flex items-center justify-between text-[10px] text-bunker-muted">
                <span>5dk: {m5 ? `+%{${Number(m5.target_pct || 0).toFixed(1)}}` : "—"}</span>
                <span>15dk: {m15 ? `+%{${Number(m15.target_pct || 0).toFixed(1)}}` : "—"}</span>
                <span>Hız: {Number(candidate.velocity_score || 0).toFixed(1)}</span>
              </div>
              {candidate.ml_hit_probability != null && (
                <div className="mt-1 text-[10px] text-emerald-400/90">
                  ML olasılık: %{(Number(candidate.ml_hit_probability) * 100).toFixed(1)}
                  {candidate.ml_target_pct != null ? ` (hedef +%${Number(candidate.ml_target_pct).toFixed(2)})` : ""}
                </div>
              )}
            </div>
          );
        })}
      </div>
      <p className="text-[10px] text-bunker-muted mt-2">
        Sembol adına tıklayınca M1 grafiği açılır · 5dk-%2 ve 15dk-%3 hız profilleri harmanlandı ·{" "}
        {scout.journal_saved ?? candidates.length} tahmin journal&apos;a kaydedildi.
      </p>
    </div>
  );
}

function FastRiseCard({ fastRise }: { fastRise: FastRiseResult }) {
  const rows = fastRise.velocity_top || [];
  const discovery = fastRise.discovery_top || [];
  const leadLag = fastRise.lead_lag_active || [];
  if (!rows.length && !discovery.length) return null;
  return (
    <div className="card mb-3 border-amber-500/30 bg-amber-950/10 p-3 text-xs font-mono">
      <div className="flex items-center justify-between gap-2 border-b border-bunker-700/60 pb-2">
        <span className="font-bold text-amber-300 flex items-center gap-1.5">
          <span>🚀</span>
          <span>EN HIZLI HANGİSİ? (ÖLÇÜLMÜŞ KISA LİSTE)</span>
        </span>
        <div className="flex items-center gap-2">
          {fastRise.risk_off && (
            <span className="rounded bg-red-500/20 px-1.5 py-0.5 text-[10px] font-bold text-red-300">
              RİSK-OFF
            </span>
          )}
          {fastRise.generated_at && (
            <span className="text-[10px] text-bunker-muted">
              {new Date(toMs(fastRise.generated_at)).toLocaleTimeString("tr-TR")}
              {fastRise.radar_age_sec != null
                ? ` · radar ${Math.round(Number(fastRise.radar_age_sec))} sn`
                : ""}
            </span>
          )}
        </div>
      </div>
      <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
        {rows.map((row, i) => (
          <div
            key={row.symbol || i}
            className="rounded border border-bunker-700/80 bg-bunker-900/60 p-2 text-[11px]"
          >
            <div className="flex items-center justify-between">
              <span className="font-bold text-white">
                <SymbolLink symbol={String(row.symbol || "")} />
              </span>
              <span className="rounded bg-amber-400/10 px-1.5 py-0.5 font-bold text-amber-300">
                {Number(row.upside_rank || 0).toFixed(1)} puan
              </span>
            </div>
            <div className="mt-1 flex items-center justify-between text-bunker-muted">
              <span>Anlık: ₺{fmtScoutPrice(row.price)}</span>
              <span>
                Hedef: +%{Number(row.target_pct || 0).toFixed(2)} / {Number(row.horizon_minutes || 0)}dk
              </span>
            </div>
            <div className="mt-1 flex items-center justify-between gap-2 text-[10px] text-bunker-muted">
              <span>Hız: {Number(row.velocity_score || 0).toFixed(1)}</span>
              <span>ret3: %{Number(row.ret3_pct || 0).toFixed(2)}</span>
              <span>
                Dokunuş: {row.touch_rate != null ? `%${(Number(row.touch_rate) * 100).toFixed(0)}` : "—"}
              </span>
            </div>
          </div>
        ))}
      </div>
      {discovery.length > 0 && (
        <div className="mt-2 rounded border border-bunker-700/60 bg-bunker-900/40 p-2 text-[10px] text-bunker-muted">
          <span className="font-bold text-slate-300">İlk dakika (teyitsiz): </span>
          {discovery
            .map(
              (d) =>
                `${d.symbol} +%${Number(d.return_1m_pct || 0).toFixed(2)}/dk · ${Number(
                  d.volume_burst || 0,
                ).toFixed(1)}× hacim`,
            )
            .join(" · ")}
        </div>
      )}
      {leadLag.length > 0 && (
        <div className="mt-1 text-[10px] text-emerald-400/80">
          Global→TR lead-lag (öncü, teyit bağlamı):{" "}
          {leadLag
            .map((l) => `${l.symbol} (+%${Number(l.residual_pct || 0).toFixed(2)} yansımayan)`)
            .join(" · ")}
        </div>
      )}
      <p className="text-[10px] text-bunker-muted mt-2">
        upside_rank = dakika başına beklenen yükseliş × hız × journal kalitesi × mikro-yapı ·
        tahmin/garanti değildir · {fastRise.journal_saved ?? rows.length} tahmin journal&apos;a
        kaydedildi.
      </p>
    </div>
  );
}

function ChatPageInner() {
  const { username, role } = useAuth();
  const [messages, setMessages] = useState<Message[]>(starter);
  const [input, setInput] = useState("");
  const [skills, setSkills] = useState<Skill[]>([]);
  const [activeTools, setActiveTools] = useState<string[]>(ALL_TOOLS);
  const [activeSkills, setActiveSkills] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  // Otomatik chat-settings kaydı başarısız olduğunda görünür uyarı için
  // (bkz. aşağıdaki debounce'lu PUT effect'i).
  const [chatSettingsSaveFailed, setChatSettingsSaveFailed] = useState(false);
  const [error, setError] = useState("");
  const [logs, setLogs] = useState<ToolLog[]>([]);
  const [evaluations, setEvaluations] = useState<AgentEvaluation[]>([]);
  const [instincts, setInstincts] = useState<any[]>([]);
  const [traces, setTraces] = useState<AgentTrace[]>([]);
  const [controlsOpen, setControlsOpen] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const [sessionId, setSessionId] = useState("chat:main");
  const [livePriceWatch, setLivePriceWatch] = useState<LivePriceWatch | null>(null);
  const [upsideScoutBusy, setUpsideScoutBusy] = useState(false);
  const [fastRiseBusy, setFastRiseBusy] = useState(false);
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);

  // Sesli mesaj (Speech-to-Text) state'leri
  const [isListening, setIsListening] = useState(false);
  const [speechTranscript, setSpeechTranscript] = useState("");
  const [speechInterim, setSpeechInterim] = useState("");
  const recognitionRef = useRef<any>(null);
  // finalTransRef: recognition closure'dan state stale olmadan erişim için
  const finalTransRef = useRef<string>("");

  // Model akışı: arka plan etkinliklerinin canlı logu (en yeni üstte)
  const [activities, setActivities] = useState<{ key: string; kind: string; text: string; time: string; success?: boolean; duration_ms?: number }[]>([]);
  const activityEndRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const streamAbortRef = useRef<AbortController | null>(null);
  const ttsAudioRef = useRef<HTMLAudioElement | null>(null);
  const ttsUrlsRef = useRef<string[]>([]);
  const ttsSessionRef = useRef(0);
  const [speakingIndex, setSpeakingIndex] = useState<number | null>(null);
  const [ttsRate, setTtsRate] = useState(0);
  const [ttsPitch, setTtsPitch] = useState(0);
  // Backend TTS ayarlarını saklıyor mu? (null = henüz bilinmiyor)
  const [ttsPersistent, setTtsPersistent] = useState<boolean | null>(null);
  const chatSettingsReady = useRef(false);

  useEffect(() => {
    try {
      const saved = JSON.parse(
        localStorage.getItem(CHAT_STORAGE_KEY) || "null",
      );
      const savedSession =
        localStorage.getItem(CHAT_SESSION_KEY) || newSessionId();
      if (Array.isArray(saved) && saved.length)
        setMessages(
          saved.filter(
            (item): item is Message =>
              item?.role && typeof item.content === "string",
          ),
        );
      localStorage.setItem(CHAT_SESSION_KEY, savedSession);
      setSessionId(savedSession);
    } catch {
      /* local storage is optional */
    }
    setHydrated(true);
  }, []);

  useEffect(() => {
    if (hydrated)
      localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(messages));
  }, [messages, hydrated]);

  useEffect(() => () => {
    ttsAudioRef.current?.pause();
    ttsUrlsRef.current.forEach(URL.revokeObjectURL);
    if (recognitionRef.current) {
      try { recognitionRef.current.abort(); } catch {}
    }
  }, []);

  const stopSpeaking = () => {
    ttsSessionRef.current += 1;
    ttsAudioRef.current?.pause();
    ttsUrlsRef.current.forEach(URL.revokeObjectURL);
    ttsUrlsRef.current = [];
    setSpeakingIndex(null);
  };

  const speak = async (content: string, index: number) => {
    stopSpeaking();
    const session = ttsSessionRef.current;
    const clean = content.replace(/```[\s\S]*?```/g, " ").replace(/`([^`]*)`/g, "$1")
      .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/[#>*_~|]/g, " ")
      .replace(/\p{Extended_Pictographic}/gu, " ").replace(/[.!?…]+/g, ",").replace(/\s+/g, " ").trim();
    const chunks = clean.match(/.{1,360}(?:\s|$)/g)?.map((part) => part.trim()).filter(Boolean) || [];
    if (!chunks.length) return;
    setSpeakingIndex(index);
    try {
      const requests = chunks.map(async (text) => {
        const response = await apiRequest(`${API_BASE}/api/tts/edge`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, rate: ttsRate, pitch: ttsPitch }) });
        if (!response.ok) {
          const detail = await response.json().catch(() => ({}));
          throw new Error(detail.detail || `Ses servisi HTTP ${response.status}`);
        }
        return URL.createObjectURL(await response.blob());
      });
      const play = async (chunkIndex: number) => {
        if (session !== ttsSessionRef.current) return;
        const url = await requests[chunkIndex]; ttsUrlsRef.current.push(url);
        if (session !== ttsSessionRef.current) { URL.revokeObjectURL(url); return; }
        const audio = new Audio(url); ttsAudioRef.current = audio;
        audio.onended = () => { URL.revokeObjectURL(url); if (session !== ttsSessionRef.current) return; if (chunkIndex + 1 < requests.length) void play(chunkIndex + 1); else setSpeakingIndex(null); };
        audio.onerror = () => { if (session === ttsSessionRef.current) { stopSpeaking(); setError("Tarayıcı ses parçasını oynatamadı."); } };
        await audio.play();
      };
      await play(0);
    } catch (cause) { if (session === ttsSessionRef.current) { stopSpeaking(); setError(cause instanceof Error ? cause.message : "Sesli yanıt üretilemedi."); } }
  };

  // Metin Kopyalama Yardımcısı
  const handleCopy = async (content: string, index: number) => {
    try {
      await navigator.clipboard.writeText(content);
      setCopiedIndex(index);
      setTimeout(() => setCopiedIndex(null), 1800);
    } catch {
      // sessizce geç
    }
  };

  // Sesli Mesaj (Speech-to-Text) Metotları
  const startListening = () => {
    if (typeof window === "undefined") return;
    const SpeechRecognitionClass = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SpeechRecognitionClass) {
      setError("Tarayıcınız ses tanıma (Speech-to-Text) özelliğini desteklemiyor. Google Chrome, Microsoft Edge veya Safari kullanabilirsiniz.");
      return;
    }
    try {
      if (recognitionRef.current) {
        try { recognitionRef.current.abort(); } catch {}
      }
      const recognition = new SpeechRecognitionClass();
      recognition.lang = "tr-TR";
      recognition.continuous = true;
      recognition.interimResults = true;
      recognition.maxAlternatives = 1;

      let finalTrans = "";
      finalTransRef.current = "";

      recognition.onstart = () => {
        setIsListening(true);
        setSpeechTranscript("");
        setSpeechInterim("");
        finalTransRef.current = "";
        setError("");
      };

      recognition.onresult = (event: any) => {
        let interim = "";
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const trans = event.results[i][0].transcript;
          if (event.results[i].isFinal) {
            finalTrans += (finalTrans ? " " : "") + trans.trim();
          } else {
            interim += trans;
          }
        }
        finalTransRef.current = finalTrans;
        setSpeechTranscript(finalTrans);
        setSpeechInterim(interim);
      };

      recognition.onerror = (event: any) => {
        if (event.error === "no-speech") return;
        if (event.error === "not-allowed" || event.error === "service-not-allowed") {
          setError("Mikrofon erişim izni verilmedi. Lütfen tarayıcı ayarlarından mikrofon iznini açın.");
        } else {
          setError(`Ses algılama hatası: ${event.error}`);
        }
        setIsListening(false);
      };

      recognition.onend = () => {
        setIsListening(false);
      };

      recognitionRef.current = recognition;
      recognition.start();
    } catch (err: any) {
      setError(`Mikrofon başlatılamadı: ${err.message || err}`);
      setIsListening(false);
    }
  };

  const stopListening = (action: "insert" | "send" | "cancel" = "insert") => {
    if (recognitionRef.current) {
      try { recognitionRef.current.stop(); } catch {}
      recognitionRef.current = null;
    }
    setIsListening(false);

    // finalTransRef.current: React state'in stale kalmaması için ref'i okuyoruz
    const refText = finalTransRef.current || "";
    const interimText = speechInterim || "";
    const fullText = (refText + (interimText ? " " + interimText : "")).trim();
    setSpeechTranscript("");
    setSpeechInterim("");
    finalTransRef.current = "";

    if (action === "cancel" || !fullText) return;

    if (action === "send") {
      void sendMessage(fullText);
    } else {
      setInput((prev) => (prev ? prev + " " + fullText : fullText));
    }
  };

  const handleVoiceSend = (transcript: string) => {
    // Önce recognition'ı durdur ama state'i temizleme (cancel değil)
    if (recognitionRef.current) {
      try { recognitionRef.current.stop(); } catch {}
      recognitionRef.current = null;
    }
    setIsListening(false);
    setSpeechTranscript("");
    setSpeechInterim("");
    // Transcript'i temizlemeden ÖNCE kopyaladık, şimdi gönder
    if (transcript.trim()) {
      void sendMessage(transcript.trim());
    }
  };

  useEffect(() => {
    // `getJSON` res.ok kontrol eder ve 4xx/5xx gövdesini "veri" diye yorumlamaz.
    // Önceki desen (`r.json()` + `.catch(() => undefined)`) 401/500'de boş bir
    // liste gösteriyor, kullanıcı nedeni bilmiyordu.
    Promise.all([
      getJSON<{ skills?: Skill[] }>("/api/llm/config"),
      getJSON<Record<string, unknown>>("/api/llm/chat-settings"),
    ])
      .then(([data, settings]) => {
        setSkills(data.skills || []);
        if (Array.isArray(settings.active_tools))
          setActiveTools(Array.from(new Set([...ALL_TOOLS, ...settings.active_tools as string[]])));
        if (Array.isArray(settings.active_skills))
          setActiveSkills(settings.active_skills as string[]);
        // Backend TTS alanlarını saklıyor mu? Saklamıyorsa varsayılanı (0)
        // kullanıcıya YANLIŞ bir kalıcı ayar gibi göstermemek için sabit tutuyoruz
        // ve uyarıyı panelden veriyoruz (bkz. `lib/ttsSettings`).
        const tts = inspectTtsSettings(settings);
        setTtsPersistent(tts.supported);
        if (tts.rate !== null) setTtsRate(tts.rate);
        if (tts.pitch !== null) setTtsPitch(tts.pitch);
        chatSettingsReady.current = true;
      })
      .catch(() => { chatSettingsReady.current = true; });
  }, []);

  useEffect(() => {
    if (!chatSettingsReady.current) return;
    const timer = window.setTimeout(() => {
      apiRequest(`${API_BASE}/api/llm/chat-settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          active_tools: activeTools,
          active_skills: activeSkills,
          tts_rate: ttsRate,
          tts_pitch: ttsPitch,
        }),
      })
        // DENETİM (2026-10-07): önceki hâli hatayı tamamen yutuyordu
        // (`.catch(() => undefined)`) ve `apiRequest` non-ok'da throw etmediği
        // için 4xx/5xx de sessizce "başarılı" sayılıyordu — kullanıcı araç
        // seçiminin kaydedildiğini sanıyordu. Otomatik kayıt olduğu için
        // toast yok; en azından hata GÖRÜNÜR olsun (konsol + durum).
        .then((r) => { if (!r.ok) { console.error("chat-settings otomatik kaydı başarısız:", r.status); setChatSettingsSaveFailed(true); window.setTimeout(() => setChatSettingsSaveFailed(false), 4000); } })
        .catch((e) => { console.error("chat-settings otomatik kaydı başarısız:", e); setChatSettingsSaveFailed(true); window.setTimeout(() => setChatSettingsSaveFailed(false), 4000); });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [activeTools, activeSkills, ttsRate, ttsPitch]);

  // Sekme gizliyken yapılan yoklama anlamsız (veri zaten görünmüyor) ve pil/CPU
  // israfıdır → repo standardı `useVisibleInterval`. İlk yükleme ayrıca
  // effect ile tetiklenir (hook yalnız periyodik döngüyü kurar).
  const loadToolLogs = useCallback(() => {
    getJSON<{ logs?: ToolLog[] }>("/api/llm/tool-logs?limit=24")
      .then((data) => setLogs(data.logs || []))
      .catch(() => undefined);
  }, []);

  const loadSidePanels = useCallback(() => {
    Promise.all([
      getJSON<{ evaluations?: AgentEvaluation[] }>("/api/llm/evaluations?limit=8"),
      getJSON<{ instincts?: { status?: string }[] }>("/api/llm/instincts?limit=50"),
      getJSON<{ traces?: AgentTrace[] }>("/api/llm/agent-traces?limit=8"),
    ])
      .then(([evaluationData, instinctData, traceData]) => {
        setEvaluations(evaluationData.evaluations || []);
        setInstincts(instinctData.instincts || []);
        setTraces(traceData.traces || []);
      })
      // Promise.all: biri reddederse diğerleri de düşer. Bileşenler null-korumalı
      // olduğu için mevcut veri korunur; en kötü ihtimalle liste eski kalır.
      .catch(() => undefined);
  }, []);

  useEffect(() => { loadToolLogs(); }, [loadToolLogs]);
  useVisibleInterval(loadToolLogs, 3000);
  useEffect(() => { loadSidePanels(); }, [loadSidePanels]);
  useVisibleInterval(loadSidePanels, 5000);

  useEffect(() => {
    const checkLastResponse = () => {
      const sid = localStorage.getItem(CHAT_SESSION_KEY) || "";
      if (!sid) return;
      apiRequest(`${API_BASE}/api/llm/chat/last-response?session_id=${encodeURIComponent(sid)}`, { cache: "no-store" })
        .then((r) => r.ok ? r.json() : null)
        .then((data) => {
          if (data && data.response) {
            setMessages((prev) => {
              if (prev.length > 1 && prev[prev.length - 1].role === "assistant" && prev[prev.length - 1].content === data.response) return prev;
              return [...prev, { role: "assistant" as const, content: data.response, time: new Date().toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" }) }];
            });
          }
        })
        .catch(() => undefined);
    };
    checkLastResponse();
    const handler = () => { if (!document.hidden) checkLastResponse(); };
    document.addEventListener("visibilitychange", handler);
    return () => document.removeEventListener("visibilitychange", handler);
  }, []);

  const stickToBottomRef = useRef(true);
  const handleScroll = () => {
    const el = endRef.current?.parentElement;
    if (!el) return;
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };
  const handleWindowScroll = () => {
    const el = endRef.current?.parentElement;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const nearBottom = window.innerHeight + window.scrollY >=
      (el.scrollHeight + rect.top + window.scrollY) - 80;
    stickToBottomRef.current = nearBottom;
  };
  useEffect(() => {
    const el = endRef.current?.parentElement;
    if (!el) return;
    el.addEventListener("scroll", handleScroll, { passive: true });
    window.addEventListener("scroll", handleWindowScroll, { passive: true });
    return () => {
      el.removeEventListener("scroll", handleScroll);
      window.removeEventListener("scroll", handleWindowScroll);
    };
  }, []);
  useEffect(() => {
    if (stickToBottomRef.current)
      endRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
  }, [messages, busy]);

  useLiveMessages((msg: any) => {
    if (msg.type !== "model_activity") return;
    const d = msg.data || {};
    const text: string = typeof d.summary === "string" && d.summary
      ? d.summary
      : `${d.kind || "işlem"}: ${d.tool || ""}`;
    setActivities((current) => [{
      key: `${d.at || Date.now() / 1000}-${d.tool || d.kind}-${Math.random().toString(36).slice(2, 7)}`,
      kind: String(d.kind || "info"),
      text,
      time: new Date(toMs(d.at || Date.now() / 1000)).toLocaleTimeString("tr-TR"),
      success: d.success,
      duration_ms: d.duration_ms,
    }, ...current].slice(0, 40));
  }, ["model_activity"]);

  const sendMessage = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    const nowTime = new Date().toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
    const next = [...messages, { role: "user" as const, content: trimmed, time: nowTime }];
    setMessages(next);
    setInput("");
    setBusy(true);
    setError("");
    const controller = new AbortController();
    streamAbortRef.current = controller;
    try {
      setMessages([...next, { role: "assistant", content: "", time: nowTime }]);
      // Token optimizasyonu: Uzun sohbetlerde bağlam şişmesini önlemek için son 10 mesajı gönder
      const boundedMessages = next.slice(-10);
      await streamChat(
        `${API_BASE}/api/strategies/llm/chat`,
        boundedMessages,
        (delta) =>
          setMessages((current) => [
            ...current.slice(0, -1),
            {
              role: "assistant",
              content: (current[current.length - 1]?.content || "") + delta,
              time: nowTime,
            },
          ]),
        {
          active_tools: activeTools,
          active_skills: activeSkills,
          session_id: sessionId,
          username: username,
          user_role: role || "user",
          plain_turkish: true,
          max_tokens: 4096,
        },
        {
          signal: controller.signal,
          onEvent: ({ event, data }) => {
            // `data` artık `any` değil: `streamChat` olayı şemaya göre
            // daraltıyor (bkz. `lib/streamChat.ts`, `StreamDataMap`). Backend
            // alan adını değiştirirse buradaki `as` daraltması derleme hatası
            // verir; `numOrNull` de eksik/NaN alanı `null` yapar (UI "—").
            if (event === "watch_started") {
              setLivePriceWatch({ symbol: String((data as { symbol?: unknown }).symbol || ""), status: "connecting" });
            } else if (event === "price") {
              const p = data as {
                symbol?: unknown; price?: unknown; start_price?: unknown;
                change_pct?: unknown; high?: unknown; low?: unknown; samples?: unknown;
              };
              setLivePriceWatch({
                symbol: String(p.symbol || ""),
                price: numOrNull(p.price) ?? 0,
                startPrice: numOrNull(p.start_price) ?? 0,
                changePct: numOrNull(p.change_pct) ?? 0,
                high: numOrNull(p.high) ?? 0,
                low: numOrNull(p.low) ?? 0,
                samples: numOrNull(p.samples) ?? 0,
                status: "live",
              });
            } else if (event === "done" && (data as { watch_completed?: unknown }).watch_completed) {
              setLivePriceWatch((current) => current ? { ...current, status: "completed" } : current);
            }
          },
        },
      );
    } catch (e) {
      if (controller.signal.aborted) {
        setLivePriceWatch((current) => current ? { ...current, status: "stopped" } : current);
        return;
      }
      const message =
        e instanceof Error ? e.message : "LLM bağlantısı kurulamadı.";
      setError(message);
      setMessages([...next, { role: "assistant", content: message, time: nowTime }]);
    } finally {
      if (streamAbortRef.current === controller) streamAbortRef.current = null;
      setBusy(false);
    }
  };

  const send = (event?: FormEvent) => {
    event?.preventDefault();
    sendMessage(input);
  };

  const runUpsideScout = async () => {
    if (upsideScoutBusy || busy) return;
    setUpsideScoutBusy(true);
    setError("");
    try {
      const response = await apiRequest(`${API_BASE}/api/llm/upside-scout`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      let data: any;
      try {
        data = await response.json();
      } catch {
        const text = await response.text().catch(() => "");
        throw new Error(text.slice(0, 200) || `Sunucu hatası (HTTP ${response.status})`);
      }
      if (!response.ok || data.enabled === false) {
        throw new Error(data.detail || data.error || "Yükseliş keşfi başarısız");
      }
      const scout: ScoutResult = {
        symbols: Array.isArray(data.symbols) ? data.symbols : [],
        candidates: Array.isArray(data.candidates) ? data.candidates : [],
        generated_at: data.generated_at,
        journal_saved: data.journal_saved,
      };
      const scoreText = scout.candidates.length
        ? scout.candidates
            .map((c) => `${c.symbol} (${Number(c.upside_rank).toFixed(1)} puan)`)
            .join(", ")
        : scout.symbols.join(", ") || data.symbol;
      const nowTime = new Date().toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
      setMessages((current) => [
        ...current,
        {
          role: "user" as const,
          content: `🎯 EN HIZLI YÜKSELİŞ ANALİZİ: ${scoreText}`,
          time: nowTime,
        },
        {
          role: "assistant" as const,
          content: data.analysis || "Analiz üretilemedi.",
          scout,
          time: nowTime,
        },
      ]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Yükseliş keşfi başarısız");
    } finally {
      setUpsideScoutBusy(false);
    }
  };

  const runFastRise = async () => {
    if (fastRiseBusy || busy) return;
    setFastRiseBusy(true);
    setError("");
    try {
      const response = await apiRequest(`${API_BASE}/api/llm/fast-risers`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      let data: any;
      try {
        data = await response.json();
      } catch {
        const text = await response.text().catch(() => "");
        throw new Error(text.slice(0, 200) || `Sunucu hatası (HTTP ${response.status})`);
      }
      if (!response.ok || data.enabled === false) {
        throw new Error(data.detail || data.error || "Hız kısa listesi başarısız");
      }
      const fastRise: FastRiseResult = {
        velocity_top: Array.isArray(data.velocity_top) ? data.velocity_top : [],
        discovery_top: Array.isArray(data.discovery_top) ? data.discovery_top : [],
        lead_lag_active: Array.isArray(data.lead_lag_active) ? data.lead_lag_active : [],
        risk_off: data.risk_off,
        radar_age_sec: data.radar_age_sec,
        generated_at: data.generated_at,
        journal_saved: data.journal_saved,
      };
      const scoreText = fastRise.velocity_top
        ? fastRise.velocity_top
            .map((c) => `${c.symbol} (${Number(c.upside_rank).toFixed(1)} puan)`)
            .join(", ")
        : "";
      const nowTime = new Date().toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
      setMessages((current) => [
        ...current,
        {
          role: "user" as const,
          content: `🚀 EN HIZLI HANGİSİ? ${scoreText}`,
          time: nowTime,
        },
        {
          role: "assistant" as const,
          content: data.analysis || "Ölçülmüş kısa liste hazır; gerekçe için sorabilirsin.",
          fast_rise: fastRise,
          time: nowTime,
        },
      ]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Hız kısa listesi başarısız");
    } finally {
      setFastRiseBusy(false);
    }
  };

  const stopLiveWatch = () => {
    streamAbortRef.current?.abort();
    setLivePriceWatch((current) => current ? { ...current, status: "stopped" } : current);
  };

  const stopResponse = () => {
    streamAbortRef.current?.abort();
    setLivePriceWatch((current) => current ? { ...current, status: "stopped" } : current);
  };

  const startNewChat = () => {
    const nextSession = newSessionId();
    setMessages(starter);
    setInput("");
    setError("");
    setSessionId(nextSession);
    localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(starter));
    localStorage.setItem(CHAT_SESSION_KEY, nextSession);
  };

  const contextTokens = estimateTokens(messages);
  const contextRatio = contextTokens / CONTEXT_WINDOW_TOKENS;
  const contextTone =
    contextRatio >= 0.95
      ? "critical"
      : contextRatio >= 0.8
        ? "warning"
        : "normal";

  return (
    <div className="chat-page">
      <div className={`chat-layout ${controlsOpen ? "has-controls" : "controls-collapsed"}`}>
        <Card className="chat-conversation">
          {/* Üst Başlık & Kontrol Çubuğu */}
          <div className="chat-top-bar flex items-center justify-between gap-2 pb-2.5 mb-1.5 border-b border-bunker-800">
            <div className="flex items-center gap-2 min-w-0">
              <div className="w-7 h-7 sm:w-8 sm:h-8 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-center text-sm sm:text-base shrink-0">
                💬
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 sm:gap-2 flex-wrap">
                  <h1 className="font-mono text-xs sm:text-sm font-bold text-white tracking-wide truncate">
                    CHAT MERKEZİ
                  </h1>
                  <span className={`px-1.5 py-0.5 rounded text-[9px] sm:text-[10px] font-mono font-bold shrink-0 ${role === "admin" ? "bg-purple-500/20 text-purple-300 border border-purple-500/40" : "bg-emerald-500/20 text-neon-green border border-emerald-500/40"}`}>
                    {role === "admin" ? "🛡️ YÖNETİCİ" : "📈 TRADER"}
                  </span>
                  <span className="inline-flex items-center gap-1 text-[9px] sm:text-[10px] font-mono text-bunker-muted shrink-0">
                    <span className={`w-1.5 h-1.5 rounded-full ${busy ? "bg-amber-400 animate-ping" : "bg-neon-green"}`} />
                    {busy ? "YANITLANIYOR" : "HAZIR"}
                  </span>
                </div>
              </div>
            </div>

            <div className="flex items-center gap-1 sm:gap-2 shrink-0">
              <span className={`chat-context-meter text-[10px] sm:text-[11px] font-mono px-2 py-1 rounded bg-black/40 border border-bunker-800 hidden md:inline-block ${contextTone}`}>
                {Math.min(100, contextRatio * 100).toFixed(1)}% hafıza
              </span>
              <Button variant="secondary" onClick={startNewChat} className="text-[11px] sm:text-xs px-2 sm:px-2.5 py-1 sm:py-1.5 font-mono">
                ＋ YENİ
              </Button>
              <button
                type="button"
                onClick={() => setControlsOpen((v) => !v)}
                className={`ui-button ui-button-secondary text-[11px] sm:text-xs px-2 sm:px-2.5 py-1 sm:py-1.5 flex items-center gap-1 font-mono transition-colors ${controlsOpen ? "border-emerald-500/50 bg-emerald-500/15 text-neon-green font-bold" : ""}`}
                title={controlsOpen ? "Model Akışını Gizle" : "Model Akışını Göster"}
              >
                <span>⚡</span>
                <span className="hidden sm:inline">AKIŞ</span>
                {activities.length > 0 && (
                  <span className="w-3.5 h-3.5 sm:w-4 sm:h-4 rounded-full bg-emerald-500/30 text-neon-green text-[8px] sm:text-[9px] flex items-center justify-center font-bold">
                    {Math.min(activities.length, 99)}
                  </span>
                )}
              </button>
            </div>
          </div>

          {contextTone !== "normal" && (
            <div className={`chat-context-alert ${contextTone} mb-2`} role="status">
              <span>
                {contextTone === "critical"
                  ? "Context penceresi dolmaya çok yakın. Yeni sohbet başlatmanız önerilir."
                  : "Sohbet context penceresinin %80'ini geçti."}
              </span>
              <span>
                ~{contextTokens.toLocaleString("tr-TR")} / {CONTEXT_WINDOW_TOKENS.toLocaleString("tr-TR")} token
              </span>
            </div>
          )}

          {/* Mesaj Akışı */}
          <div className="chat-messages flex-1 overflow-y-auto space-y-3 p-1">
            {messages.length <= 1 && (
              <div className="chat-welcome-card card border-bunker-700/60 bg-gradient-to-br from-bunker-900/90 via-bunker-950/80 to-emerald-950/20 p-4 sm:p-5 shadow-xl mb-3">
                <div className="flex items-center gap-3 mb-3">
                  <div className="w-10 h-10 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-center text-xl">
                    📈
                  </div>
                  <div>
                    <h2 className="text-white font-mono font-bold text-sm sm:text-base flex items-center gap-2">
                      SCALPER AI <span className="text-xs px-2 py-0.5 rounded bg-emerald-500/20 text-neon-green border border-emerald-500/40">{role === "admin" ? "YÖNETİCİ MODU" : "UZMAN TRADER MODU"}</span>
                    </h2>
                    <p className="text-xs text-bunker-muted">
                      {username ? `Hoş geldin ${username}! ` : ""}Canlı Binance TR piyasa yönü, teknik seviyeler ve risk yönetimi için hazır.
                    </p>
                  </div>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-3 border-t border-bunker-800/80 text-xs">
                  <div className="flex items-start gap-2 text-bunker-muted">
                    <span className="text-neon-green font-bold">✓</span>
                    <span>Kapanmış mumlarla teyitli destek, direnç ve kırılım analizleri</span>
                  </div>
                  <div className="flex items-start gap-2 text-bunker-muted">
                    <span className="text-neon-green font-bold">✓</span>
                    <span>Hacim patlamaları, hız avcısı ve momentum tespitleri</span>
                  </div>
                  <div className="flex items-start gap-2 text-bunker-muted">
                    <span className="text-neon-green font-bold">✓</span>
                    <span>Net risk/ödül oranı, stop seviyeleri ve senaryo planları</span>
                  </div>
                  <div className="flex items-start gap-2 text-bunker-muted">
                    <span className="text-neon-green font-bold">✓</span>
                    <span>Mikrofon simgesine (🎙️) basarak sesli soru gönderebilirsiniz</span>
                  </div>
                </div>
              </div>
            )}

            {messages.map((message, index) => {
              const isUser = message.role === "user";
              return (
                <div
                  key={index}
                  className={`chat-message group flex gap-2.5 ${isUser ? "justify-end" : "justify-start"}`}
                >
                  {!isUser && (
                    <div className="chat-avatar shrink-0 w-8 h-8 rounded-xl bg-bunker-800 border border-emerald-500/40 text-neon-green flex items-center justify-center font-mono text-xs font-bold shadow-md">
                      AI
                    </div>
                  )}

                  <div className={`chat-bubble-container max-w-[92%] sm:max-w-[85%] flex flex-col ${isUser ? "items-end" : "items-start"}`}>
                    <div className="flex items-center gap-2 mb-1 px-1 text-[11px] font-mono text-bunker-muted">
                      <span className="font-semibold text-slate-300">
                        {isUser ? `SİZ ${username ? `(${username})` : ""}` : `Scalper ${role === "admin" ? "· Yönetici" : "· Uzman Trader"}`}
                      </span>
                      {message.time && <span>{message.time}</span>}
                    </div>

                    <div
                      className={`chat-bubble rounded-2xl px-4 py-3 text-sm leading-relaxed shadow-lg ${
                        isUser
                          ? "bg-gradient-to-br from-emerald-950/40 to-bunker-900 border border-emerald-500/30 text-emerald-100 rounded-tr-sm"
                          : "bg-bunker-900/95 border border-bunker-700/70 text-slate-200 rounded-tl-sm"
                      }`}
                    >
                      {message.scout ? (
                        <div className="space-y-2.5">
                          <UpsideScoutCard scout={message.scout} />
                          {message.content && <MarkdownMessage content={message.content} />}
                        </div>
                      ) : message.fast_rise ? (
                        <div className="space-y-2.5">
                          <FastRiseCard fastRise={message.fast_rise} />
                          {message.content && <MarkdownMessage content={message.content} />}
                        </div>
                      ) : (
                        <MarkdownMessage content={message.content} />
                      )}

                      {!isUser && message.content && (
                        <div className="flex items-center justify-end gap-1.5 mt-2.5 pt-2 border-t border-bunker-800/80 text-xs">
                          <button
                            type="button"
                            onClick={() => handleCopy(message.content, index)}
                            className="chat-action-btn"
                            title="Metni Kopyala"
                          >
                            <span>{copiedIndex === index ? "✓" : "📋"}</span>
                            <span>{copiedIndex === index ? "Kopyalandı" : "Kopyala"}</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => speakingIndex === index ? stopSpeaking() : void speak(message.content, index)}
                            className={`chat-action-btn ${speakingIndex === index ? "text-neon-green border-emerald-500/50 bg-emerald-500/10" : ""}`}
                            title={speakingIndex === index ? "Seslendirmeyi Durdur" : "Seslendir"}
                          >
                            <span>{speakingIndex === index ? "⏹" : "🔊"}</span>
                            <span>{speakingIndex === index ? "Durdur" : "Dinle"}</span>
                          </button>
                        </div>
                      )}
                      {isUser && (
                        <div className="flex items-center justify-end mt-1 opacity-0 group-hover:opacity-100 transition-opacity">
                          <button
                            type="button"
                            onClick={() => handleCopy(message.content, index)}
                            className="chat-action-btn text-[10px] py-0.5"
                            title="Mesajı Kopyala"
                          >
                            <span>{copiedIndex === index ? "✓" : "📋"}</span>
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {isUser && (
                    <div className="chat-avatar shrink-0 w-8 h-8 rounded-xl bg-emerald-500 text-black flex items-center justify-center font-mono text-xs font-bold shadow-md">
                      {username ? username.slice(0, 2).toUpperCase() : "SİZ"}
                    </div>
                  )}
                </div>
              );
            })}

            {busy && (
              <div className="my-3 transition-all duration-300">
                <AppLoader
                  variant="card"
                  label="SCALPER AI YANITI HAZIRLANIYOR…"
                  sublabel="Piyasa verileri, teknik seviyeler ve emir defteri derinliği analiz ediliyor"
                  className="!p-6 !bg-bunker-900/80 border-emerald-500/30"
                />
              </div>
            )}

            {livePriceWatch && (
              <div className="chat-price-watch mb-2" role="status" aria-live="polite">
                <div>
                  <p className="eyebrow">CANLI FİYAT TAKİBİ · {livePriceWatch.symbol}</p>
                  <strong>
                    {Number.isFinite(livePriceWatch.price)
                      ? `₺${livePriceWatch.price?.toLocaleString("tr-TR", { maximumFractionDigits: 8 })}`
                      : "Bağlanıyor…"}
                  </strong>
                  <span className={livePriceWatch.changePct == null || !Number.isFinite(livePriceWatch.changePct) ? "text-bunker-muted" : livePriceWatch.changePct >= 0 ? "text-neon-green" : "text-neon-red"}>
                    {Number.isFinite(livePriceWatch.changePct) ? `%${(livePriceWatch.changePct || 0) >= 0 ? "+" : ""}${livePriceWatch.changePct?.toFixed(3)}` : ""}
                  </span>
                </div>
                <div className="chat-price-watch-range">
                  <span>Düşük: {livePriceWatch.low ?? "—"}</span>
                  <span>Yüksek: {livePriceWatch.high ?? "—"}</span>
                  <span>Örnek: {livePriceWatch.samples ?? 0}</span>
                </div>
                {busy && livePriceWatch.status !== "completed" && (
                  <Button variant="secondary" onClick={stopLiveWatch}>TAKİBİ DURDUR</Button>
                )}
              </div>
            )}

            <div ref={endRef} />
          </div>

          {/* Hızlı İşlemler & Soru Önerileri (Kompakt Tek Satır) */}
          <div className="chat-quick-toolbar flex items-center gap-1.5 my-1.5 overflow-x-auto pb-1 scrollbar-none" aria-label="Hızlı soru ve keşif önerileri">
            <button
              type="button"
              className="shrink-0 flex items-center gap-1 px-2.5 py-1 rounded-full bg-emerald-500/20 border border-emerald-500/40 hover:bg-emerald-500/30 text-neon-green text-[11px] font-mono font-bold transition-all disabled:opacity-40 shadow-sm"
              onClick={runUpsideScout}
              disabled={upsideScoutBusy || busy}
              title="En Hızlı Yükseliş Analizi (5dk + 15dk)"
            >
              {upsideScoutBusy ? (
                <span className="flex items-center gap-1">
                  <span className="upside-scout-spinner" />
                  <span>KEŞFEDİLİYOR…</span>
                </span>
              ) : (
                <span className="flex items-center gap-1">
                  <span>🎯</span>
                  <span>5D+15D YÜKSELİŞ KEŞFİ</span>
                </span>
              )}
            </button>

            <button
              type="button"
              className="shrink-0 flex items-center gap-1 px-2.5 py-1 rounded-full bg-amber-500/20 border border-amber-500/40 hover:bg-amber-500/30 text-amber-300 text-[11px] font-mono font-bold transition-all disabled:opacity-40 shadow-sm"
              onClick={runFastRise}
              disabled={fastRiseBusy || busy}
              title="En Hızlı Hangisi? (ölçülmüş kısa liste + kısa yorum)"
            >
              {fastRiseBusy ? (
                <span className="flex items-center gap-1">
                  <span className="upside-scout-spinner" />
                  <span>HESAPLANIYOR…</span>
                </span>
              ) : (
                <span className="flex items-center gap-1">
                  <span>🚀</span>
                  <span>EN HIZLI HANGİSİ</span>
                </span>
              )}
            </button>

            {QUICK_PROMPTS.map((item, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => sendMessage(item.prompt)}
                disabled={busy}
                className="shrink-0 flex items-center gap-1 px-2.5 py-1 rounded-full bg-bunker-900/80 border border-bunker-700/70 hover:border-emerald-500/50 hover:bg-emerald-950/30 text-slate-300 hover:text-neon-green text-[11px] font-mono transition-all disabled:opacity-40"
              >
                <span>{item.icon}</span>
                <span>{item.label}</span>
              </button>
            ))}
          </div>

          {/* Mesaj Yazma & Sesli Giriş Bölümü */}
          <div className="chat-composer-section pt-1">
            {/* Canlı Ses Kaydı Paneli */}
            {isListening && (
              <div className="chat-voice-panel card mb-2 border-red-500/50 bg-gradient-to-r from-red-950/40 via-bunker-900/95 to-bunker-950 p-3 shadow-2xl rounded-xl">
                <div className="flex items-center justify-between gap-3 mb-2">
                  <div className="flex items-center gap-2.5">
                    <span className="relative flex h-3 w-3">
                      <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-red-400 opacity-75"></span>
                      <span className="relative inline-flex rounded-full h-3 w-3 bg-red-500"></span>
                    </span>
                    <span className="text-xs font-mono font-bold text-red-400 uppercase tracking-wider">
                      Ses Kaydediliyor (tr-TR)
                    </span>
                    <div className="flex items-end gap-1 h-4 ml-1" aria-hidden="true">
                      <span className="w-1 bg-red-400 rounded-full animate-voice-bar-1" />
                      <span className="w-1 bg-red-400 rounded-full animate-voice-bar-2" />
                      <span className="w-1 bg-red-400 rounded-full animate-voice-bar-3" />
                      <span className="w-1 bg-red-400 rounded-full animate-voice-bar-4" />
                      <span className="w-1 bg-red-400 rounded-full animate-voice-bar-5" />
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => stopListening("cancel")}
                      className="text-xs text-bunker-muted hover:text-white px-2 py-1 rounded bg-bunker-800/80 hover:bg-bunker-700 transition-colors font-mono"
                    >
                      ✕ İptal
                    </button>
                    <button
                      type="button"
                      onClick={() => stopListening("insert")}
                      className="text-xs text-yellow-300 hover:text-yellow-200 px-2.5 py-1 rounded bg-yellow-500/20 border border-yellow-500/40 hover:bg-yellow-500/30 transition-colors font-mono font-semibold"
                    >
                      ✏️ Düzenle
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        const fullText = ((speechTranscript || "") + (speechInterim ? " " + speechInterim : "")).trim();
                        handleVoiceSend(fullText);
                      }}
                      disabled={!((speechTranscript || "") + (speechInterim || "")).trim()}
                      className="text-xs text-black bg-neon-green hover:bg-emerald-400 px-3 py-1 rounded font-mono font-bold transition-all disabled:opacity-40 flex items-center gap-1"
                    >
                      <span>➤</span>
                      <span>Gönder</span>
                    </button>
                  </div>
                </div>
                <div className="min-h-[2.2rem] max-h-24 overflow-y-auto rounded bg-black/50 p-2.5 text-xs font-mono border border-bunker-800/80">
                  <span className="text-white font-medium">{speechTranscript}</span>
                  <span className="text-bunker-muted italic ml-1">{speechInterim || (speechTranscript ? "" : "Mikrofon dinliyor… konuşmaya başlayın")}</span>
                </div>
              </div>
            )}

            {/* Metin & Ses Giriş Formu */}
            <form onSubmit={send} className="chat-input-form relative">
              <div className="flex items-end gap-2 p-2 bg-bunker-900/95 border border-bunker-700/80 rounded-xl focus-within:border-emerald-500/70 focus-within:ring-1 focus-within:ring-emerald-500/30 transition-all shadow-xl backdrop-blur-md">
                {/* Mikrofon Tuşu */}
                <button
                  type="button"
                  onClick={() => isListening ? stopListening("insert") : startListening()}
                  className={`chat-mic-btn ${isListening ? "is-active" : ""}`}
                  title={isListening ? "Kaydı Durdur ve Düzenle" : "Sesli Mesaj Gönder (tr-TR)"}
                  aria-label="Sesli mesaj"
                  disabled={busy}
                >
                  <span className="text-base leading-none">{isListening ? "⏹" : "🎙️"}</span>
                  {isListening && <span className="mic-pulse-ring" />}
                </button>

                {/* Mesaj Metin Alanı */}
                <textarea
                  aria-label="Asistana mesaj yaz"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder={isListening ? "Mikrofon dinliyor… konuşabilirsiniz" : "Bir soru sor… örn. BTC/TRY direnç ve trend analizi yap (veya 🎙️ ile sesli sor)"}
                  rows={1}
                  disabled={busy}
                  className="flex-1 bg-transparent border-0 text-white placeholder-bunker-muted resize-none text-sm py-2 px-1 max-h-36 min-h-[38px] leading-relaxed outline-none font-sans"
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      if (!busy && input.trim()) {
                        sendMessage(input);
                      }
                    }
                  }}
                />

                {/* Gönder / Durdur Butonu */}
                {busy ? (
                  <Button
                    variant="danger"
                    type="button"
                    onClick={stopResponse}
                    className="text-xs px-3 py-2 shrink-0 font-mono font-bold"
                    title="Yanıtı Durdur"
                  >
                    ⏹ DURDUR
                  </Button>
                ) : (
                  <Button
                    variant="primary"
                    type="submit"
                    disabled={!input.trim()}
                    className="text-xs px-3.5 py-2 shrink-0 font-mono font-bold flex items-center gap-1.5 disabled:opacity-40"
                    title="Gönder (Enter)"
                  >
                    <span>GÖNDER</span>
                    <span className="text-xs">➤</span>
                  </Button>
                )}
              </div>

              <div className="hidden sm:flex items-center justify-between text-[10px] text-bunker-muted mt-1 px-1 font-mono">
                <span>💡 Enter: Gönder · Shift+Enter: Yeni Satır · 🎙️: Sesli Mesaj</span>
                {input.length > 0 && <span>{input.length} karakter</span>}
              </div>
            </form>
            {error && <p className="mt-2 text-xs text-neon-red font-mono bg-red-950/20 border border-red-500/30 p-2 rounded">{error}</p>}
            {chatSettingsSaveFailed && <p className="mt-2 text-xs text-neon-red font-mono bg-red-950/20 border border-red-500/30 p-2 rounded">Araç/yetki ayarları kaydedilemedi — seçimleriniz kalıcı olmayabilir.</p>}
          </div>
        </Card>

        {/* Mobil Arka Plan Karartması (Akış açıkken) */}
        {controlsOpen && (
          <div
            className="fixed inset-0 bg-black/60 backdrop-blur-sm z-40 md:hidden"
            onClick={() => setControlsOpen(false)}
            aria-hidden="true"
          />
        )}

        {/* Sağ Panel: Model Akışı & Arka Plan Etkinlikleri */}
        <Card className={`chat-controls ${controlsOpen ? "is-open" : "is-closed"}`}>
          <div className="chat-controls-header flex items-center justify-between gap-2 pb-2 border-b border-bunker-800">
            <div>
              <p className="eyebrow">ARKA PLAN İŞLERİ</p>
              <h2 className="font-mono text-sm font-bold text-white flex items-center gap-2">
                <span>MODEL AKIŞI</span>
                <span className="w-2 h-2 rounded-full bg-neon-green animate-pulse" />
              </h2>
            </div>
            <div className="flex items-center gap-1.5">
              {role === "admin" && (
                <Link href="/settings?tab=chat" className="ui-button ui-button-secondary text-[10px] px-2 py-1 font-mono" style={{ textDecoration: "none" }}>
                  ⚙ AYARLAR
                </Link>
              )}
              <button
                type="button"
                onClick={() => setControlsOpen(false)}
                className="text-bunker-muted hover:text-white text-xs px-2 py-1 rounded bg-bunker-800 hover:bg-bunker-700 transition-colors"
                title="Paneli Kapat"
              >
                ✕
              </button>
            </div>
          </div>

          <button
            type="button"
            className="chat-controls-toggle"
            onClick={() => setControlsOpen((v) => !v)}
            aria-expanded={controlsOpen}
            aria-controls="chat-controls-body"
          >
            <span className="chat-controls-toggle-label">
              <span>
                <span className="eyebrow block text-left">ARKA PLAN İŞLERİ</span>
                <span className="block text-left font-mono text-sm font-bold text-white">MODEL AKIŞI</span>
              </span>
              <span className="chat-controls-toggle-icon" aria-hidden="true">{controlsOpen ? "−" : "+"}</span>
            </span>
          </button>

          <div id="chat-controls-body" className="chat-controls-body">
            {ttsPersistent === false && (
              <p role="status" className="mb-2 rounded-lg border border-yellow-400/40 bg-yellow-400/10 px-2.5 py-1.5 text-[10px] leading-snug text-yellow-300">
                ⚠ {TTS_PERSIST_WARNING}
              </p>
            )}
            <div className="chat-log-panel">
              <div className="flex items-center justify-between mb-2">
                <p className="eyebrow">CANLI ETKİNLİK AKIŞI</p>
                <span className="status-dot" />
              </div>
              <div className="model-activity-stream" aria-live="polite">
                {activities.length === 0 && (
                  <p className="text-xs text-bunker-muted">$ Model boşta; bir şey sorduğunda araç çağrıları ve hesaplamalar buraya akmaya başlar…</p>
                )}
                {activities.map((a) => (
                  <div key={a.key} className={`model-activity-row ${a.kind === "tool" ? (a.success ? "ok" : "err") : a.kind}`}>
                    <span className="text-bunker-muted text-[10px] font-mono shrink-0">{a.time}</span>
                    <span className="min-w-0 flex-1">{a.text}</span>
                    {a.kind === "tool" && a.duration_ms != null && (
                      <span className={a.success ? "text-neon-green text-[10px] shrink-0" : "text-neon-red text-[10px] shrink-0"}>
                        {Math.round(a.duration_ms)}ms
                      </span>
                    )}
                  </div>
                ))}
                <div ref={activityEndRef} />
              </div>
            </div>

            <div className="chat-log-panel">
              <p className="eyebrow mb-2">ÖZET PERFORMANS</p>
              <div className="chat-trace-grid grid grid-cols-3 gap-2 text-[10px] font-mono">
                <span className="rounded border border-bunker-700 p-2 text-center">
                  <span className="block text-bunker-muted">Trace</span>
                  <span className="text-white font-bold">{traces.length}</span>
                </span>
                <span className="rounded border border-bunker-700 p-2 text-center">
                  <span className="block text-bunker-muted">Eval</span>
                  <span className="text-neon-green font-bold">
                    {evaluations.filter((item) => item.passed).length}/{evaluations.length || 0}
                  </span>
                </span>
                <span
                  className="rounded border border-bunker-700 p-2 text-center"
                  title="Kesinleşen (aktif/onaylı) / Toplam öğrenilen kural (adaylar dahil)"
                >
                  <span className="block text-bunker-muted">Kural</span>
                  <span className="text-white font-bold tabular-nums">
                    {instincts.filter((item) => item?.status === "active" || item?.status === "approved").length}/
                    {instincts.length}
                  </span>
                </span>
              </div>
            </div>
          </div>
        </Card>
      </div>

      <footer className="chat-footer hidden sm:flex">
        <span>SCALPERAGENT · CHAT & SESLİ ASİSTAN</span>
        <span className="chat-footer-status">
          <span className="status-dot" /> PAPER ONLY · CANLI PUBLIC DATA
        </span>
      </footer>
    </div>
  );
}

export default function ChatPage() {
  return <ChatPageInner />;
}
