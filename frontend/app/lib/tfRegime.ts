// Seçili zaman diliminin mumlarından trend rejimi (0 ek API yükü).
//
// Masaüstü uygulamasının (binance-tr-app, `src/chart.rs`) `compute_adx_di` ve
// `analyze_tf_regime` fonksiyonlarının BİREBİR taşınmış halidir: ADX/DI
// yumuşatması Wilder değil basit ortalamadır (SMA), eşikler ve kural sırası
// aynıdır. chart.rs değişirse bu dosya da güncellenmelidir.

export type RegimeBar = { high: number; low: number; close: number; volume: number };

export type RegimeKind = "strong" | "pullback" | "fading" | "reversal" | "flat" | "insufficient";

export type TfRegime = {
    kind: RegimeKind;
    label: string;
    /** Tetiklenen kuralın açıklaması. */
    reason: string;
    adx: number | null;
    /** ADX'in son 3 bardaki değişimi. */
    adxDelta: number;
    plusDi: number | null;
    minusDi: number | null;
    rsi: number | null;
    aboveVwap: boolean | null;
    aboveEma20: boolean | null;
};

const MIN_BARS = 22;

function sma(values: number[], period: number): number[] {
    const p = Math.max(1, period);
    const out = new Array<number>(values.length).fill(0);
    let sum = 0;
    for (let i = 0; i < values.length; i++) {
        sum += values[i];
        if (i >= p) sum -= values[i - p];
        out[i] = sum / Math.min(i + 1, p);
    }
    return out;
}

function trueRange(bars: RegimeBar[]): number[] {
    const tr = new Array<number>(bars.length).fill(0);
    if (!bars.length) return tr;
    tr[0] = bars[0].high - bars[0].low;
    for (let i = 1; i < bars.length; i++) {
        const pc = bars[i - 1].close;
        tr[i] = Math.max(bars[i].high - bars[i].low, Math.abs(bars[i].high - pc), Math.abs(bars[i].low - pc));
    }
    return tr;
}

/** ADX(period) ile birlikte +DI ve -DI serileri. */
export function computeAdxDi(bars: RegimeBar[], period = 14): { adx: number[]; plusDi: number[]; minusDi: number[] } {
    const n = bars.length;
    const p = Math.max(2, period);
    if (n < p + 2) {
        const flat = () => new Array<number>(n).fill(20);
        return { adx: flat(), plusDi: flat(), minusDi: flat() };
    }
    const pdm = new Array<number>(n).fill(0);
    const mdm = new Array<number>(n).fill(0);
    for (let i = 1; i < n; i++) {
        const up = bars[i].high - bars[i - 1].high;
        const dn = bars[i - 1].low - bars[i].low;
        pdm[i] = up > dn && up > 0 ? up : 0;
        mdm[i] = dn > up && dn > 0 ? dn : 0;
    }
    const str = sma(trueRange(bars), p);
    const spdm = sma(pdm, p);
    const smdm = sma(mdm, p);
    const dx = new Array<number>(n).fill(0);
    const plusDi = new Array<number>(n).fill(0);
    const minusDi = new Array<number>(n).fill(0);
    for (let i = p; i < n; i++) {
        if (str[i] > 1e-12) {
            const pdi = (100 * spdm[i]) / str[i];
            const mdi = (100 * smdm[i]) / str[i];
            plusDi[i] = pdi;
            minusDi[i] = mdi;
            const s = pdi + mdi;
            dx[i] = s > 1e-12 ? (100 * Math.abs(pdi - mdi)) / s : 0;
        }
    }
    return { adx: sma(dx, p), plusDi, minusDi };
}

function rsiSeries(closes: number[], period: number): number[] {
    const n = closes.length;
    const p = Math.max(2, period);
    const out = new Array<number>(n).fill(50);
    if (n <= p) return out;
    let avgG = 0;
    let avgL = 0;
    for (let i = 1; i <= p; i++) {
        const d = closes[i] - closes[i - 1];
        if (d > 0) avgG += d;
        else avgL -= d;
    }
    avgG /= p;
    avgL /= p;
    const value = () => (avgL < 1e-12 ? 100 : 100 - 100 / (1 + avgG / avgL));
    out[p] = value();
    for (let i = p + 1; i < n; i++) {
        const d = closes[i] - closes[i - 1];
        avgG = (avgG * (p - 1) + Math.max(d, 0)) / p;
        avgL = (avgL * (p - 1) + Math.max(-d, 0)) / p;
        out[i] = value();
    }
    return out;
}

function emaSeries(values: number[], period: number): number[] {
    if (!values.length) return [];
    const k = 2 / (period + 1);
    const out = [values[0]];
    let e = values[0];
    for (let i = 1; i < values.length; i++) {
        e = values[i] * k + e * (1 - k);
        out.push(e);
    }
    return out;
}

// Masaüstü VWAP'ı TL hacmiyle (quote) ağırlıklandırır; web mumlarında yalnız
// adet hacmi var, TL hacmi tipik fiyat × adet olarak yaklaşıklanır.
function vwapLast(bars: RegimeBar[], period: number): number {
    const last = bars.length - 1;
    const start = Math.max(0, last - (period - 1));
    let num = 0;
    let den = 0;
    for (let i = start; i <= last; i++) {
        const tp = (bars[i].high + bars[i].low + bars[i].close) / 3;
        const quoteVol = tp * bars[i].volume;
        num += tp * quoteVol;
        den += quoteVol;
    }
    return den > 0 ? num / den : bars[last].close;
}

