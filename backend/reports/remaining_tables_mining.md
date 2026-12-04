# Kalan Sunucu Tabloları Madenciliği

## 1. `trades` Tablosu — Strateji Bazlı Performans

| Strateji | N | WR% | Ort Net (bps) | Toplam TRY |
| --- | ---: | ---: | ---: | ---: |
| BB_MFI_MEAN_REVERSION | 643 | 71.2% | +47.6 | +2222.5 ₺ |
| GLOBAL_LEAD_LAG | 29 | 51.7% | -43.7 | -354.0 ₺ |
| FISHER_M3_KERNEL_M5_EXACT_PAPER | 296 | 46.6% | -53.1 | -1153.7 ₺ |
| CHAT_PREDICTION | 87 | 40.2% | -63.4 | -1744.4 ₺ |
| PUMP_MONITOR | 327 | 40.4% | -34.5 | -1760.9 ₺ |

## 2. `ma_buy_signals` (4.2k) — 15dk Net Getiri (30 bps Düşülmüş)

| Kural | TF | N | Net>0% | Ort 15dk Net (bps) | Ort Tepe15m% |
| --- | --- | ---: | ---: | ---: | ---: |
| fast_cross_mid | 1h | 240 | 45.4% | -8.4 | 0.00% |
| mid_cross_slow | 5m | 238 | 34.5% | -21.5 | 1.09% |
| fast_cross_mid | 4h | 374 | 43.6% | -22.1 | 0.00% |
| mid_cross_slow | 1h | 150 | 40.0% | -25.0 | 0.00% |
| fast_cross_mid | 5m | 1,333 | 32.9% | -31.0 | 1.18% |
| mid_cross_slow | 1m | 128 | 26.6% | -31.4 | 0.74% |
| fast_cross_mid | 1m | 319 | 30.7% | -34.8 | 0.89% |
| mid_cross_slow | 15m | 102 | 35.3% | -36.4 | 1.01% |
| fast_cross_mid | 15m | 762 | 30.3% | -41.0 | 1.18% |
| mid_cross_slow | 30m | 120 | 32.5% | -44.1 | 0.00% |
| fast_cross_mid | 30m | 456 | 37.9% | -56.5 | 0.00% |

## 3. `macd_monitor_alerts` — 15dk & 30dk Net Getiri (30 bps Düşülmüş)

| Tür (`kind`) | N | 15dk Net>0% | 15dk Net (bps) | 30dk Net (bps) | Ort MFE% |
| --- | ---: | ---: | ---: | ---: | ---: |
| jump | 2 | 0.0% | -308.7 | -410.5 | 2.76% |

## 4. Diğer İzole Paper Defterleri

- `large_move_paper`: N=129, WR=34.9%, Ort=-92.8 bps, Toplam=-1199.6 ₺
- `combined_paper_trades`: N=241, WR=32.8%, Ort=-31.0 bps, Toplam=-342.4 ₺
