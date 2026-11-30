# Gözlemlenebilirlik (Prometheus / `/metrics`)

**Durum:** 2026-11-29'da eklendi. Öncesinde sistemde **tek bir metrik yoktu**
(`prometheus|/metrics|sentry` araması 0 sonuç) — 70+ arka plan döngüsü çalışıyordu
ama bir döngünün sessizce takıldığını görmenin yolu yoktu.

## 1. Uç nokta

```
GET /metrics            # Prometheus text exposition (v0.0.4)
GET /metrics?token=...  # SCALPER_METRICS_TOKEN tanımlıysa
Authorization: Bearer <token>  # alternatif
```

**Erişim kuralı** (`app/metrics.py:metrics_allowed`):

| `SCALPER_METRICS_TOKEN` | Kural |
|---|---|
| tanımlı değil | **Loopback + özel ağ adresleri** (RFC1918, IPv6 ULA, link-local). Docker port yayınında istek köprü IP'sinden (`172.17.0.1`) gelir — bu yüzden özel ağlar kabul edilir; **genel IP'ler reddedilir**. |
| tanımlı | Token zorunlu (`?token=` veya `Bearer`), sabit zamanlı karşılaştırma. |

2026-11-30 canlı ölçümü: kural yalnız loopback iken host'tan `curl
127.0.0.1:8004/metrics` **403** döndü (`{"detail":"metrik erişimi kapalı..."}`);
sebep Docker SNAT'ı (istek container'a köprü IP'sinden ulaşır). Kural özel ağları
kabul edecek şekilde genişletildi; port yalnız `127.0.0.1`'e yayınlandığı için
internetten erişim yoktur.

`/metrics` kimlik ara katmanında `public_paths` içindedir; oturum çerezi
gerektirmez. Kapı uç noktanın kendisinde uygulanır.

## 2. Metrik aileleri

### Döngü nabzı (tur bazlı)

| Metrik | Tip | Anlam |
|---|---|---|
| `scalper_loop_ticks_total{loop}` | counter | Döngünün tamamladığı tur sayısı |
| `scalper_loop_errors_total{loop,kind}` | counter | Tur içinde yakalanan hata (`kind` = istisna sınıfı) |
| `scalper_loop_last_tick_timestamp_seconds{loop}` | gauge | Son turun bitiş zamanı (epoch sn) |

Nabız, döngü gövdesinde turun **sonunda** (`await asyncio.sleep(...)` öncesi)
atılır; "tur başladı" değil "tur bitti" ölçülür. Tur ortasında kilitlenen döngü
bu yüzden `tick_age_seconds` ile yakalanır.

### Supervisor durumu (scrape anında `api_common`'dan okunur)

| Metrik | Tip | Anlam |
|---|---|---|
| `scalper_background_loop_up{loop}` | gauge | Kayıtlı canlı görev var mı (1/0) |
| `scalper_background_loop_restarts{loop}` | gauge | Ardışık yeniden başlatma denemesi |
| `scalper_background_loop_failed{loop}` | gauge | Kalıcı olarak başarısız (1/0) |
| `scalper_background_loop_failed_at_timestamp_seconds{loop}` | gauge | Kalıcı hataya düşme zamanı |
| `scalper_background_loop_tick_age_seconds{loop}` | gauge | Son turbdan bu yana geçen süre; `-1` = henüz tur yok |
| `scalper_background_loop_last_tick_timestamp_seconds{loop}` | gauge | Nabız zamanı (0 = hiç) |
| `scalper_background_tasks_running` | gauge | Süreçteki canlı background görev sayısı |
| `scalper_background_max_restarts` | gauge | İzin verilen en fazla ardışık restart |

Bu seriler **kopya tutmaz**: her scrape'te `api_common.background_snapshot()` ve
`metrics._beats` okunur. Etiket birleşmesi için `_start_background`, döngü
fonksiyonunu kayıt adına bağlar (`metrics.bind`), örn.
`beat("global_radar_connect_loop")` → `loop="global-radar"`.

### HTTP

| Metrik | Tip | Anlam |
|---|---|---|
| `scalper_http_requests_total{method,route,status}` | counter | İstek sayısı |
| `scalper_http_request_duration_seconds{method,route}` | histogram | Süre (5 ms – 10 s kovaları) |
| `scalper_http_requests_in_flight` | gauge | Eşzamanlı işlenen istek |

`route` etiketi **şablonlanır** (`/api/signals/12345` → `/api/signals/{signal_id}`),
böylece kardinalite patlamaz. `/metrics` isteğinin kendisi sayılmaz (döngüsel gürültü).

## 3. Scrape yapılandırması

Sunucuda backend Docker içinde ve `127.0.0.1:7681`/`8004` gibi loopback'e publish
edilmişse host'tan doğrudan okunur:

```yaml
# prometheus.yml
scrape_configs:
  - job_name: scalper-backend
    scrape_interval: 30s
    static_configs:
      - targets: ["127.0.0.1:8004"]
