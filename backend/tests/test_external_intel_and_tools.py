"""Dış veri araçları, her zaman açık analiz araçları ve asistan yetenek/hitap kuralları."""
import asyncio
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import external_intel
from app.llm_analysis import get_persona
from app.routers import llm_chat


def run(coro):
    return asyncio.run(coro)


class ExternalIntelTests(unittest.TestCase):
    def setUp(self):
        external_intel._cache.clear()
        self._orig = external_intel._get_json

    def tearDown(self):
        external_intel._get_json = self._orig

    def test_base_symbol_normalisation_and_rejection(self):
        self.assertEqual(external_intel._base_symbol("INITTRY"), "INIT")
        self.assertEqual(external_intel._base_symbol("init_try"), "INIT")
        self.assertEqual(external_intel._base_symbol("BTCUSDT"), "BTC")
        self.assertEqual(external_intel._base_symbol("../../etc"), "ETC")
        self.assertEqual(external_intel._base_symbol(""), "")
        self.assertEqual(external_intel._base_symbol("A"), "")

    def test_unknown_tool_returns_none_so_caller_continues(self):
        self.assertIsNone(run(external_intel.dispatch("get_trades", {}, "BTCTRY")))

    def test_global_price_check_computes_tr_premium(self):
        async def fake(url):
            if "ticker/price?symbol=INITTRY" in url:
                return {"price": "6.90"}
            if "ticker/24hr?symbol=INITUSDT" in url:
                return {"lastPrice": "0.14", "priceChangePercent": "10", "quoteVolume": "1000"}
            if "USDTTRY" in url:
                return {"price": "50"}
            raise AssertionError(url)
        external_intel._get_json = fake
        result = run(external_intel.dispatch("get_global_price_check", {}, "INITTRY"))
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["global_price_in_try"], 7.0)
        self.assertAlmostEqual(result["tr_premium_pct"], -1.43, places=2)

    def test_failure_returns_ok_false_without_guessing(self):
        async def boom(url):
            raise OSError("ağ yok")
        external_intel._get_json = boom
        result = run(external_intel.dispatch("get_global_crypto_market", {}, ""))
        self.assertFalse(result["ok"])
        self.assertIn("error", result)

    def test_tools_declared_and_allowed_for_non_admin(self):
        names = {t["function"]["name"] for t in external_intel.EXTERNAL_INTEL_TOOLS}
        self.assertEqual(names, set(external_intel.EXTERNAL_INTEL_TOOL_NAMES))
        self.assertTrue(names <= llm_chat.LLM_NON_ADMIN_TOOL_ALLOWLIST)
        self.assertTrue(names <= llm_chat.LLM_ALWAYS_ON_ANALYSIS_TOOLS)


class AlwaysOnAnalysisToolsTests(unittest.TestCase):
    def test_partial_ui_selection_cannot_hide_analysis_tools(self):
        tools = [{"type": "function", "function": {"name": n}} for n in (
            "get_derivatives_intel", "get_ml_price_forecast", "get_coin_fundamentals",
            "create_market_alert", "remove_market_alert")]
        kept = llm_chat._resolve_active_tools({"active_tools": ["create_market_alert"]}, tools)
        kept_names = {t["function"]["name"] for t in kept}
        self.assertEqual(kept_names, {"get_derivatives_intel", "get_ml_price_forecast",
                                      "get_coin_fundamentals", "create_market_alert"})

    def test_no_preference_keeps_everything(self):
        tools = [{"type": "function", "function": {"name": "remove_market_alert"}}]
        self.assertEqual(llm_chat._resolve_active_tools({}, tools), tools)


class PersonaCapabilityTests(unittest.TestCase):
    def test_every_role_knows_its_capabilities(self):
        for snap in (None, {"role": "user"}, {"role": "admin"}):
            persona = get_persona(snap)
            self.assertIn("YETENEKLERİN VE ANALİZ YÖNTEMİN", persona)
            self.assertIn("get_coin_fundamentals", persona)
            self.assertIn("deep_analyze_symbol", persona)

    def test_named_user_is_addressed_in_every_reply(self):
        persona = get_persona({"username": "Erkan", "role": "user"})
        self.assertIn("HER yanıtın ilk cümlesinde", persona)
        self.assertIn("Erkan", persona)


if __name__ == "__main__":
    unittest.main()
