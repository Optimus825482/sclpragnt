"""Yükseliş sinyalleri (R1, 2026-09-14) — MACD MONITOR'ün kanıtlanmış öncüleri
radara taşınır.

NEDEN: `monitoring/page.tsx` "YÜKSELİŞ EĞİLİMİ ADAYLARI" panelini istemci
tarafında `/api/macd-monitor` yanıtından türetiyordu → sunucuda tespit yok,
bildirim yok, kanıt/ölçüm yok. Bu modül tespiti sunucuya taşır.

KANIT (macd_monitor.py:152-167; outputs/erken_oncu_replay_kanit.md):
  * `approach`      → OOS lift −0.082 (isabet 0.33) → kapıda YOK, tanımlayıcı.
  * `m1_breakout`   → OOS lift −0.094 (isabet 0.40) → kapıda YOK, tanımlayıcı.
  * `dip` tek başına→ 0.76-0.86× (baseline ALTI) → negatif EV.
  * `dip` + 20-bar zirveye ≤1.5 ATR yakınlık → **1.47-1.67× lift (n≈16k)**.
Bu yüzden AKTİVE EDİLEN tek reçete BİRLEŞİK kapıdır: `pre.dip` (snapshot'ta
`_dip_gate(turn, gap)` uygulanmış halde gelir → dip-turn AND yakınlık).

MİMARİ: `macd_monitor.py` DEĞİŞTİRİLMEZ (referans implementasyon). Tek doğruluk
kaynağı onun snapshot'ıdır; formül KOPYALANMAZ, okunur. `macd_monitor` bu modülü
import etmez → döngü (cycle) yok.
"""
from __future__ import annotations

import logging
import os
import time

from app.config import config
from app.routers import macd_monitor as _macd

logger = logging.getLogger("scalper.rising")

KIND_EARLY = "erken"          # dip + yakınlık (kırılım ÖNCESİ, asıl MACD gücü)
KIND_STRENGTH = "yukselis"    # güç + yeşil TF uyumu (mevcut panelin sunucuya taşınmış hali)
KIND_KDJ = "kdj_dip"          # KDJ Osilatörü (#114) Spot Altcoin Aşırı Satım Dip Dönüşü (J <= 15)
KIND_SUPERTREND = "supertrend" # SuperTrend (WinRate/Sharpe iddiaları doğrulanmamış)
KIND_EMA_BOUNCE = "ema_bounce" # EMA 50 Pullback Bounce (WinRate/Sharpe iddiaları doğrulanmamış)

# --- Histerezis durumu (MACD'nin `_early_alerted_at` / `pre_key` deseni) -----
# symbol → son ateşlenen öncü kümesi. Yalnız 0→1 KENARINDA veya kümeye YENİ
# öncü eklendiğinde yeniden ateşlenir; aynı kümenin sürmesi alarm yorgunluğu yapar.
_rising_last_key: dict[str, tuple] = {}
# symbol → son ateşleme zamanı (monotonik saat; duvar saati adımlarına dayanıklı).
_rising_alerted_at: dict[str, float] = {}
_stale_warned = False

# --- ERKEN izleme kaydı: push gönderilmez, öncelikli tarama listesidir -----------
# KIND_EARLY sinyali tespit edildiğinde güncellenir. Buradan YÜKSELİŞ sinyali
# için boost / öncelikli bildirim kuyruğuna girme kararı alınır.
# yapı: symbol → {"detected_at": wall_time, "score": float, "proximity": float|None}
_early_watch: dict[str, dict] = {}
# symbol → son push edilen bildirim snapshot'ı (YÜKSELİŞ update kontrolü için)
# yapı: symbol → {"detected_at": float, "score": float, "target_pct": float, "price": float}
_last_fired_detail: dict[str, dict] = {}


def reset_state_for_tests() -> None:
    """Test izolasyonu: modül durumunu sıfırla (üretimde çağrılmaz)."""
    global _stale_warned
    _rising_last_key.clear()
    _rising_alerted_at.clear()
    _early_watch.clear()
    _last_fired_detail.clear()
    _stale_warned = False


