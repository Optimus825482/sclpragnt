# Tur 3 — Tepe Kovalamayan (Pullback / Retest / Maker-Limit) Giriş × Kazanan Çıkış OOS Testi

Tarih: 2026-12-01 22:56 UTC | Protokol: Kronolojik %60 Train / %40 OOS Test | Sıfır look-ahead

## Katman 1: Track A — Gerçek İşlemler Üzerinde Tepe-Kovalamayan Giriş × Çıkış (OOS Test)

| Grup | Giriş | Çıkış | Sinyal | n (Dolum%) | Brüt Ort | Net (Taker/Std) | Net (Maker+BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `Track_A_EntryXExit` | `E5_MAKER_LIMIT_DIP_060` | `B2_TRAIL_1.0xATR5m` | 811 | 474 (58%) | +0.059% | -0.241% | **-0.166%** | [-0.376, +0.045] | -0.764% | 31.4% | 0.81 | -1.80% |
| `Track_A_EntryXExit` | `E4_MAKER_LIMIT_DIP_030` | `B2_TRAIL_1.0xATR5m` | 811 | 517 (64%) | +0.043% | -0.257% | **-0.182%** | [-0.372, +0.033] | -0.597% | 33.8% | 0.79 | -1.80% |
| `Track_A_EntryXExit` | `E5_MAKER_LIMIT_DIP_060` | `P3_EARLY_BE_LEADLAG` | 811 | 474 (58%) | +0.010% | -0.290% | **-0.215%** | [-0.405, +0.002] | +0.095% | 57.0% | 0.74 | -2.80% |
| `Track_A_EntryXExit` | `E6_COMBO_SQUEEZE_LIMIT` | `B2_TRAIL_1.0xATR5m` | 811 | 389 (48%) | +0.008% | -0.292% | **-0.217%** | [-0.436, +0.025] | -0.635% | 33.4% | 0.75 | -1.80% |
| `Track_A_EntryXExit` | `E5_MAKER_LIMIT_DIP_060` | `P4_CUSUM_MAKER` | 811 | 474 (58%) | -0.021% | -0.321% | **-0.237%** | [-0.410, -0.058] | +0.095% | 57.6% | 0.71 | -2.80% |
| `Track_A_EntryXExit` | `E3_LOW_ATR_SQUEEZE` | `B2_TRAIL_1.0xATR5m` | 811 | 636 (78%) | +0.040% | -0.360% | **-0.260%** | [-0.390, -0.141] | -0.279% | 36.6% | 0.63 | -1.88% |
| `Track_A_EntryXExit` | `E3_LOW_ATR_SQUEEZE` | `P3_EARLY_BE_LEADLAG` | 811 | 636 (78%) | +0.005% | -0.395% | **-0.295%** | [-0.416, -0.180] | +0.020% | 58.8% | 0.52 | -2.36% |
| `Track_A_EntryXExit` | `E4_MAKER_LIMIT_DIP_030` | `P3_EARLY_BE_LEADLAG` | 811 | 517 (64%) | -0.076% | -0.376% | **-0.301%** | [-0.479, -0.116] | +0.095% | 54.2% | 0.65 | -2.80% |
| `Track_A_EntryXExit` | `E5_MAKER_LIMIT_DIP_060` | `B4_LIVE_SIGNAL_1.2` | 811 | 474 (58%) | -0.077% | -0.377% | **-0.302%** | [-0.509, -0.097] | -1.085% | 29.3% | 0.69 | -1.80% |
| `Track_A_EntryXExit` | `E4_MAKER_LIMIT_DIP_030` | `P4_CUSUM_MAKER` | 811 | 517 (64%) | -0.095% | -0.395% | **-0.310%** | [-0.472, -0.143] | +0.095% | 54.2% | 0.64 | -2.80% |
| `Track_A_EntryXExit` | `E3_LOW_ATR_SQUEEZE` | `P4_CUSUM_MAKER` | 811 | 636 (78%) | -0.020% | -0.420% | **-0.311%** | [-0.415, -0.216] | +0.020% | 58.6% | 0.49 | -2.36% |
| `Track_A_EntryXExit` | `E4_MAKER_LIMIT_DIP_030` | `B4_LIVE_SIGNAL_1.2` | 811 | 517 (64%) | -0.087% | -0.387% | **-0.312%** | [-0.481, -0.125] | -1.087% | 29.8% | 0.67 | -1.80% |
| `Track_A_EntryXExit` | `E0_ALL` | `P3_EARLY_BE_LEADLAG` | 811 | 811 (100%) | -0.014% | -0.414% | **-0.314%** | [-0.434, -0.191] | +0.020% | 57.8% | 0.57 | -2.88% |
| `Track_A_EntryXExit` | `E1_NO_OVEREXT_VWAP` | `P3_EARLY_BE_LEADLAG` | 811 | 610 (75%) | -0.017% | -0.417% | **-0.317%** | [-0.467, -0.162] | +0.020% | 57.7% | 0.57 | -2.88% |
| `Track_A_EntryXExit` | `E0_ALL` | `B2_TRAIL_1.0xATR5m` | 811 | 811 (100%) | -0.022% | -0.422% | **-0.322%** | [-0.447, -0.192] | -0.501% | 33.7% | 0.61 | -1.88% |
| `Track_A_EntryXExit` | `E6_COMBO_SQUEEZE_LIMIT` | `B4_LIVE_SIGNAL_1.2` | 811 | 389 (48%) | -0.109% | -0.409% | **-0.334%** | [-0.536, -0.126] | -1.048% | 29.6% | 0.65 | -1.80% |
| `Track_A_EntryXExit` | `E1_NO_OVEREXT_VWAP` | `B2_TRAIL_1.0xATR5m` | 811 | 610 (75%) | -0.048% | -0.448% | **-0.348%** | [-0.495, -0.193] | -0.535% | 31.8% | 0.59 | -1.88% |
| `Track_A_EntryXExit` | `E0_ALL` | `P4_CUSUM_MAKER` | 811 | 811 (100%) | -0.060% | -0.460% | **-0.350%** | [-0.466, -0.243] | +0.020% | 57.3% | 0.53 | -2.88% |
| `Track_A_EntryXExit` | `E6_COMBO_SQUEEZE_LIMIT` | `P4_CUSUM_MAKER` | 811 | 389 (48%) | -0.145% | -0.445% | **-0.360%** | [-0.545, -0.178] | +0.095% | 53.5% | 0.59 | -2.80% |
| `Track_A_EntryXExit` | `E1_NO_OVEREXT_VWAP` | `P4_CUSUM_MAKER` | 811 | 610 (75%) | -0.075% | -0.475% | **-0.366%** | [-0.501, -0.228] | +0.020% | 57.0% | 0.51 | -2.88% |
| `Track_A_EntryXExit` | `E6_COMBO_SQUEEZE_LIMIT` | `P3_EARLY_BE_LEADLAG` | 811 | 389 (48%) | -0.144% | -0.444% | **-0.369%** | [-0.560, -0.174] | +0.095% | 53.5% | 0.58 | -2.80% |
| `Track_A_EntryXExit` | `E2_COOL_PULLBACK` | `B2_TRAIL_1.0xATR5m` | 811 | 301 (37%) | -0.074% | -0.474% | **-0.374%** | [-0.557, -0.167] | -0.553% | 31.6% | 0.56 | -1.88% |
| `Track_A_EntryXExit` | `E2_COOL_PULLBACK` | `P4_CUSUM_MAKER` | 811 | 301 (37%) | -0.086% | -0.486% | **-0.377%** | [-0.552, -0.204] | +0.020% | 55.1% | 0.49 | -2.88% |
| `Track_A_EntryXExit` | `E2_COOL_PULLBACK` | `P3_EARLY_BE_LEADLAG` | 811 | 301 (37%) | -0.099% | -0.499% | **-0.399%** | [-0.587, -0.204] | +0.020% | 55.1% | 0.46 | -2.88% |
| `Track_A_EntryXExit` | `E3_LOW_ATR_SQUEEZE` | `B4_LIVE_SIGNAL_1.2` | 811 | 636 (78%) | -0.104% | -0.504% | **-0.404%** | [-0.530, -0.280] | -0.847% | 29.9% | 0.54 | -1.88% |
| `Track_A_EntryXExit` | `E0_ALL` | `B4_LIVE_SIGNAL_1.2` | 811 | 811 (100%) | -0.147% | -0.547% | **-0.447%** | [-0.569, -0.330] | -1.014% | 28.4% | 0.53 | -1.88% |
| `Track_A_EntryXExit` | `E2_COOL_PULLBACK` | `B4_LIVE_SIGNAL_1.2` | 811 | 301 (37%) | -0.151% | -0.551% | **-0.451%** | [-0.649, -0.231] | -1.111% | 27.2% | 0.54 | -1.88% |
| `Track_A_EntryXExit` | `E1_NO_OVEREXT_VWAP` | `B4_LIVE_SIGNAL_1.2` | 811 | 610 (75%) | -0.168% | -0.568% | **-0.468%** | [-0.591, -0.308] | -1.043% | 28.2% | 0.51 | -1.88% |

## Katman 2A: Track B (HFT 6 Sembol) — Pullback/Retest/Maker-Limit × Çıkış (OOS Test)

| Grup | Giriş | Çıkış | Sinyal | n (Dolum%) | Brüt Ort | Net (Taker/Std) | Net (Maker+BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `Track_B_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `P4C_EDGE_GATED` | 551 | 353 (64%) | -0.027% | -0.427% | **-0.320%** | [-0.478, -0.143] | -1.599% | 43.9% | 0.64 | -1.94% |
| `Track_B_EntryXExit` | `S0_BREAKOUT_CHASE` | `P4C_EDGE_GATED` | 551 | 551 (100%) | -0.062% | -0.462% | **-0.357%** | [-0.476, -0.224] | -1.599% | 42.6% | 0.60 | -1.88% |
| `Track_B_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `B2_TRAIL_1.0xATR5m` | 551 | 353 (64%) | -0.080% | -0.480% | **-0.380%** | [-0.514, -0.244] | -0.271% | 36.0% | 0.47 | -1.90% |
| `Track_B_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `P4C_EDGE_GATED` | 551 | 267 (48%) | -0.165% | -0.465% | **-0.384%** | [-0.564, -0.215] | -1.524% | 37.8% | 0.57 | -1.79% |
| `Track_B_EntryXExit` | `S0_BREAKOUT_CHASE` | `B2_TRAIL_1.0xATR5m` | 551 | 551 (100%) | -0.096% | -0.496% | **-0.396%** | [-0.503, -0.282] | -0.281% | 36.7% | 0.44 | -1.90% |
| `Track_B_EntryXExit` | `S0_BREAKOUT_CHASE` | `B4_LIVE_SIGNAL_1.2` | 551 | 551 (100%) | -0.096% | -0.496% | **-0.396%** | [-0.517, -0.243] | -0.962% | 31.4% | 0.55 | -1.90% |
| `Track_B_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `B4_LIVE_SIGNAL_1.2` | 551 | 353 (64%) | -0.133% | -0.533% | **-0.433%** | [-0.579, -0.265] | -0.944% | 30.0% | 0.52 | -1.90% |
| `Track_B_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `B2_TRAIL_1.0xATR5m` | 551 | 267 (48%) | -0.220% | -0.520% | **-0.445%** | [-0.586, -0.293] | -0.288% | 35.6% | 0.39 | -1.82% |
| `Track_B_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `B4_LIVE_SIGNAL_1.2` | 551 | 267 (48%) | -0.261% | -0.561% | **-0.486%** | [-0.658, -0.304] | -0.994% | 28.1% | 0.45 | -1.82% |

## Katman 2B: Track C (Global Lead-Lag 10 Sembol) — Pullback/Retest/Maker-Limit × Çıkış (OOS Test)

| Grup | Giriş | Çıkış | Sinyal | n (Dolum%) | Brüt Ort | Net (Taker/Std) | Net (Maker+BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `Track_C_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `P3_EARLY_BE_LEADLAG` | 222 | 132 (59%) | -0.047% | -0.347% | **-0.272%** | [-0.566, +0.040] | +0.008% | 50.8% | 0.64 | -2.82% |
| `Track_C_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `P4_CUSUM_MAKER` | 222 | 132 (59%) | -0.109% | -0.409% | **-0.327%** | [-0.602, -0.045] | +0.008% | 50.8% | 0.57 | -2.82% |
| `Track_C_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `B2_TRAIL_1.0xATR5m` | 222 | 169 (76%) | -0.089% | -0.489% | **-0.389%** | [-0.635, -0.087] | -0.595% | 32.5% | 0.55 | -2.02% |
| `Track_C_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `B2_TRAIL_1.0xATR5m` | 222 | 132 (59%) | -0.253% | -0.553% | **-0.478%** | [-0.751, -0.192] | -0.414% | 29.5% | 0.44 | -1.91% |
| `Track_C_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `P3_EARLY_BE_LEADLAG` | 222 | 169 (76%) | -0.181% | -0.581% | **-0.481%** | [-0.702, -0.223] | -0.067% | 34.3% | 0.42 | -2.76% |
| `Track_C_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `P4_CUSUM_MAKER` | 222 | 169 (76%) | -0.189% | -0.589% | **-0.482%** | [-0.702, -0.231] | -0.067% | 36.7% | 0.41 | -2.76% |
| `Track_C_EntryXExit` | `S1_PULLBACK_RETEST_CONFIRM` | `B4_LIVE_SIGNAL_1.2` | 222 | 169 (76%) | -0.215% | -0.615% | **-0.515%** | [-0.799, -0.168] | -1.226% | 26.6% | 0.51 | -2.00% |
| `Track_C_EntryXExit` | `S0_BREAKOUT_CHASE` | `P4_CUSUM_MAKER` | 222 | 222 (100%) | -0.238% | -0.638% | **-0.531%** | [-0.720, -0.326] | -0.126% | 32.9% | 0.38 | -2.76% |
| `Track_C_EntryXExit` | `S0_BREAKOUT_CHASE` | `P3_EARLY_BE_LEADLAG` | 222 | 222 (100%) | -0.240% | -0.640% | **-0.540%** | [-0.732, -0.339] | -0.126% | 32.4% | 0.37 | -2.76% |
| `Track_C_EntryXExit` | `S0_BREAKOUT_CHASE` | `B2_TRAIL_1.0xATR5m` | 222 | 222 (100%) | -0.246% | -0.646% | **-0.546%** | [-0.774, -0.296] | -0.726% | 31.5% | 0.41 | -2.02% |
| `Track_C_EntryXExit` | `S2_LIMIT_RETEST_MAKER` | `B4_LIVE_SIGNAL_1.2` | 222 | 132 (59%) | -0.378% | -0.678% | **-0.603%** | [-0.832, -0.363] | -1.004% | 28.8% | 0.37 | -1.95% |
| `Track_C_EntryXExit` | `S0_BREAKOUT_CHASE` | `B4_LIVE_SIGNAL_1.2` | 222 | 222 (100%) | -0.337% | -0.737% | **-0.637%** | [-0.886, -0.348] | -1.315% | 20.7% | 0.41 | -2.02% |

## Walk-Forward (3-Fold) ve Top-2 Sembol Hariç Dayanıklılık Kontrolü

| Grup | Giriş | Çıkış | Sinyal | n (Dolum%) | Brüt Ort | Net (Taker/Std) | Net (Maker+BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `WF_Fold3_A` | `E4_MAKER_LIMIT_DIP_030` | `B2_TRAIL_1.0xATR5m` | 676 | 421 (62%) | +0.002% | -0.298% | **-0.223%** | [-0.415, +0.002] | -0.591% | 33.0% | 0.74 | -1.80% |
| `WF_Fold3_A` | `E5_MAKER_LIMIT_DIP_060` | `B2_TRAIL_1.0xATR5m` | 676 | 389 (58%) | -0.016% | -0.316% | **-0.241%** | [-0.448, -0.002] | -0.725% | 30.6% | 0.72 | -1.80% |
| `Check_Top2_Excluded_A` | `E5_MAKER_LIMIT_DIP_060` | `B2_TRAIL_1.0xATR5m` | 811 | 453 (56%) | -0.041% | -0.341% | **-0.266%** | [-0.463, -0.053] | -0.807% | 30.5% | 0.70 | -1.80% |
| `Check_Top2_Excluded_A` | `E4_MAKER_LIMIT_DIP_030` | `B2_TRAIL_1.0xATR5m` | 811 | 497 (61%) | -0.044% | -0.344% | **-0.269%** | [-0.442, -0.070] | -0.635% | 33.2% | 0.69 | -1.80% |
| `WF_Fold1_A` | `E5_MAKER_LIMIT_DIP_060` | `B2_TRAIL_1.0xATR5m` | 675 | 496 (73%) | -0.096% | -0.396% | **-0.321%** | [-0.539, -0.100] | -1.564% | 25.4% | 0.70 | -1.80% |
| `WF_Fold2_A` | `E5_MAKER_LIMIT_DIP_060` | `B2_TRAIL_1.0xATR5m` | 676 | 461 (68%) | -0.118% | -0.418% | **-0.343%** | [-0.536, -0.119] | -1.048% | 30.8% | 0.65 | -1.80% |
| `WF_Fold1_A` | `E4_MAKER_LIMIT_DIP_030` | `B2_TRAIL_1.0xATR5m` | 675 | 531 (79%) | -0.157% | -0.457% | **-0.382%** | [-0.568, -0.185] | -1.527% | 26.0% | 0.65 | -1.80% |
| `WF_Fold2_A` | `E4_MAKER_LIMIT_DIP_030` | `B2_TRAIL_1.0xATR5m` | 676 | 503 (74%) | -0.209% | -0.509% | **-0.434%** | [-0.597, -0.256] | -0.838% | 31.4% | 0.54 | -1.80% |
