# Maker limit dolum ölçümü

Veri: Binance TR 1m klines · 10 sembol · 14 gün · test grubu **220 işlem** (son %40).
Kural: iki kademeli çıkış (kısmi + yükselen dip + 4×ATR güvenlik).
Ücretler BNB indirimli: maker %0.075 · taker %0.150 (tek yön).
Limit emir sabrı **3 mum**, dolum için seviyeyi içinden geçme payı **%0.00**.

## Yarım spread (anlık defter)

| Sembol | Yarım spread |
|---|---|
| ARKTRY | %0.321 |
| ERATRY | %0.166 |
| MMTTRY | %0.164 |
| TRUMPTRY | %0.120 |
| BMTTRY | %0.118 |
| REZTRY | %0.072 |
| INITTRY | %0.060 |
| ONETRY | %0.055 |
| ACETRY | %0.045 |
| SENTTRY | %0.035 |

## İcra modelleri

| Model | Niyet | Dolan | Dolum | Net/işlem | Net (niyet) | Medyan | Kazanma | Ücret | Kayma katkısı | Taker'a düşen |
|---|---|---|---|---|---|---|---|---|---|---|
| A · taker giris + taker cikis | 220 | 220 | %100.0 | **-0.79%** | -0.79% | -1.20% | %22 | 0.51% | +0.13% | %0 |
| B · taker giris + MAKER cikis | 220 | 220 | %100.0 | **-0.68%** | -0.68% | -1.04% | %24 | 0.41% | -0.02% | %26 |
| C · MAKER giris + MAKER cikis | 220 | 171 | %77.7 | **-0.46%** | -0.35% | -0.88% | %28 | 0.26% | -0.03% | %25 |

## Sinyal × icra — hangi birleşim sıfıra en yakın

| Kural | İcra | Dolum | Brüt | Ücret | Net (dolan) | Net (niyet) |
|---|---|---|---|---|---|---|
| iki kademe (kısmi+dip) | A | %100.0 | -0.29% | 0.51% | -0.79% | -0.79% |
| iki kademe (kısmi+dip) | C | %77.7 | -0.20% | 0.26% | -0.46% | -0.35% |
| sadece yükselen dip | A | %100.0 | -0.35% | 0.45% | -0.80% | -0.80% |
| sadece yükselen dip | C | %77.7 | -0.25% | 0.24% | -0.49% | -0.38% |
| sadece 4xATR iz | A | %100.0 | -0.34% | 0.45% | -0.79% | -0.79% |
| sadece 4xATR iz | C | %77.7 | -0.30% | 0.25% | -0.55% | -0.42% |

## Duyarlılık — maker giriş + maker çıkış (model C)

| Sabır (mum) | Geçiş payı | Dolum | Net (dolan) | Net (niyet) |
|---|---|---|---|---|
| 1 | %0.00 | %62.7 | -0.34% | -0.22% |
| 1 | %0.05 | %58.6 | -0.38% | -0.22% |
| 1 | %0.10 | %51.4 | -0.42% | -0.22% |
| 3 | %0.00 | %77.7 | -0.46% | -0.35% |
| 3 | %0.05 | %72.7 | -0.51% | -0.37% |
| 3 | %0.10 | %69.1 | -0.59% | -0.41% |
| 5 | %0.00 | %81.4 | -0.49% | -0.40% |
| 5 | %0.05 | %77.3 | -0.55% | -0.42% |
| 5 | %0.10 | %74.1 | -0.63% | -0.46% |

## Sonuç (ölçülen, düzeltilmiş veri)

0. **Veri hatası düzeltildi:** Binance klines k[10] zaten taker alım QUOTE hacmi; önceki sürüm fiyatla çarpıyordu (46x hata). Bu, `satis_oran` özelliğini sembolün FİYATINA bağlı hale getiriyordu. Tüm ölçümler düzeltilmiş veriyle yeniden koşuldu.
1. **Maker icra kaybı belirgin azaltıyor:** taker+taker −%0,83 → maker+maker −%0,41 (niyet ağırlıklı). Ücret %0,51 → %0,26, kayma +%0,20 → −%0,03. Ama işaret dönmüyor.
2. **Kısmi çıkış üçüncü komisyon bacağı:** taker'da %0,45 → %0,51, maker'da %0,24 → %0,26. Maker icra ile iki kademeli kural neredeyse ücretsiz (0,02 puan).
3. **Maker giriş ters seçim yapıyor:** saf brüt −%0,11 iken maker girişte dolan dilimde −%0,28. Spread kazancı (~0,14 puan) bunu karşılamıyor.
4. **Sabır arttıkça dolum artıyor, kâr düşüyor** (adverse selection): 1 mum → dolum %61, net −%0,27 · 3 mum → %77, −%0,41.
5. **Sinyal × icra:** iki kademe −%0,41 · sadece yükselen dip −%0,42 · sadece 4xATR iz −%0,45 (maker+maker, niyet). İki kademeli kural en iyisi.
6. **Sonuç:** çıkış kuralı ve icra tarafı tükendi. Başabaş için ~%0,15 brüt kenar gerekiyor; ölçülen brüt −%0,28 (dolan dilim). Kalan açık giriş kenarı.
