# 5m Vadeli BSR Ignition (NIGHTUSDT, INITUSDT, OPGUSDT Erken Tespit) IS/OOS Raporu

- **Veri:** Binance Futures `fapi` 5m (Kline + Taker L/S Ratio), 27 sembol
- **Pencere:** 2026-11-23 22:50 TRT → 2026-12-03 22:45 TRT
- **IS / OOS (%60 / %40):** Split = 2026-11-29 22:47 TRT
- **Sıfır Look-Ahead:** Bar `i` kapanış sinyali → Bar `i+1` açılışı (`o[i+1]`), aynı barda önce STOP.

## IS & OOS Karşılaştırma Tablosu

| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B4_BSR_SUPER | C2_RUNNER_12PCT | 103 | -38.8 | 65 | 47.7% | -1.3 | -11.3 | +18.7 | 0.99 | 23.9% |
| B4_BSR_SUPER | BSR_EXHAUST | 107 | -47.4 | 66 | 47.0% | -7.0 | -17.0 | +13.0 | 0.93 | 23.9% |
| B2_BSR_STRONG | BSR_EXHAUST | 191 | -50.7 | 145 | 42.8% | -14.4 | -24.4 | +5.6 | 0.86 | 43.7% |
| B2_BSR_STRONG | C2_RUNNER_12PCT | 187 | -45.9 | 144 | 41.0% | -14.5 | -24.5 | +5.5 | 0.86 | 43.7% |
| B1_BSR_2BAR | C2_RUNNER_12PCT | 338 | -49.7 | 269 | 34.2% | -27.1 | -37.1 | -7.1 | 0.74 | 72.6% |
| B1_BSR_2BAR | BSR_EXHAUST | 349 | -51.4 | 274 | 33.9% | -29.9 | -39.9 | -9.9 | 0.71 | 73.3% |
| B3_BSR_TBR_FRESH | BSR_EXHAUST | 147 | -40.4 | 112 | 36.6% | -45.4 | -55.4 | -25.4 | 0.62 | 45.9% |
| B3_BSR_TBR_FRESH | C2_RUNNER_12PCT | 146 | -41.0 | 112 | 35.7% | -48.7 | -58.7 | -28.7 | 0.59 | 47.0% |

## 12-03 Canlı Örnekler (`NIGHTUSDT`, `INITUSDT`, `OPGUSDT` · `C2_RUNNER_12PCT`)

| Sembol | Varyant | Giriş (TRT) | Çıkış (TRT) | Giriş ($) | Çıkış ($) | Net % (30bps) | Neden |
|---|---|---|---|---:|---:|---:|---|
| INITUSDT | B1_BSR_2BAR | 12-03 05:40 | 12-03 12:35 | 0.09864 | 0.09617 | -2.80% | initial_stop |
| INITUSDT | B2_BSR_STRONG | 12-03 05:40 | 12-03 12:35 | 0.09864 | 0.09617 | -2.80% | initial_stop |
| INITUSDT | B3_BSR_TBR_FRESH | 12-03 05:40 | 12-03 12:35 | 0.09864 | 0.09617 | -2.80% | initial_stop |
| NIGHTUSDT | B2_BSR_STRONG | 12-03 01:55 | 12-03 08:25 | 0.04783 | 0.04788 | -0.20% | initial_stop |
| NIGHTUSDT | B3_BSR_TBR_FRESH | 12-03 01:55 | 12-03 08:25 | 0.04783 | 0.04788 | -0.20% | initial_stop |
| NIGHTUSDT | B1_BSR_2BAR | 12-03 06:40 | 12-03 08:20 | 0.04790 | 0.04795 | -0.20% | initial_stop |
| NIGHTUSDT | B4_BSR_SUPER | 12-03 06:40 | 12-03 08:20 | 0.04790 | 0.04795 | -0.20% | initial_stop |
| NIGHTUSDT | B1_BSR_2BAR | 12-03 14:30 | 12-03 18:40 | 0.04548 | 0.05094 | +11.70% | take_profit |
| NIGHTUSDT | B2_BSR_STRONG | 12-03 17:45 | 12-03 19:50 | 0.04869 | 0.05119 | +4.84% | trailing_stop |
| NIGHTUSDT | B1_BSR_2BAR | 12-03 22:15 | 12-03 22:45 | 0.05049 | 0.05036 | -0.56% | time_exit |
| OPGUSDT | B1_BSR_2BAR | 12-03 16:20 | 12-03 18:00 | 0.14010 | 0.13660 | -2.80% | initial_stop |
| OPGUSDT | B2_BSR_STRONG | 12-03 18:25 | 12-03 19:15 | 0.14040 | 0.13689 | -2.80% | initial_stop |
| OPGUSDT | B1_BSR_2BAR | 12-03 22:20 | 12-03 22:35 | 0.13250 | 0.13485 | +1.47% | trailing_stop |
| OPGUSDT | B2_BSR_STRONG | 12-03 22:20 | 12-03 22:35 | 0.13250 | 0.13485 | +1.47% | trailing_stop |
| OPGUSDT | B4_BSR_SUPER | 12-03 22:20 | 12-03 22:35 | 0.13250 | 0.13485 | +1.47% | trailing_stop |
| OPGUSDT | B3_BSR_TBR_FRESH | 12-03 22:40 | 12-03 22:45 | 0.13770 | 0.13784 | -0.20% | initial_stop |