"""Sunucu kapasitesi ölçümü — "kaç paralel işçi kaldırır?" sorusuna ölçülü cevap.

KULLANIM (sunucuda):
    docker exec $(docker ps -q -f name=cvd-collector | head -1) \
        python scripts/server_capacity.py
veya doğrudan host'ta:
    python3 backend/scripts/server_capacity.py

ÖLÇTÜĞÜ: çekirdek, yük (1/5/15 dk), RAM/swap, disk, en çok RAM yiyen süreçler,
konteyner limitleri (varsa), Docker konteyner özeti (docker varsa) ve
HFT_QUEUE_PARALLEL için öneri.

Prensipler:
  * Linux'ta /proc okur (bağımlılık yok); Windows/macOS'ta zarifçe düşer.
  * Hiçbir şeyi değiştirmez, yalnız okur (salt-okunur).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _oku(yol: str) -> str:
    try:
        return Path(yol).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def cpu_cekirdek() -> int:
    return os.cpu_count() or 1


def yuk() -> tuple[float, float, float] | None:
    try:
        a, b, c = _oku("/proc/loadavg").split()[:3]
        return float(a), float(b), float(c)
    except (ValueError, OSError):
        try:
            return os.getloadavg()  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return None


def cpu_yuzde(ornek_sn: float = 1.0) -> float | None:
    """Kısa örnekle toplam CPU kullanımı (yüzde)."""
    def anlik() -> tuple[int, int] | None:
        satir = _oku("/proc/stat").splitlines()
        if not satir:
            return None
        alanlar = satir[0].split()[1:]
        if len(alanlar) < 4:
            return None
        deger = [int(x) for x in alanlar]
        toplam = sum(deger)
        bos = deger[3] + (deger[4] if len(deger) > 4 else 0)
        return toplam, bos

    ilk = anlik()
    if ilk is None:
        return None
    time.sleep(ornek_sn)
    son = anlik()
    if son is None:
        return None
    d_toplam = max(1, son[0] - ilk[0])
    d_bos = son[1] - ilk[1]
    return max(0.0, min(100.0, (1 - d_bos / d_toplam) * 100))


def ram() -> dict:
    bilgi: dict[str, float] = {}
    for satir in _oku("/proc/meminfo").splitlines():
        if ":" not in satir:
            continue
        ad, deger = satir.split(":", 1)
        parca = deger.strip().split()
        if parca and parca[0].isdigit():
            bilgi[ad] = int(parca[0]) / 1024.0  # MiB
    if not bilgi:
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            durum = MEMORYSTATUSEX()
            durum.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(durum))  # type: ignore[attr-defined]
            return {"toplam": durum.ullTotalPhys / 2**20, "bos": durum.ullAvailPhys / 2**20,
                    "kullanilan": (durum.ullTotalPhys - durum.ullAvailPhys) / 2**20, "swap_bos": 0.0}
        except Exception:  # noqa: BLE001
            return {}
    toplam = bilgi.get("MemTotal", 0.0)
    bos = bilgi.get("MemAvailable", bilgi.get("MemFree", 0.0))
    swap_t = bilgi.get("SwapTotal", 0.0)
    swap_b = bilgi.get("SwapFree", 0.0)
    return {"toplam": toplam, "bos": bos, "kullanilan": toplam - bos,
            "swap_toplam": swap_t, "swap_bos": swap_b}


def en_cok_ram(n: int = 6) -> list[tuple[float, str]]:
    """(MiB, isim) listesi — /proc üzerinden (Linux)."""
    sonuc: list[tuple[float, str]] = []
    try:
        for pid_dizin in Path("/proc").iterdir():
            if not pid_dizin.name.isdigit():
                continue
            durum = _oku(f"/proc/{pid_dizin.name}/status")
            if not durum:
                continue
            ad, rss = "", 0.0
            for satir in durum.splitlines():
                if satir.startswith("Name:"):
                    ad = satir.split(":", 1)[1].strip()
                elif satir.startswith("VmRSS:"):
                    rss = float(satir.split()[1]) / 1024.0
            if rss > 0:
                sonuc.append((rss, f"{pid_dizin.name} {ad}"))
    except OSError:
        return []
    sonuc.sort(reverse=True)
    return sonuc[:n]


def disk(yollar: tuple[str, ...] = ("/", "/data", "/app")) -> list[str]:
    satirlar = []
    for yol in yollar:
        if not os.path.exists(yol):
            continue
        try:
            k = shutil.disk_usage(yol)
        except OSError:
            continue
        satirlar.append(f"{yol}: {k.used / 2**30:.1f}/{k.total / 2**30:.1f} GiB "
                        f"(%{100 * k.used / k.total:.0f} dolu, {k.free / 2**30:.1f} GiB boş)")
    return satirlar


def docker_ozet() -> list[str]:
    try:
        cikti = subprocess.run(["docker", "stats", "--no-stream", "--format",
                                "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"],
                               capture_output=True, text=True, timeout=12)
    except Exception:  # noqa: BLE001
        return ["(docker yok / erişilemedi)"]
    if cikti.returncode != 0:
        return ["(docker stats alınamadı)"]
    return [s for s in cikti.stdout.strip().splitlines() if s]


def oneri(cekirdek: int, yuk1: float | None, ram_bilgi: dict) -> list[str]:
    """HFT_QUEUE_PARALLEL / kline paralelliği için ölçülü öneri."""
    oneriler: list[str] = []
    bos_cekirdek = cekirdek - (yuk1 or 0.0)
    ram_bos = ram_bilgi.get("bos", 0.0)
    # İşçi bir işte ~120-200 MB RAM harcıyor (pyarrow + 20k mum).
    ram_izin = int(max(0, (ram_bos - 400)) // 200)
    cpu_izin = int(max(0, bos_cekirdek - 0.5))
    onerilen = max(1, min(4, min(ram_izin or 1, cpu_izin or 1)))
    oneriler.append(f"boş çekirdek ≈ {bos_cekirdek:.1f} · boş RAM ≈ {ram_bos:.0f} MiB")
    oneriler.append(f"RAM izni ≈ {ram_izin} paralel iş · CPU izni ≈ {cpu_izin} paralel iş")
    oneriler.append(f"ÖNERİ: HFT_QUEUE_PARALLEL={onerilen} (önce 2 ile başla, "
                    f"yük 1 dk < {cekirdek * 0.7:.1f} kalıyorsa artır)")
    if ram_bilgi.get("swap_bos") is not None and ram_bilgi.get("swap_toplam"):
        oneriler.append(f"swap: {ram_bilgi['swap_toplam'] - ram_bilgi.get('swap_bos', 0):.0f}/"
                        f"{ram_bilgi['swap_toplam']:.0f} MiB kullanımda")
    return oneriler


def main() -> None:
    cekirdek = cpu_cekirdek()
    y = yuk()
    r = ram()
    print("=== SUNUCU KAPASİTESİ ===")
    print(f"çekirdek        : {cekirdek}")
    if y:
        print(f"yük (1/5/15 dk) : {y[0]:.2f} / {y[1]:.2f} / {y[2]:.2f}  "
              f"→ çekirdek başına {y[0] / cekirdek:.2f}")
    cpu = cpu_yuzde()
    if cpu is not None:
        print(f"CPU kullanımı   : %{cpu:.1f} (1 sn örnek)")
    if r:
        print(f"RAM             : {r['kullanilan']:.0f}/{r['toplam']:.0f} MiB "
              f"(%{100 * r['kullanilan'] / r['toplam']:.0f} dolu, {r['bos']:.0f} MiB boş)")
        if r.get("swap_toplam"):
            print(f"swap            : {r['swap_toplam'] - r.get('swap_bos', 0):.0f}/"
                  f"{r['swap_toplam']:.0f} MiB")
    for satir in disk():
        print(f"disk            : {satir}")
    print("\nen çok RAM kullanan süreçler (MiB):")
    for mib, ad in en_cok_ram():
        print(f"  {mib:8.1f}  {ad}")
    print("\ndocker konteynerleri (CPU% · RAM):")
    for satir in docker_ozet():
        print(f"  {satir}")
    print("\n--- öneri ---")
    for satir in oneri(cekirdek, y[0] if y else None, r):
        print(satir)
    if y and y[0] > cekirdek:
        print("UYARI: yük 1 dk çekirdek sayısını AŞIYOR — paralelliği artırma, önce kaynağı azalt.")
        sys.exit(0)


if __name__ == "__main__":
    main()
