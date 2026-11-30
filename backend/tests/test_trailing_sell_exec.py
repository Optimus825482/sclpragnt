"""Trailing tetik satışı — OCO yok / OCO var / satış başarısız yolları.

Kritik senaryo: OCO iptal edildikten sonra MARKET SELL hata verirse pozisyon
KORUMASIZ kalmamalı → önceki TP/SL ile OCO geri kurulur. OCO hiç yoksa
(pozisyon zaten korumasızdı) yalnız yüksek öncelikli log düşer.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app import main as app_main
from app import trailing_guard as tg


def _state():
    return tg.enable(7, "YB_TRY", 4.0, giveback_pct=35, arm_profit_pct=1.0)


class TrailingSellExecTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tg.reset_for_tests()      # testler arası guard state sızmasın

    def _patch_common(self, orders):
        return [
            patch.object(app_main, "_binance_creds_for_user_id",
                         AsyncMock(return_value=("key", "secret"))),
            patch.object(app_main, "get_symbol_filters", lambda *a, **k: {
                "step_size": 0.0001, "min_qty": 0.0001}),
            patch.object(app_main, "get_open_orders", lambda *a, **k: orders),
            patch.object(app_main, "get_account_balance", lambda *a, **k: [
                {"asset": "YB", "free": 10.0, "locked": 0.0}]),
        ]

    async def test_oco_yoksa_satis_yapilir_iptal_yok(self):
        st = _state()
        cancel = MagicMock()
        sell = MagicMock(return_value={"orderId": 1})
        patches = self._patch_common([])
        for p in patches:
            p.start()
        try:
            with patch.object(app_main, "cancel_order", cancel), \
                 patch.object(app_main, "place_market_sell", sell):
                out = await app_main._execute_trailing_sell(st, 5.0)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual([], out["cancelled"])
        cancel.assert_not_called()
        sell.assert_called_once()

    async def test_oco_varsa_once_iptal_edilir(self):
        st = _state()
        orders = [{"orderId": 111, "type": "LIMIT_MAKER", "price": "4.6",
                   "stopPrice": "3.8", "orderList": []}]
        cancel = MagicMock()
        sell = MagicMock(return_value={"orderId": 2})
        patches = self._patch_common(orders)
        for p in patches:
            p.start()
        try:
            with patch.object(app_main, "cancel_order", cancel), \
                 patch.object(app_main, "place_market_sell", sell):
                out = await app_main._execute_trailing_sell(st, 5.0)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(["111"], out["cancelled"])
        self.assertEqual(1, cancel.call_count)

    async def test_satis_bozulursa_oco_geri_kurulur(self):
        st = _state()
        orders = [{"orderId": 222, "type": "LIMIT_MAKER", "price": "4.6",
                   "stopPrice": "3.8"}]
        oco = MagicMock(return_value={"ok": True})
        patches = self._patch_common(orders)
        for p in patches:
            p.start()
        try:
            with patch.object(app_main, "cancel_order", MagicMock()), \
                 patch.object(app_main, "place_market_sell", MagicMock(side_effect=RuntimeError("ag hatasi"))), \
                 patch.object(app_main, "place_oco_sell", oco):
                with self.assertRaises(RuntimeError):
                    await app_main._execute_trailing_sell(st, 5.0)
        finally:
            for p in patches:
                p.stop()
        oco.assert_called_once()
        args = oco.call_args.args
        self.assertEqual("YB_TRY", args[2])          # symbol
        self.assertAlmostEqual(4.6, float(args[4]))  # TP
        self.assertAlmostEqual(3.8, float(args[5]))  # SL

    async def test_satis_bozulursa_ve_oco_yoksa_geri_kurma_yok(self):
        st = _state()
        oco = MagicMock()
        patches = self._patch_common([])
        for p in patches:
            p.start()
        try:
            with patch.object(app_main, "cancel_order", MagicMock()), \
                 patch.object(app_main, "place_market_sell", MagicMock(side_effect=RuntimeError("x"))), \
                 patch.object(app_main, "place_oco_sell", oco):
                with self.assertRaises(RuntimeError):
                    await app_main._execute_trailing_sell(st, 5.0)
        finally:
            for p in patches:
                p.stop()
        oco.assert_not_called()

    async def test_satilabilir_miktar_yoksa_hata(self):
        st = _state()
        patches = self._patch_common([])
        for p in patches:
            p.start()
        try:
            with patch.object(app_main, "get_account_balance", lambda *a, **k: [
                    {"asset": "YB", "free": 0.0, "locked": 0.0}]), \
                 patch.object(app_main, "place_market_sell", MagicMock()):
                with self.assertRaises(RuntimeError):
                    await app_main._execute_trailing_sell(st, 5.0)
        finally:
            for p in patches:
                p.stop()

    async def test_acilista_iptal_edilen_oco_satista_geri_kurulur(self):
        """Emirler AÇILIŞTA iptal edildiği için tetikte liste boş olabilir →
        geri kurma, guard state'inde saklanan TP/SL ile yapılır."""
        st = _state()
        tg.set_cancel_context(st, ["111", "112"], 4.6, 3.8)
        oco = MagicMock(return_value={"ok": True})
        patches = self._patch_common([])          # tetik anında açık emir YOK
        for p in patches:
            p.start()
        try:
            with patch.object(app_main, "cancel_order", MagicMock()),                  patch.object(app_main, "place_market_sell", MagicMock(side_effect=RuntimeError("x"))),                  patch.object(app_main, "place_oco_sell", oco):
                with self.assertRaises(RuntimeError):
                    await app_main._execute_trailing_sell(st, 5.0)
        finally:
            for p in patches:
                p.stop()
        oco.assert_called_once()
        args = oco.call_args.args
        self.assertAlmostEqual(4.6, float(args[4]))
        self.assertAlmostEqual(3.8, float(args[5]))


if __name__ == "__main__":
    unittest.main()
