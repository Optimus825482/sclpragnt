# Giriş kenarı ölçümü — hangi koşul pozitif beklenti veriyor?

Veri: Binance TR 1m klines · 10 sembol · 30 gün · **1095 işlem** (giriş = son 30 dk dibinden ≥ %2 kırılım).
Çıkış her filtrede AYNI (iki kademeli: kısmi + yükselen dip + 4×ATR). Ölçülen fark yalnızca girişten.

**Taban (filtresiz):** saf brüt **-0.148%** · maker+BNB net **-0.298%** · taker+BNB net **-0.448%**

**Çoklu-test:** 13 özellik × 5 dilim = 65 test. Bonferroni eşiği |t| > 3.3.

## kirilim_pct

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.02% | -0.17% | +0.8 |
| 2 | 219 | -0.30% | -0.45% | -1.0 |
| 3 | 219 | +0.20% | +0.05% | +2.1 |
| 4 | 219 | -0.29% | -0.44% | -0.8 |
| 5 | 219 | -0.33% | -0.48% | -0.5 |

## taker5

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.37% | -0.52% | -1.7 |
| 2 | 219 | -0.10% | -0.25% | +0.4 |
| 3 | 219 | -0.38% | -0.53% | -1.1 |
| 4 | 219 | +0.46% | +0.31% | +1.9 |
| 5 | 219 | -0.35% | -0.50% | -0.7 |

## taker15

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.31% | -0.46% | -1.2 |
| 2 | 219 | -0.17% | -0.32% | -0.2 |
| 3 | 219 | -0.17% | -0.32% | -0.1 |
| 4 | 219 | +0.16% | +0.01% | +1.1 |
| 5 | 219 | -0.26% | -0.41% | -0.4 |

## taker30

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.32% | -0.47% | -1.4 |
| 2 | 219 | -0.13% | -0.28% | +0.1 |
| 3 | 219 | +0.01% | -0.14% | +0.8 |
| 4 | 219 | -0.04% | -0.19% | +0.4 |
| 5 | 219 | -0.24% | -0.39% | -0.3 |

## net_akis5

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.37% | -0.52% | -1.7 |
| 2 | 219 | -0.10% | -0.25% | +0.4 |
| 3 | 219 | -0.38% | -0.53% | -1.1 |
| 4 | 219 | +0.46% | +0.31% | +1.9 |
| 5 | 219 | -0.35% | -0.50% | -0.7 |

## hacim5x

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.29% | -0.44% | -0.9 |
| 2 | 219 | -0.58% | -0.73% | -2.5 |
| 3 | 219 | -0.09% | -0.24% | +0.2 |
| 4 | 219 | +0.22% | +0.07% | +1.4 |
| 5 | 219 | -0.01% | -0.16% | +0.8 |

## atr_pct

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | +0.01% | -0.14% | +1.3 |
| 2 | 219 | +0.04% | -0.11% | +1.7 |
| 3 | 219 | -0.22% | -0.37% | -0.6 |
| 4 | 219 | +0.13% | -0.02% | +1.3 |
| 5 | 219 | -0.70% | -0.85% | -1.4 |

## vwap_dist

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.68% | -0.83% | -2.1 |
| 2 | 219 | -0.21% | -0.36% | -0.3 |
| 3 | 219 | +0.23% | +0.08% | +2.1 |
| 4 | 219 | +0.04% | -0.11% | +1.4 |
| 5 | 219 | -0.13% | -0.28% | +0.1 |

## sikisma30

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | +0.07% | -0.08% | +1.6 |
| 2 | 219 | +0.06% | -0.09% | +1.5 |
| 3 | 219 | -0.11% | -0.26% | +0.3 |
| 4 | 219 | -0.10% | -0.25% | +0.2 |
| 5 | 219 | -0.66% | -0.81% | -1.4 |

## yesil5

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 86 | -0.08% | -0.23% | +0.4 |
| 2 | 161 | -0.00% | -0.15% | +0.8 |
| 3 | 279 | +0.10% | -0.05% | +1.2 |
| 4 | 333 | -0.32% | -0.47% | -0.8 |
| 5 | 236 | -0.33% | -0.48% | -0.9 |

## alim_ivme

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.04% | -0.19% | +0.5 |
| 2 | 219 | -0.16% | -0.31% | -0.1 |
| 3 | 219 | -0.17% | -0.32% | -0.1 |
| 4 | 219 | -0.35% | -0.50% | -0.7 |
| 5 | 219 | -0.03% | -0.18% | +0.5 |

## likidite

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 1 | 219 | -0.06% | -0.21% | +1.1 |
| 2 | 219 | +0.16% | +0.01% | +2.0 |
| 3 | 219 | -0.26% | -0.41% | -0.6 |
| 4 | 219 | +0.34% | +0.19% | +1.9 |
| 5 | 219 | -0.93% | -1.08% | -2.3 |

## zirveye_yakin

| Dilim | n | Saf brüt | Net (maker+BNB) | t |
|---|---|---|---|---|
| 3 | 657 | +0.09% | -0.06% | +2.3 |
| 4 | 219 | -0.42% | -0.57% | -1.2 |
| 5 | 219 | -0.59% | -0.74% | -1.4 |

