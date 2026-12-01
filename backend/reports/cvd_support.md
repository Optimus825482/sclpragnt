# CVD'yi ne destekler? (olcum)

- Semboller: ACETRY, TRUMPTRY, BMTTRY, INITTRY, MMTTRY, ONETRY, ERATRY, SENTTRY, REZTRY, ARKTRY
- Olay: 401 · TEPE 201 (%50.1) · DUZELTME 200
- Kural: yukselis >=2.0% · geri cekilme >=0.8% · ufuk 45 dk · derin dusus >=2.0%

## Tek basina (Youden J · esik · TEPE yakalama)

| Ozellik | J | esik | yakalama |
|---|---|---|---|
| cvd5 (>) | +0.010 | -59.950 | %100 |
| cvd15 (>) | +0.015 | -55.138 | %100 |
| cvd_accel (>) | +0.024 | 1.806 | %27 |
| taker5 (<) | +0.156 | 0.546 | %79 |
| vol_dry (<) | +0.015 | 10.350 | %99 |
| wick (<) | +0.000 | 0.939 | %95 |
| vwap_dist (<) | +0.317 | -0.964 | %54 |
| retr_speed (>) | +0.566 | 1.415 | %76 |

## Ikili kombinasyonlar (oy toplami)

| Kombinasyon | J | yakalama |
|---|---|---|
| vwap_dist + retr_speed | +0.476 | %80 |
| cvd_accel + retr_speed | +0.401 | %83 |
| taker5 + retr_speed | +0.265 | %95 |
| cvd_accel + vwap_dist | +0.237 | %66 |
| taker5 + vwap_dist | +0.181 | %90 |
| cvd_accel + taker5 | +0.105 | %93 |
| wick + retr_speed | +0.040 | %100 |
| wick + vwap_dist | +0.020 | %99 |
| vol_dry + vwap_dist | +0.020 | %99 |
| vol_dry + retr_speed | +0.020 | %100 |

## En iyi uclu (ilk 10 ikiliden)

| Kombinasyon | J | yakalama |
|---|---|---|
| vwap_dist + retr_speed + cvd_accel | +0.336 | %85 |
| vwap_dist + retr_speed + taker5 | +0.220 | %96 |
| cvd_accel + retr_speed + taker5 | +0.115 | %97 |
| cvd_accel + vwap_dist + taker5 | +0.085 | %96 |
| cvd_accel + retr_speed + wick | +0.040 | %100 |
| vwap_dist + retr_speed + wick | +0.030 | %100 |

## VE kurallari (geri cekilme esigi x destek)

| Kural | J | TEPE yakalama | yanlis alarm (DUZELTME'de CIK) |
|---|---|---|---|
| retr>=0.8% (yalniz) | +0.000 | %100 | %100 |
| retr>=1.0% (yalniz) | +0.401 | %87 | %47 |
| retr>=1.2% (yalniz) | +0.531 | %81 | %28 |
| retr>=1.4% (yalniz) | +0.561 | %76 | %20 |
| retr>=1.6% (yalniz) | +0.522 | %69 | %16 |
| retr>=2.0% (yalniz) | +0.383 | %47 | %8 |
| retr>=0.8% VE vwap<-0.96% | +0.307 | %54 | %24 |
| retr>=1.0% VE vwap<-0.96% | +0.352 | %51 | %16 |
| retr>=1.2% VE vwap<-0.96% | +0.402 | %51 | %11 |
| retr>=1.4% VE vwap<-0.96% | +0.402 | %50 | %10 |
| retr>=0.8% VE taker<0.546 | +0.156 | %79 | %64 |
| retr>=1.2% VE taker<0.546 | +0.462 | %66 | %20 |
| retr>=1.4% VE taker<0.546 | +0.452 | %61 | %16 |
| retr>=1.2% VE vwap<0 VE taker<0.55 | +0.338 | %42 | %8 |
| retr>=1.4% VE vwap<0 VE taker<0.55 | +0.333 | %41 | %8 |

## Stabilite (esik 1. yarida secildi, 2. yarida olculdu)

| Kural | J (1. yari) | J (2. yari) |
|---|---|---|
| cvd5 | +0.000 | +0.018 |
| cvd15 | +0.000 | +0.028 |
| cvd_accel | +0.123 | -0.077 |
| taker5 | +0.158 | +0.153 |
| vol_dry | -0.019 | +0.047 |
| wick | +0.014 | -0.016 |
| vwap_dist | +0.364 | +0.275 |
| retr_speed | +0.470 | +0.658 |
| **vwap_dist+retr_speed+cvd_accel** | +0.313 | +0.360 |
