#!/bin/sh
# Kullanim: sh /opt/hft/run.sh ingest --days 90 --limit 400 --workers 8
#           sh /opt/hft/run.sh report --days 90
set -e
B=$(docker ps --format '{{.Names}}' | grep ^backend- | head -1)
[ -n "$B" ] || { echo "backend container bulunamadi"; exit 1; }
if [ -f /opt/hft/api_key ]; then K=$(cat /opt/hft/api_key); else K="$CRYPTOHFTDATA_API_KEY"; fi
[ -n "$K" ] || { echo "api_key yok: echo 'ANAHTAR' > /opt/hft/api_key"; exit 1; }
MODE=${1:-ingest}; shift 2>/dev/null || true
if [ "$MODE" = "report" ]; then
  exec docker exec -e PYTHONPATH=/tmp/deps -e CRYPTOHFTDATA_API_KEY="$K" \
    "$B" python /tmp/hft_decay_report.py "$@"
fi
exec docker exec -e PYTHONPATH=/tmp/deps -e HFT_CACHE=/tmp/hftcache \
  -e CRYPTOHFTDATA_API_KEY="$K" "$B" python /tmp/hft_ingest.py "$@"
