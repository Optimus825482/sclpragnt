"""Otonom Paper Trade (auto_paper) birim testleri.

Saf mantık + DB round-trip testleri. DB gerektiren testler mevcut
test_velocity_ml_backfill.py deseniyle aynı şekilde canlı PostgreSQL'e yazar
ve temizler.
"""
from __future__ import annotations

import json
import pathlib
import sys
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import config
from app import paper_ledger
from app.routers import auto_paper

import pytest  # noqa: E402

# Üretim kopyasının canlı içeriğinden (ayarlar, açık pozisyonlar) bağımsız koş;
# fixture: backend/conftest.py::isolated_db_state
pytestmark = pytest.mark.usefixtures("isolated_db_state")


def _make_notification(symbol="APTEST", score=60.0, target_pct=2.0, price=100.0, notif_id=None):
    # `mode` (2026-10-07): varsayılan `trend_devam` — otonom katmanın varsayılan
    # olarak işlediği tek mod (`allowed_modes`). Diğer kapıları sınayan testler
    # mod kapısına takılmasın diye fixture geçerli bir mod taşır; mod davranışını
    # sınayan testler `mode`'u açıkça değiştirir.
    return {
        "id": notif_id,
        "symbol": symbol,
        "score": score,
        "target_pct": target_pct,
        "price": price,
        "mode": "trend_devam",
        "expected_price": price * (1 + target_pct / 100),
        # 2026-11-25: TEK KANAL → süper tarama. Otonom paper yalnız
        # source="super_scan" zarflarını kabul eder; fixture bu kaynağı taşır.
        "source": "super_scan",
        "super_scan": True,
    }


def _make_open_trade(symbol="APTEST", entry=100.0, target_pct=2.0, sl_pct=3.0):
    # Erkan kararı (2026-09-18): açılış TP'si işaretlidir (NET hedef) — mark-up =
    # gidiş-dönüş komisyon + SATIŞ dolma payı. Fixture bunu birebir saklar.
    # 2026-10-16 (maliyet/çıkış): komisyon EFEKTİF oran (BNB indirimi) — paper_ledger tek kaynak.
    markup = 2 * paper_ledger.commission_pct() + config.ESTIMATED_SLIPPAGE_PCT
    return {
        "id": 1,
        "symbol": symbol,
        "status": "open",
        "entry_price": entry,
        "quantity": 1.0,
        "stop_loss": entry * (1 - sl_pct / 100),
        "take_profit": entry * (1 + target_pct / 100 + markup),
        "peak_price": entry,
        "breakeven_activated": False,
        "breakeven_stop": None,
    }


class AutoPaperPnLTests(unittest.TestCase):
    """PnL ve fiyat hesaplarının tutarlılığı (saf matematik)."""

    def test_roundtrip_pnl_math(self):
        """Kapanış PnL'si gross - (entry+exit) komisyon; pnl_pct aynı tabandan."""
        entry = 100.0
        exit_px = 103.0
        qty = 1.0
        c = config.COMMISSION_PCT
        gross = (exit_px - entry) * qty
        pnl = gross - (entry * qty * c) - (exit_px * qty * c)
        invested = entry * qty
        pnl_pct = pnl / invested * 100
        # TP %3'te kapanış: komisyon sonrası net kâr brütten küçük olmalı
        self.assertLess(pnl, gross)
        self.assertGreater(pnl, 0)
        # pnl_pct pnl ile aynı muhasebe tabanından (round-trip)
        self.assertAlmostEqual(pnl_pct, (pnl / invested) * 100, places=10)

    def test_breakeven_stop_covers_roundtrip(self):
        """Breakeven stop gidiş+dönüş komisyonunu karşılamalı (net zarar yok)."""
        entry = 100.0
        c = config.COMMISSION_PCT
        # Net breakeven: iade edilen exit*(1-c), harcanan entry*(1+c)'ye eşit olmalı
        breakeven_price = entry * (1 + c) / (1 - c)
        exit_px = breakeven_price
        qty = 1.0
        gross = (exit_px - entry) * qty
        pnl = gross - entry * qty * c - exit_px * qty * c
        self.assertAlmostEqual(pnl, 0.0, places=6)

    def test_tp_update_only_raises(self):
        """TP yalnızca yükseliyorsa güncellenmeli (düşen hedef uygulanmaz)."""
        trade = _make_open_trade(entry=100.0, target_pct=2.0)
        notif_lower = _make_notification(target_pct=1.0)   # TP 102 → 101 (düşüş)
        notif_higher = _make_notification(target_pct=4.0)  # TP 102 → 104 (yükseliş)

        # Düşük hedef: yeni TP eski TP'den küçük → "no_change" beklenir
        old_tp = float(trade["take_profit"])
        new_tp_lower = 100.0 * (1 + 1.0 / 100)
        self.assertLess(new_tp_lower, old_tp)
        new_tp_higher = 100.0 * (1 + 4.0 / 100)
        self.assertGreater(new_tp_higher, old_tp)

    def test_default_settings_breakeven_trigger(self):
        """Breakeven tetikleyici ayarı config sabitinden gelmeli."""
        self.assertGreater(config.AUTO_PAPER_BREAKEVEN_TRIGGER_PCT, 0)
        self.assertGreater(config.AUTO_PAPER_SL_PCT_DEFAULT, 0)
        self.assertGreater(config.AUTO_PAPER_BALANCE_PCT_DEFAULT, 0)


class AutoPaperChurnLogicTests(unittest.TestCase):
    """Churn koruması için notification_id karar mantığı."""

    def test_same_notification_rejected_after_trade(self):
        """Aynı notification_id ile daha önce trade açıldıysa yeniden açılmamalı."""
        # try_open_from_notification içindeki prior_trade kontrolünü simüle et:
        # prior_trade varsa None döner (yeniden açılış yok).
        async def scenario():
            original_prior = auto_paper.database.get_recent_auto_paper_trade_by_notification
            original_settings = auto_paper.get_auto_paper_settings
            # Ticker tazelik kapısı (denetim düzeltmesi) testte mock'lanır —
            # aksi halde gerçek market boş ticker'ı ile "stale_ticker" engeline
            # takılır ve churn senaryosuna hiç ulaşılmaz.
            original_freshness = auto_paper.market.ticker_freshness

            calls = []

            async def fake_get_recent(notification_id):
                calls.append(notification_id)
                return {"id": 99, "status": "closed", "symbol": "APTEST"}  # prior trade var

            async def fake_settings():
                return {
                    "enabled": True, "min_score": 0.0, "balance_pct": 35.0,
                    "stop_loss_pct": 3.0, "default_target_pct": 2.0,
                    "min_order_try": 10.0, "breakeven_trigger_pct": 1.5,
                }

            def fake_freshness(symbol, max_age_sec=None):
                return {"fresh": True, "age_sec": 0.0, "max_age_sec": max_age_sec}

            auto_paper.database.get_recent_auto_paper_trade_by_notification = fake_get_recent
            auto_paper.get_auto_paper_settings = fake_settings
            auto_paper.market.ticker_freshness = fake_freshness
            try:
                with patch.object(auto_paper.market, "get_ticker", return_value={"last_price": 100.0}):
                    result = await auto_paper.try_open_from_notification(
                        _make_notification(score=80.0, notif_id=777)
                    )
            finally:
                auto_paper.database.get_recent_auto_paper_trade_by_notification = original_prior
                auto_paper.get_auto_paper_settings = original_settings
                auto_paper.market.ticker_freshness = original_freshness
            # 2026-10-18: eskiden sessiz None; artık görünür engel (karar günlüğüne düşer)
            self.assertEqual((result or {}).get("status"), "blocked")
            self.assertEqual((result or {}).get("reason"), "reopen_not_allowed")
            self.assertEqual(calls, [777])

        import asyncio
        asyncio.run(scenario())


class AutoPaperBroadcastStateTests(unittest.TestCase):
    """reset_state sayaçları temizler."""

    def test_reset_state_clears_counters(self):
        auto_paper._AUTO_PAPER_STATE["total_opened"] = 5
        auto_paper._AUTO_PAPER_STATE["total_pnl"] = 123.4
        auto_paper.reset_state()
        self.assertEqual(auto_paper._AUTO_PAPER_STATE["total_opened"], 0)
        self.assertEqual(auto_paper._AUTO_PAPER_STATE["total_pnl"], 0.0)


class AutoPaperEffectiveTargetTests(unittest.TestCase):
    """TP hedefi TEK KAYNAKTAN gelir: `target_pct` (madde 7 + 2026-09-17 düzeltmesi)."""

    def test_target_pct_is_used_as_is(self):
        self.assertEqual(2.0, auto_paper._effective_target_pct(_make_notification(target_pct=2.0)))

    def test_raw_ml_target_is_not_re_applied(self):
        """ML harmanda (`dynamic_target_pct`) zaten var; burada tekrar okunursa 2 kez uygulanır."""
        notif = _make_notification(target_pct=2.0)
        notif["ml_target_pct"] = 5.0
        notif["ml_hit_probability"] = 0.9
        self.assertEqual(2.0, auto_paper._effective_target_pct(notif))

    def test_lowered_target_pct_is_respected(self):
        """İki yönlü öğrenme hedefi aşağı çektiyse TP de o değeri alır."""
        self.assertEqual(1.5, auto_paper._effective_target_pct(_make_notification(target_pct=1.5)))

    def test_missing_target_falls_back_to_zero(self):
        self.assertEqual(0.0, auto_paper._effective_target_pct({}))


class _FakeDatabase:
    """`update_auto_paper_trade_tp` çağrılarını yakalayan sahte DB modülü."""

    def __init__(self, sink):
        self.sink = sink

    async def update_auto_paper_trade_tp(self, trade_id, new_tp, score, target_pct):
        self.sink.append({"trade_id": trade_id, "new_tp": new_tp,
                          "score": score, "target_pct": target_pct})


