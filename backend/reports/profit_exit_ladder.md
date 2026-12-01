# Kâr merdiveni — ölçüm (554 işlem)

- MFE (tepe sonrası en yüksek): ort **%3.41** · medyan %1.87 · en iyi %55.2 · en kötü %-0.6
- Ufuk 120 dk · giriş = tepe fiyatı (kâr = çıkış/tepe − 1)

## Politikalar (tepeye göre elde edilen kâr, %)

| Politika | Ortalama | Medyan | Kazanma | MFE'nin %'si |
|---|---|---|---|---|
| TP+1 | -0.09% | +1.00% | %71 | %-3 |
| TP+2 | -0.15% | +0.81% | %56 | %-4 |
| TP+3 | -0.06% | +0.23% | %51 | %-2 |
| TP+5 | -0.10% | -0.20% | %45 | %-3 |
| TP+8 | +0.05% | -0.25% | %44 | %1 |
| CANLI1.2 | +0.02% | -0.48% | %35 | %1 |
| CANLI0.8 | -0.07% | -0.42% | %33 | %-2 |
| ATRx0.5 | -0.06% | -0.15% | %34 | %-2 |
| ATRx1.0 | -0.10% | -0.22% | %31 | %-3 |
| ATRx1.5 | -0.10% | -0.26% | %32 | %-3 |
| GV30 | -0.04% | +0.61% | %68 | %-1 |
| GV40 | -0.04% | +0.55% | %67 | %-1 |
| GV50 | -0.08% | +0.47% | %66 | %-2 |
| MERDIVEN | -0.15% | +0.24% | %54 | %-4 |
| ZAMAN15 | -0.06% | -0.17% | %41 | %-2 |
| ZAMAN30 | +0.03% | -0.18% | %42 | %1 |
| ZAMAN60 | -0.04% | -0.28% | %45 | %-1 |
| TUT120 | -0.01% | -0.35% | %43 | %-0 |

## 'Artık dönebilir' göstergeleri (Youden J)

Hedef: MFE'nin %40'ından fazlasını koruyabilmek.

| Gösterge | J | eşik |
|---|---|---|
| cvd5 | +0.048 | 0.084 |
| cvd15 | +0.130 | -1.095 |
| taker5 | +0.093 | 0.422 |
| vwap_dist | +0.012 | 4.503 |
| cvd_div | +0.000 | 60.000 |

## Giriş filtresi (çıkış = GV30)
| Gösterge | alt yarı | üst yarı | en iyi eşik | o grupta ort. |
|---|---|---|---|---|
| cvd5 | -0.28% | +0.20% | -0.947 | +0.19% (n=93) |
| cvd15 | -0.11% | +0.02% | -2.717 | +0.11% (n=93) |
| taker5 | -0.32% | +0.23% | 0.402 | +0.28% (n=93) |
| vwap_dist | -0.16% | +0.08% | 6.993 | -0.05% (n=553) |
| cvd_div | -0.16% | +0.09% | -18.000 | +0.23% (n=48) |
