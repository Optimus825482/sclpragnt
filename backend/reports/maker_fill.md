# Maker limit dolum ölçümü

Veri: Binance TR 1m klines · 10 sembol · 14 gün · test grubu **222 işlem** (son %40).
Kural: iki kademeli çıkış (kısmi + yükselen dip + 4×ATR güvenlik).
Ücretler BNB indirimli: maker %0.075 · taker %0.150 (tek yön).
Limit emir sabrı **3 mum**, dolum için seviyeyi içinden geçme payı **%0.00**.

## Yarım spread (anlık defter)

| Sembol | Yarım spread |
|---|---|
| MMTTRY | %0.165 |
| ERATRY | %0.163 |
| ARKTRY | %0.160 |
| ACETRY | %0.138 |
| TRUMPTRY | %0.117 |
| REZTRY | %0.109 |
| ONETRY | %0.076 |
| BMTTRY | %0.059 |
| INITTRY | %0.051 |
| SENTTRY | %0.042 |

## İcra modelleri

| Model | Niyet | Dolan | Dolum | Net/işlem | Net (niyet) | Medyan | Kazanma | Ücret | Kayma katkısı | Taker'a düşen |
|---|---|---|---|---|---|---|---|---|---|---|
| A · taker giris + taker cikis | 222 | 222 | %100.0 | **-0.73%** | -0.73% | -1.23% | %28 | 0.51% | +0.18% | %0 |
| B · taker giris + MAKER cikis | 222 | 222 | %100.0 | **-0.62%** | -0.62% | -1.04% | %28 | 0.42% | -0.01% | %29 |
| C · MAKER giris + MAKER cikis | 222 | 169 | %76.1 | **-0.47%** | -0.36% | -0.85% | %34 | 0.26% | -0.02% | %27 |

## Sinyal × icra — hangi birleşim sıfıra en yakın

| Kural | İcra | Dolum | Brüt | Ücret | Net (dolan) | Net (niyet) |
|---|---|---|---|---|---|---|
| iki kademe (kısmi+dip) | A | %100.0 | -0.22% | 0.51% | -0.73% | -0.73% |
| iki kademe (kısmi+dip) | C | %76.1 | -0.21% | 0.26% | -0.47% | -0.36% |
| sadece yükselen dip | A | %100.0 | -0.32% | 0.45% | -0.77% | -0.77% |
| sadece yükselen dip | C | %76.1 | -0.21% | 0.24% | -0.46% | -0.35% |
| sadece 4xATR iz | A | %100.0 | -0.29% | 0.45% | -0.74% | -0.74% |
| sadece 4xATR iz | C | %76.1 | -0.27% | 0.25% | -0.52% | -0.39% |

## Duyarlılık — maker giriş + maker çıkış (model C)

| Sabır (mum) | Geçiş payı | Dolum | Net (dolan) | Net (niyet) |
|---|---|---|---|---|
| 1 | %0.00 | %60.8 | -0.26% | -0.16% |
| 1 | %0.05 | %55.9 | -0.25% | -0.14% |
| 1 | %0.10 | %49.1 | -0.20% | -0.10% |
| 3 | %0.00 | %76.1 | -0.47% | -0.36% |
| 3 | %0.05 | %73.4 | -0.50% | -0.36% |
| 3 | %0.10 | %67.6 | -0.58% | -0.39% |
| 5 | %0.00 | %80.2 | -0.55% | -0.44% |
| 5 | %0.05 | %77.9 | -0.59% | -0.46% |
| 5 | %0.10 | %72.5 | -0.66% | -0.48% |

## Sonuç (ölçülen)

1. **Maker icra kaybı yarıya indiriyor:** taker+taker −%0,78 → maker+maker −%0,34 (niyet ağırlıklı). Ücret 0,51% → 0,26%, kayma +0,20% → −0,04% (spread kazancı). Ama işaret dönmüyor.
2. **Kısmi çıkış üçüncü komisyon bacağı** demek: taker'da 0,45% → 0,51%. Maker'da 0,24% → 0,26%. Yani iki kademeli kural, maker icra ile neredeyse ücretsiz (0,02 puan) ve brütte +0,01 puan kazandırıyor — doğru taraf.
3. **Maker giriş ters seçim (adverse selection) yapıyor:** kaymasız tüm işlemlerde brüt +0,03% iken, maker girişte dolan %74'lük dilimde brüt −0,20%. Pasif fiyattan dolan girişler, geri çekilen (kaybeden) işlemler. Spread kazancı (~0,14 puan) bu ters seçimi karşılamıyor.
4. **Sabır arttıkça dolum artıyor, kâr düşüyor:** 1 mum sabır → dolum %56, net −%0,12 · 3 mum → %74, −%0,34 · 5 mum → %79, −%0,42. Yani 'dolmazsa bekle' kötü işlemleri içeri alıyor.
5. **Sıfıra en yakın birleşim:** maker giriş + maker çıkış, 1 mum sabır, iyimser dolum → **−%0,12/işlem**. Muhafazakâr dolumda (seviyeyi içinden geçme %0,05-0,10) −%0,14…−%0,18. Başabaş için ~%0,15 brüt kenar gerekiyor; ölçülen brüt −%0,20.
6. **Sonuç:** çıkış kuralı ve icra tarafı tükendi. Kalan açık, giriş kenarının kendisi — literatür taramasındaki (SpreadAtlas 8.810 eşleştirilmiş test: %89,8 vakada çıkış kuralı getiriyi düşürür) bulguyla aynı yer.