```

Prometheus ayrı bir container'daysa `127.0.0.1` **Prometheus'un kendisidir**;
bu durumda ya `network_mode: host`, ya aynı Docker ağında servis adı
(`http://backend:8004/metrics`) ya da token'lı dış adres kullanılır:

```bash
# .env.assistant / backend env
SCALPER_METRICS_TOKEN=<uzun-rastgele>
```
```yaml
  - job_name: scalper-backend
    metrics_path: /metrics
    params: {token: ["<uzun-rastgele>"]}
    static_configs:
      - targets: ["scalper.example.com:443"]
```

## 4. Grafana / uyarı sorguları

```promql
# Ölü döngü: canlı görev yok
scalper_background_loop_up == 0

# Takılmış döngü: 10 dakikadır tur yok (nabız atanlar için)
scalper_background_loop_tick_age_seconds > 600

# Kalıcı hata
scalper_background_loop_failed == 1

# Restart fırtınası
increase(scalper_background_loop_restarts[15m]) > 3

# Hata oranı (5 dk)
sum by (loop) (increase(scalper_loop_errors_total[5m])) > 0

# HTTP p95
histogram_quantile(0.95,
  sum by (le, route) (rate(scalper_http_request_duration_seconds_bucket[5m])))

# 5xx oranı
sum(rate(scalper_http_requests_total{status=~"5.."}[5m]))
  / sum(rate(scalper_http_requests_total[5m]))
```

Örnek uyarı kuralı:

```yaml
groups:
  - name: scalper
    rules:
      - alert: BackgroundLoopStalled
        expr: scalper_background_loop_tick_age_seconds > 900 and scalper_background_loop_up == 1
        for: 10m
        labels: {severity: warning}
        annotations:
          summary: "{{ $labels.loop }} 15 dakikadır tur atmadı"
      - alert: BackgroundLoopDead
        expr: scalper_background_loop_up == 0
        for: 5m
        labels: {severity: critical}
      - alert: BackgroundLoopPermanentlyFailed
        expr: scalper_background_loop_failed == 1
        labels: {severity: critical}
```

## 5. Doğrulama (elle)

```bash
curl -s http://127.0.0.1:8004/metrics | grep -c '^scalper_'        # aile sayısı
curl -s http://127.0.0.1:8004/metrics | grep '^scalper_loop_ticks_total'   # ilerliyor mu
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8004/metrics     # 200 beklenir
```

Testler: `backend/tests/test_metrics.py` (11 test)
- `/metrics` gövdesi ve aile adları
- Token kapısı (token yok → yalnız loopback; token var → zorunlu)
- Yol şablonlama (kardinalite)
- `beat` / `beat_error` / `bind`
- **Statik kalkan:** `while True` içeren her `*_loop` fonksiyonu `metrics.beat(...)`
  çağırmak zorunda — nabız sessizce kaybolursa CI kırmızı olur.

## 6. Bilinen sınırlar

- Nabız yalnız `*_loop` fonksiyonlarında var. Tek seferlik görevler
  (`backfill_symbol_history` vb.) `ticks` üretmez; canlılıkları
  `scalper_background_loop_up` ile izlenir.
- Uzun aralıklı döngülerde (örn. 30 dk) `tick_age_seconds` ilk turdan önce `-1`
  görünür — bu "bozuk" değil, "henüz tur yok" demektir.
- Tur içinde `continue` ile erken çıkan dallar nabız atmaz; o durumda
  `tick_age_seconds` artar (istenen davranış: iş yapılmayan tur "tamamlandı"
  sayılmaz).