class AutoPaperOpenPositionTpTests(unittest.IsolatedAsyncioTestCase):
    """Açık pozisyonun TP'si YALNIZCA yukarı taşınır (ratchet) — madde 7."""

    def setUp(self):
        self.calls = []
        self._orig_db = auto_paper.database
        auto_paper.database = _FakeDatabase(self.calls)

    def tearDown(self):
        auto_paper.database = self._orig_db

    async def test_higher_target_rewrites_tp(self):
        trade = _make_open_trade(entry=100.0, target_pct=2.0)      # TP 102
        out = await auto_paper._update_existing_trade(
            trade, _make_notification(target_pct=4.0), 101.0)      # TP 104
        self.assertEqual("tp_updated", out["status"])
        self.assertEqual(1, len(self.calls))
        # Erkan kararı (2026-09-18): TP NET hedeftir — mark-up = gidiş-dönüş
        # komisyon (2×%0.15) + SATIŞ dolma payı (%0.025): %4 hedef → 104.325
        # 2026-10-16 (maliyet/çıkış): komisyon bacağı efektif oran (paper_ledger.commission_pct).
        # 2026-10-17: kâr al bekleyen LIMIT → çıkış maker ve kaymasız: giriş taker + çıkış maker.
        expected_tp = 100.0 * (1 + 4.0 / 100 + paper_ledger.commission_pct() + paper_ledger.maker_commission_pct())
        self.assertAlmostEqual(expected_tp, self.calls[0]["new_tp"], places=6)

    async def test_lower_target_does_not_rewrite_tp(self):
        """Düşen hedef açık pozisyonun TP'sini aşağı çekmez (kârı sınırlandırırdı)."""
        trade = _make_open_trade(entry=100.0, target_pct=4.0)      # TP 104
        out = await auto_paper._update_existing_trade(
            trade, _make_notification(target_pct=1.0), 101.0)      # TP 101
        self.assertEqual("no_change", out["status"])
        self.assertEqual([], self.calls)

    async def test_raw_ml_target_does_not_raise_open_position_tp(self):
        """Ham `ml_target_pct` TP'yi yukarı taşımaz — tek kaynak harmanlanmış hedeftir."""
        trade = _make_open_trade(entry=100.0, target_pct=2.0)      # TP 102
        notif = _make_notification(target_pct=2.0)
        notif["ml_target_pct"] = 5.0
        notif["ml_hit_probability"] = 0.9
        out = await auto_paper._update_existing_trade(trade, notif, 101.0)
        self.assertEqual("no_change", out["status"])
        self.assertEqual([], self.calls)


class AutoPaperConfluenceAndProtectionTests(unittest.IsolatedAsyncioTestCase):
    """Teyit filtresi ve kâr koruma tavanı birim testleri (2026-09-21)."""

    async def test_low_confluence_below_4_allowed(self):
        """Teyit sayısı 2 veya 3 olan sinyallerde de pozisyon açılabilmeli (2026-09-22 Erkan Kararı)."""
        notif = _make_notification(symbol="LOWCONF", score=88.0)
        notif["sources"] = ["velocity", "jump", "early"]  # 3'lü teyit
        res = await auto_paper.try_open_from_notification(notif)
        # low_confluence engeli olmamalı
        self.assertNotEqual(res.get("reason") if res else None, "low_confluence")

    async def test_confluence_4_allowed_with_normal_score(self):
        """4'lü teyit olduğunda min_score üzerindeki sinyal teyit filtresine takılmaz."""
        notif = _make_notification(symbol="FOURCONF", score=75.0)
        notif["sources"] = ["velocity", "jump", "early", "rising"]  # 4'lü teyit
        orig_fresh = auto_paper.market.ticker_freshness
        auto_paper.market.ticker_freshness = lambda sym, max_age_sec=None: {"fresh": False}
        try:
            res = await auto_paper.try_open_from_notification(notif)
            self.assertNotEqual(res.get("reason") if res else None, "low_confluence")
        finally:
            auto_paper.market.ticker_freshness = orig_fresh


