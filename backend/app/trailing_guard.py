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

DURUM (2026-12-02'den beri): bellekte + `trailing_guard_state` tablosunda.
Backend yeniden başlarsa korumalar GERİ YÜKLENİR. Açılışta mevcut emirler iptal
edildiği için borsaya ayrıca bir ZARAR-KES emri konur ve kâr arttıkça basamaklı
yukarı taşınır (bkz. aşağıda GÜVENLİK KATMANI) — sunucu çökse de pozisyon korunur.

Bu modül SAF mantıktır (ağ/DB yok) — `app/main.py` uçları ve döngüsü kullanır.
"""

from __future__ import annotations

import os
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

# ---------------------------------------------------------------------------
# GÜVENLİK KATMANI (2026-12-02, ölçüm: reports/trailing_adaptive.md, 507 olay)
#
# Eski davranış: düğmeye basınca TÜM emirler iptal ediliyor, koruma yalnız
# süreç belleğinde yaşıyordu → (a) deploy/yeniden başlatmada pozisyon TAMAMEN
# korumasız kalıyordu, (b) kâr %1'e ulaşmadan hiçbir stop yoktu. Ölçümde bu
# kuralın en kötü işlemi -%48,8; silahlanma öncesi %2,5 stop ile -%2,65
# (ortalama kâr DEĞİŞMEDEN). Tetik FORMÜLÜ değiştirilmedi: daralan kural
# ölçümde anlamlı kâr farkı üretmedi.
#
# Artık borsada HER ZAMAN bir zarar-kes emri durur; sunucudaki tetik asıl
# kâr almayı yapar, borsadaki emir sunucu çökse de korur. Binance TR'de emir
# düzeltme (amend) yok → taşıma = iptal + yeni emir; bu yüzden SEYREK ve
# basamaklı taşınır (her taşımada kısa bir korumasız an vardır).
# ---------------------------------------------------------------------------
INITIAL_STOP_PCT = 2.5  # silahlanma öncesi zarar-kes: girişin bu kadar altı (ölçülmüş)
STOP_BUFFER_PCT = 1.0  # borsadaki stop, sunucu tetiğinin bu kadar altında durur
STOP_STEP_PCT = 0.5  # stop en az bu kadar yükselecekse taşınır
STOP_MIN_INTERVAL_SEC = 60.0  # iki taşıma (ya da başarısız deneme) arası asgari süre
STOP_LIMIT_OFFSET_PCT = 1.5  # STOP_LOSS_LIMIT limit fiyatı, stop'un bu kadar altında
STOP_MIN_GAP_PCT = 0.2  # stop, anlık fiyata bundan yakınsa borsaya KONMAZ
STOP_BACKUP_GAP_PCT = 0.3  # fiyat stop'un bu kadar altındaysa sunucu kendi satar
PRICE_MAX_AGE_SEC = 20.0  # bundan bayat fiyatla karar verilmez (borsadaki stop korur)

# ---------------------------------------------------------------------------
# AKILLI EŞİK (2026-12-06, Erkan onayı "A + B")
#
# * Silahlanma ATR'ye göre: oynak coinde +%1 gürültüdür → eşik
#   max(arm_profit_pct, ARM_ATR_MULT × ATR15%).
# * Komisyon farkındalıklı taban: silahlanınca tetik hiçbir zaman
#   giriş × (1 + BREAKEVEN_PCT) altına inmez (iki bacak komisyon + kayma).
# * Kademeli sıkılaşma: tepe kâr ≥ TIGHTEN_AFTER_ATR × ATR olduğunda geri
#   çekilme eşiği TIGHTEN_FACTOR ile çarpılır (1,2×ATR → 0,9×ATR).
# * ATR döngüde ATR_REFRESH_SEC'te bir tazelenir; tetik seviyesi YALNIZ
#   YUKARI gider (ATR genişlese de daha önce kilitlenen kâr geri verilmez).
# ATR bilinmiyorsa (atr_pct=0) eski kural aynen geçerlidir.
# ---------------------------------------------------------------------------
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


ARM_ATR_MULT = _env_float("TRAILING_ARM_ATR_MULT", 0.5)
BREAKEVEN_PCT = _env_float("TRAILING_BREAKEVEN_PCT", 0.35)
TIGHTEN_AFTER_ATR = _env_float("TRAILING_TIGHTEN_AFTER_ATR", 3.0)
TIGHTEN_FACTOR = _env_float("TRAILING_TIGHTEN_FACTOR", 0.75)
ATR_REFRESH_SEC = _env_float("TRAILING_ATR_REFRESH_SEC", 900.0)

DDL = """
create table if not exists trailing_guard_state (
    user_id     integer not null,
    symbol      text    not null,
    payload     text    not null,
    updated_at  timestamptz not null default now(),
    primary key (user_id, symbol)
);
"""


@dataclass
class GuardState:
    user_id: int
    symbol: str  # işlem çifti, ör. "YB_TRY"
    asset: str  # taban varlık, ör. "YB"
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
    giveback_source: str = "manual"  # "atr" | "manual" | "default"
    fallback_tp: float = 0.0
    fallback_sl: float = 0.0
    # Güvenlik katmanı: borsada duran zarar-kes emri.
    stop_order_id: str | None = None
    stop_price: float = 0.0
    stop_moved_at: float = 0.0  # son taşıma YA DA başarısız deneme zamanı
    stop_error: str = ""
    restored: bool = False  # yeniden başlatma sonrası veritabanından geri yüklendi
    saved_at: float = 0.0  # son kalıcı kayıt zamanı (yazma kısıtı)
    stale_price: bool = False  # son turda fiyat bayattı → karar verilmedi
    pos_check_at: float = 0.0  # "stop doldu mu" bakiye kontrolünün son zamanı
    atr_pct: float = 0.0  # ATR15 / fiyat (YÜZDE); 0 = bilinmiyor → eski kural
    atr_updated_at: float = 0.0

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
            "effective_arm_pct": round(effective_arm_pct(self), 3),
            "effective_giveback_pct": round(effective_giveback_pct(self, gain), 3),
            "atr_pct": round(self.atr_pct, 3) if self.atr_pct else None,
            "breakeven_floor": round(self.entry_price * (1 + BREAKEVEN_PCT / 100.0), 8) if self.entry_price else None,
            "armed": self.armed,
            "triggered": self.triggered_at is not None,
            "cancelled_orders": len(self.cancelled_orders or []),
            "fallback_tp": round(self.fallback_tp, 8) if self.fallback_tp else None,
            "fallback_sl": round(self.fallback_sl, 8) if self.fallback_sl else None,
            "stop_price": round(self.stop_price, 8) if self.stop_price else None,
            "stop_on_exchange": bool(self.stop_order_id),
            "stop_error": self.stop_error or None,
            "restored": self.restored,
            "stale_price": self.stale_price,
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


def enable(
    user_id: int, symbol: str, entry_price: float, giveback_pct=None, arm_profit_pct=None, now: float | None = None
) -> GuardState:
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


def set_cancel_context(state: GuardState, cancelled: list[str] | None, tp: float, sl: float) -> GuardState:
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


def effective_arm_pct(state: GuardState) -> float:
    """Silahlanma eşiği (%): ATR biliniyorsa max(arm, ARM_ATR_MULT × ATR)."""
    arm = float(state.arm_profit_pct or 0)
    atr = float(state.atr_pct or 0)
    if atr > 0:
        return max(arm, ARM_ATR_MULT * atr)
    return arm


def effective_giveback_pct(state: GuardState, peak_gain_pct: float) -> float:
    """Geri çekilme eşiği (%): kâr ≥ TIGHTEN_AFTER_ATR × ATR ise sıkılaşır."""
    g = float(state.giveback_pct or 0)
    atr = float(state.atr_pct or 0)
    if atr > 0 and peak_gain_pct >= TIGHTEN_AFTER_ATR * atr:
        g = max(AUTO_GIVEBACK_MIN_PCT, g * TIGHTEN_FACTOR)
    return g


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
    peak_gain_pct = (state.peak_price - state.entry_price) / state.entry_price * 100
    if not state.armed:
        if peak_gain_pct >= effective_arm_pct(state):
            state.armed = True
        else:
            return None
    # Eşik: ATR tabanlı geri çekilme VEYA "kârın en fazla %60'ı geri verilir"
    # kuralı — hangisi DARSA o kullanılır (kâr küçükken tetik girişin altına düşmesin).
    trigger_atr = state.peak_price * (1 - effective_giveback_pct(state, peak_gain_pct) / 100.0)
    gain = state.peak_price - state.entry_price
    trigger_gain = state.peak_price - GIVEBACK_LOCK_RATIO * gain if gain > 0 else trigger_atr
    trigger_price = max(trigger_atr, trigger_gain)
    # Komisyon tabanı: yalnız tepe tabanın belirgin üstündeyken (aksi hâlde
    # elle verilen çok küçük arm eşiğinde anında tetik olurdu).
    floor = state.entry_price * (1 + BREAKEVEN_PCT / 100.0)
    if peak_gain_pct >= 2 * BREAKEVEN_PCT:
        trigger_price = max(trigger_price, floor)
    # Yalnız yukarı: ATR tazelenip genişlese de kilitlenen kâr geri verilmez.
    trigger_price = max(trigger_price, state.trigger_price or 0.0)
    state.trigger_price = trigger_price
    if px <= trigger_price:
        state.triggered_at = now
        return STATE_TRIGGER
    return None


def desired_stop_price(state: GuardState) -> float:
    """Borsadaki zarar-kes emrinin OLMASI GEREKEN seviyesi.

    Silahlanmadan önce: girişin %INITIAL_STOP_PCT altı (zarar sınırı).
    Silahlandıktan sonra: sunucu tetiğinin %STOP_BUFFER_PCT altı — sunucu
    çalışırken önce o satar; borsadaki emir yalnız sunucu yokken devreye girer.
    Seviye ASLA aşağı inmez.
    """
    base = state.entry_price * (1 - INITIAL_STOP_PCT / 100.0)
    if state.armed and state.trigger_price > 0:
        base = max(base, state.trigger_price * (1 - STOP_BUFFER_PCT / 100.0))
    return max(base, state.stop_price or 0.0)


def stop_move_target(state: GuardState, price: float, now: float | None = None) -> float | None:
    """Borsadaki stop (yeniden) kurulmalı mı? Kurulacak seviyeyi ya da None döner.

    Amend olmadığı için her taşıma iptal + yeni emirdir; bu yüzden yalnız
    (a) emir hiç yoksa ya da (b) seviye en az %STOP_STEP_PCT yükselecekse ve
    son denemeden STOP_MIN_INTERVAL_SEC geçtiyse taşınır. Seviye anlık fiyata
    çok yakınsa konmaz (borsa reddeder / hemen tetiklenir; sunucu tetiği yakındır).
    """
    now = float(now or time.time())
    if state.triggered_at is not None or state.entry_price <= 0 or not price or price <= 0:
        return None
    if state.stop_moved_at and (now - state.stop_moved_at) < STOP_MIN_INTERVAL_SEC:
        return None
    hedef = desired_stop_price(state)
    if hedef >= price * (1 - STOP_MIN_GAP_PCT / 100.0):
        return None
    if not state.stop_order_id:
        return hedef
    if state.stop_price > 0 and hedef >= state.stop_price * (1 + STOP_STEP_PCT / 100.0):
        return hedef
    return None


def atr_refresh_due(state: GuardState, now: float | None = None) -> bool:
    now = float(now or time.time())
    return state.triggered_at is None and (now - float(state.atr_updated_at or 0)) >= ATR_REFRESH_SEC


def apply_atr(state: GuardState, atr_pct: float | None, now: float | None = None) -> None:
    """Taze ATR'yi işle. Geri çekilme ATR kaynaklıysa o da yeniden türetilir."""
    state.atr_updated_at = float(now or time.time())
    try:
        atr = float(atr_pct or 0)
    except (TypeError, ValueError):
        atr = 0.0
    if atr <= 0:
        return
    state.atr_pct = atr
    if state.giveback_source in ("atr", "default"):
        state.giveback_pct = auto_giveback_pct(atr)
        state.giveback_source = "atr"


def backup_sell_needed(state: GuardState, price: float) -> bool:
    """Fiyat borsadaki stop'un belirgin altında → emir dolmamış olabilir; sunucu satsın."""
    return bool(state.stop_price > 0 and price > 0 and price <= state.stop_price * (1 - STOP_BACKUP_GAP_PCT / 100.0))


_PERSIST_FIELDS = (
    "user_id",
    "symbol",
    "asset",
    "entry_price",
    "giveback_pct",
    "arm_profit_pct",
    "peak_price",
    "armed",
    "trigger_price",
    "created_at",
    "giveback_source",
    "fallback_tp",
    "fallback_sl",
    "stop_order_id",
    "stop_price",
    "stop_moved_at",
    "atr_pct",
    "atr_updated_at",
)


def to_record(state: GuardState) -> dict:
    """Kalıcı kayıt (veritabanı). Tetiklenmiş koruma kaydedilmez."""
    return {k: getattr(state, k) for k in _PERSIST_FIELDS}


def restore(record: dict) -> GuardState | None:
    """Yeniden başlatma sonrası korumayı geri yükle (bellekte yoksa).

    Eski karar "yeniden başlayınca koruma DÜŞER" idi (bayat tepeyle sürpriz
    satış olmasın diye). Ama açılışta emirler iptal edildiği için bu, pozisyonu
    tamamen korumasız bırakıyordu. Artık geri yüklenir; tepe korunur ve kural
    ilk taze fiyatla yeniden değerlendirilir.
    """
    try:
        state = GuardState(**{k: record[k] for k in _PERSIST_FIELDS if k in record})
    except (TypeError, KeyError):
        return None
    if state.entry_price <= 0:
        return None
    state.restored = True
    key = _key(state.user_id, state.symbol)
    with _lock:
        if key in _states:
            return _states[key]
        _states[key] = state
    return state


def exit_metrics(row: dict) -> dict:
    """Tek çıkış kaydından ölçüm alanları (yüzde). Eksik veri → None."""

    def pct(a, b):
        try:
            a, b = float(a or 0), float(b or 0)
        except (TypeError, ValueError):
            return None
        return round((a - b) / b * 100.0, 3) if a > 0 and b > 0 else None

    entry = row.get("entry_price")
    price = row.get("fill_price") or row.get("decision_price")
    out = dict(row)
    out["peak_gain_pct"] = pct(row.get("peak_price"), entry)
    out["realized_gross_pct"] = pct(price, entry)  # komisyon HARİÇ
    gross = out["realized_gross_pct"]
    peak = out["peak_gain_pct"]
    out["captured_ratio"] = round(gross / peak, 3) if (gross is not None and peak and peak > 0) else None
    out["slippage_pct"] = pct(row.get("fill_price"), row.get("decision_price")) if row.get("fill_price") else None
    out["missed_after_exit_pct"] = pct(row.get("post_high_30m"), price)
    return out


def summarize_exits(rows: list[dict]) -> dict:
    """Ortalama yakalama oranı, kayma ve çıkış sonrası kaçan kâr."""
    ms = [exit_metrics(r) for r in rows or []]

    def avg(key):
        vals = [m[key] for m in ms if m.get(key) is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    return {
        "count": len(ms),
        "avg_peak_gain_pct": avg("peak_gain_pct"),
        "avg_realized_gross_pct": avg("realized_gross_pct"),
        "avg_captured_ratio": avg("captured_ratio"),
        "avg_slippage_pct": avg("slippage_pct"),
        "avg_missed_after_exit_pct": avg("missed_after_exit_pct"),
    }


def reset_for_tests() -> None:
    with _lock:
        _states.clear()