## Monotonluk (dilim sırası ↔ ortalama kâr)

| Özellik | Spearman ρ | Yorum |
|---|---|---|
| sikisma30 | -0.90 | zayıf |
| hacim5x | +0.80 | zayıf |
| vwap_dist | +0.60 | zayıf |
| yesil5 | -0.60 | zayıf |
| kirilim_pct | -0.50 | düzensiz |
| taker15 | +0.40 | düzensiz |
| taker5 | +0.30 | düzensiz |
| taker30 | +0.30 | düzensiz |
| net_akis5 | +0.30 | düzensiz |
| atr_pct | -0.30 | düzensiz |
| likidite | -0.30 | düzensiz |
| alim_ivme | +0.00 | düzensiz |

Monoton (|ρ| ≥ 0,90) özellik sayısı: **0 / 12**. Gerçek bir giriş kenarı dilimler boyunca tek yönde ilerler; işaret değiştiren desen gürültüdür.

## Eğitimde seçilen en iyi 5 filtre → TEST sonucu

| Filtre | Eğitim brüt | Eğitim t | Test n | **Test brüt** | Test net (maker+BNB) | Test t |
|---|---|---|---|---|---|---|
| likidite · 5.744 ≤ x < 6.224 | +0.54% | +2.0 | 103 | **+0.12%** | -0.03% | +0.6 |
| hacim5x · 1.981 ≤ x < 4.986 | +0.36% | +1.6 | 89 | **+0.01%** | -0.14% | +0.2 |
| kirilim_pct · 2.158 ≤ x < 2.323 | +0.35% | +2.7 | 89 | **-0.01%** | -0.16% | +0.3 |
| atr_pct · 0.887 ≤ x < 1.507 | +0.23% | +1.6 | 97 | **-0.00%** | -0.15% | +0.2 |
| taker15 · 2.662 ≤ x < 4.445 | +0.22% | +1.1 | 87 | **+0.07%** | -0.08% | +0.4 |
| sikisma30 · 2.106 ≤ x < 2.303 | +0.12% | +2.0 | 89 | **-0.02%** | -0.17% | +0.2 |
| taker30 · 1.370 ≤ x < 2.514 | +0.07% | +1.0 | 113 | **-0.05%** | -0.20% | +0.1 |
| vwap_dist · 1.270 ≤ x < 1.592 | +0.06% | +1.5 | 99 | **+0.01%** | -0.14% | +0.4 |

**Eğitimde pozitif → testte de pozitif kalan filtre: 4 / 8.** (Bu sayı, filtre seçiminin ne kadarının gürültü olduğunu gösterir.)

## Bonferroni'yi geçen dilimler

|t| > 3.3 olan dilim sayısı: **0 / 63**

Hiçbir dilim Bonferroni eşiğini geçmiyor: ölçülen farklar istatistiksel olarak gürültüden ayrılamıyor.

## Sonuç (1095 işlem, 30 gün)

1. **Taban negatif:** saf brüt **−0,148%**, maker+BNB net **−0,298%**, taker+BNB net
   **−0,448%**. Maliyet olmadan bile giriş ailesi para kaybediyor.
   *Düzeltme:* 14 günlük örnekte saf brüt +0,03% görünmüştü; 30 günde işaret
   negatife döndü. O pozitif, küçük örneğin artefaktıydı — kayda geçiyor.
2. **Bonferroni: 0 / 63.** Hiçbir dilim |t| > 3,3 eşiğini geçmiyor (en yüksek |t| 2,7).
   Yani en iyi görünen dilimler bile gürültüden ayrılamıyor.
3. **Monotonluk: 0 / 12.** Gerçek bir kenar dilimler boyunca tek yönde ilerler;
   burada desenler işaret değiştiriyor (−,+,−,+,−). Tek yapısal eğilim
   **sikisma30** (ρ −0,90): dar 30 dk sıkışmasından sonraki kırılım iyi
   (en dar iki dilim +0,07% / +0,06%), en geniş dilim −0,66%. Ama eğitimde
   seçilen bant testte **−0,02%** — kullanılabilir değil.
4. **Eğitim → test:** eğitimde en iyi 8 filtrenin 4'ü testte pozitif kaldı, ama
   hiçbiri maker maliyetinden sonra pozitif değil (en iyi −0,03%).
5. **Sürpriz:** en likit dilim (likidite 5) en kötü (−0,93%). Sığ pariteler daha
   iyi değil, sadece daha gürültülü — bu, "sığ paritede avantaj var" varsayımını
   çürütüyor.
6. **Karar:** bu strateji ailesi (1 dk kırılım scalping, TRY pariteleri)
   ölçülebilir kenar taşımıyor. Çıkış kuralı, icra modeli ve giriş filtresi
   olmak üzere üç kol da tükendi. Ya kapatılmalı ya da farklı bir aile
   (daha uzun ufuk, daha likit parite, farklı sinyal) aranmalı.
