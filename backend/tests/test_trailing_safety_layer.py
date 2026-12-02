"""Trailing GÜVENLİK KATMANI (2026-12-02) — borsada zarar-kes + kalıcılık + bayat fiyat.

Ölçüm (reports/trailing_adaptive.md, 507 olay): tetik formülünü daraltmak kâr
farkı üretmedi; ölçülen tek fark kuyruk riski (-%48,8 → -%2,65, %2,5 stop ile).
Bu yüzden formül AYNI kaldı, yalnız güvenlik eklendi.
"""

from __future__ import annotations

import pathlib
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app import main as app_main
from app import trailing_guard as tg

KOK = pathlib.Path(__file__).resolve().parents[1]
MAIN = (KOK / "app" / "main.py").read_text(encoding="utf-8")
T0 = 1_000_000.0


def _st(entry=100.0):
    tg.reset_for_tests()
    return tg.enable(7, "YB_TRY", entry, giveback_pct=5, arm_profit_pct=1.0, now=T0)


class StopSeviyesiTest(unittest.TestCase):
    def test_silahlanmadan_once_girisin_yuzde_2_5_alti(self):
        st = _st()
        self.assertAlmostEqual(97.5, tg.desired_stop_price(st))
        self.assertAlmostEqual(97.5, tg.stop_move_target(st, 100.0, T0))

    def test_fiyata_cok_yakinsa_konmaz(self):
        st = _st()
        self.assertIsNone(tg.stop_move_target(st, 97.6, T0))  # %0,2'den yakın
        self.assertIsNone(tg.stop_move_target(st, 95.0, T0))  # zaten altında

    def test_silahlaninca_tetigin_yuzde_1_alti_ve_asla_inmez(self):
        st = _st()
        tg.evaluate(st, 110.0, now=T0)  # tepe 110, kazanç 10 → tetik = max(104.5, 104) = 104.5
        self.assertTrue(st.armed)
        self.assertAlmostEqual(104.5 * 0.99, tg.desired_stop_price(st))
        st.stop_price = 105.0  # daha yüksek bir stop zaten kurulu
        self.assertEqual(105.0, tg.desired_stop_price(st))

    def test_tasima_basamakli_ve_seyrek(self):
        st = _st()
        st.stop_order_id, st.stop_price, st.stop_moved_at = "1", 97.5, T0
        tg.evaluate(st, 110.0, now=T0)
        self.assertIsNone(tg.stop_move_target(st, 110.0, T0 + 30), "60 sn dolmadan taşınmaz")
        self.assertAlmostEqual(104.5 * 0.99, tg.stop_move_target(st, 110.0, T0 + 61))
        st.stop_price = 104.5 * 0.99
        tg.evaluate(st, 110.2, now=T0 + 120)  # tetik çok az yükseldi (< %0,5)
        self.assertIsNone(tg.stop_move_target(st, 110.2, T0 + 200))

    def test_yedek_satis_esigi(self):
        st = _st()
        self.assertFalse(tg.backup_sell_needed(st, 90.0), "stop hiç kurulmadıysa yedek satış yok")
        st.stop_price = 97.5
        self.assertFalse(tg.backup_sell_needed(st, 97.4))
        self.assertTrue(tg.backup_sell_needed(st, 97.5 * 0.997))

    def test_tetik_formulu_degismedi(self):
        st = _st()
        self.assertIsNone(tg.evaluate(st, 100.5, now=T0))  # silahlanmadı
        self.assertIsNone(tg.evaluate(st, 110.0, now=T0))
        self.assertAlmostEqual(104.5, st.trigger_price)
        self.assertEqual(tg.STATE_TRIGGER, tg.evaluate(st, 104.4, now=T0))


class KalicilikTest(unittest.TestCase):
    def test_kayit_ve_geri_yukleme(self):
        st = _st()
        tg.evaluate(st, 110.0, now=T0)
        st.stop_order_id, st.stop_price = "42", 103.0
        kayit = tg.to_record(st)
        tg.reset_for_tests()
        geri = tg.restore(kayit)
        self.assertIsNotNone(geri)
        self.assertTrue(geri.restored and geri.armed)
        self.assertEqual((110.0, "42", 103.0), (geri.peak_price, geri.stop_order_id, geri.stop_price))
        self.assertEqual(1, len(tg.all_states()))
        # Geri yüklenen koruma kuralı aynen uygular
        self.assertEqual(tg.STATE_TRIGGER, tg.evaluate(geri, 104.0, now=T0 + 500))

    def test_bozuk_kayit_ve_bellektekini_ezmeme(self):
        tg.reset_for_tests()
        self.assertIsNone(tg.restore({"user_id": 1}))
        st = _st()
        st.peak_price = 120.0
        ayni = tg.restore(dict(tg.to_record(st), peak_price=101.0))
        self.assertEqual(120.0, ayni.peak_price, "bellekteki canlı durum ezilmemeli")


