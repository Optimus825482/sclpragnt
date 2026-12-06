"use client";

import { sortedCopy } from "../lib/sortedCopy";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { API_BASE, apiRequest, getJSON } from "../lib/api";
import { localDateInput } from "../lib/format";
import ExitSignalFeed from "./ExitSignalFeed";
import { subscribeTopic, useLiveMessages } from "../lib/liveSocket";
import { commissionPct, netOpenPnlPct, netOpenPnlTry } from "../lib/pnl";
import { useAuth } from "../lib/auth";
import { useVisibleInterval } from "../lib/useVisibleInterval";
import { useModalA11y } from "../lib/useModalA11y";
import { newClientOrderId, fmtSignedPct, pnlPctOfCost } from "../lib/tradeUi";
import {
  UncertainOrderError, ceilPriceStr, checkSlTpInputs, describeSellFill, exactQtyInput, orderFailureText, parseMoneyInput,
  postJsonGuarded, qtyToInput, roundPriceStr, summarizeCancelAll, uncertainOrderText,
} from "./orderSafety";
import Link from "next/link";
import { useIsUserView } from "../lib/adminView";
import UserBinance from "../components/user/UserBinance";

const BinancePositionChartModal = dynamic(() => import("./BinancePositionChartModal"), { ssr: false });

type Balance = { asset: string; free: string; locked: string };

type LiveTick = { price?: number; symbol?: string; quote_volume_try?: number | null };

type OpenOrder = {
  orderId: number;
  symbol: string;
  side: string;
  type: string;
  price: string;
  stopPrice: string;
  origQty: string;
  executedQty: string;
  status: string;
  time: number;
  orderListId: number;
  clientOrderId: string;
};

type Holding = {
  asset: string;
  free: number;
  locked: number;
  total: number;
  price_try: number | null;
  value_try: number | null;
  avg_cost_try?: number | null;
  pnl_try?: number | null;
  pnl_pct?: number | null;
  volume_try?: number | null;
  has_active_order?: boolean;
  active_sl_price?: number | null;
  active_tp_price?: number | null;
  active_orders?: OpenOrder[];
};

type Trade = {
  id: number;
  symbol: string;
  price: string;
  qty: string;
  quoteQty: string;
  commission: string;
  time: number;
  isBuyer: boolean;
  basis_price?: number;
  realized_pnl_try?: number;
  /** 2026-10-18: backend gerçek TRY maliyet esasından hesaplar; yoksa (eski backend) yerel hesap kullanılır. */
  realized_pnl_pct?: number | null;
};

type DailyPnl = {
  realized_pnl_try: number;
  gross_pnl_try: number;
  wins: number;
  losses: number;
  unmatched: number;
};

type SymbolSummary = {
  symbol: string;
  buy_qty: number;
  buy_cost_try: number;
  sell_qty: number;
  sell_revenue_try: number;
  realized_pnl_try: number;
  commission_try: number;
  fills: number;
  realized_pnl_pct?: number | null;
};

const fmtPrice = (v: string | number | null | undefined, d = 2) => {
  const n = typeof v === "string" ? parseFloat(v) : Number(v ?? 0);
  return Number.isFinite(n)
    ? n.toLocaleString("tr-TR", { minimumFractionDigits: d, maximumFractionDigits: d })
    : "0,00";
};

const fmtTime = (ts: number | null | undefined) => {
  if (!ts) return "—";
  return new Date(ts).toLocaleString("tr-TR", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
};

/** /api/binance/buy|sell|set-sl-tp yanıt gövdesi (yalnız kullanılan alanlar). */
type OrderBody = {
  ok?: boolean;
  status?: string;
  detail?: string;
  order_id?: string | number | null;
  executed_qty?: unknown;
  avg_price?: unknown;
  cummulative_quote_qty?: unknown;
  partial?: unknown;
  remaining_qty?: unknown;
  dust_remaining?: unknown;
};

// 2026-10-16 (basit arayüz): TP/SL kâr-zarar önizlemesi artık kanonik NET formülle (gidiş-dönüş komisyonu düşülmüş) —
// yerel brüt formül, aynı seviyenin grafikte/KPI'da farklı görünmesine yol açıyordu.
function levelPreview(level: number, cost: number, qty: number) {
  const totalDiff = netOpenPnlTry(cost, level, qty) ?? (level - cost) * qty;
  const pct = netOpenPnlPct(cost, level, qty) ?? ((level - cost) / cost) * 100;
  return { totalDiff, pct };
}

type GuardedResult<T> = { ok: true; data: T } | { ok: false; status: number | null; detail?: string };

/**
 * 2026-10-18: yarış korumalı GET yükleyicisi (4 kopya seq-guard yükleyicinin yerine). Yarışan yüklemeler
 * (60 sn yoklama + emir sonrası yenileme + WS) birbirini ezmesin — yalnız EN SON başlatılan çağrının sonucu
 * `onResult`'a ulaşır ve yükleniyor bayrağını indirir (eski yanıt güncel listeyi geri almaz).
 */
function useGuardedLoad<T>(path: string, setLoading: (v: boolean) => void, onResult: (r: GuardedResult<T>) => void) {
  const seqRef = useRef(0);
  const onResultRef = useRef(onResult);
  useEffect(() => { onResultRef.current = onResult; });
  return useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    let result: GuardedResult<T>;
    try {
      const r = await apiRequest(`${API_BASE}${path}`, { cache: "no-store" });
      const d = await r.json().catch(() => null);
      result = r.ok && d
        ? { ok: true, data: d as T }
        : { ok: false, status: r.status, detail: typeof d?.detail === "string" ? d.detail : undefined };
    } catch {
      result = { ok: false, status: null };
    }
    if (seq !== seqRef.current) return;
    onResultRef.current(result);
    setLoading(false);
  }, [path, setLoading]);
}

/** Hata metni: backend `detail` > HTTP kodu > bağlantı hatası. */
const failText = (r: { status: number | null; detail?: string }) =>
  r.detail || (r.status ? `HTTP ${r.status}` : "bağlantı hatası");

function AdvancedBinanceTrPage() {
  const { username } = useAuth();
  if (!username) {
    return (
      <div className="page-shell">
        <div className="card mt-10 flex flex-col items-center gap-4 border-cyan-500/30 bg-cyan-500/5 px-6 py-12 text-center">
          <p className="eyebrow">OTURUM GEREKLİ</p>
          <h1 className="font-mono text-xl font-bold text-white">Binance TR Terminali için giriş yapın</h1>
          <p className="max-w-md text-sm text-bunker-muted">
            Her kullanıcı kendi Binance TR API anahtarlarıyla kendi hesabında işlem yapar. Giriş yaptıktan sonra anahtarlarınızı Ayarlar'dan bağlayabilirsiniz.
          </p>
          <Link href="/" className="ui-button ui-button-primary">ANA SAYFAYA DÖN</Link>
        </div>
      </div>
    );
  }
  return <BinanceTrPageInner />;
}

