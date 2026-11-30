# Tarama Motorları — Geriye Dönük Skor Kartı

- Üretim: 2026-11-30 08:53 UTC (son 365 gün)
- Kaynak: `DATABASE_URL` (salt okunur)
- Yorum kuralı: n < 20 → ölçülemez; isabet oranı her zaman %95 Wilson aralığıyla okunur.

## 1) Uçtan uca paper sonuçları (`auto_paper_trades`)

- Kapanmış işlem: **2709** · kazanma oranı **53.0%** · ort. K/Z **-0.44%** · medyan **0.20%**
- Toplam K/Z: **-21759** · ortalama süre **59 dk**

| Çıkış nedeni | n | ort. K/Z |
|---|---:|---:|
| stop_loss | 550 | -4.55% |
| trailing_stop | 530 | 1.37% |
| breakeven_stop | 457 | 1.42% |
| symbol_deactivated | 436 | -0.92% |
| max_duration | 351 | -1.12% |
| take_profit | 308 | 2.62% |
| plan_sure_doldu | 67 | -0.95% |
| manual_close | 10 | -1.37% |

### 1b) Teşhis — beklenti neden negatif?

- Ortalama kazanç **1.59%** · ortalama kayıp **-2.73%** → kazanç/kayıp oranı **0.58**
- Gerçek kazanma oranı **53.0%** · başabaş için gereken **63.2%** → fark: -10.2 puan
- Komisyon yükü: işlem başına **0.002%** (giriş+çıkış)
- MAE (giriş sonrası en kötü): ort **-1.10%** · medyan **-0.57%** · p80 **0.00%** · MFE ort **2.30%**
- Süre: kazananlar **52 dk** · kaybedenler **68 dk**
- `stop_loss` ile kapanan 550 işlemin **4** tanesi önce ≥%0.5, **4** tanesi ≥%1.0 kâra geçmişti

| Çıkış | n | ort. K/Z | ort. MFE | ort. MAE | süre (dk) |
|---|---:|---:|---:|---:|---:|
| stop_loss | 550 | -4.55% | 0.97% | -1.68% | 62 |
| trailing_stop | 530 | 1.37% | 2.52% | -0.36% | 22 |
| breakeven_stop | 457 | 1.42% | 4.90% | -1.20% | 41 |
| symbol_deactivated | 436 | -0.92% | — | — | 31 |
| max_duration | 351 | -1.12% | 0.71% | -0.97% | 80 |
| take_profit | 308 | 2.62% | — | — | 68 |
| plan_sure_doldu | 67 | -0.95% | — | — | 459 |
| manual_close | 10 | -1.37% | 4.00% | 0.00% | 283 |

## 2) Motor bazında aday isabeti (`unified_candidate_outcomes.sources`)

| Motor | n | ölçülen | isabet | %95 aralık | ort. MFE | ort. MAE | ort. hedef | ort. skor | ufuklar |
|---|---:|---:|---:|---|---:|---:|---:|---:|---|
| velocity | 13969 | 13969 | 1.6% | 1.4–1.8% | 0.55% | -0.59% | 3.93% | 52.5 | 5dk:2637, 15dk:1819, 60dk:347 |
| short_squeeze | 9166 | 9166 | 0.1% | 0.0–0.1% | 0.26% | -0.30% | 4.85% | 46.2 | — |
| jump | 2965 | 2965 | 3.1% | 2.5–3.8% | 1.07% | -1.29% | 4.61% | 68.2 | 5dk:1156, 15dk:774, 60dk:41 |
| early | 2792 | 2792 | 3.0% | 2.4–3.7% | 1.07% | -1.30% | 4.56% | 68.5 | 5dk:1111, 15dk:735, 60dk:19 |
| macd_mtf | 755 | 755 | 6.8% | 5.2–8.8% | 1.33% | -1.29% | 3.01% | 68.3 | 5dk:341, 15dk:283 |
| pulse | 585 | 585 | 2.7% | 1.7–4.4% | 0.95% | -0.87% | 1.78% | 64.6 | 5dk:585 |
| rising | 428 | 428 | 2.8% | 1.6–4.8% | 0.99% | -1.19% | 3.14% | 69.0 | 5dk:330, 15dk:40 |
| snapback | 347 | 347 | 0.0% | 0.0–1.1% | 0.83% | -0.31% | — | 67.1 | 60dk:347 |
| daily_momentum | 268 | 268 | 4.9% | 2.9–8.1% | 1.24% | -1.60% | 1.73% | 75.1 | 5dk:247, 15dk:21 |
| fusion | 35 | 35 | 0.0% | 0.0–9.9% | 1.00% | -0.86% | 3.14% | 36.7 | 5dk:35 |
| (kaynaksız) ⚠ | 995 | 0 | — | —–— | — | — | — | 68.6 | — |