class StopKurmaTest(unittest.IsolatedAsyncioTestCase):
    def _ortam(self, bakiye=10.0):
        return [
            patch.object(app_main, "_binance_creds_for_user_id", AsyncMock(return_value=("k", "s"))),
            patch.object(app_main, "get_symbol_filters", lambda *a, **k: {"step_size": 0.01, "min_qty": 0.01}),
            patch.object(
                app_main, "get_account_balance", lambda *a, **k: [{"asset": "YB", "free": bakiye, "locked": 0.0}]
            ),
            patch.object(app_main, "_trailing_persist", AsyncMock()),
        ]

    async def _kos(self, st, price, cancel, place, bakiye=10.0):
        ps = self._ortam(bakiye)
        for p in ps:
            p.start()
        try:
            with patch.object(app_main, "cancel_order", cancel), patch.object(app_main, "place_stop_loss_sell", place):
                await app_main._trailing_sync_stop(st, price)
        finally:
            for p in ps:
                p.stop()

    async def test_ilk_stop_kurulur(self):
        st = _st()
        cancel, place = MagicMock(), MagicMock(return_value={"order_id": "9"})
        await self._kos(st, 100.0, cancel, place)
        cancel.assert_not_called()
        args = place.call_args[0]
        self.assertAlmostEqual(97.5, args[4])
        self.assertAlmostEqual(97.5 * 0.985, args[5])  # limit, stop'un %1,5 altı
        self.assertEqual(("9", 97.5, ""), (st.stop_order_id, st.stop_price, st.stop_error))

    async def test_tasima_once_iptal_sonra_yeni(self):
        st = _st()
        st.stop_order_id, st.stop_price = "9", 97.5
        tg.evaluate(st, 110.0)
        cancel, place = MagicMock(), MagicMock(return_value={"order_id": "10"})
        await self._kos(st, 110.0, cancel, place)
        self.assertEqual("9", str(cancel.call_args[0][2]))
        self.assertEqual("10", st.stop_order_id)
        self.assertAlmostEqual(104.5 * 0.99, st.stop_price)

    async def test_yeni_emir_gitmezse_eski_seviye_geri_kurulur(self):
        st = _st()
        st.stop_order_id, st.stop_price = "9", 97.5
        tg.evaluate(st, 110.0)
        place = MagicMock(side_effect=[RuntimeError("red"), {"order_id": "11"}])
        await self._kos(st, 110.0, MagicMock(), place)
        self.assertEqual(2, place.call_count)
        self.assertEqual(("11", 97.5), (st.stop_order_id, st.stop_price))

    async def test_bakiye_yoksa_emir_gonderilmez(self):
        st = _st()
        place = MagicMock()
        await self._kos(st, 100.0, MagicMock(), place, bakiye=0.0)
        place.assert_not_called()
        self.assertIn("satılabilir miktar yok", st.stop_error)


class SatisYoluTest(unittest.IsolatedAsyncioTestCase):
    async def test_pozisyon_yoksa_ozel_hata(self):
        st = _st()
        with (
            patch.object(app_main, "_binance_creds_for_user_id", AsyncMock(return_value=("k", "s"))),
            patch.object(app_main, "get_symbol_filters", lambda *a, **k: {"step_size": 0.01, "min_qty": 0.01}),
            patch.object(app_main, "get_open_orders", lambda *a, **k: []),
            patch.object(app_main, "get_account_balance", lambda *a, **k: []),
            patch.object(app_main, "place_market_sell", MagicMock()) as sell,
        ):
            with self.assertRaises(app_main.TrailingNoPosition):
                await app_main._execute_trailing_sell(st, 90.0)
            sell.assert_not_called()

    async def test_emir_listesi_okunamazsa_kendi_stopu_iptal_edilir(self):
        st = _st()
        st.stop_order_id, st.stop_price = "77", 97.5
        cancel = MagicMock()

        def patla(*a, **k):
            raise RuntimeError("ağ")

        with (
            patch.object(app_main, "_binance_creds_for_user_id", AsyncMock(return_value=("k", "s"))),
            patch.object(app_main, "get_symbol_filters", lambda *a, **k: {"step_size": 0.01, "min_qty": 0.01}),
            patch.object(app_main, "get_open_orders", patla),
            patch.object(
                app_main, "get_account_balance", lambda *a, **k: [{"asset": "YB", "free": 5.0, "locked": 0.0}]
            ),
            patch.object(app_main, "cancel_order", cancel),
            patch.object(app_main, "place_market_sell", MagicMock(return_value={"orderId": 1})),
        ):
            out = await app_main._execute_trailing_sell(st, 104.0)
        self.assertEqual(["77"], out["cancelled"])
        self.assertIsNone(st.stop_order_id)


def test_dongu_guvenlik_adimlarini_icerir():
    i = MAIN.index("async def binance_trailing_guard_loop")
    blok = MAIN[i : i + 6000]
    assert "await _trailing_restore_all()" in blok
    assert "trailing_guard.PRICE_MAX_AGE_SEC" in blok
    assert "trailing_guard.backup_sell_needed(state, price)" in blok
    assert "await _trailing_sync_stop(state, price)" in blok
    assert "except TrailingNoPosition" in blok


def test_acilista_stop_kurulur_kapatmada_yerinde_kalir():
    i = MAIN.index("async def binance_trailing_enable")
    j = MAIN.index("async def binance_trailing_disable")
    assert "await _trailing_sync_stop(state, okunan[0])" in MAIN[i:j]
    kapat = MAIN[j : MAIN.index("@app.", j)]
    assert '"stop_left_on_exchange"' in kapat
    assert "cancel_order" not in kapat, "kapatma borsadaki zarar-kes emrini iptal etmemeli"
