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
        # giveback %5 + KÂR KİLİDİ: tepe 104, giriş 100 → ATR eşiği 98,8 ama
        # kârın %60'ı korunur → tetik 101,6 (hangisi DARSA o).
        st = tg.enable(1, "YB_TRY", 100.0, giveback_pct=5, arm_profit_pct=1.0)
        tg.evaluate(st, 104.0)                          # tepe +%4
        self.assertTrue(st.armed)
        self.assertAlmostEqual(101.6, st.trigger_price, places=3)
        self.assertIsNone(tg.evaluate(st, 102.0))
        self.assertEqual(tg.STATE_TRIGGER, tg.evaluate(st, 101.5))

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

    def test_auto_giveback_atr_ile_olceklenir(self):
        """Sabit %35 yerine ATR tabanlı eşik: 1,2 × ATR, [%2..%25]."""
        self.assertAlmostEqual(2.0, tg.auto_giveback_pct(0.87))    # KAITO 15m ATR %0,87
        self.assertAlmostEqual(6.1, tg.auto_giveback_pct(5.12))    # RETRY 15m ATR %5,12
        self.assertAlmostEqual(2.4, tg.auto_giveback_pct(2.0))
        self.assertAlmostEqual(25.0, tg.auto_giveback_pct(40.0))   # üst kırpma
        self.assertAlmostEqual(2.0, tg.auto_giveback_pct(0.1))     # alt kırpma

    def test_auto_giveback_atr_yoksa_guvenli_varsayilan(self):
        self.assertAlmostEqual(tg.AUTO_GIVEBACK_FALLBACK_PCT, tg.auto_giveback_pct(None))
        self.assertAlmostEqual(tg.AUTO_GIVEBACK_FALLBACK_PCT, tg.auto_giveback_pct(0))

    def test_giveback_kaynagi_snapshot_ta(self):
        st = tg.enable(1, "YB_TRY", 100.0)
        st.giveback_pct = tg.auto_giveback_pct(5.0)
        st.giveback_source = "atr"
        row = tg.snapshot(1)[0]
        self.assertEqual("atr", row["giveback_source"])
        self.assertAlmostEqual(6.0, row["giveback_pct"])

    def test_kar_kucukken_tetik_girisin_altina_inmez(self):
        """Canlı vaka (RE_TRY): giriş 15,72 · tepe 16,14 · eşik %6,3.

        ATR eşiği tek başına tetiği 15,12'ye koyuyordu (girişin -%3,8'i) → kâr
        korunmuyordu. Kâr kilidi: kârın en fazla %60'ı geri verilebilir.
        """
        st = tg.enable(9, "RE_TRY", 15.72, giveback_pct=6.3, arm_profit_pct=1.0)
        tg.evaluate(st, 16.14)
        self.assertAlmostEqual(15.888, st.trigger_price, places=3)
        self.assertGreater(st.trigger_price, 15.72)       # girişin ÜSTÜNDE
        self.assertIsNone(tg.evaluate(st, 15.95))
        self.assertEqual(tg.STATE_TRIGGER, tg.evaluate(st, 15.88))

    def test_kar_buyukken_atr_esigi_gecerli(self):
        st = tg.enable(9, "X_TRY", 100.0, giveback_pct=6.3, arm_profit_pct=1.0)
        tg.evaluate(st, 120.0)
        self.assertAlmostEqual(112.44, st.trigger_price, places=2)   # 120 × 0,937

    def test_tetik_fiyati_snapshot_ta(self):
        st = tg.enable(9, "Y_TRY", 10.0, giveback_pct=5.0)
        tg.evaluate(st, 11.0)
        self.assertIsNotNone(tg.snapshot(9)[0]["trigger_price"])


if __name__ == "__main__":
    unittest.main()