# ---------------------------------------------------------------------------
# Snapshot sağlığı
# ---------------------------------------------------------------------------
def snapshot_age_sec(now: float | None = None) -> float | None:
    """MACD snapshot'ının yaşı (sn). `generated_at` yoksa None."""
    generated = float((_macd._SNAPSHOT or {}).get("generated_at") or 0.0)
    if generated <= 0:
        return None
    return max(0.0, (now if now is not None else time.time()) - generated)


def rising_is_stale(now: float | None = None) -> bool:
    """Snapshot bayat/bomboş mu? True → tarama SESSİZCE atlanır.

    MACD döngüsü kapalı ya da çökmüşse `_SNAPSHOT` boş/eski kalır; bu durumda
    yükseliş sinyali ÜRETMEMEK gerekir (uydurma sinyal = yanlış bildirim).
    """
    global _stale_warned
    age = snapshot_age_sec(now)
    limit = float(getattr(config, "RISING_SNAPSHOT_MAX_AGE_SEC", 120) or 120)
    stale = age is None or age > limit
    if stale and not _stale_warned:
        _stale_warned = True
        logger.warning(
            "Yükseliş taraması atlandı: MACD snapshot yok/bayat (yaş=%s sn, limit=%.0f sn). "
            "MACD MONITOR döngüsü çalışıyor mu?", "—" if age is None else f"{age:.0f}", limit)
    elif not stale and _stale_warned:
        _stale_warned = False  # snapshot geri geldi → sonraki bayatlıkta yeniden uyar
    return stale


def green_count(row: dict) -> int:
    """Yeşil (hist>0) zaman dilimi sayısı — snapshot `tfs` hücrelerinden.

    İstemci `extractRisingCandidates` ile AYNI hesap (her TF'te `cell.green`),
    ama artık sunucuda: tek doğruluk kaynağı.
    """
    tfs = row.get("tfs") or {}
    count = 0
    for tf in _macd.TF_LIST:
        cell = tfs.get(tf)
        if cell and bool(cell.get("green")):
            count += 1
    return count


# ---------------------------------------------------------------------------
# Saf kararlar (unit-test edilebilir)
# ---------------------------------------------------------------------------
def strength_qualifies(strength, green, raw=None, row: dict | None = None) -> bool:
    """YÜKSELİŞ sınıfı eşiği: GÜÇ ≥ RISING_MIN_STRENGTH VE yeşil ≥ RISING_MIN_GREEN.

    H-02: Evren-içi min-max normalizasyonu, evrene yeni bir coin girdiğinde veya
    çıktığında diğer sembollerin skorunu yapay olarak yukarı ya da aşağı kaydırır.
    Bu nedenle hem standart (9.8 / 5) eşik hem de kararlı mutlak ham eşik
    (raw >= RISING_MIN_RAW_SCORE) desteklenir; ikisinden biri geçerli ve yeşil TF
    yeterli ise sembol yükseliş adayı olarak nitelenir.
    """
    try:
        if green is None or int(green) < int(config.RISING_MIN_GREEN):
            return False

        # 1. Standart bağıl eşik (geriye dönük test uyumlu)
        if strength is not None and float(strength) >= float(config.RISING_MIN_STRENGTH):
            return True

        # 2. Mutlak ham skor eşiği (H-02 kararlı yükseliş koruması)
        raw_score = raw
        if raw_score is None and row and isinstance(row, dict):
            raw_score = row.get("raw") or row.get("raw_score")
        if raw_score is not None:
            min_raw = float(getattr(config, "RISING_MIN_RAW_SCORE", 25.0))
            if float(raw_score) >= min_raw:
                return True

        return False
    except (TypeError, ValueError):
        return False


def rising_edge_trigger(prev_key, cur_key, first_observation: bool = False) -> bool:
    """Yeniden ateşleme kenarı — `macd_monitor._early_trigger` ile aynı mantık.

    * `first_observation` (satırda önceki küme yok: süreç yeni başladı / sembol
      evrene yeni girdi) → **sessiz ARM**, tetik YOK. Aksi halde her restart'ta
      aynı saniyede toplu bildirim üretilirdi.
    * Öncü yoktu, şimdi var (0→1) → tetik.
    * Kümeye YENİ bir öncü/etiket eklendi → tetik (bilgi gerçekten yeni).
    * Aynı kümenin sürmesi → tetik YOK.
    """
    if first_observation:
        return False
    if not cur_key:
        return False
    if not prev_key:
        return True
    return bool(set(cur_key) - set(prev_key or ()))