## 3) Kaynak kombinasyonları (ek motorlar isabeti artırıyor mu?)

| Kaynaklar | n | ölçülen | isabet | ort. MFE | ort. MAE |
|---|---:|---:|---:|---:|---:|
| ["short_squeeze", "velocity"] | 8107 | 8107 | 0.0% | 0.18% | -0.23% |
| ["velocity"] | 1726 | 1726 | 5.4% | 1.06% | -0.93% |
| ["jump", "early", "velocity"] | 1004 | 1004 | 3.9% | 1.24% | -1.64% |
| ["short_squeeze", "jump", "early", "velocity"] | 808 | 808 | 0.1% | 0.77% | -0.84% |
| ["pulse", "velocity"] | 444 | 444 | 0.9% | 0.59% | -0.73% |
| ["snapback", "velocity"] | 306 | 306 | 0.0% | 0.83% | -0.30% |
| ["velocity", "macd_mtf"] | 297 | 297 | 7.7% | 1.27% | -1.21% |
| ["rising", "jump", "early", "velocity"] | 252 | 252 | 2.0% | 0.91% | -0.98% |
| ["jump", "early", "velocity", "macd_mtf"] | 197 | 197 | 10.2% | 1.41% | -1.77% |
| ["daily_momentum", "jump", "early", "velocity"] | 128 | 128 | 3.1% | 1.06% | -1.48% |
| ["pulse", "jump", "early", "velocity"] | 81 | 81 | 7.4% | 1.56% | -1.58% |
| ["short_squeeze", "velocity", "macd_mtf"] | 65 | 65 | 1.5% | 0.79% | -0.63% |
| ["jump", "velocity"] | 65 | 65 | 9.2% | 1.45% | -1.52% |
| ["short_squeeze", "jump", "velocity"] | 62 | 62 | 0.0% | 0.37% | -0.98% |
| ["short_squeeze", "jump", "early", "velocity", "macd_mtf"] | 61 | 61 | 0.0% | 1.15% | -0.76% |
| ["short_squeeze", "jump", "early", "rising", "velocity"] | 58 | 58 | 1.7% | 1.32% | -1.57% |
| ["daily_momentum", "velocity"] | 55 | 55 | 9.1% | 1.82% | -1.67% |
| ["fusion", "jump", "early"] | 30 | 30 | 0.0% | 0.98% | -0.89% |
| ["daily_momentum", "rising", "jump", "early", "velocity"] | 29 | 29 | 3.4% | 0.79% | -1.47% |
| ["jump", "early", "rising", "velocity"] | 24 | 24 | 16.7% | 1.54% | -1.96% |
| ["rising", "jump", "early", "velocity", "macd_mtf"] | 22 | 22 | 0.0% | 0.63% | -0.81% |
| ["snapback", "jump", "velocity"] | 22 | 22 | 0.0% | 1.14% | -0.29% |
| ["pulse", "velocity", "macd_mtf"] | 21 | 21 | 14.3% | 4.96% | -0.51% |
| ["snapback", "jump", "early", "velocity"] | 19 | 19 | 0.0% | 0.60% | -0.57% |
| ["daily_momentum", "jump", "early", "velocity", "macd_mtf"] | 16 | 16 | 6.2% | 1.13% | -1.39% |
| ["daily_momentum", "velocity", "macd_mtf"] | 15 | 15 | 6.7% | 1.72% | -3.08% |
| ["jump", "velocity", "macd_mtf"] | 14 | 14 | 7.1% | 1.49% | -1.76% |
| ["jump", "early", "rising", "velocity", "macd_mtf"] | 14 | 14 | 0.0% | 0.62% | -1.58% |
| ["rising", "pulse", "jump", "early", "velocity"] | 11 | 11 | 0.0% | 1.54% | -1.52% |
| ["daily_momentum", "rising", "jump", "early", "velocity", "macd_mtf"] | 11 | 11 | 0.0% | 0.57% | -1.23% |
| ["pulse", "jump", "early", "velocity", "macd_mtf"] | 8 | 8 | 12.5% | 2.11% | -0.71% |
| ["daily_momentum", "pulse", "jump", "early", "velocity"] | 7 | 7 | 0.0% | 1.13% | -1.47% |
| ["pulse", "jump", "velocity"] | 5 | 5 | 20.0% | 1.72% | -0.19% |
| ["fusion", "jump", "early", "macd_mtf"] | 5 | 5 | 0.0% | 1.11% | -0.66% |
| ["short_squeeze", "jump", "velocity", "macd_mtf"] | 5 | 5 | 0.0% | 1.11% | -1.11% |
| ["rising", "pulse", "jump", "early", "velocity", "macd_mtf"] | 3 | 3 | 0.0% | 1.08% | -1.73% |
| ["daily_momentum", "pulse", "velocity"] | 3 | 3 | 0.0% | 1.90% | -2.32% |
| ["daily_momentum", "jump", "early", "rising", "velocity"] | 2 | 2 | 0.0% | 0.31% | -1.56% |
| ["daily_momentum", "rising", "pulse", "jump", "early", "velocity"] | 1 | 1 | 100.0% | 6.90% | -1.75% |
| ["daily_momentum", "rising", "pulse", "jump", "early", "velocity", "macd_mtf"] | 1 | 1 | 0.0% | 1.60% | -0.42% |
| [] | 995 | 0 | — | — | — |

