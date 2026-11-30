"""Zaman-durdurma (time-stop) — 2026-11-30 ölçümüyle açılan çıkış kuralı.

Kanıt (`scripts/scan_engine_scorecard.py`, 180 gün / 3396 işlem):
`max_duration` ile kapanan 549 işlem ort. **-%1,06** ve tepe (MFE) yalnız
**+%0,83** → 74 dakika sonunda hâlâ kâra geçmemiş işlem neredeyse hiç dönmüyor.
Kural: 40 dk sonra kâr < %0,5 ise `time_stop` ile kapat.

Kullanıcı PLANI olan işlemler bu kuraldan MUAFTIR: plan kendi `exit_at`
zamanını taşır, genel zaman-durdurma plan niyetini ezmemelidir.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.routers import auto_paper


class TimeStopTest(unittest.IsolatedAsyncioTestCase):
    async def test_olu_islem_kapatilir(self):
        """45 dk sonunda kâr %0,2 → time_stop."""
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._hold_time_stop(
                "BTCTRY", 7, 1_000_000.0, 45.0, 100.2, True, 100.0)
        self.assertTrue(closed)
        self.assertEqual("time_stop", close.await_args.args[4])

    async def test_karli_islem_kapatilmaz(self):
        """Kâr eşiğin (%0,5) üzerindeyse dokunulmaz."""
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._hold_time_stop(
                "BTCTRY", 7, 1_000_000.0, 45.0, 101.2, True, 100.0)
        self.assertFalse(closed)
        close.assert_not_awaited()

    async def test_sure_dolmadan_kapatilmaz(self):
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._hold_time_stop(
                "BTCTRY", 7, 1_000_000.0, 10.0, 100.0, True, 100.0)
        self.assertFalse(closed)

    async def test_bayat_fiyatla_kapatilmaz(self):
        """D-02: taze olmayan fiyatla kapanış yok."""
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._hold_time_stop(
                "BTCTRY", 7, 1_000_000.0, 45.0, 100.0, False, 100.0)
        self.assertFalse(closed)

    async def test_plan_islemi_muaf(self):
        """Kullanıcı planı varsa zaman-durdurma devreye GİRMEZ."""
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._hold_time_stop(
                "BTCTRY", 7, 1_000_000.0, 90.0, 100.0, True, 100.0, is_plan_trade=True)
        self.assertFalse(closed)
        close.assert_not_awaited()

    async def test_kapatma_flag_i_sifirlanabilir(self):
        """AUTO_PAPER_TIME_STOP_MIN=0 → kural tamamen devre dışı (geri alma yolu)."""
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "AUTO_PAPER_TIME_STOP_MIN", 0.0), \
             patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._hold_time_stop(
                "BTCTRY", 7, 1_000_000.0, 999.0, 100.0, True, 100.0)
        self.assertFalse(closed)


if __name__ == "__main__":
    unittest.main()
