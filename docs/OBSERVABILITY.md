# Gözlemlenebilirlik (Prometheus / `/metrics`)

**Durum:** 2026-11-29'da eklendi, **2026-11-30'da üretimde çalışır durumda**
(`scalper.erkanerdem.online` sunucusunda Prometheus scrape ediyor). Öncesinde
sistemde **tek bir metrik yoktu** (`prometheus|/metrics|sentry` araması 0 sonuç) —
70+ arka plan döngüsü çalışıyordu ama bir döngünün sessizce takıldığını görmenin
yolu yoktu.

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

## 3. Üretim kurulumu (2026-11-30, çalışıyor)

Mimari: **backend portu yalnız loopback'e yayınlanır** → Prometheus host ağında
(`--network host`) tek konteyner olarak çalışır, `127.0.0.1:8004/metrics`'i scrape
eder. Gateway/nginx'e yol EKLENMEZ (dışarıdan `/metrics` hâlâ 404), token
gerekmez.

### 3.1 Uygulama tarafı (`docker-compose.yaml`)

```yaml
  backend:
    ports:
      - "127.0.0.1:8004:8004"   # yalnız loopback; internetten erişilemez
```

### 3.2 Prometheus (sunucuda, tek konteyner)

Kaynak tavanları: **256 MB RAM / 0.5 CPU**, retention **7 gün / 512 MB**, UI
**yalnız loopback** (`--web.listen-address=127.0.0.1:9090`).

```bash
docker run -d --name prometheus --restart unless-stopped \
  --network host --memory 256m --memory-swap 256m --cpus 0.5 \
  -v /opt/prometheus:/etc/prometheus:ro -v prometheus-data:/prometheus \
  prom/prometheus:latest \
  --config.file=/etc/prometheus/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=7d \
  --storage.tsdb.retention.size=512MB \
  --web.listen-address=127.0.0.1:9090
```

Konfigürasyon **repoda sürümlü** — sunucuda elle dosya yazmaya gerek yok:

```bash
# observability/ dizininden (config + 5 uyarı kuralı)
curl -fsSL https://raw.githubusercontent.com/Optimus825482/sclpragnt/main/observability/prometheus.yml -o /opt/prometheus/prometheus.yml
curl -fsSL https://raw.githubusercontent.com/Optimus825482/sclpragnt/main/observability/alerts.yml -o /opt/prometheus/alerts.yml

docker exec prometheus promtool check rules /etc/prometheus/alerts.yml   # SUCCESS: 5 rules found
docker kill -s HUP prometheus                                          # config'i yeniden yükle
```

> `--web.enable-lifecycle` AÇIK DEĞİL: reload `SIGHUP` ile yapılır (`docker kill -s HUP`).
> Config değişikliğinden sonra SIGHUP şart; aksi hâlde eski config bellekte kalır.

### 3.3 Token'lı alternatif (port yayını istemiyorsanız)

Backend'i aynı Docker ağında servis adıyla scrape edip token kullanın:

```yaml
scrape_configs:
  - job_name: scalper-backend
    metrics_path: /metrics
    params: {token: ["<uzun-rastgele>"]}
    static_configs:
      - targets: ["backend:8004"]
```
```bash
# backend env
SCALPER_METRICS_TOKEN=<uzun-rastgele>
```

### 3.4 Ölçülen sonuçlar (2026-11-30, üretim)

| Kontrol | Sonuç |
|---|---|
| `curl -s 127.0.0.1:8004/metrics \| wc -l` | 333 satır, **15 metrik ailesi** |
| Nabız atan döngü | **11** (`ma-buy-tracker` 3 tur, `real-exit-reminder` 2 tur …) |
| Prometheus hedefi | `/api/v1/targets` → **`"health":"up"`** |
| Uyarı kuralları | `promtool` → **SUCCESS: 5 rules found**, API'de grup `scalper` + 5 kural |
| Dış erişim | `https://…/metrics` → **404** (gateway yönlendirmiyor) |

## 4. Uyarı kuralları ve sorgular

Kuralların tek kaynağı: **`observability/alerts.yml`** (5 kural).

| Kural | Koşul | Süre | Önem |
|---|---|---|---|
| `DonguTakildi` | `scalper_background_loop_tick_age_seconds > 900` | 10 dk | warning |
| `DonguOlu` | `scalper_background_loop_up == 0` | 5 dk | critical |
| `DonguKaliciHata` | `scalper_background_loop_failed == 1` | — | critical |
| `DonguRestartFirtinasi` | `increase(scalper_background_loop_restarts[15m]) > 3` | — | warning |
| `HTTP5xx` | `sum(rate(scalper_http_requests_total{status=~"5.."}[5m])) > 0.2` | 10 dk | warning |

Eşik gerekçeleri: en uzun döngü aralığı 30 dk (retention/eğitim) → takılma eşiği
15 dk; 5xx için **oran değil mutlak hız** kullanılır (trafik sıfıra yakınken oran
bölmesi yanlış alarm üretiyordu).

Bildirim kanalı **yok**: uyarılar Prometheus UI'da (`/alerts`) yanar. E-posta /
Telegram için Alertmanager veya cron+curl köprüsü gerekir (bilinçli olarak
kurulmadı — ~80 MB ek yük).

Sorgu örnekleri:

```promql
scalper_background_loop_up == 0
scalper_background_loop_tick_age_seconds > 600
scalper_background_loop_failed == 1
increase(scalper_background_loop_restarts[15m]) > 3
sum by (loop) (increase(scalper_loop_errors_total[5m])) > 0
histogram_quantile(0.95,
  sum by (le, route) (rate(scalper_http_request_duration_seconds_bucket[5m])))
sum(rate(scalper_http_requests_total{status=~"5.."}[5m]))
  / sum(rate(scalper_http_requests_total[5m]))
```

## 5. Doğrulama (elle)

```bash
# Uygulama tarafı
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8004/metrics   # 200
curl -s http://127.0.0.1:8004/metrics | grep -c '^scalper_'           # aile sayısı
curl -s http://127.0.0.1:8004/metrics | grep '^scalper_loop_ticks_total'  # artıyor mu

# Prometheus tarafı
curl -s http://127.0.0.1:9090/api/v1/targets | grep -o '"health":"[a-z]*"'   # "up"
curl -s http://127.0.0.1:9090/api/v1/rules | grep -o '"name":"[A-Za-z0-9]*"'
curl -s http://127.0.0.1:9090/api/v1/alerts                                  # yanan uyarılar
```

UI'ya erişim (dışarı kapalı): `ssh -L 9090:127.0.0.1:9090 root@<sunucu>` →
`http://localhost:9090`.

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
