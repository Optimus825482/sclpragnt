# CryptoHFTData ile gerçek emir defteri tükeniş ölçümü

- İşlem: **7** (MFE ≥ %3 olanlar, rastgele) · tick veri: işlemler + L2 emir defteri
- Sembol modu: try

## Tepe öncesi 5 dakika vs önceki 10 dakika

| Sürücü | Tepe öncesi | Önceki taban | Fark | Bozulma oranı |
|---|---:|---:|---:|---:|
| CVD (net alıcı notional) | 357,030 | 984,203 | -627,172 | %57 |
| Alıcı oranı | 1 | 1 | -0 | %43 |
| Büyük işlem net akışı | 87,736 | 144,568 | -56,832 | %71 |
| Emir defteri dengesi | 0 | -0 | +0 | %14 |

## Tepe sonrası düşüş

- Medyan: **6.11** puan · ortalama 6.11

## Tükeniş bayrağı (skor ≥3) tepeye kaç dakika önce?

- Sinyal veren: **3/7** · medyan **30 dk**
- Erken (≥5 dk) yakalayan: **%100**