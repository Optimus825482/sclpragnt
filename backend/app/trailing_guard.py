"""Gerçek hesap için sunucu tarafı TRAILING koruması (kâr takibi).

NEDEN SUNUCU TARAFI: Binance TR spot API'sinde yerleşik trailing-stop yok
(yalnız OCO: TP + SL). Bu yüzden pozisyon mevcut OCO ile korunur; kullanıcı
"Trailing" düğmesine bastığında tepe fiyat izlenir ve fiyat tepeden
`giveback_pct` kadar geri çekilirse OCO iptal edilip MARKET SELL gönderilir.

KURALLAR (kanıta dayalı):
  * `ARM_PROFIT_PCT` (vars. %1,0): kâr bu eşiğe ulaşmadan tetik YOK — kârda
    olmayan pozisyonda koruyacak bir şey yoktur.
  * `GIVEBACK_PCT` (vars. %35,0): paper ölçümünde `trailing_stop` işlemleri
    tepe **+%3,61** iken **+%1,57**'de kapanıyordu (tepenin %57'si geri
    veriliyordu) → %35 geri verme hedefi `scan_engine_scorecard` bulgusudur.
  * Tetik BİR KEZ: aynı koruma ikinci kez satış denemez.

DURUM: süreç belleğinde tutulur. Backend yeniden başlarsa korumalar DÜŞER
(panelde "kapalı" görünür) — bu bilinçli: bayat tepe fiyatla sürpriz satış
yapılmaz. OCO emri her durumda borsada kalır, yani SL koruması kaybolmaz.

Bu modül SAF mantıktır (ağ/DB yok) — `app/main.py` uçları ve döngüsü kullanır.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

ARM_PROFIT_PCT_DEFAULT = 1.0
GIVEBACK_PCT_DEFAULT = 35.0
# 2026-11-30 (kullanıcı kararı): geri çekilme eşiği ARTIK ATR'DEN türetilir.
# Sabit %35, ATR'si %5 olan sembolde (RETRY) tepe 16,64 iken tetiği 10,82'ye
# koyuyordu → hiçbir şeyi korumuyordu. ATR tabanlı eşik: 1,2 × ATR(15m),
# [2% .. 25%] aralığına kırpılır. Sakin sembolde ~%1-2, oynak sembolde ~%6-8.
AUTO_GIVEBACK_ATR_MULT = 1.2
AUTO_GIVEBACK_MIN_PCT = 2.0
AUTO_GIVEBACK_MAX_PCT = 25.0
AUTO_GIVEBACK_FALLBACK_PCT = 5.0
# 2026-11-30 (canlı guard: RE_TRY tepe 16,14 / giriş 15,72 / eşik %6,3):
# ATR tabanlı eşik TEK BAŞINA, kâr küçükken tetiği GİRİŞİN ALTINA koyuyordu
# (tetik 15,12 = girişin -%3,8'i) → kâr korunmuyor, zarar noktasına iniliyor.
# Kural: silahlandıktan sonra kârın EN FAZLA %60'ı geri verilebilir.
GIVEBACK_LOCK_RATIO = 0.6
GIVEBACK_PCT_MIN = 5.0
GIVEBACK_PCT_MAX = 90.0


@dataclass
class GuardState:
    user_id: int
    symbol: str              # işlem çifti, ör. "YB_TRY"
    asset: str               # taban varlık, ör. "YB"
    entry_price: float
    giveback_pct: float = GIVEBACK_PCT_DEFAULT
    arm_profit_pct: float = ARM_PROFIT_PCT_DEFAULT
    peak_price: float = 0.0
    armed: bool = False
    triggered_at: float | None = None
    trigger_price: float = 0.0
    created_at: float = field(default_factory=time.time)
    last_price: float | None = None
    last_check_at: float | None = None
    # 2026-11-30 (kullanıcı kararı): düğmeye basınca MEVCUT emirler iptal edilir.
    # Tetikte satış başarısız olursa bu parametrelerle OCO geri kurulur.
    cancelled_orders: list[str] = field(default_factory=list)
    giveback_source: str = "manual"   # "atr" | "manual" | "default"
    fallback_tp: float = 0.0
    fallback_sl: float = 0.0

    def as_dict(self) -> dict:
        peak = self.peak_price or self.entry_price
        gain = ((peak - self.entry_price) / self.entry_price * 100) if self.entry_price else 0.0
        drop = ((self.last_price - peak) / peak * 100) if (peak and self.last_price) else 0.0
        return {
            "symbol": self.symbol,
            "asset": self.asset,
            "entry_price": round(self.entry_price, 8),
            "peak_price": round(peak, 8),
            "peak_gain_pct": round(gain, 3),
            "last_price": round(self.last_price, 8) if self.last_price else None,
            "from_peak_pct": round(drop, 3),
            "trigger_price": round(self.trigger_price, 8) if self.trigger_price else None,
            "giveback_pct": self.giveback_pct,
            "giveback_source": self.giveback_source,
            "arm_profit_pct": self.arm_profit_pct,
            "armed": self.armed,
            "triggered": self.triggered_at is not None,
            "cancelled_orders": len(self.cancelled_orders or []),
            "fallback_tp": round(self.fallback_tp, 8) if self.fallback_tp else None,
            "fallback_sl": round(self.fallback_sl, 8) if self.fallback_sl else None,
            "created_at": self.created_at,
            "last_check_at": self.last_check_at,
        }


_lock = threading.RLock()
_states: dict[tuple[int, str], GuardState] = {}

STATE_TRIGGER = "trigger"


def _key(user_id: int, symbol: str) -> tuple[int, str]:
    return int(user_id), str(symbol or "").strip().upper()


def _asset_of(symbol: str) -> str:
    sym = str(symbol or "").strip().upper()
    if "_" in sym:
        return sym.split("_", 1)[0]
    for quote in ("USDT", "TRY"):
        if sym.endswith(quote) and len(sym) > len(quote):
            return sym[: -len(quote)]
    return sym


def auto_giveback_pct(atr_pct: float | None) -> float:
    """ATR'ye göre geri çekilme eşiği (%): 1,2 × ATR, [2..25] aralığında.

    ATR yoksa/geçersizse `AUTO_GIVEBACK_FALLBACK_PCT` (%5) döner — sabit %35
    gibi "hiç tetiklenmeyen" bir değere düşmemek için.
    """
    try:
        atr = float(atr_pct or 0)
    except (TypeError, ValueError):
        atr = 0.0
    if atr <= 0:
        return AUTO_GIVEBACK_FALLBACK_PCT
    return round(max(AUTO_GIVEBACK_MIN_PCT, min(AUTO_GIVEBACK_MAX_PCT, AUTO_GIVEBACK_ATR_MULT * atr)), 1)


def _clamp_giveback(value) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return GIVEBACK_PCT_DEFAULT
    return max(GIVEBACK_PCT_MIN, min(GIVEBACK_PCT_MAX, out))


def enable(user_id: int, symbol: str, entry_price: float, giveback_pct=None,
           arm_profit_pct=None, now: float | None = None) -> GuardState:
    """Korumayı başlat (ya da tepeyi SIFIRLAMADAN yeniden kur).

    Aynı pozisyon için ikinci kez basılırsa tepe fiyatı KORUNUR (yeniden
    başlatma kullanıcının kârını "unutmuş" gibi davranmamalı).
    """
    try:
        entry = float(entry_price)
    except (TypeError, ValueError):
        entry = 0.0
    if entry <= 0:
        raise ValueError("entry_price pozitif olmalı")
    key = _key(user_id, symbol)
    with _lock:
        existing = _states.get(key)
        if existing is not None and existing.triggered_at is None:
            existing.giveback_pct = _clamp_giveback(giveback_pct if giveback_pct is not None else existing.giveback_pct)
            if arm_profit_pct is not None:
                existing.arm_profit_pct = float(arm_profit_pct)
            return existing
        state = GuardState(
            user_id=int(user_id),
            symbol=key[1],
            asset=_asset_of(key[1]),
            entry_price=entry,
            giveback_pct=_clamp_giveback(giveback_pct),
            arm_profit_pct=float(ARM_PROFIT_PCT_DEFAULT if arm_profit_pct is None else arm_profit_pct),
            peak_price=entry,
            created_at=float(now or time.time()),
        )
        _states[key] = state
        return state


def set_cancel_context(state: GuardState, cancelled: list[str] | None, tp: float,
                       sl: float) -> GuardState:
    """Açılışta iptal edilen emirleri ve geri kurma parametrelerini sakla."""
    state.cancelled_orders = [str(c) for c in (cancelled or [])]
    state.fallback_tp = float(tp or 0)
    state.fallback_sl = float(sl or 0)
    return state


def disable(user_id: int, symbol: str) -> bool:
    with _lock:
        return _states.pop(_key(user_id, symbol), None) is not None


def clear_user(user_id: int) -> int:
    with _lock:
        keys = [k for k in _states if k[0] == int(user_id)]
        for k in keys:
            _states.pop(k, None)
        return len(keys)


def snapshot(user_id: int) -> list[dict]:
    with _lock:
        return [s.as_dict() for s in _states.values() if s.user_id == int(user_id)]


def all_states() -> list[GuardState]:
    with _lock:
        return [s for s in _states.values() if s.triggered_at is None]


def get(user_id: int, symbol: str) -> GuardState | None:
    with _lock:
        return _states.get(_key(user_id, symbol))


def evaluate(state: GuardState, price: float, now: float | None = None) -> str | None:
    """Fiyatı işle: tepeyi güncelle, silahlandır, tetik kararı ver.

    Döner: "trigger" (satış yapılmalı) ya da None.
    """
    try:
        px = float(price)
    except (TypeError, ValueError):
        return None
    if px <= 0 or state.triggered_at is not None or state.entry_price <= 0:
        return None
    now = float(now or time.time())
    state.last_price = px
    state.last_check_at = now
    if px > state.peak_price:
        state.peak_price = px
    if not state.armed:
        if (state.peak_price - state.entry_price) / state.entry_price * 100 >= state.arm_profit_pct:
            state.armed = True
        else:
            return None
    # Eşik: ATR tabanlı geri çekilme VEYA "kârın en fazla %60'ı geri verilir"
    # kuralı — hangisi DARSA o kullanılır (kâr küçükken tetik girişin altına düşmesin).
    trigger_atr = state.peak_price * (1 - state.giveback_pct / 100.0)
    gain = state.peak_price - state.entry_price
    trigger_gain = state.peak_price - GIVEBACK_LOCK_RATIO * gain if gain > 0 else trigger_atr
    trigger_price = max(trigger_atr, trigger_gain)
    state.trigger_price = trigger_price
    if px <= trigger_price:
        state.triggered_at = now
        return STATE_TRIGGER
    return None


def reset_for_tests() -> None:
    with _lock:
        _states.clear()