class AutoPaperTimeoutAndPassivationTests(unittest.IsolatedAsyncioTestCase):
    """Maksimum süre (60 dk) aşımı ve sembol pasife alma testleri (2026-09-21 Erkan kuralı).

    D-02 (2026-09-26): max_hold ve symbol_deactivated çıkışları artık TAZE
    fiyat şartına bağlıdır — bayat/eksik ticker ile kapanış (uydurma fill
    fiyatı) yapılmaz. Testler taze ticker sağlar.
    """

    def _sample_trade(self, symbol="APTEST", entry_time=None, entry=100.0, peak=102.0):
        now = time.time()
        return {
            "id": 42,
            "symbol": symbol,
            "status": "open",
            "entry_price": entry,
            "quantity": 10.0,
            "take_profit": 105.0,
            "stop_loss": 97.0,
            "peak_price": peak,
            "entry_time": entry_time if entry_time is not None else now,
            "breakeven_activated": False,
            "trailing_stop": None,
            "breakeven_stop": None,
            "trailing_activated": False,
        }

    def _fresh_market(self, price=100.0, age_sec=0.0):
        """TAZE ticker'lı sahte market (MAX_TICKER_AGE_SEC içinde)."""
        mock_market = MagicMock()
        mock_market.symbols = ["aptest", "passtest", "drooppedtry", "drooppedtry"]
        mock_market.get_ticker = MagicMock(return_value={
            "last_price": price,
            "timestamp": (time.time() - age_sec) * 1000,
        })
        return mock_market

    async def test_trade_closes_when_hold_time_exceeds_max_hold_minutes(self):
        """60 dk dolduğunda pozisyon kâr/zarara bakılmaksızın max_duration ile kapatılır."""
        now = time.time()
        # 65 dakika önce açılmış trade
        trade = self._sample_trade(entry_time=now - 65 * 60)
        close_mock = AsyncMock(return_value=None)

        with patch("app.routers.auto_paper.market", self._fresh_market()), \
             patch.object(auto_paper, "AUTO_PAPER_TIME_STOP_MIN", 0.0), \
             patch.object(auto_paper, "_close_trade", close_mock):
            await auto_paper._manage_single_trade(trade, now, 1.5, {"max_hold_minutes": 60.0})

        close_mock.assert_awaited_once()
        args = close_mock.await_args.args
        self.assertEqual(args[0], 42)               # trade_id
        self.assertEqual(args[1], "APTEST")           # symbol
        self.assertEqual(args[4], "max_duration")     # reason

    async def test_trade_not_closed_when_symbol_is_passive(self):
        """2026-10-28: sembol pasif olsa da açık işlem symbol_deactivated ile KAPATILMAZ."""
        now = time.time()
        trade = self._sample_trade(symbol="PASSTEST", entry_time=now - 10 * 60)
        close_mock = AsyncMock(return_value=None)

        with patch.object(config, "PASSIVE_SYMBOLS", {"PASSTEST"}), \
             patch("app.routers.auto_paper.market", self._fresh_market()), \
             patch.object(auto_paper, "_close_trade", close_mock):
            await auto_paper._manage_single_trade(trade, now, 1.5, {"max_hold_minutes": 60.0})

        reasons = [c.args[4] for c in close_mock.await_args_list]
        self.assertNotIn("symbol_deactivated", reasons)

    async def test_trade_not_closed_when_outside_market_symbols(self):
        """Açık pozisyonu olan sembol market.symbols'te olmasa bile kapatılmaz; stream'e eklenip TP/SL ile korunur."""
        now = time.time()
        trade = self._sample_trade(symbol="STREAMTEST", entry_time=now - 5 * 60)
        close_mock = AsyncMock(return_value=None)
        mock_market = self._fresh_market()
        mock_market.symbols = ["btctry", "ethtry"]

        with patch("app.routers.auto_paper.market", mock_market), \
             patch.object(auto_paper, "_close_trade", close_mock):
            await auto_paper._manage_single_trade(trade, now, 1.5, {"max_hold_minutes": 60.0})

        close_mock.assert_not_awaited()

    # --- D-02: bayat fiyatla kapanış engellenir -----------------------------
    async def test_max_hold_does_not_close_with_stale_ticker(self):
        """60 dk dolmuş olsa bile BAYAT ticker fiyatıyla kapanma yapılmaz.

        2026-10-15 (madde 1): REST yedeği de başarısız (None) → süre
        max_hold×1.5'i (90 dk) aşmadığı için kapanış yine ertelenir.
        """
        now = time.time()
        trade = self._sample_trade(entry_time=now - 65 * 60)
        close_mock = AsyncMock(return_value=None)
        stale = self._fresh_market(price=50.0,
                                   age_sec=config.MAX_TICKER_AGE_SEC + 120)

        with patch("app.routers.auto_paper.market", stale), \
             patch.object(auto_paper, "_fresh_public_price", AsyncMock(return_value=(None, None))), \
             patch.object(auto_paper, "_close_trade", close_mock):
            await auto_paper._manage_single_trade(trade, now, 1.5, {"max_hold_minutes": 60.0})

        close_mock.assert_not_awaited()

    async def test_passive_symbol_does_not_close_with_stale_ticker(self):
        """Pasif sembol bayat fiyatla da kapatılmaz (aynı kural)."""
        now = time.time()
        trade = self._sample_trade(symbol="PASSTEST", entry_time=now - 10 * 60)
        close_mock = AsyncMock(return_value=None)
        stale = self._fresh_market(price=50.0,
                                   age_sec=config.MAX_TICKER_AGE_SEC + 120)

        with patch.object(config, "PASSIVE_SYMBOLS", {"PASSTEST"}), \
             patch("app.routers.auto_paper.market", stale), \
             patch.object(auto_paper, "_fresh_public_price", AsyncMock(return_value=(None, None))), \
             patch.object(auto_paper, "_close_trade", close_mock):
            await auto_paper._manage_single_trade(trade, now, 1.5, {"max_hold_minutes": 60.0})

        close_mock.assert_not_awaited()

    async def test_missing_ticker_never_closes(self):
        """Ticker hiç yoksa (ve REST de yoksa) max_hold×1.5 dolmadan hiçbir çıkış yolu tetiklenmez."""
        now = time.time()
        trade = self._sample_trade(entry_time=now - 65 * 60)
        close_mock = AsyncMock(return_value=None)
        empty = MagicMock()
        empty.symbols = ["aptest"]
        empty.get_ticker = MagicMock(return_value=None)

        with patch("app.routers.auto_paper.market", empty), \
             patch.object(auto_paper, "_fresh_public_price", AsyncMock(return_value=(None, None))), \
             patch.object(auto_paper, "_close_trade", close_mock):
            await auto_paper._manage_single_trade(trade, now, 1.5, {"max_hold_minutes": 60.0})

        close_mock.assert_not_awaited()

    # --- D-01: kâr kilidi stop'u orijinal stop'tan üstte olmalı -------------
    async def test_breakeven_stop_wins_over_lower_initial_stop(self):
        """Kâr kilidi aktifken orijinal sert stop'tan daha YÜKSEKTE kapanılır.

        stop_loss=97, breakeven=101.5, fiyat=100.0. effective_stop = max(97,
        101.5) = 101.5 → kapanış olur ve nedeni `breakeven_stop` olur
        (before: 97 kullanıldığı için kapanış olmazdı ve kâr koruması
        60 dakika boyunca atıl kalırdı).
        """
        now = time.time()
        trade = self._sample_trade(entry=100.0, peak=100.0)
        trade["stop_loss"] = 97.0                     # orijinal sert stop
        trade["breakeven_activated"] = True
        trade["breakeven_stop"] = 101.5               # kâr kilidi zemini
        close_mock = AsyncMock(return_value=None)
        market_mock = self._fresh_market(price=100.0)

        with patch("app.routers.auto_paper.market", market_mock), \
             patch.object(auto_paper, "_close_trade", close_mock), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_breakeven", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", AsyncMock()):
            await auto_paper._manage_single_trade(
                trade, now, 1.5,
                {"max_hold_minutes": 60.0, "breakeven_enabled": True,
                 "trailing_enabled": False, "tp_primary_exit_enabled": True})

        close_mock.assert_awaited_once()
        args = close_mock.await_args.args
        self.assertEqual(args[4], "breakeven_stop",
                         "kilit aktifken kapanış nedeni breakeven olmalı")
        # 2026-10-15 (madde 2): dolum iki fiyatın KÖTÜSÜ → min(100.0, 101.5) = 100.0
        self.assertAlmostEqual(100.0, args[2], places=6)

    async def test_breakeven_stop_does_not_preempt_when_price_above_both(self):
        """Fiyat her iki eşiğin de üstündeyse hiçbir stop tetiklenmez."""
        now = time.time()
        trade = self._sample_trade(entry=100.0, peak=100.0)
        trade["stop_loss"] = 97.0
        trade["breakeven_activated"] = True
        trade["breakeven_stop"] = 101.5
        close_mock = AsyncMock(return_value=None)
        market_mock = self._fresh_market(price=102.0)

        with patch("app.routers.auto_paper.market", market_mock), \
             patch.object(auto_paper, "_close_trade", close_mock), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_breakeven", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", AsyncMock()):
            await auto_paper._manage_single_trade(
                trade, now, 1.5,
                {"max_hold_minutes": 60.0, "breakeven_enabled": True,
                 "trailing_enabled": False, "tp_primary_exit_enabled": True})

        close_mock.assert_not_awaited()

    async def test_breakeven_zone_never_closes_below_breakeven(self):
        """stop_loss'ın ALTINDA ama breakeven'ın ÜSTÜNDE fiyat KAPANMAMALI.

        Bu, asıl para kaybı senaryosuydu: fiyat 100 (entry) ile 101.5
        (breakeven) arasındayken eski kod orijinal stop 97'yi kullanmaya
        devam ediyor, kâr kilidi hiç devreye girmiyordu. Artık effective_stop
        = max(97, 101.5) = 101.5 → 100 <= 101.5 olduğu için kâr kilidi
        stop'una kapanır (zarar yazmadan).
        """
        now = time.time()
        trade = self._sample_trade(entry=100.0, peak=100.0)
        trade["stop_loss"] = 97.0
        trade["breakeven_activated"] = True
        trade["breakeven_stop"] = 101.5
        close_mock = AsyncMock(return_value=None)
        market_mock = self._fresh_market(price=100.0)

        with patch("app.routers.auto_paper.market", market_mock), \
             patch.object(auto_paper, "_close_trade", close_mock), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_breakeven", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", AsyncMock()):
            await auto_paper._manage_single_trade(
                trade, now, 1.5,
                {"max_hold_minutes": 60.0, "breakeven_enabled": True,
                 "trailing_enabled": False, "tp_primary_exit_enabled": True})

        # Kapanış olur, ama stop_loss(97) DEĞİL, breakeven(101.5) nedeniyle.
        close_mock.assert_awaited_once()
        args = close_mock.await_args.args
        self.assertEqual(args[4], "breakeven_stop")
        # 2026-10-15 (madde 2): dolum min(100.0, 101.5) = 100.0 (gap iyimser yazılmaz)
        self.assertAlmostEqual(100.0, args[2], places=6)

    async def test_breakeven_stop_closes_above_initial_stop(self):
        """Fiyat breakeven'inin altına düştüyse kâr kilidi stop'u ile kapanır
        ve fill fiyatı iki fiyatın KÖTÜSÜDÜR (2026-10-15 madde 2: min)."""
        now = time.time()
        trade = self._sample_trade(entry=100.0, peak=100.0)
        trade["stop_loss"] = 97.0
        trade["breakeven_activated"] = True
        trade["breakeven_stop"] = 101.5
        close_mock = AsyncMock(return_value=None)
        market_mock = self._fresh_market(price=100.9)

        with patch("app.routers.auto_paper.market", market_mock), \
             patch.object(auto_paper, "_close_trade", close_mock), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_breakeven", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", AsyncMock()):
            await auto_paper._manage_single_trade(
                trade, now, 1.5,
                {"max_hold_minutes": 60.0, "breakeven_enabled": True,
                 "trailing_enabled": False, "tp_primary_exit_enabled": True})

        close_mock.assert_awaited_once()
        args = close_mock.await_args.args
        self.assertEqual(args[4], "breakeven_stop")
        self.assertAlmostEqual(100.9, args[2], places=6)


class AutoPaperTrailingTPExtensionTests(unittest.IsolatedAsyncioTestCase):
    """Trailing stop aktivasyonunda TP'nin silinmemesi ve ratchet testleri (2026-09-28)."""

    async def test_trailing_activation_preserves_take_profit(self):
        """Trailing devreye girdiğinde TP silinmemeli (eski bug: TP=None yapılıyordu)."""
        now = time.time()
        trade = {
            "id": 101, "symbol": "TESTCOIN", "entry_price": 100.0,
            "stop_loss": 98.5, "take_profit": 103.0, "quantity": 10.0,
            "trailing_activated": False, "trailing_stop": None,
            "entry_time": now - 60, "peak_price": 100.0,
        }
        settings = {
            "trailing_enabled": True, "trailing_trigger_pct": 2.0, "trailing_gap_pct": 0.6,
            "breakeven_enabled": False, "tp_primary_exit_enabled": True,
        }

        # Fiyat 102.5 (+%2.5 kâr) → trailing aktive olmalı ama TP (103.0) SİLİNMEMELİ
        with patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 102.5, "timestamp": now * 1000}), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()) as update_trailing_mock, \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", AsyncMock()) as update_tp_mock, \
             patch.object(auto_paper, "_close_trade", AsyncMock()) as close_mock:

            await auto_paper._manage_single_trade(trade, now, settings=settings)

            # Trailing aktive edildi mi?
            update_trailing_mock.assert_awaited_once()
            # TP SİLİNMEDİ mi? update_auto_paper_trade_tp(101, None) çağrılmamış olmalı!
            for call in update_tp_mock.await_args_list:
                self.assertIsNotNone(call.args[1], "Take profit NULL olarak silinmemeli!")
            close_mock.assert_not_awaited()

    async def test_tp_hit_closes_even_if_trailing_active(self):
        """Trailing aktifken fiyat TP'ye ulaşırsa işlem take_profit ile karlı kapanmalı."""
        now = time.time()
        trade = {
            "id": 102, "symbol": "TESTCOIN", "entry_price": 100.0,
            "stop_loss": 98.5, "take_profit": 103.0, "quantity": 10.0,
            "trailing_activated": True, "trailing_stop": 101.5,
            "entry_time": now - 60, "peak_price": 102.5,
        }
        settings = {
            "trailing_enabled": True, "trailing_trigger_pct": 2.0, "trailing_gap_pct": 0.6,
            "breakeven_enabled": False, "tp_primary_exit_enabled": True,
        }

        # Fiyat 103.2 (TP'yi aştı)
        with patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 103.2, "timestamp": now * 1000}), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch.object(auto_paper, "_close_trade", AsyncMock()) as close_mock:

            await auto_paper._manage_single_trade(trade, now, settings=settings)

            close_mock.assert_awaited_once()
            args = close_mock.await_args.args
            self.assertEqual(args[4], "take_profit")
            self.assertEqual(args[2], 103.0)


