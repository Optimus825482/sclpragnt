import ast
import asyncio
import os
import sqlite3
import pathlib
import unittest
from unittest.mock import AsyncMock, patch


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _backend_sources():
    """Combined source of main + extracted router modules (post-split layout)."""
    app_dir = ROOT / "app"
    files = [app_dir / "main.py", app_dir / "api_common.py", app_dir / "state.py"]
    files += sorted((app_dir / "routers").glob("*.py"))
    return "\n".join(p.read_text(encoding="utf-8") for p in files)


class RegressionContracts(unittest.TestCase):
    def test_open_position_payloads_are_sorted_newest_first(self):
        source = _backend_sources()

        self.assertIn('"entry_time": pos.get("entry_time")', source)
        self.assertGreaterEqual(
            source.count('sort(key=lambda item: float(item.get("entry_time") or 0), reverse=True)'),
            2,
        )

    def test_price_watch_intent_resolves_explicit_and_conversation_symbol(self):
        from app.main import _price_watch_symbol

        self.assertEqual(
            _price_watch_symbol([{"role": "user", "content": "DODOTRY fiyatı izle"}]),
            "DODOTRY",
        )
        self.assertEqual(
            _price_watch_symbol(
                [
                    {"role": "user", "content": "DODOTRY ne durumda?"},
                    {"role": "user", "content": "fiyatı canlı izle"},
                ]
            ),
            "DODOTRY",
        )
        self.assertIsNone(_price_watch_symbol([{"role": "user", "content": "DODOTRY analiz et"}]))

    def test_strategy_chat_has_live_analysis_and_price_sse_contract(self):
        source = _backend_sources()
        self.assertIn('"live_analysis_contract"', source)
        self.assertIn("event: price", source)
        self.assertIn("watch_completed", source)
        self.assertIn("failed_breakout", source)

    def test_market_analysis_avoids_repetitive_disclaimer_language(self):
        llm_source = (ROOT / "app" / "llm_analysis.py").read_text(encoding="utf-8")
        main_source = _backend_sources()
        self.assertIn("tekrarlayan sorumluluk uyarıları ekleme", llm_source)
        self.assertIn("kullanıcı istemedikçe sorumluluk veya garanti uyarısı yazma", main_source)
        self.assertNotIn("Bu kısa akış tek başına al/sat kararı değildir", main_source)

    def test_portfolio_replay_has_exact_flawless_victory_profiles(self):
        from scripts.run_portfolio_backtest import pine_profile

        self.assertEqual(pine_profile("v1")["bb_period"], 21)
        self.assertIsNone(pine_profile("v1")["stop_pct"])
        self.assertEqual(pine_profile("v2")["stop_pct"], 0.06604)
        self.assertEqual(pine_profile("v2")["tp_pct"], 0.02328)
        self.assertEqual(pine_profile("v3")["mfi_period"], 16)
        self.assertEqual(pine_profile("v3")["buy_mfi_max"], 59.0)
        self.assertEqual(pine_profile("v3")["sell_rsi_min"], 69.0)
        self.assertEqual(pine_profile("v3")["sell_mfi_min"], 69.0)
        self.assertEqual(pine_profile("v3")["stop_pct"], 0.08882)
        self.assertEqual(pine_profile("v3")["tp_pct"], 0.02317)

    def test_portfolio_replay_reads_normalized_historical_candles(self):
        from scripts.run_portfolio_backtest import rows_to_series

        series = rows_to_series(
            [
                {
                    "open_time": 1_000_000,
                    "close_time": 1_299_999,
                    "open": 100.0,
                    "high": 103.0,
                    "low": 99.0,
                    "close": 102.0,
                    "volume": 12.0,
                },
                {
                    "open_time": 1_300_000,
                    "close_time": 1_599_999,
                    "open": 102.0,
                    "high": 104.0,
                    "low": 101.0,
                    "close": 103.0,
                    "volume": 15.0,
                },
            ]
        )

        self.assertEqual(series["opens"], [100.0, 102.0])
        self.assertEqual(series["closes"], [102.0, 103.0])
        self.assertEqual(series["times"], [1299, 1599])

    def test_portfolio_replay_historical_db_uses_requested_window_and_warmup(self):
        from scripts.run_portfolio_backtest import load_market

        start_ts, end_ts, days = 2_000_000, 2_100_000, 1
        cached_rows = [
            {
                "open_time": 1_000_000,
                "close_time": 1_299_999,
                "open": 100.0,
                "high": 103.0,
                "low": 99.0,
                "close": 102.0,
                "volume": 12.0,
            }
        ]

        async def exercise():
            with patch(
                "scripts.run_portfolio_backtest.database.get_market_candles", new=AsyncMock(return_value=cached_rows)
            ) as get_candles:
                loaded = await load_market(["BTCTRY"], days, "historical-db", start_ts, end_ts)
            return loaded, get_candles.await_args.args

        loaded, call_args = asyncio.run(exercise())
        self.assertEqual(call_args, ("BTCTRY", "5m", start_ts * 1000 - days * 86400 * 1000, end_ts * 1000))
        self.assertEqual(loaded[0][0], "BTCTRY")
        self.assertEqual(loaded[0][1]["closes"], [102.0])

    def test_portfolio_replay_historical_cache_and_mtm_cost_contracts(self):
        source = (ROOT / "scripts" / "run_portfolio_backtest.py").read_text(encoding="utf-8")
        self.assertIn('args.data_source == "historical-db"', source)
        self.assertIn('"historical_cached_requested_symbols"', source)
        self.assertIn("liquidation_fill = mark_price", source)
        self.assertIn("exit_fee = marked_value * config.COMMISSION_PCT", source)

    def test_portfolio_profit_lock_arms_only_after_the_trigger(self):
        from scripts.run_portfolio_backtest import arm_profit_lock

        position = {"entry": 100.0}
        self.assertFalse(arm_profit_lock(position, 100.49, 0.005, 0.0035))
        self.assertNotIn("profit_lock_stop", position)
        self.assertTrue(arm_profit_lock(position, 100.50, 0.005, 0.0035))
        self.assertAlmostEqual(position["profit_lock_stop"], 100.35)
        self.assertFalse(arm_profit_lock(position, 101.0, 0.005, 0.0035))

    def test_portfolio_replay_supports_an_experimental_risk_stop(self):
        source = (ROOT / "scripts" / "run_portfolio_backtest.py").read_text(encoding="utf-8")
        self.assertIn("args.risk_stop_pct is not None", source)
        self.assertIn('"risk_stop_pct": stop_pct', source)

    def test_alert_trigger_uses_a_boolean_false_for_postgres(self):
        """DAVRANIŞ (kaynak-metni değil): rearm, `rearm_threshold` dolu bir
        kural tetiklendiğinde GERÇEK SQL boolean `FALSE` yazar.

        Postgres-only veri katmanında rearm bayrağı `?` ile parametreleştirilirse
        (ya da SQLite `0`/`1` literal'i kalırsa) tip hatası verir. Bu test
        `record_alert_trigger`'ı sahte bağlantıyla GERÇEKTEN çalıştırır ve
        üretilen UPDATE SQL'ini inceler — metin grep'inin aksine ölü kodda/
        yorumda duran bir dize testi yanlış yeşil yapamaz.
        """
        from app import database

        class _Cursor:
            def __init__(self, rowcount=1, row=None):
                self.rowcount = rowcount
                self._row = row

            def fetchone(self):
                return self._row

        class _Conn:
            def __init__(self):
                self.statements = []
                self.commits = 0

            def execute(self, sql, params=()):
                self.statements.append((sql, params))
                head = sql.lstrip().upper()
                if head.startswith("INSERT"):
                    return _Cursor(rowcount=1)  # yeni tetik kaydı yazıldı
                if head.startswith("SELECT"):
                    return _Cursor(row={"id": 7, "event_key": params[0]})
                return _Cursor()

            def commit(self):
                self.commits += 1

            def rollback(self):
                pass

        conn = _Conn()

        async def fake_run_db(operation):
            return operation(conn)

        with patch("app.database._run_db", new=fake_run_db):
            asyncio.run(database.record_alert_trigger(7, "evt:1", 42.0, "mesaj"))

        updates = [(s, p) for s, p in conn.statements if s.lstrip().upper().startswith("UPDATE")]
        self.assertEqual(1, len(updates), "rearm UPDATE'i üretilmedi")
        sql = updates[0][0]
        self.assertIn("ELSE FALSE END", sql, "rearm bayrağı GERÇEK SQL boolean FALSE ile yazılmalı (Postgres)")
        self.assertNotIn("ELSE ? END", sql, "boolean literal parametreleştirildi → Postgres tip hatası")
        self.assertIn("WHEN rearm_threshold IS NULL", sql, "rearm yalnız rearm_threshold tanımlıyken sıfırlanmalı")
        self.assertEqual(1, conn.commits, "tetik kaydı için tam bir COMMIT olmalı")

    def test_tts_normalizes_turkish_market_numbers(self):
        from app.main import _speech_text

        spoken = _speech_text("-0.719 · %0.147 · 1283x · 5m · 1h · 12.18 😀")
        self.assertIn("eksi 0 virgül 719", spoken)
        self.assertIn("yüzde 0 virgül 147", spoken)
        self.assertIn("1283 kat", spoken)
        self.assertIn("5 dakika", spoken)
        self.assertIn("1 saat", spoken)
        self.assertIn("12 virgül 18", spoken)
        self.assertNotIn("😀", spoken)

    # 2026-10-07: burada üç adet `self.assertTrue(True)` no-op testi vardı
    # (test_backtest_fill_model_charges_round_trip_costs,
    #  test_backtest_has_explicit_microstructure_and_spread_contract,
    #  test_custom_exit_policy_is_not_forced_to_use_tp_sl). Üçünün de konusu
    # olan eski backtest modülü 2026-09-06'da tamamen kaldırıldı; geriye yalnız
    # "Backtest kaldırıldı" yorumu + `assertTrue(True)` kalmıştı → hiçbir şey
    # doğrulamıyorlardı. Davranışsal bir eşdeğerleri olmadığı için SİLİNDİLER.

    def test_llm_exit_creates_symbol_reentry_lock(self):
        source = (ROOT / "app" / "analyzer.py").read_text(encoding="utf-8")
        self.assertIn("LLM_REENTRY_COOLDOWN_SEC", source)
        self.assertIn("LLM_REENTRY_MIN_MOVE_PCT", source)
        self.assertIn("rearm_required_pct", source)
        self.assertIn("atr_pct_at_exit", source)
        self.assertIn("except (TypeError, ValueError)", source)
        self.assertIn("LLM_REENTRY_BLOCKED", source)
        self.assertIn("requires_fresh_setup", source)

    def test_llm_entry_has_overextension_and_microstructure_gate(self):
        source = _backend_sources()
        self.assertIn("_llm_entry_quality_gate", source)
        self.assertIn("overbought_rsi", source)
        self.assertIn("negative_orderflow", source)
        self.assertIn("spread_above_entry_limit", source)
        self.assertIn("symbol_loss_streak", source)
        self.assertIn("symbol_negative_net_expectancy", source)
        self.assertIn('"spread_above_entry_limit"', source)
        self.assertIn('"negative_orderflow"', source)

    def test_llm_entry_gate_rejects_biotry_like_overbought_setup(self):
        from app.main import _llm_entry_quality_gate

        snapshot = {
            "data_ready": True,
            "price": 1.203,
            "trend": {"alignment": "bullish"},
            "momentum": {"rsi_14": 95, "stochastic": {"k": 96}, "mfi_14": 83},
            "oscillators": {"values": {"cci_20": 253}},
            "liquidity": {"spread_pct": 0.166, "orderflow_imbalance": -0.399},
            "channels": {"bollinger": {"upper": 1.202}},
        }
        ok, reasons = _llm_entry_quality_gate(
            snapshot,
            {
                "trades": 4,
                "current_loss_streak": 3,
                "expectancy_net_pnl": -0.5,
            },
        )
        self.assertFalse(ok)
        self.assertIn("overbought_rsi", reasons)
        self.assertIn("negative_orderflow", reasons)
        self.assertIn("symbol_loss_streak", reasons)

    def test_llm_system_prompt_has_trade_manager_rules(self):
        source = (ROOT / "app" / "llm_analysis.py").read_text(encoding="utf-8")
        self.assertIn("TRADE_MANAGER_RULES", source)
        self.assertIn("cooldown ve sembolün dinamik re-arm", source)

    def test_entry_policy_endpoint_exposes_auditable_contract(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('@app.get("/api/llm/entry-policy")', source)
        self.assertIn('"policy_version": "scalper-trade-manager-v2"', source)

    def test_llm_reentry_cooldown_is_shorter_after_profit(self):
        source = (ROOT / "app" / "analyzer.py").read_text(encoding="utf-8")
        config_source = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        self.assertIn("LLM_PROFIT_REENTRY_COOLDOWN_SEC", source)
        self.assertIn('float(trade.get("pnl") or 0.0) > 0', source)
        self.assertIn("str(5 * 60)", config_source)
        self.assertIn("str(30 * 60)", config_source)

    def test_alert_can_trigger_gated_paper_entry(self):
        source = (ROOT / "app" / "alerting.py").read_text(encoding="utf-8")
        main_source = _backend_sources()
        self.assertIn("on_paper_trigger=None", source)
        self.assertIn('"auto_paper_trade" in channels', source)
        self.assertIn("on_paper_trigger=auto_open_from_alert", main_source)
        self.assertIn('"source": "market_alert"', main_source)
        self.assertIn('"auto_paper_trade"', main_source)

    def test_health_defaults_to_postgres(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('os.getenv("DB_BACKEND", "postgres")', source)

    def test_postgres_backup_is_custom_format_and_validated(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("async def _create_postgres_backup()", source)
        self.assertIn('"--format=custom"', source)
        self.assertIn('"--no-acl"', source)
        self.assertIn('backup_file.read(5) != b"PGDMP"', source)
        self.assertIn('["pg_restore", "--list", path]', source)
        # Başlık sözlüğü artık ayrı bir değişkene atanıyor (Content-Disposition eklendi).
        self.assertIn('headers = {"X-Backup-Format": "postgresql-custom", "X-Backup-Verified": "PGDMP"}', source)

    def test_settings_uses_validated_postgres_backup_route(self):
        source = (ROOT.parent / "frontend" / "app" / "settings" / "page.tsx").read_text(encoding="utf-8")
        self.assertIn("`${API_BASE}/api/postgres/backup`", source)
        self.assertIn("Sunucunun ürettiği dosya geçerli PostgreSQL custom-format yedeği değil", source)

    def test_production_entrypoint_is_postgres_only(self):
        source = (ROOT / "entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn("${DB_BACKEND:-postgres}", source)
        self.assertIn("DATABASE_URL", source)
        self.assertIn("exit 1", source)

    def test_default_skill_uses_postgres_boolean_literal(self):
        source = (ROOT / "app" / "database.py").read_text(encoding="utf-8")
        # 2026-09-04: veri katmanı postgres-only; SQLite literal'i kalmamalı.
        self.assertIn('enabled_literal = "TRUE"', source)
        self.assertNotIn('enabled_literal = "1"', source)
        self.assertIn("VALUES(?,?,{enabled_literal},?)", source)

    def test_postgres_migration_retries_transient_connection_failures(self):
        source = (ROOT / "scripts" / "run_postgres_migration.py").read_text(encoding="utf-8")
        self.assertIn("_MAX_ATTEMPTS = 20", source)
        self.assertIn("for attempt in range(1, _MAX_ATTEMPTS + 1)", source)
        self.assertIn("await asyncio.sleep(_RETRY_SLEEP_SEC)", source)
        self.assertIn('"LockNotAvailableError"', source)
        self.assertIn("pg_advisory_lock", source)
        self.assertIn("schema_sha256", source)
        self.assertIn("PostgreSQL migration bağlantı/kilit beklemesi tükendi", source)

    def test_compose_forces_postgres_backend(self):
        source = (ROOT.parent / "docker-compose.yaml").read_text(encoding="utf-8")
        self.assertIn("DB_BACKEND: postgres", source)

    def test_compose_yaml_valid_and_no_duplicate_keys(self):
        """DEPLOY REGRESYONU (2026-10-12): `COMBINED_RISING_TOP_N` environment
        bloğunda İKİ kez tanımlıydı → `docker compose up` "no service selected"
        ile düştü. Compose geçerli YAML olmalı ve HİÇBİR blokta yinelenen anahtar
        bulunmamalı (aksi halde Coolify deploy'u servis seçemez)."""
        import yaml

        path = ROOT.parent / "docker-compose.yaml"
        raw = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
        # 1) Servisler tanınıyor mu?
        self.assertIn("services", data)
        self.assertIn("backend", data["services"])
        self.assertIn("gateway", data["services"])
        self.assertIn("postgres", data["services"])
        # 2) Yinelenen anahtar taraması (indent bazlı; YAML aynı bloğu son kazanır
        #    diye sessizce yutar — bu yüzden elle tararız).
        import re

        stack: list[tuple[int, dict]] = []
        dups: list[str] = []
        for i, ln in enumerate(raw.splitlines(), 1):
            if not ln.strip() or ln.strip().startswith("#"):
                continue
            indent = len(ln) - len(ln.lstrip())
            m = re.match(r"(\s*)([A-Za-z0-9_.-]+):", ln)
            if not m:
                continue
            key = m.group(2)
            while stack and stack[-1][0] >= indent:
                stack.pop()
            if stack and stack[-1][0] < indent:
                if key in stack[-1][1]:
                    dups.append(f"{key} (satır {stack[-1][1][key]} ve {i})")
                else:
                    stack[-1][1][key] = i
            stack.append((indent, {}))
        self.assertEqual(dups, [], f"docker-compose.yaml'da yinelenen anahtar: {dups}")

    def test_compose_traefik_routing_targets_gateway_correctly(self):
        """DEPLOY REGRESYONU (2026-10-12 #2): dışarıdan "no available server".

        Gateway İKİ ağda (`default` + `coolify`). Traefik'e
        `traefik.docker.network` verilmezse çok ağlı konteynerin IP'sini
        RASTGELE bir ağdan seçer; `default` seçilirse Traefik o IP'ye ulaşamaz
        → router var ama arkasında sağlıklı sunucu yok → "no available server".
        Ayrıca `loadbalancer.server.port` olmadan Traefik servisin portunu
        bilemez. İkisi birlikte gateway'in Traefik tanımını kurar."""
        import yaml

        data = yaml.safe_load((ROOT.parent / "docker-compose.yaml").read_text(encoding="utf-8"))
        gw = data["services"]["gateway"]
        labels = gw.get("labels", [])
        # 1) Traefik'e açıkça bağlanmalı.
        self.assertIn("traefik.enable=true", labels)
        # 2) Çok ağlı servis için hedef ağ SABİTLENMELİ (yoksa rastgele IP →
        #    "no available server"). Gateway hangi ağlardaysa o setin içinde
        #    olmalı.
        net_labels = [l for l in labels if l.startswith("traefik.docker.network=")]
        self.assertEqual(
            len(net_labels),
            1,
            "gateway çok ağlı; tam olarak bir traefik.docker.network etiketi olmalı",
        )
        target_net = net_labels[0].split("=", 1)[1]
        self.assertIn(
            target_net,
            gw.get("networks", []),
            f"traefik.docker.network={target_net} gateway'in ağları arasında değil",
        )
        # 3) Traefik servisin portunu bilmeli (nginx 80 dinler).
        self.assertIn(
            "traefik.http.services.gateway.loadbalancer.server.port=80",
            labels,
            "loadbalancer.server.port yoksa Traefik servisi tanımlayamaz",
        )

    def test_compose_passes_runtime_strategy_and_llm_configuration(self):
        source = (ROOT.parent / "docker-compose.yaml").read_text(encoding="utf-8")
        self.assertIn("LLM_ENCRYPTION_KEY: ${LLM_ENCRYPTION_KEY:?", source)
        self.assertIn("TOP_GAINERS_AUTO_ACTIVATE: ${TOP_GAINERS_AUTO_ACTIVATE:-true}", source)
        self.assertIn("TOP_GAINERS_LIMIT: ${TOP_GAINERS_LIMIT:-10}", source)
        self.assertIn("TOP_GAINERS_REFRESH_SEC: ${TOP_GAINERS_REFRESH_SEC:-600}", source)
        self.assertIn("NEXT_PUBLIC_VAPID_PUBLIC_KEY: ${NEXT_PUBLIC_VAPID_PUBLIC_KEY:-}", source)

        dockerfile = (ROOT.parent / "frontend" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("ARG NEXT_PUBLIC_VAPID_PUBLIC_KEY", dockerfile)
        self.assertIn("ENV NEXT_PUBLIC_VAPID_PUBLIC_KEY=${NEXT_PUBLIC_VAPID_PUBLIC_KEY}", dockerfile)
        self.assertNotIn("DB_BACKEND: ${DB_BACKEND:-postgres}", source)
        self.assertIn("@postgres:5432/${POSTGRES_DB:-scalper}", source)
        self.assertNotIn("DATABASE_URL:-postgresql://", source)

    def test_dynamic_top_gainer_monitor_and_symbol_activity_are_scheduled(self):
        source = _backend_sources()
        config_source = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        self.assertIn("async def refresh_top_gainer_symbols()", source)
        self.assertIn("async def refresh_symbol_activity()", source)
        self.assertIn('_start_background(symbol_activity_loop, "symbol-activity")', source)
        self.assertIn('_start_background(top_gainers_refresh_loop, "top-gainers-monitor")', source)
        self.assertNotIn("asyncio.create_task(top_gainers_refresh_loop()", source)
        self.assertIn('@app.get("/api/market/top-gainers")', source)
        self.assertIn("SYMBOL_ACTIVITY_REFRESH_SEC", config_source)
        self.assertIn("SYMBOL_ACTIVITY_MIN_RANGE_15M_PCT", config_source)
        self.assertIn("SYMBOL_ACTIVITY_FILTER_ENABLED", config_source)
        self.assertIn("SYMBOL_ACTIVITY_STATUS", config_source)
        self.assertIn("TOP_GAINERS_LIMIT = max(1, min(50", config_source)
        self.assertIn("TOP_GAINERS_REFRESH_SEC = max(60", config_source)
        self.assertIn('source": "binance_tr_public_24h_ticker"', source)
        self.assertIn('known_try = set(await trading_symbols("TRY"))', source)

    def test_compose_has_bounded_shutdown_and_postgres_startup_grace(self):
        source = (ROOT.parent / "docker-compose.yaml").read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("stop_grace_period:"), 4)
        postgres = source[source.index("  postgres:") : source.index("  backend:")]
        self.assertIn("start_period: 30s", postgres)
        self.assertIn("retries: 12", postgres)

    def test_symbol_activity_is_enforced_at_the_writer_boundary(self):
        """DAVRANIŞ (kaynak-metni değil): pasif sembol YAZICI SINIRINDA reddedilir.

        Eski sürüm yalnız `_open_position_unlocked` KAYNAK METNİNDE
        `config.PASSIVE_SYMBOLS` dizesini arıyordu; kapı silinip aynı metin bir
        yorumda kalsa bile geçerdi. Bu sürüm fonksiyonu GERÇEKTEN çalıştırır:
        pasif bir sembol `BUY_BLOCKED` dönmeli ve sinyal kalıcılaştırılmalı.
        """
        import app.analyzer as analyzer_mod
        from app.analyzer import ScalpAnalyzer
        from app.config import config

        analyzer = ScalpAnalyzer(None)
        saved: list[dict] = []

        async def fake_save_signal(payload):
            saved.append(payload)

        activity = {"checks": {"m1_flat": False, "range_15m": True}}
        with (
            patch.object(config, "SYMBOL_ACTIVITY_FILTER_ENABLED", True),
            patch.object(config, "PASSIVE_SYMBOLS", {"PASSTRY"}),
            patch.object(config, "SYMBOL_ACTIVITY_STATUS", {"PASSTRY": activity}),
            patch.object(analyzer_mod.database, "save_signal", new=fake_save_signal),
        ):
            blocked = asyncio.run(analyzer._open_position_unlocked("PASSTRY", 100.0, strat_name="MOMENTUM"))

        self.assertIsInstance(blocked, dict, "pasif sembol yazıcıda engellenmedi")
        self.assertEqual("BUY_BLOCKED", blocked["action"])
        self.assertEqual("PASSTRY", blocked["symbol"])
        self.assertTrue(blocked["reason"].startswith("symbol_activity:passive"), blocked["reason"])
        self.assertIn("m1_flat", blocked["reason"], "başarısız aktivite kontrolü nedene eklenmedi")
        self.assertEqual(1, len(saved), "engel sinyali kalıcılaştırılmadı")
        self.assertEqual("BUY_BLOCKED", saved[0]["action"])

    def test_live_signal_strategies_bypass_the_passive_gate(self):
        """CHAT_PREDICTION / GLOBAL_LEAD_LAG pasif kapıdan MUAF olmalı.

        Kanıt: bu stratejilerde kapı atlanır → fonksiyon yazıcı sınırının
        ÖTESİNE geçer. `load_positions` bir sentinel ile patlatılarak "kapıya
        takılmadı" davranışsal olarak ölçülür (DB'ye dokunulmaz).
        """
        import app.analyzer as analyzer_mod
        from app.analyzer import ScalpAnalyzer
        from app.config import config

        analyzer = ScalpAnalyzer(None)

        async def _reached_writer_boundary():
            raise AssertionError("reached load_positions → pasif kapı atlandı (beklenen)")

        for strat in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG"):
            with (
                patch.object(config, "SYMBOL_ACTIVITY_FILTER_ENABLED", True),
                patch.object(config, "PASSIVE_SYMBOLS", {"PASSTRY"}),
                patch.object(analyzer_mod.database, "load_positions", new=_reached_writer_boundary),
            ):
                with self.assertRaises(AssertionError, msg=f"{strat} pasif kapıya takıldı"):
                    asyncio.run(analyzer._open_position_unlocked("PASSTRY", 100.0, strat_name=strat))

    def test_symbol_activity_does_not_overwrite_configured_scan_symbols(self):
        combined = _backend_sources()
        tree = ast.parse(combined)
        refresh = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "refresh_symbol_activity"
        )
        refresh_source = ast.get_source_segment(combined, refresh)
        self.assertIsNotNone(refresh_source)
        self.assertNotIn("config.SYMBOLS = universe", refresh_source)
        self.assertIn("configured paper-trading scan universe", refresh_source)


class StrategyReplayBehavior(unittest.IsolatedAsyncioTestCase):
    def test_llm_market_scan_uses_fast_hot_cache_defaults(self):
        source = _backend_sources()
        config_source = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        self.assertIn('["5m", "15m", "1h"]', source)
        self.assertIn("LLM_MARKET_SCAN_CACHE_SEC", config_source)
        self.assertIn('"scan_mode": "fast_hot_cache"', source)
        self.assertIn('"fresh"', source)

    def test_main_has_one_reconcile_function(self):
        tree = ast.parse(_backend_sources())
        names = [node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.assertEqual(names.count("reconcile_portfolio"), 1)
        self.assertEqual(names.count("reconcile_portfolio_state"), 1)

    def test_radar_has_interval_and_lock(self):
        source = _backend_sources()
        self.assertIn("async with _radar_lock", source)
        self.assertIn("await asyncio.sleep(config.GAINER_RADAR_INTERVAL_SEC)", source)

    def test_concurrent_position_open_is_serialized(self):
        from app.analyzer import ScalpAnalyzer

        analyzer = ScalpAnalyzer(None)
        self.assertIsInstance(analyzer._open_position_lock, asyncio.Lock)

    def test_websocket_runtime_isolated_module(self):
        from app.ws_runtime import ConnectionManager

        manager = ConnectionManager()
        self.assertEqual(manager.active_connections, [])

    def test_get_trades_contract_supports_filter_and_offset(self):
        from app import database

        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE trades(id INTEGER PRIMARY KEY, symbol TEXT, strategy TEXT, side TEXT,
              entry_price REAL, exit_price REAL, quantity REAL, pnl REAL, pnl_pct REAL,
              entry_time REAL, exit_time REAL, commission REAL, reason TEXT, entry_context TEXT,
              max_favorable_pct REAL, max_adverse_pct REAL, hold_seconds REAL, trade_id TEXT);
        """)

        async def run(operation):
            return operation(conn)

        async def flow():
            await database.save_trade({"symbol": "BTCTRY", "strategy": "MOMENTUM", "exit_time": 3, "pnl": 1.0})
            await database.save_trade({"symbol": "ETHTRY", "strategy": "MOMENTUM", "exit_time": 2, "pnl": 2.0})
            rows = await database.get_trades(limit=1, offset=1, strategy="MOMENTUM")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["symbol"], "ETHTRY")

        with patch("app.database._run_db", new=run):
            asyncio.run(flow())


if __name__ == "__main__":
    unittest.main()
