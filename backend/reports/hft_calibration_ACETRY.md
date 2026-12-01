# ACETRY — kendi tepelerinden eşik kalibrasyonu

- Tepe bulundu: **128** · kalibrasyona giren: **53**
- Tepe tanımı: 30 dk içinde +%2 yükselmiş, sonraki 15 dk'da −%1 düşmüş
- Aralık: 1m fiyat + dakikalık emir defteri/CVD

| Sürücü | poz/neg örnek | En iyi eşik | TPR | FPR | J | Karar |
|---|---:|---:|---:|---:|---:|---|
| depth_imbalance | 53/53 | **0** | 0.58 | 0.40 | +0.189 | kullanılabilir |
| cvd | 53/53 | **-50000** | 0.11 | 0.23 | -0.113 | **ayırt etmiyor — çıkar** |
| buy_ratio | 53/53 | **0.25** | 0.00 | 0.00 | +0.000 | **ayırt etmiyor — çıkar** |
| big_net | 53/53 | **-200000** | 0.00 | 0.00 | +0.000 | **ayırt etmiyor — çıkar** |

- Tepe sonrası ortalama düşüş: **-2.16%**

**Kural:** J>0,12 → canlı skora gir, eşiği bu değerle değiştir. J~0 → sürücüyü çıkar.