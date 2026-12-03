# NIGHTTRY 'Staircase Ignition' (Merdiven Rallisi Erken Tespit) 5m IS/OOS Backtest Raporu

- **Veri Kaynağı:** Binance TR Public REST 5m mumlar, 42 sembol (en aktif 40 TRY + NIGHTTRY + TRUMPTRY + BTCTRY)
- **Pencere:** 2026-11-03 20:15 TRT → 2026-12-03 20:05 TRT
- **IS / OOS Bölümü (%60 / %40):** Split = 2026-11-21 20:09 TRT
- **Giriş:** Bar `i` kapanış sinyali → Bar `i+1` açılışı (`o[i+1]`), sıfır look-ahead
- **Maliyet:** Baz Taker = 30 bps (komisyon + slippage), Stres = 40 bps

## In-Sample (%60) & Out-of-Sample (%40) Karşılaştırması

| Varyant | Çıkış | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS PF | MaxDD% | Ort. Tutma |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| S3_STAIRCASE_VOL | E1_SMA_TRAIL | 273 | -34.5 | 167 | 38.3% | -2.5 | -12.5 | 0.97 | 34.3% | 220 dk |
| S3_STAIRCASE_VOL | E2_WIDE_RUNNER | 261 | -55.7 | 161 | 46.0% | -12.2 | -22.2 | 0.88 | 45.4% | 295 dk |
| S2_STAIRCASE_EARLY | E1_SMA_TRAIL | 424 | -41.3 | 295 | 35.6% | -17.1 | -27.1 | 0.80 | 63.9% | 214 dk |
| S1_IGNITION_BASE | E1_SMA_TRAIL | 461 | -38.3 | 360 | 34.2% | -29.6 | -39.6 | 0.69 | 77.7% | 188 dk |
| S2_STAIRCASE_EARLY | E2_WIDE_RUNNER | 398 | -63.8 | 280 | 45.0% | -32.2 | -42.2 | 0.70 | 73.1% | 299 dk |
| S1_IGNITION_BASE | E2_WIDE_RUNNER | 433 | -62.1 | 343 | 42.9% | -40.5 | -50.5 | 0.66 | 83.4% | 259 dk |

## OOS BTC Rejim Kırılımı ve Çıkış Nedenleri (30 bps)

| Varyant | Çıkış | BTC_UP N | BTC_UP Net | BTC_DOWN N | BTC_DOWN Net | Çıkış Dağılımı |
|---|---|---:|---:|---:|---:|---|
| S1_IGNITION_BASE | E1_SMA_TRAIL | 263 | -29.5 | 97 | -29.9 | initial_stop:168, take_profit:5, time_exit:112, trailing_stop:75 |
| S1_IGNITION_BASE | E2_WIDE_RUNNER | 253 | -52.3 | 90 | -7.6 | initial_stop:116, take_profit:2, time_exit:122, trailing_stop:103 |
| S2_STAIRCASE_EARLY | E1_SMA_TRAIL | 215 | -9.2 | 80 | -38.3 | initial_stop:126, take_profit:4, time_exit:106, trailing_stop:59 |
| S2_STAIRCASE_EARLY | E2_WIDE_RUNNER | 205 | -34.2 | 75 | -26.6 | initial_stop:78, time_exit:115, trailing_stop:87 |
| S3_STAIRCASE_VOL | E1_SMA_TRAIL | 126 | +12.6 | 41 | -49.0 | initial_stop:67, take_profit:4, time_exit:62, trailing_stop:34 |
| S3_STAIRCASE_VOL | E2_WIDE_RUNNER | 122 | -3.8 | 39 | -38.8 | initial_stop:41, time_exit:62, trailing_stop:58 |

## NIGHTTRY Özel İşlem Geçmişi (Son 30 Gün)

### S1_IGNITION_BASE × E1_SMA_TRAIL (N=18, WR=55.6%, Net 30bps=+68.9 bps)

| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |
|---|---|---:|---:|---:|---:|---|
| 11-04 18:10 | 11-04 21:50 | 2.2170 | 2.1607 | -2.84% | 225 dk | initial_stop |
| 11-11 11:25 | 11-11 13:35 | 2.2110 | 2.3118 | +4.26% | 135 dk | trailing_stop |
| 11-12 14:10 | 11-12 16:00 | 2.3690 | 2.3335 | -1.80% | 115 dk | initial_stop |
| 11-13 15:35 | 11-13 17:25 | 2.2410 | 2.2753 | +1.23% | 115 dk | trailing_stop |
| 11-13 19:25 | 11-13 21:10 | 2.2860 | 2.3157 | +1.00% | 110 dk | trailing_stop |
| 11-14 12:35 | 11-14 15:05 | 2.3880 | 2.4507 | +2.32% | 155 dk | trailing_stop |
| 11-15 12:15 | 11-15 17:05 | 2.5790 | 2.5068 | -3.10% | 295 dk | initial_stop |
| 11-17 01:10 | 11-17 02:30 | 2.3070 | 2.3857 | +3.11% | 85 dk | trailing_stop |
| 11-19 02:55 | 11-19 04:20 | 2.2970 | 2.2562 | -2.08% | 90 dk | initial_stop |
| 11-20 05:10 | 11-20 08:00 | 2.2850 | 2.2412 | -2.22% | 175 dk | initial_stop |
| 11-21 15:45 | 11-21 17:10 | 2.1040 | 2.1443 | +1.62% | 90 dk | trailing_stop |
| 11-22 13:35 | 11-22 14:50 | 2.3220 | 2.4024 | +3.16% | 80 dk | trailing_stop |
| 11-24 08:35 | 11-24 11:05 | 2.5080 | 2.4499 | -2.61% | 155 dk | initial_stop |
| 11-26 12:25 | 11-26 13:20 | 2.4830 | 2.4880 | -0.10% | 60 dk | initial_stop |
| 11-27 07:30 | 11-27 09:50 | 2.4900 | 2.5275 | +1.21% | 145 dk | trailing_stop |
| 11-28 10:45 | 11-28 12:35 | 2.5660 | 2.6595 | +3.34% | 115 dk | trailing_stop |
| 12-01 08:55 | 12-01 10:35 | 2.6620 | 2.6221 | -1.80% | 105 dk | initial_stop |
| 12-03 17:05 | 12-03 18:50 | 2.4320 | 2.6266 | +7.70% | 110 dk | take_profit |

### S1_IGNITION_BASE × E2_WIDE_RUNNER (N=18, WR=55.6%, Net 30bps=+32.7 bps)

| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |
|---|---|---:|---:|---:|---:|---|
| 11-04 18:10 | 11-04 21:50 | 2.2170 | 2.1616 | -2.80% | 225 dk | initial_stop |
| 11-11 11:25 | 11-11 13:35 | 2.2110 | 2.3048 | +3.94% | 135 dk | trailing_stop |
| 11-12 14:10 | 11-12 16:55 | 2.3690 | 2.3098 | -2.80% | 170 dk | initial_stop |
| 11-13 15:35 | 11-13 17:35 | 2.2410 | 2.2684 | +0.92% | 125 dk | trailing_stop |
| 11-13 19:25 | 11-14 02:10 | 2.2860 | 2.3450 | +2.28% | 410 dk | trailing_stop |
| 11-14 12:35 | 11-14 15:05 | 2.3880 | 2.4432 | +2.01% | 155 dk | trailing_stop |
| 11-15 12:15 | 11-15 17:05 | 2.5790 | 2.5145 | -2.80% | 295 dk | initial_stop |
| 11-17 01:10 | 11-17 02:40 | 2.3070 | 2.3784 | +2.80% | 95 dk | trailing_stop |
| 11-19 02:55 | 11-19 09:00 | 2.2970 | 2.2396 | -2.80% | 370 dk | initial_stop |
| 11-20 05:10 | 11-20 08:00 | 2.2850 | 2.2279 | -2.80% | 175 dk | initial_stop |
| 11-21 15:45 | 11-21 17:15 | 2.1040 | 2.1378 | +1.31% | 95 dk | trailing_stop |
| 11-22 13:35 | 11-22 14:50 | 2.3220 | 2.3951 | +2.85% | 80 dk | trailing_stop |
| 11-24 08:35 | 11-24 11:45 | 2.5080 | 2.4453 | -2.80% | 195 dk | initial_stop |
| 11-26 12:25 | 11-26 15:10 | 2.4830 | 2.4209 | -2.80% | 170 dk | initial_stop |
| 11-27 07:30 | 11-27 10:40 | 2.4900 | 2.5198 | +0.90% | 195 dk | trailing_stop |
| 11-28 10:45 | 11-28 12:35 | 2.5660 | 2.6514 | +3.03% | 115 dk | trailing_stop |
| 12-01 08:55 | 12-01 16:50 | 2.6620 | 2.6430 | -1.01% | 480 dk | time_exit |
| 12-03 17:05 | 12-03 20:00 | 2.4320 | 2.5964 | +6.46% | 180 dk | trailing_stop |

