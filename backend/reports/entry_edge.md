# Giriş kenarı ölçümü — hangi koşul pozitif beklenti veriyor?

Veri: Binance TR 1m klines · 10 sembol · 30 gün · **1100 işlem** (giriş = son 30 dk dibinden ≥ %2 kırılım).
Çıkış her filtrede AYNI (iki kademeli: kısmi + yükselen dip + 4×ATR). Ölçülen fark yalnızca girişten.

**Taban (filtresiz):** saf brüt **-0.109%** · maker+BNB net **-0.259%** · taker+BNB net **-0.409%**

**Çoklu-test:** 13 özellik × 5 dilim = 65 test. Bonferroni eşiği |t| > 3.3.

## kirilim_pct

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.05% | -0.20% | +0.5 |
| 2 | 220 | -0.21% | -0.36% | -0.8 |
| 3 | 220 | +0.02% | -0.13% | +1.0 |
| 4 | 220 | -0.14% | -0.29% | -0.2 |
| 5 | 220 | -0.16% | -0.31% | -0.2 |

## taker5

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.08% | -0.23% | +0.2 |
| 2 | 220 | -0.25% | -0.40% | -0.8 |
| 3 | 220 | -0.30% | -0.45% | -1.0 |
| 4 | 220 | +0.07% | -0.08% | +0.8 |
| 5 | 220 | +0.02% | -0.13% | +1.0 |

## taker15

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.20% | -0.35% | -0.6 |
| 2 | 220 | -0.26% | -0.41% | -0.8 |
| 3 | 220 | +0.02% | -0.13% | +0.6 |
| 4 | 220 | -0.17% | -0.32% | -0.3 |
| 5 | 220 | +0.07% | -0.08% | +1.4 |

## taker30

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.27% | -0.42% | -1.2 |
| 2 | 220 | +0.06% | -0.09% | +0.9 |
| 3 | 220 | -0.42% | -0.57% | -1.6 |
| 4 | 220 | +0.01% | -0.14% | +0.6 |
| 5 | 220 | +0.08% | -0.07% | +1.5 |

## net_akis5

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.08% | -0.23% | +0.2 |
| 2 | 220 | -0.25% | -0.40% | -0.8 |
| 3 | 220 | -0.30% | -0.45% | -1.0 |
| 4 | 220 | +0.07% | -0.08% | +0.8 |
| 5 | 220 | +0.02% | -0.13% | +1.0 |

## hacim5x

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.21% | -0.36% | -0.8 |
| 2 | 220 | -0.46% | -0.61% | -2.3 |
| 3 | 220 | +0.01% | -0.14% | +0.5 |
| 4 | 220 | +0.05% | -0.10% | +0.9 |
| 5 | 220 | +0.07% | -0.08% | +1.0 |

## atr_pct

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | +0.03% | -0.12% | +1.2 |
| 2 | 220 | -0.01% | -0.16% | +1.2 |
| 3 | 220 | -0.21% | -0.36% | -0.9 |
| 4 | 220 | +0.03% | -0.12% | +0.9 |
| 5 | 220 | -0.39% | -0.54% | -0.9 |

## vwap_dist

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.46% | -0.61% | -1.7 |
| 2 | 220 | -0.18% | -0.33% | -0.4 |
| 3 | 220 | +0.17% | +0.02% | +1.7 |
| 4 | 220 | -0.04% | -0.19% | +0.6 |
| 5 | 220 | -0.02% | -0.17% | +0.4 |

## sikisma30

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.00% | -0.15% | +1.1 |
| 2 | 220 | -0.02% | -0.17% | +0.7 |
| 3 | 220 | -0.05% | -0.20% | +0.6 |
| 4 | 220 | -0.17% | -0.32% | -0.4 |
| 5 | 220 | -0.30% | -0.45% | -0.6 |

## yesil5

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 87 | -0.17% | -0.32% | -0.5 |
| 2 | 161 | -0.10% | -0.25% | +0.1 |
| 3 | 282 | -0.05% | -0.20% | +0.4 |
| 4 | 333 | -0.10% | -0.25% | +0.1 |
| 5 | 237 | -0.19% | -0.34% | -0.6 |

## alim_ivme

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.18% | -0.33% | -0.5 |
| 2 | 220 | +0.09% | -0.06% | +1.1 |
| 3 | 220 | -0.06% | -0.21% | +0.2 |
| 4 | 220 | -0.24% | -0.39% | -0.7 |
| 5 | 220 | -0.17% | -0.32% | -0.5 |

## likidite

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 220 | -0.04% | -0.19% | +0.9 |
| 2 | 220 | +0.08% | -0.07% | +1.4 |
| 3 | 220 | -0.20% | -0.35% | -0.6 |
| 4 | 220 | +0.13% | -0.02% | +1.3 |
| 5 | 220 | -0.51% | -0.66% | -1.5 |

