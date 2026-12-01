# ACETRY — kendi tepelerinden eşik kalibrasyonu

- Tepe bulundu: **128** · kalibrasyona giren: **126**
- Tepe tanımı: 30 dk içinde +%2 yükselmiş, sonraki 15 dk'da −%1 düşmüş
- Aralık: 1m fiyat + dakikalık emir defteri/CVD

| Sürücü | poz/neg örnek | En iyi eşik | TPR | FPR | J | Karar |
|---|---:|---:|---:|---:|---:|---|
| depth_imbalance | 126/126 | **-0.2** | 0.17 | 0.08 | +0.095 | **ayırt etmiyor — çıkar** |
| cvd | 126/126 | **-50000** | 0.11 | 0.16 | -0.048 | **ayırt etmiyor — çıkar** |
| buy_ratio | 126/126 | **0.25** | 0.01 | 0.00 | +0.008 | **ayırt etmiyor — çıkar** |
| big_net | 126/126 | **-100000** | 0.01 | 0.00 | +0.008 | **ayırt etmiyor — çıkar** |

- Tepe sonrası ortalama düşüş: **-2.16%**

**Kural:** J>0,12 → canlı skora gir, eşiği bu değerle değiştir. J~0 → sürücüyü çıkar.