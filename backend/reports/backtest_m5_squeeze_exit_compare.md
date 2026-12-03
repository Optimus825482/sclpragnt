# M5 Squeeze (V3_SQUEEZE_STOCH_CROSS) — 90 Günlük Çıkış Politikası Karşılaştırması

- **Veri:** PostgreSQL `historical_candles` (5m), 42 sembol
- **Pencere:** 2026-09-01 03:10 UTC → 2026-11-30 03:10 UTC
- **IS / OOS (%60 / %40):** Split = 2026-10-25 03:10 UTC

## IS & OOS Karşılaştırma Tablosu

| Çıkış Politikası | IS N | IS Net (30bps) | OOS N | OOS WR% | OOS Net (30bps) | OOS Net (40bps) | OOS Net (10bps) | OOS PF | MaxDD% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| C2_RUNNER_12PCT | 1147 | -11.8 | 79 | 48.1% | +40.7 | +30.7 | +60.7 | 1.61 | 13.3% |
| C3_HYBRID_10PCT | 1186 | -12.4 | 86 | 52.3% | +33.1 | +23.1 | +53.1 | 1.50 | 17.8% |
| C1_RUNNER_8PCT | 1179 | -13.7 | 86 | 52.3% | +30.2 | +20.2 | +50.2 | 1.46 | 17.9% |
| C0_ORIG_4PCT | 1211 | -19.2 | 88 | 65.9% | +29.0 | +19.0 | +49.0 | 1.52 | 15.6% |

## OOS BTC Rejim Kırılımı ve Çıkış Nedenleri (30 bps)

| Çıkış Politikası | BTC_UP N | BTC_UP Net | BTC_DOWN N | BTC_DOWN Net | Çıkış Dağılımı |
|---|---:|---:|---:|---:|---|
| C0_ORIG_4PCT | 2 | +31.9 | 86 | +28.9 | structural_stop:20, take_profit:4, time_exit:21, trailing_stop:43 |
| C1_RUNNER_8PCT | 2 | +39.6 | 84 | +29.9 | structural_stop:34, take_profit:1, time_exit:15, trailing_stop:36 |
| C2_RUNNER_12PCT | 2 | +39.6 | 77 | +40.7 | structural_stop:38, time_exit:10, trailing_stop:31 |
| C3_HYBRID_10PCT | 2 | +39.6 | 84 | +33.0 | structural_stop:34, take_profit:1, time_exit:13, trailing_stop:38 |