class AutoPaperTpCancelOnTrailTests(unittest.IsolatedAsyncioTestCase):
    """TP-cancel-on-trail (2026-10-09): trailing devreye girince sabit TP iptal."""

    def _trade(self, **over):
        now = time.time()
        t = {
            "id": 201, "symbol": "TESTCOIN", "entry_price": 100.0,
            "stop_loss": 98.5, "take_profit": 103.0, "quantity": 10.0,
            "trailing_activated": False, "trailing_stop": None,
            "entry_time": now - 60, "peak_price": 100.0,
        }
        t.update(over)
        return t

    async def test_cancel_sets_flag_and_clears_tp(self):
        """TP-cancel açıkken trailing aktivasyonu TP'yi DB'de iptal eder ve diriltmez."""
        now = time.time()
        cancel_mock = AsyncMock(return_value=True)
        tp_write_mock = AsyncMock(return_value=True)
        settings = {
            "trailing_enabled": True, "trailing_trigger_pct": 1.0, "trailing_gap_pct": 0.3,
            "breakeven_enabled": False, "tp_primary_exit_enabled": True, "tp_cancel_on_trail": True,
        }
        # Fiyat +%2 (102.0): trailing (trigger %1) devreye girer ama TP (103) ASILMAZ.
        # Trailing aktivasyonunda TP iptal edilmeli; TP-primary ateslememeli.
        with patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 102.0, "timestamp": now * 1000}), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()), \
             patch.object(auto_paper.database, "cancel_auto_paper_trade_tp", cancel_mock), \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", tp_write_mock), \
             patch.object(auto_paper, "_close_trade", AsyncMock()) as close_mock:
            await auto_paper._manage_single_trade(self._trade(), now, settings=settings)

        cancel_mock.assert_awaited_once_with(201)       # TP iptal edildi
        tp_write_mock.assert_not_awaited()              # TP yeniden yazilmadi (ratchet yok)
        close_mock.assert_not_awaited()                 # TP ile kapanmadi

    async def test_cancel_prevents_tp_primary_close(self):
        """tp_cancelled bayraklı pozisyon fiyat TP'nin üstüne çıksa da TP ile kapanmaz."""
        now = time.time()
        settings = {"trailing_enabled": False, "tp_primary_exit_enabled": True, "tp_cancel_on_trail": True}
        trade = self._trade(tp_cancelled=True, trailing_activated=True, trailing_stop=101.0, peak_price=105.0)
        with patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 104.0, "timestamp": now * 1000}), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper, "_close_trade", AsyncMock()) as close_mock:
            await auto_paper._manage_single_trade(trade, now, settings=settings)
        # TP primary dalı ateslemedi (tp_cancelled) ve trailing stop altinda degil -> kapanis yok
        close_mock.assert_not_awaited()

    async def test_cancel_disabled_preserves_baseline_ratchet(self):
        """Varsayılan (cancel KAPALI): trailing TP'yi silmez; ratchet davranışı korunur."""
        now = time.time()
        tp_write_mock = AsyncMock(return_value=True)
        cancel_mock = AsyncMock(return_value=True)
        settings = {
            "trailing_enabled": True, "trailing_trigger_pct": 1.0, "trailing_gap_pct": 0.3,
            "breakeven_enabled": False, "tp_primary_exit_enabled": True, "tp_cancel_on_trail": False,
        }
        # +%2 kâr (102), tepe 102, gap 0.3 -> trailing stop 101.7 (TP 103'un altinda; ratchet YOK)
        with patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 102.0, "timestamp": now * 1000}), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trade_tp", tp_write_mock), \
             patch.object(auto_paper.database, "cancel_auto_paper_trade_tp", cancel_mock), \
             patch.object(auto_paper, "_close_trade", AsyncMock()):
            await auto_paper._manage_single_trade(self._trade(), now, settings=settings)

        cancel_mock.assert_not_awaited()               # cancel kapali -> iptal YOK
        tp_write_mock.assert_not_awaited()             # stop TP'nin altinda -> ratchet YOK

    async def test_default_setting_present_and_false(self):
        """Ayar varsayılanı opt-in (KAPALI) ve settings payload'ında mevcut olmalı."""
        s = await auto_paper.get_default_settings()
        self.assertIn("tp_cancel_on_trail", s)
        self.assertFalse(s["tp_cancel_on_trail"])


class AutoPaperVisibleBlocksTests(unittest.IsolatedAsyncioTestCase):
    """2026-10-18: eskiden sessiz `return None` olan engeller ve istisna artık görünür `blocked` döner."""

    async def test_disabled_is_visible(self):
        async def off():
            return {"enabled": False}
        with patch.object(auto_paper, "get_auto_paper_settings", new=off):
            res = await auto_paper.try_open_from_notification(_make_notification(symbol="OFFTRY", score=90.0))
        self.assertEqual((res or {}).get("reason"), "auto_paper_disabled")

    async def test_exception_is_visible(self):
        async def boom():
            raise RuntimeError("db down")
        with patch.object(auto_paper, "get_auto_paper_settings", new=boom):
            res = await auto_paper.try_open_from_notification(_make_notification(symbol="BOOMTRY", score=90.0))
        self.assertEqual((res or {}).get("status"), "blocked")
        self.assertTrue(str(res.get("reason")).startswith("exception:RuntimeError"))


class AutoPaperPushGateTests(unittest.IsolatedAsyncioTestCase):
    """2026-10-18: push kapısı + nabız istisnası `try_open_from_notification` İÇİNDE — tüm çağıranlar uyar;
    her sonuç tarama loguna TEK kez işlenir."""

    async def _try(self, notif, pushed=False):
        check = AsyncMock(return_value=pushed)
        impl = AsyncMock(return_value={"status": "opened", "trade_id": 1, "symbol": notif["symbol"]})
        note = MagicMock()
        with patch.object(config, "AUTO_PAPER_ONLY_ON_PUSH", True, create=True),              patch.object(auto_paper.database, "has_recent_pushed_notification", new=check),              patch.object(auto_paper, "_try_open_impl", new=impl),              patch("app.radar_scan_log.note_paper_result", new=note):
            res = await auto_paper.try_open_from_notification(notif)
        return res, impl, check, note

    async def test_non_velocity_caller_without_recent_push_is_blocked(self):
        # Hızlı yol / yükseliş / koruma-sonrası yeniden açma zarfı: push gitmemiş → açılmaz.
        res, impl, check, note = await self._try(_make_notification(symbol="NOPUSHTRY", score=90.0))
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["reason"], auto_paper._REASON_NO_PUSH)
        impl.assert_not_awaited()
        check.assert_awaited_once()
        note.assert_called_once_with("NOPUSHTRY", res)

    async def test_envelope_with_sent_push_skips_db_and_opens(self):
        notif = _make_notification(symbol="PUSHEDTRY", score=90.0)
        notif["sent_via_push"] = True
        res, impl, check, note = await self._try(notif)
        self.assertEqual(res["status"], "opened")
        check.assert_not_awaited()
        impl.assert_awaited_once()
        note.assert_called_once_with("PUSHEDTRY", res)

    async def test_recent_push_in_db_opens(self):
        res, impl, _check, note = await self._try(_make_notification(symbol="DBPUSHTRY", score=90.0), pushed=True)
        self.assertEqual(res["status"], "opened")
        note.assert_called_once()

    async def test_heartbeat_is_blocked_even_if_pushed(self):
        from app import notification_policy
        notif = _make_notification(symbol="HBTRY", score=90.0)
        notif.update(notify_tier=notification_policy.TIER_HEARTBEAT, sent_via_push=True)
        res, impl, _check, note = await self._try(notif, pushed=True)
        self.assertEqual(res["reason"], auto_paper._REASON_HEARTBEAT)
        impl.assert_not_awaited()
        note.assert_called_once_with("HBTRY", res)

    async def test_inner_block_noted_once(self):
        # Gerçek iç akış: kapalı ayar → `_blocked`; not yine tek kez düşer.
        async def off():
            return {"enabled": False}
        note = MagicMock()
        notif = _make_notification(symbol="OFF2TRY", score=90.0)
        notif["sent_via_push"] = True
        with patch.object(auto_paper, "get_auto_paper_settings", new=off),              patch("app.radar_scan_log.note_paper_result", new=note):
            res = await auto_paper.try_open_from_notification(notif)
        self.assertEqual(res["reason"], "auto_paper_disabled")
        note.assert_called_once_with("OFF2TRY", res)


class AutoPaperRegimeBadgeTests(unittest.IsolatedAsyncioTestCase):
    """2026-10-18 (kullanıcı kararı): BTC rejim rozeti otonom paper girişini engellemez (bayrakla eski davranış)."""

    async def _try(self, flag):
        notif = _make_notification(symbol="REGTRY", score=88.0)
        notif["regime_badge"] = "BTC_BEAR_REGIME_SHIELD"
        with patch.object(config, "AUTO_PAPER_BLOCK_ON_REGIME_BADGE", flag, create=True):
            return await auto_paper.try_open_from_notification(notif)

    async def test_badge_does_not_block_by_default(self):
        res = await self._try(False)
        self.assertNotEqual((res or {}).get("reason"), "risk_blocked:BTC_BEAR_REGIME_SHIELD")

    async def test_badge_blocks_when_flag_on(self):
        res = await self._try(True)
        self.assertEqual((res or {}).get("reason"), "risk_blocked:BTC_BEAR_REGIME_SHIELD")

    async def test_hard_risk_block_reason_still_blocks(self):
        notif = _make_notification(symbol="PANICTRY", score=88.0)
        notif["block_reason"] = "BTC_PANIC_DOWNTREND"
        res = await auto_paper.try_open_from_notification(notif)
        self.assertEqual((res or {}).get("reason"), "risk_blocked:BTC_PANIC_DOWNTREND")


