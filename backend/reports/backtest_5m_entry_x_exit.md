# Tur 4 — 5 Dakikalık (5m) Yapısal Giriş × Dinamik Çıkış OOS & Walk-Forward Testi

Tarih: 2026-12-01 23:09 UTC | Evren: 40 TRY sembolü (90 gün, 5m) | Ufuk: 6 saat (72 bar)

## OOS Test Sonuçları (%60 Train / %40 OOS Test)

| Giriş Arketipi | Çıkış Politikası | n | Brüt Ort | Net (BNB'siz) | Net (BNB) | %95 CI (BNB) | Medyan | Kazanma | PF | `p05` | Maker Dolum |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 1395 | +0.007% | -0.390% | **-0.291%** | [-0.357, -0.227] | -0.905% | 34.0% | 0.56 | -1.34% | 37.2% (35/94) |
| `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 1395 | +0.006% | -0.394% | **-0.294%** | [-0.360, -0.227] | -0.905% | 34.0% | 0.56 | -1.34% | - |
| `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 1395 | +0.006% | -0.394% | **-0.294%** | [-0.360, -0.227] | -0.905% | 34.0% | 0.56 | -1.34% | - |
| `E5M_PULLBACK_MAKER_LIMIT` | `X4_HYBRID_CUSUM_MAKER` | 1070 | -0.094% | -0.391% | **-0.317%** | [-0.418, -0.210] | -0.830% | 37.3% | 0.60 | -2.45% | 51.6% (32/62) |
| `E5M_VOL_SQUEEZE_BREAK` | `X1_TRAIL_1.5xATR` | 1395 | -0.022% | -0.422% | **-0.322%** | [-0.377, -0.267] | -0.522% | 26.7% | 0.44 | -1.33% | - |
| `E5M_PULLBACK_MAKER_LIMIT` | `X2_ELASTIC_RATCHET` | 1070 | -0.103% | -0.403% | **-0.328%** | [-0.428, -0.222] | -0.830% | 37.3% | 0.59 | -2.45% | - |
| `E5M_PULLBACK_MAKER_LIMIT` | `X3_ELASTIC_OI` | 1070 | -0.103% | -0.403% | **-0.328%** | [-0.428, -0.222] | -0.830% | 37.3% | 0.59 | -2.45% | - |
| `E5M_PULLBACK_MAKER_LIMIT` | `X1_TRAIL_1.5xATR` | 1070 | -0.119% | -0.419% | **-0.344%** | [-0.432, -0.256] | -0.487% | 30.0% | 0.51 | -2.38% | - |
| `E5M_BREAKOUT_RETEST` | `X1_TRAIL_1.5xATR` | 2162 | -0.059% | -0.459% | **-0.359%** | [-0.412, -0.301] | -0.611% | 25.6% | 0.47 | -1.83% | - |
| `E5M_VOL_SQUEEZE_BREAK` | `X0_FIXED_SLTP_5M` | 1395 | -0.087% | -0.451% | **-0.360%** | [-0.423, -0.301] | -1.009% | 37.1% | 0.52 | -1.66% | 100.0% (503/503) |
| `E5M_PULLBACK_MAKER_LIMIT` | `X0_FIXED_SLTP_5M` | 1070 | -0.169% | -0.437% | **-0.370%** | [-0.494, -0.239] | -0.934% | 32.9% | 0.65 | -3.68% | 100.0% (341/341) |
| `E5M_BREAKOUT_RETEST` | `X0_FIXED_SLTP_5M` | 2162 | -0.106% | -0.472% | **-0.381%** | [-0.445, -0.312] | -1.009% | 34.7% | 0.58 | -2.48% | 100.0% (738/738) |
| `E5M_BREAKOUT_RETEST` | `X2_ELASTIC_RATCHET` | 2162 | -0.089% | -0.489% | **-0.389%** | [-0.446, -0.322] | -0.905% | 33.2% | 0.49 | -1.88% | - |
| `E5M_BREAKOUT_RETEST` | `X3_ELASTIC_OI` | 2162 | -0.089% | -0.489% | **-0.389%** | [-0.446, -0.322] | -0.905% | 33.2% | 0.49 | -1.88% | - |
| `E5M_BREAKOUT_RETEST` | `X4_HYBRID_CUSUM_MAKER` | 2162 | -0.094% | -0.491% | **-0.391%** | [-0.449, -0.327] | -0.905% | 33.2% | 0.49 | -1.88% | 48.8% (62/127) |
| `E5M_TREND_PULLBACK` | `X0_FIXED_SLTP_5M` | 1360 | -0.119% | -0.486% | **-0.395%** | [-0.499, -0.267] | -1.009% | 33.8% | 0.64 | -3.56% | 100.0% (447/447) |
| `E5M_TREND_PULLBACK` | `X2_ELASTIC_RATCHET` | 1360 | -0.124% | -0.524% | **-0.424%** | [-0.507, -0.334] | -0.905% | 36.4% | 0.50 | -2.55% | - |
| `E5M_TREND_PULLBACK` | `X3_ELASTIC_OI` | 1360 | -0.124% | -0.524% | **-0.424%** | [-0.507, -0.334] | -0.905% | 36.4% | 0.50 | -2.55% | - |
| `E5M_TREND_PULLBACK` | `X4_HYBRID_CUSUM_MAKER` | 1360 | -0.127% | -0.525% | **-0.425%** | [-0.508, -0.338] | -0.905% | 36.4% | 0.50 | -2.55% | 42.7% (35/82) |
| `E5M_TREND_PULLBACK` | `X1_TRAIL_1.5xATR` | 1360 | -0.140% | -0.540% | **-0.440%** | [-0.511, -0.356] | -0.599% | 26.5% | 0.43 | -2.55% | - |

## En İyi 3 Aday — Walk-Forward, Top-2 Hariç ve BTC Rejim Kontrolü

| Kontrol | Giriş | Çıkış | n | Brüt Ort | Net (BNB) | %95 CI (BNB) | Kazanma | PF |
|---|---|---|---:|---:|---:|---|---:|---:|
| `Top1_NoTop2` | `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 1335 | -0.018% | **-0.316%** | [-0.385, -0.248] | 33.3% | 0.53 |
| `Top1_BTC_UP` | `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 720 | +0.040% | **-0.258%** | [-0.357, -0.159] | 34.7% | 0.60 |
| `Top1_BTC_DOWN` | `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 675 | -0.028% | **-0.326%** | [-0.421, -0.230] | 33.2% | 0.53 |
| `Top1_WF_Fold1` | `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 1162 | -0.037% | **-0.336%** | [-0.415, -0.257] | 32.8% | 0.51 |
| `Top1_WF_Fold2` | `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 1162 | -0.055% | **-0.353%** | [-0.431, -0.277] | 34.6% | 0.51 |
| `Top1_WF_Fold3` | `E5M_VOL_SQUEEZE_BREAK` | `X4_HYBRID_CUSUM_MAKER` | 1163 | -0.008% | **-0.306%** | [-0.375, -0.237] | 33.5% | 0.54 |
| `Top2_NoTop2` | `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 1335 | -0.016% | **-0.316%** | [-0.385, -0.248] | 33.3% | 0.53 |
| `Top2_BTC_UP` | `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 720 | +0.037% | **-0.263%** | [-0.363, -0.164] | 34.7% | 0.59 |
| `Top2_BTC_DOWN` | `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 675 | -0.027% | **-0.327%** | [-0.424, -0.229] | 33.2% | 0.53 |
| `Top2_WF_Fold1` | `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 1162 | -0.033% | **-0.333%** | [-0.413, -0.254] | 32.8% | 0.52 |
| `Top2_WF_Fold2` | `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 1162 | -0.046% | **-0.346%** | [-0.425, -0.266] | 34.6% | 0.52 |
| `Top2_WF_Fold3` | `E5M_VOL_SQUEEZE_BREAK` | `X2_ELASTIC_RATCHET` | 1163 | -0.006% | **-0.306%** | [-0.376, -0.238] | 33.5% | 0.54 |
| `Top3_NoTop2` | `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 1335 | -0.016% | **-0.316%** | [-0.385, -0.248] | 33.3% | 0.53 |
| `Top3_BTC_UP` | `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 720 | +0.037% | **-0.263%** | [-0.363, -0.164] | 34.7% | 0.59 |
| `Top3_BTC_DOWN` | `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 675 | -0.027% | **-0.327%** | [-0.424, -0.229] | 33.2% | 0.53 |
| `Top3_WF_Fold1` | `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 1162 | -0.033% | **-0.333%** | [-0.413, -0.254] | 32.8% | 0.52 |
| `Top3_WF_Fold2` | `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 1162 | -0.046% | **-0.346%** | [-0.425, -0.266] | 34.6% | 0.52 |
| `Top3_WF_Fold3` | `E5M_VOL_SQUEEZE_BREAK` | `X3_ELASTIC_OI` | 1163 | -0.006% | **-0.306%** | [-0.376, -0.238] | 33.5% | 0.54 |
