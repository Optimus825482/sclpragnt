# Self-hosted GitHub Actions runner (CI)

> **Durum (2026-11-29):** GitHub Actions faturalama kilidi nedeniyle 2026-10-15'ten beri
> hiçbir CI koşusu başlamadı (tüm koşular 3-5 sn'de `The job was not started because
> your account is locked due to a billing issue` ile düşüyordu). Bu yüzden CI kendi
> runner'ımıza taşındı. `.github/workflows/backend-tests.yml` üç job'ı da
> `[self-hosted, linux, x64, scalper-ci]` etiketleriyle çalıştırır.

---

## 1. Runner nereye kurulmalı?

| Seçenek | Artı | Eksi | Karar |
|---|---|---|---|
| **Ayrı küçük VPS** (2 vCPU / 4 GB / 40 GB, Ubuntu 22.04-24.04) | Üretimden tamamen izole; gece de çalışır | Aylık ~5 EUR | **Önerilen** |
| **Üretim sunucusu** (Coolify host'u) | Ek maliyet yok, Docker hazır | CI, trading döngüleriyle CPU/RAM paylaşır; `npm run build` 1-2 GB RAM ister; runner `docker` grubunda olduğu için CI job'u tüm konteynerleri ve DB volume'unu görebilir | Sadece kaynak bolsa (`nproc` ≥ 4, `free -h` ≥ 4 GB boş) |
| **Geliştirme makinesi / WSL2** | Ücretsiz, hemen kurulur | Makine kapalıyken CI kuyrukta bekler; Windows'ta **native** runner servis konteynerlerini desteklemez | Acil çözüm / yedek |

Windows'ta native runner **kullanılamaz**: workflow `services: postgres` tanımlıyor, bu da Linux konteyneri gerektirir. Windows'ta çalışacaksan WSL2 içine kur (Docker Desktop → Settings → Resources → WSL integration açık).

## 2. Ön koşullar

- Linux x64 (Ubuntu 22.04/24.04 test edildi)
- Docker Engine 24+ (servis konteynerleri için **zorunlu**)
- 2 vCPU / 4 GB RAM / 40 GB disk (runner + Docker imajları + pip/npm cache)
- Dışa erişim: `github.com`, `api.github.com`, `objects.githubusercontent.com`, `ghcr.io`, Docker Hub
- Repo **private** (public olursa fork PR'ları runner'da kod çalıştırabilir — bkz. bölüm 7)

## 3. Kurulum (Ubuntu)

### 3.1 Docker ve runner kullanıcısı

```bash
# Docker yoksa (kurulum script'ini çalıştırmadan önce gözden geçirin):
curl -fsSL https://get.docker.com | sudo sh
sudo systemctl enable --now docker
sudo docker run --rm hello-world

# Runner root olarak DEĞİL, kendi kullanıcısıyla çalışır:
sudo adduser --disabled-password --gecos "" ghrunner
sudo usermod -aG docker ghrunner
```

> `docker` grubuna üye olmak pratikte **root yetkisi** demektir. Bu yüzden runner'ı üretim host'unda çalıştırmadan önce bölüm 7'yi okuyun.

### 3.2 Runner paketini indir

```bash
sudo -iu ghrunner
mkdir -p ~/actions-runner && cd ~/actions-runner

# Sürümü https://github.com/actions/runner/releases adresinden güncelleyin:
VER=2.334.0
curl -fsSL -o runner.tar.gz \
  "https://github.com/actions/runner/releases/download/v${VER}/actions-runner-linux-x64-${VER}.tar.gz"
tar xzf runner.tar.gz
```

### 3.3 Kayıt token'ı

GitHub → **Settings → Actions → Runners → New self-hosted runner** ekranındaki token'ı kullanın (1 saat geçerlidir). Alternatif olarak:

```bash
gh api -X POST /repos/<owner>/<repo>/actions/runners/registration-token --jq .token
```

### 3.4 Yapılandır ve servis olarak kur

```bash
cd ~/actions-runner
./config.sh \
  --url https://github.com/<owner>/<repo> \
  --token <REGISTRATION_TOKEN> \
  --name scalper-ci-1 \
  --labels scalper-ci \
  --work _work \
  --unattended --replace

exit   # ghrunner kabuğundan çık
sudo /home/ghrunner/actions-runner/svc.sh install ghrunner
sudo /home/ghrunner/actions-runner/svc.sh start
sudo /home/ghrunner/actions-runner/svc.sh status
```

`--labels scalper-ci` yalnız **ek** etikettir; `self-hosted`, `linux`, `x64` otomatik gelir. Workflow'un aradığı dörtlü tam olarak budur.

Log takibi:

```bash
journalctl -u 'actions.runner.*' -f
```

## 4. Doğrulama

1. GitHub → Settings → Actions → Runners: `scalper-ci-1` **Idle** görünmeli, etiketler `self-hosted, linux, x64, scalper-ci`.
2. Actions → **ci** → **Run workflow** (workflow'a `workflow_dispatch` eklendi).
3. Beklenen: 3 job (pytest matrisi 3.11 → 3.13 sıralı, frontend, frontend-lint). İlk koşu `pgvector/pgvector:pg17-bookworm` imajını ve pip paketlerini indirdiği için 5-10 dk sürer; sonrakiler hızlıdır.

Runner host'unda hızlı kontrol:

```bash
sudo -u ghrunner docker info --format '{{.ServerVersion}}'
ss -ltn | grep 55432 || echo 'port 55432 boş (beklenen)'
df -h /home/ghrunner
```

## 5. Neden host portu 55432?

`services.postgres` host'a `55432:5432` olarak publish edilir ve `DATABASE_URL` bu portu kullanır. Nedeni: runner geliştirme makinesinde veya WSL2'de çalışıyorsa host'ta 5432'de **yerel bir Postgres** olabilir; o durumda servis konteyneri `port is already allocated` ile başlamaz. 55432 bu çakışmayı önler. Testler `DATABASE_URL` üzerinden bağlanır, kodda sabit port yoktur.

## 6. Bakım

Runner kendini otomatik günceller (`--disableupdate` kullanmayın). Haftalık temizlik (runner host'unda; **üretim host'uysa `docker` komutlarını Coolify bakım penceresinde çalıştırın**):

```bash
docker image prune -af --filter 'until=168h'
docker container prune -f
find /home/ghrunner/actions-runner/_work -mindepth 1 -maxdepth 1 -mtime +7 -exec rm -rf {} +
pip cache purge 2>/dev/null || true
```

İzlenmesi gerekenler: disk (`docker system df`), runner servis durumu, kuyrukta bekleyen job sayısı.

## 7. Güvenlik

- Repo private kalsın. Public olursa **fork PR'ları** runner'da keyfi kod çalıştırabilir; o senaryoda `--ephemeral` (tek job sonrası kendini siler) + ayrı, ağdan izole runner gerekir.
- `pull_request_target` **kullanmayın** — secrets + fork kodu birleşimi klasik sızıntı yoludur.
- Runner kullanıcısı root değil ama `docker` grubunda; pratikte host'ta root. Üretim host'unda çalıştırıyorsanız CI job'u DB volume'unu ve `.env` dosyalarını okuyabilir.
- Kayıt token'ı 1 saat geçerlidir; sızarsa Settings → Runners → ilgili runner'ı **Remove**.
- Runner `.credentials` dosyası `/home/ghrunner/actions-runner/.credentials` altındadır; yedeklemeyin, paylaşmayın.

## 8. Sorun giderme

| Belirti | Neden / çözüm |
|---|---|
| Job "Waiting for a runner to pick up this job" | Etiket uyuşmazlığı veya runner offline: `svc.sh status`, `journalctl -u 'actions.runner.*'` |
| `docker: command not found` / servis konteyneri başlamıyor | Docker yok veya `ghrunner` docker grubunda değil: `sudo -u ghrunner docker ps` |
| `port is already allocated` (55432) | Host'ta başka bir süreç: `ss -ltnp \| grep 55432` |
| Job 60 dk sonra `timeout-minutes` ile düşüyor | Asılı test; `pytest-timeout` (120 sn) zaten var, job limitini düşürmeyin |
| Disk doldu | `docker system df`, bölüm 6 temizliği |
| Runner kendini güncelleyemiyor | `~/actions-runner` sahibi `ghrunner` olmalı |

## 9. Geri dönüş (runner arızalıysa)

`.github/workflows/backend-tests.yml` içindeki **üç** `runs-on` satırını `ubuntu-latest` yapmak yeterli (dosyanın başındaki nota bakın). GitHub-hosted runner'lar faturalama düzeldiğinde yeniden çalışır.