## zirveye_yakin

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 3 | 660 | +0.06% | -0.09% | +2.0 |
| 4 | 220 | -0.22% | -0.37% | -0.6 |
| 5 | 220 | -0.49% | -0.64% | -1.5 |

## Monotonluk (dilim sırası ↔ ortalama kâr)

| Özellik | Spearman ρ | Yorum |
|---|---|---|
| sikisma30 | -1.00 | monoton |
| hacim5x | +0.90 | zayıf |
| taker15 | +0.80 | zayıf |
| vwap_dist | +0.70 | zayıf |
| taker5 | +0.50 | düzensiz |
| taker30 | +0.50 | düzensiz |
| net_akis5 | +0.50 | düzensiz |
| atr_pct | -0.40 | düzensiz |
| yesil5 | -0.30 | düzensiz |
| likidite | -0.30 | düzensiz |
| kirilim_pct | -0.20 | düzensiz |
| alim_ivme | -0.20 | düzensiz |

Monoton (|ρ| ≥ 0,90) özellik sayısı: **1 / 12**. Gerçek bir giriş kenarı dilimler boyunca tek yönde ilerler; işaret değiştiren desen gürültüdür.

## Eğitimde seçilen en iyi 5 filtre → TEST sonucu

| Filtre | Eğitim brüt | Eğitim t | Test n | **Test brüt** | Test net (maker+BNB) | Test t |
|---|---|---|---|---|---|---|
| taker30 · 0.419 ≤ x < 0.478 | +0.39% | +1.9 | 93 | **-0.40%** | -0.55% | -1.0 |
| taker30 · 0.537 ≤ x < 0.619 | +0.26% | +1.1 | 92 | **-0.33%** | -0.48% | -0.9 |
| likidite · 5.744 ≤ x < 6.224 | +0.19% | +1.2 | 102 | **+0.07%** | -0.08% | +0.6 |
| kirilim_pct · 2.157 ≤ x < 2.321 | +0.16% | +1.8 | 90 | **-0.19%** | -0.34% | -0.3 |
| hacim5x · 1.981 ≤ x < 4.975 | +0.16% | +1.2 | 90 | **-0.10%** | -0.25% | +0.0 |
| taker5 · 0.649 ≤ x < 0.804 | +0.14% | +0.7 | 99 | **-0.03%** | -0.18% | +0.5 |
| net_akis5 · 0.297 ≤ x < 0.608 | +0.14% | +0.7 | 99 | **-0.03%** | -0.18% | +0.5 |
| atr_pct · 0.896 ≤ x < 1.523 | +0.13% | +1.4 | 95 | **-0.10%** | -0.25% | +0.1 |

**Eğitimde pozitif → testte de pozitif kalan filtre: 1 / 8.** (Bu sayı, filtre seçiminin ne kadarının gürültü olduğunu gösterir.)

## Bonferroni'yi geçen dilimler

|t| > 3.3 olan dilim sayısı: **0 / 63**

Hiçbir dilim Bonferroni eşiğini geçmiyor: ölçülen farklar istatistiksel olarak gürültüden ayrılamıyor.
## Sonuç (1095 işlem, 30 gün — düzeltilmiş veri)

0. **Veri hatası düzeltildi:** Binance klines `k[10]` zaten taker alım **QUOTE**
   hacmi; önceki sürüm fiyatla çarpıyordu (VANATRY'de 46×). `taker5/15/30` ve
   `net_akis5` özellikleri sembolün fiyatına bağlı hale geliyordu. Aşağıdaki
   tablolar düzeltilmiş veriyle yeniden üretildi.
1. **Taban negatif:** saf brüt **−0,109%**, maker+BNB net **−0,259%**,
   taker+BNB net **−0,409%**. Maliyet olmadan bile giriş ailesi para kaybediyor.
2. **Bonferroni: 0 / 63.** Hiçbir dilim |t| > 3,3 eşiğini geçmiyor.
3. **Monotonluk: 1 / 12.** Tek yapısal eğilim `sikisma30` (ρ **−1,00**): dar 30 dk
   sıkışması → en dar dilim −0,00%, en geniş dilim −0,30%. Ama ayrım **sadece test
   grubunda** var (test: dar +0,115% / geniş −0,181%; eğitim: −0,094% / −0,104%).
   Yani doğrulanmadı.
4. **Eğitim → test:** eğitimde en iyi 8 filtrenin **1'i** testte pozitif kaldı
   (likidite bandı +0,07% → maliyetten sonra −0,08%). Bu, seçilen filtrelerin
   neredeyse tamamının gürültü olduğunu gösterir.
5. **Karar:** bu strateji ailesi (1 dk kırılım scalping, TRY pariteleri)
   ölçülebilir kenar taşımıyor. Üç kol tükendi: çıkış kuralı, icra, giriş.
   Kapatılmalı ya da farklı aile (daha uzun ufuk, daha likit parite, farklı sinyal)
   aranmalı.
