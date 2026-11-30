"""Nihai stop tavanı (`AUTO_PAPER_SL_MAX_PCT`) — 2026-11-30 ikinci ölçüm turu.

NEDEN: birinci turda ATR tavanı 3,2 → 2,0 indirildi ama `_effective_sl_pct`
`max(sl_pct, min(TAVAN, 1.2×ATR))` olduğu için **taban stop** (ayar
`stop_loss_pct`, varsayılan %5) tavanı AŞIYOR. Canlı işlem geçmişinde stoplar
-%1,9 … -%4,4 aralığında çalışmaya devam etti (YBTRY -4,17%, EULTRY -4,41%).

Kural: STOP çözüldükten (taban + ATR + PPO + R:R) sonra tavana kırpılır.
MUAF: kullanıcı planı (`plan_exit`) ve kalibre edilmiş çıkış profili
(`exit_profile`, ör. MA-buy H4 %6) — onlar kendi kanıtlanmış stoplarını taşır.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.config import config
from app.routers import auto_paper


class SlCapTest(unittest.TestCase):
    def test_varsayilan_tavan_iki_yuzde(self):
        self.assertEqual(2.0, config.AUTO_PAPER_SL_MAX_PCT)

    def test_genis_stop_tavana_kirpilir(self):
        self.assertAlmostEqual(0.02, auto_paper._clamp_sl_pct(0.05), places=6)
        self.assertAlmostEqual(0.02, auto_paper._clamp_sl_pct(0.044), places=6)

    def test_dar_stop_korunur(self):
        self.assertAlmostEqual(0.01, auto_paper._clamp_sl_pct(0.01), places=6)
        self.assertAlmostEqual(0.015, auto_paper._clamp_sl_pct(0.015), places=6)

    def test_plan_veya_profil_muaf(self):
        self.assertAlmostEqual(0.05, auto_paper._clamp_sl_pct(0.05, plan_locked=True), places=6)
        self.assertAlmostEqual(0.06, auto_paper._clamp_sl_pct(0.06, plan_locked=True), places=6)

    def test_tavan_kapatilabilir(self):
        with patch.object(config, "AUTO_PAPER_SL_MAX_PCT", 0.0):
            self.assertAlmostEqual(0.05, auto_paper._clamp_sl_pct(0.05), places=6)

    def test_tavan_degistirilebilir(self):
        with patch.object(config, "AUTO_PAPER_SL_MAX_PCT", 3.0):
            self.assertAlmostEqual(0.03, auto_paper._clamp_sl_pct(0.05), places=6)


if __name__ == "__main__":
    unittest.main()
