# Tükeniş eşiği kalibrasyonu (veriden)

- Kullanılan işlem: **0** · pencere 3 saat · 1m
- Pozitif: tepeye son 5 dk · Negatif: tepeden 15-30 dk önce
- Kural: `değer < eşik` → 'yükseliş bitiyor' tahmini. J = TPR − FPR.

| Sürücü | Örnek (poz/neg) | En iyi eşik | TPR | FPR | J | Karar |
|---|---:|---:|---:|---:|---:|---|
| depth_imbalance | 0/0 | — | — | — | — | **örneklem yetersiz** |
| cvd | 0/0 | — | — | — | — | **örneklem yetersiz** |
| buy_ratio | 0/0 | — | — | — | — | **örneklem yetersiz** |
| big_net | 0/0 | — | — | — | — | **örneklem yetersiz** |

**Nasıl kullanılır:** J>0,12 olan sürücüler canlı kurala girer, eşiği buradaki değerle değiştirilir; J~0 olan sürücü skordan çıkarılır (skor eşiği ona göre yeniden ayarlanır).