function BinanceTrPageInner() {
  const { role } = useAuth();
  // Sistem Ayarları & API
  const [configured, setConfigured] = useState(false);
  const [sellEnabled, setSellEnabled] = useState(false);
  const [sellToggle, setSellToggle] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [saving, setSaving] = useState(false);
  const [keyError, setKeyError] = useState("");

  // Aktif Sekme (positions | openOrders | trades)
  const [activeTab, setActiveTab] = useState<"positions" | "openOrders" | "trades">("positions");

  // Trade Defteri sıralama (kullanıcı tercihi 2026-09-19): sütun başlığına
  // tıkla → asc; tekrar tıkla → desc; başka sütuna tıkla → o sütun asc.
  type TradesSortKey = "symbol" | "buy_qty" | "buy_avg" | "sell_qty" | "sell_avg" | "commission" | "pnl" | "fills";
  type SortDir = "asc" | "desc";
  const [tradesSort, setTradesSort] = useState<{ key: TradesSortKey; dir: SortDir }>({ key: "pnl", dir: "desc" });
  const toggleTradesSort = (key: TradesSortKey) =>
    setTradesSort((prev) => (prev.key === key ? { key, dir: prev.dir === "asc" ? "desc" : "asc" } : { key, dir: "asc" }));

  // Hesap & Bakiye
  // 2026-10-18: bakiyeler yalnız /positions + WS `binance_account_update`'ten gelir (ayrı /account isteği kaldırıldı).
  const [balances, setBalances] = useState<Balance[]>([]);
  // Sessizce yutulan yükleme hataları artık görünür (anahtar → mesaj; başarıda temizlenir).
  const [loadErrors, setLoadErrors] = useState<Record<string, string>>({});
  const markLoad = useCallback((key: string, message: string) => {
    setLoadErrors((prev) => {
      if (!message) {
        if (!(key in prev)) return prev;
        return Object.fromEntries(Object.entries(prev).filter(([k]) => k !== key));
      }
      return prev[key] === message ? prev : { ...prev, [key]: message };
    });
  }, []);
  // İdempotent emir kimlikleri: kesin sonuç gelene kadar AYNI kimlik kullanılır (çift tıklama/yeniden deneme güvenli).
  const buyCidRef = useRef("");
  const sellCidRef = useRef("");
  // "Tümünü iptal" döngüsü sürerken ikinci tıklama/yoklama yeni döngü başlatmasın.
  const cancelAllBusyRef = useRef(false);
  // Emir parametresi değişirse eski kimlik yeniden kullanılmaz (farklı emre eski sonucun dönmesini önler).

  // Pozisyonlar (Holdings)
  const [holdings, setHoldings] = useState<Holding[]>([]);
  const [ordLoading, setOrdLoading] = useState(false);
  const [hideSmall, setHideSmall] = useState(true);
  const [searchFilter, setSearchFilter] = useState("");
  const [positionFilter, setPositionFilter] = useState<"all" | "unprotected" | "profit" | "loss">("all");

  // Açık Emirler (Open Orders)
  const [openOrders, setOpenOrders] = useState<OpenOrder[]>([]);
  const [openOrdersLoading, setOpenOrdersLoading] = useState(false);
  const [cancellingOrderId, setCancellingOrderId] = useState<number | null>(null);

  // Satış Modalı (Market Sell)
  const [sellFor, setSellFor] = useState<Holding | null>(null);
  const [sellQty, setSellQty] = useState("");
  // Miktar da değişince yeni kimlik (farklı miktarlı emre eski emrin sonucu dönmesin) — alımdaki kuralla aynı.
  useEffect(() => { sellCidRef.current = ""; }, [sellFor, sellQty]);
  const [sellBusy, setSellBusy] = useState(false);
  const [sellMsg, setSellMsg] = useState<{ ok: boolean; text: string } | null>(null);
  // 2026-10-16 (basit arayüz): `partial` → kısmi dolum; "SATIŞ TAMAMLANDI" denmez, kalan miktar gösterilir.
  const [sellDone, setSellDone] = useState<{ order: string; asset: string; qty: string; price: string; total: string; partial: boolean; remaining: string | null } | null>(null);

  // Alım Modalı (Market Buy)
  const [buyOpen, setBuyOpen] = useState(false);
  const [buyInput, setBuyInput] = useState("");
  const [buyAsset, setBuyAsset] = useState("");
  const [buyAmount, setBuyAmount] = useState("100");
  const [buyBusy, setBuyBusy] = useState(false);
  const [buyMsg, setBuyMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [buyDone, setBuyDone] = useState<{ order: string; asset: string; qty: string; price: string } | null>(null);
  // ADMIN İŞLEM BİLDİRİMİ: seçiliyse emir sonrası Bildirim Ayarları'ndaki
  // kullanıcılara "{sembol} {fiyat} pozisyon açıldı" push'u gider.
  const [buyNotify, setBuyNotify] = useState(false);
  const [pairs, setPairs] = useState<string[]>([]);
  useEffect(() => { buyCidRef.current = ""; }, [buyAsset, buyAmount, buyOpen]);

  // SL / TP & OCO Modalı
  const [sltpModalOpen, setSltpModalOpen] = useState(false);
  const [sltpTarget, setSltpTarget] = useState<Holding | null>(null);
  const [sltpMode, setSltpMode] = useState<"OCO" | "SL_ONLY" | "TP_ONLY">("OCO");
  const [sltpQty, setSltpQty] = useState("");
  const [sltpTpPrice, setSltpTpPrice] = useState("");
  const [sltpSlPrice, setSltpSlPrice] = useState("");
  const [sltpSlLimitPrice, setSltpSlLimitPrice] = useState("");
  const [sltpCancelExisting, setSltpCancelExisting] = useState(true);
  const [sltpBusy, setSltpBusy] = useState(false);
  const [sltpMsg, setSltpMsg] = useState<{ ok: boolean; text: string } | null>(null);

  // İnteraktif Pozisyon Grafik Modalı
  const [chartFor, setChartFor] = useState<Holding | null>(null);

  // Toast Bildirim Sistemi
  const [toast, setToast] = useState<{ id: number; text: string; type: "success" | "error" | "info" } | null>(null);

  // ── Modal erişilebilirliği (odak tuzağı + Escape + aria-label) ────────────
  // Bu 4 modal GERÇEK Binance TR emri iletir (market sell, market buy,
  // OCO SL/TP). `role="dialog" aria-modal="true"` tek başına yeterli
  // DEĞİLDİR: odak arka plandaki sayfada kalırsa klavye kullanıcısı farkında
  // olmadan arka sayfadaki butonları tetikleyebilir. Tek doğruluk kaynağı
  // `lib/useModalA11y` (monitoring sayfasındaki doğru desen de buraya taşındı).
  // 2026-10-16 (basit arayüz): istek uçuştayken Esc/✕/İptal pencereyi KAPATMAZ — kapanırsa kullanıcı gerçek emrin
  // sonucunu (özellikle hata/"belirsiz" mesajını) hiç görmezdi.
  const sltpA11y = useModalA11y(
    sltpModalOpen && !!sltpTarget,
    () => { if (!sltpBusy) setSltpModalOpen(false); },
    `SL / TP ve OCO emir yönetimi${sltpTarget ? ` — ${sltpTarget.asset}` : ""}`,
  );
  const sellA11y = useModalA11y(
    !!sellFor && sellEnabled,
    () => { if (sellBusy) return; setSellFor(null); setSellMsg(null); setSellDone(null); },
    `Piyasa satışı onayı${sellFor ? ` — ${sellFor.asset}` : ""}`,
  );
  const buyA11y = useModalA11y(buyOpen, () => { if (!buyBusy) setBuyOpen(false); }, "Piyasa alımı onayı");
  const settingsA11y = useModalA11y(settingsOpen, () => setSettingsOpen(false), "Binance TR API ayarları");

  // 2026-10-16 (basit arayüz): tek zamanlayıcı (art arda toast'lar birbirini erken silmesin), unmount'ta temizlenir;
  // hata/uyarı toast'ları gerçek emir sonucu taşıdığı için daha uzun kalır.
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (toastTimerRef.current) clearTimeout(toastTimerRef.current); }, []);
  const showToast = (text: string, type: "success" | "error" | "info" = "success") => {
    const id = Date.now();
    setToast({ id, text, type });
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => {
      setToast((prev) => (prev?.id === id ? null : prev));
    }, type === "success" ? 4500 : 9000);
  };

  // Geçmiş İşlemler
  const [tradeDay, setTradeDay] = useState(() => localDateInput());
  const [trades, setTrades] = useState<Trade[]>([]);
  const [symbolSummary, setSymbolSummary] = useState<SymbolSummary[]>([]);
  const [expandedSymbol, setExpandedSymbol] = useState<string | null>(null);
  const [daily, setDaily] = useState<DailyPnl | null>(null);
  const [trLoading, setTrLoading] = useState(false);
  const [trMeta, setTrMeta] = useState<{ count: number; symbols_scanned: number } | null>(null);
  // 2026-10-18 (ilk yükleme gecikmesi): ağır günlük işlem taraması, varlıklar gelene (ya da 1,5 sn geçene) kadar
  // bekler — ilk boyamada /positions ile aynı Binance hız sınırı ve sunucu iş parçacıkları için yarışmasın.
  const [positionsSettled, setPositionsSettled] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setPositionsSettled(true), 1500);
    return () => clearTimeout(t);
  }, []);

  // Canlı WS Fiyat Akışı (Throttled + Tab-Visibility Aware)
  const [liveTicks, setLiveTicks] = useState<Record<string, LiveTick>>({});
  const [tickDir, setTickDir] = useState<Record<string, "up" | "down">>({});
  const pricesRef = useRef<Record<string, number>>({});
  const pendingTicksRef = useRef<{ ticks: Record<string, LiveTick>; dirs: Record<string, "up" | "down"> } | null>(null);
  const throttleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Oturumdaki kullanıcının DB id'si. `binance_account_update` WS mesajı
  // `user_id` taşıyor ama backend istemci filtresi UYGULAMAZ (denetim #51);
  // bu ref, başka kullanıcıların bakiye push'larını bu sekmede reddetmemizi
  // sağlar (istemci tarafı savunma katmanı).
  const myUserIdRef = useRef<number | null>(null);

  const flushTicks = useCallback(() => {
    if (throttleTimerRef.current) {
      clearTimeout(throttleTimerRef.current);
      throttleTimerRef.current = null;
    }
    const pending = pendingTicksRef.current;
    if (!pending) return;
    pendingTicksRef.current = null;
    setLiveTicks((prev) => ({ ...prev, ...pending.ticks }));
    if (Object.keys(pending.dirs).length) setTickDir((prev) => ({ ...prev, ...pending.dirs }));
  }, []);

  // 2026-10-18: `binance_price` tüm pazarı taşır; yalnız ekranda kullanılan anahtarlar (elde tutulan varlıklar +
  // TRY/USDT çiftleri, alım penceresindeki seçim/öneriler, USD karşılığı için USDT) işlenir.
  const wantedTicksRef = useRef<ReadonlySet<string>>(new Set(["USDT"]));

  useLiveMessages((message) => {
    // Canlı fiyat tick'leri — yalnız fiyatı GERÇEKTEN değişen izlenen anahtarlar durumu günceller
    // (UserBinance'teki ucuz desen; değişiklik yoksa render tetiklenmez).
    if (message?.type === "binance_price") {
      const d = message.data as { ticks?: Record<string, LiveTick>; time?: number } | null;
      if (d?.ticks) {
        let changed: Record<string, LiveTick> | null = null;
        const dirs: Record<string, "up" | "down"> = {};
        for (const key of wantedTicksRef.current) {
          const t = d.ticks[key];
          const price = Number(t?.price || 0);
          if (!t || !price) continue;
          const old = pricesRef.current[key];
          if (old === price) continue;
          if (old) dirs[key] = price > old ? "up" : "down";
          pricesRef.current[key] = price;
          changed = changed ?? {};
          changed[key] = t;
        }
        if (!changed) return;
        const prevPending = pendingTicksRef.current;
        pendingTicksRef.current = {
          ticks: { ...(prevPending?.ticks || {}), ...changed },
          dirs: { ...(prevPending?.dirs || {}), ...dirs },
        };
        if (typeof document !== "undefined" && document.hidden) return;
        if (!throttleTimerRef.current) {
          throttleTimerRef.current = setTimeout(flushTicks, 120);
        }
      }
    }

    // Hesap + pozisyon push (REST polling yerine — 15 sn'de bir sunucu iter)
    //
    // GÜVENLİK (denetim #51): backend `ws_manager.broadcast(...)` çağırırken
    // `user_id` filtresi UYGULAMAZ — çok kullanıcılı kurulumda her istemci
    // herkesin bakiyesini görür. Frontend tarafında tek başına bu sızıntıyı
    // kapatamaz (asıl düzeltme `main.py:2391`'de), ama en azından istemci
    // kendi `user_id`'si dışındaki mesajı UYGULAMAZ: sayfa yalnız kendi
    // hesabını gösterir. Backend düzelene kadar koruma katmanı budur.
    if (message?.type === "binance_account_update") {
      const d = message.data as {
        balances?: typeof balances;
        holdings?: typeof holdings;
        user_id?: number | null;
      } | null;
      if (!d) return;
      if (d.user_id != null && myUserIdRef.current != null && d.user_id !== myUserIdRef.current) return;
      if (d.balances) setBalances(d.balances);
      if (d.holdings) {
        setHoldings((prev) => {
          const prevMap = new Map(prev.map((p) => [p.asset, p]));
          return d.holdings!.map((h) => {
            const old = prevMap.get(h.asset);
            return {
              ...old,
              ...h,
              avg_cost_try: h.avg_cost_try ?? old?.avg_cost_try ?? null,
              active_orders: h.active_orders ?? old?.active_orders,
              has_active_order: h.has_active_order ?? old?.has_active_order,
              active_sl_price: h.active_sl_price ?? old?.active_sl_price,
              active_tp_price: h.active_tp_price ?? old?.active_tp_price,
            };
          });
        });
      }
    }
  }, ["binance_price", "binance_account_update"]);

  // Kendi kullanıcı id'mizi öğren (WS hesap push'unu süzmek için, denetim #51).
  useEffect(() => {
    let active = true;
    getJSON<{ user?: { id?: number } }>("/api/profile")
      .then((d) => { if (active && typeof d?.user?.id === "number") myUserIdRef.current = d.user.id; })
      .catch(() => undefined);
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const onVisibility = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        flushTicks();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      if (throttleTimerRef.current) clearTimeout(throttleTimerRef.current);
    };
  }, [flushTicks]);

  const check = useCallback(async () => {
    try {
      const r = await apiRequest(`${API_BASE}/api/binance/settings`, { cache: "no-store" });
      if (r.ok) {
        const d = await r.json();
        setConfigured(Boolean(d.configured));
        setSellEnabled(Boolean(d.sell_enabled));
        setSellToggle(Boolean(d.sell_enabled));
        markLoad("settings", "");
      } else if (r.status === 404) {
        // Anahtar hiç bağlı değil → onboarding ekranına düş (hata gösterme).
        setConfigured(false);
        setSellEnabled(false);
        markLoad("settings", "");
      } else {
        markLoad("settings", `Bağlantı ayarları alınamadı (HTTP ${r.status}).`);
      }
    } catch { markLoad("settings", "Bağlantı ayarları alınamadı (bağlantı hatası)."); }
  }, [markLoad]);

  // /positions bakiyeleri de döndürür (eski ayrı /account isteği kaldırıldı). Anahtar bağlı değilse
  // 404 (oturum düşmüşse 401) döner → sessiz geçilir; onboarding ekranını `check()` belirler.
  const loadOrd = useGuardedLoad<{ holdings?: Holding[]; balances?: Balance[] }>("/api/binance/positions", setOrdLoading, (r) => {
    setPositionsSettled(true);
    if (r.ok) {
      // Varlıklar geldiyse hesap bağlıdır: ayar yanıtını beklemeden terminal açılır.
      setConfigured(true);
      setHoldings(r.data.holdings || []);
      if (Array.isArray(r.data.balances)) setBalances(r.data.balances);
      markLoad("positions", "");
    } else if (r.status === 404 || r.status === 401) {
      markLoad("positions", "");
    } else {
      markLoad("positions", `Varlıklar alınamadı (${failText(r)}); gösterilen veri eski olabilir.`);
    }
  });

  const loadOpenOrders = useGuardedLoad<{ orders?: OpenOrder[] }>("/api/binance/open-orders", setOpenOrdersLoading, (r) => {
    if (r.ok) {
      setOpenOrders(r.data.orders || []);
      markLoad("open-orders", "");
    } else if (r.status === 404 || r.status === 401) {
      markLoad("open-orders", "");
    } else {
      markLoad("open-orders", `Açık emirler alınamadı (${failText(r)}); liste eski olabilir.`);
    }
  });

  const loadTrades = useGuardedLoad<{
    trades?: Trade[]; symbol_summary?: SymbolSummary[]; daily?: DailyPnl | null; count?: number; symbols_scanned?: number;
  }>(`/api/binance/trades-day?date=${encodeURIComponent(tradeDay)}`, setTrLoading, (r) => {
    if (r.ok) {
      const d = r.data;
      setTrades(d.trades || []);
      setSymbolSummary(d.symbol_summary || []);
      setDaily(d.daily || null);
      setTrMeta({ count: d.count || 0, symbols_scanned: d.symbols_scanned || 0 });
      markLoad("trades", "");
    } else {
      markLoad("trades", `İşlem geçmişi alınamadı (${failText(r)}).`);
    }
  });

  // Hesap verisi (varlık + bakiye + açık emir) tek noktadan tazelenir.
  // TRAILING KORUMASI (2026-11-30): kârda olan pozisyonda sunucu tarafı kâr takibi.
  // Kâr %1'i geçince silahlanır; fiyat tepeden %35 geri çekilirse OCO iptal edilip
  // MARKET SATIŞ yapılır (GERÇEK emir, geri alınamaz) → onay istenir.
  const [trailingGuards, setTrailingGuards] = useState<Record<string, { armed?: boolean; peak_gain_pct?: number; from_peak_pct?: number; giveback_pct?: number; peak_price?: number }>>({});
  const [trailingBusy, setTrailingBusy] = useState<string | null>(null);
  const loadTrailing = useCallback(async () => {
    try {
      const res = await apiRequest(`${API_BASE}/api/binance/trailing`, { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      const map: Record<string, { armed?: boolean; peak_gain_pct?: number; from_peak_pct?: number; giveback_pct?: number; peak_price?: number }> = {};
      for (const g of data.guards || []) map[String(g.asset || "").toUpperCase()] = g;
      setTrailingGuards(map);
    } catch { /* sessiz: koruma listesi gelmezse düğme pasif görünür */ }
  }, []);
  const toggleTrailing = useCallback(async (h: Holding) => {
    const asset = String(h.asset || "").toUpperCase();
    if (!asset || asset === "TRY") return;
    const active = trailingGuards[asset];
    setTrailingBusy(asset);
    try {
      if (active) {
        const res = await apiRequest(`${API_BASE}/api/binance/trailing/disable`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: `${asset}_TRY` }),
        });
        // Borsadaki zarar-kes emri bilerek yerinde bırakılır; kullanıcı bilsin.
        const data = res.ok ? await res.json().catch(() => null) : null;
        if (data?.stop_left_on_exchange) {
          window.alert(
            `${asset} trailing koruması kapatıldı.\n\n` +
            `Borsadaki zarar-kes emri (₺${Number(data.stop_left_on_exchange).toFixed(4)}) YERİNDE BIRAKILDI.\n` +
            `İstemiyorsan açık emirlerden iptal et.`
          );
        }
      } else {
        const entry = Number(h.avg_cost_try || 0) || Number(h.price_try || 0);
        if (!(entry > 0)) return;
        const ok = window.confirm(
          `${asset} için TRAILING KORUMASI açılsın mı?

` +
          `• Bu semboldeki MEVCUT TÜM EMİRLER (OCO / stop / limit) ŞİMDİ İPTAL EDİLİR
` +
          `• Borsaya HEMEN bir ZARAR-KES emri konur: girişin %2,5 altı (₺${(entry * 0.975).toFixed(4)})
` +
          `• Kâr %1'i (oynak coinde 0,5×ATR'yi) geçince izleme başlar; tetik komisyon tabanının (+%0,35) altına inmez
` +
          `• Zarar-kes emri kâr arttıkça yukarı taşınır; büyük kârda eşik kademeli sıkılaşır
` +
          `• Geri çekilme eşiği ATR'ye göre OTOMATİK seçilir (sakin sembolde ~%2, oynakta ~%6)
` +
          `• Fiyat tepeden bu kadar geri çekilirse MARKET SATIŞ yapılır (gerçek emir)
` +
          `• Sunucu yeniden başlasa da koruma sürer; borsadaki emir her durumda yerinde kalır
` +
          `• Kapatırsan eski emirler GERİ KURULMAZ, zarar-kes emri borsada KALIR

` +
          `Devam edilsin mi?`
        );
        if (!ok) return;
        const res = await apiRequest(`${API_BASE}/api/binance/trailing/enable`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: `${asset}_TRY`, entry_price: entry }),
        });
        // Zarar-kes emri borsaya konamadıysa sessiz kalma: pozisyon yalnız sunucu tetiğine kalır.
        const data = res.ok ? await res.json().catch(() => null) : null;
        if (data?.guard?.stop_error) {
          window.alert(
            `${asset} trailing AÇILDI ama borsaya zarar-kes emri KONAMADI:

` +
            `${data.guard.stop_error}

` +
            `Koruma şu an yalnız sunucu tarafında. Sunucu emri kurmayı yeniden deneyecek.`
          );
        }
      }
    } finally {
      setTrailingBusy(null);
      void loadTrailing();
    }
  }, [trailingGuards, loadTrailing]);

  const reloadAccount = useCallback(() => {
    void loadOrd();
    void loadOpenOrders();
    void loadTrailing();
  }, [loadOrd, loadOpenOrders, loadTrailing]);

  // Her emir denemesinden (başarılı, hatalı VEYA belirsiz) sonra TÜM listeler tazelenir: set-sl-tp "iptal → kur"
  // sırasıyla çalıştığı için hata sonrası da eski emirler iptal edilmiş olabilir; eski liste korumalı gibi görünürdü.
  const refreshAfterOrder = useCallback(() => {
    reloadAccount();
    void loadTrades();
  }, [reloadAccount, loadTrades]);

  // 2026-10-18 (ilk yükleme gecikmesi): ayarlar, varlıklar ve açık emirler açılışta PARALEL istenir —
  // varlıklar artık ayar yanıtını beklemez (eskiden ayar → hesap → varlık zinciri vardı).
  useEffect(() => {
    void check();
    reloadAccount();
  }, [check, reloadAccount]);

  // Sunucu `binance_account` konusuna abonelikte anında güncel bakiye/varlık iter (15 sn döngüyü beklemeden).
  useEffect(() => (configured ? subscribeTopic("binance_account") : undefined), [configured]);

  // WS push birincil kaynak (binance_account_push_loop, 15 sn).
  // Polling yalnızca WS kesilirse yedek — 60 sn yeterli.
  useVisibleInterval(reloadAccount, configured ? 60_000 : null);
  // Günlük işlem taraması (92 sembol): rate-limit dostu 90 sn aralık
  useVisibleInterval(loadTrades, configured && tradeDay && positionsSettled ? 90_000 : null);

  useEffect(() => {
    if (configured && tradeDay && positionsSettled) {
      const t = setTimeout(() => {
        void loadTrades();
      }, 300);
      return () => clearTimeout(t);
    }
  }, [configured, tradeDay, positionsSettled, loadTrades]);

  // Canlı fiyatlarla birleştirilmiş holding listesi
  //
  // PnL kaynağı (denetim #44): bu blok eskiden BRÜT hesaplıyordu —
  // `(price - cost) * total` — ve aynı pozisyon Binance TR sekmesinde brüt,
  // Portföy/Grafik sekmesinde `lib/pnl.ts` üzerinden NET görünüyordu. Artık
  // KANONİK yol (`netOpenPnlTry`) kullanılıyor: gidiş-dönüş komisyonu düşülür
  // ve oran `pnl.ts`'in `commissionPct()`'i ile backend'den gelen değerden
  // okunur (`applyCommissionPct` WS `portfolio` mesajından senkronlar).
  // Böylece "Binance TR'de kârdayım, Portföy'de zarardayım" sınıfı belirsizlik
  // kapanır. Girdi eksikse `netOpenPnlTry` `null` döner (0 DEĞİL) → UI "—".
  const mergedHoldings = useMemo(() => {
    return holdings.map((h) => {
      const t = liveTicks[h.asset] || liveTicks[`${h.asset}TRY`] || liveTicks[`${h.asset}USDT`];
      const price = h.asset === "TRY" ? 1.0 : (Number(t?.price || 0) || Number(h.price_try || 0));
      if (!price) return { ...h, volume_try: t?.quote_volume_try ?? h.volume_try ?? null };
      const net = netOpenPnlTry(h.avg_cost_try, price, h.total);
      const pnl_try = net !== null ? net : h.pnl_try;
      // 2026-10-16 (basit arayüz): getiri yüzdesi yerel formül yerine kanonik `netOpenPnlPct` (formül kayması olmasın).
      const netPct = netOpenPnlPct(h.avg_cost_try, price, h.total);
      const pnl_pct = net !== null && netPct !== null ? netPct : h.pnl_pct;
      return {
        ...h,
        price_try: price,
        value_try: h.total * price,
        pnl_try,
        pnl_pct,
        volume_try: t?.quote_volume_try ?? h.volume_try ?? null,
      };
    });
  }, [holdings, liveTicks]);

  // 2026-10-16 (basit arayüz): grafik modalı açılış anındaki kopyayı değil GÜNCEL satırı izler. Eski kopyayla SL/TP
  // miktarı (`holding.total`) ve mevcut seviyeler bayat kalıyordu (ör. modal açıkken SL tetiklenip bakiye azalmışsa,
  // fazla miktarlı emir gönderilirdi). Bağımlılıklar yalnız ilgili alanlar: WS fiyat akışı modalı yeniden çizmez.
  const chartRow = chartFor ? holdings.find((h) => h.asset === chartFor.asset) : undefined;
  const chartHolding = useMemo(
    () => (chartFor ? { ...chartFor, ...(chartRow ?? {}) } : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [chartFor, chartRow?.total, chartRow?.free, chartRow?.locked, chartRow?.avg_cost_try, chartRow?.active_tp_price, chartRow?.active_sl_price, chartRow?.has_active_order],
  );

  // Filtrelenmiş Pozisyonlar
  const visibleHoldings = useMemo(() => {
    return mergedHoldings.filter((h) => {
      // 2026-10-16 (basit arayüz): "Korumasızlar" görünümü KPI'daki "N KORUMASIZ" ile aynı eşiği (10 TL) kullanır;
      // aksi halde 10–50 TL arası korumasız pozisyon sayılır ama listede görünmezdi.
      const smallCut = positionFilter === "unprotected" ? 10 : 50;
      if (hideSmall && h.value_try != null && h.value_try < smallCut) return false;
      if (searchFilter.trim()) {
        const q = searchFilter.trim().toUpperCase();
        if (!h.asset.includes(q)) return false;
      }
      if (positionFilter === "unprotected") {
        if (h.asset === "TRY" || h.has_active_order || (h.active_sl_price != null && h.active_sl_price > 0)) {
          return false;
        }
      } else if (positionFilter === "profit") {
        if ((h.pnl_try ?? 0) <= 0) return false;
      } else if (positionFilter === "loss") {
        if ((h.pnl_try ?? 0) >= 0) return false;
      }
      return true;
    });
  }, [mergedHoldings, hideSmall, searchFilter, positionFilter]);

  // 2026-10-16 (basit arayüz): boş liste nedenini ayırt et (yükleniyor / hata / hesap boş / filtre) — hepsi aynı
  // "Filtreye uygun ... bulunamadı" metnini gösteriyordu ve ilk yüklemede yanıltıcıydı.
  const positionsEmptyText =
    holdings.length === 0
      ? ordLoading
        ? "Pozisyonlar yükleniyor…"
        : loadErrors.positions
          ? "Pozisyonlar alınamadı — yukarıdaki hata mesajına bakın."
          : "Hesapta açık pozisyon yok."
      : `Filtreye uygun açık pozisyon bulunamadı${hideSmall ? " (küçük bakiyeler gizli — 'Altını gizle' kutusunu kaldırın)" : ""}.`;

  // Üst Metrikler (KPIs)
  const totalValueTry = useMemo(() => {
    return mergedHoldings.reduce((sum, h) => sum + (h.value_try || 0), 0);
  }, [mergedHoldings]);

  const totalUnrealizedPnlTry = useMemo(() => {
    return mergedHoldings.reduce((sum, h) => sum + (h.pnl_try || 0), 0);
  }, [mergedHoldings]);

  /** Bir varlığın boştaki bakiyesi (bakiye listesinde yoksa 0). */
  const freeOf = useCallback((asset: string) => parseFloat(balances.find((b) => b.asset === asset)?.free || "0") || 0, [balances]);

  const protectedCount = useMemo(() => {
    return mergedHoldings.filter((h) => h.asset !== "TRY" && (h.has_active_order || (h.active_sl_price != null && h.active_sl_price > 0))).length;
  }, [mergedHoldings]);

  const totalCoinPositions = useMemo(() => {
    return mergedHoldings.filter((h) => h.asset !== "TRY" && (h.value_try == null || h.value_try >= 10)).length;
  }, [mergedHoldings]);

  // Trade Defteri sıralı özet satırları (kullanıcı tercihi 2026-09-19).
  const sortedSymbolSummary = useMemo(() => {
    const buyAvgOf = (s: SymbolSummary) => (s.buy_qty > 0 ? s.buy_cost_try / s.buy_qty : 0);
    const sellAvgOf = (s: SymbolSummary) => (s.sell_qty > 0 ? s.sell_revenue_try / s.sell_qty : 0);
    const val = (s: SymbolSummary): number | string => {
      switch (tradesSort.key) {
        case "symbol": return s.symbol;
        case "buy_qty": return s.buy_qty;
        case "buy_avg": return buyAvgOf(s);
        case "sell_qty": return s.sell_qty;
        case "sell_avg": return sellAvgOf(s);
        case "commission": return s.commission_try;
        case "pnl": return s.realized_pnl_try;
        case "fills": return s.fills;
      }
    };
    const dir = tradesSort.dir === "asc" ? 1 : -1;
    return sortedCopy(symbolSummary, (a, b) => {
      const va = val(a);
      const vb = val(b);
      if (typeof va === "string" || typeof vb === "string") {
        return dir * String(va).localeCompare(String(vb), "tr");
      }
      return dir * ((va as number) - (vb as number));
    });
  }, [symbolSummary, tradesSort]);

  // Alım Modalı Hesaplamaları
  const buyAmountNum = useMemo(() => {
    const n = parseMoneyInput(buyAmount);
    return Number.isFinite(n) ? Math.min(Math.max(n, 0), freeOf("TRY")) : 0;
  }, [buyAmount, freeOf]);

  const buyMatches = useMemo(() => {
    const q = buyInput.trim().toUpperCase();
    if (q.length < 2) return [];
    return pairs.filter((p) => (p + "TRY").includes(q)).slice(0, 8);
  }, [buyInput, pairs]);

  // İzlenen fiyat anahtarları (bkz. `wantedTicksRef`).
  useEffect(() => {
    const keys = new Set<string>(["USDT"]);
    const add = (asset: string) => {
      if (!asset || asset === "TRY") return;
      keys.add(asset);
      keys.add(`${asset}TRY`);
      keys.add(`${asset}USDT`);
    };
    holdings.forEach((h) => add(h.asset));
    add(buyAsset);
    buyMatches.forEach(add);
    wantedTicksRef.current = keys;
  }, [holdings, buyAsset, buyMatches]);

  const buyPrice = buyAsset
    ? Number(liveTicks[buyAsset]?.price || mergedHoldings.find((x) => x.asset === buyAsset)?.price_try || 0)
    : 0;

  // Satış Modalı Hesaplamaları
  const sellQtyNum = useMemo(() => {
    if (!sellFor) return 0;
    const n = parseMoneyInput(sellQty);
    return Number.isFinite(n) ? Math.min(Math.max(n, 0), sellFor.free) : 0;
  }, [sellQty, sellFor]);
  // 2026-10-16 (basit arayüz): onay penceresindeki "anlık fiyat" açılış anındaki kopya (sellFor) değil canlı tick'tir.
  const sellLivePrice = sellFor ? (Number(liveTicks[sellFor.asset]?.price) || sellFor.price_try || null) : null;

  // SL/TP Modalı Dinamik Hesaplamaları
  const currentTargetPrice = useMemo(() => {
    if (!sltpTarget) return 0;
    return Number(liveTicks[sltpTarget.asset]?.price || sltpTarget.price_try || 0);
  }, [sltpTarget, liveTicks]);

  const sltpQtyNum = useMemo(() => {
    if (!sltpTarget) return 0;
    const n = parseMoneyInput(sltpQty);
    const maxQty = sltpTarget.total; // Kilitli olanları da güncelleyebileceği için total
    return Number.isFinite(n) ? Math.min(Math.max(n, 0), maxQty) : 0;
  }, [sltpQty, sltpTarget]);

  // TP/SL seviye önizlemesi (girilen fiyat geçersizse null).
  const previewFor = useCallback((raw: string) => {
    const level = parseMoneyInput(raw);
    if (!Number.isFinite(level) || level <= 0 || !currentTargetPrice || !sltpQtyNum) return null;
    const cost = sltpTarget?.avg_cost_try || currentTargetPrice;
    return levelPreview(level, cost, sltpQtyNum);
  }, [currentTargetPrice, sltpQtyNum, sltpTarget]);
  const calculatedTpProfit = useMemo(() => previewFor(sltpTpPrice), [previewFor, sltpTpPrice]);
  const calculatedSlLoss = useMemo(() => previewFor(sltpSlPrice), [previewFor, sltpSlPrice]);

  const calculatedRrRatio = useMemo(() => {
    if (!calculatedTpProfit || !calculatedSlLoss) return null;
    const risk = Math.abs(calculatedSlLoss.totalDiff);
    const reward = calculatedTpProfit.totalDiff;
    if (risk <= 0 || reward <= 0) return null;
    return (reward / risk).toFixed(2);
  }, [calculatedTpProfit, calculatedSlLoss]);

  // ---- Aksiyonlar: Ayarları Kaydet ----
  const postSettings = async (body: Record<string, unknown>) => {
    const r = await apiRequest(`${API_BASE}/api/binance/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      throw new Error(d.detail || "Kaydedilemedi");
    }
  };

  // Anahtarları kaydet. `onboarding`: karşılama ekranındaki tek tık ("BAĞLA + GERÇEK EMİR AÇ") — anahtarlar
  // boşsa ya da kayıt hata verirse ayar penceresi açılır ki kullanıcı girebilsin/düzeltebilsin.
  const saveKeys = async (realSell: boolean, onboarding = false) => {
    if (!apiKey.trim() || !apiSecret.trim()) {
      if (onboarding) {
        setSellToggle(realSell);
        setSettingsOpen(true);
      }
      return;
    }
    setSaving(true);
    setKeyError("");
    try {
      await postSettings({ api_key: apiKey.trim(), api_secret: apiSecret.trim(), real_sell_enabled: realSell });
      setApiKey("");
      setApiSecret("");
      setConfigured(true);
      setSettingsOpen(false);
      showToast(
        onboarding ? (realSell ? "Hesap bağlandı, gerçek emir gönderimi AÇIK." : "Hesap bağlandı.") : "Binance TR API anahtarları kaydedildi.",
        "success",
      );
      void check();
      reloadAccount();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : "Kayıt hatası");
      if (onboarding) {
        setSellToggle(realSell);
        setSettingsOpen(true);
      }
    } finally {
      setSaving(false);
    }
  };

  const saveSellSetting = async () => {
    setSaving(true);
    setKeyError("");
    try {
      await postSettings({ real_sell_enabled: sellToggle });
      await check();
      setSettingsOpen(false);
      showToast(`Gerçek işlem durumu: ${sellToggle ? "AÇIK" : "KAPALI"} olarak güncellendi.`);
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : "Kayıt hatası");
    } finally {
      setSaving(false);
    }
  };

  // ---- Aksiyonlar: Piyasa Alım (Buy) ----
  const openBuy = async () => {
    setBuyOpen(true);
    setBuyMsg(null);
    setBuyDone(null);
    setBuyInput("");
    setBuyAsset("");
    setBuyAmount("100");
    try {
      const r = await apiRequest(`${API_BASE}/api/market-symbols`);
      const d = await r.json().catch(() => ({}));
      const list = (Array.isArray(d.symbols) ? d.symbols : [])
        .map((s: string) => String(s).toUpperCase().replace(/TRY$/, ""))
        .filter((s: string) => s && s !== "TRY");
      setPairs(Array.from(new Set(list)));
      markLoad("pairs", "");
    } catch { markLoad("pairs", "Sembol listesi alınamadı; arama önerileri eksik olabilir."); }
  };

  const selectBuyAsset = async (asset: string) => {
    setBuyAsset(asset);
    setBuyInput(asset);
    setBuyMsg(null);
    try {
      const r = await apiRequest(`${API_BASE}/api/binance/watch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbol: asset }),
      });
      // P0-4: `apiRequest` non-ok'da throw etmez. Watch başarısızsa canlı fiyat
      // gelmez; kullanıcı bunu bilmeli ki "fiyat dondu" şaşkınlığı yaşamasın.
      if (!r.ok) setBuyMsg({ ok: false, text: `${asset} canlı takibe alınamadı (HTTP ${r.status}) — fiyat güncellenmeyebilir.` });
    } catch {
      setBuyMsg({ ok: false, text: `${asset} canlı takibe alınamadı (bağlantı hatası).` });
    }
  };

  const confirmBuy = async () => {
    if (buyBusy) return;
    const asset = buyAsset || buyInput.trim().toUpperCase().replace(/TRY$/, "");
    if (!asset) {
      setBuyMsg({ ok: false, text: "Önce işlem çiftini seçin." });
      return;
    }
    if (!Number.isFinite(buyAmountNum) || buyAmountNum < 10) {
      setBuyMsg({ ok: false, text: "Tutar geçerli değil (minimum ₺10)." });
      return;
    }
    if (buyAmountNum > freeOf("TRY") + 1e-9) {
      setBuyMsg({ ok: false, text: `TRY bakiyesi yetersiz (boşta ₺${fmtPrice(freeOf("TRY"))}).` });
      return;
    }
    setBuyBusy(true);
    setBuyMsg(null);
    if (!buyCidRef.current) buyCidRef.current = newClientOrderId();
    try {
      // 2026-10-16 (basit arayüz): zaman aşımlı POST. Yanıt hiç gelmezse emir durumu BELİRSİZDİR — kimlik korunur
      // (aynı pencereden yeniden denemek mükerrer emir üretmez) ve listeler tazelenir.
      const { status, ok, body: d } = await postJsonGuarded<OrderBody>("/api/binance/buy", {
        asset, amount_try: buyAmountNum, confirmation: "REAL_BUY", notify: buyNotify, client_order_id: buyCidRef.current,
      });
      // 202: emir daha önce gönderilmiş / sonucu belirsiz → AYNI kimlikle körlemesine tekrar denenmez.
      if (status === 202 && d.status === "failed") buyCidRef.current = "";
      if (!ok || !d.ok) throw new Error(orderFailureText("buy", status, d.detail));
      buyCidRef.current = "";
      const executed = Number(d.executed_qty);
      const avg = Number(d.avg_price);
      const qty = executed > 0 ? fmtPrice(executed, 6) : buyPrice ? fmtPrice(buyAmountNum / buyPrice, 6) : "—";
      const price = avg > 0 ? fmtPrice(avg, avg < 1 ? 6 : 2) : buyPrice ? fmtPrice(buyPrice, buyPrice < 1 ? 6 : 2) : "—";
      setBuyDone({ order: String(d.order_id ?? "—"), asset, qty, price });
      showToast(`${asset} piyasa alımı başarıyla gerçekleşti!`, "success");
      refreshAfterOrder();
    } catch (e) {
      if (e instanceof UncertainOrderError) {
        setBuyMsg({ ok: false, text: uncertainOrderText("buy", e.timedOut) });
        refreshAfterOrder();
      } else {
        setBuyMsg({ ok: false, text: e instanceof Error ? e.message : "Alım emri gönderilemedi" });
      }
    } finally {
      setBuyBusy(false);
    }
  };

  // ---- Aksiyonlar: Piyasa Satış (Sell) ----
  const openSell = (h: Holding) => {
    sellCidRef.current = "";
    setSellFor(h);
    setSellQty(exactQtyInput(h.free));
    setSellMsg(null);
    setSellDone(null);
  };

  const confirmSell = async () => {
    if (!sellFor || sellBusy) return;
    const qty = parseMoneyInput(sellQty);
    if (!Number.isFinite(qty) || qty <= 0) {
      setSellMsg({ ok: false, text: "Geçerli bir miktar girin." });
      return;
    }
    if (qty > sellFor.free + 1e-12) {
      setSellMsg({ ok: false, text: "Miktar boşta olan bakiyeden büyük olamaz." });
      return;
    }
    setSellBusy(true);
    setSellMsg(null);
    if (!sellCidRef.current) sellCidRef.current = newClientOrderId();
    try {
      const { status, ok, body: d } = await postJsonGuarded<OrderBody>("/api/binance/sell", {
        asset: sellFor.asset, quantity: qty, confirmation: "REAL_SELL", client_order_id: sellCidRef.current,
      });
      if (status === 202 && d.status === "failed") sellCidRef.current = "";
      if (!ok || !d.ok) throw new Error(orderFailureText("sell", status, d.detail));
      sellCidRef.current = "";
      // 2026-10-16 (basit arayüz): GERÇEK dolum (miktar/ortalama fiyat/kısmi dolum) gösterilir; ekrandaki eski fiyat varsayılmaz.
      const fill = describeSellFill(d, qty, sellLivePrice);
      const px = fill.price ?? 0;
      setSellDone({
        order: String(d.order_id ?? "—"),
        asset: sellFor.asset,
        qty: fmtPrice(fill.qty ?? qty, 6),
        price: px ? fmtPrice(px, px < 1 ? 6 : 2) : "—",
        total: fill.total ? fmtPrice(fill.total) : "—",
        partial: fill.partial,
        remaining: fill.remaining ? fmtPrice(fill.remaining, 6) : null,
      });
      showToast(
        fill.partial ? `${sellFor.asset} satışı KISMİ doldu${fill.remaining ? ` (kalan ${fmtPrice(fill.remaining, 6)})` : ""}.` : `${sellFor.asset} satış emri tamamlandı.`,
        fill.partial ? "info" : "success",
      );
      refreshAfterOrder();
    } catch (e) {
      if (e instanceof UncertainOrderError) {
        setSellMsg({ ok: false, text: uncertainOrderText("sell", e.timedOut) });
        refreshAfterOrder();
      } else {
        setSellMsg({ ok: false, text: e instanceof Error ? e.message : "Satış emri gönderilemedi" });
      }
    } finally {
      setSellBusy(false);
    }
  };

  // ---- Aksiyonlar: SL / TP Modalı ----
  const openSltpModal = (h: Holding) => {
    setSltpTarget(h);
    setSltpMode("OCO");
    setSltpMsg(null);
    const availableQty = h.free > 0 ? h.free : h.total;
    setSltpQty(exactQtyInput(availableQty));

    const curPrice = Number(liveTicks[h.asset]?.price || h.price_try || 0);

    // 2026-10-16 (basit arayüz): fiyat basamağı sabit 2/6 yerine fiyata göre (`priceDecimals`); 1–10 TL arası
    // coinlerde 2 hane %3'lük stop'u bozuyordu.
    if (h.active_tp_price) {
      setSltpTpPrice(String(h.active_tp_price));
    } else if (curPrice > 0) {
      setSltpTpPrice(roundPriceStr(curPrice * 1.05, curPrice));
    } else {
      setSltpTpPrice("");
    }

    if (h.active_sl_price) {
      setSltpSlPrice(String(h.active_sl_price));
      setSltpSlLimitPrice(roundPriceStr(h.active_sl_price * 0.995, curPrice || h.active_sl_price));
    } else if (curPrice > 0) {
      const sl = curPrice * 0.97;
      setSltpSlPrice(roundPriceStr(sl, curPrice));
      setSltpSlLimitPrice(roundPriceStr(sl * 0.995, curPrice));
    } else {
      setSltpSlPrice("");
      setSltpSlLimitPrice("");
    }

    setSltpCancelExisting(true);
    setSltpModalOpen(true);
  };

  const applyTpPct = (pct: number) => {
    if (!currentTargetPrice) return;
    const target = currentTargetPrice * (1 + pct / 100);
    setSltpTpPrice(roundPriceStr(target, currentTargetPrice));
  };

  const applySlPct = (pct: number) => {
    if (!currentTargetPrice) return;
    const target = currentTargetPrice * (1 - Math.abs(pct) / 100);
    setSltpSlPrice(roundPriceStr(target, currentTargetPrice));
    setSltpSlLimitPrice(roundPriceStr(target * 0.995, currentTargetPrice));
  };

  const applyBreakEven = () => {
    if (!sltpTarget) return;
    const entryPrice = Number(sltpTarget.avg_cost_try || 0);
    const curPrice = Number(currentTargetPrice || liveTicks[sltpTarget.asset]?.price || sltpTarget.price_try || 0);

    if (!entryPrice || entryPrice <= 0) {
      setSltpMsg({ ok: false, text: "Break-Even hesaplanamadı: Alış maliyeti (giriş fiyatı) bulunamadı." });
      return;
    }

    if (curPrice <= entryPrice) {
      setSltpMsg({
        ok: false,
        text: `Fiyat henüz kâra geçmedi. Güncel: ₺${fmtPrice(curPrice)}, Alış Maliyeti: ₺${fmtPrice(entryPrice)}`,
      });
      return;
    }

    // Komisyon oranı (gidiş-dönüş: 2 * komisyon) + %0.05 net kâr kilidi
    const commRate = 2 * commissionPct();
    const profitBuffer = 0.05 / 100;
    const bePrice = entryPrice * (1 + commRate + profitBuffer);

    if (bePrice >= curPrice) {
      setSltpMsg({
        ok: false,
        text: `Fiyat kârda ancak kâr kilidi seviyesinin (₺${fmtPrice(bePrice)}) altında. Güncel fiyatın biraz daha yükselmesi gerekiyor.`,
      });
      return;
    }

    // Yukarı yuvarla: aşağı yuvarlanan stop maliyet+komisyonun altına düşüp "kâr kilidi"ni boşa çıkarabilirdi.
    const slStr = ceilPriceStr(bePrice, curPrice);
    const slLimitStr = roundPriceStr(bePrice * 0.995, curPrice);

    setSltpSlPrice(slStr);
    setSltpSlLimitPrice(slLimitStr);
    setSltpMsg({
      ok: true,
      text: `🔒 Break-Even kâr kilidi ayarlandı: ₺${fmtPrice(bePrice)} (Maliyet: ₺${fmtPrice(entryPrice)} + Komisyon: %${(commRate * 100).toFixed(2)} + Net Kâr: %0.05)`,
    });
  };

  const applyQtyPct = (pct: number) => {
    if (!sltpTarget) return;
    const base = sltpTarget.free > 0 ? sltpTarget.free : sltpTarget.total;
    // Aşağı kes (toFixed yukarı yuvarlıyordu → bakiyeden büyük miktar); %100 = bakiyenin tamamı.
    setSltpQty(pct === 100 ? exactQtyInput(base) : qtyToInput((base * pct) / 100));
  };

  const confirmSltp = async () => {
    if (!sltpTarget || sltpBusy) return;
    if (!sltpQtyNum || sltpQtyNum <= 0) {
      setSltpMsg({ ok: false, text: "Geçerli bir miktar girin." });
      return;
    }
    const tp = parseMoneyInput(sltpTpPrice);
    const sl = parseMoneyInput(sltpSlPrice);
    const slLimit = parseMoneyInput(sltpSlLimitPrice);

    if (sltpMode === "OCO") {
      if (!Number.isFinite(tp) || tp <= 0) {
        setSltpMsg({ ok: false, text: "Geçerli bir Kâr Al (TP) hedef fiyatı girin." });
        return;
      }
      if (!Number.isFinite(sl) || sl <= 0) {
        setSltpMsg({ ok: false, text: "Geçerli bir Zarar Kes (SL) fiyatı girin." });
        return;
      }
      if (tp <= sl) {
        setSltpMsg({ ok: false, text: "Kâr Al hedef fiyatı Zarar Kes fiyatından büyük olmalıdır." });
        return;
      }
    } else if (sltpMode === "SL_ONLY") {
      if (!Number.isFinite(sl) || sl <= 0) {
        setSltpMsg({ ok: false, text: "Geçerli bir Zarar Kes (SL) fiyatı girin." });
        return;
      }
    } else if (sltpMode === "TP_ONLY") {
      if (!Number.isFinite(tp) || tp <= 0) {
        setSltpMsg({ ok: false, text: "Geçerli bir Kâr Al (TP) fiyatı girin." });
        return;
      }
    }

    // 2026-10-16 (basit arayüz): Binance TR kuralı TP > güncel fiyat > SL emirden ÖNCE istemcide de denetlenir
    // (sunucu da iptalden önce reddeder; burada kullanıcı anında ve ağ turu harcamadan öğrenir).
    const ruleError = checkSlTpInputs(sltpMode, tp, sl, currentTargetPrice);
    if (ruleError) {
      setSltpMsg({ ok: false, text: ruleError });
      return;
    }

    setSltpBusy(true);
    setSltpMsg(null);
    try {
      // set-sl-tp idempotent DEĞİL ("iptal → kur"): ağ/zaman aşımı hatasında durum belirsizdir, aşağıda listeler tazelenir.
      const { status, ok, body: d } = await postJsonGuarded<OrderBody>("/api/binance/set-sl-tp", {
        asset: sltpTarget.asset,
        mode: sltpMode,
        quantity: sltpQtyNum,
        tp_price: Number.isFinite(tp) ? tp : undefined,
        sl_price: Number.isFinite(sl) ? sl : undefined,
        sl_limit_price: Number.isFinite(slLimit) && slLimit > 0 ? slLimit : undefined,
        cancel_existing: sltpCancelExisting,
      });
      if (!ok || !d.ok) throw new Error(orderFailureText("sltp", status, d.detail));
      showToast(`${sltpTarget.asset} için ${sltpMode} emri başarıyla kuruldu!`, "success");
      setSltpModalOpen(false);
      reloadAccount();
    } catch (e) {
      if (e instanceof UncertainOrderError) {
        setSltpMsg({ ok: false, text: uncertainOrderText("sltp", e.timedOut) });
      } else {
        setSltpMsg({ ok: false, text: e instanceof Error ? e.message : "Emir gönderilemedi" });
      }
      // Başarısız istek de eski emirleri iptal etmiş olabilir → gerçek durumu göster (korumasız pozisyon uyarısı KPI'da).
      reloadAccount();
    } finally {
      setSltpBusy(false);
    }
  };

  // ---- Aksiyonlar: Emir İptal ----
  const handleCancelOrder = async (orderId: number, symbol: string) => {
    if (cancellingOrderId !== null) return;
    setCancellingOrderId(orderId);
    try {
      const r = await apiRequest(`${API_BASE}/api/binance/cancel-order`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ order_id: orderId, symbol }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.ok) throw new Error(d.detail || "Emir iptal edilemedi");
      showToast(`Emir #${orderId} iptal edildi.`, "info");
      reloadAccount();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Emir iptal edilemedi", "error");
    } finally {
      setCancellingOrderId(null);
    }
  };

  const handleCancelAllOrders = async () => {
    if (openOrders.length === 0 || cancelAllBusyRef.current) return;
    if (!window.confirm(`${openOrders.length} adet bekleyen emrin tamamını iptal etmek istediğinize emin misiniz?`)) return;
    cancelAllBusyRef.current = true;
    setOpenOrdersLoading(true);
    let successCount = 0;
    let failCount = 0;
    const attemptedIds = openOrders.map((o) => o.orderId);
    for (const ord of openOrders) {
      try {
        const r = await apiRequest(`${API_BASE}/api/binance/cancel-order`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ order_id: ord.orderId, symbol: ord.symbol }),
        });
        // P0-4: `apiRequest` non-ok yanıtta THROW ETMEZ (yalnız apiFetch/getJSON
        // eder). Burada `r.ok` kontrol edilmezse başarısız iptaller de sayılır ve
        // canlı SL/TP emirleri durmaya devam ederken "N emir iptal edildi" denir.
        const d = await r.json().catch(() => ({}));
        if (r.ok && d?.ok !== false) successCount++;
        else failCount++;
      } catch {
        // Ağ hatası: emir iptal EDİLMEDİ — başarı sayma.
        failCount++;
      }
    }
    // Gerçeği söyle: kısmi başarısızlık gizlenmez (aksi halde kullanıcı iptal
    // edildiğini sanıp korumasız pozisyonla kalır).
    // 2026-10-16 (basit arayüz): sonuç İSTEK sayılarına değil BORSADAKİ güncel listeye göre bildirilir — OCO'nun bir
    // bacağı iptal edilince diğeri de düştüğü için ikinci bacağın "hata"sı sahte alarm üretiyordu; tersine ağ hatası
    // yutulan bir emir de hâlâ açık görünür.
    let stillOpen: number[] | null = null;
    try {
      const fresh = await apiRequest(`${API_BASE}/api/binance/open-orders`, { cache: "no-store" });
      if (fresh.ok) {
        const fd = await fresh.json();
        const list = (fd.orders || []) as OpenOrder[];
        stillOpen = list.map((o) => o.orderId);
        setOpenOrders(list);
      }
    } catch { /* güncel liste alınamadı → istek sayılarıyla bildir */ }
    const summary = summarizeCancelAll(attemptedIds, stillOpen, successCount, failCount);
    showToast(summary.text, summary.level);
    // Açık emir listesi yukarıda zaten tazelendi; yalnız alınamadıysa yeniden istenir.
    void loadOrd();
    if (stillOpen === null) void loadOpenOrders();
    cancelAllBusyRef.current = false;
    setOpenOrdersLoading(false);
  };

  return (
    <div className="page-shell">
      {/* Toast Bildirimi */}
      {toast && (
        <div
          role={toast.type === "error" ? "alert" : "status"}
          className="fixed top-5 right-5 z-[300] flex max-w-[min(92vw,28rem)] items-center gap-3 rounded-lg border border-bunker-700 bg-bunker-950 px-4 py-3 shadow-2xl backdrop-blur-md"
        >
          <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${toast.type === "success" ? "bg-neon-green" : toast.type === "error" ? "bg-neon-red" : "bg-yellow-300"}`} />
          <p className="font-mono text-xs font-medium text-white">
            {/* Renk tek başına anlam taşımasın: durum metni de yazılır. */}
            <span className="mr-1.5 font-bold">{toast.type === "success" ? "Başarılı:" : toast.type === "error" ? "Hata:" : "Bilgi:"}</span>
            {toast.text}
          </p>
        </div>
      )}

      {/* Sayfa Başlığı ve Aksiyonlar */}
      <div className="page-heading flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <p className="eyebrow text-neon-green">BINANCE TR</p>
            <span className="rounded bg-neon-green/10 px-1.5 py-0.5 font-mono text-[9px] font-bold text-neon-green border border-neon-green/30">
              TERMINAL
            </span>
          </div>
          <h1 className="font-mono text-2xl font-bold text-white">Canlı Trade & Portföy Takip Ekranı</h1>
          <p className="mt-1 text-sm text-bunker-muted">
            Binance TR canlı bakiyesi, anlık K/Z, tek tıkla Stop-Loss & Take-Profit (OCO) emir yönetimi ve gün içi işlem defteri.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {configured && (
            <span
              className={
                "rounded border px-2.5 py-1 font-mono text-[11px] font-bold " +
                (sellEnabled
                  ? "border-neon-green/50 bg-neon-green/10 text-neon-green"
                  : "border-yellow-400/50 bg-yellow-400/10 text-yellow-400")
              }
            >
              {sellEnabled ? "● GERÇEK EMİR AÇIK" : "○ GERÇEK EMİR KAPALI"}
            </span>
          )}
          <button
            type="button"
            onClick={openBuy}
            disabled={!configured || !sellEnabled}
            className="ui-button ui-button-primary disabled:opacity-40"
            title={!sellEnabled ? "Canlı işlem kapalı (Ayarlar > Canlı işlem anahtarı)" : "Piyasa fiyatından alım yap"}
          >
            + ALIM YAP
          </button>
          <button
            type="button"
            onClick={() => {
              setSellToggle(sellEnabled);
              setKeyError("");
              setSettingsOpen(true);
            }}
            className="ui-button ui-button-secondary"
          >
            ⚙ AYARLAR
          </button>
        </div>
      </div>

      {!configured ? (
        <section className="card mt-6 grid gap-6 py-10 px-6 text-center md:grid-cols-[1fr_auto] md:text-left md:items-center">
          <div className="flex flex-col items-center gap-4 md:items-start">
            <p className="text-5xl">🔑</p>
            <h2 className="font-mono text-xl font-bold text-white">Binance TR Hesabını Bağla</h2>
            <p className="max-w-lg text-sm text-bunker-muted">
              Canlı bakiyenizi görmek, pozisyonlarınıza Stop-Loss & Take-Profit emirleri girmek ve hızlı alım/satım yapmak için
              <span className="text-white font-bold"> kendi API anahtarlarınızı</span> bağlayın. Anahtarlarınız şifrelenerek
              yalnız sizin hesabınıza kaydedilir — kimse ile paylaşılmaz.
            </p>
            <div className="flex flex-wrap items-center justify-center gap-2 md:justify-start">
              <button type="button" onClick={() => setSettingsOpen(true)} className="ui-button ui-button-primary">
                ⚡ HESABI BAĞLA
              </button>
              <button
                type="button"
                onClick={async () => {
                  setSellToggle(true);
                  await saveKeys(true, true);
                }}
                disabled={saving}
                className="ui-button ui-button-secondary disabled:opacity-40"
                title="Anahtarları kaydet ve gerçek emir gönderimini hemen aç"
              >
                {saving ? "..." : "BAĞLA + GERÇEK EMİR AÇ"}
              </button>
            </div>
          </div>
          <div className="rounded-xl border border-bunker-700 bg-bunker-900/60 p-4 text-left space-y-2 max-w-sm">
            <p className="eyebrow text-cyan-300">API ANAHTARI İZİNLERİ</p>
            <ul className="space-y-1.5 font-mono text-[11px] text-bunker-muted">
              <li>✅ <span className="text-neon-green font-bold">Read</span> — bakiye ve pozisyon okuma</li>
              <li>✅ <span className="text-cyan-300 font-bold">Spot Trade</span> — alım/satım emirleri</li>
              <li>⛔ <span className="text-neon-red font-bold">Withdrawals</span> — KAPALI tutun (gerekmez, güvenli olur)</li>
            </ul>
            <p className="border-t border-bunker-800 pt-2 text-[11px] text-bunker-muted">
              Binance TR → Hesabım → API Yönetimi'nden yeni anahtar oluşturun.
            </p>
          </div>
        </section>
      ) : (
        <>
          {Object.entries(loadErrors).map(([key, message]) => (
            <div key={key} role="alert" className="mt-2 rounded-lg border border-neon-red/40 bg-neon-red/10 px-4 py-2 text-sm text-neon-red">
              {message}
            </div>
          ))}

          {/* ÜST KPI DASHBOARD BAR */}
          <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            {/* Toplam Portföy */}
            <div className="card relative overflow-hidden">
              <div className="absolute top-0 left-0 h-1 w-full bg-neon-green/40" />
              <p className="eyebrow">TOPLAM PORTFÖY DEĞERİ</p>
              <p className="mt-1 font-mono text-xl font-bold text-white">₺{fmtPrice(totalValueTry)}</p>
              {Number(liveTicks["USDT"]?.price) > 0 && (
                <p className="mt-0.5 text-[11px] text-bunker-muted">
                  ~${fmtPrice(totalValueTry / Number(liveTicks["USDT"]?.price))} USD
                </p>
              )}
            </div>

            {/* Açık K/Z (Unrealized PnL) */}
            <div className="card relative overflow-hidden">
              <div className={`absolute top-0 left-0 h-1 w-full ${totalUnrealizedPnlTry >= 0 ? "bg-neon-green" : "bg-neon-red"}`} />
              <p className="eyebrow">AÇIK K/Z (UNREALIZED)</p>
              <p className={`mt-1 font-mono text-xl font-bold ${totalUnrealizedPnlTry >= 0 ? "text-neon-green" : "text-neon-red"}`}>
                {totalUnrealizedPnlTry >= 0 ? "+" : "−"}₺{fmtPrice(Math.abs(totalUnrealizedPnlTry))}
              </p>
              <p className="mt-0.5 text-[11px] text-bunker-muted">anlık fiyatlarla, gidiş-dönüş komisyonu düşülmüş (net) pozisyon kârı</p>
            </div>

            {/* Günün Gerçekleşen K/Z */}
            <div className="card relative overflow-hidden">
              <div className={`absolute top-0 left-0 h-1 w-full ${(daily?.realized_pnl_try ?? 0) >= 0 ? "bg-neon-green/60" : "bg-neon-red/60"}`} />
              <p className="eyebrow">GÜNLÜK NET K/Z ({tradeDay})</p>
              {/* 2026-10-16 (basit arayüz): veri yokken/yüklenirken "+₺0,00" (sahte başabaş) yerine "—". */}
              <p className={`mt-1 font-mono text-xl font-bold ${daily == null ? "text-bunker-muted" : daily.realized_pnl_try >= 0 ? "text-neon-green" : "text-neon-red"}`}>
                {daily == null ? "—" : `${daily.realized_pnl_try >= 0 ? "+" : "−"}₺${fmtPrice(Math.abs(daily.realized_pnl_try))}`}
              </p>
              <p className="mt-0.5 text-[11px] text-bunker-muted">
                {daily ? `${daily.wins} kazanç · ${daily.losses} kayıp` : trLoading ? "yükleniyor…" : loadErrors.trades ? "alınamadı" : "veri yok"}
              </p>
            </div>

            {/* Nakit Bakiye */}
            <div className="card relative overflow-hidden">
              <div className="absolute top-0 left-0 h-1 w-full bg-cyan-400/40" />
              <p className="eyebrow">NAKİT LİKİDİTE</p>
              <p className="mt-1 font-mono text-lg font-bold text-cyan-300">₺{fmtPrice(freeOf("TRY"))}</p>
              <p className="mt-0.5 text-[11px] text-bunker-muted">
                {fmtPrice(freeOf("USDT"))} USDT boşta
              </p>
            </div>

            {/* Risk & Koruma Durumu */}
            <div className="card relative overflow-hidden">
              <div className={`absolute top-0 left-0 h-1 w-full ${protectedCount === totalCoinPositions && totalCoinPositions > 0 ? "bg-neon-green" : "bg-yellow-400"}`} />
              <p className="eyebrow">SL / TP KORUMA DURUMU</p>
              <div className="mt-1 flex items-center gap-2">
                <span className="font-mono text-xl font-bold text-white">
                  {protectedCount} / {totalCoinPositions}
                </span>
                <span className={`rounded px-1.5 py-0.5 font-mono text-[9px] font-bold ${protectedCount === totalCoinPositions && totalCoinPositions > 0 ? "bg-neon-green/10 text-neon-green border border-neon-green/30" : "bg-yellow-400/10 text-yellow-400 border border-yellow-400/30"}`}>
                  {protectedCount === totalCoinPositions && totalCoinPositions > 0 ? "TAM KORUMALI" : `${totalCoinPositions - protectedCount} KORUMASIZ`}
                </span>
              </div>
              <p className="mt-0.5 text-[11px] text-bunker-muted">
                {openOrders.length} aktif açık emir
              </p>
            </div>
          </div>

          {/* ÇIKIŞ SİNYALİ AKIŞI — pozisyon varken yukarı akan canlı kararlar */}
          <div className="mt-4">
            <ExitSignalFeed />
          </div>

          {/* SEKME NAVİGASYONU */}
          <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-b border-bunker-700 pb-2">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setActiveTab("positions")}
                className={`rounded-lg px-4 py-2 font-mono text-xs font-bold transition-all ${
                  activeTab === "positions"
                    ? "bg-neon-green/15 text-neon-green border border-neon-green/40 shadow-sm"
                    : "text-bunker-muted hover:bg-bunker-800 hover:text-white border border-transparent"
                }`}
              >
                📊 Açık Pozisyonlar ({visibleHoldings.length})
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("openOrders")}
                className={`flex items-center gap-1.5 rounded-lg px-4 py-2 font-mono text-xs font-bold transition-all ${
                  activeTab === "openOrders"
                    ? "bg-cyan-500/15 text-cyan-400 border border-cyan-500/40 shadow-sm"
                    : "text-bunker-muted hover:bg-bunker-800 hover:text-white border border-transparent"
                }`}
              >
                📋 Bekleyen Emirler / SL-TP ({openOrders.length})
                {openOrders.length > 0 && (
                  <span className="h-2 w-2 rounded-full bg-cyan-400" />
                )}
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("trades")}
                className={`rounded-lg px-4 py-2 font-mono text-xs font-bold transition-all ${
                  activeTab === "trades"
                    ? "bg-yellow-400/15 text-yellow-400 border border-yellow-400/40 shadow-sm"
                    : "text-bunker-muted hover:bg-bunker-800 hover:text-white border border-transparent"
                }`}
              >
                📈 Günün İşlemleri & Trade Defteri ({trades.length})
              </button>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  reloadAccount();
                  if (activeTab === "trades") void loadTrades();
                  showToast("Veriler yenilendi.", "info");
                }}
                disabled={ordLoading || openOrdersLoading}
                className="ui-button ui-button-secondary !py-1 !text-xs"
                title="Tüm verileri yenile"
              >
                ⟳ Yenile
              </button>
            </div>
          </div>

          {/* TAB 1: AÇIK POZİSYONLAR */}
          {activeTab === "positions" && (
            <section className="mt-4 space-y-3">
              {/* Filtre Barı */}
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-bunker-700/60 bg-bunker-900/40 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    aria-label="İşlem sembolü ara" placeholder="Sembol ara (örn: BTC, AVAX)..."
                    value={searchFilter}
                    onChange={(e) => setSearchFilter(e.target.value)}
                    className="input w-48 font-mono text-xs !py-1.5"
                  />
                  <div className="flex items-center rounded-lg border border-bunker-700 bg-bunker-950 p-0.5 text-xs font-mono">
                    <button
                      type="button"
                      onClick={() => setPositionFilter("all")}
                      className={`rounded px-2.5 py-1 ${positionFilter === "all" ? "bg-bunker-800 text-white font-bold" : "text-bunker-muted hover:text-white"}`}
                    >
                      Tümü
                    </button>
                    <button
                      type="button"
                      onClick={() => setPositionFilter("unprotected")}
                      className={`rounded px-2.5 py-1 ${positionFilter === "unprotected" ? "bg-yellow-400/20 text-yellow-300 font-bold" : "text-bunker-muted hover:text-white"}`}
                    >
                      ⚠️ Korumasızlar
                    </button>
                    <button
                      type="button"
                      onClick={() => setPositionFilter("profit")}
                      className={`rounded px-2.5 py-1 ${positionFilter === "profit" ? "bg-neon-green/20 text-neon-green font-bold" : "text-bunker-muted hover:text-white"}`}
                    >
                      🟢 Kârdakiler
                    </button>
                    <button
                      type="button"
                      onClick={() => setPositionFilter("loss")}
                      className={`rounded px-2.5 py-1 ${positionFilter === "loss" ? "bg-neon-red/20 text-neon-red font-bold" : "text-bunker-muted hover:text-white"}`}
                    >
                      🔴 Zarardakiler
                    </button>
                  </div>
                </div>

                <div className="flex items-center gap-3">
                  <label className="flex cursor-pointer items-center gap-2 font-mono text-xs text-bunker-muted">
                    <input
                      type="checkbox"
                      checked={hideSmall}
                      onChange={(e) => setHideSmall(e.target.checked)}
                      className="h-3.5 w-3.5 accent-[color:var(--neon-green,#22c55e)]"
                    />
                    50 TL altını gizle
                  </label>
                  {ordLoading && (
                    <span className="font-mono text-[10px] text-bunker-muted animate-pulse">
                      Güncelleniyor...
                    </span>
                  )}
                </div>
              </div>

              {/* Pozisyonlar — Mobil Kart Görünümü (sm altı) */}
              <div className="space-y-2.5 sm:hidden">
                {visibleHoldings.length === 0 ? (
                  <div className="card p-6 text-center font-mono text-sm text-bunker-muted" role="status">
                    {positionsEmptyText}
                  </div>
                ) : (
                  visibleHoldings.map((h) => {
                    const pnlToneCls = h.pnl_try == null ? "text-bunker-muted" : h.pnl_try >= 0 ? "text-neon-green" : "text-neon-red";
                    const hasSl = h.active_sl_price != null && h.active_sl_price > 0;
                    const hasTp = h.active_tp_price != null && h.active_tp_price > 0;
                    const protectedPos = h.asset === "TRY" || hasSl || hasTp || h.has_active_order;
                    if (h.asset === "TRY") {
                      return (
                        <div key={h.asset} className="rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3.5">
                          <div className="flex items-center justify-between">
                            <div>
                              <span className="font-mono text-base font-black text-white">TRY</span>
                              <span className="ml-2 rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[9px] font-bold text-cyan-300 border border-cyan-500/30">NAKİT</span>
                            </div>
                            <span className="font-mono text-base font-black text-cyan-300">₺{fmtPrice(h.total)}</span>
                          </div>
                        </div>
                      );
                    }
                    return (
                      <div key={h.asset} className="rounded-xl border border-bunker-800 bg-bunker-900/40 p-3.5">
                        {/* Üst satır: sembol + K/Z */}
                        <div className="flex items-start justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-base font-black text-white">{h.asset}</span>
                            <span className={`text-sm ${tickDir[h.asset] === "up" ? "text-neon-green" : tickDir[h.asset] === "down" ? "text-neon-red" : "text-bunker-muted"}`}>
                              {tickDir[h.asset] === "up" ? "▲" : tickDir[h.asset] === "down" ? "▼" : ""}
                            </span>
                          </div>
                          <div className="text-right">
                            <p className={`font-mono text-sm font-black ${pnlToneCls}`}>
                              {h.pnl_try != null ? `${h.pnl_try >= 0 ? "+" : "−"}₺${fmtPrice(Math.abs(h.pnl_try))}` : "—"}
                            </p>
                            {h.pnl_pct != null && (
                              <p className={`font-mono text-[10px] font-bold ${pnlToneCls}`}>
                                {h.pnl_pct >= 0 ? "+" : "−"}%{fmtPrice(Math.abs(h.pnl_pct), 2)}
                              </p>
                            )}
                          </div>
                        </div>
                        {/* Orta satır: fiyat + değer + miktar */}
                        <div className="mt-2 grid grid-cols-3 gap-2 rounded-lg border border-bunker-800/70 bg-bunker-950/60 p-2 font-mono text-[10px]">
                          <div>
                            <p className="text-bunker-muted">FİYAT</p>
                            <p className="font-bold text-white">{h.price_try != null ? `₺${fmtPrice(h.price_try, h.price_try < 1 ? 6 : 2)}` : "—"}</p>
                          </div>
                          <div>
                            <p className="text-bunker-muted">DEĞER</p>
                            <p className="font-bold text-white">{h.value_try != null ? `₺${fmtPrice(h.value_try)}` : "—"}</p>
                          </div>
                          <div>
                            <p className="text-bunker-muted">MİKTAR</p>
                            <p className="font-bold text-white">{fmtPrice(h.free, 6)}</p>
                          </div>
                        </div>
                        {/* Koruma durumu */}
                        <div className="mt-2 flex items-center gap-1.5 flex-wrap">
                          {protectedPos ? (
                            <>
                              {hasTp && <span className="rounded bg-neon-green/10 px-1.5 py-0.5 font-mono text-[9px] font-bold text-neon-green border border-neon-green/30">🎯 TP ₺{fmtPrice(h.active_tp_price, (h.active_tp_price ?? 0) < 1 ? 6 : 2)}</span>}
                              {hasSl && <span className="rounded bg-neon-red/10 px-1.5 py-0.5 font-mono text-[9px] font-bold text-neon-red border border-neon-red/30">🛑 SL ₺{fmtPrice(h.active_sl_price, (h.active_sl_price ?? 0) < 1 ? 6 : 2)}</span>}
                              {!hasSl && !hasTp && h.has_active_order && <span className="rounded bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[9px] font-bold text-cyan-300 border border-cyan-500/30">📋 Emir var</span>}
                            </>
                          ) : (
                            <span className="rounded bg-yellow-400/10 px-2 py-0.5 font-mono text-[9px] font-bold text-yellow-300 border border-yellow-400/30">⚠️ Korumasız</span>
                          )}
                        </div>
                        {/* Aksiyonlar */}
                        <div className="mt-3 flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setChartFor(h)}
                            title={`${h.asset}/TRY canlı grafik`}
                            className="flex h-10 flex-1 items-center justify-center rounded-lg border border-cyan-500/40 bg-cyan-500/10 font-mono text-[11px] font-bold text-cyan-300 hover:bg-cyan-500/25 transition-colors touch-target"
                          >
                            📈 Grafik
                          </button>
                          <button
                            type="button"
                            onClick={() => openSltpModal(h)}
                            disabled={!sellEnabled}
                            title="SL/TP kur veya güncelle"
                            className="flex h-10 flex-1 items-center justify-center rounded-lg border border-cyan-500/50 bg-cyan-500/10 font-mono text-[11px] font-bold text-cyan-300 hover:bg-cyan-500/20 disabled:opacity-40 transition-colors touch-target"
                          >
                            🛡️ SL/TP
                          </button>
                          {h.asset !== "TRY" && (h.pnl_pct ?? 0) > 0 && (
                            <button
                              type="button"
                              onClick={() => void toggleTrailing(h)}
                              disabled={trailingBusy === h.asset || !sellEnabled}
                              title={trailingGuards[h.asset]
                                ? "Trailing koruması AÇIK — kapat"
                                : "Trailing koruması aç (kâr takibi; tetikte market satış)"}
                              className={`flex h-11 min-w-[4.5rem] flex-1 items-center justify-center gap-1 rounded-lg border px-2 font-mono text-[12px] font-bold transition-colors touch-target ${trailingGuards[h.asset] ? "border-neon-green/60 bg-neon-green/15 text-neon-green hover:bg-neon-green/25" : "border-bunker-700 bg-bunker-900 text-bunker-muted hover:text-white hover:border-cyan-400"}`}
                            >
                              <span className="text-[15px] leading-none">🛡️</span>
                              <span>{trailingBusy === h.asset ? "…" : trailingGuards[h.asset] ? "AÇIK" : "Takip"}</span>
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => openSell(h)}
                            disabled={!sellEnabled || h.free <= 0 || h.price_try == null}
                            title="Piyasa fiyatından hızlı sat"
                            className="flex h-10 flex-1 items-center justify-center rounded-lg border border-neon-red/50 bg-neon-red/10 font-mono text-[11px] font-bold text-neon-red hover:bg-neon-red/20 disabled:opacity-30 transition-colors touch-target"
                          >
                            ⚡ Sat
                          </button>
                        </div>
                      </div>
                    );
                  })
                )}
              </div>

              {/* Pozisyonlar Tablosu (Masaüstü) */}
              <div className="card !p-0 overflow-hidden hidden sm:block">
                {visibleHoldings.length === 0 ? (
                  <div className="p-8 text-center font-mono text-sm text-bunker-muted" role="status">
                    {positionsEmptyText}
                  </div>
                ) : (
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th className="w-10 text-center">Grafik</th>
                          <th>Varlık</th>
                          <th>Boşta / Kilitli Miktar</th>
                          <th>Alış Maliyeti</th>
                          <th>Güncel Fiyat</th>
                          <th>Anlık K/Z (net)</th>
                          <th>TRY Değeri</th>
                          <th>SL / TP Durumu</th>
                          <th className="text-right">Aksiyonlar</th>
                        </tr>
                      </thead>
                      <tbody>
                        {visibleHoldings.map((h) => {
                          const pnlToneCls = h.pnl_try == null ? "" : h.pnl_try >= 0 ? "text-neon-green" : "text-neon-red";
                          const dir = tickDir[h.asset];
                          const hasSl = h.active_sl_price != null && h.active_sl_price > 0;
                          const hasTp = h.active_tp_price != null && h.active_tp_price > 0;

                          return (
                            <tr key={h.asset} className="hover:bg-bunker-900/60 transition-colors">
                              <td className="text-center">
                                {h.asset !== "TRY" ? (
                                  <button
                                    type="button"
                                    onClick={() => setChartFor(h)}
                                    title={`${h.asset}/TRY Canlı Pozisyon Grafiği (M5, Bollinger Bands, SL/TP Sürükle-Bırak)`}
                                    className="inline-flex items-center justify-center rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-2 py-1 text-cyan-300 hover:bg-cyan-500/25 hover:border-cyan-400 hover:scale-105 shadow-sm transition-all"
                                  >
                                    <span className="text-xs font-mono font-bold">📈</span>
                                  </button>
                                ) : (
                                  <span className="text-bunker-muted text-xs">—</span>
                                )}
                              </td>
                              <td>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    onClick={() => h.asset !== "TRY" && setChartFor(h)}
                                    className={`font-mono text-sm font-bold text-white transition-colors text-left flex items-center gap-1 ${
                                      h.asset !== "TRY" ? "hover:text-cyan-300 cursor-pointer" : ""
                                    }`}
                                    title={h.asset !== "TRY" ? `${h.asset}/TRY Grafiğini Aç` : undefined}
                                  >
                                    <span>{h.asset}</span>
                                    {h.asset !== "TRY" && <span className="text-[10px] text-cyan-400/70">↗</span>}
                                  </button>
                                  {dir && h.asset !== "TRY" && (
                                    <span className={`font-mono text-[10px] font-bold ${dir === "up" ? "text-neon-green" : "text-neon-red"}`}>
                                      {dir === "up" ? "▲" : "▼"}
                                    </span>
                                  )}
                                  {h.asset !== "TRY" && (h.pnl_pct ?? 0) > 0 && (
                                    <button
                                      type="button"
                                      onClick={() => void toggleTrailing(h)}
                                      disabled={trailingBusy === h.asset || !sellEnabled}
                                      title={trailingGuards[h.asset]
                                        ? `Trailing AÇIK — tepe +%${(trailingGuards[h.asset].peak_gain_pct ?? 0).toFixed(1)} · eşik %${trailingGuards[h.asset].giveback_pct ?? 35}${(trailingGuards[h.asset] as { giveback_source?: string }).giveback_source === "atr" ? " (ATR)" : ""}${(trailingGuards[h.asset] as { trigger_price?: number }).trigger_price ? " · tetik ₺" + (trailingGuards[h.asset] as { trigger_price?: number }).trigger_price!.toFixed(4) : ""}`
                                        : "Trailing koruması aç — tetikte market satış"}
                                      className={`ml-1 inline-flex min-h-[2rem] items-center gap-1 rounded-md border px-2 font-mono text-[11px] font-bold transition-colors ${trailingGuards[h.asset] ? "border-neon-green/60 bg-neon-green/15 text-neon-green" : "border-bunker-700 bg-bunker-900 text-bunker-muted hover:text-white hover:border-cyan-400"}`}
                                    >
                                      <span className="text-[14px] leading-none">🛡</span>
                                      <span>{trailingBusy === h.asset ? "…" : trailingGuards[h.asset] ? "AÇIK" : "Takip"}</span>
                                    </button>
                                  )}
                                </div>
                              </td>
                              <td className="font-mono text-xs">
                                <div>{fmtPrice(h.free, 6)}</div>
                                {h.locked > 0 && (
                                  <div className="text-[10px] text-cyan-400">
                                    🔒 {fmtPrice(h.locked, 6)} kilitli
                                  </div>
                                )}
                              </td>
                              <td className="font-mono text-xs text-bunker-muted">
                                {h.avg_cost_try != null ? `₺${fmtPrice(h.avg_cost_try, h.avg_cost_try < 1 ? 6 : 2)}` : "—"}
                              </td>
                              <td className={`font-mono text-xs tabular-nums font-medium whitespace-nowrap ${dir ? (dir === "up" ? "text-neon-green" : "text-neon-red") : "text-white"}`}>
                                {h.price_try != null ? `₺${fmtPrice(h.price_try, h.price_try < 1 ? 6 : 2)}` : "—"}
                              </td>
                              <td className={`font-mono text-xs font-bold tabular-nums whitespace-nowrap ${pnlToneCls}`}>
                                {h.pnl_try != null ? (
                                  <>
                                    <span className={h.pnl_try >= 0 ? "text-neon-green" : "text-neon-red"}>
                                      {h.pnl_try >= 0 ? "+" : "−"}₺{fmtPrice(Math.abs(h.pnl_try))}
                                    </span>
                                    {h.pnl_pct != null && (
                                      <span className={`ml-1 text-[11px] font-normal ${h.pnl_try >= 0 ? "text-neon-green" : "text-neon-red"}`}>
                                        ({h.pnl_pct >= 0 ? "+" : "−"}%{fmtPrice(Math.abs(h.pnl_pct), 2)})
                                      </span>
                                    )}
                                  </>
                                ) : "—"}
                              </td>
                              <td className="font-mono text-xs font-bold text-white tabular-nums whitespace-nowrap">
                                {h.value_try != null ? `₺${fmtPrice(h.value_try)}` : "—"}
                              </td>
                              <td>
                                {h.asset === "TRY" ? (
                                  <span className="text-[11px] text-bunker-muted">Nakit</span>
                                ) : hasSl || hasTp ? (
                                  <div className="flex flex-col gap-0.5">
                                    {hasTp && (
                                      <span className="inline-flex items-center gap-1 rounded bg-neon-green/10 px-1.5 py-0.5 font-mono text-[10px] font-bold text-neon-green border border-neon-green/30">
                                        🎯 TP: ₺{fmtPrice(h.active_tp_price, (h.active_tp_price ?? 0) < 1 ? 6 : 2)}
                                      </span>
                                    )}
                                    {hasSl && (
                                      <span className="inline-flex items-center gap-1 rounded bg-neon-red/10 px-1.5 py-0.5 font-mono text-[10px] font-bold text-neon-red border border-neon-red/30">
                                        🛑 SL: ₺{fmtPrice(h.active_sl_price, (h.active_sl_price ?? 0) < 1 ? 6 : 2)}
                                      </span>
                                    )}
                                  </div>
                                ) : (
                                  <span className="inline-flex items-center gap-1 rounded bg-yellow-400/10 px-2 py-0.5 font-mono text-[10px] font-bold text-yellow-300 border border-yellow-400/30">
                                    ⚠️ Korumasız
                                  </span>
                                )}
                              </td>
                              <td className="text-right">
                                <div className="flex items-center justify-end gap-1.5">
                                  {h.asset !== "TRY" && (
                                    <button
                                      type="button"
                                      onClick={() => openSltpModal(h)}
                                      disabled={!sellEnabled}
                                      title={!sellEnabled ? "Gerçek işlem kapalı" : "Stop-Loss ve Take-Profit (OCO) kur veya güncelle"}
                                      className="rounded border border-cyan-500/50 bg-cyan-500/10 px-2.5 py-1 font-mono text-[11px] font-bold text-cyan-300 hover:bg-cyan-500/20 disabled:opacity-40 transition-colors"
                                    >
                                      🛡️ SL / TP
                                    </button>
                                  )}
                                  <button
                                    type="button"
                                    onClick={() => openSell(h)}
                                    disabled={!sellEnabled || h.free <= 0 || h.asset === "TRY" || h.price_try == null}
                                    title={!sellEnabled ? "Canlı işlem kapalı" : h.free <= 0 ? "Boşta bakiye yok" : "Piyasa fiyatından hızlı sat"}
                                    className="rounded border border-neon-red/50 bg-neon-red/10 px-2 py-1 font-mono text-[11px] font-bold text-neon-red hover:bg-neon-red/20 disabled:opacity-30 transition-colors"
                                  >
                                    ⚡ SAT
                                  </button>
                                  {h.asset !== "TRY" && (h.avg_cost_try ?? 0) > 0 && h.has_active_order && (
                                    <button
                                      type="button"
                                      onClick={() => { openSltpModal(h); }}
                                      title="Kâr kilitli (Break-Even) — SL güncellemek için tıkla"
                                      className="rounded border border-amber-400/50 bg-amber-400/10 px-2 py-1 font-mono text-[11px] font-bold text-amber-300 hover:bg-amber-400/25 transition-colors"
                                    >
                                      🔒 BE
                                    </button>
                                  )}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>
          )}

          {/* TAB 2: BEKLEYEN EMİRLER (OPEN ORDERS & SL/TP) */}
          {activeTab === "openOrders" && (
            <section className="mt-4 space-y-3">
              <div className="flex items-center justify-between rounded-lg border border-bunker-700/60 bg-bunker-900/40 p-3">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-xs font-bold text-white">
                    Toplam {openOrders.length} Bekleyen Açık Emir
                  </span>
                  <span className="text-[11px] text-bunker-muted">
                    (OCO, Stop-Loss ve Limit satış/alış emirleri)
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={handleCancelAllOrders}
                    disabled={openOrders.length === 0 || openOrdersLoading}
                    className="rounded border border-neon-red/50 bg-neon-red/10 px-3 py-1 font-mono text-xs font-bold text-neon-red hover:bg-neon-red/20 disabled:opacity-40 transition-colors"
                  >
                    ✕ TÜMÜNÜ İPTAL ET
                  </button>
                </div>
              </div>

              <div className="card !p-0 overflow-hidden">
                {openOrders.length === 0 ? (
                  <div className="p-8 text-center font-mono text-sm text-bunker-muted">
                    Şu anda borsada bekleyen açık veya tetikleyici emir bulunmuyor.
                  </div>
                ) : (
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Emir ID</th>
                          <th>Sembol</th>
                          <th>Yön</th>
                          <th>Tip</th>
                          <th>Miktar</th>
                          <th>Limit Fiyat</th>
                          <th>Tetikleme (Stop) Fiyatı</th>
                          <th>Zaman</th>
                          <th>Durum</th>
                          <th className="text-right">İşlem</th>
                        </tr>
                      </thead>
                      <tbody>
                        {openOrders.map((ord) => {
                          const isSell = String(ord.side).toUpperCase() === "SELL" || ord.side === "1";
                          const hasStop = parseFloat(ord.stopPrice || "0") > 0;
                          return (
                            <tr key={ord.orderId} className="hover:bg-bunker-900/60 transition-colors">
                              <td className="font-mono text-xs text-bunker-muted">#{ord.orderId}</td>
                              <td className="font-mono text-xs font-bold text-white">{ord.symbol}</td>
                              <td>
                                <span className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-bold ${isSell ? "bg-neon-red/15 text-neon-red border border-neon-red/30" : "bg-neon-green/15 text-neon-green border border-neon-green/30"}`}>
                                  {isSell ? "SAT" : "AL"}
                                </span>
                              </td>
                              <td className="font-mono text-xs">
                                <span className="rounded bg-bunker-800 px-1.5 py-0.5 text-[10px] text-bunker-muted border border-bunker-700">
                                  {ord.type}
                                </span>
                              </td>
                              <td className="font-mono text-xs">{fmtPrice(ord.origQty, 6)}</td>
                              <td className="font-mono text-xs font-medium text-white">
                                {parseFloat(ord.price) > 0 ? `₺${fmtPrice(ord.price, parseFloat(ord.price) < 1 ? 6 : 2)}` : "Piyasa"}
                              </td>
                              <td className="font-mono text-xs">
                                {hasStop ? (
                                  <span className="font-bold text-neon-red">
                                    ₺{fmtPrice(ord.stopPrice, parseFloat(ord.stopPrice) < 1 ? 6 : 2)}
                                  </span>
                                ) : (
                                  <span className="text-bunker-muted">—</span>
                                )}
                              </td>
                              <td className="font-mono text-[11px] text-bunker-muted">{fmtTime(ord.time)}</td>
                              <td>
                                <span className="rounded bg-yellow-400/10 px-1.5 py-0.5 font-mono text-[10px] font-bold text-yellow-300 border border-yellow-400/30">
                                  {ord.status || "BEKLİYOR"}
                                </span>
                              </td>
                              <td className="text-right">
                                <button
                                  type="button"
                                  onClick={() => handleCancelOrder(ord.orderId, ord.symbol)}
                                  disabled={cancellingOrderId === ord.orderId}
                                  className="rounded border border-neon-red/50 bg-neon-red/10 px-2.5 py-1 font-mono text-[11px] font-bold text-neon-red hover:bg-neon-red/20 disabled:opacity-40 transition-colors"
                                >
                                  {cancellingOrderId === ord.orderId ? "İptal ediliyor..." : "İPTAL ET"}
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>
          )}

          {/* TAB 3: GÜNÜN İŞLEMLERİ & TRADE DEFTERİ */}
          {activeTab === "trades" && (
            <section className="mt-4 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-bunker-700/60 bg-bunker-900/40 p-3">
                <div className="flex items-center gap-3">
                  <label className="flex items-center gap-2 font-mono text-xs text-bunker-muted">
                    <span>Tarih:</span>
                    <input
                      type="date"
                      value={tradeDay}
                      onChange={(e) => {
                        // Eski günün satırları/K-Z yeni tarih etiketiyle görünmesin.
                        setTradeDay(e.target.value);
                        setTrades([]);
                        setSymbolSummary([]);
                        setDaily(null);
                        setTrMeta(null);
                      }}
                      className="input font-mono text-xs !py-1"
                    />
                  </label>
                  <button
                    type="button"
                    onClick={loadTrades}
                    disabled={trLoading}
                    className="ui-button ui-button-secondary !py-1 !text-xs"
                  >
                    {trLoading ? "Yükleniyor..." : "⟳ Listele"}
                  </button>
                </div>
                {trMeta && (
                  <span className="font-mono text-[11px] text-bunker-muted">
                    {trMeta.count} işlem dolduruldu · {trMeta.symbols_scanned} çift tarandı
                  </span>
                )}
              </div>

              {symbolSummary.length === 0 && !trLoading ? (
                <div className="card p-8 text-center font-mono text-sm text-bunker-muted" role="status">
                  {loadErrors.trades ? "İşlem geçmişi alınamadı — yukarıdaki hata mesajına bakın." : "Seçilen tarihte gerçekleşen işlem kaydı bulunamadı."}
                </div>
              ) : (
                <div className="card !p-0 overflow-hidden">
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr>
                          {([
                            ["symbol", "Sembol", false],
                            ["buy_qty", "Alış Miktar", true],
                            ["buy_avg", "Ort. Alış", true],
                            ["sell_qty", "Satış Miktar", true],
                            ["sell_avg", "Ort. Satış", true],
                            ["commission", "Komisyon", true],
                            ["pnl", "Net K/Z", true],
                            ["fills", "Fill Adedi", true],
                          ] as [TradesSortKey, string, boolean][]).map(([key, label, right]) => {
                            const active = tradesSort.key === key;
                            return (
                              <th
                                key={key}
                                onClick={() => toggleTradesSort(key)}
                                className={`${right ? "text-right" : ""} cursor-pointer select-none hover:text-neon-green transition-colors ${active ? "text-neon-green" : ""}`}
                                title={`${label} sütununa göre sırala (tekrar tıkla: ters çevir)`}
                              >
                                {label}
                                <span className="ml-1 text-[9px] opacity-80">
                                  {active ? (tradesSort.dir === "asc" ? "▲" : "▼") : "⇅"}
                                </span>
                              </th>
                            );
                          })}
                          <th className="text-right" title="Net K/Z'nin satılan kısmın maliyetine oranı (komisyon dahil)">Net K/Z %</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {sortedSymbolSummary.map((s) => {
                          const buyAvg = s.buy_qty > 0 ? s.buy_cost_try / s.buy_qty : 0;
                          const sellAvg = s.sell_qty > 0 ? s.sell_revenue_try / s.sell_qty : 0;
                          const pnlCls = s.realized_pnl_try > 0 ? "ui-tone-positive text-neon-green" : s.realized_pnl_try < 0 ? "ui-tone-negative text-neon-red" : "text-bunker-muted";
                          const isExpanded = expandedSymbol === s.symbol;
                          const detailRows = trades.filter((t) => t.symbol === s.symbol);

                          return (
                            <>
                              <tr key={s.symbol} className="hover:bg-bunker-900/60">
                                <td><span className="font-mono font-bold text-white">{s.symbol}</span></td>
                                <td className="font-mono text-xs text-right">{fmtPrice(s.buy_qty, s.buy_qty < 1 ? 6 : 3)}</td>
                                <td className="font-mono text-xs text-right">{buyAvg ? `₺${fmtPrice(buyAvg, buyAvg < 1 ? 6 : 2)}` : "—"}</td>
                                <td className="font-mono text-xs text-right">{fmtPrice(s.sell_qty, s.sell_qty < 1 ? 6 : 3)}</td>
                                <td className="font-mono text-xs text-right">{sellAvg ? `₺${fmtPrice(sellAvg, sellAvg < 1 ? 6 : 2)}` : "—"}</td>
                                <td className="font-mono text-xs text-right text-bunker-muted">₺{fmtPrice(s.commission_try)}</td>
                                <td className={`font-mono text-xs font-bold text-right ${pnlCls}`}>
                                  {s.realized_pnl_try !== 0 ? (
                                    <span className={s.realized_pnl_try > 0 ? "text-neon-green" : "text-neon-red"}>
                                      {s.realized_pnl_try > 0 ? "+" : "−"}₺{fmtPrice(Math.abs(s.realized_pnl_try))}
                                    </span>
                                  ) : (
                                    <span className="text-bunker-muted">—</span>
                                  )}
                                </td>
                                <td className="font-mono text-xs text-right text-bunker-muted">{s.fills}</td>
                                <td className={`font-mono text-xs font-bold text-right ${pnlCls}`}>
                                  {(() => {
                                    // Backend gerçek TRY maliyetinden hesaplar; alan yoksa (eski backend) yerel yaklaşık hesap.
                                    const pct = s.realized_pnl_pct !== undefined ? s.realized_pnl_pct : pnlPctOfCost(s.realized_pnl_try, s.sell_revenue_try);
                                    return pct == null ? <span className="text-bunker-muted">—</span> : fmtSignedPct(pct);
                                  })()}
                                </td>
                                <td className="text-right">
                                  <button
                                    type="button"
                                    onClick={() => setExpandedSymbol(isExpanded ? null : s.symbol)}
                                    className="rounded border border-bunker-600 px-2 py-0.5 font-mono text-[10px] text-bunker-muted hover:text-white"
                                  >
                                    {isExpanded ? "▲ Kapat" : "▼ Detay"}
                                  </button>
                                </td>
                              </tr>
                              {isExpanded &&
                                detailRows.map((t) => (
                                  <tr key={`${s.symbol}-d-${t.id}`} className="bg-bunker-900/80 border-b border-bunker-800">
                                    <td className="font-mono text-[11px] text-bunker-muted pl-6">{fmtTime(t.time)}</td>
                                    <td className={`font-mono text-[11px] text-right font-bold ${t.isBuyer ? "text-neon-green" : "text-neon-red"}`}>
                                      {t.isBuyer ? "AL" : "SAT"} × {fmtPrice(t.qty, Number(t.qty) < 1 ? 6 : 3)}
                                    </td>
                                    <td className="font-mono text-[11px] text-right text-bunker-muted">
                                      {t.isBuyer ? "—" : t.basis_price ? `maliyet ₺${fmtPrice(t.basis_price, 2)}` : "önceki gün"}
                                    </td>
                                    <td className="font-mono text-[11px] text-right text-bunker-muted">{t.isBuyer ? "alış" : "satış"}</td>
                                    <td className="font-mono text-[11px] text-right text-white">₺{fmtPrice(t.price, Number(t.price) < 1 ? 6 : 2)}</td>
                                    <td className="font-mono text-[11px] text-right text-bunker-muted">₺{fmtPrice(t.commission, 4)}</td>
                                    <td className={`font-mono text-[11px] font-bold text-right ${t.realized_pnl_try != null && t.realized_pnl_try !== 0 ? (t.realized_pnl_try > 0 ? "ui-tone-positive text-neon-green" : "ui-tone-negative text-neon-red") : "text-bunker-muted"}`}>
                                      {t.realized_pnl_try != null && t.realized_pnl_try !== 0 ? (
                                        <span className={t.realized_pnl_try > 0 ? "text-neon-green" : "text-neon-red"}>
                                          {t.realized_pnl_try > 0 ? "+" : "−"}₺{fmtPrice(Math.abs(t.realized_pnl_try))}
                                        </span>
                                      ) : (
                                        <span className="text-bunker-muted">—</span>
                                      )}
                                    </td>
                                    <td className="font-mono text-[11px] text-right text-bunker-muted">₺{fmtPrice(t.quoteQty, 2)}</td>
                                    <td className={`font-mono text-[11px] font-bold text-right ${t.realized_pnl_try != null && t.realized_pnl_try !== 0 ? (t.realized_pnl_try > 0 ? "text-neon-green" : "text-neon-red") : "text-bunker-muted"}`}>
                                      {t.isBuyer || t.realized_pnl_try == null || t.realized_pnl_try === 0
                                        ? "—"
                                        : fmtSignedPct(t.realized_pnl_pct !== undefined ? t.realized_pnl_pct : pnlPctOfCost(t.realized_pnl_try, Number(t.quoteQty)))}
                                    </td>
                                    <td />
                                  </tr>
                                ))}
                            </>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </section>
          )}

          {/* ========================================================= */}
          {/* MODAL: PROFESYONEL SL / TP & OCO YÖNETİMİ                 */}
          {/* ========================================================= */}
          {sltpModalOpen && sltpTarget && (
            <div className="fixed inset-0 z-[220] grid place-items-center bg-black/85 p-4 overflow-y-auto" role="dialog" aria-modal="true" aria-label={sltpA11y.label}>
              <section ref={sltpA11y.ref} tabIndex={-1} onKeyDown={sltpA11y.onKeyDown} className="w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-xl border border-bunker-700 bg-bunker-950 p-6 shadow-2xl backdrop-blur-xl outline-none">
                {/* Modal Başlık */}
                <div className="flex items-center justify-between border-b border-bunker-800 pb-3">
                  <div>
                    <span className="eyebrow text-cyan-400">POZİSYON KORUMA & HEDEF</span>
                    <h2 className="font-mono text-xl font-bold text-white">
                      SL / TP Ayarla: <span className="text-neon-green">{sltpTarget.asset}</span>
                    </h2>
                  </div>
                  <button
                    type="button"
                    onClick={() => setSltpModalOpen(false)}
                    disabled={sltpBusy}
                    aria-label="SL / TP modalını kapat"
                    className="rounded p-1 text-bunker-muted hover:bg-bunker-800 hover:text-white disabled:opacity-40"
                  >
                    ✕
                  </button>
                </div>

                {/* Varlık Bilgi Şeridi */}
                <div className="mt-4 grid grid-cols-3 gap-2 rounded-lg border border-bunker-800 bg-bunker-900/60 p-3">
                  <div>
                    <p className="eyebrow">GÜNCEL FİYAT</p>
                    <p className="font-mono text-sm font-bold text-white">
                      ₺{fmtPrice(currentTargetPrice, currentTargetPrice < 1 ? 6 : 2)}
                    </p>
                  </div>
                  <div>
                    <p className="eyebrow">ALIŞ MALİYETİ</p>
                    <p className="font-mono text-sm font-bold text-bunker-muted">
                      {sltpTarget.avg_cost_try ? `₺${fmtPrice(sltpTarget.avg_cost_try, sltpTarget.avg_cost_try < 1 ? 6 : 2)}` : "—"}
                    </p>
                  </div>
                  <div>
                    <p className="eyebrow">BAKİYE (TOPLAM / BOŞTA)</p>
                    <p className="font-mono text-sm font-bold text-white">
                      {fmtPrice(sltpTarget.total, 4)}
                      <span className="text-[10px] text-bunker-muted ml-1">({fmtPrice(sltpTarget.free, 4)} boşta)</span>
                    </p>
                  </div>
                </div>

                {/* Mod Seçici (OCO vs Sadece SL vs Sadece TP) */}
                <div className="mt-4">
                  <span className="eyebrow">EMİR TİPİ</span>
                  <div className="mt-1 grid grid-cols-3 gap-1.5 rounded-lg border border-bunker-700 bg-bunker-900 p-1">
                    <button
                      type="button"
                      onClick={() => setSltpMode("OCO")}
                      className={`rounded py-1.5 font-mono text-xs font-bold transition-all ${
                        sltpMode === "OCO"
                          ? "bg-cyan-500 text-black shadow"
                          : "text-bunker-muted hover:text-white"
                      }`}
                    >
                      🛡️ OCO (SL + TP)
                    </button>
                    <button
                      type="button"
                      onClick={() => setSltpMode("SL_ONLY")}
                      className={`rounded py-1.5 font-mono text-xs font-bold transition-all ${
                        sltpMode === "SL_ONLY"
                          ? "bg-neon-red text-white shadow"
                          : "text-bunker-muted hover:text-white"
                      }`}
                    >
                      🛑 Sadece Stop Loss
                    </button>
                    <button
                      type="button"
                      onClick={() => setSltpMode("TP_ONLY")}
                      className={`rounded py-1.5 font-mono text-xs font-bold transition-all ${
                        sltpMode === "TP_ONLY"
                          ? "bg-neon-green text-black shadow"
                          : "text-bunker-muted hover:text-white"
                      }`}
                    >
                      🎯 Sadece Kâr Al
                    </button>
                  </div>
                </div>

                {/* Miktar Seçimi */}
                <div className="mt-4">
                  <div className="flex items-center justify-between">
                    <span className="eyebrow">SATILACAK MİKTAR ({sltpTarget.asset})</span>
                    <span className="font-mono text-[11px] text-bunker-muted">
                      Değer: ~₺{fmtPrice(sltpQtyNum * currentTargetPrice)}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center gap-2">
                    <input
                      type="text"
                      value={sltpQty}
                      onChange={(e) => setSltpQty(e.target.value)}
                      placeholder="Miktar girin"
                      className="input flex-1 font-mono text-xs"
                    />
                    <div className="flex items-center gap-1">
                      {[25, 50, 75, 100].map((pct) => (
                        <button
                          key={pct}
                          type="button"
                          onClick={() => applyQtyPct(pct)}
                          className="rounded border border-bunker-700 bg-bunker-800 px-2 py-1 font-mono text-[10px] text-bunker-muted hover:bg-bunker-700 hover:text-white"
                        >
                          %{pct}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>

                {/* TAKE PROFIT (KÂR AL) BÖLÜMÜ */}
                {(sltpMode === "OCO" || sltpMode === "TP_ONLY") && (
                  <div className="mt-4 rounded-lg border border-neon-green/30 bg-neon-green/5 p-3.5 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="eyebrow text-neon-green">🎯 TAKE PROFIT (KÂR AL HEDEF FİYATI)</span>
                      {calculatedTpProfit && (
                        <span className="font-mono text-[11px] font-bold text-neon-green">
                          {calculatedTpProfit.pct >= 0 ? "+" : "−"}{fmtPrice(Math.abs(calculatedTpProfit.pct), 1)}% ({calculatedTpProfit.totalDiff >= 0 ? "+" : "−"}₺{fmtPrice(Math.abs(calculatedTpProfit.totalDiff))} net)
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        value={sltpTpPrice}
                        onChange={(e) => setSltpTpPrice(e.target.value)}
                        placeholder="Örn: 1250.50"
                        className="input flex-1 font-mono text-xs"
                      />
                      <div className="flex items-center gap-1">
                        {[3, 5, 10, 20, 50].map((pct) => (
                          <button
                            key={pct}
                            type="button"
                            onClick={() => applyTpPct(pct)}
                            className="rounded border border-neon-green/40 bg-neon-green/10 px-1.5 py-1 font-mono text-[10px] text-neon-green hover:bg-neon-green/20"
                          >
                            +{pct}%
                          </button>
                        ))}
                      </div>
                    </div>
                    <p className="text-[10px] text-bunker-muted">
                      Fiyat bu seviyeye ulaştığında emir defterine LIMIT satış emri gönderilerek kâr realize edilir.
                    </p>
                  </div>
                )}

                {/* STOP LOSS (ZARAR KES) BÖLÜMÜ */}
                {(sltpMode === "OCO" || sltpMode === "SL_ONLY") && (
                  <div className="mt-4 rounded-lg border border-neon-red/30 bg-neon-red/5 p-3.5 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="eyebrow text-neon-red">🛑 STOP LOSS (ZARAR KES TETİK FİYATI)</span>
                      {calculatedSlLoss && (
                        <span className="font-mono text-[11px] font-bold text-neon-red">
                          {calculatedSlLoss.pct >= 0 ? "+" : "−"}{fmtPrice(Math.abs(calculatedSlLoss.pct), 1)}% ({calculatedSlLoss.totalDiff >= 0 ? "+" : "−"}₺{fmtPrice(Math.abs(calculatedSlLoss.totalDiff))} net)
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        value={sltpSlPrice}
                        onChange={(e) => {
                          setSltpSlPrice(e.target.value);
                          const val = parseMoneyInput(e.target.value);
                          if (Number.isFinite(val) && val > 0) {
                            setSltpSlLimitPrice(roundPriceStr(val * 0.995, currentTargetPrice || val));
                          }
                        }}
                        placeholder="Örn: 950.00"
                        className="input flex-1 font-mono text-xs"
                      />
                      <div className="flex items-center gap-1 flex-wrap">
                        <button
                          type="button"
                          onClick={applyBreakEven}
                          title="Fiyat kârdaysa; alış maliyeti + komisyon + %0.05 kâr kilidi ile stop belirle"
                          className="rounded border border-amber-500/50 bg-amber-500/15 px-2 py-1 font-mono text-[10px] font-bold text-amber-300 hover:bg-amber-500/30 hover:border-amber-400 transition-all shadow-sm flex items-center gap-1"
                        >
                          <span>🔒 Break-Even</span>
                        </button>
                        {[2, 3, 5, 7, 10].map((pct) => (
                          <button
                            key={pct}
                            type="button"
                            onClick={() => applySlPct(pct)}
                            className="rounded border border-neon-red/40 bg-neon-red/10 px-1.5 py-1 font-mono text-[10px] text-neon-red hover:bg-neon-red/20"
                          >
                            −{pct}%
                          </button>
                        ))}
                      </div>
                    </div>

                    {/* Slippage / Limit Fiyat Ayarı */}
                    <div className="pt-1">
                      <div className="flex items-center justify-between">
                        <span className="font-mono text-[10px] text-bunker-muted">Stop-Limit Satış Fiyatı (Kayma Koruması):</span>
                        <span className="font-mono text-[10px] text-bunker-muted">
                          ₺{sltpSlLimitPrice || "—"}
                        </span>
                      </div>
                      <input
                        type="text"
                        value={sltpSlLimitPrice}
                        onChange={(e) => setSltpSlLimitPrice(e.target.value)}
                        placeholder="Stop tetiklenince açılacak limit fiyat"
                        className="input mt-1 w-full font-mono text-[11px]"
                      />
                    </div>
                  </div>
                )}

                {/* Risk / Reward Göstergesi */}
                {sltpMode === "OCO" && calculatedRrRatio && (
                  <div className="mt-3 flex items-center justify-between rounded-lg border border-cyan-500/30 bg-cyan-500/5 px-3 py-2">
                    <span className="font-mono text-xs text-cyan-300">Risk / Ödül Oranı (R:R Ratio):</span>
                    <span className="font-mono text-sm font-bold text-white">1 : {calculatedRrRatio}</span>
                  </div>
                )}

                {/* Önceki Emirleri Güncelleme / İptal Uyarısı */}
                <div className="mt-4 rounded-lg border border-yellow-400/30 bg-yellow-400/5 p-3">
                  <label className="flex cursor-pointer items-start gap-2 text-xs font-mono text-yellow-300/90">
                    <input
                      type="checkbox"
                      checked={sltpCancelExisting}
                      onChange={(e) => setSltpCancelExisting(e.target.checked)}
                      className="mt-0.5 h-3.5 w-3.5 accent-[color:var(--yellow-300,#facc15)]"
                    />
                    <span>
                      Bu varlığa ait mevcut bekleyen açık satış emirlerini otomatik iptal et ve yeni SL/TP ile değiştir (Cancel-and-Replace).
                    </span>
                  </label>
                </div>

                {sltpMsg && (
                  <p className={`mt-3 font-mono text-xs ${sltpMsg.ok ? "text-neon-green" : "text-neon-red"}`}>
                    {sltpMsg.text}
                  </p>
                )}

                {/* Butonlar */}
                <div className="mt-6 flex items-center justify-end gap-2 border-t border-bunker-800 pt-3">
                  <button
                    type="button"
                    onClick={() => setSltpModalOpen(false)}
                    disabled={sltpBusy}
                    className="ui-button ui-button-secondary disabled:opacity-40"
                  >
                    İptal
                  </button>
                  <button
                    type="button"
                    onClick={confirmSltp}
                    disabled={sltpBusy || !sellEnabled}
                    className="ui-button ui-button-primary !bg-cyan-500 hover:!bg-cyan-400 !text-black font-bold disabled:opacity-40"
                  >
                    {sltpBusy ? "GÖNDERİLİYOR..." : `ONAYLA — ${sltpMode} EMRİ GÖNDER`}
                  </button>
                </div>
              </section>
            </div>
          )}

          {/* MODAL: SATIŞ ONAY MODALI (MARKET SELL) */}
          {sellFor && sellEnabled && (
            <div className="fixed inset-0 z-[200] grid place-items-center bg-black/80 p-4 overflow-y-auto" role="dialog" aria-modal="true" aria-label={sellA11y.label}>
              <section ref={sellA11y.ref} tabIndex={-1} onKeyDown={sellA11y.onKeyDown} className="w-full max-w-md max-h-[90vh] overflow-y-auto rounded-xl border border-bunker-700 bg-bunker-950 p-5 shadow-2xl outline-none">
                <div className="flex items-center justify-between mb-4">
                  <h2 className="font-mono text-lg font-bold text-white">
                    Piyasa Satışı: <span className="text-neon-red">{sellFor.asset}</span>
                  </h2>
                  <button
                    type="button"
                    disabled={sellBusy}
                    onClick={() => {
                      setSellFor(null);
                      setSellMsg(null);
                      setSellDone(null);
                    }}
                    aria-label="Piyasa satışı onay penceresini kapat"
                    className="text-bunker-muted hover:text-white disabled:opacity-40"
                  >
                    ✕
                  </button>
                </div>

                {sellDone ? (
                  <div className="space-y-3">
                    <div className={`rounded-lg border px-4 py-3 ${sellDone.partial ? "border-yellow-400/50 bg-yellow-400/10" : "border-neon-green/40 bg-neon-green/10"}`}>
                      <p className={`eyebrow ${sellDone.partial ? "text-yellow-300" : "text-neon-green"}`}>{sellDone.partial ? "KISMİ DOLUM — SATIŞ TAMAMLANMADI" : "SATIŞ TAMAMLANDI"}</p>
                      <p className="mt-1 font-mono text-sm text-white">
                        {sellDone.asset}: ₺{sellDone.price} birim fiyattan satıldı · {sellDone.qty} {sellDone.asset} (Toplam ₺{sellDone.total})
                      </p>
                      {sellDone.partial && (
                        <p className="mt-1 font-mono text-[11px] text-yellow-300">
                          {sellDone.remaining ? `Kalan: ${sellDone.remaining} ${sellDone.asset}. ` : ""}Bakiyenizi ve Bekleyen Emirler sekmesini kontrol edin.
                        </p>
                      )}
                      <p className="mt-0.5 font-mono text-[11px] text-bunker-muted">Emir no: {sellDone.order}</p>
                    </div>
                    <div className="flex justify-end">
                      <button
                        type="button"
                        onClick={() => {
                          setSellFor(null);
                          setSellDone(null);
                          setSellMsg(null);
                        }}
                        className="ui-button ui-button-primary"
                      >
                        Tamam
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="space-y-3">
                    <div className="space-y-1 font-mono text-xs text-bunker-muted">
                      <p>Anlık piyasa fiyatı: <span className="text-white">{sellLivePrice != null ? `₺${fmtPrice(sellLivePrice, sellLivePrice < 1 ? 6 : 2)}` : "—"}</span></p>
                      <p>Boşta bakiye: <span className="text-white">{fmtPrice(sellFor.free, 6)} {sellFor.asset}</span></p>
                      <p>Tahmini tutar: <span className="text-white font-bold">{sellLivePrice != null ? `₺${fmtPrice(sellQtyNum * sellLivePrice)}` : "—"}</span></p>
                    </div>

                    <label>
                      <span className="eyebrow">SATILACAK MİKTAR ({sellFor.asset})</span>
                      <input
                        value={sellQty}
                        onChange={(e) => setSellQty(e.target.value)}
                        inputMode="decimal"
                        className="input mt-1 w-full font-mono text-sm"
                      />
                      <input
                        type="range"
                        min={0}
                        max={sellFor.free}
                        step={Math.max(0.000001, Number((sellFor.free / 100).toFixed(6)))}
                        value={sellQtyNum}
                        onChange={(e) => setSellQty(e.target.value)}
                        className="mt-2 w-full accent-[color:var(--neon-red,#ef4444)]"
                      />
                      <div className="flex justify-between font-mono text-[9px] text-bunker-muted">
                        <span>0</span>
                        <span>{fmtPrice(sellFor.free, 6)} {sellFor.asset}</span>
                      </div>
                      {/* Hızlı % çipleri (mobil-first: tek dokunuşla miktar doldur) */}
                      <div className="mt-2 grid grid-cols-4 gap-1.5">
                        {[25, 50, 75, 100].map((pct) => (
                          <button
                            key={pct}
                            type="button"
                            // 2026-10-16 (basit arayüz): toFixed(6) YUKARI yuvarlıyordu (0.1234567 → 0.123457 > bakiye);
                            // %100 = bakiyenin tamamı (sunucu step'e keser), diğerleri aşağı kesilir.
                            onClick={() => setSellQty(pct === 100 ? exactQtyInput(sellFor.free) : qtyToInput((sellFor.free * pct) / 100))}
                            className={`rounded-lg border px-2 py-1.5 font-mono text-[11px] font-bold transition-colors ${
                              pct === 100
                                ? "border-neon-red/50 bg-neon-red/10 text-neon-red hover:bg-neon-red/25"
                                : "border-bunker-700 bg-bunker-900/60 text-bunker-muted hover:border-neon-red/40 hover:text-neon-red"
                            }`}
                          >
                            %{pct}
                          </button>
                        ))}
                      </div>
                    </label>

                    {sellMsg && (
                      <p className={`mt-2 text-xs ${sellMsg.ok ? "text-neon-green" : "text-neon-red"}`}>
                        {sellMsg.text}
                      </p>
                    )}

                    <p className="font-mono text-[10px] text-yellow-300/80">
                      Dikkat: Gerçek piyasa emri gönderilir ve iptal edilemez.
                    </p>

                    <div className="flex justify-end gap-2 pt-2">
                      <button
                        type="button"
                        disabled={sellBusy}
                        onClick={() => {
                          setSellFor(null);
                          setSellMsg(null);
                        }}
                        className="ui-button ui-button-secondary disabled:opacity-40"
                      >
                        İptal
                      </button>
                      <button
                        type="button"
                        onClick={confirmSell}
                        disabled={sellBusy || !sellQty.trim() || sellQtyNum <= 0}
                        className="rounded border border-neon-red/60 bg-neon-red/20 px-4 py-2 font-mono text-xs font-bold text-neon-red hover:bg-neon-red/30 disabled:opacity-40"
                      >
                        {sellBusy ? "Gönderiliyor..." : "ONAYLA — SAT"}
                      </button>
                    </div>
                  </div>
                )}
              </section>
            </div>
          )}

          {/* MODAL: ALIM YAP (BUY) */}
          {buyOpen && (
            <div className="fixed inset-0 z-[210] grid place-items-center bg-black/80 p-4 overflow-y-auto" role="dialog" aria-modal="true" aria-label={buyA11y.label}>
              <section ref={buyA11y.ref} tabIndex={-1} onKeyDown={buyA11y.onKeyDown} className="w-full max-w-md max-h-[90vh] overflow-y-auto rounded-xl border border-bunker-700 bg-bunker-950 p-5 shadow-2xl outline-none">
                <div className="flex items-center justify-between mb-4">
                  <h2 className="font-mono text-lg font-bold text-white">Piyasa Alımı Yap</h2>
                  <button type="button" disabled={buyBusy} onClick={() => setBuyOpen(false)} aria-label="Piyasa alımı penceresini kapat" className="text-bunker-muted hover:text-white disabled:opacity-40">✕</button>
                </div>

                {buyDone ? (
                  <div className="space-y-3">
                    <div className="rounded-lg border border-neon-green/40 bg-neon-green/10 px-4 py-3">
                      <p className="eyebrow text-neon-green">ALIM TAMAMLANDI</p>
                      <p className="mt-1 font-mono text-sm text-white">
                        {buyDone.asset}: ₺{buyDone.price} fiyattan alındı · {buyDone.qty} {buyDone.asset}
                      </p>
                      <p className="mt-0.5 font-mono text-[11px] text-bunker-muted">Emir no: {buyDone.order}</p>
                    </div>
                    <div className="flex justify-end">
                      <button type="button" onClick={() => { setBuyOpen(false); setBuyDone(null); }} className="ui-button ui-button-primary">Tamam</button>
                    </div>
                  </div>
                ) : (
                  <div className="space-y-3">
                    <div className="relative block">
                      <span className="eyebrow">SEMBOL ARAMA</span>
                      <input
                        value={buyInput}
                        onChange={(e) => {
                          setBuyInput(e.target.value);
                          setBuyAsset("");
                        }}
                        placeholder="Örn: BTC, ETH, SOL..."
                        className="input mt-1 w-full font-mono text-xs"
                      />
                      {buyMatches.length > 0 && !buyAsset && (
                        <div className="absolute z-10 mt-1 w-full max-h-48 overflow-y-auto rounded-lg border border-bunker-600 bg-bunker-900 shadow-2xl">
                          {buyMatches.map((asset) => (
                            <button
                              key={asset}
                              type="button"
                              onMouseDown={(e) => e.preventDefault()}
                              onClick={() => selectBuyAsset(asset)}
                              className="flex w-full items-center justify-between px-3 py-2 text-left hover:bg-bunker-800"
                            >
                              <span className="font-mono text-xs font-bold text-white">{asset}TRY</span>
                              <span className="font-mono text-[10px] text-bunker-muted">
                                {liveTicks[asset]?.price ? `₺${fmtPrice(Number(liveTicks[asset]?.price))}` : ""}
                              </span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                      <div className="rounded-lg border border-bunker-700 bg-bunker-900/60 p-2.5">
                        <p className="eyebrow">ANLIK FİYAT</p>
                        <p className="font-mono text-sm font-bold text-white">
                          {buyPrice ? `₺${fmtPrice(buyPrice, buyPrice < 1 ? 6 : 2)}` : "—"}
                        </p>
                      </div>
                      <div className="rounded-lg border border-bunker-700 bg-bunker-900/60 p-2.5">
                        <p className="eyebrow">TRY BAKİYESİ</p>
                        <p className="font-mono text-sm font-bold text-cyan-300">₺{fmtPrice(freeOf("TRY"))}</p>
                      </div>
                    </div>

                    <div>
                      <div className="flex items-center justify-between">
                        <span className="eyebrow">ALIM TUTARI (TRY)</span>
                        <span className="font-mono text-[10px] text-bunker-muted">
                          ~{buyPrice ? fmtPrice(buyAmountNum / buyPrice, 6) : "—"} {buyAsset || "birim"}
                        </span>
                      </div>
                      <input
                        type="number"
                        min="10"
                        step="10"
                        value={buyAmount}
                        onChange={(e) => setBuyAmount(e.target.value)}
                        className="input mt-1 w-full font-mono text-xs"
                      />
                      {/* Hızlı tutar çipleri (mobil-first: tek dokunuşla tutar doldur) */}
                      <div className="mt-2 grid grid-cols-4 gap-1.5">
                        {[250, 500, 1000, 2000].map((amt) => (
                          <button
                            key={amt}
                            type="button"
                            onClick={() => setBuyAmount(String(Math.min(amt, Math.floor(freeOf("TRY")))))}
                            disabled={freeOf("TRY") < 10}
                            className="rounded-lg border border-bunker-700 bg-bunker-900/60 px-2 py-1.5 font-mono text-[11px] font-bold text-bunker-muted hover:border-cyan-400/40 hover:text-cyan-300 disabled:opacity-30 transition-colors"
                          >
                            ₺{amt}
                          </button>
                        ))}
                      </div>
                      <div className="mt-1.5 grid grid-cols-3 gap-1.5">
                        {[25, 50, 100].map((pct) => (
                          <button
                            key={pct}
                            type="button"
                            onClick={() => setBuyAmount(String(Math.max(10, Math.floor((freeOf("TRY") * pct) / 100))))}
                            disabled={freeOf("TRY") < 10}
                            className={`rounded-lg border px-2 py-1.5 font-mono text-[11px] font-bold transition-colors ${
                              pct === 100
                                ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-300 hover:bg-cyan-400/25"
                                : "border-bunker-700 bg-bunker-900/60 text-bunker-muted hover:border-cyan-400/40 hover:text-cyan-300"
                            } disabled:opacity-30`}
                          >
                            %{pct}
                          </button>
                        ))}
                      </div>
                      <input
                        type="range"
                        min="10"
                        max={Math.max(10, Math.floor(freeOf("TRY")))}
                        step="10"
                        value={Math.min(buyAmountNum || 10, Math.max(10, Math.floor(freeOf("TRY"))))}
                        onChange={(e) => setBuyAmount(e.target.value)}
                        className="mt-2 w-full accent-[color:var(--neon-green,#22c55e)]"
                      />
                    </div>

                    {buyMsg && (
                      <p className={`text-xs ${buyMsg.ok ? "text-neon-green" : "text-neon-red"}`}>
                        {buyMsg.text}
                      </p>
                    )}

                    {(role || "").toLowerCase() === "admin" && (
                      <label className="flex cursor-pointer select-none items-center gap-2 rounded-lg border border-bunker-700 bg-bunker-900/60 px-3 py-2">
                        <input
                          type="checkbox"
                          checked={buyNotify}
                          onChange={(e) => setBuyNotify(e.target.checked)}
                          className="h-4 w-4 accent-[color:var(--neon-green,#22c55e)]"
                        />
                        <span className="font-mono text-xs text-bunker-muted">
                          Bildirim gönder
                          <span className="mt-0.5 block text-[10px] text-bunker-muted/70">
                            Bildirim Ayarları&apos;nda seçili kullanıcılara sembol + fiyat bildirilir (tutar gönderilmez)
                          </span>
                        </span>
                      </label>
                    )}

                    <div className="flex justify-end gap-2 pt-2">
                      <button type="button" disabled={buyBusy} onClick={() => setBuyOpen(false)} className="ui-button ui-button-secondary disabled:opacity-40">İptal</button>
                      <button
                        type="button"
                        onClick={confirmBuy}
                        disabled={buyBusy || !(buyAsset || buyInput.trim())}
                        className="ui-button ui-button-primary disabled:opacity-40"
                      >
                        {buyBusy ? "Gönderiliyor..." : `AL — ₺${fmtPrice(buyAmountNum)}`}
                      </button>
                    </div>
                  </div>
                )}
              </section>
            </div>
          )}

          {/* MODAL: AYARLAR (SETTINGS) */}
          {settingsOpen && (
            <div className="fixed inset-0 z-[200] grid place-items-center bg-black/80 p-4 overflow-y-auto" role="dialog" aria-modal="true" aria-label={settingsA11y.label}>
              <section ref={settingsA11y.ref} tabIndex={-1} onKeyDown={settingsA11y.onKeyDown} className="w-full max-w-md max-h-[90vh] overflow-y-auto rounded-xl border border-bunker-700 bg-bunker-950 p-5 shadow-2xl outline-none">
                <div className="flex items-center justify-between mb-4">
                  <h2 className="font-mono text-lg font-bold text-white">Binance TR API Ayarları</h2>
                  <button type="button" onClick={() => setSettingsOpen(false)} aria-label="Binance TR API ayarları penceresini kapat" className="text-bunker-muted hover:text-white">✕</button>
                </div>

                <div className="space-y-3">
                  <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-yellow-400/30 bg-yellow-400/5 px-3 py-2.5">
                    <input
                      type="checkbox"
                      checked={sellToggle}
                      onChange={(e) => setSellToggle(e.target.checked)}
                      disabled={saving}
                      className="mt-0.5 h-3.5 w-3.5 accent-[color:var(--yellow-300,#facc15)]"
                    />
                    <span>
                      <span className="eyebrow block text-yellow-300">GERÇEK İŞLEM & EMİR ANAHTARI</span>
                      <span className="mt-0.5 block text-[11px] leading-snug text-bunker-muted">
                        Etkinleştirildiğinde piyasa satışı ve Stop-Loss / Take-Profit (OCO) emirleri doğrudan
                        <span className="text-white font-bold"> sizin</span> Binance TR hesabınıza iletilir. Bu anahtar yalnız kendi hesabınızı etkiler.
                      </span>
                    </span>
                  </label>

                  <label>
                    <span className="eyebrow">API KEY</span>
                    <input
                      value={apiKey}
                      onChange={(e) => setApiKey(e.target.value)}
                      placeholder="Binance TR API Key"
                      className="input mt-1 w-full font-mono text-xs"
                    />
                  </label>

                  <label>
                    <span className="eyebrow">API SECRET</span>
                    <input
                      type="password"
                      value={apiSecret}
                      onChange={(e) => setApiSecret(e.target.value)}
                      placeholder="Binance TR API Secret"
                      className="input mt-1 w-full font-mono text-xs"
                    />
                  </label>

                  {keyError && <p className="text-xs text-neon-red">{keyError}</p>}

                  <div className="flex justify-end gap-2 pt-2">
                    <button type="button" onClick={() => setSettingsOpen(false)} className="ui-button ui-button-secondary">İptal</button>
                    {configured && (
                      <button
                        type="button"
                        onClick={saveSellSetting}
                        disabled={saving}
                        className="ui-button ui-button-secondary disabled:opacity-40"
                        title="Gerçek emir anahtarını aç/kapat (API anahtarlarına dokunmaz)"
                      >
                        {saving ? "..." : "İŞLEM DURUMUNU KAYDET"}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => saveKeys(sellToggle)}
                      disabled={saving || !apiKey.trim() || !apiSecret.trim()}
                      className="ui-button ui-button-primary"
                    >
                      {saving ? "Kaydediliyor..." : configured ? "API ANAHTARLARINI GÜNCELLE" : "BAĞLA VE BAŞLA"}
                    </button>
                  </div>
                </div>
              </section>
            </div>
          )}
          {/* MODAL: İNTERAKTİF POZİSYON GRAFİĞİ (TRADINGVIEW TARZI) */}
          {chartFor && chartHolding && (
            <BinancePositionChartModal
              holding={chartHolding}
              livePrice={liveTicks[chartFor.asset]?.price ?? null}
              onClose={() => setChartFor(null)}
              onOrderUpdated={refreshAfterOrder}
              sellEnabled={sellEnabled}
              showToast={showToast}
            />
          )}
        </>
      )}
    </div>
  );
}

/** Basit arayüzde sade kullanıcı sayfası, Gelişmiş (yönetici) arayüzde mevcut terminal. */
export default function BinanceTrPage() {
  const userView = useIsUserView();
  return userView ? <UserBinance /> : <AdvancedBinanceTrPage />;
}