export function analyzeTfRegime(bars: RegimeBar[]): TfRegime {
    const n = bars.length;
    if (n < MIN_BARS) {
        return {
            kind: "insufficient",
            label: "VERİ YETERSİZ",
            reason: "Seçili zaman diliminde rejim analizi için yeterli mum yok.",
            adx: null, adxDelta: 0, plusDi: null, minusDi: null, rsi: null, aboveVwap: null, aboveEma20: null,
        };
    }
    const closes = bars.map((b) => b.close);
    const { adx: adxV, plusDi: pdiV, minusDi: mdiV } = computeAdxDi(bars, 14);
    const last = n - 1;
    const back3 = Math.max(0, last - 3);
    const adx = adxV[last];
    const adxDelta = adx - adxV[back3];
    const pdi = pdiV[last];
    const mdi = mdiV[last];
    const rsi = rsiSeries(closes, 14)[last];
    const close = closes[last];
    const aboveEma20 = close >= emaSeries(closes, 20)[last];
    const aboveVwap = close >= vwapLast(bars, 20);

    // Fiyat son 6 barın zirvesinden ya da son 3 barda geri çekiliyor mu?
    let recentHi = 0;
    for (let i = Math.max(0, last - 5); i <= last; i++) recentHi = Math.max(recentHi, bars[i].high);
    const distHiPct = recentHi > 0 ? (close / recentHi - 1) * 100 : 0;
    const ret3Pct = closes[back3] > 0 ? (close / closes[back3] - 1) * 100 : 0;
    const inPullback = distHiPct <= -0.35 || ret3Pct <= -0.25;

    let kind: RegimeKind;
    let label: string;
    let reason: string;
    const adxPeakTurn = adx >= 45 && adxDelta <= -1.5;
    if (adxPeakTurn || (mdi > pdi && !aboveVwap && !aboveEma20)) {
        kind = "reversal";
        label = "TEPE / DÖNÜŞ RİSKİ";
        reason = adxPeakTurn
            ? "ADX(14) ≥ 45 zirveden aşağı döndü — trend yorulması / sert dönüş riski yüksek (backtest: %47.5 sert düşüş)."
            : "Fiyat VWAP ve EMA20 altında, satıcılar (-DI > +DI) kontrolü aldı — çıkış tamamlanıp dönüşe geçmiş olabilir.";
    } else if (inPullback && adx >= 22 && pdi > mdi && rsi >= 50 && rsi <= 68 && (aboveVwap || aboveEma20)) {
        kind = "pullback";
        label = "SAĞLIKLI DÜZELTME";
        reason = "Yükseliş içi soğuma: +DI > -DI, RSI 50–68 bandında ve fiyat VWAP/EMA20 üzerinde tutunuyor (düzeltme olasılığı yüksek).";
    } else if (adx >= 25 && pdi > mdi && rsi >= 52 && (aboveVwap || aboveEma20)) {
        kind = "strong";
        label = "GÜÇLÜ TREND";
        reason = "Aktif yükseliş trendi: ADX ≥ 25, alıcılar (+DI > -DI) baskın ve fiyat ortalama üzerinde.";
    } else if (adx < 20) {
        kind = "flat";
        label = "YATAY / TESTERE";
        reason = "ADX(14) < 20 — belirgin trend gücü yok, bant içi testere hareketi.";
    } else {
        kind = "fading";
        label = "GÜÇ KAYBI";
        reason = "Trend ivme kaybediyor (ADX aşağı eğimli, -DI baskısı veya RSI zayıflaması) — kâr koruma / kademeli çıkış düşünülebilir.";
    }

    return {
        kind, label, reason,
        adx: Number.isFinite(adx) ? adx : null,
        adxDelta,
        plusDi: pdi, minusDi: mdi,
        rsi: Number.isFinite(rsi) ? rsi : null,
        aboveVwap, aboveEma20,
    };
}

export function adxSlopeArrow(adxDelta: number): "↑" | "↓" | "" {
    return adxDelta >= 1 ? "↑" : adxDelta <= -1 ? "↓" : "";
}

export function adxStrengthTag(adx: number): string {
    if (adx >= 50) return "Aşırı Güçlü";
    if (adx >= 40) return "Çok Güçlü";
    if (adx >= 25) return "Güçlü";
    if (adx >= 20) return "Başlıyor";
    return "Yatay";
}

export function rsiZoneTag(rsi: number): string {
    if (rsi >= 70) return "Aşırı Alım";
    if (rsi >= 55) return "Güçlü";
    if (rsi >= 45) return "Nötr";
    if (rsi >= 30) return "Zayıf";
    return "Aşırı Satım";
}

const TF_LABELS: Record<string, string> = {
    "1m": "1dk", "3m": "3dk", "5m": "5dk", "15m": "15dk", "30m": "30dk", "1h": "1sa", "4h": "4sa", "1d": "1g",
};
export const tfLabel = (interval: string) => TF_LABELS[interval] ?? interval;