## 4) MACD monitör (jump / early)

| Tür | n | ölçülen | 5dk | 15dk | 30dk | 15dk artış oranı | MFE | MAE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| early | 475 | 0 | — | — | — | — | — | — |
| jump | 10 | 0 | — | — | — | — | — | — |

## 5) MA alım sinyalleri

- n **31** · 15 dk ort. yükseliş **0.59%** · ort. düşüş **-1.65%** · ≥%1'e ulaşma **18.2%** (ölçülen 11) · tepe ort. **57 dk**

## 6) Rising alerts (bildirime dönüşme)

| Tür | Kaynak | n | bildirim oranı | ort. skor | ort. hedef |
|---|---|---:|---:|---:|---:|
| kdj_dip | macd_snapshot | 17 | 0.0% | 85.2 | 2.92% |
| yukselis | macd_snapshot | 16 | 0.0% | 99.9 | 2.99% |
| ema_bounce | macd_snapshot | 7 | 0.0% | 86.0 | 2.93% |
| erken | macd_snapshot | 2 | 0.0% | 88.0 | 2.92% |

## 7) Signal ETA (kaynak bazında isabet)

| Kaynak | n | isabet | ort. ön-MAE |
|---|---:|---:|---:|
| radar | 101 | 0.0% | — |

## 8) Bildirim modları

| Mod | n | push oranı | ort. skor | ort. hedef | ort. ufuk |
|---|---:|---:|---:|---:|---:|
| (modsuz) | 451 | 24.6% | 74.0 | 2.00% | — |

## 9) Mod bazında paper performansı

| Mod | n | kazanma | ort. K/Z |
|---|---:|---:|---:|
| (modsuz) | 2709 | 53.0% | -0.44% |

---

**Nasıl okunur**
1. `isabet` = hedefe ufuk içinde ulaşma (kayıtlı `hit`); `MFE` ulaşılan en yüksek, `MAE` en düşük seviye.
2. Aynı sinyal birden çok motorda görünür → motor tabloları TOPLAMSAL DEĞİL; `sources` kombinasyon tablosu hangi ek motorun katma değer sağladığını gösterir.
3. Gerçek para karşılığı tek tablo: **paper** (komisyon ve stop dâhil).
4. Bir motoru kapatmaya karar vermek için: n ≥ 20, isabet aralığının ALT sınırı baseline'ın altında ve ort. MFE < hedef.