def cooldown_active(symbol: str, now: float) -> bool:
    """Sembol cooldown'ı dolmadı mı? (`RISING_COOLDOWN_SEC`)"""
    last = _rising_alerted_at.get(symbol)
    if last is None:
        return False
    return (now - last) < float(getattr(config, "RISING_COOLDOWN_SEC", 1800) or 0)


def last_key(symbol: str) -> tuple | None:
    """Sembolün son GÖRÜLEN öncü kümesi (yoksa None → ilk gözlem)."""
    return _rising_last_key.get(str(symbol or ""))


def observe(candidate: dict) -> None:
    """Öncü kümesini COOLDOWN BAŞLATMADAN kaydet (sessiz arm).

    İlk gözlemde (süreç yeni başladı / sembol evrene yeni girdi) kullanılır:
    her restart'ta aynı saniyede toplu bildirim üretilmesini engeller ama
    sinyalin "görülmüş" sayılmasını sağlar.
    """
    symbol = str(candidate.get("symbol") or "")
    key = signal_key(candidate)
    if symbol and key:
        _rising_last_key[symbol] = key


def advance_key(candidate: dict) -> None:
    """Histerezis anahtarını COOLDOWN BAŞLATMADAN ilerlet.

    Cooldown aktifken anahtar değiştiğinde çağrılır: `_rising_last_key`
    güncellenir ama `_rising_alerted_at` dokunulmaz. Bu olmadan sembol
    anahtarı mark_fired'ın yazdığı konumda kalır → anahtar eski konuma
    döndüğünde histerezis tekrar geçilir → her sinyal osilaston kanıt
    tablosuna yeni kayıt düşer (JUPTRY/AVAXTRY/NILTRY tekrar fırtınası).
    """
    symbol = str(candidate.get("symbol") or "")
    key = signal_key(candidate)
    if symbol and key:
        _rising_last_key[symbol] = key


def should_fire(candidate: dict, now: float) -> bool:
    """Aday YENİ bilgi taşıyor mu? (histerezis + cooldown)"""
    symbol = str(candidate.get("symbol") or "")
    key = signal_key(candidate)
    if not key:
        return False
    prev = _rising_last_key.get(symbol)
    if cooldown_active(symbol, now):
        return False
    return rising_edge_trigger(prev, key, first_observation=(prev is None))


def mark_fired(candidate: dict, now: float) -> None:
    """Ateşlenen sinyalin durumunu kaydet (cooldown + son küme)."""
    symbol = str(candidate.get("symbol") or "")
    _rising_last_key[symbol] = signal_key(candidate)
    _rising_alerted_at[symbol] = now


def register_early_watch(candidate: dict) -> None:
    """ERKEN sinyali öncelik izleme kaydına ekle (push üretmez).

    KIND_EARLY tespit edildiğinde çağrılır. Bu kayıt:
    - Sonraki YÜKSELİŞ sinyalinin daha hızlı tetiklenmesini sağlar (öncelik skoru).
    - `is_early_watch(symbol)` ile sorgulanabilir: "bu sembol zaten erken uyarıda".
    - 30 dakika sonra bayat sayılır (cooldown süresine hizalı).
    """
    symbol = str(candidate.get("symbol") or "")
    if not symbol:
        return
    signals = candidate.get("signals") or {}
    _early_watch[symbol] = {
        "detected_at": time.time(),
        "score": float(candidate.get("score") or 0.0),
        "proximity": signals.get("proximity"),
        "kind": str(candidate.get("kind") or "erken"),
    }
    # Bellek sınırı: 300 sembol yeterli
    if len(_early_watch) > 300:
        oldest = sorted(_early_watch, key=lambda s: _early_watch[s].get("detected_at", 0))
        for s in oldest[:50]:
            _early_watch.pop(s, None)


def is_early_watch(symbol: str, max_age_sec: float = 1800.0) -> dict | None:
    """Sembol aktif ERKEN izlemede mi? (bayat değilse kayıt döner, yoksa None)"""
    entry = _early_watch.get(str(symbol or ""))
    if entry is None:
        return None
    age = time.time() - float(entry.get("detected_at") or 0)
    return entry if age < max_age_sec else None


