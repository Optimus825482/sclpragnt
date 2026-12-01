"""HFT inline işçisinin gerçekten başlatıldığını doğrular.

KÖK NEDEN (2026-12-01): app/hft_inline.py yazılmıştı ama main.py startup'ta
`_start_background(...)` çağrısı YOKTU → işçi hiç çalışmadı, panel
"Kalibrasyon: 0 sembol hazır" gösteriyordu, log'da tek satır yoktu.
"""

from __future__ import annotations

import pathlib

KOK = pathlib.Path(__file__).resolve().parents[1]


def test_hft_inline_worker_startup_ta_baslatiliyor():
    src = (KOK / "app" / "main.py").read_text(encoding="utf-8")
    assert "from app import hft_inline" in src
    assert "hft_inline.hft_inline_worker_loop," in src
    # _start_background CALLABLE bekler; parantezli cagri coroutine nesnesi verir
    # ve startup'ta TypeError ile backend'i dusurur (2026-12-01 deploy hatasi).
    assert "hft_inline.hft_inline_worker_loop()" not in src
    assert '"hft-inline-worker"' in src


def test_hft_inline_config_bayraklari_var():
    from app.config import config

    assert hasattr(config, "HFT_INLINE_WORKER")
    assert hasattr(config, "HFT_INLINE_INTERVAL_SEC")
    assert int(config.HFT_INLINE_INTERVAL_SEC) >= 5


def test_start_background_coroutine_nesnesini_reddeder():
    """Sözleşme kilidi: _start_background CALLABLE ister.

    2026-12-01 deploy hatası: `_start_background(loop())` coroutine nesnesi
    geçirdi → startup'ta TypeError → backend unhealthy → deploy düştü.
    """
    import pytest

    from app.api_common import _start_background

    async def dummy() -> None:  # pragma: no cover - yalnız tip kontrolü
        return None

    coro = dummy()
    try:
        with pytest.raises(TypeError):
            _start_background(coro, "test-name")
    finally:
        coro.close()
