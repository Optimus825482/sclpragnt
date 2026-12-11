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


class SnapshotRiseExemptTest(unittest.IsolatedAsyncioTestCase):
    """2026-12-11 (Erkan): rozet taraması işlemleri zaman-durdurma ve azami süreden muaf."""

    def _trade(self, key):
        return {"entry_price": 100.0, "entry_time": 1_000_000.0 - 45 * 60, "notification_key": key,
                "stop_loss": 95.0, "take_profit": 110.0}

    async def _run(self, key):
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._check_hold_exit(
                self._trade(key), "ATRY", 7, 1_000_000.0, 100.2, True, 100.2, {"max_hold_minutes": 120.0})
        return closed, close

    async def test_rozet_islemi_time_stop_ile_kapanmaz(self):
        self.assertTrue(auto_paper._time_stop_exempt({"notification_key": "sr:ATRY:TEMIZ:1"}))
        closed, close = await self._run("sr:ATRY:TEMIZ:1700000000000")
        self.assertFalse(closed)
        close.assert_not_awaited()

    async def test_diger_kaynak_time_stop_ile_kapanir(self):
        self.assertFalse(auto_paper._time_stop_exempt({"notification_key": "tt:ATRY:1"}))
        closed, close = await self._run("tt:ATRY:1700000000000")
        self.assertTrue(closed)
        self.assertEqual("time_stop", close.await_args.args[4])

    async def _run_late(self, key):
        trade = self._trade(key)
        trade["entry_time"] = 1_000_000.0 - 130 * 60
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "_close_trade", close):
            closed = await auto_paper._check_hold_exit(
                trade, "ATRY", 7, 1_000_000.0, 100.2, True, 100.2, {"max_hold_minutes": 120.0})
        return closed, close

    async def test_rozet_islemi_azami_surede_de_kapanmaz(self):
        closed, close = await self._run_late("sr:ATRY:TEMIZ:1700000000000")
        self.assertFalse(closed)
        close.assert_not_awaited()

    async def test_diger_kaynak_azami_surede_kapanir(self):
        closed, close = await self._run_late("tt:ATRY:1700000000000")
        self.assertTrue(closed)


class BadgeRestFallbackTest(unittest.TestCase):
    def test_badge_trades_refresh_stale_price_more_often(self):
        badge = {"notification_key": "sr:ACTTRY:V3.4.TEMIZ:1"}
        other = {"notification_key": "tt:ACTTRY:1"}
        self.assertEqual(auto_paper._rest_fallback_interval(other), auto_paper.REST_FALLBACK_INTERVAL_SEC)
        self.assertLessEqual(auto_paper._rest_fallback_interval(badge), 15.0)
        self.assertLess(auto_paper._rest_fallback_interval(badge), auto_paper._rest_fallback_interval(other))