def get_early_watch_symbols() -> dict:
    """Aktif (bayat olmayan) tüm ERKEN izleme kayıtlarını döner."""
    now = time.time()
    return {s: e for s, e in _early_watch.items()
            if now - float(e.get("detected_at") or 0) < 1800.0}


def record_fired_detail(candidate: dict, price: float) -> None:
    """Son push edilen YÜKSELİŞ bildirimi ayrıntısını kaydet (UPDATE kontrolü için)."""
    symbol = str(candidate.get("symbol") or "")
    if not symbol:
        return
    _last_fired_detail[symbol] = {
        "detected_at": time.time(),
        "score": float(candidate.get("score") or 0.0),
        "target_pct": float(candidate.get("target_pct") or 0.0),
        "price": float(price or 0.0),
    }
    if len(_last_fired_detail) > 500:
        oldest = sorted(_last_fired_detail,
                        key=lambda s: _last_fired_detail[s].get("detected_at", 0))
        for s in oldest[:100]:
            _last_fired_detail.pop(s, None)


def get_last_fired_detail(symbol: str) -> dict | None:
    """Sembolün son push edilen bildirim ayrıntısını döner."""
    return _last_fired_detail.get(str(symbol or ""))


def changed_since_last_fire(candidate: dict, price: float,
                             min_target_change_pct: float = 0.5,
                             min_score_change: float = 15.0,
                             min_update_interval_sec: float = 300.0) -> dict | None:
    """Son bildirime göre anlamlı değişim var mı? (UPDATE kararı)

    Spam ve Flood Koruması (2026-09-21):
    - Son bildirimden bu yana en az `min_update_interval_sec` (5 dk) geçmelidir.
    - Sadece anlamlı yukarı yönlü güçlenme (score_delta >= 15.0) veya hedef artışı (target_delta >= 0.5)
      güncelleme tetikleyebilir. Küçük gürültüler veya zayıflamalar push göndermez.
    """
    symbol = str(candidate.get("symbol") or "")
    last = _last_fired_detail.get(symbol)
    if last is None:
        return None

    now = time.time()
    last_detected = float(last.get("detected_at") or 0.0)
    if now - last_detected < min_update_interval_sec:
        return None

    new_target = float(candidate.get("target_pct") or 0.0)
    new_score = float(candidate.get("score") or 0.0)
    old_target = float(last.get("target_pct") or 0.0)
    old_score = float(last.get("score") or 0.0)

    target_delta = new_target - old_target
    score_delta = new_score - old_score

    reasons = []
    if old_target > 0 and target_delta >= min_target_change_pct:
        reasons.append(f"Hedef arttı ▲ %{target_delta:.2f}")
    if score_delta >= min_score_change:
        reasons.append(f"Sinyal güçlendi ▲ (+{score_delta:.0f})")

    if not reasons:
        return None
    return {
        "target_delta": round(target_delta, 4),
        "score_delta": round(score_delta, 2),
        "reason": " · ".join(reasons),
    }


def signal_key(candidate: dict) -> tuple:
    """Öncü KİMLİK imzası: hangi sinyaller açık? (sıralı tuple → determinizm)

    Açık bir öncü kümesi değişmediği sürece yeni bilgi yoktur. Yalnız
    `approach`/`m1` gibi TANIMLAYICI alanlar değil, kapıyı oluşturan sinyaller
    (`dip`, `transition`, `break`, `buy_dominant`) imzaya girer.

    KIND_STRENGTH için ek: güç skoru 0-10 ölçeğinde 0.5 adımlı bucket.
    Bu olmadan KIND_STRENGTH imzası daima `("strength",)` sabitine eşit olur;
    CVD veya break5 flip'i anahtarı değiştirip histerezisi bypass eder ama
    gerçek güç artışı kaçırılır. Bucket yalnızca YÜKSELİŞ sinyallerinin gerçek
    momentum büyümesini yeniden tetikleyebilmesi içindir.
    """
    signals = candidate.get("signals") or {}
    keys = []
    if signals.get("dip"):
        keys.append("dip")
    if signals.get("transition"):
        keys.append("transition")
    if signals.get("break5"):
        keys.append("break5")
    if signals.get("break15"):
        keys.append("break15")
    if signals.get("buy_dominant"):
        keys.append("buy_dominant")
    if candidate.get("kind") == KIND_STRENGTH:
        # 0.5 adımlı strength bucket: gerçek güç değişimi imzayı değiştirir.
        try:
            strength_val = float(candidate.get("strength") or 0.0)
            bucket = round(round(strength_val * 2) / 2.0, 1)  # 0.5 adımlar
        except (TypeError, ValueError):
            bucket = 0.0
        keys.append(f"strength_{bucket}")
    return tuple(sorted(keys))


