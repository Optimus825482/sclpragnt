"use client";

import { adxSlopeArrow, adxStrengthTag, rsiZoneTag, tfLabel, type RegimeKind, type TfRegime } from "../lib/tfRegime";

const BADGE_TONE: Record<RegimeKind, string> = {
    strong: "border-neon-green/40 bg-neon-green/15 text-neon-green",
    pullback: "border-green-300/35 bg-green-300/10 text-green-300",
    fading: "border-amber-400/40 bg-amber-400/15 text-amber-400",
    reversal: "border-neon-red/40 bg-neon-red/15 text-neon-red",
    flat: "border-bunker-700 bg-bunker-800 text-bunker-muted",
    insufficient: "border-bunker-700 bg-bunker-800 text-bunker-muted",
};

const ADX_HELP = "ADX(14) trend gücünü ölçer (yön göstermez):\n• <20: Yatay/testere\n• 20–25: Trend oluşumu\n• 25–40: Güçlü trend\n• 40–50: Çok güçlü trend\n• >50: Aşırı güçlü (↑ güçleniyor, ↓ zirveden dönüş riski)";
const RSI_HELP = "RSI(14) momentum osilatörü:\n• ≥70: Aşırı alım (kâr realizasyonu / geri çekilme riski)\n• 55–70: Sağlıklı yükseliş momentumu\n• 45–55: Nötr bölge\n• 30–45: Zayıf momentum\n• ≤30: Aşırı satım (tepki olasılığı)";

const adxTone = (v: number) => (v >= 50 ? "text-amber-400" : v >= 25 ? "text-neon-green" : v >= 20 ? "text-yellow-300" : "text-bunker-muted");
const rsiTone = (v: number) => (v >= 70 ? "text-neon-red" : v >= 55 ? "text-neon-green" : v >= 45 ? "text-white" : v >= 30 ? "text-yellow-300" : "text-cyan-300");
const signed = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(2)}`;

type Props = {
    regime: TfRegime | null;
    interval: string;
    /** Dar kart başlıkları için: açıklama etiketleri (Güçlü, Nötr…) gizlenir. */
    compact?: boolean;
    /** Açıklama balonunun hizası; kart kenarından taşmaması için. */
    align?: "left" | "right";
    className?: string;
};

/**
 * Seçili zaman diliminin ADX(14) + eğim oku, +DI/-DI, RSI(14) değerleri ve
 * trend rejimi rozeti. Rozetin üzerine gelince (ya da dokununca) tetiklenen
 * kural ve anlık değerler açılır.
 */
export default function TfRegimeBadge({ regime, interval, compact = false, align = "left", className = "" }: Props) {
    if (!regime) return null;
    const { adx, rsi, plusDi, minusDi } = regime;
    const sep = <span aria-hidden className="text-bunker-700">│</span>;
    return (
        <div className={`flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 font-mono text-[11px] ${className}`}>
            <span className="font-bold text-yellow-300">{tfLabel(interval)}</span>
            <span title={ADX_HELP} className="whitespace-nowrap">
                <span className="text-bunker-muted">ADX(14): </span>
                {adx != null ? (
                    <strong className={adxTone(adx)}>
                        {adx.toFixed(2)}{adxSlopeArrow(regime.adxDelta)}
                        {!compact && <span className="ml-1 font-normal">({adxStrengthTag(adx)})</span>}
                    </strong>
                ) : <span className="text-bunker-muted">—</span>}
            </span>
            {plusDi != null && minusDi != null && (
                <>
                    {sep}
                    <span title="+DI(14) alıcı, -DI(14) satıcı yön gücü. +DI > -DI ise alıcılar baskın." className="whitespace-nowrap">
                        <span className="text-bunker-muted">+DI/-DI: </span>
                        <strong className="text-neon-green">{plusDi.toFixed(1)}</strong>
                        <span className="text-bunker-muted"> / </span>
                        <strong className="text-neon-red">{minusDi.toFixed(1)}</strong>
                    </span>
                </>
            )}
            {sep}
            <span title={RSI_HELP} className="whitespace-nowrap">
                <span className="text-bunker-muted">RSI(14): </span>
                {rsi != null ? (
                    <strong className={rsiTone(rsi)}>
                        {rsi.toFixed(2)}
                        {!compact && <span className="ml-1 font-normal">({rsiZoneTag(rsi)})</span>}
                    </strong>
                ) : <span className="text-bunker-muted">—</span>}
            </span>
            <span className="group relative">
                <button
                    type="button"
                    aria-label={`Trend rejimi: ${regime.label}. ${regime.reason}`}
                    className={`cursor-help whitespace-nowrap rounded border px-1.5 py-0.5 text-[11px] font-bold ${BADGE_TONE[regime.kind]}`}
                >
                    ● {regime.label}
                </button>
                <span
                    role="tooltip"
                    className={`pointer-events-none absolute top-full z-[60] mt-1.5 hidden w-72 max-w-[calc(100vw-2rem)] rounded-lg border border-bunker-700 bg-bunker-900 p-2.5 text-left text-[11px] font-normal leading-relaxed text-bunker-muted shadow-2xl group-focus-within:block group-hover:block ${align === "right" ? "left-0 sm:left-auto sm:right-0" : "left-0"}`}
                >
                    <strong className="block text-white">{regime.label}</strong>
                    <span className="mt-0.5 block">{regime.reason}</span>
                    {adx != null && (
                        <span className="mt-2 block border-t border-bunker-800 pt-2 text-white">
                            <span className="block">• ADX(14): {adx.toFixed(2)} (son 3 bar eğim: {signed(regime.adxDelta)})</span>
                            <span className="block">• +DI / -DI: {plusDi?.toFixed(1)} / {minusDi?.toFixed(1)}</span>
                            <span className="block">• RSI(14): {rsi?.toFixed(2)}</span>
                            <span className="block">• VWAP(20): {regime.aboveVwap ? "Üstünde" : "Altında"} • EMA(20): {regime.aboveEma20 ? "Üstünde" : "Altında"}</span>
                        </span>
                    )}
                </span>
            </span>
        </div>
    );
}
