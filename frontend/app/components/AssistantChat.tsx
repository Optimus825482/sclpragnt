"use client";

import { FormEvent, RefObject, useCallback, useEffect, useRef, useState } from "react";
import { API_BASE, apiRequest, getJSON } from "../lib/api";
import { toMs } from "../lib/format";
import { inspectTtsSettings, TTS_PERSIST_WARNING } from "../lib/ttsSettings";
import { useVisibleInterval } from "../lib/useVisibleInterval";
import { useModalA11y } from "../lib/useModalA11y";
import MarkdownMessage from "../components/MarkdownMessage";
import SymbolLink from "../components/SymbolLink";
import { streamChat, numOrNull } from "../lib/streamChat";
import { useLiveMessages } from "../lib/liveSocket";
import Link from "next/link";
import { useAuth } from "../lib/auth";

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

type Message = {
  role: "user" | "assistant";
  content: string;
  scout?: ScoutResult;
  time?: string;
  /** Karşılama mesajı: metin kullanıcının adıyla çizim anında üretilir. */
  welcome?: boolean;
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
    // Asistan analiz yaparken kullanan tahmin, türev, makro, haber ve dış veri
    // araçları. Sunucu bunları her zaman açık tutar; liste yalnız arayüz tutarlılığı içindir.
    "Analiz Motorları ve Dış Veri",
    [
      "get_orderbook_pressure",
      "get_master_surge_prediction",
      "get_ml_price_forecast",
      "get_surge_learning_bias",
      "get_derivatives_intel",
      "get_macro_market_sentiment",
      "get_crypto_news_catalysts",
      "get_symbol_recent_outcomes",
      "get_coin_fundamentals",
      "get_global_crypto_market",
      "get_global_price_check",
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

type Suggestion = { icon: string; title: string; hint: string; prompt?: string; prefill?: string };

/** Sade dille yazılmış başlangıç önerileri (teknik terim yok). */
const SUGGESTIONS: readonly Suggestion[] = [
  {
    icon: "📈",
    title: "Piyasa nasıl?",
    hint: "Genel görünüm ve öne çıkan coinler",
    prompt: "Binance TR piyasasının güncel durumunu, öne çıkan coinleri ve genel yönü sade bir dille özetler misin?",
  },
  {
    icon: "⚡",
    title: "Hızlı yükselenler",
    hint: "Şu an en çok hareket eden coinler",
    prompt: "Şu anda en hızlı yükselen ve alım ilgisi artan TRY çiftleri hangileri? Nedenini ve dikkat edilecek seviyeleri kısaca anlat.",
  },
  {
    icon: "🔍",
    title: "Bir coini incele",
    hint: "Örn. INIT, BTC, SOL",
    prefill: "için kısa vadeli analiz yapar mısın? Şu an ne oluyor, bundan sonra ne olabilir?",
  },
  {
    icon: "🛡️",
    title: "Risk nerede?",
    hint: "Dikkat edilecek durumlar",
    prompt: "Şu an piyasada dikkat etmem gereken riskler neler? Bitcoin'in yönü ve genel ruh hali nasıl?",
  },
  {
    icon: "💼",
    title: "Portföyüm",
    hint: "Açık pozisyonlar ve durum",
    prompt: "Paper portföyümün ve açık pozisyonlarımın durumunu sade bir dille özetler misin?",
  },
  {
    icon: "📊",
    title: "Sistem nasıl gidiyor?",
    hint: "Stratejilerin genel performansı",
    prompt: "Aktif stratejilerin genel performansını ve başarı oranını sade bir dille özetler misin?",
  },
] as const;

const LEGACY_STARTER =
  "Hazır. Binance TR piyasası, trend yönü, kritik seviyeler veya strateji analizi hakkında ne araştırmak istersin?";

const starter: Message[] = [{ role: "assistant", content: "", welcome: true, time: "Şimdi" }];

const isWelcomeMessage = (message: Message | undefined, index: number) =>
  index === 0 && message?.role === "assistant" && (message.welcome === true || message.content === LEGACY_STARTER);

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

function AssistantIcon({ size = 20 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3l1.9 4.7L18.6 9.6l-4.7 1.9L12 16.2l-1.9-4.7L5.4 9.6l4.7-1.9L12 3z" />
      <path d="M19 15l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2z" />
    </svg>
  );
}

function UpsideScoutCard({ scout, isAdmin }: { scout: ScoutResult; isAdmin: boolean }) {
  const candidates = scout.candidates || [];
  if (!candidates.length && !scout.symbols.length) return null;
  return (
    <div className="asst-scout">
      <h4>
        En hızlı yükselen adaylar
        {scout.generated_at ? (
          <span style={{ fontWeight: 400, marginLeft: ".4rem", color: "var(--a-muted)" }}>
            · {new Date(toMs(scout.generated_at)).toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" })}
          </span>
        ) : null}
      </h4>
      <div className="asst-scout-grid">
        {candidates.map((candidate) => {
          const m5 = candidate.profiles?.["5m"];
          const m15 = candidate.profiles?.["15m"];
          return (
            <div key={candidate.symbol} className="asst-scout-item">
              <div className="row">
                <SymbolLink symbol={candidate.symbol} />
                <span className="asst-pos">{Number(candidate.upside_rank || 0).toFixed(1)} puan</span>
              </div>
              <div className="row">
                <span>Fiyat</span>
                <span>₺{fmtScoutPrice(candidate.current_price)}</span>
              </div>
              <div className="row">
                <span>Beklenen artış</span>
                <span>+%{Number(candidate.target_pct || 0).toFixed(2)}</span>
              </div>
              <div className="row">
                <span>5 dk / 15 dk</span>
                <span>
                  {m5 ? `+%${Number(m5.target_pct || 0).toFixed(1)}` : "—"} / {m15 ? `+%${Number(m15.target_pct || 0).toFixed(1)}` : "—"}
                </span>
              </div>
              {isAdmin && candidate.ml_hit_probability != null && (
                <div className="row">
                  <span>ML olasılık</span>
                  <span>%{(Number(candidate.ml_hit_probability) * 100).toFixed(1)}</span>
                </div>
              )}
            </div>
          );
        })}
      </div>
      <small>Coin adına dokununca grafik açılır. Bu yalnızca bir tarama sonucudur, kesin sonuç değildir.</small>
    </div>
  );
}

type AssistantChatProps = {
  /** Sayfa içi gömülü (yüzen panel) kullanım: tam yükseklik, kapatma düğmesi. */
  embedded?: boolean;
  onClose?: () => void;
};

export default function AssistantChat({ embedded = false, onClose }: AssistantChatProps = {}) {
  const { username, role } = useAuth();
  const isAdmin = role === "admin";
  const inputRef = useRef<HTMLTextAreaElement>(null);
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
    if (!chatSettingsReady.current || !isAdmin) return;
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
  }, [activeTools, activeSkills, ttsRate, ttsPitch, isAdmin]);

  // Sekme gizliyken yapılan yoklama anlamsız (veri zaten görünmüyor) ve pil/CPU
  // israfıdır → repo standardı `useVisibleInterval`. İlk yükleme ayrıca
  // effect ile tetiklenir (hook yalnız periyodik döngüyü kurar).
  const loadToolLogs = useCallback(() => {
    if (!isAdmin) return;
    getJSON<{ logs?: ToolLog[] }>("/api/llm/tool-logs?limit=24")
      .then((data) => setLogs(data.logs || []))
      .catch(() => undefined);
  }, [isAdmin]);

  const loadSidePanels = useCallback(() => {
    if (!isAdmin) return;
    Promise.all([
      getJSON<{ evaluations?: AgentEvaluation[] }>("/api/llm/evaluations?limit=8"),
      getJSON<{ instincts?: unknown[] }>("/api/llm/instincts?status=active&limit=6"),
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
  }, [isAdmin]);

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
    // Karşılama ekranında (tek mesaj) en üstte kal; yalnız konuşma başlayınca alta yapış.
    if (stickToBottomRef.current && messages.length > 1)
      endRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
  }, [messages, busy]);

  useLiveMessages((msg: any) => {
    if (msg.type !== "model_activity" || !isAdmin) return;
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
          plain_turkish: !isAdmin,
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

  const pickSuggestion = (item: Suggestion) => {
    if (busy) return;
    if (item.prompt) {
      void sendMessage(item.prompt);
      return;
    }
    setInput(` ${item.prefill || ""}`);
    window.setTimeout(() => {
      const el = inputRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(0, 0);
    }, 0);
  };

  const sheetA11y = useModalA11y(controlsOpen, () => setControlsOpen(false), "Teknik ayrıntılar");
  const welcomeOnly = messages.length <= 1 && isWelcomeMessage(messages[0], 0);
  const greetingName = username ? username : "";
  const lastMessage = messages[messages.length - 1];
  const waitingFirstToken = busy && lastMessage?.role === "assistant" && !lastMessage.content;
  const canSend = !!input.trim() && !busy;

  return (
    <div className={`asst-page${embedded ? " embedded" : ""}`}>
      <header className="asst-header">
        <div className="asst-avatar" aria-hidden="true"><AssistantIcon /></div>
        <div className="asst-head-text">
          <h1>Asistan</h1>
          <p className="asst-sub">
            <span className={`asst-dot ${busy ? "busy" : ""}`} aria-hidden="true" />
            <span>{busy ? "Yanıt hazırlanıyor…" : "Canlı piyasa asistanı"}</span>
          </p>
        </div>
        <div className="asst-head-actions">
          {isAdmin && (
            <button type="button" className={`asst-btn ghost ${controlsOpen ? "active" : ""}`} onClick={() => setControlsOpen(true)} aria-haspopup="dialog">
              Ayrıntılar{activities.length > 0 ? ` (${Math.min(activities.length, 99)})` : ""}
            </button>
          )}
          <button type="button" className="asst-btn" onClick={startNewChat}>
            Yeni sohbet
          </button>
          {embedded && onClose && (
            <button type="button" className="asst-btn icon" onClick={onClose} aria-label="Asistanı kapat" title="Kapat">
              ✕
            </button>
          )}
        </div>
      </header>

      <div className="asst-scroll" role="log" aria-live="polite" aria-label="Sohbet">
        {welcomeOnly ? (
          <section className="asst-hero">
            <div className="asst-avatar" aria-hidden="true"><AssistantIcon size={26} /></div>
            <h2>{greetingName ? `Merhaba ${greetingName}` : "Merhaba"}</h2>
            <p>
              Piyasayı birlikte inceleyelim. Bir konu seçin ya da merak ettiğiniz coini yazın.
              Analizde uygulamadaki tüm sistemleri ve gerekirse dış piyasa verilerini kullanırım.
            </p>
            <div className="asst-suggest">
              {SUGGESTIONS.map((item) => (
                <button key={item.title} type="button" className="asst-suggest-card" onClick={() => pickSuggestion(item)} disabled={busy}>
                  <span className="ico" aria-hidden="true">{item.icon}</span>
                  <span>
                    <strong>{item.title}</strong>
                    <small>{item.hint}</small>
                  </span>
                </button>
              ))}
            </div>
          </section>
        ) : (
          messages.map((message, index) => {
            if (isWelcomeMessage(message, index)) return null;
            const isUser = message.role === "user";
            const isLast = index === messages.length - 1;
            if (!isUser && isLast && !message.content && busy) {
              return (
                <div key={index} className="asst-msg assistant">
                  <div className="asst-avatar sm" aria-hidden="true"><AssistantIcon size={16} /></div>
                  <div className="asst-typing" role="status">
                    <span aria-hidden="true"><i /><i /><i /></span>
                    <span>Piyasa verilerini inceliyorum…</span>
                  </div>
                </div>
              );
            }
            return (
              <div key={index} className={`asst-msg ${isUser ? "user" : "assistant"}`}>
                {!isUser && <div className="asst-avatar sm" aria-hidden="true"><AssistantIcon size={16} /></div>}
                <div className="asst-col">
                  <div className="asst-meta">
                    <b>{isUser ? username || "Siz" : "Asistan"}</b>
                    {message.time ? ` · ${message.time}` : ""}
                  </div>
                  <div className="asst-bubble">
                    {message.scout ? (
                      <>
                        <UpsideScoutCard scout={message.scout} isAdmin={isAdmin} />
                        {message.content && <MarkdownMessage content={message.content} />}
                      </>
                    ) : isUser ? (
                      <span style={{ whiteSpace: "pre-wrap" }}>{message.content}</span>
                    ) : (
                      <MarkdownMessage content={message.content} />
                    )}
                  </div>
                  {!isUser && message.content && !(busy && isLast) && (
                    <div className="asst-actions">
                      <button type="button" className="asst-btn ghost" onClick={() => handleCopy(message.content, index)}>
                        {copiedIndex === index ? "✓ Kopyalandı" : "Kopyala"}
                      </button>
                      <button
                        type="button"
                        className={`asst-btn ghost ${speakingIndex === index ? "active" : ""}`}
                        onClick={() => (speakingIndex === index ? stopSpeaking() : void speak(message.content, index))}
                      >
                        {speakingIndex === index ? "⏹ Durdur" : "🔊 Dinle"}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            );
          })
        )}

        {livePriceWatch && (
          <div className="asst-watch" role="status" aria-live="polite">
            <div>
              <small>Canlı fiyat takibi · {livePriceWatch.symbol}</small>
              <strong>
                {Number.isFinite(livePriceWatch.price)
                  ? `₺${livePriceWatch.price?.toLocaleString("tr-TR", { maximumFractionDigits: 8 })}`
                  : "Bağlanıyor…"}
              </strong>{" "}
              <span className={Number.isFinite(livePriceWatch.changePct) && (livePriceWatch.changePct || 0) >= 0 ? "asst-pos" : ""}>
                {Number.isFinite(livePriceWatch.changePct) ? `%${(livePriceWatch.changePct || 0) >= 0 ? "+" : ""}${livePriceWatch.changePct?.toFixed(3)}` : ""}
              </span>
            </div>
            <small>
              En düşük {livePriceWatch.low ?? "—"} · En yüksek {livePriceWatch.high ?? "—"}
            </small>
            {busy && livePriceWatch.status !== "completed" && (
              <button type="button" className="asst-btn" onClick={stopLiveWatch}>Takibi durdur</button>
            )}
          </div>
        )}
        <div ref={endRef} />
      </div>

      <div className="asst-dock">
        {contextTone !== "normal" && (
          <div className="asst-notice" role="status">
            <span>
              {contextTone === "critical"
                ? "Sohbet çok uzadı. Daha doğru yanıtlar için yeni bir sohbet başlatmanız önerilir."
                : "Sohbet uzamaya başladı. Yeni bir konuya geçecekseniz yeni sohbet açabilirsiniz."}
            </span>
            <button type="button" className="asst-btn" onClick={startNewChat}>Yeni sohbet</button>
          </div>
        )}

        {!welcomeOnly && (
          <div className="asst-chips" aria-label="Hızlı öneriler">
            <button type="button" className="asst-chip" onClick={runUpsideScout} disabled={upsideScoutBusy || busy}>
              <span aria-hidden="true">🎯</span>
              {upsideScoutBusy ? "Taranıyor…" : "En hızlı yükselenler"}
            </button>
            {SUGGESTIONS.map((item) => (
              <button key={item.title} type="button" className="asst-chip" onClick={() => pickSuggestion(item)} disabled={busy}>
                <span aria-hidden="true">{item.icon}</span>
                {item.title}
              </button>
            ))}
          </div>
        )}

        {isListening && (
          <div className="asst-voice" role="status">
            <div className="asst-voice-top">
              <span>● Dinleniyor…</span>
              <span style={{ display: "flex", gap: ".4rem" }}>
                <button type="button" className="asst-btn ghost" onClick={() => stopListening("cancel")}>İptal</button>
                <button type="button" className="asst-btn" onClick={() => stopListening("insert")}>Düzenle</button>
                <button
                  type="button"
                  className="asst-btn primary"
                  onClick={() => handleVoiceSend(((speechTranscript || "") + (speechInterim ? ` ${speechInterim}` : "")).trim())}
                  disabled={!((speechTranscript || "") + (speechInterim || "")).trim()}
                >
                  Gönder
                </button>
              </span>
            </div>
            <div className="asst-voice-text">
              <span>{speechTranscript}</span>{" "}
              <em>{speechInterim || (speechTranscript ? "" : "Konuşmaya başlayabilirsiniz")}</em>
            </div>
          </div>
        )}

        <form onSubmit={send}>
          <div className="asst-composer">
            <button
              type="button"
              className={`asst-btn icon asst-mic ${isListening ? "on" : ""}`}
              onClick={() => (isListening ? stopListening("insert") : startListening())}
              aria-label={isListening ? "Kaydı durdur" : "Sesle yaz"}
              title={isListening ? "Kaydı durdur" : "Sesle yaz"}
              disabled={busy}
            >
              {isListening ? "⏹" : "🎙️"}
            </button>
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={isListening ? "Dinleniyor…" : "Sorunuzu yazın…"}
              aria-label="Mesajınız"
              rows={1}
              disabled={busy}
              enterKeyHint="send"
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  if (canSend) sendMessage(input);
                }
              }}
            />
            {busy ? (
              <button type="button" className="asst-btn icon danger" onClick={stopResponse} aria-label="Yanıtı durdur" title="Yanıtı durdur">⏹</button>
            ) : (
              <button type="submit" className="asst-btn icon primary" disabled={!canSend} aria-label="Gönder" title="Gönder">➤</button>
            )}
          </div>
          <p className="asst-hint">
            <span className="kbd">Enter: gönder · Shift+Enter: yeni satır</span>
            <span>Sanal (paper) işlem · canlı piyasa verisi</span>
          </p>
        </form>
        {error && <p className="asst-error" role="alert">{error}</p>}
        {isAdmin && chatSettingsSaveFailed && (
          <p className="asst-error" role="alert">Araç ayarları kaydedilemedi; seçimleriniz kalıcı olmayabilir.</p>
        )}
      </div>

      {isAdmin && controlsOpen && (
        <div className="asst-sheet-backdrop" onClick={() => setControlsOpen(false)}>
          <div
            className="asst-sheet"
            role="dialog"
            aria-modal="true"
            aria-label={sheetA11y.label}
            ref={sheetA11y.ref as RefObject<HTMLDivElement>}
            tabIndex={-1}
            onKeyDown={sheetA11y.onKeyDown}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="asst-sheet-head">
              <h3>Teknik ayrıntılar</h3>
              <span style={{ display: "flex", gap: ".4rem" }}>
                <Link href="/settings?tab=chat" className="asst-btn ghost" style={{ textDecoration: "none" }}>Ayarlar</Link>
                <button type="button" className="asst-btn" onClick={() => setControlsOpen(false)}>Kapat</button>
              </span>
            </div>
            {ttsPersistent === false && <p className="asst-warn" role="status">⚠ {TTS_PERSIST_WARNING}</p>}
            <h4>Canlı etkinlik akışı</h4>
            <div className="asst-feed" aria-live="polite">
              {activities.length === 0 && <p style={{ margin: 0, color: "var(--a-muted)" }}>Henüz etkinlik yok. Bir soru sorduğunuzda araç çağrıları burada görünür.</p>}
              {activities.map((a) => (
                <div key={a.key} className={`row ${a.kind === "tool" && !a.success ? "err" : ""}`}>
                  <time>{a.time}</time>
                  <span style={{ minWidth: 0, flex: 1 }}>{a.text}</span>
                  {a.kind === "tool" && a.duration_ms != null && <span>{Math.round(a.duration_ms)} ms</span>}
                </div>
              ))}
              <div ref={activityEndRef} />
            </div>
            <h4>Özet</h4>
            <div className="asst-stats">
              <span className="asst-stat"><b>{traces.length}</b>İzleme</span>
              <span className="asst-stat"><b>{evaluations.filter((item) => item.passed).length}/{evaluations.length || 0}</b>Değerlendirme</span>
              <span className="asst-stat"><b>{instincts.length}</b>Kural</span>
            </div>
            <h4>Bağlam</h4>
            <p style={{ margin: 0, fontSize: ".82rem", color: "var(--a-muted)" }}>
              ~{contextTokens.toLocaleString("tr-TR")} / {CONTEXT_WINDOW_TOKENS.toLocaleString("tr-TR")} token (%{Math.min(100, contextRatio * 100).toFixed(1)})
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
