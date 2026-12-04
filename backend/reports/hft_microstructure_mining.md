# HFT Mikro-Yapı Madenciliği (`hft_minute_features` + `auto_paper_trades` + `exit_signal_log`)

- Toplam kapalı `auto_paper_trades`: **2,806** | HFT dakikasıyla eşleşen: **117** (IS: 70, OOS: 47)

## 1. Giriş Anı Alıcı Oranı (`buy_ratio`)

| Bant | IS N | IS WR% | IS Ort (bps) | OOS N | OOS WR% | OOS Ort (bps) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 40-50% | 13 | 38.5% | -124.3 | 5 | 60.0% | +110.6 |
| 60-70% | 14 | 50.0% | -43.3 | 3 | 66.7% | +26.9 |
| NA | 2 | 100.0% | +113.4 | 7 | 42.9% | -30.9 |
| 70%+ | 20 | 65.0% | +33.0 | 16 | 43.8% | -68.8 |
| <40% | 11 | 72.7% | +76.1 | 12 | 41.7% | -112.9 |
| 50-60% | 10 | 70.0% | +6.9 | 4 | 50.0% | -117.5 |

## 2. Giriş Anı Emir Defteri Dengesi (`depth_imbalance`)

| Bant | IS N | IS WR% | IS Ort (bps) | OOS N | OOS WR% | OOS Ort (bps) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| <-0.20 | 17 | 64.7% | +16.2 | 8 | 62.5% | -3.2 |
| +0.25+ | 17 | 64.7% | +30.9 | 16 | 50.0% | -21.7 |
| -0.20..0 | 15 | 60.0% | -10.2 | 9 | 55.6% | -38.0 |
| 0..+0.25 | 21 | 52.4% | -51.3 | 14 | 28.6% | -128.0 |

## 3. Giriş Anı CVD Yönü

| Bant | IS N | IS WR% | IS Ort (bps) | OOS N | OOS WR% | OOS Ort (bps) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| CVD<=0 | 26 | 57.7% | -21.2 | 24 | 45.8% | -42.4 |
| CVD>0 | 44 | 61.4% | +2.8 | 23 | 47.8% | -64.8 |

## 4. Giriş Anı Balina Net Akış (`big_net`)

| Bant | IS N | IS WR% | IS Ort (bps) | OOS N | OOS WR% | OOS Ort (bps) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BIG>0 | 26 | 57.7% | -20.6 | 6 | 66.7% | +72.9 |
| BIG<=0 | 44 | 61.4% | +2.4 | 41 | 43.9% | -71.8 |

## 5. `exit_signal_log` Gerçekleşen Çıkış İsabeti (15dk Sonrası)

| Karar | Sonuç | Adet | Ort 15dk% | Ort DD% | Ort Defter |
| --- | --- | ---: | ---: | ---: | ---: |
| CIK | dogru | 2,089 | -2.813% | 7.67% | +0.00 |
| CIK | erken | 1,257 | +3.278% | 8.93% | +0.00 |
| CIK | notr | 301 | -0.024% | 7.11% | +0.00 |
