# M5 Trend-Devam Bollinger Squeeze + Stoch RSI Reset Backtest Raporu

- **Veri Kaynağı:** PostgreSQL `historical_candles` (`timeframe='5m'`), 42 sembol (en aktif 40 TRY + TRUMPTRY + BTCTRY)
- **Pencere:** 2026-09-01 03:10 UTC → 2026-11-30 03:10 UTC
- **IS / OOS Bölümü (%60 / %40):** Split = 2026-10-25 03:10 UTC
- **Giriş:** Bar `i` kapanışı sinyali → Bar `i+1` açılışı (`o[i+1]`), sıfır look-ahead
- **Maliyet:** Baz Taker = 30 bps (komisyon + slippage), Stres = 40 bps, Maker = 10 bps

## OOS (%40 Test) Özet Tablosu

| Varyant | Çıkış | N (OOS) | WR% (30bps) | Brüt (bps) | Net 30bps | Net 40bps | Net 10bps (Maker) | PF (30bps) | MaxDD% | Avg MFE% | Avg MAE% |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| V3_SQUEEZE_STOCH_CROSS | E2_STRUCTURAL_TRAIL | 88 | 65.9% | +59.0 | +29.0 | +19.0 | +49.0 | 1.52 | 15.6% | +1.86% | -0.92% |
| V3_SQUEEZE_STOCH_CROSS | E1_FIXED_1.5_3.0 | 83 | 49.4% | +52.8 | +22.8 | +12.8 | +42.8 | 1.34 | 18.7% | +1.79% | -0.98% |
| V1_SQUEEZE_STOCH | E1_FIXED_1.5_3.0 | 96 | 46.9% | +44.7 | +14.7 | +4.7 | +34.7 | 1.21 | 28.9% | +1.69% | -0.90% |
| V2_SQUEEZE_STOCH_MACD_POS | E1_FIXED_1.5_3.0 | 96 | 46.9% | +44.7 | +14.7 | +4.7 | +34.7 | 1.21 | 28.9% | +1.69% | -0.90% |
| V1_SQUEEZE_STOCH | E2_STRUCTURAL_TRAIL | 97 | 55.7% | +41.4 | +11.4 | +1.4 | +31.4 | 1.18 | 25.5% | +1.71% | -0.88% |
| V2_SQUEEZE_STOCH_MACD_POS | E2_STRUCTURAL_TRAIL | 97 | 55.7% | +41.4 | +11.4 | +1.4 | +31.4 | 1.18 | 25.5% | +1.71% | -0.88% |
| V1_SQUEEZE_STOCH | E3_ATR_1.5_3.0 | 101 | 48.5% | +37.2 | +7.2 | -2.8 | +27.2 | 1.13 | 17.8% | +1.29% | -0.68% |
| V2_SQUEEZE_STOCH_MACD_POS | E3_ATR_1.5_3.0 | 101 | 48.5% | +37.2 | +7.2 | -2.8 | +27.2 | 1.13 | 17.8% | +1.29% | -0.68% |
| V4_SQUEEZE_BREAKOUT | E3_ATR_1.5_3.0 | 73 | 45.2% | +34.6 | +4.6 | -5.4 | +24.6 | 1.07 | 12.8% | +1.41% | -0.81% |
| V3_SQUEEZE_STOCH_CROSS | E3_ATR_1.5_3.0 | 91 | 46.2% | +34.6 | +4.6 | -5.4 | +24.6 | 1.08 | 12.1% | +1.26% | -0.71% |
| V4_SQUEEZE_BREAKOUT | E2_STRUCTURAL_TRAIL | 70 | 60.0% | +27.2 | -2.8 | -12.8 | +17.2 | 0.96 | 14.0% | +1.77% | -1.06% |
| V4_SQUEEZE_BREAKOUT | E1_FIXED_1.5_3.0 | 69 | 39.1% | +27.1 | -2.9 | -12.9 | +17.1 | 0.96 | 15.8% | +1.75% | -1.01% |
| B0_TREND_ONLY | E1_FIXED_1.5_3.0 | 314 | 39.8% | +18.5 | -11.5 | -21.5 | +8.5 | 0.86 | 46.1% | +1.51% | -1.06% |
| B0_TREND_ONLY | E2_STRUCTURAL_TRAIL | 321 | 49.5% | +8.3 | -21.7 | -31.7 | -1.7 | 0.74 | 61.8% | +1.47% | -1.21% |
| B0_TREND_ONLY | E3_ATR_1.5_3.0 | 363 | 36.4% | +6.4 | -23.6 | -33.6 | -3.6 | 0.68 | 60.8% | +1.12% | -0.87% |

## OOS BTC Rejim Kırılımı (30 bps)

| Varyant | Çıkış | BTC_UP N | BTC_UP Net (bps) | BTC_DOWN N | BTC_DOWN Net (bps) |
|---|---|---:|---:|---:|---:|
| B0_TREND_ONLY | E1_FIXED_1.5_3.0 | 4 | -42.1 | 310 | -11.1 |
| B0_TREND_ONLY | E2_STRUCTURAL_TRAIL | 4 | -39.3 | 317 | -21.4 |
| B0_TREND_ONLY | E3_ATR_1.5_3.0 | 4 | -46.7 | 359 | -23.4 |
| V1_SQUEEZE_STOCH | E1_FIXED_1.5_3.0 | 2 | +22.4 | 94 | +14.5 |
| V1_SQUEEZE_STOCH | E2_STRUCTURAL_TRAIL | 2 | +1.8 | 95 | +11.6 |
| V1_SQUEEZE_STOCH | E3_ATR_1.5_3.0 | 2 | -67.9 | 99 | +8.7 |
| V2_SQUEEZE_STOCH_MACD_POS | E1_FIXED_1.5_3.0 | 2 | +22.4 | 94 | +14.5 |
| V2_SQUEEZE_STOCH_MACD_POS | E2_STRUCTURAL_TRAIL | 2 | +1.8 | 95 | +11.6 |
| V2_SQUEEZE_STOCH_MACD_POS | E3_ATR_1.5_3.0 | 2 | -67.9 | 99 | +8.7 |
| V3_SQUEEZE_STOCH_CROSS | E1_FIXED_1.5_3.0 | 2 | +39.6 | 81 | +22.4 |
| V3_SQUEEZE_STOCH_CROSS | E2_STRUCTURAL_TRAIL | 2 | +31.9 | 86 | +28.9 |
| V3_SQUEEZE_STOCH_CROSS | E3_ATR_1.5_3.0 | 2 | +8.0 | 89 | +4.5 |
| V4_SQUEEZE_BREAKOUT | E1_FIXED_1.5_3.0 | 1 | -10.0 | 68 | -2.8 |
| V4_SQUEEZE_BREAKOUT | E2_STRUCTURAL_TRAIL | 0 | +0.0 | 70 | -2.8 |
| V4_SQUEEZE_BREAKOUT | E3_ATR_1.5_3.0 | 1 | -10.0 | 72 | +4.8 |