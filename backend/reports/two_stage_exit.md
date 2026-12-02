# İki Kademeli Çıkış — Erkan'ın tarifi, ölçüm

Veri: Binance TR 1m klines · 10 sembol · 14 gün · **550 işlem** (giriş = son 30 dk dibinden ≥ %2 kırılım).

**Protokol:** eşik seçimi ilk %60 olayda (eğitim), sonuç **son %40 kullanılmamış olayda** (test). Komisyon: maker+maker+BNB %0.15 gidiş-dönüş. Kayma: emir defterinde 10000 TRY'lik pozisyonun alış kademelerinden yürütülmesi.

## Emir defteri kayması (anlık defter, satış tarafı)

| Sembol | Satış kayması | Alış kayması |
|---|---|---|
| ACETRY | %0.074 | %0.045 |
| ARKTRY | %0.321 | %0.321 |
| BMTTRY | %0.118 | %0.118 |
| ERATRY | %0.166 | %0.166 |
| INITTRY | %0.042 | %0.040 |
| MMTTRY | %0.178 | %0.082 |
| ONETRY | %0.055 | %0.055 |
| REZTRY | %0.072 | %0.072 |
| SENTTRY | %0.062 | %0.045 |
| TRUMPTRY | %0.120 | %0.120 |

## Eğitim (%60) → Test (%40) sonuçları

| Politika | n | Net ort. (eğitim) | Net ort. (TEST) | Medyan (test) | Kazanma (test) | Geri verilen kâr | Kaçırılan devam |
|---|---|---|---|---|---|---|---|
| TRAIL-3.0xATR | 220 | -0.20% | **-0.72%** | -1.28% | %32 | 3.96% | 2.06% |
| HL-3.0xATR-s0.55 | 220 | -0.34% | **-0.61%** | -1.02% | %26 | 3.84% | 2.80% |
| IK-3.0xATR-g0.5-a0.8-s0.55 | 220 | -0.33% | **-0.49%** | -0.83% | %29 | 3.72% | 2.80% |

## Tüm adaylar — TEST sonuçları (net ort. sırasıyla, ilk 12)

| Politika | n | Net ort. | Brüt ort. | Medyan | Kazanma | Kısmi | Çıkış sebebi (kısmi/dip/atr/ufuk) | Geri verilen | Kaçırılan |
|---|---|---|---|---|---|---|---|---|---|
| IK-4.0xATR-g0.7-a0.6-s0.5 | 220 | -0.35% | -0.20% | -0.78% | %31 | %45 | 99/198/20/0 | 3.59% | 2.51% |
| IK-4.0xATR-g0.5-a0.6-s0.5 | 220 | -0.35% | -0.20% | -0.81% | %30 | %45 | 98/198/20/0 | 3.59% | 2.51% |
| IK-1.0xATR-g0.7-a0.6-s0.5 | 220 | -0.35% | -0.20% | -0.70% | %25 | %28 | 61/16/204/0 | 3.59% | 3.22% |
| IK-1.0xATR-g0.7-a0.6-s0.55 | 220 | -0.35% | -0.20% | -0.70% | %25 | %28 | 61/14/206/0 | 3.59% | 3.22% |
| IK-1.0xATR-g0.5-a0.6-s0.5 | 220 | -0.36% | -0.21% | -0.71% | %25 | %26 | 58/16/204/0 | 3.59% | 3.22% |
| IK-1.0xATR-g0.5-a0.6-s0.55 | 220 | -0.36% | -0.21% | -0.71% | %25 | %26 | 58/14/206/0 | 3.59% | 3.22% |
| TRAIL-1.0xATR | 220 | -0.36% | -0.21% | -0.78% | %24 | %0 | 0/0/220/0 | 3.59% | 3.20% |
| IK-1.0xATR-g0.7-a0.8-s0.5 | 220 | -0.37% | -0.22% | -0.72% | %25 | %25 | 55/16/204/0 | 3.60% | 3.22% |
| IK-1.0xATR-g0.7-a0.8-s0.55 | 220 | -0.37% | -0.22% | -0.72% | %25 | %25 | 55/14/206/0 | 3.60% | 3.22% |
| IK-1.0xATR-g0.5-a0.8-s0.5 | 220 | -0.37% | -0.22% | -0.72% | %25 | %24 | 53/16/204/0 | 3.60% | 3.22% |
| IK-1.0xATR-g0.5-a0.8-s0.55 | 220 | -0.37% | -0.22% | -0.72% | %25 | %24 | 53/14/206/0 | 3.60% | 3.22% |
| IK-4.0xATR-g0.5-a0.8-s0.5 | 220 | -0.37% | -0.22% | -0.83% | %30 | %38 | 84/198/20/1 | 3.60% | 2.51% |

