# Trailing ölçümü — mevcut kural vs daralan kural (507 olay)

- 12 sembol · 21 gün · giriş: 30 dk'da >= %2 yükselişin kapanışı · ufuk 240 dk
- Kayma %0.15 (brüt kârın içinde) · net = brüt − %0.3 komisyon
- Eğitim 304 olay (zamanca ilk %60) · test 203 olay
- Tepe yakalama = ort. kâr / ort. tepe kazancı · Erken çıkış = çıkıştan sonraki 30 dk'da tepe aşıldı

## TEST dilimi (karar buna göre)

| Kural | n | Brüt ort | Brüt medyan | Net ort | Net kazanma | Tepe yakalama | Erken çıkış | %10'luk | En kötü | Medyan süre |
|---|---|---|---|---|---|---|---|---|---|---|
| MEVCUT (canlıdaki) | 203 | -0.10% | +0.42% | -0.40% | %69 | %-5 | %33 | -2.54% | -48.81% | 46 dk |
| TUT (ufuk sonu) | 203 | -0.06% | -0.68% | -0.36% | %35 | %-1 | %0 | -5.08% | -60.30% | 240 dk |
| GV60 (yalnız %60 geri verme) | 203 | -0.01% | +0.42% | -0.31% | %69 | %-1 | %32 | -2.54% | -48.81% | 46 dk |
| YENİ eğitimde en iyi (1.2, 0.0, 0.25, 8.0, 'iz') | 203 | -0.13% | -0.46% | -0.43% | %26 | %-10 | %36 | -1.35% | -1.35% | 11 dk |
| YENİ önerilen (1.2, 2, 0.25, 8, 2.5) | 203 | -0.06% | +0.31% | -0.36% | %50 | %-3 | %22 | -2.65% | -2.65% | 40 dk |

## Eğitim dilimi

| Kural | n | Brüt ort | Brüt medyan | Net ort | Net kazanma | Tepe yakalama | Erken çıkış | %10'luk | En kötü | Medyan süre |
|---|---|---|---|---|---|---|---|---|---|---|
| MEVCUT (canlıdaki) | 304 | -0.12% | +0.43% | -0.42% | %66 | %-6 | %32 | -2.83% | -42.85% | 74 dk |
| TUT (ufuk sonu) | 304 | -0.58% | -0.80% | -0.88% | %35 | %-14 | %0 | -5.72% | -42.85% | 240 dk |
| GV60 (yalnız %60 geri verme) | 304 | -0.22% | +0.43% | -0.52% | %66 | %-11 | %30 | -2.83% | -42.85% | 79 dk |
| YENİ eğitimde en iyi (1.2, 0.0, 0.25, 8.0, 'iz') | 304 | -0.02% | -0.45% | -0.32% | %29 | %-2 | %29 | -1.35% | -1.35% | 18 dk |
| YENİ önerilen (1.2, 2, 0.25, 8, 2.5) | 304 | -0.09% | +0.31% | -0.39% | %51 | %-4 | %22 | -2.65% | -2.65% | 50 dk |

## MEVCUT'a göre eşleştirilmiş fark (TEST, brüt puan, bootstrap %95)

| Kural | Fark | Alt | Üst | Anlamlı mı |
|---|---|---|---|---|
| TUT (ufuk sonu) | +0.04 | -1.22 | +1.46 | hayır |
| GV60 (yalnız %60 geri verme) | +0.08 | -0.08 | +0.36 | hayır |
| YENİ eğitimde en iyi (1.2, 0.0, 0.25, 8.0, 'iz') | -0.03 | -0.48 | +0.60 | hayır |
| YENİ önerilen (1.2, 2, 0.25, 8, 2.5) | +0.04 | -0.40 | +0.66 | hayır |

## Çoklu test kontrolü (YENİ kuralın 144 bileşimi, TEST brüt ortalaması)

- MEVCUT: -0.10%
- Tüm 144 bileşim: ort +0.03% · en kötü -0.23% · en iyi +0.33% · MEVCUT'u geçen 109/144
- Eğitimde ilk 10 bileşimin TEST ortalaması: -0.10% (aralık -0.21% .. -0.03%)

## Eğitimde ilk 10 bileşim (F, k, f_lo, g1, S) → eğitim / test brüt ort

- (1.2, 0.0, 0.25, 8.0, 'iz'): -0.02% / -0.13%
- (0.8, 2.0, 0.25, 4.0, None): -0.04% / -0.04%
- (0.8, 0.0, 0.25, 4.0, 'iz'): -0.04% / -0.06%
- (1.2, 0.0, 0.35, 8.0, 'iz'): -0.05% / -0.16%
- (0.8, 0.0, 0.25, 8.0, 'iz'): -0.05% / -0.08%
- (1.2, 0.0, 0.25, 4.0, 'iz'): -0.05% / -0.10%
- (0.8, 0.0, 0.35, 8.0, 'iz'): -0.05% / -0.10%
- (0.8, 2.0, 0.25, 8.0, None): -0.06% / -0.03%
- (0.8, 2.0, 0.25, 4.0, 2.5): -0.06% / -0.05%
- (1.2, 2.0, 0.25, 8.0, 'iz'): -0.06% / -0.21%

## Parametre duyarlılığı (tüm olaylar, o değeri içeren bileşimlerin brüt ort.)

- F taban %: 0.8 → -0.06% · 1.2 → -0.09% · 1.6 → -0.13%
- k × ATR1m: 0.0 → -0.12% · 2.0 → -0.09% · 3.0 → -0.07%
- f_lo (büyük kârda geri verme payı): 0.25 → -0.09% · 0.35 → -0.09%
- g1 (daralmanın bittiği kazanç %): 4.0 → -0.08% · 8.0 → -0.10%
- S silahlanma öncesi stop: 1.5 → -0.12% · 2.5 → -0.05% · None → -0.09% · iz → -0.10%
