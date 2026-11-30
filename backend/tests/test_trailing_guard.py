"""Sunucu tarafı trailing koruması — saf mantık testleri.

Kural: kâr `arm_profit_pct` (vars. %1) eşiğine ulaşmadan tetik YOK; silahlandıktan
sonra fiyat tepeden `giveback_pct` (vars. %35) geri çekilirse "trigger".
"""

from __future__ import annotations

import unittest

from app import trailing_guard as tg


class TrailingGuardTest(unittest.TestCase):
    def setUp(self):
        tg.reset_for_tests()

    def test_silahsizken_tetik_yok(self):
        st = tg.enable(1, "YB_TRY", 100.0, giveback_pct=35, arm_profit_pct=1.0)
        self.assertIsNone(tg.evaluate(st, 100.5))      # kâr %0,5 → silahsız
        self.assertFalse(st.armed)
        self.assertIsNone(tg.evaluate(st, 99.0))

    def test_kar_esiginde_silahlandi(self):
        st = tg.enable(1, "YB_TRY", 100.0, giveback_pct=35, arm_profit_pct=1.0)
        tg.evaluate(st, 101.2)                          # +%1,2 → silahlandı
        self.assertTrue(st.armed)
        self.assertAlmostEqual(101.2, st.peak_price, places=6)

    def test_tepeden_geri_cekilmede_tetik(self):
        # giveback %5 (alt sınır): tepe 104 → tetik fiyatı 98,8
        st = tg.enable(1, "YB_TRY", 100.0, giveback_pct=5, arm_profit_pct=1.0)
        tg.evaluate(st, 104.0)                          # tepe +%4
        self.assertTrue(st.armed)
        self.assertIsNone(tg.evaluate(st, 99.0))        # tepeden -%4,8 → tetik YOK
        self.assertEqual(tg.STATE_TRIGGER, tg.evaluate(st, 98.0))   # -%5,8 → TETİK

    def test_tetik_tek_kez(self):
        st = tg.enable(1, "YB_TRY", 100.0, giveback_pct=20, arm_profit_pct=1.0)
        tg.evaluate(st, 120.0)
        self.assertEqual(tg.STATE_TRIGGER, tg.evaluate(st, 90.0))
        self.assertIsNone(tg.evaluate(st, 80.0))        # ikinci satış yok
        self.assertEqual([], tg.all_states())           # tetiklenen döngüde görünmez

    def test_tepe_guncellenir(self):
        st = tg.enable(1, "YB_TRY", 100.0)
        tg.evaluate(st, 103.0)
        tg.evaluate(st, 102.0)
        tg.evaluate(st, 105.0)                          # yeni tepe
        self.assertAlmostEqual(105.0, st.peak_price, places=6)

    def test_arsiv_ve_liste(self):
        tg.enable(1, "YB_TRY", 100.0)
        tg.enable(2, "EU_TRY", 50.0)
        self.assertEqual(2, len(tg.all_states()))
        self.assertEqual(1, len(tg.snapshot(1)))
        self.assertTrue(tg.disable(1, "YB_TRY"))
        self.assertFalse(tg.disable(1, "YB_TRY"))
        self.assertEqual(1, len(tg.all_states()))

    def test_ayni_pozisyonda_ikinci_basista_tepe_korunur(self):
        st = tg.enable(1, "YB_TRY", 100.0)
        tg.evaluate(st, 110.0)
        again = tg.enable(1, "YB_TRY", 100.0, giveback_pct=25)
        self.assertAlmostEqual(110.0, again.peak_price, places=6)
        self.assertEqual(25.0, again.giveback_pct)

    def test_gecersiz_giris_reddedilir(self):
        with self.assertRaises(ValueError):
            tg.enable(1, "YB_TRY", 0)

    def test_giveback_sinirlanir(self):
        self.assertEqual(tg.GIVEBACK_PCT_MIN, tg.enable(1, "A_TRY", 1.0, giveback_pct=0.5).giveback_pct)
        self.assertEqual(tg.GIVEBACK_PCT_MAX, tg.enable(1, "B_TRY", 1.0, giveback_pct=500).giveback_pct)

    def test_snapshot_alanlari(self):
        st = tg.enable(1, "YB_TRY", 100.0, giveback_pct=35)
        tg.evaluate(st, 104.0)
        row = tg.snapshot(1)[0]
        self.assertEqual("YB_TRY", row["symbol"])
        self.assertEqual("YB", row["asset"])
        self.assertTrue(row["armed"])
        self.assertAlmostEqual(4.0, row["peak_gain_pct"], places=3)
        self.assertFalse(row["triggered"])


if __name__ == "__main__":
    unittest.main()
