"""Çıkış sinyali motoru — sembol bazlı kalibrasyon + karar + kayıt + kuyruk.

AKIŞ (kullanıcı isteği 2026-12-01):
  1. Gerçek Binance TR hesabında bir sembolde pozisyon açılır.
  2. Bu modül `enqueue_backfill()` ile **eksik HFT verisini** kuyruğa yazar.
  3. Sahadaki işçi (`scripts/hft_worker.py`) kuyruğu işler: saatlik parquet
     indirir, dakikalık sürücüleri DB'ye yazar, BİTİNCE otomatik kalibrasyon
     koşar ve `exit_calibration_profiles` tablosuna sembol profilini yazar.
  4. `exit_signal_loop` (main.py) her pozisyon için kararı üretir, `exit_signal_log`
     tablosuna kaydeder; panel bu kayıtları yukarı akan pencerede gösterir.
  5. Sonradan bu kayıtlar, kararların ne kadar isabetli olduğunu ölçmek için
     kullanılır (`scripts/exit_signal_review.py`).

KARAR KURALI (ölçülmüş — bkz. `app/data/exit_calibration.json` doc):
  * Fiyat geri çekilmesi ANA tetik: tepe − 0,5×ATR(1m) → ÇIK adayı.
  * Sürücüler (sembole göre kalibre) **doğrulama** katmanı: kaç tanesi bozuk.
  * Sürücü listesi boşsa (EULTRY/NILTRY ölçümü: J≈0) karar SADECE fiyatla verilir.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.env_num import env_num

logger = logging.getLogger("scalper.exit_signals")

DDL = """
create table if not exists exit_calibration_profiles (
    symbol       text primary key,
    drivers      jsonb not null default '[]'::jsonb,
    n_tops       integer,
    "window"     text,   -- Postgres: window rezerve kelime, tirnak zorunlu
    note         text,
    source       text default 'hft',
    behavior     jsonb,
    updated_at   timestamptz default now()
);
alter table exit_calibration_profiles add column if not exists behavior jsonb;

create table if not exists hft_backfill_queue (
    id           bigserial primary key,
    symbol       text not null,
    hours_from   timestamptz not null,
    hours_to     timestamptz not null,
    status       text not null default 'queued',   -- queued|running|done|error
    attempts     integer not null default 0,
    detail       text,
    created_at   timestamptz default now(),
    updated_at   timestamptz default now()
);
create index if not exists hft_backfill_queue_status_idx on hft_backfill_queue (status, created_at);
create unique index if not exists hft_backfill_queue_active_idx
    on hft_backfill_queue (symbol) where status in ('queued', 'running');