# ---------------------------------------------------------------------------
# Tespit
# ---------------------------------------------------------------------------
def _signals_from_row(row: dict) -> dict:
    """Snapshot satırından okunabilir sinyal sözlüğü (kapı + tanımlayıcılar)."""
    pre = row.get("pre") or {}
    detail = row.get("pre_detail") or {}
    sigs = row.get("sigs") or {}
    cvd = row.get("cvd") or {}
    m5 = sigs.get("5m") or {}
    m15 = sigs.get("15m") or {}
    return {
        # AKTİF kapı sinyali (dip-turn AND yakınlık; snapshot'ta hazır)
        "dip": bool(pre.get("dip")),
        # TANIMLAYICI (kanıtta ters yönlü — aktive EDİLMEZ, yalnız gösterim)
        "approach": bool(pre.get("approach")),
        "m1": bool(pre.get("m1")),
        "pre_any": bool(row.get("pre_any")),
        "proximity": detail.get("proximity"),
        "gap_atr": detail.get("gap_atr"),
        "dip_hist": detail.get("dip_hist"),
        "dip_delta": detail.get("dip_delta"),
        # bağlam
        "transition": bool(detail.get("transition")),
        "squeeze_now": bool(detail.get("squeeze_now")),
        "expand_now": bool(detail.get("expand_now")),
        "break5": bool(m5.get("break")),
        "break15": bool(m15.get("break")),
        "buy_dominant": bool(cvd.get("buy_dominant")),
        "kdj": row.get("kdj"),
    }


