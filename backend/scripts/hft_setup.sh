#!/bin/sh
# HFT araçlarını container'a kurar (redeploy sonrası tekrar çalıştır).
set -e
B=$(docker ps --format '{{.Names}}' | grep ^backend- | head -1)
[ -n "$B" ] || { echo "backend container bulunamadi"; exit 1; }
echo "container: $B"
docker exec -e HOME=/tmp "$B" pip install -q --target /tmp/deps pandas pyarrow
for f in hft_ingest.py hft_decay_probe.py hft_decay_report.py exit_exhaustion_backtest.py; do
  docker cp "/opt/hft/$f" "$B:/tmp/"
done
docker exec -e PYTHONPATH=/tmp/deps "$B" python -c "import sys;sys.path.insert(0,'/tmp');import hft_ingest;print('HAZIR')"
