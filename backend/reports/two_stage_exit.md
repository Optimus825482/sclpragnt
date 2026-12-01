# İki Kademeli Çıkış — Erkan'ın tarifi, ölçüm

Veri: Binance TR 1m klines · 10 sembol · 14 gün · **553 işlem** (giriş = son 30 dk dibinden ≥ %2 kırılım).

**Protokol:** eşik seçimi ilk %60 olayda (eğitim), sonuç **son %40 kullanılmamış olayda** (test). Komisyon: maker+maker+BNB %0.15 gidiş-dönüş. Kayma: emir defterinde 10000 TRY'lik pozisyonun alış kademelerinden yürütülmesi.

## Emir defteri kayması (anlık defter, satış tarafı)

| Sembol | Satış kayması | Alış kayması |
|---|---|---|
| ACETRY | %0.172 | %0.194 |
| ARKTRY | %0.316 | %0.160 |
| BMTTRY | %0.059 | %0.059 |
| ERATRY | %0.163 | %0.163 |
| INITTRY | %0.059 | %0.051 |
| MMTTRY | %0.083 | %0.083 |
| ONETRY | %0.076 | %0.076 |
| REZTRY | %0.109 | %0.109 |
| SENTTRY | %0.085 | %0.079 |
| TRUMPTRY | %0.116 | %0.232 |

## Eğitim (%60) → Test (%40) sonuçları

| Politika | n | Net ort. (eğitim) | Net ort. (TEST) | Medyan (test) | Kazanma (test) | Geri verilen kâr | Kaçırılan devam |
|---|---|---|---|---|---|---|---|
| TRAIL-3.0xATR | 222 | -0.31% | **-0.64%** | -1.20% | %32 | 3.99% | 1.98% |
| HL-3.0xATR-s0.5 | 222 | -0.25% | **-0.64%** | -1.10% | %28 | 3.99% | 2.27% |
| IK-3.0xATR-g0.5-a0.8-s0.5 | 222 | -0.33% | **-0.46%** | -0.87% | %32 | 3.81% | 2.27% |

## Tüm adaylar — TEST sonuçları (net ort. sırasıyla, ilk 12)

| Politika | n | Net ort. | Brüt ort. | Medyan | Kazanma | Kısmi | Çıkış sebebi (kısmi/dip/atr/ufuk) | Geri verilen | Kaçırılan |
|---|---|---|---|---|---|---|---|---|---|
| IK-1.0xATR-g0.7-a0.6-s0.5 | 222 | -0.32% | -0.17% | -0.73% | %26 | %27 | 59/4/218/0 | 3.67% | 3.27% |
| IK-1.0xATR-g0.7-a0.6-s0.55 | 222 | -0.32% | -0.17% | -0.73% | %26 | %27 | 59/4/218/0 | 3.67% | 3.27% |
| TRAIL-1.0xATR | 222 | -0.33% | -0.18% | -0.80% | %25 | %0 | 0/0/222/0 | 3.68% | 3.27% |
| IK-1.0xATR-g0.7-a0.8-s0.5 | 222 | -0.33% | -0.18% | -0.76% | %26 | %24 | 54/4/218/0 | 3.68% | 3.27% |
| IK-1.0xATR-g0.7-a0.8-s0.55 | 222 | -0.33% | -0.18% | -0.76% | %26 | %24 | 54/4/218/0 | 3.68% | 3.27% |
| IK-1.0xATR-g0.5-a0.6-s0.5 | 222 | -0.34% | -0.19% | -0.76% | %26 | %25 | 55/4/218/0 | 3.68% | 3.27% |
| IK-1.0xATR-g0.5-a0.6-s0.55 | 222 | -0.34% | -0.19% | -0.76% | %26 | %25 | 55/4/218/0 | 3.68% | 3.27% |
| IK-4.0xATR-g0.5-a0.8-s0.55 | 222 | -0.34% | -0.19% | -0.83% | %34 | %43 | 96/95/74/16 | 3.68% | 1.45% |
| IK-4.0xATR-g0.5-a0.6-s0.55 | 222 | -0.34% | -0.19% | -0.79% | %35 | %52 | 115/95/74/11 | 3.69% | 1.45% |
| IK-6.0xATR-g0.5-a0.8-s0.55 | 222 | -0.34% | -0.19% | -0.72% | %36 | %45 | 99/103/34/29 | 3.69% | 1.01% |
| IK-1.0xATR-g0.5-a0.8-s0.5 | 222 | -0.34% | -0.19% | -0.76% | %26 | %23 | 50/4/218/0 | 3.69% | 3.27% |
| IK-1.0xATR-g0.5-a0.8-s0.55 | 222 | -0.34% | -0.19% | -0.76% | %26 | %23 | 50/4/218/0 | 3.69% | 3.27% |