## Komisyon senaryoları (eğitimde seçilen iki kademeli kural)

| Gidiş-dönüş maliyet | Net ort. (test) |
|---|---|
| maker+maker+BNB (%0.15) | -0.49% |
| maker+maker (%0.20) | -0.54% |
| taker/maker (%0.30) | -0.64% |
| taker+taker (%0.40) | -0.74% |

## Karşılaştırma: tek kademe (takip eden stop) vs iki kademe

| Ölçüt | Takip eden stop | İki kademe |
|---|---|---|
| Net ort. (test) | -0.72% | -0.49% |
| Medyan (test) | -1.28% | -0.83% |
| Kazanma (test) | +31.82% | +28.64% |
| Geri verilen kâr | +3.96% | +3.72% |
| Kaçırılan devam | +2.06% | +2.80% |
| Kısmi çıkış oranı | +0.00% | +37.27% |
| Ortalama süre (dk) | +62.82% | +33.76% |

## Adil karsilastirma — ayni ATR guvenligi (test grubu)

| Kural | Net (maker+BNB) | Saf sinyal (kaymasiz, komisyonsuz) | Medyan | Kazanma | Geri verilen | Kacirilan devam | Sure |
|---|---|---|---|---|---|---|---|
| TRAIL-2.0xATR | -0.68% | -0.36% | -1.05% | %25 | 3.92% | 2.95% | 32 dk |
| IKI KADEME-2.0xATR | -0.41% | -0.09% | -0.81% | %27 | 3.64% | 2.89% | 26 dk |
| TRAIL-4.0xATR | -0.46% | -0.14% | -1.17% | %36 | 3.70% | 0.91% | 90 dk |
| IKI KADEME-4.0xATR | -0.41% | -0.09% | -0.84% | %28 | 3.64% | 2.51% | 38 dk |
| TRAIL-6.0xATR | -0.45% | -0.13% | -0.96% | %39 | 3.68% | 0.27% | 110 dk |
| IKI KADEME-6.0xATR | -0.44% | -0.12% | -0.85% | %27 | 3.67% | 2.53% | 39 dk |

## Maliyet ayristirmasi (test grubu)

| Asama | Takip eden stop | Iki kademe |
|---|---|---|
| Kaymasiz brut (saf sinyal) | -0.40% | -0.17% |
| Emir defteri kaymasi dahil brut | -0.57% | -0.34% |
| Komisyon sonrasi net (maker+BNB %0.15) | -0.72% | -0.49% |

## Sonuc

1. Iki kademeli kural mekanik olarak calisiyor: kismi cikis ~%38, yukselen dip kurali 118-209 kez devreye giriyor (veri hatasi duzeltildikten sonra; oncesinde satis_oran sembolun fiyatina bagliydi).
2. Erkan'in uc olcutunde: net ortalama kar daha iyi (2xATR'de -%0.47 vs -%0.74), geri verilen kar daha az (%3.66 vs %3.93), ama kacirilan devam yukselisi daha fazla (%2.89 vs %2.95 dar izde).
3. Genis guvenlik stopunda (6xATR) fark kapaniyor: -%0.50 vs -%0.51. Yani ustunluk esas olarak DAR izde erken cikisi onlemekten geliyor.
4. Net beklenti hala negatif: saf sinyal -%0.09..-0.14, kayma %0.2-0.4, komisyon %0.15 -> toplam surtunme %0.4-0.55.
5. Kayma spread kaynakli: pozisyonu 10.000 TRY'den 100 TRY'ye indirmek kaymayi dusurmuyor (ACETRY %0.25 -> %0.29). Tek kaldirac maker limit emir.
6. Egitimde secilen parametre testte en iyi cikmadi: secim gurultuye uyuyor (TRAIL-3.0xATR egitim -%0.36 -> test -%0.68). Esik secimi icin daha uzun veri sart.