class AutoPaperQualityFiltersTests(unittest.IsolatedAsyncioTestCase):
    """Otonom işlem kalite ve kârlılık kapıları: Zayıf MTF ve Stop Loss bekleme süresi."""

    async def test_weak_mtf_confluence_blocked(self):
        notif = _make_notification(score=75.0, price=100.0)
        notif["macd_mtf_verdict"] = "ZAYIF"
        notif["macd_mtf_confluence"] = 20.0

        with patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 1.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 100.0, "timestamp": time.time() * 1000}):
            res = await auto_paper.try_open_from_notification(notif)

        self.assertIsNotNone(res)
        self.assertEqual(res.get("status"), "blocked")
        self.assertEqual(res.get("reason"), "weak_mtf_confluence")

    async def test_stop_loss_cooldown_blocks_reentry(self):
        sym = "APTEST"
        auto_paper._stop_loss_cooldowns[sym] = time.time() + 300.0  # 5 dk bekleme
        try:
            notif = _make_notification(symbol=sym, score=80.0, price=100.0)
            res = await auto_paper.try_open_from_notification(notif)
            self.assertIsNotNone(res)
            self.assertEqual(res.get("status"), "blocked")
            self.assertEqual(res.get("reason"), "stop_loss_cooldown")
        finally:
            auto_paper._stop_loss_cooldowns.clear()

    async def test_stop_loss_cooldown_from_db_blocks_reentry(self):
        sym = "DBSLTEST"
        now = time.time()
        # Hafıza boş olsa dahi DB'de son 5 dk içinde stop_loss varsa engeller
        auto_paper._stop_loss_cooldowns.clear()
        with patch.object(auto_paper.database, "get_last_auto_paper_stop_loss_time", AsyncMock(return_value=now - 60.0)), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 1.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 100.0, "timestamp": now * 1000}):
            notif = _make_notification(symbol=sym, score=80.0, price=100.0)
            res = await auto_paper.try_open_from_notification(notif)
            self.assertIsNotNone(res)
            self.assertEqual(res.get("status"), "blocked")
            self.assertEqual(res.get("reason"), "stop_loss_cooldown")

    async def test_open_trade_discards_symbol_from_passive_symbols(self):
        sym = "PASSDISCARD"
        config.PASSIVE_SYMBOLS = {sym}
        notif = _make_notification(symbol=sym, score=80.0, price=100.0)
        with patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 1.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 100.0, "timestamp": time.time() * 1000}), \
             patch.object(auto_paper, "_open_new_trade", AsyncMock(return_value={"status": "opened"})):
            await auto_paper.try_open_from_notification(notif)
            self.assertNotIn(sym, config.PASSIVE_SYMBOLS)

    def test_reset_state_clears_sl_cooldowns(self):
        auto_paper._stop_loss_cooldowns["COIN1"] = time.time() + 100
        auto_paper.reset_state()
        self.assertNotIn("COIN1", auto_paper._stop_loss_cooldowns)


class AutoPaperPostWinAndLLMGateTests(unittest.IsolatedAsyncioTestCase):
    """Post-win cooldown, LLM İkinci Göz kapısı ve koruma kapanışı testleri (2026-09-29)."""

    def setUp(self):
        auto_paper.reset_state()

    def tearDown(self):
        auto_paper.reset_state()

    def test_reset_state_clears_post_win_cooldowns(self):
        auto_paper._post_win_cooldowns["WINCOIN"] = time.time() + 900
        auto_paper.reset_state()
        self.assertNotIn("WINCOIN", auto_paper._post_win_cooldowns)

    async def test_post_win_cooldown_blocks_entry(self):
        """Kârlı işlem sonrası post_win_cooldown süresi dolana kadar yeni giriş engellenmeli."""
        sym = "WINNER"
        now = time.time()
        auto_paper._post_win_cooldowns[sym] = now + 600

        notif = _make_notification(symbol=sym, score=85.0, price=50.0)
        with patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 1.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 50.0, "timestamp": now * 1000}), \
             patch.object(auto_paper, "_open_new_trade", AsyncMock()) as open_mock:

            res = await auto_paper.try_open_from_notification(notif)
            self.assertIsNotNone(res)
            self.assertEqual(res.get("status"), "blocked")
            self.assertEqual(res.get("reason"), "post_win_cooldown")
            open_mock.assert_not_awaited()

    async def test_llm_fake_verdict_blocks_entry(self):
        """LLM İkinci Göz FAKE/TUZAK tespiti yaptıysa (güven >= %50) işlem engellenmeli."""
        sym = "TRAPCOIN"
        now = time.time()
        notif = _make_notification(symbol=sym, score=85.0, price=10.0)
        notif["llm_verdict"] = "FAKE"
        notif["llm_confidence"] = 75

        with patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 1.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 10.0, "timestamp": now * 1000}), \
             patch.object(auto_paper, "_open_new_trade", AsyncMock()) as open_mock:

            res = await auto_paper.try_open_from_notification(notif)
            self.assertIsNotNone(res)
            self.assertEqual(res.get("status"), "blocked")
            self.assertEqual(res.get("reason"), "llm_fake_blocked")
            open_mock.assert_not_awaited()

    async def test_llm_low_confidence_devam_blocks_entry(self):
        """LLM DEVAM kararı verse bile güven %60'ın altındaysa (örneğin %50) işlem engellenmeli."""
        sym = "LOWCONF"
        now = time.time()
        notif = _make_notification(symbol=sym, score=85.0, price=20.0)
        notif["llm_verdict"] = "DEVAM"
        notif["llm_confidence"] = 50

        with patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 1.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 20.0, "timestamp": now * 1000}), \
             patch.object(auto_paper, "_open_new_trade", AsyncMock()) as open_mock:

            res = await auto_paper.try_open_from_notification(notif)
            self.assertIsNotNone(res)
            self.assertEqual(res.get("status"), "blocked")
            self.assertEqual(res.get("reason"), "llm_low_confidence")
            open_mock.assert_not_awaited()

    async def test_reopen_disabled_on_trailing_close(self):
        """reopen_after_protect_close=False iken trailing stop sonrası yeniden açma görevi başlatılmamalı."""
        now = time.time()
        trade = {
            "id": 201, "symbol": "TESTREOPEN", "status": "open", "entry_price": 100.0,
            "quantity": 10.0, "notification_id": "nid-201", "entry_time": now - 120,
        }
        with patch.object(auto_paper.database, "get_auto_paper_trade", AsyncMock(return_value=trade)), \
             patch.object(auto_paper.database, "close_auto_paper_trade", AsyncMock(return_value={
                "id": 201, "symbol": "TESTREOPEN", "entry_price": 100.0,
                "exit_price": 102.0, "quantity": 10.0, "pnl": 20.0, "pnl_pct": 2.0,
                "hold_seconds": 120, "exit_time": now, "exit_reason": "trailing_stop"
             })), \
             patch.object(auto_paper, "_start_background") as bg_mock, \
             patch.object(auto_paper, "_broadcast_trade", AsyncMock()), \
             patch.object(auto_paper, "get_auto_paper_settings", AsyncMock(return_value={
                 "reopen_after_protect_close": False, "post_win_cooldown_minutes": 15.0
             })):

            await auto_paper._close_trade(201, "TESTREOPEN", 102.0, now, "trailing_stop")
            # _start_background shouldn't be called for reopen
            for call in bg_mock.call_args_list:
                name = call.args[1] if len(call.args) > 1 else ""
                self.assertNotIn("reopen", str(name))
            # post_win_cooldowns should be set for TESTREOPEN
            self.assertIn("TESTREOPEN", auto_paper._post_win_cooldowns)
            self.assertGreater(auto_paper._post_win_cooldowns["TESTREOPEN"], now)