### S2_STAIRCASE_EARLY × E1_SMA_TRAIL (N=17, WR=58.8%, Net 30bps=+96.4 bps)

| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |
|---|---|---:|---:|---:|---:|---|
| 11-04 18:15 | 11-04 21:50 | 2.2290 | 2.1666 | -3.10% | 220 dk | initial_stop |
| 11-11 11:25 | 11-11 13:35 | 2.2110 | 2.3118 | +4.26% | 135 dk | trailing_stop |
| 11-12 14:10 | 11-12 16:00 | 2.3690 | 2.3335 | -1.80% | 115 dk | initial_stop |
| 11-13 15:35 | 11-13 17:25 | 2.2410 | 2.2753 | +1.23% | 115 dk | trailing_stop |
| 11-13 19:30 | 11-14 01:25 | 2.2990 | 2.3550 | +2.14% | 360 dk | time_exit |
| 11-14 12:35 | 11-14 15:05 | 2.3880 | 2.4507 | +2.32% | 155 dk | trailing_stop |
| 11-17 01:10 | 11-17 02:30 | 2.3070 | 2.3857 | +3.11% | 85 dk | trailing_stop |
| 11-19 02:55 | 11-19 04:20 | 2.2970 | 2.2562 | -2.08% | 90 dk | initial_stop |
| 11-20 05:10 | 11-20 08:00 | 2.2850 | 2.2412 | -2.22% | 175 dk | initial_stop |
| 11-21 15:45 | 11-21 17:10 | 2.1040 | 2.1443 | +1.62% | 90 dk | trailing_stop |
| 11-22 13:35 | 11-22 14:50 | 2.3220 | 2.4024 | +3.16% | 80 dk | trailing_stop |
| 11-24 08:35 | 11-24 11:05 | 2.5080 | 2.4499 | -2.61% | 155 dk | initial_stop |
| 11-26 12:25 | 11-26 13:20 | 2.4830 | 2.4880 | -0.10% | 60 dk | initial_stop |
| 11-27 07:30 | 11-27 09:50 | 2.4900 | 2.5275 | +1.21% | 145 dk | trailing_stop |
| 11-28 10:45 | 11-28 12:35 | 2.5660 | 2.6595 | +3.34% | 115 dk | trailing_stop |
| 12-01 08:55 | 12-01 10:35 | 2.6620 | 2.6221 | -1.80% | 105 dk | initial_stop |
| 12-03 17:05 | 12-03 18:50 | 2.4320 | 2.6266 | +7.70% | 110 dk | take_profit |

### S2_STAIRCASE_EARLY × E2_WIDE_RUNNER (N=17, WR=58.8%, Net 30bps=+47.6 bps)

| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |
|---|---|---:|---:|---:|---:|---|
| 11-04 18:15 | 11-04 20:10 | 2.2290 | 2.1733 | -2.80% | 120 dk | initial_stop |
| 11-11 11:25 | 11-11 13:35 | 2.2110 | 2.3048 | +3.94% | 135 dk | trailing_stop |
| 11-12 14:10 | 11-12 16:55 | 2.3690 | 2.3098 | -2.80% | 170 dk | initial_stop |
| 11-13 15:35 | 11-13 17:35 | 2.2410 | 2.2684 | +0.92% | 125 dk | trailing_stop |
| 11-13 19:30 | 11-14 02:10 | 2.2990 | 2.3450 | +1.70% | 405 dk | trailing_stop |
| 11-14 12:35 | 11-14 15:05 | 2.3880 | 2.4432 | +2.01% | 155 dk | trailing_stop |
| 11-17 01:10 | 11-17 02:40 | 2.3070 | 2.3784 | +2.80% | 95 dk | trailing_stop |
| 11-19 02:55 | 11-19 09:00 | 2.2970 | 2.2396 | -2.80% | 370 dk | initial_stop |
| 11-20 05:10 | 11-20 08:00 | 2.2850 | 2.2279 | -2.80% | 175 dk | initial_stop |
| 11-21 15:45 | 11-21 17:15 | 2.1040 | 2.1378 | +1.31% | 95 dk | trailing_stop |
| 11-22 13:35 | 11-22 14:50 | 2.3220 | 2.3951 | +2.85% | 80 dk | trailing_stop |
| 11-24 08:35 | 11-24 11:45 | 2.5080 | 2.4453 | -2.80% | 195 dk | initial_stop |
| 11-26 12:25 | 11-26 15:10 | 2.4830 | 2.4209 | -2.80% | 170 dk | initial_stop |
| 11-27 07:30 | 11-27 10:40 | 2.4900 | 2.5198 | +0.90% | 195 dk | trailing_stop |
| 11-28 10:45 | 11-28 12:35 | 2.5660 | 2.6514 | +3.03% | 115 dk | trailing_stop |
| 12-01 08:55 | 12-01 16:50 | 2.6620 | 2.6430 | -1.01% | 480 dk | time_exit |
| 12-03 17:05 | 12-03 20:00 | 2.4320 | 2.5964 | +6.46% | 180 dk | trailing_stop |

