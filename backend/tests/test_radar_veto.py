"""Radar VETO kapısı — `short_squeeze` varlık tabanlı eleme (2026-11-30).

ÖLÇÜM (üretim, 180 gün, `scripts/scan_engine_scorecard.py`):
  * `short_squeeze + velocity` → 95.780 aday, isabet **%0,1**
  * `velocity` tek başına        → 24.481 aday, isabet **%3,5**
  * `jump + early + velocity`    → 11.260 aday, isabet **%5,7**

Eski aile kara listesi (`RADAR_DISABLED_SOURCE_FAMILIES`) yalnız TÜM etiketler
yasaklıysa blokluyordu; bu yüzden `short_squeeze + velocity` velocity sayesinde
GEÇİYORDU ve en kötü kovayı radarın içine sokuyordu. Veto VARLIK tabanlıdır:
etiketlerden biri yasaklıysa aday düşer.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.config import config
from app.routers import monitoring


def _cand(*sources: str, **extra) -> dict:
    row = {"symbol": "BTCTRY", "sources": list(sources), "target_pct": 2.0}
    row.update(extra)
    return row


class RadarVetoGateTest(unittest.TestCase):
    def test_veto_short_squeeze_velocity_birlikte_bloklar(self):
        reason = monitoring.gate_candidate(_cand("short_squeeze", "velocity"))
        self.assertIsNotNone(reason)
        self.assertIn("veto", reason)
        self.assertIn("short_squeeze", reason)

    def test_velocity_tek_basina_gecer(self):
        self.assertIsNone(monitoring.gate_candidate(_cand("velocity")))

    def test_jump_early_velocity_gecer(self):
        self.assertIsNone(monitoring.gate_candidate(_cand("jump", "early", "velocity")))

    def test_velocity_ve_macd_mtf_gecer(self):
        self.assertIsNone(monitoring.gate_candidate(_cand("velocity", "macd_mtf")))

    def test_veto_bayrakla_kapatilir(self):
        with patch.object(config, "RADAR_VETO_SOURCE_FAMILIES", ""):
            self.assertIsNone(monitoring.gate_candidate(_cand("short_squeeze", "velocity")))

    def test_veto_listesi_degistirilebilir(self):
        with patch.object(config, "RADAR_VETO_SOURCE_FAMILIES", "snapback"):
            self.assertIsNone(monitoring.gate_candidate(_cand("short_squeeze", "velocity")))
            reason = monitoring.gate_candidate(_cand("snapback", "velocity"))
            self.assertIsNotNone(reason)
            self.assertIn("snapback", reason)

    def test_etiket_signal_sources_alaninda_da_yakalanir(self):
        reason = monitoring.gate_candidate(_cand("velocity", signal_sources=["short_squeeze"]))
        self.assertIsNotNone(reason)
        self.assertIn("short_squeeze", reason)

    def test_varsayilan_veto_short_squeeze(self):
        self.assertEqual({"short_squeeze"}, monitoring._veto_source_families())


if __name__ == "__main__":
    unittest.main()
