#!/usr/bin/env python3
"""cvd-collector konteynerinde İKİ işi birlikte çalıştırır.

NEDEN (2026-12-01): HFT işçisi ayrı `hft-worker` servisindeydi ama
`CRYPTOHFTDATA_API_KEY` o konteynere geçmiyordu (compose'da `${VAR:-}` boş
geliyordu) → işçi "api_key=False" ile bekliyordu, hiçbir sembol kalibre
edilmiyordu. Anahtar **cvd-collector** konteynerinde TANIMLI. Çözüm: işçiyi
aynı konteynerde çalıştır → anahtarı kopyalamaya gerek kalmaz.

DAVRANIŞ:
  * CVD onay collector'ı her zaman çalışır (ana iş).
  * HFT işçisi HFT_WORKER_ENABLED=true ise çalışır (vars. true).
  * İKİSİNDEN biri ölürse diğeri de durdurulur ve süreç 1 ile çıkar →
    `restart: unless-stopped` konteyneri yeniden başlatır (sessiz ölüm yok).
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("scalper.supervisor")

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CVD_CMD = [sys.executable, os.path.join(KOK, "scripts", "cvd_confirm_collector.py"),
           "--daemon", "--interval", os.getenv("CVD_COLLECT_INTERVAL_SEC", "600")]
HFT_CMD = [sys.executable, os.path.join(KOK, "scripts", "hft_inline_worker.py")]


def _worker_enabled() -> bool:
    return os.getenv("HFT_WORKER_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}


def main() -> None:
    procs: list[tuple[str, subprocess.Popen]] = []
    procs.append(("cvd", subprocess.Popen(CVD_CMD)))
    logger.info("supervisor: cvd basladi (pid=%s)", procs[-1][1].pid)
    if _worker_enabled():
        procs.append(("hft", subprocess.Popen(HFT_CMD)))
        logger.info("supervisor: hft worker basladi (pid=%s)", procs[-1][1].pid)
    else:
        logger.warning("supervisor: HFT_WORKER_ENABLED=false -> yalniz cvd calisir")

    def _durdur(*_a):
        for ad, p in procs:
            if p.poll() is None:
                p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _durdur)
    signal.signal(signal.SIGINT, _durdur)

    while True:
        for ad, p in procs:
            rc = p.poll()
            if rc is not None:
                logger.error("supervisor: '%s' cikti (kod=%s) -> konteyner yeniden baslatilacak", ad, rc)
                for _ad, other in procs:
                    if other.poll() is None:
                        other.terminate()
                sys.exit(1)
        time.sleep(5)


if __name__ == "__main__":
    main()