create table if not exists exit_signal_log (
    id              bigserial primary key,
    user_id         integer,
    symbol          text not null,
    ts              timestamptz not null default now(),
    price           double precision,
    entry_price     double precision,
    peak_price      double precision,
    pnl_pct         double precision,
    dd_pct          double precision,
    atr_pct         double precision,
    depth_imbalance double precision,
    cvd             double precision,
    buy_ratio       double precision,
    big_net         double precision,
    global_tbr      double precision,
    futures_bsr     double precision,
    upper_wick_ratio double precision,
    score           integer,
    need            integer,
    drivers_detail  text,
    decision        text,
    reason          text,
    mode            text,
    profile_source  text,
    followup_price  double precision,
    followup_pct    double precision,
    outcome         text
);
alter table exit_signal_log add column if not exists global_tbr double precision;
alter table exit_signal_log add column if not exists futures_bsr double precision;
alter table exit_signal_log add column if not exists upper_wick_ratio double precision;
create index if not exists exit_signal_log_sym_idx on exit_signal_log (symbol, ts desc);
create index if not exists exit_signal_log_ts_idx on exit_signal_log (ts desc);
"""

PROFILE_PATH = Path(__file__).resolve().parent / "data" / "exit_calibration.json"
DEFAULT_PROFILE = {"drivers": [{"name": "depth_imbalance", "threshold": -0.10, "j": 0.323}], "source": "default"}


# ---------------------------------------------------------------------------
# Saf karar fonksiyonu (test edilebilir, I/O yok)
# ---------------------------------------------------------------------------
@dataclass
class Snapshot:
    """Karar için gereken tek anlık görüntü."""

    price: float
    entry_price: float | None = None
    peak_price: float | None = None
    atr_pct: float = 0.0  # 1m ATR, YÜZDE
    depth_imbalance: float | None = None
    cvd: float | None = None
    buy_ratio: float | None = None
    big_net: float | None = None
    stall: bool = False
    global_tbr: float | None = None
    futures_bsr: float | None = None
    upper_wick_ratio: float | None = None


def _driver_values(s: Snapshot) -> dict[str, float | None]:
    return {
        "depth_imbalance": s.depth_imbalance,
        "cvd": s.cvd,
        "buy_ratio": s.buy_ratio,
        "big_net": s.big_net,
    }


#: SERT geri çekilme eşiği (%). Bu seviyede sürücü onayı BEKLENMEZ — düşüş o
#: kadar büyükse çıkılır. ÖLÇÜM: tepe sonrası 15 dk'da medyan geri verme 4,76
#: puan (MFE'nin %128'i) → %5, "normal gürültü"nün belirgin üstünde.
#: CANLI ÖRNEK (2026-12-01, TRUMP): fiyat 54,30 → 46,95 (**-%12,68**) iken kural
#: "TUT (sürücü sağlam)" diyordu; sürücü onayı olmadığı için çıkış hiç tetiklenmedi.
EXIT_SIGNAL_HARD_RETREAT_PCT = env_num("EXIT_SIGNAL_HARD_RETREAT_PCT", 5.0)


def decide(s: Snapshot, profile: dict, min_retreat_pct: float | None = None) -> dict:
    """Karar üret: **yalnız TUT veya CIK** (kullanıcı kararı 2026-12-01).

    KISMI (yarısını sat) kaldırıldı — kullanıcı iki durumlu karar istiyor.

    GÜRÜLTÜ KORUMASI (ölçüldü, NILTRY son 100 dk):
      * Eski kural (0,5×ATR anında) → **18 karar değişimi**
      * min %0,8 geri çekilme + ısrar + kilit → **1 karar değişimi**
    Bu yüzden:
      eşik    = max(0,5×ATR(1m), taban)   (taban: çağıran ≥ ölçülen, vars. %1,2)
      CIK     = eşik aşıldı VE sürücüler onaylıyor
      CIK     = eşiğin 1,5 katı aşıldı VE en az 1 sürücü bozuk (güçlü düşüş)
      sürücü yoksa (EULTRY/NILTRY): eşik aşıldı → CIK (yalnız fiyat)
    Israr (2 tur) ve kilit (yeni tepeye kadar) çağıranda tutulur (main loop).
    """
    drivers = profile.get("drivers") or []
    vals = _driver_values(s)
    broken: list[str] = []
    for dr in drivers:
        v = vals.get(dr.get("name"))
        if v is None:
            continue
        if float(v) < float(dr.get("threshold", 0)):
            broken.append(f"{dr['name']}<{dr.get('threshold')}")
    need = 0 if not drivers else max(1, (len(drivers) + 1) // 2)

    peak = s.peak_price or s.price
    dd = max(0.0, peak - s.price)
    dd_pct = (dd / s.price * 100) if s.price else 0.0
    # Taban geri çekilme eşiği — öncelik sırası:
    #   1) çağıranın açık parametresi  2) sembolün ölçülmüş davranışı
    #   3) `exit_edge=False` ise yükseltilmiş taban  4) varsayılan %0,8
    behavior = profile.get("behavior") or {}
    prof_floor = profile.get("min_retreat_pct")
    # 2026-12-01 ÖLÇÜM (382 olay / 10 sembol / 14 gün, reports/cvd_support.md):
    # geri çekilme eşiği %0.8 → Youden J 0.000 (tepe yakalama %100, YANLIŞ ALARM
    # %100) · %1.0 → +0.401 · %1.2 → +0.531 · %1.4 → +0.561. Varsayılan %1.2.
    #
    # KUSUR DÜZELTMESİ: eskiden `min_retreat_pct` verildiğinde sembolün ÖLÇÜLMÜŞ
    # eşiği tamamen EZİLİYORDU. Canlı döngü her zaman 0.8 gönderdiği için
    # `exit_edge=False → eşik 2.5` kuralı hiç uygulanmıyordu. Artık açık
    # parametre TABAN'dır; sembolün ölçümü ve kenar-yok kuralı onun ÜSTÜNE çıkar.
    no_edge = behavior.get("exit_edge") is False
    olculen = float(prof_floor or 0.0)
    if no_edge:
        olculen = max(2.5, float(behavior.get("best_retreat_pct") or 0) * 2)
    if min_retreat_pct is not None and float(min_retreat_pct) > 0:
        floor_pct = max(float(min_retreat_pct), olculen)
    elif olculen > 0:
        floor_pct = olculen
    else:
        floor_pct = 1.2
    thr_pct = max(0.5 * float(s.atr_pct or 0.0), floor_pct)
    if s.upper_wick_ratio is not None and s.upper_wick_ratio >= 0.55 and dd_pct >= thr_pct * 0.7:
        broken.append(f"üstten satış fitili (%{s.upper_wick_ratio * 100:.0f})")
    strong = dd_pct >= thr_pct * 1.5
    confirmed = dd_pct >= thr_pct and len(broken) >= need
    detail = ", ".join(broken) if broken else "sürücü sağlam"

    # SERT GERİ ÇEKİLME: sürücü onayı aranmaz (sürücü "sağlam" görünse bile).
    if EXIT_SIGNAL_HARD_RETREAT_PCT > 0 and dd_pct >= EXIT_SIGNAL_HARD_RETREAT_PCT:
        return {
            "decision": "CIK",
            "score": len(broken),
            "need": need,
            "reason": (
                f"SERT geri çekilme %{dd_pct:.2f} ≥ %{EXIT_SIGNAL_HARD_RETREAT_PCT:.1f} "
                f"(sürücü onayı beklenmez · {detail})"
            ),
            "drivers": broken,
            "dd_pct": dd_pct,
            "thr_pct": thr_pct,
        }

    # C2_RUNNER_12PCT başabaş kâr koruması + Global/Vadeli tükenişi
    peak_ret_pct = ((peak - s.entry_price) / s.entry_price * 100.0) if (s.entry_price and s.entry_price > 0) else 0.0
    if s.entry_price and s.entry_price > 0 and peak_ret_pct >= 1.5:
        if s.price <= s.entry_price * 1.0015:
            return {
                "decision": "CIK",
                "score": max(len(broken), 1),
                "need": need,
                "reason": (
                    f"başabaş kâr koruması (tepe +%{peak_ret_pct:.2f} sonrası "
                    f"maliyet {s.entry_price:.4g} sınırına dönüş)"
                ),
                "drivers": broken,
                "dd_pct": dd_pct,
                "thr_pct": thr_pct,
            }
        if dd_pct >= max(1.2, thr_pct * 0.9):
            fut_weak = s.futures_bsr is not None and s.futures_bsr < 0.80
            glob_weak = s.global_tbr is None or s.global_tbr < 0.45
            deep_glob_exhaust = s.global_tbr is not None and s.global_tbr < 0.35
            if (fut_weak and glob_weak) or deep_glob_exhaust:
                ex_parts = []
                if fut_weak:
                    ex_parts.append(f"Vadeli Alıcı {s.futures_bsr:.2f}× (<0.80)")
                if s.global_tbr is not None and (s.global_tbr < 0.45 or deep_glob_exhaust):
                    ex_parts.append(f"Global Alım %{s.global_tbr * 100:.0f}")
                return {
                    "decision": "CIK",
                    "score": max(len(broken), 1),
                    "need": need,
                    "reason": f"Global/Vadeli alıcı bitti ({', '.join(ex_parts)} · geri çekilme %{dd_pct:.2f}) — kâr koruma çıkışı",
                    "drivers": broken,
                    "dd_pct": dd_pct,
                    "thr_pct": thr_pct,
                }

    # Global/Vadeli alıcılar güçlüyse ve düşüş sert eşikte değilse TR'deki lokal kâr satışında erken çıkışı frenle
    global_strong = (s.global_tbr is not None and s.global_tbr >= 0.60) or (
        s.futures_bsr is not None and s.futures_bsr >= 1.20
    )

    if not drivers:
        if dd_pct >= thr_pct:
            if global_strong and not strong:
                g_note = (
                    f"Global Alım %{s.global_tbr * 100:.0f}"
                    if s.global_tbr is not None
                    else f"Vadeli Alıcı {s.futures_bsr:.2f}×"
                )
                return {
                    "decision": "TUT",
                    "score": 0,
                    "need": 0,
                    "reason": f"TR geri çekildi (%{dd_pct:.2f}) ama {g_note} güçlü — erken çıkış engellendi",
                    "drivers": [],
                    "dd_pct": dd_pct,
                    "thr_pct": thr_pct,
                }
            return {
                "decision": "CIK",
                "score": 0,
                "need": 0,
                "reason": f"geri çekilme %{dd_pct:.2f} ≥ eşik %{thr_pct:.2f} (yalnız fiyat)",
                "drivers": [],
                "dd_pct": dd_pct,
                "thr_pct": thr_pct,
            }
        return {
            "decision": "TUT",
            "score": 0,
            "need": 0,
            "reason": f"geri çekilme %{dd_pct:.2f} < eşik %{thr_pct:.2f}",
            "drivers": [],
            "dd_pct": dd_pct,
            "thr_pct": thr_pct,
        }

    if confirmed:
        if global_strong and not strong:
            g_note = (
                f"Global Alım %{s.global_tbr * 100:.0f}"
                if s.global_tbr is not None
                else f"Vadeli Alıcı {s.futures_bsr:.2f}×"
            )
            return {
                "decision": "TUT",
                "score": len(broken),
                "need": need,
                "reason": f"TR geri çekildi (%{dd_pct:.2f}) ama {g_note} güçlü — erken çıkış engellendi",
                "drivers": broken,
                "dd_pct": dd_pct,
                "thr_pct": thr_pct,
            }
        return {
            "decision": "CIK",
            "score": len(broken),
            "need": need,
            "reason": f"geri çekilme %{dd_pct:.2f} + {len(broken)}/{need} sürücü bozuk ({detail})",
            "drivers": broken,
            "dd_pct": dd_pct,
            "thr_pct": thr_pct,
        }
    if strong and len(broken) >= 1:
        return {
            "decision": "CIK",
            "score": len(broken),
            "need": need,
            "reason": f"güçlü geri çekilme %{dd_pct:.2f} + {detail}",
            "drivers": broken,
            "dd_pct": dd_pct,
            "thr_pct": thr_pct,
        }
    return {
        "decision": "TUT",
        "score": len(broken),
        "need": need,
        "reason": (
            f"eşik altı (geri çekilme %{dd_pct:.2f} / eşik %{thr_pct:.2f})"
            if dd_pct < thr_pct
            else f"geri çekilme var ama sürücü onayı yok ({detail})"
        ),
        "drivers": broken,
        "dd_pct": dd_pct,
        "thr_pct": thr_pct,
    }


def apply_persistence(
    res: dict,
    st: dict,
    peak: float,
    now: float,
    *,
    persist_turns: int = 2,
    persist_sec: float = 30.0,
    miss_tol_sec: float = 6.0,
) -> dict:
    """Israr + kilit durum makinesi (saf; `st` çağıranın sakladığı sözlük).

    2026-12-02 (kullanıcı: "Binance TR sayfasındakini de düzelt"). İki kusur:
      * Israr yalnız TUR sayıyordu. Ölçüm 15 sn'lik turla yapıldı (2 tur = 30 sn);
        döngü 5 sn'ye inince 2 tur = 10 sn oldu → ölçülen gürültü filtresi
        sessizce 3 kat gevşedi. Artık TUR + SÜRE birlikte aranır
        (scripts/live_exit_check.py ile aynı kural).
      * Süre aranınca tek turluk sürücü sıçraması ısrarı sıfırlamasın: tetik
        `miss_tol_sec`'ten kısa süre kaybolursa pencere korunur.
    Kilit OTURUM TEPESİNE kurulur; fiyat yeni tepe yapana kadar karar CIK kalır.
    """
    latch = st.get("latch")
    if latch is not None:
        if peak > latch:
            st.clear()
            return dict(res, decision="TUT", reason="yeni tepe geldi, kilit açıldı")
        dd_now = float(res.get("dd_pct") or 0.0)
        thr_now = float(res.get("thr_pct") or 0.0)
        if res.get("decision") == "TUT" and thr_now > 0 and dd_now <= thr_now * 0.5:
            st.setdefault("recover_ts", now)
            st["recover_hits"] = int(st.get("recover_hits") or 0) + 1
            if st["recover_hits"] >= 3 and (now - float(st["recover_ts"])) >= 15.0:
                st.clear()
                return dict(res, decision="TUT", reason="fiyat tepeye yakın toparladı, kilit açıldı")
        else:
            st.pop("recover_ts", None)
            st.pop("recover_hits", None)
        return dict(res, decision="CIK", reason=f"kilitli: {res.get('reason')}")
    if res.get("decision") == "CIK":
        st["streak"] = int(st.get("streak") or 0) + 1
        st.setdefault("first_ts", now)
        st["last_hit"] = now
        sure = now - st["first_ts"]
        if st["streak"] >= persist_turns and sure >= persist_sec:
            st["latch"] = peak
            return dict(res, reason=f"ısrar tamam: {res.get('reason')}")
        return dict(
            res,
            decision="TUT",
            reason=(
                f"ısrar bekleniyor ({min(st['streak'], persist_turns)}/{persist_turns} tur"
                f" · {sure:.0f}/{persist_sec:.0f} sn)"
            ),
        )
    if st.get("first_ts") is not None and (now - float(st.get("last_hit") or 0.0)) <= miss_tol_sec:
        sure = now - st["first_ts"]
        return dict(res, reason=f"ısrar sürüyor, tetik bu tur yok ({sure:.0f}/{persist_sec:.0f} sn)")
    st.clear()
    return res


def next_level_note(res: dict, peak: float) -> str:
    """Kararın yanına yazılacak SIRADAKİ fiyat seviyesi (panel için).

    Eşik altında → eşik fiyatı; eşik aşıldı ama sürücü onaylamıyor → sert çıkış
    fiyatı. Kural geri çekilmeyi şimdiki fiyata böler: p ≤ tepe/(1+eşik).
    """
    thr = float(res.get("thr_pct") or 0.0)
    dd = float(res.get("dd_pct") or 0.0)
    if not peak or thr <= 0 or res.get("decision") != "TUT":
        return ""
    if dd < thr:
        return f"eşik fiyatı {peak / (1 + thr / 100):.6g}"
    if EXIT_SIGNAL_HARD_RETREAT_PCT > 0:
        return f"sert çıkış {peak / (1 + EXIT_SIGNAL_HARD_RETREAT_PCT / 100):.6g}"
    return ""


# ---------------------------------------------------------------------------
# Profil deposu: DB önce, sonra JSON dosyası, sonra varsayılan
# ---------------------------------------------------------------------------
def _file_profiles() -> dict:
    try:
        return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def profile_from_file(symbol: str) -> dict:
    data = _file_profiles()
    prof = data.get(symbol.upper()) or data.get("default") or {}
    return {
        "drivers": prof.get("drivers", []),
        "n_tops": prof.get("n_tops"),
        "window": prof.get("window"),
        "source": "file",
    }


async def load_profile(symbol: str, conn_factory=None) -> dict:
    """Sembol profili: DB → JSON dosyası → varsayılan."""
    symbol = symbol.upper()
    try:
        if conn_factory is not None:
            row = conn_factory(symbol)
            if row:
                behavior = row[4] if len(row) > 4 else None
                prof = {
                    "drivers": row[0] or [],
                    "n_tops": row[1],
                    "window": row[2],
                    "note": row[3],
                    "source": "db",
                    "behavior": behavior,
                }
                if isinstance(behavior, dict) and behavior.get("best_retreat_pct"):
                    prof["min_retreat_pct"] = float(behavior["best_retreat_pct"])
                return prof
    except Exception as exc:  # DB yoksa dosyaya düş
        logger.debug("profil DB okunamadı (%s): %s", symbol, exc)
    prof = profile_from_file(symbol)
    if prof.get("drivers") or prof.get("n_tops"):
        return prof
    return dict(DEFAULT_PROFILE)


# ---------------------------------------------------------------------------
# Kuyruk yardımcıları (saf mantık — DB erişimi çağıranda)
# ---------------------------------------------------------------------------
def should_enqueue(coverage_minutes: int, window_minutes: int, already_active: bool) -> bool:
    """Eksik veri varsa ve aynı sembol için aktif iş yoksa kuyruğa ekle."""
    if already_active:
        return False
    if window_minutes <= 0:
        return False
    return coverage_minutes < int(window_minutes * 0.8)


def queue_window(entry_ts: float, now_ts: float | None = None, pre_hours: float = 2.0) -> tuple[float, float]:
    """Taranacak saat aralığı: girişten `pre_hours` önce → şimdi."""
    now_ts = now_ts or time.time()
    start = min(entry_ts, now_ts) - pre_hours * 3600
    return (start, max(now_ts, entry_ts))


def should_replace_profile(old: dict | None, new: dict) -> bool:
    """Yeni kalibrasyon mevcut profilin yerine geçmeli mi?

    KORUMA (2026-12-01, canlı testte görüldü): 15 günlük kısa pencere kalibrasyonu
    (12 tepe, sürücü bulunamadı) 57 günlük iyi profili (defter −0,10 · J +0,32)
    EZMEMELİ. Kural:
      * mevcut yoksa → yaz
      * yeni sürücü YOK, mevcut sürücü VAR → yazma
      * yeni belirgin olarak daha fazla tepe görürse (×1,2) → yaz
      * mevcut sürücüsüz, yeni sürücülü → yaz
    """
    if not old:
        return True
    old_drivers = old.get("drivers") or []
    new_drivers = new.get("drivers") or []
    old_n = int(old.get("n_tops") or 0)
    new_n = int(new.get("n_tops") or 0)
    # Belirgin daha büyük örneklem her zaman kazanır: 60 tepede sürücü bulunamadıysa
    # bu, 31 tepelik "sürücü var" sonucundan daha güçlü kanıttır (yalnız fiyat).
    if new_n >= old_n * 1.2:
        return True
    if not new_drivers and old_drivers:
        return False
    return bool(new_drivers) and not old_drivers


# ---------------------------------------------------------------------------
# Değerlendirme: karar isabeti (sonradan)
# ---------------------------------------------------------------------------
def score_outcome(decision: str, price: float, followup_price: float | None, threshold_pct: float = 0.3) -> str:
    """Kaydın sonucu: CIK/KISMI kararı doğru muydu?

    `dogru`  : karar sonrası fiyat `threshold_pct`'ten fazla düştü (kâr korundu)
    `erken`  : fiyat aynı eşikten fazla YÜKSELDİ (erken çıkmışız)
    `notr`   : oynaklık eşiğin altında
    `-`      : takip fiyatı henüz yok (TUT kararları için sonuç ölçülmez)
    """
    if followup_price is None or not price:
        return "-"
    chg = (followup_price / price - 1) * 100
    if decision == "TUT":
        return "tut_dogru" if chg > -threshold_pct else "tut_gec"
    if chg <= -threshold_pct:
        return "dogru"
    if chg >= threshold_pct:
        return "erken"
    return "notr"