### S3_STAIRCASE_VOL × E1_SMA_TRAIL (N=11, WR=63.6%, Net 30bps=+135.2 bps)

| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |
|---|---|---:|---:|---:|---:|---|
| 11-04 18:15 | 11-04 21:50 | 2.2290 | 2.1666 | -3.10% | 220 dk | initial_stop |
| 11-11 11:25 | 11-11 13:35 | 2.2110 | 2.3118 | +4.26% | 135 dk | trailing_stop |
| 11-12 14:10 | 11-12 16:00 | 2.3690 | 2.3335 | -1.80% | 115 dk | initial_stop |
| 11-13 15:35 | 11-13 17:25 | 2.2410 | 2.2753 | +1.23% | 115 dk | trailing_stop |
| 11-13 19:30 | 11-14 01:25 | 2.2990 | 2.3550 | +2.14% | 360 dk | time_exit |
| 11-14 12:45 | 11-14 15:05 | 2.3960 | 2.4507 | +1.98% | 145 dk | trailing_stop |
| 11-20 05:10 | 11-20 08:00 | 2.2850 | 2.2412 | -2.22% | 175 dk | initial_stop |
| 11-21 15:45 | 11-21 17:10 | 2.1040 | 2.1443 | +1.62% | 90 dk | trailing_stop |
| 11-22 13:35 | 11-22 14:50 | 2.3220 | 2.4024 | +3.16% | 80 dk | trailing_stop |
| 11-27 07:45 | 11-27 10:40 | 2.5180 | 2.5230 | -0.10% | 180 dk | initial_stop |
| 12-03 17:05 | 12-03 18:50 | 2.4320 | 2.6266 | +7.70% | 110 dk | take_profit |

### S3_STAIRCASE_VOL × E2_WIDE_RUNNER (N=11, WR=63.6%, Net 30bps=+94.7 bps)

| Giriş (TRT) | Çıkış (TRT) | Giriş | Çıkış | Net % (30bps) | Tutma | Neden |
|---|---|---:|---:|---:|---:|---|
| 11-04 18:15 | 11-04 20:10 | 2.2290 | 2.1733 | -2.80% | 120 dk | initial_stop |
| 11-11 11:25 | 11-11 13:35 | 2.2110 | 2.3048 | +3.94% | 135 dk | trailing_stop |
| 11-12 14:10 | 11-12 16:55 | 2.3690 | 2.3098 | -2.80% | 170 dk | initial_stop |
| 11-13 15:35 | 11-13 17:35 | 2.2410 | 2.2684 | +0.92% | 125 dk | trailing_stop |
| 11-13 19:30 | 11-14 02:10 | 2.2990 | 2.3450 | +1.70% | 405 dk | trailing_stop |
| 11-14 12:45 | 11-14 15:05 | 2.3960 | 2.4432 | +1.67% | 145 dk | trailing_stop |
| 11-20 05:10 | 11-20 08:00 | 2.2850 | 2.2279 | -2.80% | 175 dk | initial_stop |
| 11-21 15:45 | 11-21 17:15 | 2.1040 | 2.1378 | +1.31% | 95 dk | trailing_stop |
| 11-22 13:35 | 11-22 14:50 | 2.3220 | 2.3951 | +2.85% | 80 dk | trailing_stop |
| 11-27 07:45 | 11-27 14:05 | 2.5180 | 2.5247 | -0.03% | 385 dk | trailing_stop |
| 12-03 17:05 | 12-03 20:00 | 2.4320 | 2.5964 | +6.46% | 180 dk | trailing_stop |
