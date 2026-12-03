"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Button } from "./ui";
import { apiFetch } from "../lib/api";
import { toMs } from "../lib/format";
import { useLiveMessages } from "../lib/liveSocket";
import { useVisibleInterval } from "../lib/useVisibleInterval";
import SymbolLink from "./SymbolLink";
import AdminViewSwitch from "./AdminViewSwitch";
import { useAuth } from "../lib/auth";
import { canViewMacdMonitor } from "../lib/macdAccess";
import { ML_PROB_CLASS, ML_PROB_TITLE, formatMlProbability } from "../lib/mlProbability";
import { openAssistant } from "../lib/assistantEvents";
import { isInAppAlertsEnabled, setInAppAlertsEnabled, subscribeInAppAlertsEnabled } from "../lib/alertSync";

const MENU_ITEMS = [
    { href: "/profile", label: "Profil", icon: "👤", desc: "Hesap ve şifre" },
    { href: "/portfolio", label: "Sanal Portföy", icon: "💼", desc: "Canlı sanal portföy ve otonom işlemler" },
    { href: "/monitoring", label: "Radar", icon: "📡", desc: "Otonom izleme ve hız avcısı" },
    { href: "/futures-ignition", label: "Vadeli Ateşleme", icon: "🔥", desc: "5dk vadeli alıcı gücü ve global alım sıçrama radarı" },
    { href: "/monitor", label: "Monitor", icon: "◉", desc: "Büyük Hareket erken izleme ve paper sinyalleri", adminOnly: true },
    { href: "/charts", label: "Grafik", icon: "📈", desc: "Mum grafikleri" },
    { href: "/technical-charts", label: "Teknik Grafik", icon: "🖥️", desc: "4'lü çoklu TradingView ekranı", adminOnly: true },
    { href: "/binance-tr", label: "Binance TR", icon: "🏛️", desc: "Kendi Binance TR hesabında canlı işlem" },
    { href: "/chat", label: "Chat", icon: "💬", desc: "Uzman trader LLM asistanı" },
    { href: "/settings", label: "Ayarlar", icon: "⚙️", desc: "Bot konfigürasyonu", adminOnly: true },
    { href: "/admin", label: "Yönetim", icon: "🛠️", desc: "Veritabanı, kayıtlar, MACD monitör", requiresStaff: true },
    { href: "/signal-insights", label: "Sinyal İzleme", icon: "🎯", desc: "Ölçülmüş kanıt, canlı sayaçlar ve işlem sonuçları" },
    { href: "/reports", label: "Raporlar", icon: "📋", desc: "Sinyal ve işlem raporları" },
];
const formatNotificationDate = (value: unknown) => {
    const numeric = Number(value);
    const date = Number.isFinite(numeric) ? new Date(toMs(numeric)) : new Date(String(value || ""));
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("tr-TR");
};