class AutoPaperModeFilterTests(unittest.TestCase):
    """2026-10-07 incelemesi: mod filtresi + bildirim dedup kapıları."""

    def _run(self, notification, settings):
        """try_open_from_notification'ı sabit ayarlarla çalıştır; sonucu döndür."""
        async def scenario():
            orig_settings = auto_paper.get_auto_paper_settings
            fake = dict(settings)
            fake.setdefault("enabled", True)
            fake.setdefault("min_score", 0.0)
            auto_paper.get_auto_paper_settings = AsyncMock(return_value=fake)
            try:
                return await auto_paper.try_open_from_notification(notification)
            finally:
                auto_paper.get_auto_paper_settings = orig_settings
        import asyncio
        return asyncio.run(scenario())

    def test_mode_outside_allowlist_blocked(self):
        """İzin listesinde olmayan mod engellenmeli (mode_not_allowed).

        Süper tarama bu kapıdan muaftır (kendi skor/ATR/hacim kapıları var);
        bu yüzden mod kapısını süper olmayan bir kaynakla sınıyoruz.
        """
        n = _make_notification(score=90.0, notif_id=9001)
        n["source"] = "radar"
        n["mode"] = "global_lead_lag"
        # Tek kanal kapısı (SUPER_SCAN_ONLY) bu testte devre dışı: sınanan
        # şey mod filtresi, kaynak filtresi değil.
        with patch.object(auto_paper.config, "SUPER_SCAN_ONLY", False):
            res = self._run(n, {"allowed_modes": ["trend_devam"]})
        self.assertIsNotNone(res)
        self.assertEqual(res.get("reason"), "mode_not_allowed")
        self.assertEqual(res.get("mode"), "global_lead_lag")

    def test_mode_in_allowlist_not_blocked_by_mode_gate(self):
        """İzinli mod mod kapısına takılmamalı (başka bir kapıda durabilir)."""
        n = _make_notification(score=90.0, notif_id=9002)
        n["mode"] = "trend_devam"
        res = self._run(n, {"allowed_modes": ["trend_devam"]})
        if res is not None:
            self.assertNotEqual(res.get("reason"), "mode_not_allowed")

    def test_empty_allowlist_allows_every_mode(self):
        """Boş liste = filtre kapalı (eski davranış); mod kapısı devreye girmez."""
        n = _make_notification(score=90.0, notif_id=9003)
        n["mode"] = "notr"
        res = self._run(n, {"allowed_modes": []})
        if res is not None:
            self.assertNotEqual(res.get("reason"), "mode_not_allowed")

    def test_unified_radar_mode_allowed_by_default(self):
        """P0-2: radar/birleşik bildirimi (`mode="unified"`) mod kapısına takılmamalı.

        Eski varsayılan `["trend_devam"]` radar yolunu tamamen kapatıyordu;
        `unified` artık izinli."""
        n = _make_notification(score=90.0, notif_id=9006)
        n["mode"] = "unified"
        res = self._run(n, {"allowed_modes": ["trend_devam", "unified"]})
        if res is not None:
            self.assertNotEqual(res.get("reason"), "mode_not_allowed")

    def test_negative_modes_still_excluded_by_default(self):
        """P0-2: kanıtsız/negatif modlar varsayılan listede KALMAMALI."""
        from app.routers.auto_paper import get_default_settings
        import asyncio
        defaults = asyncio.run(get_default_settings())
        self.assertNotIn("global_lead_lag", defaults["allowed_modes"])
        self.assertNotIn("notr", defaults["allowed_modes"])


    def test_symbol_dedup_blocks_recent_entry(self):
        """Aynı sembolde yakın zamanda giriş varsa engellenmeli (symbol_dedup)."""
        n = _make_notification(symbol="DEDUPX", score=90.0, notif_id=9004)
        n["mode"] = "trend_devam"
        orig = auto_paper.database.get_last_auto_paper_entry_time
        auto_paper.database.get_last_auto_paper_entry_time = AsyncMock(
            return_value=time.time() - 60.0)  # 1 dk önce giriş
        try:
            res = self._run(n, {"dedup_cooldown_minutes": 60.0})
        finally:
            auto_paper.database.get_last_auto_paper_entry_time = orig
        self.assertIsNotNone(res)
        self.assertEqual(res.get("reason"), "symbol_dedup")

    def test_symbol_dedup_disabled_when_zero(self):
        """dedup_cooldown_minutes=0 iken kapı devre dışı (eski davranış)."""
        n = _make_notification(symbol="DEDUPY", score=90.0, notif_id=9005)
        n["mode"] = "trend_devam"
        orig = auto_paper.database.get_last_auto_paper_entry_time
        called = []

        async def fake_entry(symbol):
            called.append(symbol)
            return time.time() - 10.0

        auto_paper.database.get_last_auto_paper_entry_time = fake_entry
        try:
            res = self._run(n, {"dedup_cooldown_minutes": 0.0})
        finally:
            auto_paper.database.get_last_auto_paper_entry_time = orig
        self.assertEqual(called, [], "0 iken DB sorgusu yapılmamalı")
        if res is not None:
            self.assertNotEqual(res.get("reason"), "symbol_dedup")

    def test_settings_roundtrip_preserves_new_keys(self):
        """Yeni ayarlar şemada tanınmalı: allowed_modes listesi + dedup sayısı.

        Varsayılanlar 2026-10-07 optimizasyonuyla AKTİF: yalnızca edge taşıyan
        modlar işlenir ve aynı sembole 60 dk içinde tekrar girilmez
        (bkz. docs/OTONOM_TRADE_TESHIS_2026-10-07.md §3.1).

        P0-2 (2026-10-07 denetimi): varsayılan ARTIK `["trend_devam","unified"]`.
        Eski `["trend_devam"]` radar yolunu (mode="unified") tamamen kapatıyordu;
        `unified` dar havuzla aynı işlem başı getiriyi verdiği için eklenmiştir.
        Bu testi güncelledik: eski tek-modluk değeri KODLUYordu ve düzeltmeyi
        engellerdi."""
        from app.routers.auto_paper import get_default_settings
        import asyncio
        defaults = asyncio.run(get_default_settings())
        self.assertIn("allowed_modes", defaults)
        self.assertIn("dedup_cooldown_minutes", defaults)
        # 2026-10-16 (tarama güncellemesi): `unified` çıkarıldı — 7 günlük bildirim
        # ölçümünde hit60 %19.5 (trend_devam %52.7); AUTO_PAPER_ALLOWED_MODES env.
        self.assertEqual(defaults["allowed_modes"], ["trend_devam"])
        self.assertEqual(defaults["dedup_cooldown_minutes"], 60.0)


class AutoPaperP0P2FixTests(unittest.IsolatedAsyncioTestCase):
    """2026-10-07 denetim düzeltmeleri: P0-3, P2-2, P2-3, P2-4."""

    def setUp(self):
        auto_paper.reset_state()

    def tearDown(self):
        auto_paper.reset_state()

    async def test_management_loop_reads_open_positions_without_reports_baseline(self):
        """P0-3: pozisyon yönetimi `apply_reports_baseline=False` ile okumalı."""
        seen = {}

        async def fake_list(**kwargs):
            seen.update(kwargs)
            return []

        with patch.object(auto_paper.database, "list_auto_paper_trades", fake_list):
            await auto_paper._check_open_positions()
        self.assertEqual(seen.get("status"), "open")
        self.assertIs(seen.get("apply_reports_baseline"), False)

    async def test_global_open_cap_reads_without_reports_baseline(self):
        """P0-3: global açık-pozisyon tavanı sayımı rapor filtresinden muaf olmalı."""
        now = time.time()
        seen = {}

        async def fake_list(**kwargs):
            seen.update(kwargs)
            return []

        notif = _make_notification(score=90.0, price=100.0)
        with patch.object(auto_paper.database, "list_auto_paper_trades", fake_list), \
             patch.object(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value=None)), \
             patch.object(auto_paper.database, "get_last_auto_paper_entry_time", AsyncMock(return_value=None)), \
             patch.object(auto_paper, "get_auto_paper_settings", AsyncMock(return_value={
                 "enabled": True, "min_score": 0.0, "max_open_positions": 5,
                 "dedup_cooldown_minutes": 0.0, "allowed_modes": []})), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 100.0, "timestamp": now * 1000}), \
             patch.object(auto_paper, "_open_new_trade", AsyncMock(return_value={"status": "opened"})):
            await auto_paper.try_open_from_notification(notif)
        self.assertIs(seen.get("apply_reports_baseline"), False,
                      "açık-pozisyon tavanı sayımı rapor başlangıcından muaf olmalı")

    async def test_dedup_skipped_when_position_open_tp_can_improve(self):
        """P2-3: açık pozisyon varken dedup atlanır → TP yukarı güncellenebilir."""
        sym = "TPRAISE"
        now = time.time()
        open_trade = _make_open_trade(symbol=sym, entry=100.0, target_pct=1.0)
        # Dedup geçmişte giriş gösterse bile (recent) TP güncellemesi ENGELLENMEMELİ.
        notif = _make_notification(symbol=sym, score=90.0, target_pct=5.0, price=100.0)
        with patch.object(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value=open_trade)), \
             patch.object(auto_paper.database, "get_last_auto_paper_entry_time", AsyncMock(return_value=now - 60.0)) as dedup_mock, \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 100.0, "timestamp": now * 1000}), \
             patch.object(auto_paper, "_update_existing_trade", AsyncMock(return_value={"status": "tp_updated"})) as upd_mock:
            res = await auto_paper.try_open_from_notification(notif)
        self.assertEqual(res.get("status"), "tp_updated")
        upd_mock.assert_awaited_once()
        dedup_mock.assert_not_awaited()

    async def test_dedup_still_blocks_new_entry_when_no_open_position(self):
        """P2-3 regresyonu: açık pozisyon yoksa dedup YENİ girişi yine engeller."""
        sym = "NEWDEDUP"
        now = time.time()
        notif = _make_notification(symbol=sym, score=90.0, price=100.0)
        with patch.object(auto_paper.database, "get_open_auto_paper_trade", AsyncMock(return_value=None)), \
             patch.object(auto_paper.database, "get_last_auto_paper_entry_time", AsyncMock(return_value=now - 60.0)), \
             patch.object(auto_paper, "get_auto_paper_settings", AsyncMock(return_value={
                 "enabled": True, "min_score": 0.0, "dedup_cooldown_minutes": 60.0})), \
             patch("app.routers.auto_paper.market.ticker_freshness", return_value={"fresh": True, "age_sec": 0.0}), \
             patch("app.routers.auto_paper.market.get_ticker", return_value={"last_price": 100.0, "timestamp": now * 1000}):
            res = await auto_paper.try_open_from_notification(notif)
        self.assertEqual(res.get("reason"), "symbol_dedup")

    async def test_breakeven_stop_triggers_sl_cooldown(self):
        """P2-4: `breakeven_stop` çıkışı SL cooldown ailesine dahil olmalı."""
        now = time.time()
        trade = {"id": 77, "symbol": "BESTOP", "status": "open", "entry_price": 100.0,
                 "quantity": 1.0, "entry_time": now - 60}
        with patch.object(auto_paper.database, "get_auto_paper_trade", AsyncMock(return_value=trade)), \
             patch.object(auto_paper.database, "close_auto_paper_trade", AsyncMock(return_value=True)), \
             patch.object(auto_paper, "_broadcast_trade", AsyncMock()), \
             patch.object(auto_paper, "_persist_cooldowns", AsyncMock()), \
             patch.object(auto_paper, "get_auto_paper_settings", AsyncMock(return_value={
                 "reopen_after_protect_close": False, "post_win_cooldown_minutes": 0.0,
                 "sl_cooldown_minutes": 5.0})):
            await auto_paper._close_trade(77, "BESTOP", 100.01, now, "breakeven_stop")
        self.assertIn("BESTOP", auto_paper._stop_loss_cooldowns)

    async def test_cooldowns_persist_and_restore(self):
        """P2-4: cooldown haritaları DB'ye yazılıp geri yüklenebilmeli."""
        now = time.time()
        auto_paper._stop_loss_cooldowns["PSL"] = now + 300.0
        auto_paper._post_win_cooldowns["PWIN"] = now + 600.0
        captured = {}

        async def fake_set(key, value):
            captured[key] = value

        with patch.object(auto_paper.database, "set_llm_setting", fake_set):
            await auto_paper._persist_cooldowns()
        payload = json.loads(captured[auto_paper._AUTO_PAPER_STATE_KEY])
        self.assertIn("PSL", payload["stop_loss_cooldowns"])
        self.assertIn("PWIN", payload["post_win_cooldowns"])

        # Belleği temizle → restore ile geri gelmeli.
        auto_paper._stop_loss_cooldowns.clear()
        auto_paper._post_win_cooldowns.clear()
        with patch.object(auto_paper.database, "get_llm_setting",
                          AsyncMock(return_value=json.dumps(payload))):
            await auto_paper.restore_runtime_state()
        self.assertIn("PSL", auto_paper._stop_loss_cooldowns)
        self.assertIn("PWIN", auto_paper._post_win_cooldowns)

    async def test_restore_drops_expired_cooldowns(self):
        """P2-4: süresi geçmiş cooldown'lar geri yüklemede atılmalı."""
        past = time.time() - 100.0
        payload = {"stop_loss_cooldowns": {"OLD": past}, "post_win_cooldowns": {}}
        auto_paper._stop_loss_cooldowns.clear()
        with patch.object(auto_paper.database, "get_llm_setting",
                          AsyncMock(return_value=json.dumps(payload))):
            await auto_paper.restore_runtime_state()
        self.assertNotIn("OLD", auto_paper._stop_loss_cooldowns)

    async def test_tp_primary_disabled_by_default(self):
        """2026-10-09: TP birincil çıkış varsayılan KAPALI olmalı.

        A/B (work/ab_tp_cancel.py): sabit TP'yi kaldırmak hem mum-ici hem
        muhafazakar close-only modelde en karlı ve tek train+test pozitif
        varyant (TP-off 6/6 pencere). config.py:883 + commit 928feaf de aynı
        varsayılanı (false) belgeliyor; P2-2'nin True'su bununla çelişiyordu.
        """
        from app.routers.auto_paper import get_default_settings
        defaults = await get_default_settings()
        self.assertFalse(defaults["tp_primary_exit_enabled"])
        self.assertFalse(defaults["tp_cancel_on_trail"])


