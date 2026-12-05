import time
import asyncio
import json
import logging
import numpy as np
import uuid
from app.config import config
from app.technical_analysis import calculate_snapshot, _adx, _stochastic, _macd, _mfi, _ema, _rsi, _crsi, _cmo, _atr
from app.binance_tr_public import orderbook
from app import database, paper_ledger
from app import agent_learning
from app import calibration as calibration_service
from app.circuit_breaker import breaker as strategy_breaker

# 2026-11-10: modül seviyesi logger. Önceden bazı `except` yolları hiç log
# basmıyordu (sessiz yutma); `except: pass` → `logger.debug(...)` yapıldı ki
# bir sonraki gizli hata (ör. NameError) en az debug seviyesinde görünsün.
logger = logging.getLogger("scalper.analyzer")


class ScalpAnalyzer:
    def __init__(self, market):
        self.market = market
        self.positions = {}
        self._cooldown_until = {}
        self._timeout_block_until = {}
        self._hard_stop_block_until = {}
        self._open_position_lock = asyncio.Lock()
        # Genel state senkronizasyon kilidi — positions, cooldown, timeout, hard_stop
        # gibi paylaşılan mutable yapılara erişimi serileştirir.
        self._state_lock = asyncio.Lock()
        # Guard persist read-modify-write serileştirmesi (reentry_guard_blocks JSON).
        self._guard_persist_lock = asyncio.Lock()
        self.pending_orders = []

    def max_open_positions(self):
        """0 removes the global cap; financial/liquidity guards remain active."""
        configured = int(config.MAX_OPEN_POSITIONS)
        return float("inf") if configured <= 0 else configured

    async def load_state(self):
        self.positions = await database.load_positions()
        self.pending_orders = await database.load_paper_orders()
        await self._load_persistent_guards()

    _GUARD_SETTING_KEY = "reentry_guard_blocks"

    async def _load_persistent_guards(self):
        """Rehydrate timeout/hard-stop re-entry blocks that survive restarts."""
        try:
            raw = await database.get_llm_setting(self._GUARD_SETTING_KEY, "{}")
            stored = json.loads(raw or "{}")
        except (ValueError, TypeError):
            stored = {}
        now = time.time()
        for symbol, blocks in (stored or {}).items():
            for store_name, value in blocks.items():
                store = getattr(self, store_name, None)
                if isinstance(store, dict) and float(value or 0) > now:
                    store[symbol] = float(value)

    async def _persist_reentry_blocks(self, symbol):
        """Persist the active in-memory blocks for one symbol across restarts."""
        # read-modify-write tüm ayar JSON'unu yeniden yazar; iki eşzamanlı
        # kapanış aynı anda çalışırsa bir sembolün bloğu kaybolabilir.
        async with self._guard_persist_lock:
            try:
                raw = await database.get_llm_setting(self._GUARD_SETTING_KEY, "{}")
                stored = json.loads(raw or "{}")
            except (ValueError, TypeError):
                stored = {}
            now = time.time()
            stored.setdefault(symbol, {})
            if self._timeout_block_until.get(symbol, 0) > now:
                stored[symbol]["_timeout_block_until"] = self._timeout_block_until[symbol]
            if self._hard_stop_block_until.get(symbol, 0) > now:
                stored[symbol]["_hard_stop_block_until"] = self._hard_stop_block_until[symbol]
            if not stored[symbol]:
                stored.pop(symbol, None)
            await database.set_llm_setting(self._GUARD_SETTING_KEY, json.dumps(stored))

    async def _idempotent_order_replay(self, duplicate):
        status = str(duplicate.get("status") or "UNKNOWN").upper()
        if status == "PROCESSING":
            symbol = str(duplicate.get("symbol") or "").upper()
            position = self.positions.get(symbol)
            created_at = float(duplicate.get("created_at") or 0)
            if position and float(position.get("entry_time") or 0) >= created_at - 1:
                duplicate.update(
                    status="FILLED",
                    filled_at=position.get("entry_time") or time.time(),
                    updated_at=time.time(),
                    recovered=True,
                    result={"action": "BUY_SIGNAL", "trade_id": position.get("trade_id")},
                )
                await database.save_paper_order(duplicate)
                status = "FILLED"
            elif created_at and time.time() - created_at > 120:
                # 30 sn yerine 120 sn: açık işlem, paylaşılan kilit kuyruğunda
                # beklerken buradan geçebilir; erken FAILED işaretlemek
                # gerçekte var olan pozisyonu "başarısız" gösterir.
                duplicate.update(status="FAILED", updated_at=time.time(), error="interrupted_before_terminal_persist")
                await database.save_paper_order(duplicate)
                status = "FAILED"
        return {
            "ok": status in {"OPEN", "PENDING", "FILLED"},
            "paper_only": True,
            "idempotent_replay": True,
            "status": status,
            "order": duplicate,
        }

    async def place_paper_order(self, order):
        """Execute or queue an exchange-like order entirely in paper trading."""
        client_request_id = str(order.get("client_request_id") or "").strip() or None
        if client_request_id:
            duplicate = next(
                (item for item in self.pending_orders if item.get("client_request_id") == client_request_id), None
            )
            if not duplicate:
                duplicate = await database.get_paper_order_by_client_request_id(client_request_id)
            if duplicate:
                return await self._idempotent_order_replay(duplicate)
        order_type = str(order.get("order_type", "MARKET")).upper()
        if order_type not in {"MARKET", "LIMIT", "STOP_LIMIT", "STOP_MARKET", "OCO"}:
            return {"ok": False, "error": "Desteklenmeyen paper emir türü"}

        def _positive_leg(key):
            try:
                return float(order.get(key) or 0) > 0
            except (TypeError, ValueError):
                return False

        if order_type == "OCO" and not (_positive_leg("stop_price") and _positive_leg("take_profit_price")):
            # A zero stop would fire every LONG OCO instantly on evaluation.
            return {"ok": False, "error": "OCO emri pozitif stop_price ve take_profit_price gerektirir"}
        if order_type == "STOP_LIMIT" and not _positive_leg("limit_price"):
            return {"ok": False, "error": "STOP_LIMIT emri pozitif limit_price gerektirir"}
        symbol = str(order.get("symbol") or "").replace("_", "").upper()
        ticker = self.market.get_ticker(symbol) if self.market else None
        price = float(order.get("price") or (ticker or {}).get("last_price") or 0)
        if not symbol or price <= 0:
            return {"ok": False, "error": "Geçerli sembol ve fiyat gerekli"}
        if order_type == "MARKET":
            async with self._open_position_lock:
                if client_request_id:
                    duplicate = await database.get_paper_order_by_client_request_id(client_request_id)
                    if duplicate:
                        return await self._idempotent_order_replay(duplicate)
                reservation = {
                    **order,
                    "symbol": symbol,
                    "order_type": order_type,
                    "status": "PROCESSING",
                    "created_at": time.time(),
                    "updated_at": time.time(),
                    "reference_price": price,
                    "order_id": uuid.uuid4().hex,
                    "client_request_id": client_request_id,
                }
                await database.save_paper_order(reservation)
            try:
                result = await self.open_position(
                    symbol,
                    price,
                    str(order.get("side", "LONG")).upper(),
                    "LLM_PAPER",
                    order.get("order_value_try"),
                    order.get("stop_loss_pct"),
                    order.get("take_profit_pct"),
                    order.get("max_hold_seconds"),
                )
            except asyncio.CancelledError:
                reservation.update(status="FAILED", updated_at=time.time(), error="execution_cancelled")
                await asyncio.shield(database.save_paper_order(reservation))
                raise
            except Exception as exc:
                reservation.update(status="FAILED", updated_at=time.time(), error=f"{type(exc).__name__}: {exc}")
                await database.save_paper_order(reservation)
                return {
                    "ok": False,
                    "paper_only": True,
                    "status": "FAILED",
                    "order": reservation,
                    "error": reservation["error"],
                }
            succeeded = self._paper_order_succeeded(result, order.get("side", "BUY"))
            reservation.update(
                {"status": "FILLED" if succeeded else "REJECTED", "updated_at": time.time(), "result": result}
            )
            if succeeded:
                reservation["filled_at"] = time.time()
            await database.save_paper_order(reservation)
            return {
                "ok": succeeded,
                "paper_only": True,
                "status": reservation["status"],
                "order": reservation,
                "result": result,
            }
        async with self._open_position_lock:
            if client_request_id:
                duplicate = next(
                    (item for item in self.pending_orders if item.get("client_request_id") == client_request_id), None
                )
                if duplicate:
                    return {
                        "ok": True,
                        "paper_only": True,
                        "idempotent_replay": True,
                        "status": duplicate.get("status"),
                        "order": duplicate,
                    }
            pending = {
                **order,
                "symbol": symbol,
                "status": "OPEN",
                "created_at": time.time(),
                "reference_price": price,
                "order_id": uuid.uuid4().hex,
                "client_request_id": client_request_id,
            }
            self.pending_orders.append(pending)
            await database.save_paper_order(pending)
        return {"ok": True, "paper_only": True, "status": "PENDING", "order": pending}

    def get_paper_order(self, order_id):
        return next((order for order in self.pending_orders if order.get("order_id") == str(order_id)), None)

    def list_paper_orders(self, symbol=None, status=None):
        rows = self.pending_orders
        if symbol:
            rows = [row for row in rows if row.get("symbol") == str(symbol).replace("_", "").upper()]
        if status:
            rows = [row for row in rows if row.get("status") == str(status).upper()]
        return rows

    async def cancel_paper_order(self, order_id):
        order = self.get_paper_order(order_id)
        if not order:
            return {"ok": False, "error": "Paper emir bulunamadı"}
        if order.get("status") != "OPEN":
            return {"ok": False, "error": "Sadece açık emir iptal edilebilir", "order": order}
        order["status"] = "CANCELLED"
        order["cancelled_at"] = time.time()
        await database.save_paper_order(order)
        return {"ok": True, "paper_only": True, "order": order}

    async def modify_paper_order(self, order_id, changes):
        order = self.get_paper_order(order_id)
        if not order:
            return {"ok": False, "error": "Paper emir bulunamadı"}
        if order.get("status") != "OPEN":
            return {"ok": False, "error": "Sadece açık emir güncellenebilir", "order": order}
        allowed = {
            "price",
            "limit_price",
            "stop_price",
            "take_profit_price",
            "order_value_try",
            "stop_loss_pct",
            "take_profit_pct",
            "max_hold_seconds",
        }
        for key, value in (changes or {}).items():
            if key in allowed:
                order[key] = value
        order["updated_at"] = time.time()
        await database.save_paper_order(order)
        return {"ok": True, "paper_only": True, "order": order}

    async def _evaluate_pending_orders(self, symbol, price):
        def _leg(value):
            try:
                return float(value or 0)
            except (TypeError, ValueError):
                return 0.0

        for order in list(self.pending_orders):
            if order.get("symbol") != symbol or order.get("status") != "OPEN":
                continue
            side = str(order.get("side", "BUY")).upper()
            order_type = str(order.get("order_type", "LIMIT")).upper()
            stop = _leg(order.get("stop_price"))
            limit = _leg(order.get("limit_price") or order.get("price"))
            if order_type == "OCO":
                take_profit_price = _leg(order.get("take_profit_price"))
                # A missing/invalid leg must leave the order idle; defaulting
                # stop to 0 used to fire every LONG OCO instantly.
                if stop <= 0 or take_profit_price <= 0:
                    continue
                # NOTE: for LONG this is an OCO *entry* bracket — `stop_price`
                # is the breakout buy-stop (above entry, price >= stop) and
                # `take_profit_price` is the pullback buy-limit (below entry,
                # price <= take_profit_price). The field names are inherited
                # from the exit bracket; the evaluation below is consistent
                # with this entry interpretation (validated: both legs > 0).
                take_profit_hit = (
                    price >= take_profit_price if side in {"SELL", "SHORT"} else price <= take_profit_price
                )
                stop_hit = price <= stop if side in {"SELL", "SHORT"} else price >= stop
                triggered = take_profit_hit or stop_hit
                if not triggered:
                    continue
                execution_price = price
                reason = "paper_oco_stop" if stop_hit else "paper_oco_take_profit"
                result = (
                    await self.close_position(symbol, execution_price, reason)
                    if side in {"SELL", "SHORT"} and symbol in self.positions
                    else await self.open_position(
                        symbol,
                        execution_price,
                        "LONG",
                        "LLM_PAPER",
                        order.get("order_value_try"),
                        order.get("stop_loss_pct"),
                        order.get("take_profit_pct"),
                        order.get("max_hold_seconds"),
                    )
                )
                succeeded = self._paper_order_succeeded(result, side)
                order["status"] = "FILLED" if succeeded else "REJECTED"
                if succeeded:
                    order["filled_at"] = time.time()
                await database.save_paper_order(order)
                if succeeded:
                    for other in self.pending_orders:
                        if other.get("oco_group") == order.get("oco_group") and other is not order:
                            other["status"] = "CANCELLED"
                            other["cancelled_at"] = time.time()
                            await database.save_paper_order(other)
                continue
            triggered = (
                (price <= limit if side in {"BUY", "LONG"} else price >= limit)
                if order_type == "LIMIT"
                else (price <= stop if side in {"SELL", "SHORT"} else price >= stop)
            )
            if order_type == "STOP_LIMIT" and triggered:
                triggered = price <= limit if side in {"SELL", "SHORT"} else price >= limit
            if not triggered:
                continue
            if (order_type == "STOP_LIMIT" and limit <= 0) or (order_type == "LIMIT" and limit <= 0):
                continue
            if order_type == "STOP_LIMIT" and side in {"BUY", "LONG"}:
                # The market must still be at/below the buy limit after the
                # stop triggers; filling at the lower limit from a higher
                # price would grant a better-than-market paper fill.
                execution_price = price
            else:
                execution_price = price if order_type in {"STOP_MARKET", "OCO"} else limit
            if side in {"BUY", "LONG"}:
                result = await self.open_position(
                    symbol,
                    execution_price,
                    "LONG",
                    "LLM_PAPER",
                    order.get("order_value_try"),
                    order.get("stop_loss_pct"),
                    order.get("take_profit_pct"),
                    order.get("max_hold_seconds"),
                )
            else:
                result = (
                    await self.close_position(symbol, execution_price, f"paper_{order_type.lower()}")
                    if symbol in self.positions
                    else None
                )
            succeeded = self._paper_order_succeeded(result, side)
            order["status"] = "FILLED" if succeeded else "REJECTED"
            if succeeded:
                order["filled_at"] = time.time()
            await database.save_paper_order(order)
            if order_type == "OCO":
                for other in self.pending_orders:
                    if other.get("oco_group") == order.get("oco_group") and other is not order:
                        other["status"] = "CANCELLED"

    @staticmethod
    def _paper_order_succeeded(result, side):
        action = str((result or {}).get("action", "")).upper()
        return action.startswith("CLOSE") if str(side).upper() in {"SELL", "SHORT"} else action == "BUY_SIGNAL"

    def _current_bar(self, symbol, timeframe):
        if not self.market:
            return None
        kline = self.market.get_ut_kline(symbol, timeframe)
        times = kline.get("timestamps", [])
        return len(times) - 1 if times else len(kline.get("closes", [])) - 1

    def _reentry_block_reason(self, symbol, timeframe):
        """NOT: Bu metot çağrıldığında çağıranın `_state_lock` içinde olması gerekir."""
        now = time.time()
        for store, reason in (
            (self._timeout_block_until, "timeout_reentry_block"),
            (self._hard_stop_block_until, "hard_stop_reentry_block"),
        ):
            blocked_until = float(store.get(symbol, 0) or 0)
            if blocked_until > now:
                return reason
            store.pop(symbol, None)
        current_bar = self._current_bar(symbol, timeframe)
        cooldown_bar = self._cooldown_until.get(symbol)
        if cooldown_bar is not None and current_bar is not None:
            if current_bar < cooldown_bar:
                return "bar_cooldown"
            self._cooldown_until.pop(symbol, None)
        return None

    def calculate_atr(self, kline, period=14):
        """ATR hesapla — TEK doğruluk kaynağı ``technical_analysis._atr``.

        Birim: FİYAT (TRY/USD gibi kote birim), yüzde DEĞİL. Yüzdeye çevirmek
        isteyen çağıran ``atr / price`` yapar (bkz. technical_analysis
        ``volatility.atr_pct`` yorum sözleşmesi).

        I-03 (2026-09-12): bu metodun gövdesi ``_atr``'ın kopyasıydı. İkisi de
        son ``period`` barın true-range'ının BASİT ortalamasını alır (Wilder
        yumuşatması yok) ve ikisi de aynı barları, aynı ``closes[i-1``]
        referansıyla kullanır. 20 farklı (bar sayısı × period) kombinasyonunda
        birebir (bit-bit) aynı sonucu verdiği doğrulandı; bu yüzden gövde
        silinip kanonik kaynağa devredildi — davranış değişikliği yoktur.
        Varsayılan ``period=14``: tarihsel olarak 11 idi ama hiçbir çağıran
        onu kullanmıyordu; ölü varsayılan 14'e çekilmişti (Madde 21).
        """
        highs = kline.get("highs", [])
        lows = kline.get("lows", [])
        closes = kline.get("closes", [])
        try:
            return _atr(highs, lows, closes, period)
        except (ValueError, TypeError, IndexError):
            # Eksik/uyumsuz serilerde (ör. highs boş) kanonik yardımcı numpy
            # broadcast hatası verir; eski gövde IndexError verirdi. Çağıranlar
            # bu değeri opsiyonel sayar, bu yüzden None'a çevirip susturuyoruz.
            return None

    def calculate_ema(self, prices, period):
        return _ema(prices, period)

    def calculate_rsi(self, prices, period=14):
        return _rsi(prices, period)

    def calculate_crsi(self, prices, rsi_period=3, streak_period=2, rank_period=100):
        """Connors RSI: kısa RSI + streak RSI + ROC percentile rank (0-100)."""
        return _crsi(prices, rsi_period, streak_period, rank_period)

    def calculate_macd(self, prices, fast=12, slow=26, signal=9):
        result = _macd(prices, fast, slow, signal)
        if result is None:
            return None, None, None
        return result["line"], result["signal"], result["histogram"]

    # --- YARDIMCI: Chande Momentum (CMO) Hesaplama ---
    def calculate_cmo(self, prices, period=9):
        return _cmo(prices, period)

    @staticmethod
    def _planned_max_hold_sec(requested_hold_sec=None):
        """CHAT_PREDICTION için planlanan max-hold süresi (SANİYE).

        D-02 (2026-09-12): belgelenen 30dk max-hold hiç uygulanmıyordu çünkü
        çağıran `max_hold_sec` göndermediğinde plan None kalıyor, yönetim
        merdivenindeki `plan_hold > 0` bloğu hiç çalışmıyor ve pozisyon 90dk'lık
        genel `stale_position` yoluna kadar açık kalıyordu.

        Birim sözleşmesi: GİRİŞ/ÇIKIŞ saniyedir; `config.VELOCITY_MAX_HOLD_MIN`
        DAKİKA birimindedir, bu yüzden ×60 yapılır. Çağıran açıkça bir süre
        gönderirse (chat tahmin otomatının 900 sn replay planı gibi) O değer
        birebir korunur; yalnızca çağıran sustuğunda config varsayılanı devreye
        girer. Geçersiz/negatif/sıfır değer de varsayılana düşer.
        """
        try:
            requested = float(requested_hold_sec)
        except (TypeError, ValueError):
            requested = 0.0
        if requested > 0:
            return int(requested)
        fallback_min = float(getattr(config, "VELOCITY_MAX_HOLD_MIN", 30) or 0)
        fallback_sec = int(fallback_min * 60)
        return fallback_sec if fallback_sec > 0 else None

    # --- EK STRATEJİLER ---
    # --- POZİSYON TAKİBİ (açık pozisyon varsa stratejiye göre) ---
    def _strategy_tf(self, strat_name):
        """Stratejinin takip ettiği timeframe.

        Klasik stratejiler kaldırıldı; yalnızca hâlâ açık olabilecek
        pozisyon etiketleri (LLM_PAPER, CHAT_PREDICTION) ve geçmiş
        legacy etiketler için varsayılan '5m' dönüyor.
        """
        return {
            "LLM_PAPER": "5m",
            "CHAT_PREDICTION": "1m",
            "GLOBAL_LEAD_LAG": "1m",
            "M5_SQUEEZE": "5m",
        }.get(strat_name, "5m")

    def _entry_volume_ratio(self, symbol: str, details: dict | None = None) -> float | None:
        """Giriş anındaki hacim oranı — canlı yolla BİREBİR aynı tanım.

        D-11 (2026-09-26): `multiplier_for` çağrısındaki canlı hesap
        (`analyzer._open_position_unlocked` → `calib_volume_ratio`) şu tanımı
        kullanır: 5m cache'ten ``vols[-1] / mean(vols[-21:-1])``. Kalibrasyon
        kovaları da AYNI sayıyla eşleşmeli, yoksa kova anahtarı hiç tutmaz
        ve çarpan sessizce 1.0'da kalır.

        Öncelik sırası: (1) 5m cache'ten canlı hesap (canlı yolun birebir
        kendisi), (2) `liquidity_status` çıktısındaki `volume_ratio`
        (market_data.get_avg_volume ile aynı pencere), (3) None.
        """
        if self.market:
            try:
                k5 = self.market.get_ut_kline(symbol, "5m") or {}
                vols = k5.get("volumes") or []
                if len(vols) >= 21:
                    base = float(np.mean(vols[-21:-1]))
                    if base > 0:
                        return round(float(vols[-1]) / base, 4)
            except Exception:
                logger.debug("analyzer: hacim oranı hesaplanamadı", exc_info=True)
            try:
                candidate = (details or {}).get("volume_ratio")
                if candidate is not None:
                    return round(float(candidate), 4)
            except (TypeError, ValueError):
                logger.debug("analyzer: volume_ratio adayı geçersiz", exc_info=True)
        return None

    @staticmethod
    def _position_runtime(pos: dict) -> dict:
        """Kalıcı çalışma-zamanı alanlarının okunduğu alt sözlük.

        `positions` tablosunda `system_stop_price` / `velocity_protection_armed`
        gibi kolonlar YOKTUR; ancak `entry_context` bir JSONB kolonudur ve
        `database._position_entry_context` içindeki `_runtime` alt sözlüğünü
        olduğu gibi geri yazar. Restore sırasında `database.load_positions`
        `entry_context`'i DEĞİŞTİRMEZ (düz `context` döner), yani `_runtime`
        içeriği analyzer tarafında okunabilir durumdadır.
        """
        ctx = pos.get("entry_context") or {}
        runtime = ctx.get("_runtime")
        return runtime if isinstance(runtime, dict) else {}

    @classmethod
    def _lock_armed(cls, pos: dict) -> bool:
        """Kâr kilidi (breakeven) devrede mi? Bellek + kalıcı kaynak."""
        if pos.get("velocity_protection_armed"):
            return True
        return bool(cls._position_runtime(pos).get("velocity_protection_armed"))

    @classmethod
    def _lock_stop(cls, pos: dict) -> float | None:
        """Kâr kilidi stop'u (varsa). Bellek önce, sonra kalıcı `_runtime`."""
        for value in (pos.get("system_stop_price"), cls._position_runtime(pos).get("system_stop_price")):
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number > 0:
                return number
        return None

    async def _persist_velocity_lock(self, pos: dict, symbol: str | None = None) -> None:
        """Kâr kilidi bayrağını + stop'unu KALICI yaz.

        D-01/2026-09-26 (KRİTİK): `velocity_protection_armed` ve kilit stop'u
        yalnızca bellekte tutuluyordu. `database.load_positions` bunları geri
        yüklemiyor (kolon yok) ve `positions` tablosunda karşılıkları yok →
        restart sonrası `armed=False` dönüyor, no_initial_stop sözleşmesi tekrar
        etkinleşiyor ve kalıcı olması gereken kâr zemini kayboluyordu.

        Çözüm: `entry_context` JSONB'nin `_runtime` alt sözlüğü. Bu sözlük
        zaten `database._position_entry_context` tarafından her `save_position`
        çağrısında korunur; yeni tablo kolonu istemiyoruz.
        """
        target_symbol = str(symbol or pos.get("symbol") or "").strip().upper()
        if not target_symbol:
            return
        pos["symbol"] = target_symbol
        context = dict(pos.get("entry_context") or {})
        runtime = dict(context.get("_runtime") or {})
        armed = bool(pos.get("velocity_protection_armed") or runtime.get("velocity_protection_armed"))
        stop = pos.get("system_stop_price")
        if stop is not None:
            try:
                stop_value = float(stop)
            except (TypeError, ValueError):
                stop_value = 0.0
            if stop_value > 0:
                runtime["system_stop_price"] = stop_value
        if armed:
            runtime["velocity_protection_armed"] = True
        elif runtime.get("velocity_protection_armed"):
            # Kilit bir kez kurulduysa geri alınmaz (ratchet); bayrak temizlenmez.
            armed = True
        else:
            return
        context["_runtime"] = runtime
        pos["entry_context"] = context
        try:
            await database.save_position(target_symbol, pos)
        except Exception as exc:
            # Yazma başarısız olursa kâr kilidi yine de bu turda BELLEKTE
            # geçerlidir; yalnızca restart kalıcılığı kaybolur. Sessizce
            # yutmak yerine iz bırakılır.
            print(f"[D-01] velocity kâr kilidi kalıcı yazılamadı ({target_symbol}): {exc}", flush=True)

    @staticmethod
    def _trigger_fill_price(price, trigger, kind):
        """D-08 (2026-09-12): TP/SL dolum fiyatını TETİK fiyatına çek.

        Denetim D-08: TP çıkışı tetik fiyatından değil `current_price`'dan
        (= TP'nin üstü) dolduruluyordu → paper PnL gerçekleşeceğin ÜZERİNDE.
        Gap-through sözleşmesi (istenen):
          - ``kind == "take_profit"`` (LONG satış, fiyat >= trigger):
            fill = ``min(price, trigger)`` → tetikten iyi fiyat iddia edilmez.
          - stop (fiyat <= trigger): fill = ``min(price, trigger)`` (gap'te gerçek fiyat).
        Trigger yoksa/geçersizse fiyat aynen döner. Kayma (slippage) BURADA
        uygulanmaz; ``_close_position_unlocked`` satış bacağına uygular.
        """
        try:
            trigger_val = float(trigger)
        except (TypeError, ValueError):
            return price
        if trigger_val <= 0:
            return price
        if kind == "take_profit":
            return min(float(price), trigger_val)
        # Stop (satış stopu): gap ile tetiğin altına düşüldüyse gerçek fiyattan dolar
        # (tetikten dolum iyimser olurdu; auto_paper ile tutarlı).
        return min(float(price), trigger_val)

    def _refresh_peak_prices(self, pos: dict, price: float, kline) -> None:
        """İntrabar modda mum high/low'su da tepe/dip sayılır; trailing gerçek tepeye göre hesaplanır."""
        cur_hi = cur_lo = price
        if config.VELOCITY_TRAIL_INTRABAR and kline:
            try:
                k_highs = kline.get("highs") or []
                k_lows = kline.get("lows") or []
                # Giriş mumunun high/low'u girişten ÖNCEKİ fiyatları içerir; mum açılış
                # zamanı (ms) giriş zamanından (sn) önceyse intrabar değeri yok say.
                k_ts = kline.get("timestamps") or []
                entry_t = float(pos.get("entry_time") or 0)
                if entry_t > 0:
                    if not k_ts or float(k_ts[-1]) / 1000.0 < entry_t:
                        k_highs, k_lows = [], []
                if k_highs:
                    cur_hi = max(float(k_highs[-1]), price)
                if k_lows:
                    cur_lo = min(float(k_lows[-1]), price)
            except (TypeError, ValueError, IndexError):
                logger.debug("analyzer: max/min fiyat güncellemesi atlandı", exc_info=True)
        pos["max_price"] = max(pos.get("max_price", pos["entry_price"]), cur_hi)
        pos["min_price"] = min(pos.get("min_price", pos["entry_price"]), cur_lo)

    async def _check_llm_paper_exit(self, symbol: str, price: float, pos: dict):
        """LLM_PAPER çıkışları: LLM planı stop/TP/max-hold. Diğer strateji kuralları uygulanmaz."""
        if pos.get("llm_stop_price") and price <= pos["llm_stop_price"]:
            return await self.close_position(
                symbol, self._trigger_fill_price(price, pos["llm_stop_price"], "stop"), "llm_stop_loss"
            )
        if pos.get("llm_take_profit_price") and price >= pos["llm_take_profit_price"]:
            return await self.close_position(
                symbol, self._trigger_fill_price(price, pos["llm_take_profit_price"], "take_profit"), "llm_take_profit"
            )
        if pos.get("llm_max_hold_sec"):
            entry_time = float(pos.get("entry_time") or 0)
            if entry_time and time.time() - entry_time >= float(pos["llm_max_hold_sec"]):
                return await self.close_position(symbol, price, "llm_max_hold")
        return None

    async def _check_system_stop_exit(self, symbol: str, price: float, pos: dict):
        """Sert stop + kâr kilidi zeminine göre çıkış — TÜM LLM_PAPER dışı pozisyonlara uygulanır."""
        entry = float(pos.get("entry_price") or price)
        system_stop = self._compute_system_stop(pos, entry)
        if system_stop is not None and system_stop > float("-inf") and price <= system_stop:
            return await self.close_position(
                symbol, self._trigger_fill_price(price, system_stop, "stop"), "system_stop_loss"
            )
        return None

    async def _check_velocity_arming(self, symbol: str, price: float, pos: dict):
        """Chat/lead-lag: acil güvenlik stopu (kilitsiz) + kâr kilidi arming.

        Sert stop tetiği (`_check_system_stop_exit`) BURADAN sonra çalışır; orijinal
        sıra korunur: emergency -> arming -> system_stop -> plan TP/hold.
        """
        entry = float(pos.get("entry_price") or price)
        lock_armed = self._lock_armed(pos)
        no_initial_stop = not lock_armed and bool(
            ((pos.get("entry_context") or {}).get("signal_context") or {}).get("no_initial_stop")
        )

        # Acil güvenlik stopu (kilit tetiklenmeden önce): kilit hiç devreye girmezse sınırsız zararı önler.
        if no_initial_stop:
            emg_stop = entry * (1 - config.VELOCITY_EMERGENCY_STOP_PCT / 100.0)
            if price <= emg_stop:
                return await self.close_position(
                    symbol, self._trigger_fill_price(price, emg_stop, "stop"), "velocity_emergency_stop"
                )

        # Kâr kilidi (arming): +%0.5 görülünce stop round-trip maliyetin üstüne çekilir.
        if not lock_armed:
            lock_trigger = entry * (1 + config.VELOCITY_TRAIL_TRIGGER_PCT / 100.0)
            if float(pos.get("max_price") or entry) >= lock_trigger:
                pos["velocity_protection_armed"] = True
                qty_value = float(pos.get("quantity", 0) or 0) * entry
                # BİRİM: config.min_net_exit_pct bir FRAKSİYON döndürür (0.004 == %0.40).
                lock_fraction = max(config.VELOCITY_PROFIT_LOCK_PCT / 100.0, config.min_net_exit_pct(qty_value))
                lock_stop = entry * (1 + lock_fraction)
                raw_stop = float(
                    pos.get("system_stop_price")
                    or pos.get("stop_price")
                    or entry * (1 - (config.VELOCITY_AUTO_SL_PCT / 100.0))
                )
                base_stop = raw_stop if raw_stop > float("-inf") else lock_stop
                pos["system_stop_price"] = max(base_stop, lock_stop)
                await self._persist_velocity_lock(pos, symbol=symbol)
        return None

    async def _check_plan_tp_hold(self, symbol: str, price: float, pos: dict):
        """Chat/lead-lag sabit plan TP ve plan max-hold çıkışları."""
        strategy = pos.get("strategy")
        plan_tp = float(pos.get("system_take_profit_price") or pos.get("take_profit") or 0)
        if plan_tp and price >= plan_tp:
            reason_tp = "lead_lag_take_profit" if strategy == "GLOBAL_LEAD_LAG" else "chat_plan_take_profit"
            return await self.close_position(symbol, self._trigger_fill_price(price, plan_tp, "take_profit"), reason_tp)
        ectx_hold = (pos.get("entry_context") or {}).get("max_hold_sec")
        plan_hold = float(pos.get("velocity_max_hold_sec") or ectx_hold or 0)
        if plan_hold > 0:
            elapsed_hold = max(0.0, time.time() - float(pos.get("entry_time") or time.time()))
            if elapsed_hold >= plan_hold:
                reason_hold = "lead_lag_max_hold" if strategy == "GLOBAL_LEAD_LAG" else "chat_plan_max_hold"
                return await self.close_position(symbol, price, reason_hold)
        return None

    def _compute_system_stop(self, pos: dict, entry: float) -> float | None:
        """Sert stop + kâr kilidi zeminini birleştirir; kilit devredeyse en yüksek stop geçerlidir."""
        strategy = pos.get("strategy")
        if strategy in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG"):
            fallback_stop_pct = config.VELOCITY_AUTO_SL_PCT / 100.0
        else:
            fallback_stop_pct = config.HARD_STOP_LOSS_PCT
        lock_armed = self._lock_armed(pos)
        lock_stop_persisted = self._lock_stop(pos)
        # Restore edilen pozisyonda bellek alanları yoktur; `_runtime`'dan ilk tick'te geri yazılır.
        if lock_armed:
            pos.setdefault("velocity_protection_armed", True)
            if pos.get("system_stop_price") is None and lock_stop_persisted is not None:
                pos["system_stop_price"] = lock_stop_persisted
                if pos.get("stop_price") is None:
                    pos["stop_price"] = lock_stop_persisted
        raw_stop = float(pos.get("system_stop_price") or pos.get("stop_price") or entry * (1 - fallback_stop_pct))
        if lock_armed and lock_stop_persisted is not None:
            raw_stop = max(raw_stop, lock_stop_persisted)
        no_initial_stop = (
            strategy in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG")
            and not lock_armed
            and bool(((pos.get("entry_context") or {}).get("signal_context") or {}).get("no_initial_stop"))
        )
        if no_initial_stop:
            return float("-inf")
        return raw_stop

    async def _check_classic_exit(self, symbol: str, price: float, pos: dict, kline):
        """Klasik strateji çıkışları: early-failure / stale / ATR trailing / stale-below-cost / system TP işareti."""
        elapsed = max(0.0, time.time() - pos.get("entry_time", time.time()))
        entry = pos.get("entry_price", price)
        max_progress = max(0.0, (pos.get("max_price", entry) - entry) / entry) if entry else 0.0
        if elapsed >= config.EARLY_FAILURE_SEC and max_progress < config.EARLY_FAILURE_MIN_PROGRESS_PCT:
            return await self.close_position(symbol, price, "early_failure_no_progress")
        if elapsed >= config.STALE_POSITION_SEC and max_progress < config.STALE_POSITION_MIN_PROGRESS_PCT:
            return await self.close_position(symbol, price, "stale_position_no_progress")
        # Sabit yüzdeli trailing yerine ATR trailing; stop yalnız yukarı taşınır.
        atr = self.calculate_atr(kline, config.SYSTEM_ATR_PERIOD) if kline else None
        if atr and max_progress >= (atr * config.SYSTEM_ATR_TRAILING_ACTIVATION_ATR / entry):
            candidate = pos.get("max_price", entry) - atr * config.SYSTEM_ATR_TRAILING_MULTIPLIER
            previous = float(pos.get("system_trailing_stop_price") or 0)
            pos["system_trailing_stop_price"] = max(previous, candidate)
            net_floor = entry * (1 + config.min_net_exit_pct(pos.get("quantity", 0) * entry))
            if price <= pos["system_trailing_stop_price"] and price >= net_floor:
                return await self.close_position(
                    symbol,
                    self._trigger_fill_price(price, pos["system_trailing_stop_price"], "stop"),
                    "atr_trailing_stop",
                )
        if (
            config.STALE_POSITION_EXIT_BELOW_COST
            and elapsed >= config.STALE_POSITION_SEC
            and price < entry * (1 + config.min_net_exit_pct(pos.get("quantity", 0) * entry))
        ):
            return await self.close_position(symbol, price, "stale_position_below_cost")
        # Sistem TP'si sabit erken kapanış değildir: RR hedefi görüldüğünde işaretlenir,
        # pozisyon ATR trailing stop ile trendi takip etmeye devam eder.
        system_target = pos.get("system_take_profit_price") or pos.get("take_profit")
        if system_target and price >= float(system_target):
            pos["system_target_reached"] = True
        return None

    async def _manage_open_position(self, symbol, price, strat_name):
        """Açık pozisyon yönetimi — aşamalı orkestratör.

        Sıra (orijinal korunur): tazelik -> peak güncelle -> LLM_PAPER çıkışları ->
        (LLM ise dur) -> emergency/arming (chat/lead-lag) -> system stop ->
        plan TP/hold (chat/lead-lag) -> klasik trailing.
        """
        tf = self._strategy_tf(strat_name)
        kline = self.market.get_ut_kline(symbol, tf)
        ticker = self.market.get_ticker(symbol) if self.market else None
        ticker_age = time.time() - float((ticker or {}).get("timestamp", 0) or 0) / 1000 if ticker else float("inf")
        if ticker_age > config.MAX_TICKER_AGE_SEC:
            # Bayat/eksik public fiyatı sahte düz harekete ya da sahte zarara çevirme.
            return {
                "action": "POSITION_DATA_UNAVAILABLE",
                "symbol": symbol,
                "price": price,
                "reason": "public_price_stale",
                "age_seconds": round(ticker_age, 2),
                "strategy": strat_name,
                "paper_only": True,
            }

        pos = self.positions.get(symbol)
        if not pos:
            return None

        self._refresh_peak_prices(pos, price, kline)

        # LLM_PAPER çıkışları LLM planına aittir; eski sabit kurallar uygulanmaz.
        if pos.get("strategy") == "LLM_PAPER":
            return await self._check_llm_paper_exit(symbol, price, pos)

        # M5_SQUEEZE çıkışları m5_squeeze_paper (E2_STRUCTURAL_TRAIL) tarafından yönetilir;
        # klasik / otonom scalper çıkış kuralları uygulanmaz (manuel kapatma hariç).
        if pos.get("strategy") == "M5_SQUEEZE":
            return None

        is_autonomous = pos.get("strategy") in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG")

        # Otonom: acil stop + kâr kilidi arming (system stop'tan ÖNCE — orijinal sıra).
        if is_autonomous:
            result = await self._check_velocity_arming(symbol, price, pos)
            if result is not None:
                return result

        # Sert stop / kâr kilidi zeminine göre çıkış — tüm LLM dışı pozisyonlara uygulanır.
        result = await self._check_system_stop_exit(symbol, price, pos)
        if result is not None:
            return result

        # Otonom: sabit plan TP ve plan max-hold (system stop'tan SONRA — orijinal sıra).
        if is_autonomous:
            result = await self._check_plan_tp_hold(symbol, price, pos)
            if result is not None:
                return result

        # Klasik stratejiler: early-failure / stale / ATR trailing.
        return await self._check_classic_exit(symbol, price, pos, kline)

    def llm_position_context(self, symbol, price=None):
        symbol = str(symbol).replace("_", "").upper()
        pos = self.positions.get(symbol)
        if not pos or pos.get("strategy") != "LLM_PAPER":
            return None
        ticker = self.market.get_ticker(symbol) if self.market else None
        current = float(price or (ticker or {}).get("last_price") or pos.get("entry_price") or 0)
        entry = float(pos.get("entry_price") or 0)
        return {
            "symbol": symbol,
            "strategy": "LLM_PAPER",
            "side": pos.get("side", "LONG"),
            "entry_price": entry,
            "current_price": current,
            "unrealized_gross_pct": ((current - entry) / entry) if entry else None,
            "quantity": pos.get("quantity"),
            "entry_time": pos.get("entry_time"),
            "plan_revision": (pos.get("entry_context") or {}).get("plan_revision", 0),
            "stop_loss_pct": (pos.get("entry_context") or {}).get("stop_loss_pct"),
            "take_profit_pct": (pos.get("entry_context") or {}).get("profit_target_pct"),
            "max_hold_seconds": pos.get("llm_max_hold_sec"),
            "llm_stop_price": pos.get("llm_stop_price"),
            "llm_take_profit_price": pos.get("llm_take_profit_price"),
            "max_price": pos.get("max_price", entry),
            "min_price": pos.get("min_price", entry),
            "entry_context": pos.get("entry_context", {}),
            "paper_only": True,
        }

    async def update_llm_position_plan(self, symbol, changes, reason="llm_plan_update", evidence=None):
        symbol = str(symbol).replace("_", "").upper()
        async with self._open_position_lock:
            pos = self.positions.get(symbol)
            if not pos or pos.get("strategy") != "LLM_PAPER":
                return {"ok": False, "error": "LLM paper pozisyonu bulunamadı", "paper_only": True}
            changes = changes or {}
            context = dict(pos.get("entry_context") or {})
            revision = int(context.get("plan_revision") or 0) + 1
            try:
                if "stop_loss_pct" in changes:
                    stop = float(changes["stop_loss_pct"])
                    if not 0.0001 <= stop <= 0.25:
                        raise ValueError("stop_loss_pct 0.0001-0.25 arasında olmalı")
                    context["stop_loss_pct"] = stop
                    pos["llm_stop_price"] = float(pos["entry_price"]) * (1 - stop)
                if "take_profit_pct" in changes:
                    target = float(changes["take_profit_pct"])
                    if not 0.0001 <= target <= 0.25:
                        raise ValueError("take_profit_pct 0.0001-0.25 arasında olmalı")
                    context["profit_target_pct"] = target
                    pos["llm_take_profit_price"] = float(pos["entry_price"]) * (1 + target)
                if "max_hold_seconds" in changes:
                    hold = int(changes["max_hold_seconds"])
                    if hold < 60 or hold > 7 * 24 * 3600:
                        raise ValueError("max_hold_seconds 60-604800 arasında olmalı")
                    context["max_hold_sec"] = hold
                    pos["llm_max_hold_sec"] = hold
                context["plan_revision"] = revision
                context["last_plan_reason"] = str(reason)
                context["last_plan_evidence"] = evidence or {}
                context["plan_updated_at"] = time.time()
                pos["entry_context"] = context
                await database.save_position(symbol, pos)
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "LLM_PLAN_UPDATED",
                        "price": pos.get("entry_price"),
                        "reason": reason,
                        "strategy": "LLM_PAPER",
                        "timestamp": time.time(),
                    }
                )
                return {
                    "ok": True,
                    "paper_only": True,
                    "symbol": symbol,
                    "plan_revision": revision,
                    "position": self.llm_position_context(symbol),
                }
            except (TypeError, ValueError) as exc:
                return {"ok": False, "paper_only": True, "symbol": symbol, "error": str(exc)}

    async def evaluate(self, symbol, ticker, allow_entry=True):
        """Açık pozisyon yönetimi.

        Klasik strateji motoru (EMA_VWAP, BB_SQUEEZE, ORDERFLOW, MOMENTUM,
        KELTNER, CHOP, DONCHIAN, BB_MFI, UT) 2026-09-04'te kaldırıldı —
        sistem yalnızca velocity/monitoring (CHAT_PREDICTION) ve LLM paper
        yollarını kullanıyor. Bu metot artık YENİ GİRİŞ TARAMASI yapmaz;
        yalnızca açık pozisyonları (stop/TP/trailing/timeout) yönetir.
        """
        signals = []
        price = ticker["last_price"]
        await self._evaluate_pending_orders(symbol, price)

        if symbol in self.positions:
            strat = self.positions[symbol].get("strategy")
            sig = await self._manage_open_position(symbol, price, strat or "CHAT_PREDICTION")
            if sig:
                signals.append(sig)
        return signals

    async def close_position(self, symbol, price, reason):
        # Strategy loop and manual close can arrive concurrently. Keep the
        # wallet/trade/position transition under the same lock used by opens
        # so one position can produce at most one close transaction.
        async with self._open_position_lock:
            return await self._close_position_unlocked(symbol, price, reason)

    async def _close_position_unlocked(self, symbol, price, reason):
        pos = self.positions.get(symbol)
        if not pos:
            return None
        if pos.get("strategy") == "LLM_PAPER" and (
            str(reason).startswith("time_decay_")
            or str(reason).startswith("early_failure")
            or str(reason).startswith("stale_position")
            or str(reason).startswith("max_hold_")
        ):
            await database.save_signal(
                {
                    "symbol": symbol,
                    "action": "CLOSE_BLOCKED",
                    "price": price,
                    "reason": f"llm_legacy_exit_blocked:{reason}",
                    "strategy": "LLM_PAPER",
                    "timestamp": time.time(),
                }
            )
            return None
        # D-08 (2026-09-12): fiilî SATIŞ dolumuna kayma (slippage) uygula.
        # Bu, TP/SL tetik dolumunun (min/max ile tetik fiyatına çekilmiş)
        # ÜZERİNE uygulanır; iki ayrı kavramdır. Tek kaynak:
        # config.ESTIMATED_SLIPPAGE_PCT (config.min_net_exit_pct da aynı sabiti
        # kullanır); yeni formül uydurulmaz.
        # 2026-10-17: kâr al (bekleyen LIMIT) → kaymasız dolum + maker ücreti; diğer çıkışlar taker.
        fill_price = paper_ledger.sell_fill(price, paper_ledger.exit_slippage_pct(reason))
        sell_value = pos["quantity"] * fill_price
        # 2026-10-16 (maliyet/çıkış): efektif oran (BNB indirimi/override) — tek kaynak paper_ledger.
        commission = sell_value * paper_ledger.exit_commission_pct(reason)
        try_balance = await database.get_wallet_balance("TRY")
        trade = await self._record_trade(symbol, pos, fill_price, reason, commission)
        sig = {
            "symbol": symbol,
            "action": "CLOSE_LONG",
            "reason": reason,
            "price": fill_price,
            "strategy": pos.get("strategy", "CHAT_PREDICTION"),
            "trade_id": pos.get("trade_id"),
            "timestamp": time.time(),
        }
        await database.commit_close_position(
            symbol, symbol.replace("TRY", ""), try_balance + sell_value - commission, trade, sig
        )
        try:
            await agent_learning.record_paper_trade_outcome(
                {**trade, "entry_action": trade.get("entry_action") or "BUY_SIGNAL"}
            )
        except Exception as learning_error:
            print(f"[Learning] paper outcome kaydedilemedi: {learning_error}")
        closed_strategy = pos.get("strategy")
        del self.positions[symbol]
        if closed_strategy == "LLM_PAPER":
            # Closing is not an implicit permission to re-enter the same setup.
            # Require a fresh post-exit setup before the LLM can buy this symbol.
            technical = (pos.get("entry_context") or {}).get("technical") or {}
            volatility = technical.get("volatility") or {}
            try:
                atr_pct = max(0.0, float(volatility.get("atr_pct") or 0))
            except (TypeError, ValueError):
                atr_pct = 0.0
            rearm_pct = max(config.LLM_REENTRY_MIN_MOVE_PCT, min(0.02, atr_pct * 0.75 or 0))
            guard_reason = "llm_exit_reentry_lock:" + str(reason)
            cooldown_seconds = (
                config.LLM_PROFIT_REENTRY_COOLDOWN_SEC
                if float(trade.get("pnl") or 0.0) > 0
                else config.LLM_REENTRY_COOLDOWN_SEC
            )
            await database.upsert_llm_symbol_guard(
                symbol,
                "cooldown",
                "active",
                time.time() + cooldown_seconds,
                guard_reason,
                {
                    "exit_reason": reason,
                    "exit_price": price,
                    "requires_fresh_setup": True,
                    "atr_pct_at_exit": atr_pct,
                    "rearm_required_pct": rearm_pct,
                    "realized_pnl": float(trade.get("pnl") or 0.0),
                    "cooldown_seconds": cooldown_seconds,
                    "cooldown_kind": "profit" if float(trade.get("pnl") or 0.0) > 0 else "loss",
                },
            )
            await database.save_signal(
                {
                    "symbol": symbol,
                    "action": "LLM_REENTRY_BLOCKED",
                    "price": price,
                    "reason": guard_reason,
                    "strategy": "LLM_PAPER",
                    "timestamp": time.time(),
                }
            )
        if closed_strategy != "M5_SQUEEZE":
            tf = self._strategy_tf(pos.get("strategy", "CHAT_PREDICTION"))
            current_bar = self._current_bar(symbol, tf)
            if current_bar is not None:
                cooldown_bars = (
                    config.VELOCITY_REENTRY_COOLDOWN_BARS
                    if closed_strategy in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG")
                    else config.COOLDOWN_BARS
                )
                self._cooldown_until[symbol] = current_bar + cooldown_bars
            if reason.startswith("max_hold_") or reason in {
                "early_failure_no_progress",
                "stale_position_no_progress",
                "pump_fast_fail_no_progress",
            }:
                self._timeout_block_until[symbol] = time.time() + config.TIMEOUT_REENTRY_BLOCK_SEC
            elif reason in {"hard_stop_loss", "system_stop_loss", "llm_stop_loss", "pump_break_even_stop"}:
                hard_stop_block_sec = (
                    config.VELOCITY_HARD_STOP_REENTRY_BLOCK_SEC
                    if closed_strategy in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG")
                    else config.HARD_STOP_REENTRY_BLOCK_SEC
                )
                self._hard_stop_block_until[symbol] = time.time() + hard_stop_block_sec
            # A restart must not erase a documented 24h/2h re-entry block.
            await self._persist_reentry_blocks(symbol)
            # Strategy-level circuit breaker: judge the rolling expectancy after
            # every closed trade; a breached floor pauses new entries.
            try:
                await strategy_breaker.evaluate_after_close(closed_strategy)
            except Exception as exc:
                print(f"[CircuitBreaker] değerlendirme hatası: {exc}", flush=True)
        return sig

    async def _record_trade(self, symbol, pos, exit_price, reason, commission=0.0):
        """Kapanan pozisyonu işlem geçmişine kaydet (komisyon dahil)."""
        entry = pos["entry_price"]
        entry_context = dict(pos.get("entry_context") or {})
        # 2026-10-16 (maliyet/çıkış): giriş bacağı da efektif oranla (açılıştaki debit ile aynı kaynak).
        buy_commission = (pos["quantity"] * entry) * paper_ledger.commission_pct()
        total_commission = buy_commission + commission
        pnl = (exit_price - entry) * pos["quantity"] - total_commission
        pnl_pct = (pnl / (entry * pos["quantity"])) * 100 if entry else 0.0
        hold_seconds = max(0.0, time.time() - pos.get("entry_time", time.time()))
        max_favorable_pct = ((pos.get("max_price", entry) - entry) / entry) if entry else 0.0
        max_adverse_pct = ((pos.get("min_price", entry) - entry) / entry) if entry else 0.0
        return {
            "symbol": symbol,
            "strategy": pos.get("strategy", "CHAT_PREDICTION"),
            "trade_id": pos.get("trade_id"),
            "side": pos.get("side", "LONG"),
            "entry_price": entry,
            "exit_price": exit_price,
            "quantity": pos.get("quantity", 0.0),
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "entry_time": pos.get("entry_time"),
            "exit_time": time.time(),
            "commission": total_commission,
            "reason": reason,
            "entry_context": entry_context,
            "strategy_revision": entry_context.get("strategy_revision", config.STRATEGY_REVISION),
            "max_favorable_pct": max_favorable_pct,
            "max_adverse_pct": max_adverse_pct,
            "hold_seconds": hold_seconds,
        }

    async def open_position(
        self,
        symbol,
        entry_price,
        side="LONG",
        strat_name="CHAT_PREDICTION",
        order_value=None,
        stop_loss_pct=None,
        take_profit_pct=None,
        max_hold_sec=None,
        entry_context_extra=None,
    ):
        # Circuit breaker: a paused strategy must not receive new entries
        # (C3 — is_paused was defined but never consulted by the entry gate;
        # D-05 — senkron is_paused DB'yi yüklemediği için restart sonrası
        # duraklatılmış strateji serbestçe işlem açıyordu; artık async varyant
        # kullanılır, _ensure_loaded() tamamlanana kadar bekler).
        if await strategy_breaker.is_paused_async(strat_name):
            return {
                "action": "BUY_BLOCKED",
                "reason": f"strategy_paused:{strat_name}",
                "symbol": symbol,
                "strategy": strat_name,
            }
        # Strategy loop ve Gainer Radar aynı anda aynı sembolü tetikleyebilir.
        # Cüzdan düşümü ile pozisyon kaydı tek atomik akışta yapılmalı.
        # REST orderbook yenilemesi lock DIŞINDA yapılır: global open/close
        # kilidi ağ I/O boyunca tutulursa tüm kapanışlar (stop-loss dahil)
        # saniyelerce kuyruğa girer. Snapshot market.orderflow'a yazılır;
        # lock içinde yalnızca yerel okuma yapılır.
        await self._refresh_liquidity_snapshot(symbol)
        async with self._open_position_lock:
            return await self._open_position_unlocked(
                symbol,
                entry_price,
                side,
                strat_name,
                order_value,
                stop_loss_pct,
                take_profit_pct,
                max_hold_sec,
                entry_context_extra,
            )

    @staticmethod
    def _liquidity_reason(details, prefix="entry_ineligible"):
        failed = [key for key, ok in (details or {}).get("checks", {}).items() if not ok]
        return prefix + ":" + ",".join(failed or ["unknown"])

    async def _refresh_liquidity_snapshot(self, symbol):
        """Refresh the top-of-book, 24h ticker and recent klines when missing or stale."""
        if not self.market:
            return {}
        symbol = str(symbol).replace("_", "").upper()

        # 1. 24h Ticker hacim kontrolü (Top-Gainer / Radar / Auto-Paper adayları için REST hydration)
        ticker_24h_map = getattr(self.market, "ticker_24h", None)
        if isinstance(ticker_24h_map, dict):
            cached_24h = float(ticker_24h_map.get(symbol, 0) or 0)
            if cached_24h <= 0:
                try:
                    from app.binance_tr_public import ticker_24h as _fetch_ticker_24h

                    rows = await _fetch_ticker_24h([symbol])
                    row = next((r for r in (rows or []) if str(r.get("symbol", "")).upper() == symbol), None)
                    if row:
                        ticker_24h_map[symbol] = float(row.get("quoteVolume", 0) or 0)
                        last_price = float(row.get("lastPrice", 0) or 0)
                        tickers_map = getattr(self.market, "tickers", None)
                        if last_price > 0 and isinstance(tickers_map, dict) and symbol not in tickers_map:
                            tickers_map[symbol] = {
                                "symbol": symbol,
                                "last_price": last_price,
                                "timestamp": int(time.time() * 1000),
                                "source": "binance_tr_rest_hydrate",
                            }
                except Exception as exc:
                    pass

        # 2. 5m Klines geçmişi (volume_ratio hesaplaması için hafızada en az 21 bar 5m gereklidir)
        klines_dict = getattr(self.market, "klines", None)
        if isinstance(klines_dict, dict):
            try:
                kline_entry = klines_dict.get("5m", {})
                v_list = (kline_entry.get(symbol) or {}).get("volumes", []) if isinstance(kline_entry, dict) else []
                if len(v_list) < 21:
                    from app.binance_tr_public import klines as _fetch_klines

                    k_rows = await _fetch_klines(symbol, "5m", 30)
                    if k_rows and len(k_rows) >= 20:
                        klines_dict.setdefault("5m", {})[symbol] = {
                            "timestamps": [int(r[0]) for r in k_rows],
                            "opens": [float(r[1]) for r in k_rows],
                            "highs": [float(r[2]) for r in k_rows],
                            "lows": [float(r[3]) for r in k_rows],
                            "closes": [float(r[4]) for r in k_rows],
                            "volumes": [float(r[5]) for r in k_rows],
                        }
            except Exception as exc:
                pass

        # 3. Orderbook derinliği ve spread
        flow = self.market.get_orderflow(symbol)
        try:
            freshness = self.market.data_freshness(symbol, "5m")
            orderbook_stale = not freshness.get("orderbook", {}).get("fresh", False)
        except Exception:
            orderbook_stale = False
        needs_snapshot = (
            not flow.get("bid_qty") or not flow.get("ask_qty") or flow.get("spread_pct") is None or orderbook_stale
        )
        if not needs_snapshot:
            return flow
        try:
            book = await orderbook(symbol, 5)
            bids = book.get("bids") or []
            asks = book.get("asks") or []
            if bids and asks:
                bid_price, bid_qty = float(bids[0][0]), float(bids[0][1])
                ask_price, ask_qty = float(asks[0][0]), float(asks[0][1])
                mid = (bid_price + ask_price) / 2
                flow.update(
                    {
                        "bid_price": bid_price,
                        "ask_price": ask_price,
                        "bid_qty": bid_qty,
                        "ask_qty": ask_qty,
                        "spread_pct": ((ask_price - bid_price) / bid_price * 100) if bid_price else None,
                        "source": "binance_tr_public_rest",
                        "updated_at": time.time(),
                    }
                )
                self.market.orderflow[symbol.upper()] = flow
        except Exception as exc:
            print(f"[Likidite] {symbol} REST order-book snapshot alınamadı: {exc}")
        return flow

    async def _entry_order_value(self, symbol, strat_name, requested_order_value=None):
        """Mirror the paper order-size calculation without opening or recording a signal.

        BİRİM: TRY notional. Yazıcı (`_open_position_unlocked`) ile aynı kuralı
        uygular; aksi halde ön kontrol (likidite kapısı) gerçekleşecek
        büyüklükten FARKLI bir büyüklüğe göre karar verir.
        """
        try_balance = await database.get_wallet_balance("TRY")
        requested = float(requested_order_value or 0)
        # D-03: talep stratejiden bağımsız onurlandırılır (eskiden yalnızca
        # LLM_PAPER'daydı; CHAT_PREDICTION isteği yok sayılıyordu —
        # llm_chat.py:1365 bu yolu requested değerle çağırıyor).
        if requested > 0:
            return min(requested, try_balance / (1 + config.COMMISSION_PCT))
        available_value = try_balance / (1 + config.COMMISSION_PCT)
        order_pct = float(config.SYMBOL_ORDER_PCT.get(symbol, config.ORDER_PCT))
        order_value = available_value * max(0.001, min(order_pct, 1.0))
        if order_value < config.MIN_PARTIAL_ORDER_TRY:
            if available_value >= config.FALLBACK_ORDER_TRY:
                order_value = config.FALLBACK_ORDER_TRY
            elif available_value >= config.MIN_PARTIAL_ORDER_TRY:
                order_value = available_value
        # S6 volatility sizing: equal-risk scaling. A symbol whose ATR% is
        # above the baseline takes a proportionally smaller position; a quiet
        # one a larger one, clamped so sizing stays bounded.
        if config.VOLATILITY_SIZING_ENABLED and self.market and order_value > 0 and strat_name != "LLM_PAPER":
            tf = self._strategy_tf(strat_name)
            kline = self.market.get_ut_kline(symbol, tf)
            atr_value = self.calculate_atr(kline, config.SYSTEM_ATR_PERIOD) if kline else None
            price = float((self.market.get_ticker(symbol) or {}).get("last_price") or 0)
            if atr_value and price > 0:
                atr_pct = atr_value / price
                baseline = max(1e-9, config.VOLATILITY_BASELINE_ATR_PCT)
                # Equal-risk sizing: high-ATR symbols get a smaller position,
                # quiet symbols a proportionally larger one (bounded upward).
                scale = baseline / max(atr_pct, baseline * 0.25)
                scale = max(config.VOLATILITY_SIZING_MIN_SCALE, min(config.VOLATILITY_SIZING_MAX_SCALE, scale))
                order_value *= scale
        return order_value

    async def cluster_entry_blocked(self, symbol: str, order_value: float, balance: float) -> dict | None:
        """R3-06: korelasyon ağırlıklı küme aşımı kapısı (S5 formülüyle birebir).

        `auto_paper` yolunun likidite kapısı `entry_liquidity_preflight`'ı;
        küme kapısı da bu yöntemi kullanır ki iki otonom yol (velocity-auto ve
        auto_paper) AYNI korelasyon capiyle çalışsın. Engeli sözlük olarak döner
        (neden görünür), aşılmıyorsa `None`.
        """
        import logging

        try:
            if not getattr(config, "CORRELATION_CAP_ENABLED", False) or not self.market:
                return None
            from app.correlation import cluster_exposure
            from app.api_common import correlation_monitor

            equity = float(balance or 0) + sum(
                float(pos.get("entry_price") or 0) * float(pos.get("quantity") or 0) for pos in self.positions.values()
            )
            exposure = cluster_exposure(
                self.positions, str(symbol), float(order_value or 0), correlation_monitor, "BTC", equity
            )
            cap = float(getattr(config, "MAX_CLUSTER_EXPOSURE_PCT", 0) or 0)
            value = exposure.get("exposure_pct")
            if value is not None and cap > 0 and float(value) > cap:
                return {"exposure_pct": float(value), "cap_pct": cap}
        except Exception as exc:
            logging.getLogger("scalper.analyzer").debug("küme kapısı atlandı %s: %s", symbol, exc)
        return None

    async def entry_liquidity_preflight(self, symbol, strat_name="CHAT_PREDICTION", requested_order_value=None):
        """Gate a *new* entry before strategy/LLM signal production.

        This creates no signal, order, or position.  A false result is an
        eligibility observation for the caller's scan log, not BUY_BLOCKED.
        """
        symbol = str(symbol).replace("_", "").upper()
        if not self.market or not config.LIQUIDITY_FILTER_ENABLED:
            return True, {"disabled": not config.LIQUIDITY_FILTER_ENABLED}
        order_value = await self._entry_order_value(symbol, strat_name, requested_order_value)
        # Balance/position policy is deliberately left to open_position; this
        # gate owns only current market liquidity eligibility.
        if order_value < config.MIN_PARTIAL_ORDER_TRY:
            return True, {"skipped": "order_value_below_minimum", "order_value_try": order_value}
        await self._refresh_liquidity_snapshot(symbol)
        if strat_name in ("CHAT_PREDICTION", "AUTO_PAPER", "GLOBAL_LEAD_LAG"):
            liquid, details = self.market.liquidity_status(symbol, order_value, ignore_ws_freshness=True)
        else:
            liquid, details = self.market.liquidity_status(symbol, order_value)
        details = {**details, "order_value_try": order_value}
        if not liquid:
            details["reason"] = self._liquidity_reason(details)
        return liquid, details

    async def _passive_symbol_gate(self, symbol: str, entry_price, strat_name: str):
        """Pasif sembol kapısı (son yazıcı sınırı). Döner: block dict veya None."""
        if not (
            config.SYMBOL_ACTIVITY_FILTER_ENABLED
            and symbol in config.PASSIVE_SYMBOLS
            and strat_name not in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG")
        ):
            return None
        activity = dict(config.SYMBOL_ACTIVITY_STATUS.get(symbol) or {})
        failed = [key for key, ok in activity.get("checks", {}).items() if not ok]
        reason = "symbol_activity:passive"
        if failed:
            reason += ":" + ",".join(failed)
        blocked = {
            "symbol": symbol,
            "action": "BUY_BLOCKED",
            "price": entry_price,
            "reason": reason,
            "strategy": strat_name,
            "timestamp": time.time(),
            "activity": activity,
        }
        await database.save_signal(blocked)
        print(f"[Aktivite] {symbol} yeni giriş engellendi: {reason}", flush=True)
        return blocked

    async def _llm_guard_gate(self, symbol: str, entry_price, strat_name: str):
        """LLM sembol guard kapısı (cooldown/rearm). Döner: True → engellendi."""
        if strat_name != "LLM_PAPER":
            return False
        llm_guard = await database.get_llm_symbol_guard(symbol)
        if llm_guard and llm_guard.get("status") == "active":
            blocked_until = llm_guard.get("blocked_until")
            if blocked_until is None or float(blocked_until) > time.time():
                reason = f"llm_guard:{llm_guard.get('guard_type', 'symbol_block')}"
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "BUY_BLOCKED",
                        "price": entry_price,
                        "reason": reason,
                        "strategy": strat_name,
                        "timestamp": time.time(),
                        "guard_revision": llm_guard.get("revision"),
                    }
                )
                return True
            llm_guard = await database.upsert_llm_symbol_guard(
                symbol,
                llm_guard.get("guard_type", "cooldown"),
                "expired",
                blocked_until,
                "cooldown_expired",
                llm_guard.get("evidence"),
            )
        if llm_guard and llm_guard.get("status") == "expired":
            evidence = llm_guard.get("evidence") or {}
            exit_price = evidence.get("exit_price")
            try:
                moved = abs(float(entry_price) - float(exit_price)) / float(exit_price) if exit_price else 1.0
            except (TypeError, ValueError, ZeroDivisionError):
                moved = 1.0
            required_move = max(config.LLM_REENTRY_MIN_MOVE_PCT, float(evidence.get("rearm_required_pct") or 0))
            if moved < required_move:
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "BUY_BLOCKED",
                        "price": entry_price,
                        "reason": "llm_guard_rearm_not_reached",
                        "strategy": strat_name,
                        "timestamp": time.time(),
                        "rearm_required_pct": required_move,
                        "last_exit_price": exit_price,
                    }
                )
                return True
        return False

    async def _position_conflict_gate(self, symbol: str, entry_price, strat_name: str):
        """Açık pozisyon çakışması / max_open / auto_paper çakışma / re-entry kapısı.

        Döner: ("open", {"reason": ...}) → sembol zaten açık (sinyal yazıldı, dönüş None);
        ("block", dict) → BUY_BLOCKED döndür; (None, None) → devam.
        `self.positions` DB ile uzlaştırılır.
        """
        # The in-memory portfolio can lag after a restart or another worker's
        # write. Reconcile this symbol before attempting the unique DB insert.
        db_positions = await database.load_positions()
        if symbol not in self.positions and symbol in db_positions:
            self.positions[symbol] = db_positions[symbol]
        if symbol in self.positions:
            # Tek sembol = tek pozisyon; katman/pyramiding yalnızca BB-MFI'ya
            # aitti ve o stratejiyle birlikte kaldırıldı (2026-09-04).
            await database.save_signal(
                {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": entry_price,
                    "reason": "position_already_open",
                    "strategy": strat_name,
                    "timestamp": time.time(),
                }
            )
            return "open", {"reason": "position_already_open"}
        if len(self.positions) >= self.max_open_positions():
            blocked = {
                "symbol": symbol,
                "action": "BUY_BLOCKED",
                "price": entry_price,
                "reason": "max_open_positions_reached",
                "strategy": strat_name,
                "timestamp": time.time(),
            }
            await database.save_signal(blocked)
            return "block", blocked
        # D-10 (2026-09-12): iki alt sistem AYNI TRY cüzdanını paylaşır.
        # `database.open_auto_paper_trade` `positions` tablosunu kontrol eder
        # (tek yön) ama ters yön yoktu: analyzer yalnızca bellekteki
        # self.positions + DB `positions` tablosuna bakıyor, `auto_paper_trades`
        # tablosunu SORGULAMIYORDU. Sonuç: aynı sembole velocity (bu yol) ve
        # auto_paper (bildirim yolu) iki pozisyon açabiliyor → istenen riskin
        # 2×'i ve pozisyon sayımı yanlış. Sorgu burada serbesttir
        # (`database.py` DEĞİŞTİRİLMEZ; mevcut okuma yardımcısı çağrılır).
        try:
            auto_open = await database.get_open_auto_paper_trade(symbol)
        except Exception as exc:
            # DB erişilemezse mevcut açılış akışını bozmamak için fail-open
            # (load_positions da hata kabul etmez); iz bırakılır.
            auto_open = None
            print(f"[D-10] auto_paper açık pozisyon kontrolü atlandı {symbol}: {exc}", flush=True)
        if auto_open:
            blocked = {
                "symbol": symbol,
                "action": "BUY_BLOCKED",
                "price": entry_price,
                "reason": "auto_paper_position_open",
                "strategy": strat_name,
                "timestamp": time.time(),
            }
            await database.save_signal(blocked)
            return "block", blocked
        if strat_name != "LLM_PAPER":
            block_reason = self._reentry_block_reason(symbol, self._strategy_tf(strat_name))
            if block_reason:
                blocked = {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": entry_price,
                    "reason": block_reason,
                    "strategy": strat_name,
                    "timestamp": time.time(),
                }
                await database.save_signal(blocked)
                return "block", blocked
        return None, None

    async def _resolve_entry_order_value(
        self, symbol: str, entry_price, strat_name: str, requested_order_value, entry_context_extra
    ):
        """Bakiye + sipariş büyüklüğü (talep, sipariş yüzdesi, S3 kalibrasyon, S4 rejim).

        Döner: (try_balance, order_value) — reddedildiğinde (None, None) (sinyal yazılmıştır).
        """
        try_balance = await database.get_wallet_balance("TRY")
        # BİRİM: TRY notional (adet/lot DEĞİL). Komisyon iki bacakta da
        # notional üzerinden kesilir; available_value giriş komisyonunu da
        # içerebilsin diye bakiye (1 + COMMISSION_PCT)'e bölünür.
        available_value = try_balance / (1 + config.COMMISSION_PCT)
        requested_order_value = float(requested_order_value or 0)
        # D-03 (2026-09-12): talep edilen işlem büyüklüğü eskiden YALNIZCA
        # LLM_PAPER dalında okunuyordu. CHAT_PREDICTION (otonom hız avcısı /
        # velocity) %50 (VELOCITY_AUTO_BALANCE_PCT) isteyip %10 (ORDER_PCT)
        # alıyordu — 5000 TRY talebe karşı 998 TRY gerçekleşen. Artık talep
        # stratejiden bağımsız onurlandırılır; tek sınır nakit + giriş
        # komisyonudur. (Böylece VELOCITY_AUTO_BALANCE_PCT ölü ayar olmaktan
        # çıkar; çağıran talep ettiği sürece gerçekten uygulanır.)
        if requested_order_value > 0:
            order_value = min(requested_order_value, available_value)
            if order_value < config.MIN_PARTIAL_ORDER_TRY:
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "BUY_BLOCKED",
                        "price": entry_price,
                        "reason": (
                            "llm_order_below_minimum_or_balance"
                            if strat_name == "LLM_PAPER"
                            else "requested_order_below_minimum_or_balance"
                        ),
                        "strategy": strat_name,
                        "timestamp": time.time(),
                    }
                )
                return None, None
            return try_balance, order_value
        order_pct = float(config.SYMBOL_ORDER_PCT.get(symbol, config.ORDER_PCT))
        order_value = available_value * max(0.001, min(order_pct, 1.0))
        if order_value < config.MIN_PARTIAL_ORDER_TRY:
            # Küçük yüzde tutarı yüzünden kullanılabilir bakiye boşta
            # kalmasın: önce 250 TL kademeli tutarı, son aşamada ise
            # minimumun üzerindeki tüm kalan bakiyeyi kullan.
            if available_value >= config.FALLBACK_ORDER_TRY:
                order_value = config.FALLBACK_ORDER_TRY
            elif available_value >= config.MIN_PARTIAL_ORDER_TRY:
                order_value = available_value
            else:
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "BUY_BLOCKED",
                        "price": entry_price,
                        "reason": "insufficient_balance_for_minimum_order",
                        "strategy": strat_name,
                        "timestamp": time.time(),
                    }
                )
                return None, None
        order_value = self._apply_calibration_sizing(symbol, strat_name, order_value, entry_context_extra)
        order_value = self._apply_regime_sizing(symbol, entry_price, strat_name, order_value)
        if order_value < config.MIN_PARTIAL_ORDER_TRY:
            await database.save_signal(
                {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": entry_price,
                    "reason": "remaining_cash_pct_below_minimum_order",
                    "strategy": strat_name,
                    "timestamp": time.time(),
                }
            )
            return None, None
        return try_balance, order_value

    def _apply_calibration_sizing(self, symbol: str, strat_name: str, order_value: float, entry_context_extra):
        """S3 kalibrasyon çarpanı (0.5..1.0). Hata → nötr 1.0."""
        # S3 calibration multiplier: historically weak context buckets take
        # a proportionally smaller position (bounded 0.5..1.0). D-11
        # (2026-09-26): "unknown" hacim bandı artık NÖTR 1.0 değil,
        # fail-safe `UNKNOWN_VOLUME_MULTIPLIER` (0.85) alır — hacim oranı
        # okunamayan giriş tam boyutla açılmaz. İnce örnekli kova yine 1.0.
        # Callers may override via entry_context_extra; otherwise the shared
        # bucket state decides.
        calib_multiplier = (
            float((entry_context_extra or {}).get("calibration_multiplier") or 1.0)
            if isinstance(entry_context_extra, dict)
            else 1.0
        )
        if config.CALIBRATION_SIZING_ENABLED and calib_multiplier == 1.0:
            try:
                # S3 bucket'ları saat + hacim rejimine göre ayrılır; hacim
                # oranı canlı 5m cache'ten beslenir ve AYNI değer
                # `entry_context["volume_ratio"]` olarak kalıcı yazılır
                # (TEK hesap: `_entry_volume_ratio`).
                calib_multiplier = calibration_service.multiplier_for(
                    strat_name, volume_ratio=self._entry_volume_ratio(symbol, None)
                )
            except Exception:
                calib_multiplier = 1.0
        if config.CALIBRATION_SIZING_ENABLED and calib_multiplier != 1.0:
            order_value = max(config.MIN_PARTIAL_ORDER_TRY, order_value * min(1.0, max(0.5, calib_multiplier)))
        return order_value

    def _apply_regime_sizing(self, symbol: str, entry_price, strat_name: str, order_value: float):
        """S4 rejim kapılı boyutlandırma. Hata → nötr (boyut değişmez)."""
        # S4 regime-gated sizing: mean-reversion shrinks in trending
        # regimes; continuation shrinks in confirmed dead ranges.
        try:
            # C-06 (2026-09-12): iki hata vardı ve ikisi de `except
            # Exception` içinde yutuluyordu → S4 regime sizing hiç
            # çalışmıyordu (ölü kod).
            #   1) `calculate_snapshot(symbol, price, klines, ...)` imzası
            #      3 zorunlu argüman ister; `_cs(k)` tek argümanla
            #      çağrılıyordu → TypeError. Ayrıca 3. argüman TEK kline
            #      değil, {timeframe: kline} sözlüğüdür (primary_timeframe ile
            #      eşleşmeli).
            #   2) Rejim `snapshot["regime"]` ALTINDA DEĞİL — kanonik yol
            #      `snapshot["methodologies"]["regime"]` (bkz.
            #      _methodology_analysis; routers/llm_chat.py:1831 ile aynı
            #      yol). Eski kod `{}` okuyordu → regime=None → multiplier
            #      her zaman 1.0.
            # Anahtar sözleşmesi: regime = {"name": ..., "confidence": ...}
            tf_probe = self._strategy_tf(strat_name)
            k = self.market.get_ut_kline(symbol, tf_probe) if self.market else None
            if k and len(k.get("closes") or []) >= 55:
                snap = calculate_snapshot(symbol, entry_price, {tf_probe: k}, None, 0, order_value, tf_probe)
                regime_info = ((snap or {}).get("methodologies") or {}).get("regime") or {}
                style = calibration_service.strategy_style_of(strat_name)
                regime_mult = calibration_service.regime_size_multiplier(
                    style, (regime_info or {}).get("name"), (regime_info or {}).get("confidence")
                )
                if config.REGIME_SIZING_ENABLED and regime_mult != 1.0:
                    order_value = max(config.MIN_PARTIAL_ORDER_TRY, order_value * regime_mult)
        except Exception as exc:
            # Sessiz yutma bu hatanın bulunamamasının sebebiydi; nötr (1.0)
            # davranışı korunur ama artık iz bırakır.
            print(f"[Rejim] S4 rejim bazlı boyutlandırma atlandı: {exc}", flush=True)
        return order_value

    async def _correlation_cap_gate(
        self, symbol: str, entry_price, strat_name: str, order_value: float, try_balance: float
    ):
        """S5 dinamik korelasyon küme tavanı. Döner: block dict veya None."""
        if not (config.CORRELATION_CAP_ENABLED and self.market):
            return None
        # S5 dynamic correlation cluster cap: correlation-weighted long
        # exposure across open positions + this new entry must not breach the
        # configured % of equity. Fails open on any error; only applies when
        # the flag is enabled.
        try:
            from app.correlation import cluster_exposure
            from app.api_common import correlation_monitor

            equity = try_balance + sum(
                float(p.get("entry_price") or 0) * float(p.get("quantity") or 0) for p in self.positions.values()
            )
            exposure = cluster_exposure(self.positions, symbol, order_value, correlation_monitor, "BTC", equity)
            cap = config.MAX_CLUSTER_EXPOSURE_PCT
            if exposure.get("exposure_pct") is not None and exposure["exposure_pct"] > cap:
                ineligible = {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": entry_price,
                    "reason": "correlation_cluster_cap",
                    "strategy": strat_name,
                    "timestamp": time.time(),
                    "exposure": exposure,
                    "cap_pct": cap,
                }
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "BUY_BLOCKED",
                        "price": entry_price,
                        "reason": "correlation_cluster_cap",
                        "strategy": strat_name,
                        "timestamp": time.time(),
                        "exposure_pct": exposure.get("exposure_pct"),
                        "cap_pct": cap,
                    }
                )
                print(
                    f"[Correlation] {symbol} giriş engellendi: küme pozlaması %{exposure.get('exposure_pct')} > %{cap}",
                    flush=True,
                )
                return ineligible
        except Exception as exc:
            print(f"[Correlation] S5 kapı değerlendirmesi atlandı: {exc}", flush=True)
        return None

    def _liquidity_recheck_gate(self, symbol: str, entry_price, strat_name: str, order_value: float):
        """Son likidite yeniden kontrolü + beklenen net kâr tabanı. Döner: (block dict, details)."""
        details = {}
        if not self.market:
            return None, details
        # The final recheck covers the small race between a preflight and
        # the atomic portfolio write.  It is an eligibility outcome, never
        # a BUY_BLOCKED signal or notification.  CHAT_PREDICTION candidates
        # come from Top-Gainer REST scans, so their WS orderbook stream may
        # not be subscribed yet; the REST snapshot is refreshed in
        # open_position BEFORE the lock (a network call must never run
        # under the shared open/close lock).  Burada yalnızca yerel
        # orderflow okunur. Spread hiçbir likidite kapısında koşul
        # değildir; derinlik ve hacim eşikleri aynen uygulanır.
        liquid, details = self.market.liquidity_status(
            symbol,
            order_value,
            ignore_ws_freshness=(strat_name in ("CHAT_PREDICTION", "AUTO_PAPER", "GLOBAL_LEAD_LAG")),
        )
        if not liquid and strat_name != "GLOBAL_LEAD_LAG":
            reason = self._liquidity_reason(details, "entry_recheck_failed")
            ineligible = {
                "symbol": symbol,
                "action": "ENTRY_INELIGIBLE",
                "price": entry_price,
                "reason": reason,
                "strategy": strat_name,
                "timestamp": time.time(),
                "liquidity": details,
            }
            print(f"[Likidite] {symbol} giriş ön-koşulu sağlanmadı: {reason}")
            return ineligible, details
        return None, details

    def _expected_net_values(self, strat_name: str, requested_tp_pct, order_value: float):
        """Beklenen brüt/net kâr (maliyet farkındalıklı kapı için). Döner: (gross, net, target_pct)."""
        if not self.market:
            return None, None, None
        target_pct = (
            float(requested_tp_pct)
            if (strat_name == "GLOBAL_LEAD_LAG" and requested_tp_pct)
            else config.SPOT_PROFIT_TARGET_PCT
        )
        target_value = order_value * (1 + target_pct)
        expected_gross = order_value * target_pct
        expected_fees = (order_value + target_value) * config.COMMISSION_PCT
        expected_slippage = order_value * config.ESTIMATED_SLIPPAGE_PCT * 2
        expected_net = expected_gross - expected_fees - expected_slippage
        return expected_gross, expected_net, target_pct

    async def _expected_net_gate(self, symbol: str, entry_price, strat_name: str, expected_net):
        """Maliyet farkındalıklı giriş kapısı. Döner: True → engellendi."""
        # Cost-aware entry gate: the trade-history audit showed fees can
        # exceed the gross edge; an entry whose modeled net at target is
        # below the configured floor is economically unviable.
        min_net = config.MIN_EXPECTED_NET_PNL_TRY
        if strat_name == "GLOBAL_LEAD_LAG" or expected_net is None or expected_net >= min_net:
            return False
        await database.save_signal(
            {
                "symbol": symbol,
                "action": "BUY_BLOCKED",
                "price": entry_price,
                "reason": "expected_net_below_floor",
                "strategy": strat_name,
                "timestamp": time.time(),
            }
        )
        return True

    def _compute_planned_exits(
        self, strat_name: str, requested_stop_pct, requested_tp_pct, requested_hold_sec, entry_context_extra
    ):
        """Planlanan SL/TP/max-hold yüzdeleri. Döner: (tp_pct, sl_pct, hold_sec, no_initial_stop)."""
        no_initial_stop = False
        if strat_name in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG"):
            # İki giriş yolu, iki çıkış planı:
            # - Chat tahmin otomatı (replay planı TP %0.8 / SL %0.5 / 900 sn):
            #   caller plan parametrelerini gönderir. Eskiden bu parametreler
            #   sessizce atılıyor, %2.5 stop + 4 saat max-hold devreye
            #   giriyordu; işlemler planın amaçladığından çok daha geniş
            #   zararla kapanıyordu.
            # - Otonom hız avcısı: tahmin edilen hedef (target_pct: 5dk-%2 /
            #   15dk-%3) take_profit_pct olarak gelir → açılışta sabit TP konur,
            #   fiyat oraya ulaşınca chat_plan_take_profit ile kapanır. Trailing
            #   yoktur; no_initial_stop açıkken sert stop koyulmaz, kâr kilidi
            #   (+%0.5) stop'u maliyet üstüne çeker, 30dk max-hold + -%3 acil
            #   stop zararı sınırlar.
            no_initial_stop = bool((entry_context_extra or {}).get("no_initial_stop"))
            if no_initial_stop:
                planned_stop_loss_pct = 0.0
            else:
                planned_stop_loss_pct = (
                    float(requested_stop_pct) if requested_stop_pct is not None else config.VELOCITY_AUTO_SL_PCT / 100.0
                )
            planned_take_profit_pct = float(requested_tp_pct) if requested_tp_pct is not None else None
            # D-02 (2026-09-12): çağıran (velocity.py) max_hold_sec göndermese
            # de belgelenen 30dk max-hold uygulanmalı. Eski kod None bırakıyor,
            # plan_hold 0'a düşüyor ve `if plan_hold > 0` bloğu hiç çalışmıyordu
            # → pozisyon 90dk'lık stale_position yoluna kadar sürükleniyordu.
            # Saniye birimi; VELOCITY_MAX_HOLD_MIN dakika birimindedir.
            planned_max_hold_sec = self._planned_max_hold_sec(requested_hold_sec)
            return planned_take_profit_pct, planned_stop_loss_pct, planned_max_hold_sec, no_initial_stop
        planned_take_profit_pct = (
            float(requested_tp_pct)
            if strat_name == "LLM_PAPER" and requested_tp_pct is not None
            else None
            if strat_name == "LLM_PAPER"
            else config.SPOT_PROFIT_TARGET_PCT
        )
        planned_stop_loss_pct = (
            float(requested_stop_pct)
            if strat_name == "LLM_PAPER" and requested_stop_pct is not None
            else None
            if strat_name == "LLM_PAPER"
            else config.HARD_STOP_LOSS_PCT
        )
        planned_max_hold_sec = (
            int(requested_hold_sec)
            if strat_name == "LLM_PAPER" and requested_hold_sec is not None
            else None
            if strat_name == "LLM_PAPER"
            else config.MAX_POSITION_HOLD_SEC
        )
        return planned_take_profit_pct, planned_stop_loss_pct, planned_max_hold_sec, no_initial_stop

    def _build_entry_context(
        self,
        symbol: str,
        entry_price,
        strat_name: str,
        order_value: float,
        details: dict,
        expected_gross,
        expected_net,
        planned_take_profit_pct,
        planned_stop_loss_pct,
        planned_max_hold_sec,
        entry_context_extra,
    ):
        """Açılış `entry_context`'ini (kalibrasyon/aktivite/TA/MTF dahil) inşa eder."""
        flow = (self.market.get_orderflow(symbol) or {}) if self.market else {}
        entry_context = {
            "strategy_revision": config.STRATEGY_REVISION,
            "liquidity": details if self.market else {},
            "expected_gross_pnl_try": expected_gross if self.market else None,
            "expected_net_pnl_try": expected_net if self.market else None,
            "commission_pct": paper_ledger.commission_pct(),  # 2026-10-16 (maliyet/çıkış): efektif oran
            "estimated_slippage_pct": config.ESTIMATED_SLIPPAGE_PCT,
            "profit_target_pct": planned_take_profit_pct,
            "stop_loss_pct": planned_stop_loss_pct,
            "max_hold_sec": planned_max_hold_sec,
            "order_value_try": order_value,
            "partial_order": order_value < config.DEFAULT_ORDER_USDT,
        }
        # D-11 (2026-09-26 denetimi, YÜKSEK) — kalibrasyon canlıda ÖLÜYDÜ.
        # `calibration.build_buckets` hacim oranını önce
        # `entry_context["candles"]["volumes"]` listesinden, olmazsa
        # `entry_context["liquidity"]["volume_ratio"]` alanından okuyordu.
        # İlk anahtar HİÇ yazılmıyordu; `liquidity` sözlüğünde
        # `volume_ratio` anahtarı da güvenilir biçimde bulunmuyordu
        # (`liquidity_status` çıktısı birkaç katman içinde saklanabiliyor / details boş dönebiliyor)
        # → `volume_band` DAİMA "unknown" ve `multiplier_for` DAİMA 1.0 çıkıyordu:
        # kova anahtarları hiç eşleşmiyor, S3 kalibrasyonu sıfır etkiyle çalışıyordu.
        # Düzeltme: canlı yol ile BİREBİR aynı tanım
        # (`vols[-1] / mean(vols[-21:-1])`, 5m cache) burada da hesaplanıp
        # KALICI alan olarak yazılır. DB'ye yeni kolon gerekmez — `entry_context` JSONB'dir.
        entry_context["volume_ratio"] = self._entry_volume_ratio(symbol, details)
        # Observation only: preserve the exact symbol-activity context used at
        # entry so later capital-lock research never has to infer it from a
        # newer market state.  This is intentionally not an eligibility gate.
        activity = dict(config.SYMBOL_ACTIVITY_STATUS.get(symbol) or {})
        if activity:
            entry_context["symbol_activity"] = {
                "status": activity.get("status"),
                "reason": activity.get("reason"),
                "checked_at": activity.get("checked_at"),
                "m1_flat_5m_count": activity.get("m1_flat_5m_count"),
                "m1_flat_30m_count": activity.get("m1_flat_30m_count"),
                "m1_flat_max_range_pct": activity.get("m1_flat_max_range_pct"),
                "m1_features": dict(activity.get("m1_features") or {}),
            }
        # Additional evidence from a distinct paper strategy is stored here
        # rather than replacing the shared writer context.  This keeps the
        # position and later trade audit trail attributable to its signal.
        if entry_context_extra:
            entry_context["signal_context"] = dict(entry_context_extra)
        if self.market:
            entry_context["technical"] = self._technical_snapshot(symbol, entry_price, strat_name, order_value, flow)
        return entry_context

    def _technical_snapshot(self, symbol: str, entry_price, strat_name: str, order_value: float, flow: dict):
        """Teknik anlık görüntü + M1/M5/M15/H1/H4 kanıtı (radar ile aynı)."""
        technical_tf = self._strategy_tf(strat_name)
        daily_klines = self.market.klines.get("1d", {}).get(symbol.upper(), {})
        symbol_klines = {
            technical_tf: self.market.klines.get(technical_tf, {}).get(symbol.upper(), {}),
            "1d": daily_klines,
        }
        technical = calculate_snapshot(
            symbol, entry_price, symbol_klines, flow, self.market.ticker_24h.get(symbol, 0), order_value, technical_tf
        )
        # Persist the same M1/M5/M15/H1/H4 evidence that the radar uses.
        # Missing cache data is recorded explicitly as data_ready=False;
        # it must never be silently interpreted as bullish or neutral.
        mtf_snapshots = {}
        for timeframe in ("1m", "5m", "15m", "1h", "4h"):
            history = self.market.klines.get(timeframe, {}).get(symbol.upper(), {})
            snapshot = calculate_snapshot(
                symbol,
                entry_price,
                {timeframe: history, "1d": daily_klines},
                flow,
                self.market.ticker_24h.get(symbol, 0),
                order_value,
                timeframe,
            )
            mtf_snapshots[timeframe] = snapshot
        technical["mtf_snapshots"] = mtf_snapshots
        technical["mtf_timeframes"] = list(mtf_snapshots)
        return technical

    def _apply_exit_plan_fields(
        self,
        pos: dict,
        entry_price,
        strat_name: str,
        planned_take_profit_pct,
        planned_stop_loss_pct,
        planned_max_hold_sec,
        no_initial_stop: bool,
    ):
        """Pozisyona stop/TP/max-hold alanlarını yazar (strategy-özel çıkış modeli dahil)."""
        if strat_name == "LLM_PAPER":
            if planned_stop_loss_pct is not None:
                pos["llm_stop_price"] = entry_price * (1 - max(0.0001, float(planned_stop_loss_pct)))
            if planned_take_profit_pct is not None:
                pos["llm_take_profit_price"] = entry_price * (1 + max(0.0001, float(planned_take_profit_pct)))
            if planned_max_hold_sec is not None:
                pos["llm_max_hold_sec"] = max(60, int(planned_max_hold_sec))
            return
        technical_tf = self._strategy_tf(strat_name)
        system_kline = self.market.get_ut_kline(pos["symbol"], technical_tf) if self.market else None
        atr = self.calculate_atr(system_kline, config.SYSTEM_ATR_PERIOD) if system_kline else None
        if strat_name in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG"):
            # Replay planındaki SL (%0.5) veya Lead-Lag SL burada gerçek stop olur.
            # Stop ATR'ye göre genişletilmez: plan yüzdesi birebir uygulanır.
            strategy_stop_pct = planned_stop_loss_pct or config.HARD_STOP_LOSS_PCT
            stop_distance = entry_price * strategy_stop_pct
        else:
            strategy_stop_pct = config.HARD_STOP_LOSS_PCT
            stop_distance = max(
                entry_price * strategy_stop_pct,
                float(atr or 0) * config.SYSTEM_INITIAL_STOP_ATR_MULTIPLIER,
            )
        if stop_distance <= 0:
            stop_distance = entry_price * strategy_stop_pct
        # no-initial-stop modunda (otonom hız avcısı) başlangıç stopu
        # hiç konmaz — system_stop_price set edilmez, _manage_open_position
        # bunu -inf gibi ele alır; +%1 kâr kilidi stop'u yukarı taşır.
        if not (strat_name in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG") and no_initial_stop):
            pos["system_stop_price"] = entry_price - stop_distance
        elif strat_name in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG"):
            # stop yok; yine de alanın varlığını koru (okuyanlar None'a dayanmasın)
            pos["system_stop_price"] = None
        if strat_name in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG"):
            # Planlı yol (chat tahmin otomatı + otonom hız avcısı + lead-lag):
            # TP açılışta sabitlenir — chat tahmin otomatında plan
            # yüzdesi, otonom hız avcısında tahmin edilen hedef
            # (target_pct: 5dk-%2 / 15dk-%3) take_profit_pct olarak
            # gelir; max-hold plan süresiyle sınırlıdır. Trailing yoktur.
            if planned_take_profit_pct is not None:
                pos["system_take_profit_price"] = entry_price * (1 + planned_take_profit_pct)
            if planned_max_hold_sec is not None:
                pos["velocity_max_hold_sec"] = planned_max_hold_sec
        else:
            pos["system_take_profit_price"] = entry_price + stop_distance * config.SYSTEM_RISK_REWARD
        pos["stop_price"] = pos["system_stop_price"]
        pos["take_profit"] = pos.get("system_take_profit_price")
        pos["system_atr"] = float(atr or 0)
        pos["system_risk_reward"] = config.SYSTEM_RISK_REWARD
        pos["system_exit_model"] = (
            (
                "lead_lag_plan"
                if strat_name == "GLOBAL_LEAD_LAG"
                else ("chat_replay_plan" if planned_take_profit_pct is not None else "velocity_no_plan")
            )
            if strat_name in ("CHAT_PREDICTION", "GLOBAL_LEAD_LAG")
            else "atr_trailing_after_rr_target"
        )

    async def _commit_position(
        self, symbol: str, entry_price, strat_name: str, pos: dict, sig: dict, next_cash: float, quantity: float
    ):
        """Atomik pozisyon yazımı; DB hatasında bellek pozisyonunu geri alır."""
        try:
            await database.commit_open_position(symbol, symbol.replace("TRY", ""), next_cash, quantity, pos, sig)
        except Exception as exc:
            error_text = str(exc).lower()
            # Her DB hatasında bellek pozisyonunu GERİ AL: aksi halde zumbi
            # pozisyon bellek↔DB tutarsızlığı yaratır, /api/positions 500 verir
            # ve rapor sayfasında "AÇIK" görünen ama DB'de olmayan hayalet
            # sinyaller oluşur.
            self.positions.pop(symbol, None)
            if any(
                token in error_text
                for token in (
                    "duplicate key",
                    "unique constraint",
                    "already_open",
                    "max_open_positions_reached",
                    "insufficient_paper_balance",
                )
            ):
                self.positions = await database.load_positions()
                reason = (
                    "max_open_positions_reached"
                    if "max_open_positions" in error_text
                    else "insufficient_paper_balance"
                    if "insufficient" in error_text
                    else "position_already_open"
                )
                await database.save_signal(
                    {
                        "symbol": symbol,
                        "action": "BUY_BLOCKED",
                        "price": entry_price,
                        "reason": reason,
                        "strategy": strat_name,
                        "timestamp": time.time(),
                    }
                )
                return {
                    "symbol": symbol,
                    "action": "BUY_BLOCKED",
                    "price": entry_price,
                    "reason": reason,
                    "strategy": strat_name,
                    "timestamp": time.time(),
                }
            raise
        return sig

    def _build_position_fill(
        self, entry_price: float, order_value: float, try_balance: float
    ) -> tuple[float, float, float, float]:
        """Dolum fiyatı, adet, komisyon ve kalan nakit.

        D-08 (2026-09-12): fiilî ALIŞ dolumuna kayma (slippage) uygulanır.
        Pozisyonun maliyet tabanı (entry_price) ve adet bu dolumdan türetilir;
        böylece PnL = (satış_dolum - alış_dolum)*adet - komisyonlar giriş
        kaymasını da yansıtır. Nakit düşümü order_value (komisyonla) üzerinden
        yapıldığı için adet = order_value / fill; quantity*entry_price =
        order_value kimliği korunur (boyut raporu ile muhasebe tutarlı kalır).
        Tek kaynak: config.ESTIMATED_SLIPPAGE_PCT. TA anlık görüntüleri HAM
        piyasa fiyatını kullanır — reassignment çağıranda, snapshot'lardan
        SONRA yapılır.

        2026-10-16 (maliyet/çıkış): açılış komisyonu efektif oranla — kapanıştaki
        `_record_trade` giriş bacağını aynı oranla yeniden hesapladığından cüzdan
        debit'i ile işlem kaydı tutarlı kalır (ham COMMISSION_PCT kullanılsaydı sapardı).
        """
        fill = paper_ledger.entry_fill(entry_price)
        quantity = order_value / fill
        commission = order_value * paper_ledger.commission_pct()
        return fill, quantity, commission, try_balance - order_value - commission

    def _build_position_dict(
        self, symbol: str, fill: float, quantity: float, strat_name: str, requested_tp_pct, entry_context: dict
    ) -> dict:
        """Yeni pozisyon kaydı (exit alanları SONRA `_apply_exit_plan_fields` ile yazılır)."""
        return {
            "side": "LONG",  # Binance TR Spot olduğu için her zaman LONG
            "entry_price": fill,
            "spot_profit_target": fill
            * (
                1
                + (
                    float(requested_tp_pct)
                    if strat_name == "LLM_PAPER" and requested_tp_pct is not None
                    else config.SPOT_PROFIT_TARGET_PCT
                )
            ),
            "quantity": quantity,
            "entry_time": time.time(),
            "strategy": strat_name,
            "layers": 1,
            "trade_id": uuid.uuid4().hex,
            "max_price": fill,
            "min_price": fill,
            "entry_context": entry_context,
            "entry_layers": [{"entry_price": float(fill), "quantity": quantity}],
            "symbol": symbol,
        }

    def _build_open_signal(
        self, symbol: str, fill: float, strat_name: str, pos: dict, order_value: float, quantity: float
    ) -> dict:
        """Açılış sinyali (rapor/WS). D-03: raporlanan büyüklük FİİLEN kullanılan olsun.

        Eskiden velocity tarafı talep ettiği %50'yi raporluyordu ama gerçekleşen
        %10'du; artık ikisi aynı kaynaktan okunabilir.
        BİRİM: TRY notional (quantity DEĞİL).
        """
        return {
            "symbol": symbol,
            "action": "BUY_SIGNAL",
            "price": fill,
            "reason": "position_opened",
            "strategy": strat_name,
            "trade_id": pos.get("trade_id"),
            "strategy_revision": config.STRATEGY_REVISION,
            "timestamp": time.time(),
            "order_value_try": order_value,
            "quantity": quantity,
        }

    async def _open_position_unlocked(
        self,
        symbol,
        entry_price,
        side="LONG",
        strat_name="CHAT_PREDICTION",
        requested_order_value=None,
        requested_stop_pct=None,
        requested_tp_pct=None,
        requested_hold_sec=None,
        entry_context_extra=None,
    ):
        """Pozisyon aç — aşamalı orkestratör (tüm giriş yollarının son yazıcı sınırı).

        Aşamalar: pasif sembol -> LLM guard -> pozisyon çakışması ->
        büyüklük (+S3/S4) -> S5 korelasyon -> likidite recheck -> net taban ->
        çıkış planı -> entry_context -> pozisyon yazımı.
        """
        symbol = str(symbol).replace("_", "").upper()
        # DÜZELTME (D-05, 2026-09-12): buradaki yorum "circuit breaker pause
        # kaldırıldı, pause'lu strateji işlem açabilir" diyordu — kodun tersi.
        # Duraklatma kapısı YUKARIDA, `open_position` içinde
        # (`await strategy_breaker.is_paused_async(...)`) gerçekten var ve tüm
        # giriş yolları oradan geçer. Bu yanlış yorum yüzünden kapının bir
        # bakımda silinme riski vardı; doğrusuyla değiştirildi.
        # Every entry path (strategy, LLM, alert, radar and pending orders)
        # converges here. A passive symbol must therefore be rejected at this
        # final writer boundary, not only skipped by the strategy scan loop.
        # CHAT_PREDICTION (velocity) and GLOBAL_LEAD_LAG are exempt: their candidates come from
        # live market signals whose WS volume history the activity filter
        # needs may not exist yet, and they enforce their own liquidity checks.
        blocked = await self._passive_symbol_gate(symbol, entry_price, strat_name)
        if blocked is not None:
            return blocked
        if await self._llm_guard_gate(symbol, entry_price, strat_name):
            return None
        _kind, _payload = await self._position_conflict_gate(symbol, entry_price, strat_name)
        if _kind == "open":
            return None
        if _kind == "block":
            return _payload

        try_balance, order_value = await self._resolve_entry_order_value(
            symbol, entry_price, strat_name, requested_order_value, entry_context_extra
        )
        if order_value is None:
            return None

        blocked = await self._correlation_cap_gate(symbol, entry_price, strat_name, order_value, try_balance)
        if blocked is not None:
            return blocked

        blocked, details = self._liquidity_recheck_gate(symbol, entry_price, strat_name, order_value)
        if blocked is not None:
            return blocked

        expected_gross, expected_net, _target_pct = self._expected_net_values(strat_name, requested_tp_pct, order_value)
        if await self._expected_net_gate(symbol, entry_price, strat_name, expected_net):
            return {
                "symbol": symbol,
                "action": "BUY_BLOCKED",
                "price": entry_price,
                "reason": "expected_net_below_floor",
                "strategy": strat_name,
                "timestamp": time.time(),
                "detail": {"expected_net": round(expected_net, 4), "min_net": config.MIN_EXPECTED_NET_PNL_TRY},
            }

        planned_tp, planned_sl, planned_hold, no_initial_stop = self._compute_planned_exits(
            strat_name, requested_stop_pct, requested_tp_pct, requested_hold_sec, entry_context_extra
        )

        entry_context = self._build_entry_context(
            symbol,
            entry_price,
            strat_name,
            order_value,
            details,
            expected_gross,
            expected_net,
            planned_tp,
            planned_sl,
            planned_hold,
            entry_context_extra,
        )

        fill, quantity, _commission, next_cash = self._build_position_fill(entry_price, order_value, try_balance)
        # Pyramid/katman açılımı BB-MFI ile kaldırıldı: zaten açık pozisyon
        # yukarıda BUY_BLOCKED ile reddedilir; burada her zaman yeni pozisyon.
        pos = self._build_position_dict(symbol, fill, quantity, strat_name, requested_tp_pct, entry_context)
        # Orijinal davranış: LLM_PAPER dışı tüm stratejilerde exit alanları
        # (market olmasa bile; atr None kalır) yazılır.
        self._apply_exit_plan_fields(pos, fill, strat_name, planned_tp, planned_sl, planned_hold, no_initial_stop)
        self.positions[symbol] = pos
        sig = self._build_open_signal(symbol, fill, strat_name, pos, order_value, quantity)
        return await self._commit_position(symbol, fill, strat_name, pos, sig, next_cash, quantity)

    async def open_position_bypass_gates(
        self,
        symbol: str,
        entry_price: float,
        *,
        strat_name: str = "M5_SQUEEZE",
        order_value: float = 1000.0,
        stop_price: float | None = None,
        take_profit: float | None = None,
        entry_context: dict | None = None,
    ) -> dict:
        """Sanal Portföy giriş gate'lerini atlayarak doğrudan paper pozisyon açar.

        Sadece fiziksel DB/cüzdan bütünlüğü (aynı sembolde açık pozisyon olmaması
        ve yeterli nakit bulunması) kontrol edilir; max_open_positions, circuit
        breaker, likidite/spread/hacim, auto_paper çakışma ve re-entry gate'leri
        bypass edilir.
        """
        symbol = str(symbol).replace("_", "").upper()
        async with self._open_position_lock:
            db_positions = await database.load_positions()
            if symbol not in self.positions and symbol in db_positions:
                self.positions[symbol] = db_positions[symbol]
            if symbol in self.positions or symbol in db_positions:
                return {
                    "action": "BUY_BLOCKED",
                    "reason": "position_already_open",
                    "symbol": symbol,
                    "strategy": strat_name,
                }

            try_balance = float(await database.get_wallet_balance("TRY") or 0.0)
            commission_rate = paper_ledger.commission_pct()
            eff_order_value = float(order_value or 1000.0)
            if try_balance < eff_order_value * (1 + commission_rate):
                eff_order_value = (try_balance / (1 + commission_rate)) - 0.01
            if eff_order_value < 100.0:
                return {
                    "action": "BUY_BLOCKED",
                    "reason": "insufficient_paper_balance",
                    "symbol": symbol,
                    "strategy": strat_name,
                }

            fill, quantity, _commission, next_cash = self._build_position_fill(
                float(entry_price), eff_order_value, try_balance
            )
            pos = self._build_position_dict(symbol, fill, quantity, strat_name, None, entry_context or {})
            pos["stop_price"] = stop_price
            pos["system_stop_price"] = stop_price
            pos["take_profit"] = take_profit
            pos["system_take_profit_price"] = take_profit
            pos["system_exit_model"] = "m5_squeeze_structural_trail"
            sig = self._build_open_signal(symbol, fill, strat_name, pos, eff_order_value, quantity)

            self.positions[symbol] = pos
            try:
                await database.commit_open_position(
                    symbol,
                    symbol.replace("TRY", ""),
                    next_cash,
                    quantity,
                    pos,
                    sig,
                    bypass_max_open=True,
                )
            except Exception as exc:
                self.positions.pop(symbol, None)
                error_text = str(exc).lower()
                if any(
                    token in error_text
                    for token in ("duplicate key", "unique constraint", "already_open", "insufficient_paper_balance")
                ):
                    self.positions = await database.load_positions()
                    reason = "insufficient_paper_balance" if "insufficient" in error_text else "position_already_open"
                    return {
                        "action": "BUY_BLOCKED",
                        "reason": reason,
                        "symbol": symbol,
                        "strategy": strat_name,
                    }
                raise

            return {
                "action": "BUY_SIGNAL",
                "symbol": symbol,
                "price": fill,
                "quantity": quantity,
                "order_value_try": eff_order_value,
                "trade_id": pos["trade_id"],
                "strategy": strat_name,
            }
