"""REST ağırlık bütçesi kapısı — canlı ağırlık tıkanmasının düzeltmesi.

Canlı log (2026-11-30): `Binance TR ağırlığı acil seviyede (1106/1200)` sürekli
tekrarlıyor, `exchangeInfo` 6 sn'de zaman aşımına düşüyordu. Sebep: arka plan
taramaları aynı 1200'lük pencereyi doldurup tavanda tutuyordu.
"""

from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from app import binance_tr_private as priv
from app import binance_tr_public as pub
from app import rest_budget as rb


class RestBudgetTest(unittest.TestCase):
    def _set(self, private_used=0, public_used=0, age=1.0):
        ts = time.time() - age
        with patch.object(priv, "_used_weight_1m", private_used), \
             patch.object(priv, "_weight_reported_at", ts), \
             patch.object(pub, "_rate_limit_used", {"total": public_used}), \
             patch.object(pub, "_weight_reported_at", ts):
            return rb.used_weight()

    def test_iki_istemcinin_maksimumu_alinir(self):
        self.assertEqual(1106, self._set(private_used=1106, public_used=800))
        self.assertEqual(900, self._set(private_used=200, public_used=900))

    def test_bayat_agirlik_yok_sayilir(self):
        self.assertEqual(0, self._set(private_used=1150, public_used=1100, age=120.0))
        self.assertTrue(rb.background_allowed())

    def test_tavan_ustunde_arka_plan_reddedilir(self):
        with patch.object(priv, "_used_weight_1m", 950), \
             patch.object(priv, "_weight_reported_at", time.time()), \
             patch.object(pub, "_rate_limit_used", {"total": 0}), \
             patch.object(pub, "_weight_reported_at", 0.0):
            self.assertFalse(rb.background_allowed(cost=220))
            self.assertTrue(rb.background_allowed(cost=5, ceiling=1200))

    def test_tavan_altinda_izin(self):
        with patch.object(priv, "_used_weight_1m", 300), \
             patch.object(priv, "_weight_reported_at", time.time()), \
             patch.object(pub, "_rate_limit_used", {"total": 0}), \
             patch.object(pub, "_weight_reported_at", 0.0):
            self.assertTrue(rb.background_allowed(cost=220))

    def test_kapi_kapatilabilir(self):
        with patch.object(priv, "_used_weight_1m", 1190), \
             patch.object(priv, "_weight_reported_at", time.time()), \
             patch.object(pub, "_rate_limit_used", {"total": 0}), \
             patch.object(pub, "_weight_reported_at", 0.0):
            self.assertTrue(rb.background_allowed(ceiling=0))

    def test_describe_alanlari(self):
        out = rb.describe()
        self.assertIn("used_weight", out)
        self.assertIn("ceiling", out)
        self.assertIn("allowed", out)


if __name__ == "__main__":
    unittest.main()
