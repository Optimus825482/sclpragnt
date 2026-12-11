import { describe, expect, it } from "vitest";
import { adxSlopeArrow, analyzeTfRegime, computeAdxDi, type RegimeBar } from "./tfRegime";

const bar = (close: number, range = 0.4, volume = 100): RegimeBar => ({
    high: close + range / 2, low: close - range / 2, close, volume,
});
const series = (closes: number[], range?: number) => closes.map((c) => bar(c, range));
const ramp = (from: number, step: number, count: number) => Array.from({ length: count }, (_, i) => from + i * step);

describe("analyzeTfRegime", () => {
    it("22 mumdan azında veri yetersiz döner", () => {
        const r = analyzeTfRegime(series(ramp(100, 1, 21)));
        expect(r.kind).toBe("insufficient");
        expect(r.adx).toBeNull();
    });

    it("istikrarlı yükselişte GÜÇLÜ TREND", () => {
        const r = analyzeTfRegime(series(ramp(100, 1, 60)));
        expect(r.kind).toBe("strong");
        expect(r.label).toBe("GÜÇLÜ TREND");
        expect(r.plusDi!).toBeGreaterThan(r.minusDi!);
        expect(r.aboveEma20).toBe(true);
    });

    it("istikrarlı düşüşte TEPE / DÖNÜŞ RİSKİ (-DI baskın, VWAP ve EMA20 altı)", () => {
        const r = analyzeTfRegime(series(ramp(200, -1, 60)));
        expect(r.kind).toBe("reversal");
        expect(r.minusDi!).toBeGreaterThan(r.plusDi!);
        expect(r.reason).toContain("VWAP ve EMA20 altında");
    });

    it("yönsüz salınımda YATAY / TESTERE", () => {
        const closes = Array.from({ length: 80 }, (_, i) => 100 + (i % 2 === 0 ? 0.05 : -0.05));
        const r = analyzeTfRegime(series(closes, 1));
        expect(r.kind).toBe("flat");
        expect(r.adx!).toBeLessThan(20);
    });

    it("yükseliş içi hafif geri çekilmede SAĞLIKLI DÜZELTME", () => {
        // Yükselişte kırmızı barlar da olsun ki RSI 100'e yapışmasın.
        const closes: number[] = [100];
        for (let i = 1; i < 60; i++) closes.push(closes[i - 1] + (i % 3 === 0 ? -0.9 : 1));
        // Son 2 barda zirveden küçük bir geri çekilme
        const top = closes[closes.length - 1];
        closes.push(top - 1, top - 2);
        const r = analyzeTfRegime(series(closes));
        expect(r.kind).toBe("pullback");
        expect(r.rsi!).toBeGreaterThanOrEqual(50);
        expect(r.rsi!).toBeLessThanOrEqual(68);
    });
});

describe("computeAdxDi", () => {
    it("chart.rs ile aynı: SMA yumuşatma, saf yükselişte -DI = 0 ve DX = 100", () => {
        const { adx, plusDi, minusDi } = computeAdxDi(series(ramp(100, 1, 60)), 14);
        expect(minusDi[59]).toBe(0);
        expect(plusDi[59]).toBeGreaterThan(0);
        expect(adx[59]).toBeCloseTo(100, 6);
    });

    it("kısa seride sabit 20 döner", () => {
        expect(computeAdxDi(series(ramp(100, 1, 10)), 14).adx).toEqual(new Array(10).fill(20));
    });
});

describe("adxSlopeArrow", () => {
    it("±1 eşiği", () => {
        expect(adxSlopeArrow(1)).toBe("↑");
        expect(adxSlopeArrow(-1)).toBe("↓");
        expect(adxSlopeArrow(0.5)).toBe("");
    });
});