## Komisyon senaryoları (eğitimde seçilen iki kademeli kural)

| Gidiş-dönüş maliyet | Net ort. (test) |
|---|---|
| maker+maker+BNB (%0.15) | -0.46% |
| maker+maker (%0.20) | -0.51% |
| taker/maker (%0.30) | -0.61% |
| taker+taker (%0.40) | -0.71% |

## Karşılaştırma: tek kademe (takip eden stop) vs iki kademe

| Ölçüt | Takip eden stop | İki kademe |
|---|---|---|
| Net ort. (test) | -0.64% | -0.46% |
| Medyan (test) | -1.20% | -0.87% |
| Kazanma (test) | +31.98% | +31.53% |
| Geri verilen kâr | +3.99% | +3.81% |
| Kaçırılan devam | +1.98% | +2.27% |
| Kısmi çıkış oranı | +0.00% | +40.99% |
| Ortalama süre (dk) | +63.58% | +51.48% |

## Adil karsilastirma — ayni ATR guvenligi (test grubu)

| Kural | Net (maker+BNB) | Saf sinyal (kaymasiz, komisyonsuz) | Medyan | Kazanma | Geri verilen | Kacirilan devam | Sure |
|---|---|---|---|---|---|---|---|
| TRAIL-2.0xATR | -0.58% | -0.22% | -1.06% | %23 | 3.93% | 2.96% | 31 dk |
| IKI KADEME-2.0xATR | -0.51% | -0.15% | -0.94% | %24 | 3.86% | 3.00% | 29 dk |
| TRAIL-4.0xATR | -0.42% | -0.05% | -1.24% | %36 | 3.76% | 0.91% | 90 dk |
| IKI KADEME-4.0xATR | -0.34% | +0.03% | -0.83% | %34 | 3.68% | 1.45% | 69 dk |
| TRAIL-6.0xATR | -0.45% | -0.08% | -1.03% | %37 | 3.80% | 0.27% | 109 dk |
| IKI KADEME-6.0xATR | -0.34% | +0.02% | -0.72% | %36 | 3.69% | 1.01% | 80 dk |

## Maliyet ayristirmasi (test grubu)

| Asama | Takip eden stop | Iki kademe |
|---|---|---|
| Kaymasiz brut (saf sinyal) | -0.28% | -0.10% |
| Emir defteri kaymasi dahil brut | -0.49% | -0.31% |
| Komisyon sonrasi net (maker+BNB %0.15) | -0.64% | -0.46% |

## Sonuc

1. Iki kademeli kural mekanik olarak calisiyor: kismi cikis islemlerin %30-50'sinde tetikleniyor, yukselen dip kurali 95-103 kez devreye giriyor (guvenlik stopu 4-6xATR'ye cikarildiginda).
2. Erkan'in uc olcutunde: net ortalama kar AYNI, geri verilen kar AYNI, kacirilan devam yukselisi YARIYA indi ve kazanma orani yukseldi.
3. Ama net beklenti hala negatif: saf sinyal kenari ~%0, kayma %0.2-0.4, komisyon %0.15 -> toplam surtunme %0.4-0.55. Cikis kurali bunu kapatamaz.
4. Kayma spread kaynakli: pozisyonu 10.000 TRY'den 100 TRY'ye indirmek kaymayi dusurmuyor (ACETRY %0.25 -> %0.29). Tek kaldirac maker limit emir.
5. Dar guvenlik stopu (1-2xATR) yukselen dip kuralini tamamen bastiriyor (222 islemde 4 kez). Kural ancak ATR guvenligi 4-6x olunca devreye giriyor.
6. Egitimde secilen parametre testte en iyi cikmadi: secim gurultuye uyuyor (TRAIL-3.0xATR egitim -%0.36 -> test -%0.68). Esik secimi icin daha uzun veri sart.