# ---------------------------------------------------------------------------
# 2026-10-27 (Task 5): otonom paper bildirimin dondurulmuş işlem planını kullanır.
# ---------------------------------------------------------------------------
def _plan(now=None, **over):
    now = time.time() if now is None else now
    p = {
        "symbol": "PLANTRY", "bucket": "trend_devam", "entry_ref_price": 100.0,
        "max_amount_try": 40_000.0, "max_amount_binding": "book",
        "target_net_pct": 3.0, "target_gross_pct": 3.6, "target_price": 103.6,
        "stop_pct": 4.2, "stop_price": 95.8, "eta_minutes": 30.0,
        "exit_at": now + 45 * 60, "grace_minutes": 45.0,
        "hit_rate": 0.6, "sample_n": 40, "profile_exit": False,
        "warnings": [], "created_at": now,
    }
    p.update(over)
    return p


def _volatile_market():
    """ATR genişletmesini tetikleyecek oynak 5m mumlu sahte market."""
    m = MagicMock()
    closes = [100.0 + (5 if i % 2 else -5) for i in range(20)]
    m.get_ut_kline = MagicMock(return_value={
        "highs": [c + 4 for c in closes], "lows": [c - 4 for c in closes], "closes": closes})
    m.ensure_history = AsyncMock(return_value=None)
    return m


class AutoPaperTradePlanOpenTests(unittest.IsolatedAsyncioTestCase):
    SETTINGS = {"balance_pct": 10.0, "min_order_try": 100.0, "stop_loss_pct": 2.0,
                "volatility_sl_enabled": True, "max_target_pct": 0.0}

    async def _open(self, notif, settings=None, balance=1_000_000.0):
        captured = {}

        async def fake_open(trade_data, signal):
            captured.update(trade_data)
            return ({"id": 7}, "opened")

        with patch.object(auto_paper.database, "open_auto_paper_trade", new=fake_open), \
             patch.object(auto_paper, "_broadcast_trade", AsyncMock()), \
             patch.object(auto_paper, "record_entry_latency", MagicMock()), \
             patch.object(auto_paper, "extend_stream_universe", MagicMock()), \
             patch.object(auto_paper, "market", _volatile_market()):
            res = await auto_paper._open_new_trade(notif["symbol"], notif, 100.0,
                                                   dict(settings or self.SETTINGS), balance=balance)
        return res, captured

    def _notif(self, plan=None, **over):
        n = _make_notification(symbol="PLANTRY", target_pct=2.0)
        if plan is not None:
            n["trade_plan"] = plan
            n["plan_key"] = "PLANTRY:k1"
        n.update(over)
        return n

    async def test_plan_caps_order_value(self):
        # bakiye 1.000.000 × %10 = 100.000 → plan tavanı 40.000
        res, trade = await self._open(self._notif(_plan()))
        self.assertEqual("opened", res["status"])
        c = paper_ledger.commission_pct()
        self.assertAlmostEqual(40_000 / (1 + c), trade["order_value_try"], places=4)
        # hedef gerçekçi değil uyarısı da tavanı uygular
        _, trade2 = await self._open(self._notif(_plan(warnings=["hedef_gercekci_degil"])))
        self.assertAlmostEqual(40_000 / (1 + c), trade2["order_value_try"], places=4)
        # tavan sipariş değerinden büyükse değişmez
        _, trade3 = await self._open(self._notif(_plan(max_amount_try=500_000.0)))
        self.assertAlmostEqual(100_000 / (1 + c), trade3["order_value_try"], places=4)

    async def test_plan_tiny_cap_blocked_by_min_order(self):
        res, trade = await self._open(self._notif(_plan(max_amount_try=50.0,
                                                        warnings=["hedef_gercekci_degil"])))
        self.assertEqual("order_below_min", res["reason"])
        self.assertEqual({}, trade)

    async def test_plan_cap_helper_used_before_liquidity_gate(self):
        notif = self._notif(_plan())
        self.assertEqual(40_000.0, auto_paper._plan_capped_order_value(100_000.0, notif))
        self.assertEqual(30_000.0, auto_paper._plan_capped_order_value(30_000.0, notif))
        # veri yetersiz plan: tavan (defter tabanlı) YİNE uygulanır
        self.assertEqual(40_000.0, auto_paper._plan_capped_order_value(
            100_000.0, self._notif(_plan(warnings=["veri_yetersiz"]))))
        self.assertEqual(100_000.0, auto_paper._plan_capped_order_value(100_000.0, self._notif()))

    async def test_plan_sets_tp_enabled_and_stop_without_atr(self):
        plan = _plan()
        with patch.object(auto_paper, "_effective_sl_pct", MagicMock(return_value=0.5)) as atr:
            res, trade = await self._open(self._notif(plan, tp2_runner_pct=9.0))
        self.assertEqual("opened", res["status"])
        atr.assert_not_called()
        entry = trade["entry_price"]
        self.assertAlmostEqual(4.2, (1 - trade["stop_loss"] / entry) * 100, places=6)
        # brüt hedef doğrudan; maliyet işaretlemesi / TP2 yükseltmesi eklenmez
        self.assertAlmostEqual(entry * 1.036, trade["take_profit"], places=6)
        self.assertAlmostEqual(3.6, trade["notification_target_pct"], places=6)
        self.assertEqual("plan", trade["exit_profile"])
        expected_hold = (plan["exit_at"] - trade["entry_time"] + 45 * 60) / 60
        self.assertAlmostEqual(expected_hold, trade["max_hold_minutes"], places=3)
        ctx = json.loads(trade["plan_context"])
        self.assertAlmostEqual(plan["exit_at"], ctx["exit_at"], places=3)
        self.assertEqual(45.0, ctx["grace_minutes"])
        self.assertEqual("PLANTRY:k1", ctx["plan_key"])

    async def test_profile_exit_keeps_profile_stop(self):
        from app import ma_buy_profiles
        notif = self._notif(_plan(profile_exit=True, stop_pct=6.0, grace_minutes=0),
                            source="ma_buy", target_pct=9.0,
                            exit_profile={"name": ma_buy_profiles.H4_PROFILE_NAME, "stop_loss_pct": 6.0,
                                          "max_hold_minutes": 240.0, "trailing": True})
        with patch.object(auto_paper, "_effective_sl_pct", MagicMock(return_value=0.5)) as atr:
            res, trade = await self._open(notif)
        self.assertEqual("opened", res["status"])
        atr.assert_not_called()
        self.assertEqual(ma_buy_profiles.H4_PROFILE_NAME, trade["exit_profile"])
        self.assertEqual(240.0, trade["max_hold_minutes"])
        self.assertAlmostEqual(6.0, (1 - trade["stop_loss"] / trade["entry_price"]) * 100, places=6)
        self.assertIsNone(trade.get("plan_context"))
        c = paper_ledger.commission_pct()
        self.assertAlmostEqual(40_000 / (1 + c), trade["order_value_try"], places=4)
        # profil yolu: hedef işaretlemeli (bugünkü davranış)
        markup = paper_ledger.round_trip_markup(c, paper_ledger.slippage_pct(), exit_kind="take_profit")
        self.assertAlmostEqual(trade["entry_price"] * (1 + 0.09 + markup), trade["take_profit"], places=6)

    async def test_no_plan_unchanged(self):
        # 2026-11-25: oynaklık boyut çarpanı (D) bu testte nötrlenir — burada
        # sınanan şey plan/tavan semantiği, pozisyon boyutu politikası değil.
        fixed = 1_800_000_000.0
        with patch.object(auto_paper, "_vol_size_multiplier", lambda *_: 1.0),              patch("app.routers.auto_paper.time.time", return_value=fixed):
            _, base = await self._open(self._notif())
            _, insufficient = await self._open(self._notif(_plan(warnings=["veri_yetersiz"])))
            _, non_dict = await self._open(self._notif("bozuk"))
        self.assertIsNone(base["exit_profile"])
        self.assertIsNone(base["max_hold_minutes"])
        self.assertIsNone(base.get("plan_context"))
        c = paper_ledger.commission_pct()
        self.assertAlmostEqual(100_000 / (1 + c), base["order_value_try"], places=4)
        self.assertEqual(base, non_dict)
        # veri yetersiz plan: yalnız tutar tavanı uygulanır; hedef/stop/süre bugünkü gibi
        self.assertAlmostEqual(40_000 / (1 + c), insufficient["order_value_try"], places=4)
        for k in ("exit_profile", "max_hold_minutes", "stop_loss", "take_profit", "notification_target_pct"):
            self.assertEqual(base.get(k), insufficient.get(k), k)
        self.assertIsNone(insufficient.get("plan_context"))