export default function Sidebar() {
    const pathname = usePathname();
    const { username, role, logout } = useAuth();
    const isAdmin = role === "admin";
    const canViewMacd = canViewMacdMonitor(role, username);
    const [open, setOpen] = useState(false);
    const [busyLogout, setBusyLogout] = useState(false);
    const [installEvent, setInstallEvent] = useState<any>(null);
    const [installed, setInstalled] = useState(false);
    const [notifications, setNotifications] = useState<any[]>([]);
    const [unread, setUnread] = useState(0);
    const [notificationsOpen, setNotificationsOpen] = useState(false);
    const [inAppAlertsEnabled, setInAppAlertsEnabledState] = useState(true);
    const [macroRegime, setMacroRegime] = useState<any>(null);
    useEffect(() => {
        setInAppAlertsEnabledState(isInAppAlertsEnabled());
        return subscribeInAppAlertsEnabled(setInAppAlertsEnabledState);
    }, []);
    const onLiveMessage = useCallback((message: any) => {
        if (message.type !== "alert" && message.type !== "large_move_alert") return;
        const item = { ...(message.data || {}), id: message.data?.id || `${Date.now()}`, triggered_at: message.data?.triggered_at || Date.now() / 1000 };
        setNotifications((current) => [item, ...current.filter((entry) => entry.id !== item.id)].slice(0, 30));
        setUnread((count) => count + 1);
    }, []);
    useLiveMessages(onLiveMessage, ["alert", "large_move_alert"]);
    useEffect(() => {
        // Service worker kaydı artık AppShell'de (useServiceWorker): kullanıcı kabuğu da push alsın.
        const handler = (event: Event) => { event.preventDefault(); setInstallEvent(event); };
        window.addEventListener("beforeinstallprompt", handler);
        const installedHandler = () => setInstalled(true);
        window.addEventListener("appinstalled", installedHandler);
        return () => {
            window.removeEventListener("beforeinstallprompt", handler);
            window.removeEventListener("appinstalled", installedHandler);
        };
    }, []);
    useEffect(() => setOpen(false), [pathname]);
    useEffect(() => {
        if (!open) return;
        const handleKeyDown = (e: KeyboardEvent) => {
            if (e.key === "Escape") setOpen(false);
        };
        const prevOverflow = document.body.style.overflow;
        document.body.style.overflow = "hidden";
        window.addEventListener("keydown", handleKeyDown);
        return () => {
            document.body.style.overflow = prevOverflow;
            window.removeEventListener("keydown", handleKeyDown);
        };
    }, [open]);
    useEffect(() => {
        const handleOpen = () => setOpen(true);
        window.addEventListener("open-mobile-menu", handleOpen);
        return () => window.removeEventListener("open-mobile-menu", handleOpen);
    }, []);
    useEffect(() => {
        const load = () => apiFetch("/api/alerts")
            .then((data) => setNotifications((current) => {
                const byId = new Map<string | number, any>();
                for (const item of [...(data.events || []), ...current]) byId.set(item.id, item);
                return [...byId.values()].sort((a, b) => b.triggered_at - a.triggered_at).slice(0, 30);
            }))
            .catch(() => undefined);
        load();
    }, []);
    const loadMacroRegime = useCallback(() => {
        apiFetch("/api/signals/macro-regime").then(setMacroRegime).catch(() => setMacroRegime(null));
    }, []);
    useEffect(() => { loadMacroRegime(); }, [loadMacroRegime]);
    useVisibleInterval(loadMacroRegime, 15_000);
    const isStandalone = typeof window !== "undefined" && (window.matchMedia?.("(display-mode: standalone)").matches || (window.navigator as any)?.standalone === true);
    const isBearRegime = Boolean(macroRegime?.regime_shield_active || macroRegime?.is_btc_above_ema200 === false);
    const install = async () => {
        if (!installEvent) return;
        await installEvent.prompt();
        setInstallEvent(null);
    };

    return (
        <>
            <Button className="mobile-menu-button" onClick={() => setOpen(true)} aria-label="Menüyü aç">☰</Button>
            {open && <button className="mobile-menu-backdrop" onClick={() => setOpen(false)} aria-label="Menüyü kapat" />}
        <aside className={`app-sidebar w-64 max-w-[85vw] md:w-56 shrink-0 border-r border-bunker-800 bg-bunker-900/95 flex flex-col h-screen sticky top-0 ${open ? "is-open" : ""}`}>
            <div className="p-4 sm:p-5 border-b border-bunker-800">
                <div className="flex items-center justify-between">
                    <Link href="/" onClick={() => setOpen(false)} className="flex items-center gap-2">
                        <div className="w-2.5 h-2.5 rounded-full bg-neon-green animate-pulse" />
                        <span className="font-mono text-sm font-bold tracking-tight">
                            SCALPER<span className="text-neon-green">AGENT</span>
                        </span>
                    </Link>
                    <button
                        type="button"
                        onClick={() => setOpen(false)}
                        className="md:hidden flex items-center justify-center w-8 h-8 rounded-lg text-bunker-muted hover:text-white hover:bg-bunker-800 transition-colors"
                        aria-label="Menüyü kapat"
                    >
                        ✕
                    </button>
                </div>
                <p className="eyebrow mt-2">V4 · Paper Trading</p>
                {isBearRegime && (
                    <div
                        title="BTC 1H EMA200 altında: Makro ayı rejim kalkanı aktif."
                        className="mt-2.5 flex items-center justify-between rounded-lg border border-red-500/70 bg-red-950/60 px-2.5 py-1.5 animate-pulse text-xs font-mono shadow-[0_0_12px_rgba(239,68,68,0.25)]"
                    >
                        <div className="flex items-center gap-1.5 min-w-0">
                            <span className="relative flex h-2 w-2 shrink-0">
                                <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-red-400 opacity-75"></span>
                                <span className="relative inline-flex rounded-full h-2 w-2 bg-red-500"></span>
                            </span>
                            <span className="font-bold text-red-400 text-[11px] truncate">🛡️ BTC BEAR REGIME</span>
                        </div>
                        <span className="text-[10px] font-bold text-red-300 bg-red-900/70 px-1 py-0.5 rounded border border-red-700/60 shrink-0">
                            [KALKAN AKTİF]
                        </span>
                    </div>
                )}
                <button
                    type="button"
                    onClick={() => { setNotificationsOpen(true); setUnread(0); }}
                    className="relative mt-3.5 flex w-full items-center justify-between rounded-lg border border-bunker-700 bg-bunker-950/70 px-3 py-2 text-left transition-colors hover:border-neon-green/50"
                    aria-label={`Bildirimleri aç${unread ? `, ${unread} yeni bildirim` : ""}`}
                >
                    <span className="flex items-center gap-2 font-mono text-xs text-white"><span className="text-lg">{inAppAlertsEnabled ? "🔔" : "🔕"}</span> BİLDİRİMLER</span>
                    {unread > 0 ? (
                        <span className="min-w-5 rounded-full bg-neon-red px-1.5 py-0.5 text-center font-mono text-[10px] font-bold text-white">{unread > 99 ? "99+" : unread}</span>
                    ) : !inAppAlertsEnabled ? (
                        <span className="rounded border border-bunker-700 bg-bunker-900 px-1.5 py-0.5 font-mono text-[10px] text-bunker-muted">KAPALI</span>
                    ) : null}
                </button>
            </div>

            <nav className="flex-1 overflow-y-auto p-3 space-y-1">
                {MENU_ITEMS.filter((m) =>
                    m.adminOnly ? isAdmin : m.requiresStaff ? (isAdmin || canViewMacd) : true
                ).map((m) => {
                    const active = pathname === m.href || (m.href === "/admin" && ["/admin", "/database", "/audit-logs", "/macd-monitor", "/users", "/chat"].includes(pathname));
                    return (
                        <div key={m.href}>
                        <Link
                            href={m.href}
                            onClick={() => setOpen(false)}
                            className={`block px-3 py-2.5 rounded-lg border transition-colors touch-target ${active
                                ? "bg-neon-green/10 border-neon-green/30"
                                : "border-transparent hover:bg-bunker-800/60 hover:border-bunker-700"
                                }`}
                        >
                            <span className="flex items-center gap-2.5">
                                <span className="text-sm">{m.icon}</span>
                                <span className={`font-mono text-sm ${active ? "text-neon-green font-bold" : "text-white"}`}>
                                    {m.label}
                                </span>
                            </span>
                            <span className="block text-[11px] text-bunker-muted mt-0.5 ml-7">{m.desc}</span>
                        </Link>
                        </div>
                    );
                })}
                {/* Mobilde yüzen asistan düğmesi yok; grafik sayfasında asistan menüden açılır (masaüstünde düğme durur). */}
                {pathname.startsWith("/charts") && (
                    <button
                        type="button"
                        onClick={() => { setOpen(false); openAssistant(); }}
                        className="md:hidden block w-full text-left px-3 py-2.5 rounded-lg border border-cyan-400/30 bg-cyan-500/10 touch-target"
                    >
                        <span className="flex items-center gap-2.5">
                            <span className="text-sm">🤖</span>
                            <span className="font-mono text-sm text-white">Asistan</span>
                        </span>
                        <span className="block text-[11px] text-bunker-muted mt-0.5 ml-7">Grafik asistanını aç</span>
                    </button>
                )}
            </nav>

            <div className="p-4 border-t border-bunker-800">
                {username && (
                    <div className="mb-3">
                        <Link href="/profile" title="Profili düzenle (şifre güncelle)" className="mb-1 flex items-center gap-1.5 rounded-lg border border-transparent px-1 py-1 font-mono text-[11px] text-bunker-muted transition-colors hover:border-bunker-700 hover:bg-bunker-800/60 hover:text-white">
                            <span className="w-1.5 h-1.5 rounded-full bg-neon-green" />
                            <span className="truncate">{username}</span>
                            <span className={`rounded px-1.5 py-0.5 font-mono text-[9px] ${isAdmin ? "border border-neon-green/50 text-neon-green" : "border border-bunker-600 text-bunker-muted"}`}>{isAdmin ? "ADMIN" : "USER"}</span>
                            <span className="ml-auto text-[10px] opacity-60">⚙</span>
                        </Link>
                        <button
                            type="button"
                            onClick={async () => { setBusyLogout(true); try { await logout?.(); } finally { setBusyLogout(false); } }}
                            disabled={busyLogout}
                            className="flex w-full items-center justify-center gap-2 rounded-lg border border-bunker-700 bg-bunker-950/70 px-3 py-2 font-mono text-[11px] font-bold text-bunker-muted transition-colors hover:border-neon-red/60 hover:bg-neon-red/10 hover:text-neon-red disabled:opacity-50"
                            title="Oturumu kapat ve giriş ekranına dön"
                        >
                            {busyLogout ? "ÇIKILIYOR…" : "⏻ OTURUMU KAPAT"}
                        </button>
                    </div>
                )}
                {isAdmin && <AdminViewSwitch className="mb-4" />}
                <Button variant={installEvent ? "primary" : "secondary"} onClick={install} disabled={!installEvent} className="w-full mb-4">⬇ {installEvent ? "UYGULAMA OLARAK YÜKLE" : "YÜKLEME İÇİN TARAYICI MENÜSÜ"}</Button>
                {!installed && !installEvent && !isStandalone && (
                    <div className="mb-4 rounded-lg border border-bunker-700 bg-bunker-900/70 p-3">
                        <p className="font-mono text-xs font-bold text-white">📱 UYGULAMA OLARAK YÜKLE</p>
                        <p className="mt-1 text-[11px] leading-relaxed text-bunker-muted">
                            {/iPad|iPhone|iPod/.test(navigator.userAgent)
                                ? "Tarayıcıda Paylaş (⎋) → “Ana Ekrana Ekle” ile kurun."
                                : "Butonu kullanarak uygulamayı cihazınıza kurun."}
                        </p>
                    </div>
                )}
            </div>
        </aside>
        {notificationsOpen && <div className="fixed inset-0 z-[100] grid place-items-center bg-black/75 p-4" onClick={() => setNotificationsOpen(false)}>
            <section className="w-full max-w-xl max-h-[90vh] flex flex-col overflow-hidden rounded-xl border border-bunker-700 bg-bunker-950 shadow-2xl" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true" aria-labelledby="notifications-title">
                <div className="flex shrink-0 items-center justify-between border-b border-bunker-800 px-5 py-4">
                    <div><p className="eyebrow">CANLI MERKEZ</p><h2 id="notifications-title" className="font-mono text-lg font-bold text-white">Bildirimler</h2></div>
                    <button type="button" onClick={() => setNotificationsOpen(false)} className="text-bunker-muted hover:text-white" aria-label="Bildirimleri kapat">✕</button>
                </div>
                <div className="flex shrink-0 items-center justify-between gap-3 border-b border-bunker-800 bg-bunker-900/50 px-5 py-3">
                    <div className="min-w-0">
                        <p className="font-mono text-xs font-semibold text-white">Uygulama içi bildirimler</p>
                        <p className="text-[11px] text-bunker-muted">Açılır pencere ve ses (tüm açık sekmelerde geçerli)</p>
                    </div>
                    <button
                        type="button"
                        role="switch"
                        aria-checked={inAppAlertsEnabled}
                        aria-label="Uygulama içi bildirimler"
                        onClick={() => setInAppAlertsEnabled(!inAppAlertsEnabled)}
                        className={`shrink-0 inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 font-mono text-xs font-bold transition-[color,background-color,border-color,transform] duration-150 active:scale-[0.97] ${
                            inAppAlertsEnabled
                                ? "border-neon-green/60 bg-neon-green/15 text-neon-green"
                                : "border-bunker-700 bg-bunker-900 text-bunker-muted hover:text-white"
                        }`}
                    >
                        <span className={`h-2 w-2 rounded-full ${inAppAlertsEnabled ? "bg-neon-green" : "bg-bunker-600"}`} aria-hidden="true" />
                        {inAppAlertsEnabled ? "AÇIK" : "KAPALI"}
                    </button>
                </div>
                <div className="max-h-[75vh] overflow-y-auto p-4">
                    {notifications.length === 0 ? <p className="py-8 text-center font-mono text-sm text-bunker-muted">Henüz bildirim yok.</p> : (
                        <div className="space-y-2">
                            {notifications.map((item, index) => {
                                const isLargeMoveWatch = item.kind === "large_move_watch";
                                const isLargeMoveEarly = item.kind === "large_move_early";
                                const isLargeMovePeak = item.kind === "large_move_peak";
                                const isLargeMove = isLargeMoveWatch || isLargeMoveEarly || isLargeMovePeak || item.kind === "large_move";
                                return (
                                    <article key={item.id || index} className={`rounded-lg border bg-bunker-900/70 p-3 ${isLargeMove ? "large-move-notice" : "border-bunker-800"}`}>
                                        {isLargeMove && <p className="large-move-notice-label mb-1 font-mono text-xs font-bold">{isLargeMovePeak ? "Büyük Hareket · Yeni tepe" : isLargeMoveEarly ? "Büyük Hareket · Erken izleme (+%5)" : isLargeMoveWatch ? "Büyük Hareket · İzlemeye alındı" : "Büyük Yükseliş"}</p>}
                                        <div className="flex items-start justify-between gap-3">
                                            {item.symbol ? <SymbolLink symbol={item.symbol} timeframe={isLargeMove ? "1m" : undefined} className="font-bold text-neon-green hover:text-white" /> : <span className="font-mono text-sm font-bold text-neon-green">SİSTEM</span>}
                                            <time className="font-mono text-[10px] text-bunker-muted">{formatNotificationDate(item.triggered_at)}</time>
                                        </div>
                                        <p className="mt-1 text-sm text-white">{item.message || item.reason || "Yeni alarm bildirimi"}</p>
                                        {item.ml_hit_probability != null && <span className={`mt-1 inline-block ${ML_PROB_CLASS}`} title={ML_PROB_TITLE}>ML {formatMlProbability(item.ml_hit_probability)}</span>}
                                    </article>
                                );
                            })}
                        </div>
                    )}
                </div>
            </section>
        </div>}
        </>
    );
}

