# M5 Squeeze Hibrit & Dinamik Lider Evren (Top %20) 30 Günlük IS/OOS Raporu

- **Veri:** Binance TR Public 5m, 42 sembol, `2026-11-03 → 2026-12-03` (Split: `2026-11-21 21:24 TRT`)
- **Sıfır Look-Ahead:** Bar `i` kapanış sinyali → Bar `i+1` açılış girişi; aynı barda önce STOP.

## Bölüm A — M5 Squeeze + RS_BTC / TBR Hibriti × Uzun Runner Çıkışlar

| Giriş | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| H0_M5_BASE | C2_RUNNER_12PCT | 337 | -37.6 | 252 | 37.7% | -8.7 | -18.7 | +11.3 | 0.89 | 49.1% |
| H2_M5_TBR | C2_RUNNER_12PCT | 182 | -46.4 | 148 | 38.5% | -8.8 | -18.8 | +11.2 | 0.89 | 36.1% |
| H3_M5_RS_TBR | C2_RUNNER_12PCT | 171 | -48.5 | 135 | 37.8% | -10.5 | -20.5 | +9.5 | 0.87 | 34.2% |
| H1_M5_RS_POS | C2_RUNNER_12PCT | 315 | -44.2 | 231 | 38.1% | -10.6 | -20.6 | +9.4 | 0.87 | 46.5% |
| H0_M5_BASE | C1_RUNNER_8PCT | 353 | -42.6 | 260 | 38.1% | -16.6 | -26.6 | +3.4 | 0.79 | 46.5% |
| H2_M5_TBR | C1_RUNNER_8PCT | 190 | -53.6 | 151 | 38.4% | -17.9 | -27.9 | +2.1 | 0.77 | 35.4% |
| H1_M5_RS_POS | C1_RUNNER_8PCT | 328 | -48.1 | 238 | 37.8% | -19.2 | -29.2 | +0.8 | 0.76 | 44.8% |
| H3_M5_RS_TBR | C1_RUNNER_8PCT | 177 | -57.2 | 138 | 37.0% | -20.1 | -30.1 | -0.1 | 0.74 | 34.5% |
| H0_M5_BASE | C0_ORIG_4PCT | 365 | -35.9 | 271 | 50.6% | -22.0 | -32.0 | -2.0 | 0.70 | 53.2% |
| H2_M5_TBR | C0_ORIG_4PCT | 191 | -47.6 | 158 | 49.4% | -24.5 | -34.5 | -4.5 | 0.66 | 37.0% |
| H1_M5_RS_POS | C0_ORIG_4PCT | 338 | -40.9 | 247 | 49.0% | -25.9 | -35.9 | -5.9 | 0.65 | 52.9% |
| H3_M5_RS_TBR | C0_ORIG_4PCT | 178 | -51.1 | 143 | 49.0% | -26.3 | -36.3 | -6.3 | 0.64 | 33.3% |

## Bölüm B — Tüm Evren (41 Sembol) vs Dinamik Top %20 Lider Evren (8 Sembol)

- **Lider Kuralı:** Her saat başı son 24s `rank(RS_24h)*0.65 + rank(TBR_24h)*0.35` en iyi 8 sembol.
- **NIGHTTRY Liderlik İstatistiği:** 273/696 saat (%39.2) Top %20 içinde | `12-03 15:00–16:00` öncesi lider evrende miydi? **HAYIR**

| Strateji × Çıkış | Evren | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS PF | MaxDD% |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| H0_M5_BASE × C0_ORIG_4PCT | Tüm (41) | 365 | -35.9 | 271 | 50.6% | -22.0 | — | 0.70 | 53.2% |
| H0_M5_BASE × C0_ORIG_4PCT | Top %20 (8) | 95 | -24.3 | 77 | 45.5% | -38.4 | -48.4 | 0.54 | 32.7% |
| H0_M5_BASE × C1_RUNNER_8PCT | Tüm (41) | 353 | -42.6 | 260 | 38.1% | -16.6 | — | 0.79 | 46.5% |
| H0_M5_BASE × C1_RUNNER_8PCT | Top %20 (8) | 93 | -31.4 | 74 | 32.4% | -38.9 | -48.9 | 0.57 | 31.1% |
| S3_STAIRCASE_VOL × E1_SMA_TRAIL | Tüm (41) | 272 | -34.5 | 167 | 38.3% | -2.5 | — | 0.97 | 34.3% |
| S3_STAIRCASE_VOL × E1_SMA_TRAIL | Top %20 (8) | 78 | -31.9 | 38 | 42.1% | -9.9 | -19.9 | 0.89 | 16.3% |
| M2_RS_BTC_LEADER × X2_STAIRCASE_TRAIL | Tüm (41) | 193 | -33.1 | 145 | 37.9% | -7.3 | — | 0.93 | 45.0% |
| M2_RS_BTC_LEADER × X2_STAIRCASE_TRAIL | Top %20 (8) | 66 | -57.0 | 46 | 37.0% | -39.5 | -49.5 | 0.61 | 23.0% |