class AutoPaperTradePlanManageTests(unittest.IsolatedAsyncioTestCase):
    SETTINGS = {"trailing_enabled": False, "breakeven_enabled": False,
                "tp_primary_exit_enabled": False, "max_hold_minutes": 120.0}

    def _trade(self, now, exit_at, grace=45.0, **over):
        entry_time = now - 50 * 60
        t = {
            "id": 77, "symbol": "PLANTRY", "status": "open", "entry_price": 100.0,
            "quantity": 10.0, "stop_loss": 95.8, "take_profit": 103.6, "peak_price": 100.0,
            "entry_time": entry_time, "breakeven_activated": False, "breakeven_stop": None,
            "trailing_activated": False, "trailing_stop": None,
            "exit_profile": "plan",
            "max_hold_minutes": (exit_at - entry_time + grace * 60) / 60,
            "plan_context": json.dumps({"exit_at": exit_at, "grace_minutes": grace, "plan_key": "PLANTRY:k1"}),
        }
        t.update(over)
        return t

    async def _manage(self, trade, now, price):
        mk = MagicMock()
        mk.symbols = ["plantry"]
        mk.get_ticker = MagicMock(return_value={"last_price": price, "timestamp": now * 1000})
        close = AsyncMock(return_value=None)
        with patch.object(auto_paper, "market", mk), \
             patch.object(auto_paper, "_close_trade", close), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()):
            await auto_paper._manage_single_trade(trade, now, 1.5, dict(self.SETTINGS))
        return close

    async def test_plan_exit_at_closes_when_net_positive(self):
        now = time.time()
        close = await self._manage(self._trade(now, exit_at=now - 60), now, 101.0)
        close.assert_awaited_once()
        self.assertEqual("plan_sure_doldu", close.await_args.args[4])

    async def test_plan_keeps_open_when_negative_before_grace(self):
        now = time.time()
        close = await self._manage(self._trade(now, exit_at=now - 60), now, 99.0)
        close.assert_not_awaited()

    async def test_plan_closes_after_grace_even_if_negative(self):
        now = time.time()
        close = await self._manage(self._trade(now, exit_at=now - 50 * 60 + 60, grace=1.0), now, 99.0)
        close.assert_awaited_once()
        self.assertEqual("plan_sure_doldu", close.await_args.args[4])

    async def test_plan_not_closed_before_exit_at(self):
        now = time.time()
        close = await self._manage(self._trade(now, exit_at=now + 600), now, 101.0)
        close.assert_not_awaited()

    async def test_plan_tp_exit_enabled_even_if_global_off(self):
        now = time.time()
        close = await self._manage(self._trade(now, exit_at=now + 600), now, 104.0)
        close.assert_awaited_once()
        self.assertEqual("take_profit", close.await_args.args[4])

    async def test_non_plan_trade_tp_still_gated(self):
        now = time.time()
        trade = self._trade(now, exit_at=now + 600, exit_profile=None, max_hold_minutes=None,
                            plan_context=None)
        close = await self._manage(trade, now, 104.0)
        close.assert_not_awaited()


class AutoPaperTradePlanFixRound1Tests(unittest.IsolatedAsyncioTestCase):
    """2026-10-27 fix round 1: dondurulmuş plan korunur; iz süren/başabaş/TP iptali kapalı; süresi geçmiş plan açılmaz."""
    SETTINGS = AutoPaperTradePlanManageTests.SETTINGS
    _trade = AutoPaperTradePlanManageTests._trade
    _manage = AutoPaperTradePlanManageTests._manage

    async def test_update_existing_trade_does_not_touch_plan_tp(self):
        calls = []
        orig = auto_paper.database
        auto_paper.database = _FakeDatabase(calls)
        try:
            trade = _make_open_trade(entry=100.0, target_pct=2.0)
            trade["exit_profile"] = "plan"
            out = await auto_paper._update_existing_trade(trade, _make_notification(target_pct=9.0), 101.0)
        finally:
            auto_paper.database = orig
        self.assertEqual("no_change", out["status"])
        self.assertEqual([], calls)

    async def test_plan_trade_no_trailing_breakeven_or_tp_cancel(self):
        now = time.time()
        trade = self._trade(now, exit_at=now + 600, peak_price=101.6)
        settings = {"trailing_enabled": True, "trailing_trigger_pct": 1.0, "trailing_gap_pct": 0.3,
                    "breakeven_enabled": True, "breakeven_buffer_pct": 0.02,
                    "tp_cancel_on_trail": True, "tp_primary_exit_enabled": False, "max_hold_minutes": 120.0}
        mk = MagicMock()
        mk.symbols = ["plantry"]
        mk.get_ticker = MagicMock(return_value={"last_price": 101.5, "timestamp": now * 1000})
        close = AsyncMock(return_value=None)
        trail = AsyncMock()
        be = AsyncMock()
        cancel = AsyncMock()
        with patch.object(auto_paper, "market", mk), \
             patch.object(auto_paper, "_close_trade", close), \
             patch.object(auto_paper.database, "update_auto_paper_peak", AsyncMock()), \
             patch.object(auto_paper.database, "update_auto_paper_trailing", trail, create=True), \
             patch.object(auto_paper.database, "update_auto_paper_breakeven", be, create=True), \
             patch.object(auto_paper.database, "cancel_auto_paper_trade_tp", cancel, create=True):
            await auto_paper._manage_single_trade(trade, now, 1.0, settings)
            # fiyat zirveden geri çekilir: iz süren olsaydı 101.6×(1-0.003)=101.29 altında kapatırdı
            mk.get_ticker = MagicMock(return_value={"last_price": 101.0, "timestamp": now * 1000})
            await auto_paper._manage_single_trade(trade, now, 1.0, settings)
        close.assert_not_awaited()
        trail.assert_not_awaited()
        be.assert_not_awaited()
        cancel.assert_not_awaited()

    async def test_plan_check_yields_to_take_profit(self):
        now = time.time()
        close = await self._manage(self._trade(now, exit_at=now - 60), now, 104.0)
        close.assert_awaited_once()
        self.assertEqual("take_profit", close.await_args.args[4])

    async def test_plan_check_yields_to_stop_loss(self):
        now = time.time()
        # ek süre de bitti (plan "cik" der) ama fiyat stop altında → stop_loss kendi dolum modeliyle
        close = await self._manage(self._trade(now, exit_at=now - 50 * 60 + 60, grace=1.0), now, 95.0)
        close.assert_awaited_once()
        self.assertEqual("stop_loss", close.await_args.args[4])

    async def test_plan_expired_at_open_is_blocked(self):
        t = AutoPaperTradePlanOpenTests()
        notif = t._notif(_plan(exit_at=time.time() - 3600, grace_minutes=1.0))
        res, trade = await t._open(notif)
        self.assertEqual("blocked", res["status"])
        self.assertEqual("plan_expired", res["reason"])
        self.assertEqual({}, trade)


class StaleTickerLogGateTests(unittest.TestCase):
    """2026-11-10: bayat-ticker log gürültü kapısı (yalnız log sıklığı).

    Likit olmayan sembollerde miniTicker yalnız işlem olunca satır taşır;
    15 sn tazelik kapısı her 5 sn'lik yönetim turunda uyarı basardı
    (HAEDAL/MITO/AVAX). Kapı log satırlarını sembol başına 5 dk'da bir
    geçirir; REST fiyat yedeği HER TURDA çalışmaya devam eder.
    """

    def setUp(self):
        auto_paper._STALE_TICKER_LOG_AT.clear()

    def tearDown(self):
        auto_paper._STALE_TICKER_LOG_AT.clear()

    def test_first_call_logs_then_silenced_until_interval(self):
        now = 1000.0
        self.assertTrue(auto_paper._stale_ticker_log_gate("HAEDALTRY", now))
        # Aralık içindeki turlar sessiz kalır (ticari davranış değişmez).
        self.assertFalse(auto_paper._stale_ticker_log_gate("HAEDALTRY", now + 5))
        self.assertFalse(auto_paper._stale_ticker_log_gate("HAEDALTRY", now + 299))
        # Aralık dolduğunda tekrar loglanır.
        self.assertTrue(auto_paper._stale_ticker_log_gate("HAEDALTRY", now + 300))

    def test_symbols_are_independent(self):
        now = 1000.0
        self.assertTrue(auto_paper._stale_ticker_log_gate("HAEDALTRY", now))
        self.assertTrue(auto_paper._stale_ticker_log_gate("MITOTRY", now))
        self.assertFalse(auto_paper._stale_ticker_log_gate("HAEDALTRY", now + 1))

    def test_gate_is_sticky_across_freshness_flaps(self):
        # 2026-11-10 flap düzeltmesi: ara "taze" anlar sayacı SIFIRLAMAZ.
        # AVAXTRY'de miniTicker ~15-20 sn kadansla geldiği için ticker yaşı 15
        # sn eşiğinin hemen üstünde salınıyor; eski pop davranışıyla sayaç her
        # taze turda temizlenip uyarı yine her turda basılıyordu.
        now = 1000.0
        self.assertTrue(auto_paper._stale_ticker_log_gate("AVAXTRY", now))
        self.assertFalse(auto_paper._stale_ticker_log_gate("AVAXTRY", now + 10))
        self.assertFalse(auto_paper._stale_ticker_log_gate("AVAXTRY", now + 200))
        self.assertFalse(auto_paper._stale_ticker_log_gate("AVAXTRY", now + 299))
        # Aralık dolduğunda bir sonraki bayat turda tekrar loglanır.
        self.assertTrue(auto_paper._stale_ticker_log_gate("AVAXTRY", now + 300))


if __name__ == "__main__":
    unittest.main()