def _candidate(symbol: str, row: dict, kind: str) -> dict:
    early = row.get("early_score")
    strength = row.get("strength")
    # `score`: otonom/bildirim kapılarının beklediği 0-100 panel benzeri değer.
    #  ERKEN  → `early_score` (tanımlayıcı bileşim, zaten 0-100).
    #  YÜKSELİŞ → `strength` 0-10 ölçeğinde olduğundan ×10 ile 0-100'e ölçeklenir.
    #  NOT: bu ölçekleme YALNIZ eşik karşılaştırması içindir; TP kademesi
    #  esnetilmez (bkz. plan §4/R3 — ölçek karışımı bilinçli olarak yapılmaz).
    if kind == KIND_EARLY:
        score = float(early) if early is not None else 0.0
        target = float(getattr(config, "RISING_TARGET_PCT", 2.2) or 2.2)
    elif kind in (KIND_KDJ, KIND_SUPERTREND, KIND_EMA_BOUNCE):
        # 2026-12-05: sabit skor tabanları (82/85/86) KALDIRILDI — tek bir 5m KDJ
        # sıçraması süper tarama eşiğini (>=80) otomatik geçip momentum işlemi
        # açabiliyordu. Önceki "VectorBT kanıtlı / %83-100 WinRate" iddiaları
        # doğrulanmamıştır. Eski davranış: RISING_KIND_BASE_SCORES_ENABLED=1.
        floor = 0.0
        if os.getenv("RISING_KIND_BASE_SCORES_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}:
            floor = {KIND_KDJ: 82.0, KIND_SUPERTREND: 85.0, KIND_EMA_BOUNCE: 86.0}[kind]
        score = max(floor, float(early or 0.0), round(float(strength or 0.0) * 10.0, 1))
        target = 2.00 if kind == KIND_EMA_BOUNCE else 1.50
    else:
        score = round(float(strength) * 10.0, 1) if strength is not None else 0.0
        target = float(getattr(config, "RISING_TARGET_PCT", 2.2) or 2.2)
    return {
        "symbol": symbol,
        "kind": kind,
        "score": score,
        "early_score": early,
        "strength": strength,
        "green": green_count(row),
        "tier": row.get("tier"),
        "signals": _signals_from_row(row),
        "kdj": row.get("kdj"),
        "target_pct": target,
        "tf": "5m",
        "source": "macd_snapshot",
    }


def detect_rising_candidates(now: float | None = None) -> list[dict]:
    """Snapshot'tan yükseliş/erken adaylarını seç (SALT OKUNUR, ağ isteği YOK).

    Öncelik: bir sembol hem ERKEN hem YÜKSELİŞ koşulunu sağlıyorsa ERKEN seçilir
    (daha spesifik ve kırılımdan önce). Sıralama: skor desc, sonra yeşil TF desc.
    """
    if not bool(getattr(config, "RISING_SIGNALS_ENABLED", True)):
        return []
    if rising_is_stale(now):
        return []
    snapshot = _macd._SNAPSHOT or {}
    symbols = snapshot.get("symbols") or {}
    universe = snapshot.get("universe") or list(symbols)
    out: list[dict] = []
    for symbol in universe:
        row = symbols.get(symbol) or {}
        if not row:
            continue
        # 2026-10-31: KDJ Osilatörü (#114) Spot Altcoin Dip Dönüşü
        kdj = row.get("kdj") or {}
        kdj_dip = bool(kdj.get("dip_buy"))
        if not kdj_dip and kdj.get("j") is not None:
            kdj_dip = bool(float(kdj.get("j", 50)) <= 15.0 and kdj.get("cross_up"))
        kdj_buy = bool(kdj_dip or kdj.get("cross_up") or (kdj.get("j") is not None and float(kdj.get("j", 50)) <= 35.0))

        # SuperTrend kontrolü. NOT: macd_monitor `supertrend` alanını YAZMIYOR; bu dal
        # fiilen ölü (veri uydurulmaz, alan gelirse çalışır).
        st_info = row.get("supertrend") or {}
        st_bull = bool(st_info.get("bullish") if isinstance(st_info, dict) else st_info)

        if kdj_dip:
            out.append(_candidate(symbol, row, KIND_KDJ))
        elif st_bull and green_count(row) >= 3:
            out.append(_candidate(symbol, row, KIND_SUPERTREND))
        elif (row.get("ema50_bounce") or {}).get("pullback_bounce") and kdj_buy:
            # 2026-10-31: EMA 50 Pullback Bounce + KDJ Aşırı Satım Sekmesi
            out.append(_candidate(symbol, row, KIND_EMA_BOUNCE))
        elif bool(getattr(config, "RISING_EARLY_ENABLED", True)) and bool((row.get("pre") or {}).get("dip")):
            out.append(_candidate(symbol, row, KIND_EARLY))
        elif bool(getattr(config, "RISING_STRENGTH_ENABLED", True)) \
                and strength_qualifies(row.get("strength"), green_count(row), raw=row.get("raw"), row=row):
            out.append(_candidate(symbol, row, KIND_STRENGTH))
    out.sort(key=lambda item: (-float(item.get("score") or 0.0), -int(item.get("green") or 0),
                               str(item.get("symbol"))))
    return out


def rising_summary_payload() -> dict:
    """Panel/state için hafif özet (bildirim ÜRETMEZ)."""
    candidates = detect_rising_candidates()
    snap = _macd._SNAPSHOT or {}
    return {
        "enabled": bool(getattr(config, "RISING_SIGNALS_ENABLED", True)),
        "stale": rising_is_stale(),
        "snapshot_age_sec": (lambda age: None if age is None else round(age, 1))(snapshot_age_sec()),
        "universe_size": len(snap.get("universe") or []),
        "count": len(candidates),
        "candidates": candidates,
        "thresholds": {
            "min_strength": float(getattr(config, "RISING_MIN_STRENGTH", 9.8)),
            "min_raw_score": float(getattr(config, "RISING_MIN_RAW_SCORE", 25.0)),
            "min_green": int(getattr(config, "RISING_MIN_GREEN", 5)),
            "dip_gap_atr": float(getattr(config, "RISING_DIP_GAP_ATR", 1.5)),
            "cooldown_sec": float(getattr(config, "RISING_COOLDOWN_SEC", 1800)),
        },
    }
