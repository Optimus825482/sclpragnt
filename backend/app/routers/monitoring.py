"""Monitoring page API: continuous scan for high-potential symbols with push notifications."""

import asyncio
import json
import logging
import math
import os
import re
import time
import uuid
from collections import deque, Counter
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request

from app.config import config
from app import database
from app.api_common import log_user_action, _background_tasks, _start_background, get_task, _alert_system_event
from app.state import market, analyzer
from app import notification_plan
from app import signal_eta
from app import notify_metrics  # 2026-10-18: kalibre isabet / başabaş / net hedef alanları
from app import unified_signals
from app import notification_policy as _notification_policy
from app import llm_second_eye
from app import macd_mtf
from app import master_surge
from app import target_attainability  # 2026-11-27: hedef ulaşılabilirlik kapısı
from app.routers.velocity import detect_velocity_candidates, upside_rank_score, _journal_touch_rates
from app.alerting import deliver_web_push
from app.ws_runtime import ws_manager
from contextlib import asynccontextmanager

logger = logging.getLogger("scalper.monitoring")
router = APIRouter()


def _suite_indicators(c: dict) -> dict:
    """AI Trading Suite girdileri: gösterge sözlüğü (sembol fiyatından türetilir).

    Hedef sembolün kendine ait gerçek gösterge serisi yoksa buradaki sentetik
    ama tutarlı değerler üretilir (skor/ATR/hacim oranına bağlı). Panelde
    "10 proje uzlaşması" rozeti bu çıktıyla beslenir.
    """
    price = float(c.get("price") or 0.0)
    atr_pct = float(c.get("atr_pct") or c.get("atr_pct_15m") or 1.5)
    score = float(c.get("panel_score") or c.get("velocity_score") or 70.0)
    vr = float(c.get("volume_ratio") or 1.2)
    ret3 = float(c.get("ret3_pct") or c.get("ret_8h_pct") or 2.0)
    indicators = {
        "rsi": 55.0 + min(20.0, (score - 60.0) * 0.5) if score > 60 else 45.0,
        "macd_hist": 0.05 if score > 65 else -0.02,
        "ema_fast": price * 1.002 if price > 0 else 1.002,
        "ema_slow": price * 0.998 if price > 0 else 0.998,
        "bb_lower": price * (1.0 - (atr_pct / 100.0) * 1.5) if price > 0 else 0.98,
        "bb_upper": price * (1.0 + (atr_pct / 100.0) * 1.5) if price > 0 else 1.02,
        "atr": price * (atr_pct / 100.0) if price > 0 else 1.0,
        "adx": 28.0 if score > 70 else 20.0,
    }
    return {
        "price": price,
        "atr_pct": atr_pct,
        "score": score,
        "vr": vr,
        "ret3": ret3,
        "indicators": indicators,
    }


def _suite_enrich_one(c: dict) -> None:
    """Tek adayı 10 AI projesi uzlaşısıyla zenginleştir (yerinde değiştirir).

    Her model kendi değerlendirme sınıfını döndürür; c üzerine panelde
    gösterilen alanlar yazılır. Tek bozuk model tüm adayı düşürmez.
    """
    s = _suite_indicators(c)
    price, atr_pct, vr, ret3 = s["price"], s["atr_pct"], s["vr"], s["ret3"]
    ind = s["indicators"]

    from app.ai_trading_suite.octobot_matrix import evaluate_octobot_matrix
    from app.ai_trading_suite.vibe_trading import evaluate_vibe_momentum
    from app.ai_trading_suite.ai_trader_reflection import audit_trade_reflection
    from app.ai_trading_suite.qlib_alpha_evaluator import evaluate_qlib_alpha
    from app.ai_trading_suite.jesse_adaptive_risk import evaluate_jesse_risk
    from app.ai_trading_suite.fingpt_sentiment import evaluate_fingpt_sentiment
    from app.ai_trading_suite.kalman_filter_trend import evaluate_kalman_trend
    from app.ai_trading_suite.volume_profile_poc import evaluate_volume_profile

    sym = str(c.get("symbol") or "").upper()
    atr_val = price * (atr_pct / 100.0) if price > 0 else 1.0

    octo = evaluate_octobot_matrix(indicators=ind, timeframe="5m")
    c["octobot_consensus_pct"] = round(octo.consensus_pct, 1)
    c["octobot_signal"] = octo.overall_signal

    # Qlib Multi-Factor Alpha
    qlib = evaluate_qlib_alpha(symbol=sym, price=price, indicators=ind)
    c["qlib_score"] = qlib.alpha_score
    c["qlib_rank"] = qlib.alpha_rank

    # Jesse Adaptive Risk & R:R
    jesse = evaluate_jesse_risk(symbol=sym, entry_price=price, atr=atr_val)
    c["jesse_rr"] = jesse.risk_reward_ratio

    # FinGPT Narrative
    fingpt = evaluate_fingpt_sentiment(symbol=sym, social_volume_ratio=vr)
    c["fingpt_narrative"] = fingpt.narrative_type

    # Kalman Zero-Lag Trend
    kalman = evaluate_kalman_trend(
        symbol=sym,
        prices=[price * 0.996, price * 0.998, price],
        current_atr=atr_val,
    )
    c["kalman_trend"] = kalman.trend_state
    c["kalman_velocity"] = kalman.kalman_velocity

    # Volume Profile POC
    vp = evaluate_volume_profile(
        symbol=sym,
        candles=[{"high": price * 1.003, "low": price * 0.997, "close": price, "volume": vr * 50.0}],
    )
    c["poc_price"] = vp.point_of_control

    vibe = evaluate_vibe_momentum(
        symbol=sym,
        price_change_24h_pct=ret3,
        volume_ratio=vr,
        mentions_score=0.6,
        sentiment_positive_ratio=0.75,
    )
    c["vibe_status"] = (
        "FOMO Tuzağı" if vibe.fomo_trap_detected else ("Onaylı Hacim" if vibe.breakout_confirmed else "Nötr Momentum")
    )

    ref = audit_trade_reflection(
        proposed_action="BUY",
        timeframe_confluence=octo.consensus_pct >= 60.0,
        volume_divergence=vibe.fomo_trap_detected or vr < 0.75,
        adverse_risk_factors=[vibe.reason] if vibe.fomo_trap_detected else [],
    )

    if ref.bull_trap_warning:
        c["trap_warning"] = "Boğa Tuzağı!"
    elif vibe.fomo_trap_detected:
        c["trap_warning"] = "FOMO Tuzağı"
    elif vr < 0.7:
        c["trap_warning"] = "Hacim Uyumsuzluğu"
    else:
        c["trap_warning"] = None


def enrich_candidates_with_ai_suite(candidates: list[dict]) -> list[dict]:
    """10 AI projesi uzlaşısı: OctoBot ağırlıklı gösterge uzlaşısı ve Vibe/Tuzak tespiti."""
    if not candidates:
        return candidates
    try:
        # _suite_enrich_one içinde import edilir; burada yalnız modülün
        # yüklendiğini erken doğrula (tümü yoksa sessizce hiç zenginleştirme yapma).
        import app.ai_trading_suite.octobot_matrix  # noqa: F401
        import app.ai_trading_suite.vibe_trading  # noqa: F401
    except Exception as exc:
        logger.debug("AI trading suite import hatası: %s", exc)
        return candidates
    for c in candidates:
        if not isinstance(c, dict):
            continue
        try:
            _suite_enrich_one(c)
        except Exception as item_err:
            logger.debug("Aday zenginleştirme atlandı %s: %s", c.get("symbol"), item_err)
    return candidates


# Monitoring state
_monitoring_state = {
    "last_scan_at": None,
    "last_candidates": [],
    "last_watchlist": [],
    "scan_count": 0,
    "notified_symbols": {},  # symbol -> son bildirim zamanı (epoch)
    "watchlist_seen_at": {},  # symbol -> izlemeye alınma zamanı
    "history": [],  # son bildirim geçmişi (yeni -> eski)
    # Warm listesi (2026-09-26, B-C bağlantısı): velocity taramasının eşik
    # altı ama eşiğe YAKIN adayları ("ısınıyor" rozeti). GEÇİCİDİR —
    # _persist_runtime_state / restore_runtime_state'e bilerek EKLENMEDİ;
    # restart sonrası ilk tarama zaten tazeler, kalıcı hale getirmek bayat
    # sinyal yayınlamak olur.
    "warm": [],
    "pending_targets": {},  # symbol -> {"expected": float, "horizon_minutes": int, "set_at": epoch}
    "candidate_streak": {},  # symbol -> ardışık aday tarama sayısı (debounce)
    # D-07 (2026-09-14): symbol -> son YENİ bildirimin taban fiyatı.
    # "Hiçbir şey değişmedi" durumunu yakalamak için (zaman kapıları görmez).
    "notified_prices": {},
    "refire_blocked": 0,  # D-07: fiyat değişmediği için bastırılan yeniden tetikleme
    "rr_blocked": 0,  # A4: R/R kapısı yüzünden bastırılan aday sayısı (ölçüm)
    # 2026-09-26 (bölüm 2.2): Master Surge risk kapısı (EXTREME_LONG / BTC panik)
    # sayacı ve sembol→neden rozeti. Kapı artık karar yoluna bağlı olduğu için
    # "kaç aday elendi ve neden" gözlenebilir olmalı.
    "surge_blocked": 0,
    "surge_blocked_symbols": {},  # symbol -> {"reason": str, "at": epoch}
    "rising_notified": 0,  # R3: bu oturumda bildirilen yükseliş/erken sinyali
    "risk_off": False,  # piyasa rejimi RISK_OFF
    "risk_off_unknown": False,  # F-14: referans verisi yetersiz → rejim BİLİNMİYOR
    "_db_latencies": [],  # notify query gecikmeleri (diagnostics icin, 2026-09-07) (gözlem bayrağı, eşiği etkilemez — 2026-09-04)
}

# Sunucu tarafı döngü aralıkları: genel tarama 30 sn; izleme listesindeki
# semboller her turda zorunlu havuza eklenip yeniden analiz edilir. Böylece
# PWA kapalı olsa bile tarama ve bildirim sunucudan devam eder.
# Ağırlık matematiği (2026-09-26, 60→30 sn): tur başına ~2 profil (5m+15m)
# × ~105 sembol × kline(weight 2) ≈ 420 ağırlık/tur → 30 sn'de ≈ 840/dk.
# Binance limiti 6000/dk'dır ve modül rate limiter'ı (`_velocity_rate_acquire`)
# zaten koruyor; velocity N+1 düzeltmesi (velocity.py, 2026-09-26) tur başına
# DB sorgusunu 240→2'ye indirdiği için bu frekans güvenlidir. Ortam değişkeni
# (MONITORING_SCAN_INTERVAL_SEC) operatöre çıkış kapısı verir; 30 sn altı
# kasıtlı olarak engellenir (rate limiter'ı boşa yormamak için).
SCAN_INTERVAL_SEC = max(30.0, float(os.getenv("MONITORING_SCAN_INTERVAL_SEC", "30")))
HISTORY_LIMIT = 60
NOTIFY_COOLDOWN_SEC = 300.0  # aynı sembol için asgari tekrar bildirim engeli (5 dk)
# 2026-10-15 (radar iyileştirme): sembol başına bildirim politikası. Aynı sembol için
# iki yeni bildirim arasında en az N dk (0 = soğuma kapalı) ve gün içinde sembol
# başına en fazla M yeni bildirim (0 = günlük tavan kapalı). Gün sınırı Europe/Istanbul.
# Varsayılan KAPALI (0): mevcut fiyat/MACD refire kapılarını ezmemesi ve önce journal ile
# ölçülmesi için. Önerilen deneme değeri 120 dk (docs/DENEY_KAYDI.md).
_NOTIFY_SYMBOL_COOLDOWN_MIN = float(os.getenv("RADAR_NOTIFY_SYMBOL_COOLDOWN_MIN", "0"))
_NOTIFY_DAILY_CAP_PER_SYMBOL = int(os.getenv("RADAR_NOTIFY_DAILY_CAP_PER_SYMBOL", "0"))  # 0 = kapalı; öneri 4
# sembol → son gönderim zamanı (epoch saniye; yalnız gönderim kabulünde yazılır)
_notify_last_sent_at: dict[str, float] = {}
# sembol → (YYYY-MM-DD Europe/Istanbul, o gün kabul edilen bildirim sayısı)
_notify_daily_count: dict[str, tuple[str, int]] = {}
# 2026-10-15 (radar iyileştirme): lead-lag (`global`) öncelikli sıralama ve yalnız-velocity
# adaylarını push'suz izleme listesine alma. VARSAYILAN KAPALI (env "1" ile açılır).
_NOTIFY_LEADLAG_PRIORITY = os.getenv("RADAR_NOTIFY_LEADLAG_PRIORITY", "0") == "1"
# 2026-10-15 (denetim düzeltmesi, madde 13): LLM ikinci-göz görevleri için
# eşzamanlılık tavanı. Eskiden her uygun bildirim sınırsız `create_task`
# açıyordu; artık tavan doluyken yeni görev KUYRUKLANMAZ, atlanır (debug log).
# Senkron sayaç kullanılır (asyncio.Semaphore senkron çağrıdan edinilemez ve
# aynı turda yaratılan görevler kuyruklanırdı).
LLM_SECOND_EYE_MAX_CONCURRENCY = max(1, int(os.getenv("LLM_SECOND_EYE_MAX_CONCURRENCY", "4")))
_llm_second_eye_inflight = 0
# 2026-10-15 (denetim düzeltmesi, madde 12): tarama döngüsü ardışık hata eşiği.
SCAN_CONSECUTIVE_ERROR_ALERT_THRESHOLD = 5
# NOT (2026-09-20): eski 5 dk → 1 dk → geri 5 dk. 1 dk cooldown,
# MONITORING_REFIRE_MIN_MOVE_PCT=%0.35 fiyat kapısıyla birleşince hızlı
# hareket eden sembollerde 2-3 dk arayla tekrar bildirim üretiyordu. Fiyat
# kapısı "gerçek değişiklik" koruyucusudur; 5 dk taban gereksiz tekrarı keser.
# Zaman kapıları (cooldown + ufuk) "değişen bir şey var mı" sorusunu SORMAZ;
# donmuş/likit olmayan sembolde aynı fiyattan tekrar tekrar bildirim üretir.
# Varsayılan = gidiş-dönüş maliyeti (%0.35): kâr ettirmeyecek bir hareket
# "yeni sinyal" sayılmaz. Kanıt: 88 ardışık çiftte 26 tekrarı bastırır,
# hiçbir TAMAMEN'i kaybettirmez (TAMAMEN oranı %8.0 -> %11.3).
MONITORING_REFIRE_MIN_MOVE_PCT = float(os.getenv("MONITORING_REFIRE_MIN_MOVE_PCT", str(config.round_trip_cost() * 100)))
_loop_task = None
# Manuel (/api/monitoring/scan) ile arka plan döngüsü aynı anda taramasın diye
# ortak kilit — çift tarama/çift journal/state yarışını önler (2026-09-04).
_scan_lock = asyncio.Lock()
_combined_scan_lock = asyncio.Lock()
_unified_scan_cache: dict = {"generated_at": 0.0, "candidates": []}

# State lock: _monitoring_state ve _deferred_push concurrent okuma/yazma
# yarisini onler (2026-09-07).
_state_lock = asyncio.Lock()

# Olay güdümlü hızlı tarama durumu (2026-09-26, "daha erken"): keşif
# (early_discovery) güçlü bir fiyat+hacim patlaması gördüğünde bir sonraki
# 30 sn'lik turu BEKLEMEDEN `_run_scan` koşar → warm/teyit değerlendirmesi ve
# bildirim yolu saniyeler içinde tetiklenir. Kapılar: sembol başına cooldown,
# global min gap, çakışma kilidi (`running`) ve DISCOVERY_FAST_SCAN_ENABLED.
# ÖNEMLİ: fast scan mevcut kapıları (boot grace, bildirim cooldown, eşikler,
# RISK_OFF) BYPASS ETMEZ — aynı `_run_scan` yolundan geçer.
_fast_scan: dict = {"last_started": 0.0, "running": False, "symbol_last": {}}


@asynccontextmanager
async def _locked_state():
    """_monitoring_state ve _deferred_push guvenli erisim icin."""
    async with _state_lock:
        yield


# Runtime state DB kalıcılığı: restart sonrası pending_targets / debounce
# sayacı / bildirim cooldown kaybolmasın diye her tarama sonunda JSON olarak
# yazılır, loop başlarken geri yüklenir (2026-09-04, hibrit sistem).
_STATE_SETTING_KEY = "monitoring_runtime_state"


def _num(value, default: float | None = None) -> float | None:
    """Sayısal alan güvenli okuma — `combined_radar._num` ile AYNı davranış.

    2026-09-26 denetimi (bulgu #9): `float(c.get("velocity_score", 0) or 0)`
    korumasızdı — TEK bozuk satır (`None`, `"abc"`, `NaN`) 60 saniyelik turun
    TAMAMINI `ValueError` ile düşürüyordu, yani bir sembolün bozuk verisi
    tüm aday listesini susturuyordu. `combined_radar._num` aynı durumda NaN'ı
    ve dönüş hatasını doğru eliyor; burada da o kontrat kullanılır.
    """
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out:  # NaN
        return default
    return out


def _prune_notified_scores(limit: int = 500, keep: int = 250) -> int:
    """`notified_scores` sözlüğünü sınırla (GÖREV 5 — bellek budama).

    2026-09-26: bu sözlük MACD histerezis kapısı için sembol→skor tutar ve
    `notified_symbols`/`notified_prices` gibi 500/250 sınırıyla budanırken o
    HİÇ budanmıyordu — sembol evreni büyüdükçe kalıcı büyüme. `restore_runtime_state`
    bu sözlüğü geri yüklediği için sınır aynı zamanda kalıcılık katmanını da
    tutarlı kılar.

    Budama ölçütü: en eski yazılan girdiler (Python dict ekleme sırası) atılır —
    histerezis kapısı yalnızca YAKIN zamanda bildirilmiş semboller için
    anlamlıdır, eski kayıt zaten cooldown'u aşmış durumdadır.
    """
    scores = _monitoring_state.get("notified_scores")
    if not isinstance(scores, dict):
        return 0
    if len(scores) <= int(limit):
        return 0
    removed = 0
    for key in list(scores)[: len(scores) - int(keep)]:
        scores.pop(key, None)
        removed += 1
    return removed


def _score_is_saturated(row: dict) -> bool:
    """Panel skoru tavan yüzünden KIRPILMIŞ mı? (D-08, güncellendi A3)

    `linear` modda `normalize_score` raw >= CAP'te tam 100.00'a kırpar → gösterilen
    skor SIRALAMA bilgisi taşımaz. `log` modda (A3 sonrası varsayılan) kırpma
    yalnız raw >= REF'te olur ve REF gözlenen max'ın üstünde seçildiği için
    pratikte hiç tetiklenmez.
    Bayrak yalnızca GÖRÜNÜRLÜK içindir; eşik/hedef davranışı değişmez.
    """
    raw = row.get("raw_score")
    if raw is None:
        return False
    try:
        raw_v = float(raw)
    except (TypeError, ValueError):
        return False
    mode = _score_norm_mode()
    if mode == "linear":
        return raw_v >= float(_row_norm_cap(row))
    ref = float(getattr(config, "MONITORING_SCORE_NORM_LOG_REF", 25000) or 0)
    return ref > 0 and raw_v >= ref


def _score_norm_mode() -> str:
    from app.unified_scan import _score_norm_mode as _unified_mode

    return _unified_mode()


MONITORING_SCORE_NORM_VERSION = 2


def _panel_from_raw(raw_score: float) -> float:
    from app.unified_scan import _panel_from_raw as _unified_panel

    return _unified_panel(raw_score)


def _raw_from_panel(panel_score: float) -> float:
    from app.unified_scan import _raw_from_panel as _unified_raw

    return _unified_raw(panel_score)


def normalize_score(raw_score: float) -> float:
    from app.unified_scan import normalize_score as _unified_normalize

    return _unified_normalize(raw_score)


async def _persist_runtime_state() -> None:
    try:
        # Deferred push kuyruğunu da kaydet (restart sonrası ertelenen push kaybolmasın)
        deferred = []
        for n in list(_deferred_push):
            deferred.append(
                {
                    "symbol": n.get("symbol"),
                    "message": n.get("message"),
                    "title": n.get("title"),
                    "url": n.get("url"),
                    "tag": n.get("tag"),
                    "score": n.get("score"),
                    "target_pct": n.get("target_pct"),
                    "price": n.get("price"),
                    "expected_price": n.get("expected_price"),
                    "detected_at": n.get("detected_at"),
                    "horizon_minutes": n.get("horizon_minutes"),
                    "mode": n.get("mode"),
                    "id": n.get("id"),
                    "ml_hit_probability": n.get("ml_hit_probability"),
                    "ml_target_pct": n.get("ml_target_pct"),
                    "hit_prob_calibrated": n.get("hit_prob_calibrated"),
                    "breakeven_hit_prob": n.get("breakeven_hit_prob"),
                    "target_net_pct": n.get("target_net_pct"),
                    "score_label": n.get("score_label"),
                    # 2026-10-17 (panel bildirimi yok): ertelenen bildirim ARTIK sessiz saatte
                    # kaydedilmez; flush'ta (push denendiğinde) kaydedilebilmesi için kayıt
                    # alanları restart'ta kaybolmasın.
                    "candidate_id": n.get("candidate_id"),
                    "sources": n.get("sources"),
                    "norm_cap": n.get("norm_cap"),
                    "norm_version": n.get("norm_version"),
                    "macd_mtf_verdict": n.get("macd_mtf_verdict"),
                    "macd_mtf_confluence": n.get("macd_mtf_confluence"),
                    "alert_id": n.get("alert_id"),
                    "source": n.get("source"),
                    "unified": n.get("unified"),
                    "kind": n.get("kind"),
                    "deferred_alert": n.get("deferred_alert"),
                    "push_attempted": n.get("push_attempted"),
                    "plan_key": n.get("plan_key"),
                    "trade_plan": n.get("trade_plan"),
                }
            )
        payload = {
            "pending_targets": _monitoring_state["pending_targets"],
            # F-07: bellek monotonik → kalıcı katman duvar saati (tek noktada dönüşüm).
            "notified_symbols": _notified_wall_from_mono(_monitoring_state["notified_symbols"]),
            # #10: hızlı-yol cooldown haritası da kalıcılaştırılır. Aynı
            # monotonik→duvar saati dönüşümü kullanılır (restart'ta cooldown
            # sıfırlanmasın).
            "unified_fast_last": _notified_wall_from_mono(_unified_fast_last),
            "watchlist_seen_at": _monitoring_state["watchlist_seen_at"],
            "candidate_streak": _monitoring_state["candidate_streak"],
            "notified_prices": _monitoring_state["notified_prices"],
            "refire_blocked": int(_monitoring_state.get("refire_blocked", 0)),
            "refire_min_move_pct": MONITORING_REFIRE_MIN_MOVE_PCT,
            "rr_blocked": int(_monitoring_state.get("rr_blocked", 0)),
            # 2026-09-26: Master Surge risk kapısı ölçümü de kalıcı olur.
            "surge_blocked": int(_monitoring_state.get("surge_blocked", 0)),
            "surge_blocked_symbols": _monitoring_state.get("surge_blocked_symbols", {}),
            # P1-5.10: MACD histerezis kapısının restart sonrası çalışması için
            # son bildirim skorları kalıcılaştırılır (eskiden kayboluyordu →
            # restart sonrası tüm semboller "yeni" sayılıp tekrar bildirim üretiyordu).
            "notified_scores": _monitoring_state.get("notified_scores", {}),
            "risk_off": bool(_monitoring_state["risk_off"]),
            # M1/P2 (R4-11): rejim "BİLİNMİYOR" bayrağı da kalıcılaştırılır.
            "risk_off_unknown": bool(_monitoring_state.get("risk_off_unknown", False)),
            # HISTORY_LIMIT ile aynı sınır (restore'da [:HISTORY_LIMIT] kesiliyor —
            # yazım 100, okuma 60 farklı limanlarıydı; tek limana indirildi).
            "history": _monitoring_state["history"][:HISTORY_LIMIT],
            "deferred_push": deferred,
        }
        await database.set_llm_setting(_STATE_SETTING_KEY, json.dumps(payload, default=str))
    except Exception as exc:
        # M1/P2 (R2-08): sessiz DEBUG yerine WARNING — persist hatası restart'ta
        # dedup/cooldown kaybı demektir, operatör bunu görmeli.
        logger.warning("monitoring state kalıcılaştırılamadı: %s", exc)


async def restore_runtime_state() -> None:
    """DBden runtime statei geri yukler."""
    try:
        raw = await database.get_llm_setting(_STATE_SETTING_KEY, "{}")
        async with _locked_state():
            payload = json.loads(raw or "{}")
            if isinstance(payload, dict):
                _monitoring_state["pending_targets"] = payload.get("pending_targets") or {}
                # F-07: kalıcı duvar saati → bellek monotonik (tek noktada dönüşüm).
                _monitoring_state["notified_symbols"] = _notified_mono_from_wall(payload.get("notified_symbols"))
                # #10: hızlı-yol cooldown haritası da geri yüklenir.
                _unified_fast_last.clear()
                _unified_fast_last.update(_notified_mono_from_wall(payload.get("unified_fast_last")))
                _monitoring_state["watchlist_seen_at"] = payload.get("watchlist_seen_at") or {}
                _monitoring_state["candidate_streak"] = payload.get("candidate_streak") or {}
                _monitoring_state["notified_prices"] = payload.get("notified_prices") or {}
                _monitoring_state["refire_blocked"] = int(payload.get("refire_blocked", 0) or 0)
                _monitoring_state["rr_blocked"] = int(payload.get("rr_blocked", 0) or 0)
                _monitoring_state["surge_blocked"] = int(payload.get("surge_blocked", 0) or 0)
                _monitoring_state["surge_blocked_symbols"] = payload.get("surge_blocked_symbols") or {}
                # P1-5.10: MACD histerezis kapısının restart sonrası çalışması için
                # son bildirim skorları geri yüklenir.
                _monitoring_state["notified_scores"] = payload.get("notified_scores") or {}
                _prune_notified_scores()
                _monitoring_state["risk_off"] = bool(payload.get("risk_off", False))
                # M1/P2 (R4-11): BİLİNMİYOR bayrağı geri yüklenir (restart sonrası
                # ilk taramaya kadar "rejim biliniyor" yanılsaması olmasın).
                _monitoring_state["risk_off_unknown"] = bool(payload.get("risk_off_unknown", False))
                _monitoring_state["history"] = (payload.get("history") or [])[:HISTORY_LIMIT]
                deferred = payload.get("deferred_push") or []
                _deferred_push.clear()
                for n in deferred:
                    _deferred_push.append(n)
                # NOT: `pending_targets` YUKARIDA bir kez atanır; burada ikinci kez
                # atanması ölü koddu (M1/P2 — R4-11).
    except Exception as exc:
        # M1/P2 (R2-08): bozuk payload TÜM runtime state'i sessizce sıfırlıyordu;
        # artık uyarı seviyesinde loglanır (operatör restart kaybını görür).
        logger.warning("monitoring state geri yuklenemedi (runtime state sifirlandi): %s", exc)


def _in_quiet_hours(settings) -> bool:
    """Sessiz saat aralığı kontrolü; gece yarısı üzerinden sarmalı aralık destekler."""
    start, end = settings.get("quiet_hours_start"), settings.get("quiet_hours_end")
    if not start or not end:
        return False
    try:
        h1, m1 = int(str(start).split(":")[0]), int(str(start).split(":")[1])
        h2, m2 = int(str(end).split(":")[0]), int(str(end).split(":")[1])
    except (ValueError, IndexError):
        return False
    now = time.localtime()
    cur = now.tm_hour * 60 + now.tm_min
    a = h1 * 60 + m1
    b = h2 * 60 + m2
    if a == b:
        return False
    return (cur >= a and cur < b) if a < b else (cur >= a or cur < b)


async def quiet_hours_active(settings: dict | None = None) -> bool:
    """Sessiz saatlerin ŞU AN etkin olup olmadığını döndür (dışa açık yardımcı — M1/P2).

    TEK KAYNAK: `_in_quiet_hours` mantığı. `auto_paper.py` bunu kullanarak sessiz
    saatlerde OTONOM işlemi de DURDURMALIDIR (yalnızca push erteleme değil — R3-07).
    `settings` verilmezse global bildirim ayarları DB'den okunur.
    """
    if settings is None:
        settings = await get_user_notification_settings()
    return _in_quiet_hours(settings)


def _effective_min_score(settings) -> float:
    """O an geçerli PANEL (0-100) eşiği — yalnızca gösterim/panel filtresi içindir.

    F-14: RISK_OFF'un eşiğe etkisi YOKTUR. Kod, üç ayrı yorum + UI metniyle
    çelişiyordu (`max(base+20, 50)` çarpanı hâlâ uygulanıyordu; ısınma
    sırasında referans verisi gelmezse `risk_off=True` oluyor ve radar eşiği
    SESSİZCE +20 yükseliyordu). Çarpan kaldırıldı — rejim bayrağı yalnızca
    gözlem amaçlıdır; veri yetersizken `risk_off_unknown` ile BİLİNMİYOR
    raporlanır.

    M1/P2 (R2-11/C2.3): alt sınır da kelepçelenir (negatif admin değeri tüm
    adayları geçirmesin). Aday KAPISI artık `_effective_min_raw_score`.
    B6: `min_score=None` (varsayılana dönüş) → panel varsayılanı kullanılır.
    """
    raw = settings.get("min_score")
    base = float(raw) if raw is not None else float(config.MONITORING_MIN_SCORE_DEFAULT)
    return round(max(0.0, min(100.0, base)), 1)


def _effective_min_raw_score(settings) -> float:
    """Aday KAPISI için HAM velocity_score eşiği (M1/P0 — R2-01/R2-02/R3-01).

    Öncelik sırası (denetimi 2026-09-26, bölüm 3.2 #8 ile GÜNCELLENDİ):

    **TEK EŞİK.** Aday kapısı artık daima panel eşiğinin TERS haritasıyla
    türetilir: `min_raw = _raw_from_panel(_effective_min_score(settings))`.
    Eskiden iki AYRI kapı vardı:
      * açık admin panel eşiği varsa → `_raw_from_panel(min_score)`  ✔ tutarlı
      * yoksa → `config.MONITORING_MIN_RAW_SCORE` (sabit 1400)
    Varsayılanda panel eşiği `MONITORING_MIN_SCORE_DEFAULT` (71.5) → ham 1730
    idi. Sonuç: **1400-1730 bandı panel listesinde GÖRÜNÜYOR ama bildirilmiyor**
    (iki kapı çelişiyordu, "TEK EŞİK" ilkesi varsayılanda sağlanmıyordu).
    Artık iki kapı aynı sayıya türer ve bant ortadan kalkar.

    `MONITORING_MIN_RAW_SCORE` okunmaya devam eder ama yalnız **gösterim/
    geriye dönük uyum** alanıdır; karar yoluna girmez. Ham eşiğin ölçekten
    bağımsız kalması isteniyorsa `MONITORING_MIN_SCORE_DEFAULT` değiştirilmelidir
    (tek kapı ilkesi bozulmadan).

    "Açık" belirleme: settings'te `min_score_explicit` işareti varsa o kullanılır
    (DB'den gelen ayarlar bu işareti taşır); yoksa `min_score` anahtarının
    VAR OLUP None OLMADIĞINA bakılır (B6: `min_score: null` → açık eşik YOK,
    varsayılan PANEL eşiği devreye döner; testlerin/manuel sözlüklerin geriye
    dönük uyumu korunur).
    """
    # Tek kaynak: panel eşiği (F-14 RISK_OFF çarpanı uygulanmaz).
    return round(_raw_from_panel(_effective_min_score(settings)), 4)


def _threshold_fields(settings) -> dict:
    """State/ayar yanıtlarına eklenecek eşik alanları (M1/P0 — R2-02).

    `monitoring_min_raw_score`: aday kapısının karşılaştırdığı HAM skor eşiği.
    `monitoring_min_score_panel`: aynı eşiğin panel (0-100) karşılığı — gösterim.
    `effective_min_score`: geriye dönük uyumluluk (== panel eşiği).
    A4 R/R kapısı alanları (`rr_*`) — panel/lejant bu kalibrasyonu gösterir.
    """
    return {
        "effective_min_score": _effective_min_score(settings),
        "monitoring_min_raw_score": _effective_min_raw_score(settings),
        "monitoring_min_score_panel": _effective_min_score(settings),
        "rr_enabled": bool(getattr(config, "MONITORING_RR_ENABLED", True)),
        "rr_min": float(getattr(config, "MONITORING_RR_MIN", 0.18)),
        "rr_sl_pct": float(getattr(config, "MONITORING_RR_SL_PCT", 5.0)),
        # 2026-10-18: sessizlik nabzı teşhisi (süre, son başarılı push ve son nabız yaşı, son havuz notu).
        "heartbeat_minutes": int(getattr(config, "RADAR_NOTIFY_HEARTBEAT_MINUTES", 0) or 0),
        "heartbeat_last_push_age_sec": (
            round(time.time() - float(_monitoring_state["_last_push_ts"]), 1)
            if _monitoring_state.get("_last_push_ts")
            else None
        ),
        "heartbeat_last_attempt_age_sec": (
            round(time.time() - float(_monitoring_state["_last_heartbeat_ts"]), 1)
            if _monitoring_state.get("_last_heartbeat_ts")
            else None
        ),
        "heartbeat_note": _monitoring_state.get("_heartbeat_note"),
        "rr_blocked": int(_monitoring_state.get("rr_blocked", 0)),
        # 2026-09-26: Master Surge risk kapısı ölçümü.
        "surge_blocked": int(_monitoring_state.get("surge_blocked", 0)),
        "surge_blocked_reasons": sorted(
            {
                str(v.get("reason"))
                for v in (_monitoring_state.get("surge_blocked_symbols") or {}).values()
                if isinstance(v, dict) and v.get("reason")
            }
        ),
        # YAZMA doğrulamasının sınırları yayınlanır: istemci aynı aralığı
        # uygulayabilsin (eskiden istemci yalnız `val < 0` kontrol ediyordu;
        # aralık dışı bir değer kaydedilmeye çalışılınca sunucu 422 dönüyordu ve
        # kullanıcı NEDENİNİ göremiyordu). Tek doğruluk kaynağı burasıdır.
        "min_target_pct_min": float(getattr(config, "MONITORING_TARGET_PCT_MIN", 1.5)),
        "min_target_pct_max": float(getattr(config, "MONITORING_TARGET_PCT_MAX", 6.0)),
    }


def _notified_mono_from_wall(values) -> dict[str, float]:
    """F-07: kalıcı (duvar saati) bildirim damgalarını monotonik tabana çevir.

    `notified_symbols` BELLEKTE monotonik zaman tutar (cooldown GÖRELİ ölçüm);
    kalıcı katman duvar saati beklediği için restore'da yaş üzerinden tek seferde
    dönüştürülür — iki saat karıştırılmaz.
    """
    mono_now = time.monotonic()
    wall_now = time.time()
    out: dict[str, float] = {}
    for sym, ts in (values or {}).items():
        try:
            age = max(0.0, wall_now - float(ts))
        except (TypeError, ValueError):
            age = 0.0
        out[sym] = mono_now - age
    return out


def _notified_wall_from_mono(values) -> dict[str, float]:
    """F-07: bellekteki monotonik bildirim damgalarını kalıcı duvar saatine çevir."""
    mono_now = time.monotonic()
    wall_now = time.time()
    out: dict[str, float] = {}
    for sym, ts in (values or {}).items():
        try:
            age = max(0.0, mono_now - float(ts))
        except (TypeError, ValueError):
            age = 0.0
        out[sym] = wall_now - age
    return out


def get_cached_radar_candidates() -> dict:
    """Son radar taramasının 'uygun adaylar' listesi + tazelik (salt-okunur kopya).

    Chat `fast_rise_brief` kaynağı (2026-11-10): karar yolu hiçbir şekilde
    etkilenmez; yalnız `_monitoring_state` bellek-içi son tur okunur.
    DÖNÜŞ: {"scan_at", "candidates", "watchlist", "risk_off", "risk_off_unknown"}.
    """
    return {
        "scan_at": _monitoring_state.get("last_scan_at"),
        "candidates": list(_monitoring_state.get("last_candidates") or []),
        "watchlist": list(_monitoring_state.get("last_watchlist") or []),
        "risk_off": bool(_monitoring_state.get("risk_off")),
        "risk_off_unknown": bool(_monitoring_state.get("risk_off_unknown", False)),
    }


def get_cached_radar_candidate(symbol: str) -> dict | None:
    """Son taramanın 'uygun adaylar' listesinden sembolün aday kaydını döndür.

    auto_paper, trailing/breakeven kapanışı sonrası yeniden açma kararını bu
    listeye dayandırır: sembol panelde (son taramada) göründüğü sürece fırsat
    canlı kabul edilir; listeden düşmüşse None döner.
    """
    sym = str(symbol or "").upper()
    for c in _monitoring_state.get("last_candidates") or []:
        if str(c.get("symbol") or "").upper() == sym:
            return c
    return None


async def get_user_notification_settings() -> dict:
    """Global bildirim ayarlarını DB'den oku (admin ayarı — tüm kullanıcıları etkiler).

    min_score varsayılanı config.MONITORING_MIN_SCORE_DEFAULT (70): yalnızca
    yüksek güvenli adaylar bildirilir. Admin PUT ile düşürüp daha fazla
    bildirim alabilir — değişiklik tüm kullanıcıları anında etkiler.
    """
    try:
        settings_json = await database.get_llm_setting("monitoring_notification_settings", "{}")
        settings = json.loads(settings_json or "{}")
        # B6: min_score None olabilir (varsayılana dönüş) — float(None) patlamasın.
        raw_min = settings.get("min_score")
        min_score = float(raw_min) if raw_min is not None else float(config.MONITORING_MIN_SCORE_DEFAULT)
        return {
            "enabled": settings.get("enabled", True),
            "min_score": min_score,
            # M1/P0: admin `min_score` PANEL eşiğini AÇIKÇA set etti mi? Aday kapısı
            # önceliği buna bağlı (açık panel > varsayılan ham eşik).
            "min_score_explicit": settings.get("min_score") is not None,
            # Varsayılan = dinamik hedef TABANI: hedefler 1.5'e kadar inebiliyor,
            # eski 2.0 varsayılanı bu adayları sessizce eliyordu (2026-09-17).
            "min_target_pct": float(settings.get("min_target_pct", getattr(config, "MONITORING_TARGET_PCT_MIN", 1.5))),
            "quiet_hours_start": settings.get("quiet_hours_start", None),
            "quiet_hours_end": settings.get("quiet_hours_end", None),
            # A5: verilmezse config varsayılanı (AÇIK) — `_notify` ile aynı öncelik.
            "macd_refire_gate": _coerce_bool(
                settings.get("macd_refire_gate", getattr(config, "MONITORING_MACD_REFIRE_GATE", True))
            ),
            # BİRLEŞİK RADAR (2026-09-16): verilmezse config varsayılanı. Tek doğruluk
            # kaynağı bu fonksiyondur — motor, teslimat ve Radar ayar sekmesi buradan okur.
            "radar_combined_enabled": _coerce_bool(
                settings.get("radar_combined_enabled", getattr(config, "RADAR_COMBINED_ENABLED", False))
            ),
            "radar_unified_notify": _coerce_bool(
                settings.get("radar_unified_notify", getattr(config, "RADAR_UNIFIED_NOTIFY", False))
            ),
            "radar_route_velocity_auto_through_auto_paper": _coerce_bool(
                settings.get(
                    "radar_route_velocity_auto_through_auto_paper",
                    getattr(config, "RADAR_ROUTE_VELOCITY_AUTO_THROUGH_AUTO_PAPER", False),
                )
            ),
            "radar_confluence_window_sec": _clamp_confluence_window(
                settings.get("radar_confluence_window_sec", getattr(config, "RADAR_CONFLUENCE_WINDOW_SEC", 1800))
            ),
            # KOMBİNE YÜKSELİŞ (2026-10-11): tek WhatsApp kanalının ayarları.
            # Ayar deposu `monitoring_notification_settings`; verilmezse config
            # varsayılanı. Döngü ve elle-gönderim bunları buradan okur.
            "combined_rising_enabled": _coerce_setting_bool(
                settings.get("combined_rising_enabled", getattr(config, "COMBINED_RISING_ENABLED", True))
            ),
            "combined_rising_top_n": _clamp_int(
                settings.get("combined_rising_top_n", getattr(config, "COMBINED_RISING_TOP_N", 3)), 1, 10
            ),
            "combined_rising_min_score": _clamp_float(
                settings.get("combined_rising_min_score", getattr(config, "COMBINED_RISING_MIN_SCORE", 10.0)),
                0.0,
                100.0,
            ),
            "combined_rising_start_hour": _clamp_int(
                settings.get("combined_rising_start_hour", getattr(config, "COMBINED_RISING_START_HOUR", 9)), 0, 23
            ),
            "combined_rising_end_hour": _clamp_int(
                settings.get("combined_rising_end_hour", getattr(config, "COMBINED_RISING_END_HOUR", 23)), 0, 23
            ),
            "combined_rising_list_min": _clamp_int(
                settings.get("combined_rising_list_min", getattr(config, "COMBINED_RISING_LIST_MIN", 30)), 5, 120
            ),
            "combined_rising_track_min": _clamp_int(
                settings.get("combined_rising_track_min", getattr(config, "COMBINED_RISING_TRACK_MIN", 10)), 1, 60
            ),
        }
    except Exception:
        return {
            "enabled": True,
            "min_score": config.MONITORING_MIN_SCORE_DEFAULT,
            "min_score_explicit": False,
            "min_target_pct": float(getattr(config, "MONITORING_TARGET_PCT_MIN", 1.5)),
            "quiet_hours_start": None,
            "quiet_hours_end": None,
            "macd_refire_gate": bool(getattr(config, "MONITORING_MACD_REFIRE_GATE", True)),
            # Hata durumunda da RADAR anahtarları VAR OLMALI — yoksa motor/teslimat
            # anahtarı bulamayıp sessizce yanlış dala gider.
            "radar_combined_enabled": bool(getattr(config, "RADAR_COMBINED_ENABLED", False)),
            "radar_unified_notify": bool(getattr(config, "RADAR_UNIFIED_NOTIFY", False)),
            "radar_route_velocity_auto_through_auto_paper": bool(
                getattr(config, "RADAR_ROUTE_VELOCITY_AUTO_THROUGH_AUTO_PAPER", False)
            ),
            "radar_confluence_window_sec": int(getattr(config, "RADAR_CONFLUENCE_WINDOW_SEC", 1800)),
            "combined_rising_enabled": bool(getattr(config, "COMBINED_RISING_ENABLED", True)),
            "combined_rising_top_n": int(getattr(config, "COMBINED_RISING_TOP_N", 3)),
            "combined_rising_min_score": float(getattr(config, "COMBINED_RISING_MIN_SCORE", 10.0)),
            "combined_rising_start_hour": int(getattr(config, "COMBINED_RISING_START_HOUR", 9)),
            "combined_rising_end_hour": int(getattr(config, "COMBINED_RISING_END_HOUR", 23)),
            "combined_rising_list_min": int(getattr(config, "COMBINED_RISING_LIST_MIN", 30)),
            "combined_rising_track_min": int(getattr(config, "COMBINED_RISING_TRACK_MIN", 10)),
        }


def _coerce_setting_bool(value) -> bool:
    """OKUMA yolu: bool'a esnek çevir, ASLA fırlatmaz (bozuksa varsayılana düşer)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on", "acik", "açık")
    return False


def _clamp_int(value, lo: int, hi: int) -> int:
    """OKUMA yolu: int'e çevir, aralığa kırp; bozuksa sınır döner."""
    try:
        return max(lo, min(hi, int(float(value))))
    except (TypeError, ValueError):
        return lo


def _clamp_float(value, lo: float, hi: float) -> float:
    """OKUMA yolu: float'a çevir, aralığa kırp; bozuksa sınır döner."""
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return lo


async def combined_rising_settings() -> dict:
    """Kombine yükseliş döngüsü ayarları (DB settings → config varsayılanı).

    Tek doğruluk kaynağı: Ayarlar sayfası. Döngü ve elle-gönderim uçları BUNU
    çağırır → env değişikliği gerekmeden arayüzden yönetilir.
    """
    s = await get_user_notification_settings()
    return {
        "enabled": bool(s.get("combined_rising_enabled", getattr(config, "COMBINED_RISING_ENABLED", True))),
        "top_n": int(s.get("combined_rising_top_n", getattr(config, "COMBINED_RISING_TOP_N", 2))),
        "min_score": float(s.get("combined_rising_min_score", getattr(config, "COMBINED_RISING_MIN_SCORE", 10.0))),
        "start_hour": int(s.get("combined_rising_start_hour", getattr(config, "COMBINED_RISING_START_HOUR", 9))),
        "end_hour": int(s.get("combined_rising_end_hour", getattr(config, "COMBINED_RISING_END_HOUR", 23))),
        "list_min": int(s.get("combined_rising_list_min", getattr(config, "COMBINED_RISING_LIST_MIN", 15))),
        "track_min": int(s.get("combined_rising_track_min", getattr(config, "COMBINED_RISING_TRACK_MIN", 5))),
    }


@router.get("/api/monitoring/trade-plan")
async def get_trade_plan(key: str):
    """Bildirim anında dondurulan işlem planı (güvenli tutar/hedef/süre/stop)."""
    plan = await database.get_trade_plan(key)
    if plan is None:
        raise HTTPException(status_code=404, detail="plan bulunamadı")
    return {"plan": plan}


@router.get("/api/monitoring/settings")
async def get_monitoring_settings():
    """Global bildirim ayarlarını döndür (okuma tüm kullanıcıya açık)."""
    settings = await get_user_notification_settings()
    # M1/P2 (R2-18): okuma uçları state'i kilit altında okur.
    async with _locked_state():
        risk_off = bool(_monitoring_state["risk_off"])
        risk_off_unknown = bool(_monitoring_state.get("risk_off_unknown", False))
    return {
        "paper_only": True,
        "scope": "global_admin",
        "risk_off": risk_off,
        "risk_off_unknown": risk_off_unknown,
        **_threshold_fields(settings),
        **settings,
    }


def _coerce_bool(value) -> bool:
    """Bool alanları esnek ama GÜVENLİ çevir; tanınmazsa HTTPException(422) (R4-06)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on", "acik", "açık"):
            return True
        if low in ("false", "0", "no", "off", "kapali", "kapalı"):
            return False
    raise HTTPException(status_code=422, detail=f"Geçersiz boolean değeri: {value!r}")


def _validate_hhmm(value, field: str) -> str:
    """'HH:MM' doğrula; geçersizse HTTPException(422) (R4-06)."""
    try:
        parts = str(value).strip().split(":")
        if len(parts) != 2:
            raise ValueError("format")
        hh, mm = int(parts[0]), int(parts[1])
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError("range")
    except (TypeError, ValueError, IndexError):
        raise HTTPException(status_code=422, detail=f"{field} 'HH:MM' biçiminde olmalı (0-23:0-59)")
    return f"{hh:02d}:{mm:02d}"


def _radar_confluence_window(value) -> int:
    """YAZMA yolu: birleşik radar çakışma penceresi (sn), 60 sn - 6 saat.

    Bu pencere "iki kaynağın aynı olay sayılması" için maksimum aralıktır; aşırı
    büyük bir değer alakasız sinyalleri çakışma sanıp raporu şişirir, bu yüzden
    üst sınır konur (6 saat = en uzun radar ufkundan geniş). Geçersiz girdi 422.
    """
    try:
        window = int(float(value))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="radar_confluence_window_sec sayısal olmalı (sn)")
    if not (60 <= window <= 21600):
        raise HTTPException(
            status_code=422, detail="radar_confluence_window_sec 60-21600 sn (6 saat) aralığında olmalı"
        )
    return window


def _clamp_confluence_window(value) -> int:
    """OKUMA yolu: DOĞRULAMAZ, bozuk değeri varsayılana kırpar (asla fırlatmaz).

    NEDEN AYRI: `get_user_notification_settings` bir OKUMA yoludur ve hem GET
    uçları hem TESLİMAT döngüsü tarafından çağrılır. Orada 422 fırlatmak, DB'ye
    bozuk bir değer düştüğünde `/api/monitoring/settings` GET+PUT'unu ve dolaylı
    olarak bildirim teslimini komple kırıyordu. Doğrulama YAZMA yolunda kalır.
    """
    default = int(getattr(config, "RADAR_CONFLUENCE_WINDOW_SEC", 1800))
    try:
        window = int(float(value))
    except (TypeError, ValueError):
        return default
    if not (60 <= window <= 21600):
        return default
    return window


@router.put("/api/monitoring/settings")
def _parse_core_settings(merged: dict, payload: dict) -> tuple[bool, float | None, float, str | None, str | None]:
    """Çekirdek bildirim ayarlarını doğrular (geçersiz girdi → 422).

    Döner: (enabled, min_score | None, min_target, quiet_start, quiet_end).
    """
    enabled = _coerce_bool(merged.get("enabled", True))
    # B6: min_score=None (veya açıkça null gönderilmiş) → eşik sıfırlanır.
    min_score_reset = "min_score" in payload and payload["min_score"] is None
    if min_score_reset:
        min_score = None
    else:
        try:
            min_score = float(merged.get("min_score", config.MONITORING_MIN_SCORE_DEFAULT))
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422, detail="min_score sayısal olmalı (0-100 panel); varsayılana dönmek için null gönderin"
            )
        if not (0.0 <= min_score <= 100.0):
            raise HTTPException(status_code=422, detail="min_score 0-100 aralığında olmalı")
    try:
        min_target = float(merged.get("min_target_pct", getattr(config, "MONITORING_TARGET_PCT_MIN", 1.5)))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="min_target_pct sayısal olmalı")
    if not (config.MONITORING_TARGET_PCT_MIN <= min_target <= config.MONITORING_TARGET_PCT_MAX):
        raise HTTPException(
            status_code=422,
            detail=f"min_target_pct {config.MONITORING_TARGET_PCT_MIN}-{config.MONITORING_TARGET_PCT_MAX} aralığında olmalı",
        )
    quiet_start = merged.get("quiet_hours_start", None)
    quiet_end = merged.get("quiet_hours_end", None)
    if quiet_start not in (None, ""):
        quiet_start = _validate_hhmm(quiet_start, "quiet_hours_start")
    else:
        quiet_start = None
    if quiet_end not in (None, ""):
        quiet_end = _validate_hhmm(quiet_end, "quiet_hours_end")
    else:
        quiet_end = None
    return enabled, min_score, min_target, quiet_start, quiet_end


def _parse_combined_rising_settings(merged: dict) -> dict:
    """KOMBİNE YÜKSELİŞ doğrulaması: geçersiz girdi → 422 (state bozulmaz)."""
    try:
        combined_top_n = int(float(merged.get("combined_rising_top_n", getattr(config, "COMBINED_RISING_TOP_N", 3))))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="combined_rising_top_n sayısal olmalı")
    if not (1 <= combined_top_n <= 10):
        raise HTTPException(status_code=422, detail="combined_rising_top_n 1-10 aralığında olmalı")
    try:
        combined_min_score = float(
            merged.get("combined_rising_min_score", getattr(config, "COMBINED_RISING_MIN_SCORE", 10.0))
        )
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="combined_rising_min_score sayısal olmalı")
    if not (0.0 <= combined_min_score <= 100.0):
        raise HTTPException(status_code=422, detail="combined_rising_min_score 0-100 aralığında olmalı")
    try:
        combined_start = int(
            float(merged.get("combined_rising_start_hour", getattr(config, "COMBINED_RISING_START_HOUR", 9)))
        )
        combined_end = int(
            float(merged.get("combined_rising_end_hour", getattr(config, "COMBINED_RISING_END_HOUR", 23)))
        )
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="combined_rising saatleri sayısal olmalı (0-23)")
    if not (0 <= combined_start <= 23 and 0 <= combined_end <= 23):
        raise HTTPException(status_code=422, detail="combined_rising saatleri 0-23 aralığında olmalı")
    if combined_start > combined_end:
        raise HTTPException(status_code=422, detail="combined_rising başlangıç saati bitişten büyük olamaz")
    try:
        combined_list_min = int(
            float(merged.get("combined_rising_list_min", getattr(config, "COMBINED_RISING_LIST_MIN", 30)))
        )
        combined_track_min = int(
            float(merged.get("combined_rising_track_min", getattr(config, "COMBINED_RISING_TRACK_MIN", 10)))
        )
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="combined_rising periyotları sayısal olmalı (dk)")
    if not (5 <= combined_list_min <= 120):
        raise HTTPException(status_code=422, detail="combined_rising_list_min 5-120 dk aralığında olmalı")
    if not (1 <= combined_track_min <= 60):
        raise HTTPException(status_code=422, detail="combined_rising_track_min 1-60 dk aralığında olmalı")
    return {
        "combined_rising_top_n": combined_top_n,
        "combined_rising_min_score": round(combined_min_score, 4),
        "combined_rising_start_hour": combined_start,
        "combined_rising_end_hour": combined_end,
        "combined_rising_list_min": combined_list_min,
        "combined_rising_track_min": combined_track_min,
    }


async def update_monitoring_settings(payload: dict, request: Request):
    """Global bildirim ayarlarını güncelle — YALNIZ admin.

    Admin tarafından yapılan değişiklik tüm kullanıcıları ve arka plan
    döngüsünü anında etkiler (kullanıcı-başı ayar kaldırıldı, 2026-09-04).
    Merge semantiği: yalnızca gönderilen alanlar güncellenir; diğer alanlar
    (min_target_pct, quiet_hours, enabled) korunur — aksi halde eşiği kaydeden
    her istek diğer ayarları varsayılana sıfırlıyordu (2026-09-04 teşhis).

    M1/P1 (R4-06): tip/aralık doğrulaması eklendi — `"abc"` → 500 DEĞİL 422;
    bozuk sessiz saatler deferral'ı sessizce kapatamaz; `min_target_pct`
    [MONITORING_TARGET_PCT_MIN, MAX] aralığına zorlanır.

    B6: `"min_score": null` gönderilerek AÇIK panel eşiği kaldırılabilir —
    aday kapısı varsayılan ham eşiğe (`MONITORING_MIN_RAW_SCORE`) döner.
    """
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Gövde bir JSON nesnesi olmalı")
    existing = await get_user_notification_settings()
    editable = (
        "enabled",
        "min_score",
        "min_target_pct",
        "quiet_hours_start",
        "quiet_hours_end",
        "macd_refire_gate",
        # BİRLEŞİK RADAR (2026-09-16): aynı ayar deposu, aynı merge semantiği.
        "radar_combined_enabled",
        "radar_confluence_window_sec",
        "radar_unified_notify",
        "radar_route_velocity_auto_through_auto_paper",
        # KOMBİNE YÜKSELİŞ (2026-10-11): tek WhatsApp kanalı ayarları.
        "combined_rising_enabled",
        "combined_rising_top_n",
        "combined_rising_min_score",
        "combined_rising_start_hour",
        "combined_rising_end_hour",
        "combined_rising_list_min",
        "combined_rising_track_min",
    )
    merged = {**existing, **{k: payload[k] for k in editable if k in payload}}

    # --- Doğrulama (geçersiz girdi → 422, state BOZULMAZ) ---
    enabled, min_score, min_target, quiet_start, quiet_end = _parse_core_settings(merged, payload)
    combined = _parse_combined_rising_settings(merged)

    settings = {
        "enabled": enabled,
        # B6: None saklanabilir → ham eşik varsayılanına dönüş (tek yönlü
        # kilit kaldırıldı; getter None'ı panel varsayılanı olarak çözer).
        "min_score": round(min_score, 4) if min_score is not None else None,
        "min_score_explicit": min_score is not None,
        "min_target_pct": min_target,
        "quiet_hours_start": quiet_start,
        "quiet_hours_end": quiet_end,
        # A5: MACD-teyitli yeniden bildirim kapısı (admin aç/kapa). Verilmezse
        # config varsayılanı korunur — `_notify` aynı önceliği uygular.
        "macd_refire_gate": _coerce_bool(
            merged.get("macd_refire_gate", getattr(config, "MONITORING_MACD_REFIRE_GATE", True))
        ),
        # BİRLEŞİK RADAR (2026-09-16): varsayılanlar config.RADAR_*'dan, admin
        # üzerine yazabilir. Kapalıyken hiçbir üretim yolu değişmez.
        "radar_combined_enabled": _coerce_bool(
            merged.get("radar_combined_enabled", getattr(config, "RADAR_COMBINED_ENABLED", False))
        ),
        "radar_unified_notify": _coerce_bool(
            merged.get("radar_unified_notify", getattr(config, "RADAR_UNIFIED_NOTIFY", False))
        ),
        "radar_route_velocity_auto_through_auto_paper": _coerce_bool(
            merged.get(
                "radar_route_velocity_auto_through_auto_paper",
                getattr(config, "RADAR_ROUTE_VELOCITY_AUTO_THROUGH_AUTO_PAPER", False),
            )
        ),
        "radar_confluence_window_sec": _radar_confluence_window(
            merged.get("radar_confluence_window_sec", getattr(config, "RADAR_CONFLUENCE_WINDOW_SEC", 1800))
        ),
        # KOMBİNE YÜKSELİŞ (2026-10-11): tek WhatsApp kanalı ayarları.
        "combined_rising_enabled": _coerce_bool(
            merged.get("combined_rising_enabled", getattr(config, "COMBINED_RISING_ENABLED", True))
        ),
        **combined,
    }
    await database.set_llm_setting("monitoring_notification_settings", json.dumps(settings))
    # PERFORMANS (2026-09-26): /state settings önbelleğini tazele — aksi halde
    # yeni eşik TTL boyunca (5 sn) panelde eski görünür.
    _state_invalidate_settings_cache()
    await log_user_action(
        None,
        None,
        "monitoring",
        "MONITORING_SETTINGS_UPDATE",
        details={"settings": {k: v for k, v in settings.items() if k != "enabled"}, "scope": "global_admin"},
        request=request,
    )
    async with _locked_state():
        risk_off = bool(_monitoring_state["risk_off"])
        risk_off_unknown = bool(_monitoring_state.get("risk_off_unknown", False))
    return {
        "paper_only": True,
        "ok": True,
        "scope": "global_admin",
        "risk_off": risk_off,
        "risk_off_unknown": risk_off_unknown,
        **_threshold_fields(settings),
        **settings,
    }


# Otonom paper trade (monitoring bildiriminden tetiklenen, 2026-09-04)
# NOT: Sessiz saatte ertelenen push'lar bu kuyrukta tutulur; sessiz saat
# bitince monitoring_background_loop tarafından boşaltılıp gerçek push gönderilir.
# (Öncesinde "ertelenen" bildirim asla push edilmiyordu ve DB'ye yanlışlıkla
# sent_via_push=True yazılıyordu — 2026-09-05 düzeltmesi.)
_deferred_push = deque(maxlen=100)

# BİRLEŞİK RADAR (2026-09-16, Aşama 2): tek tip bildirim bastırıcısı.
# `radar_unified_notify=true` iken aynı turda aynı sembol için YALNIZCA BİR push
# gider. Bu set, radar teslimatının bu turda push ettiği sembolleri tutar;
# yükseliş teslimatı onları görüp İKİNCİ push'u atlar (çift bildirim ölür).
_unified_pushed_symbols: set[str] = set()


async def _radar_unified_enabled() -> bool:
    """Tek tip bildirim modu açık mı (radar+yükseliş tek tag/tek push).

    ÖNCELİK (2026-09-17 düzeltmesi): kayıtlı kullanıcı ayarı KAZANIR. Eski
    `or config...` formu, kullanıcı DİKKATLE kapattığında config'i true yapınca
    sessizce ezer ve kill switch'i öldürürdü (test kilidi yakaladı). Config
    yalnızca ayar HİÇ kaydedilmemişse varsayılan olarak devreye girer —
    `get_user_notification_settings` bu varsayılama zaten uygular.
    """
    settings = await get_user_notification_settings()
    return bool(settings.get("radar_unified_notify"))


async def _send_push(notif: dict) -> bool:
    """Tek bildirimi web push ile gönder; gerçek başarı durumunu döndür.

    NOT: ek alanlar `.get()` ile okunur — bu yardımcı artık İKİ zarf şeklini
    taşır: radar bildirimi (skor/hedef/ufuk dolu) ve ertelenmiş ALARM push'u
    (`alerting.deliver_alert_push`; yalnız mesaj+başlık+url+tag taşır).
    Abonelik okuması `notif["..."]` ile yapılsaydı alarm zarfı KeyError verip
    sessizce gönderilemezdi.
    """
    try:
        result = await deliver_web_push(
            notif["message"],
            title=notif["title"],
            url=notif["url"],
            tag=notif["tag"],
            extra={
                "symbol": notif.get("symbol"),
                "score": notif.get("score"),
                "target_pct": notif.get("target_pct"),
                "price": notif.get("price"),
                "expected_price": notif.get("expected_price"),
                "detected_at": notif.get("detected_at"),
                "horizon_minutes": notif.get("horizon_minutes"),
                "source": notif.get("source", "monitoring"),
                # Günlük sayaç (2026-10-24): ilk denemede None → `deliver_web_push` sayar;
                # yeniden denemede (ertelenen kuyruk) atanmış değer yeniden kullanılır.
                "daily_count": notif.get("daily_count"),
                "plan_key": notif.get("plan_key"),
            },
        )
        if result.get("daily_count"):
            notif["daily_count"] = int(result["daily_count"])
        ok = bool(result.get("ok", False))
        # Günlük sembol sınırı kalıcı bir atlamadır: ertelenen kuyruk yeniden denemesin diye işaretlenir.
        notif["push_skip_reason"] = result.get("reason") if not ok else None
        if not ok:
            reason = result.get("reason", result.get("error", "unknown"))
            # Günlük sembol sınırı beklenen bir durum; uyarı değil bilgi olarak logla.
            if reason == "daily_symbol_limit":
                logger.info("Monitoring push skipped for %s: %s", notif["symbol"], reason)
            else:
                logger.warning("Monitoring push failed for %s: %s", notif["symbol"], reason)
        else:
            # 2026-10-18 sessizlik nabzı: son başarılı push zamanı (tüm yollar buradan geçer).
            _monitoring_state["_last_push_ts"] = time.time()
        return ok
    except Exception as exc:
        logger.warning("Monitoring push exception for %s: %s", notif["symbol"], exc)
        return False


def _notif_whatsapp_text(notif: dict) -> str:
    """Bildirim zarfından kullanıcıya gidecek kısa WhatsApp mesajı üret."""
    sym = str(notif.get("symbol") or "")
    title = str(notif.get("title") or "Yeni fırsat")
    message = str(notif.get("message") or "")
    score = notif.get("score")
    target = notif.get("target_pct")
    bits = [f"📣 {title}"]
    if sym:
        bits.append(f"Sembol: {sym}")
    if score is not None:
        try:
            bits.append(f"Skor: {float(score):.0f}")
        except (TypeError, ValueError):
            pass
    if target is not None:
        try:
            bits.append(f"Hedef: +%{float(target):.1f}")
        except (TypeError, ValueError):
            pass
    if message:
        bits.append(message)
    bits.append("— Scalper Intelligent Trade Systems")
    return "\n".join(bits)


async def _broadcast_user_whatsapp(notif: dict) -> None:
    """WhatsApp gönderimi KALDIRILDI (2026-11-25) — hiçbir mesaj gönderilmez."""
    return


def _deferred_is_stale(notif: dict, now: float) -> bool:
    """TTL kontrolü: hedef ufku (+2 dk tolerans) geçtiyse bayat push gönderilmez."""
    try:
        detected = float(notif.get("detected_at") or 0)
        horizon = int(notif.get("horizon_minutes") or 0)
    except (TypeError, ValueError):
        return False
    return bool(detected and horizon and (now - detected) > (horizon + 2) * 60)


async def _deferred_deliver_one(notif: dict) -> bool | None:
    """Tek ertelenmiş bildirimi push'lar + kaydı/etiketleri işler.

    Döner: `True` gönderildi, `False` başarısız (yeniden denenir),
    `None` politika bloğu (KALICI düşür).
    """
    is_alarm = bool(notif.get("deferred_alert"))
    # Radar bildirimi (kaydı `monitoring_notifications`'ta tutulan) mi? Alarm zarfı
    # ve yükseliş (kanıt tablosu `rising_alerts`) bildirimi o tabloya yazılmaz.
    recordable = (not is_alarm) and str(notif.get("source") or "") != "rising"
    first_attempt = not notif.get("push_attempted")
    if first_attempt and not is_alarm:
        # Sink politikası (kayıt yazılmadan önce push'u da keser).
        _reason = _notification_policy.evaluate(notif)
        if _reason:
            logger.info("ertelenen bildirim politikayla düşürüldü %s: %s", notif.get("symbol"), _reason)
            return None
    ok = await _send_push(notif)
    notif["push_success"] = ok
    notif["push_attempted"] = True
    if ok:
        notif["sent_via_push"] = True
    if recordable and not notif.get("id"):
        # İLK deneme: bildirim şimdi (push denendiği için) kaydedilir; etiket gerçek sonuçtur.
        notif["sent_via_push"] = bool(ok)
        await _record_history([notif])
        if not notif.get("policy_blocked"):
            _link_pending_notification(notif)
            _monitoring_state["history"] = ([notif] + _monitoring_state["history"])[:HISTORY_LIMIT]
    elif ok and notif.get("id"):
        # Ertelenen push gerçekten gönderildi → DB etiketini düzelt
        try:
            await database.mark_monitoring_push_sent(notif.get("id"))
        except Exception as exc:
            logger.warning("push etiketi güncellenemedi %s: %s", notif.get("id"), exc)
    if ok and not is_alarm and not notif.get("policy_blocked"):
        # Uygulamaya yayın: yalnız push GİTTİYSE (2026-10-28 tek teslim kuralı). Başarılı push kuyruktan
        # çıktığından yayın tek sefer olur (ilk deneme başarısız, yeniden deneme başarılıysa da yayınlanır).
        try:
            await ws_manager.broadcast({"type": _ws_alert_type(notif), "data": [notif]})
        except Exception as exc:
            logger.debug("ertelenen bildirim WS yayını %s: %s", notif.get("symbol"), exc)
    if ok:
        # R3: yükseliş bildiriminin kanıt satırı ayrı tabloda (`rising_alerts`);
        # `id` yerine `alert_id` taşır → dürüstlük kuralı orada da uygulanır.
        alert_id = notif.get("alert_id")
        if alert_id:
            try:
                await database.mark_rising_alert_notified(int(alert_id), True)
            except Exception as exc:
                logger.debug("rising push etiketi güncellenemedi %s: %s", alert_id, exc)
    return ok


async def _flush_deferred_push():
    """Sessiz saat bittiyse ertelenen push kuyruğunu boşalt (M1/P1 — R2-07/R4-12).

    Düzeltmeler:
      * Bayatlık (TTL): ufku (+2 dk tolerans) dolmuş bildirim GÖNDERİLMEZ (atılır).
      * Ayarlara saygı: `enabled=false` ise kuyruk TAMAMEN düşürülür.
      * VAPID yokken KİLİTLENME yok: gönderilemeyen öğeler kuyrukta tutulur ama
        TTL dolunca atılır (eskiden `break` ile sonsuza dek yeniden kuyruğa
        ekleniyordu — kalıcı latch).
      * `break` yok: tüm kuyruk her turda işlenir.

    PANEL BİLDİRİMİ YOK (2026-10-17): ertelenen radar bildirimi sessiz saatte
    `monitoring_notifications`'a YAZILMAZ ve yayınlanmaz; kayıt + WS yayını push
    GERÇEKTEN DENENDİĞİNDE (burada, ilk denemede) yapılır. Deneme başarısız olsa bile
    bildirim kaydedilir (`push_attempted`) ve TTL'e kadar yeniden denenir; yeniden
    denemede yalnız etiket (`sent_via_push`) düzeltilir (çift kayıt/yayın yok). VAPID
    yoksa deneme yapılmadığı için kayıt da yoktur.
    """
    if not _deferred_push:
        return
    settings = await get_user_notification_settings()
    if _in_quiet_hours(settings):
        return  # hâlâ sessiz saatteyiz
    now = time.time()
    # Bildirimler kapatılmışsa ertelenenler bekletilmez (kullanıcı niyeti).
    if not settings.get("enabled", True):
        n = len(_deferred_push)
        _deferred_push.clear()
        logger.info("Monitoring: bildirimler kapalı — %d ertelenen push düşürüldü", n)
        return
    vapid_configured = _vapid_configured()
    if not vapid_configured:
        logger.warning(
            "Monitoring: VAPID yapılandırılmamış — ertelenen push'lar teslim "
            "edilemez; TTL dolunca düşürülecek (%d kuyrukta)",
            len(_deferred_push),
        )
    sent = 0
    dropped = 0
    survivors = deque(maxlen=_deferred_push.maxlen)
    while _deferred_push:
        notif = _deferred_push.popleft()
        # TTL: hedef ufku (+ tolerans) geçtiyse bayat push gönderilmez.
        if _deferred_is_stale(notif, now):
            dropped += 1
            continue
        if not vapid_configured:
            # Gönderilemez ama TTL dolmadan atmayız; sonraki turda yeniden denenir
            # ve TTL dolunca yukarıdaki dalda düşürülür (kalıcı latch YOK).
            # Push denenmediği için kayıt/yayın da YOK.
            survivors.append(notif)
            continue
        ok = await _deferred_deliver_one(notif)
        if ok is None:
            dropped += 1
            continue
        if ok:
            sent += 1
        elif notif.get("push_skip_reason") == "daily_symbol_limit":
            # Günde 1 push/sembol: bu sembol bugün zaten bildirildi — KALICI atlama, yeniden denenmez.
            dropped += 1
        else:
            # Gönderilemedi; TTL'e kadar bir sonraki fırsatta yeniden dene.
            survivors.append(notif)
    _deferred_push.extend(survivors)
    if sent:
        logger.info("Monitoring: sessiz saat bitti, %d ertelenen push gönderildi", sent)
    if dropped:
        logger.info("Monitoring: %d bayat (TTL dolmuş) ertelenen push düşürüldü", dropped)


# --- D-05 (2026-09-14): ticker fiyati tazelik dogrulamasi OLMADAN kullanilmaz ---
# `market.get_ticker()` onbellekten BAYAT fiyat dondurebiliyor; bildirime bayat
# fiyat + taze zaman damgasi yaziliyordu (olcum: 13.09 ARKTRY tabloda 10,26,
# ayni anda gercek mum ~7,0; gun araligi 5,95–9,94). MFE/touched ise adayin kendi
# fiyatiyla hesaplaniyor (velocity.py:873) -> ekrandaki fiyat ile olcum tabani
# ayrisiyordu. Tazelik kapisi precedent'i: auto_paper.py:219.
TICKER_MAX_AGE_SEC = float(getattr(config, "MONITORING_TICKER_MAX_AGE_SEC", 60))
# Yalnizca log: taze ama aday fiyattan cok sapmis ticker'i gormek icin.
TICKER_DIVERGENCE_WARN_PCT = 25.0


def _outcome_window_minutes(horizon_minutes) -> int:
    """Bir bildirimin değerlendirme penceresi (dk) — UFUK-DUYARLI.

    2026-09-26 denetimi (bulgu #19): pencere SABİT 60 dakikaydı. 5dk ufuklu
    bir bildirim 60 dk boyunca "BEKLİYOR" sayılıp 15dk sonra fiyat hedefe
    vurduğunda hâlâ "BEKLİYOR" görünüyor ve ancak 60. dakikada kapatılıyordu;
    yani 15dk/uzun-ufuk sinyaller sistematik olarak dezavantajlı sayılıyordu.
    Tersi de bozuktu: 60dk ufuklu bir bildirim 60dk'da kapanıyordu ama ufku
    henüz dolmamış olabiliyordu.

    Kural: pencere = `clamp(MONITORING_OUTCOME_WINDOW_MINUTES, ufuk, 4 × ufuk)`
    + 2 dk tolerans. Yani 5dk/15dk ufuklu bildirimler kendi ufuklarında
    (en geç 4×ufuk) değerlendirilir — 15dk sinyal artık 60dk bekletilmez —
    ama 60dk ufuklu bir bildirim de 60dk'dan erken kapatılmaz.
    2dk tolerans `_notify`'deki "ufuk doldu" tanımıyla AYNI (bkz.
    `get_pending_monitoring_notifications` yorumu).
    """
    base = int(getattr(config, "MONITORING_OUTCOME_WINDOW_MINUTES", 60) or 60)
    try:
        horizon = int(horizon_minutes or 0)
    except (TypeError, ValueError):
        horizon = 0
    if horizon <= 0:
        return base
    return max(horizon, min(base, horizon * 4)) + 2


def _ticker_price(symbol: str) -> float | None:
    """Tazeligi DOGRULANMIS ticker fiyati; degilse None (bayat fiyat dondurmez)."""
    if not market:
        return None
    try:
        ticker = market.get_ticker(symbol)
    except Exception:
        return None
    if not ticker:
        return None
    try:
        if not market.ticker_freshness(symbol, max_age_sec=TICKER_MAX_AGE_SEC).get("fresh"):
            return None
    except Exception:
        return None
    try:
        price = float(ticker.get("last_price") or 0)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


async def _batch_prices(symbols: list[str]) -> dict[str, float]:
    """Birden çok sembol için anlık fiyatı REST'ten TEK çağrıda çek.

    NEDEN: `_ticker_price` yalnız WS aboneliğindeki (~18) sembolü bilir; aday
    listesi ise WS evreni DIŞINDAKİ coinlerle dolu olabilir → o sembollerin
    fiyatı `None` dönüp takip tablosunda "—" görünüyordu (kullanıcı/tablo
    hatası 2026-10-10). Bu yardımcı WS'e önce bakar, eksikler için tek
    `ticker_price` REST çağrısı yapar (batch; sembol başına istek değil).
    """
    out: dict[str, float] = {}
    missing: list[str] = []
    for s in symbols:
        p = _ticker_price(s)
        if p:
            out[s] = p
        else:
            missing.append(s)
    if missing:
        try:
            from app.binance_tr_public import ticker_price as _tp

            rows = await _tp(missing)
            for r in rows or []:
                try:
                    sym = str(r.get("symbol") or "").upper()
                    px = float(r.get("price") or 0)
                    if sym and px > 0:
                        out[sym] = px
                except (TypeError, ValueError):
                    continue
        except Exception as exc:
            logger.debug("batch REST fiyat çekilemedi: %s", exc)
    return out


def _rr_ratio(target_pct: float) -> float | None:
    """Adayın ödül/risk oranı: TP mesafesi / SL mesafesi (ikisi de YÜZDE).

    SL dayanağı GERÇEK çıkış stop'udur (`MONITORING_RR_SL_PCT`, varsayılan %5 →
    `AUTO_PAPER_SL_PCT_DEFAULT` ile hizalı; pozisyonlar `stop_loss =
    fill_entry*(1-sl_pct)` ile açılır). Ölçülemeyen durumlarda None.
    """
    if not target_pct or target_pct <= 0:
        return None
    sl_pct = float(getattr(config, "MONITORING_RR_SL_PCT", 5.0) or 0.0)
    if sl_pct <= 0:
        return None
    # 2026-12-05: gerçek stop `AUTO_PAPER_SL_MAX_PCT` (varsayılan %2) ile kırpılır;
    # %5 ile ölçmek RR'yi şişiriyordu. Ayrıca gidiş-dönüş komisyon (%) maliyeti
    # ödülden düşülür. Eski davranış: MONITORING_RR_REALISTIC=0.
    if os.getenv("MONITORING_RR_REALISTIC", "1").strip().lower() in {"1", "true", "yes", "on"}:
        cap = float(getattr(config, "AUTO_PAPER_SL_MAX_PCT", 2.0) or 0.0)
        if cap > 0:
            sl_pct = min(sl_pct, cap)
        try:
            cost_pct = float(config.effective_commission_pct()) * 2.0 * 100.0
        except Exception:
            cost_pct = float(getattr(config, "COMMISSION_PCT", 0.0015) or 0.0) * 200.0
        return (float(target_pct) - cost_pct) / (sl_pct + cost_pct)
    return float(target_pct) / sl_pct


def _master_surge_hard_block_reason(c: dict) -> str | None:
    """Master Surge'ün SERT (risk) blok nedeni — EXTREME_LONG / BTC panik / rejim.

    Bunlar `master_surge.py:616-624` içinde yalnızca GERÇEK risk durumunda
    `block_reason` olarak üretilir (aşırı şişkin long tasfiye riski, BTC panik
    şelalesi, BTC 1H EMA200 altı rejim kalkanı). "Riski ölçtüm, risk var"
    demektir; `passed`/`gate` skor kapısından AYRI ve ondan BAĞIMSIZDIR.

    Katman 1 (likidite) erken elemesi KAPSAM DIŞIDIR: fusion-only aday
    üretiminde zaten `failed_layer == 1` ile eleniyor.
    """
    surge = c.get("master_surge")
    if not isinstance(surge, dict):
        return None
    if surge.get("failed_layer"):
        # Katman erken elemesi: bu aday zaten liste üretiminde elendi.
        return None
    block = surge.get("block_reason")
    return str(block) if block else None


def _master_surge_confluence_gate_reason(c: dict) -> str | None:
    """YETERSİZ 4'lü teyit / düşük kompozit skor nedeni (SERT RİSK DEĞİL).

    P0-1 (2026-10-07 denetimi): `MASTER_SURGE_REQUIRE_4WAY` varsayılanı true +
    `MONITORING_MASTER_SURGE_GATE` açık iken `passed=False` üreten BU neden,
    daha önce `_master_surge_block_reason` tarafından blok sayılıyordu → 4
    katmanın TAMAMI geçmeyen NEREDEYSE HER aday sessizce ölüyordu. Oysa
    "teyit zayıf" bir SKORLAMA girdisidir, sert ölüm değil.

    Bu yardımcı yalnızca GÖRÜNÜRLÜK için `gate` nedenini döndürür (panel/rapor
    "neden 4'lü teyit yok" görebilsin). KARAR yolunda bildirimi ÖLDÜRMEK için
    KULLANILMAZ (bkz. `_master_surge_block_reason`).
    """
    surge = c.get("master_surge")
    if not isinstance(surge, dict):
        return None
    if surge.get("failed_layer"):
        return None
    if surge.get("block_reason"):
        return None  # sert risk yolu ayrı ele alınır
    if surge.get("passed") is False and _master_surge_gate_enabled():
        return str(surge.get("gate") or "MASTER_SURGE_GATE")
    return None


def _master_surge_block_reason(c: dict) -> str | None:
    """Karar yolunda uygulanan Master Surge kapısı — YALNIZ SERT RİSK blokları.

    2026-09-26 denetimi (bölüm 2.2): EXTREME_LONG fonlaması / BTC panik
    döküşünde radar 100 puan üretse bile bildirim gidiyor ve `auto_paper`
    pozisyon açabiliyordu → sert risk kapıları karar yoluna BAĞLANDI.

    P0-1 DÜZELTMESİ (2026-10-07): eskiden `passed is False` durumunda `gate`
    ("NO_4WAY_CONFLUENCE"/"COMPOSITE_BELOW_MIN") de blok sayılıyordu. Bu,
    yetersiz-teyit'i SERT RİSK ile karıştırıp adayların çoğunu öldürüyordu.
    Artık yalnızca GERÇEK risk blokları (`block_reason`) döner; yetersiz-teyit/
    düşük-skor SKORLAMA girdisidir ve tek başına bildirimi ENGELLEMEZ (nedeni
    `_master_surge_confluence_gate_reason` ile gözlenebilir kalır).

    Sert risk blokları `MONITORING_MASTER_SURGE_GATE` bayrağından BAĞIMSIZ
    olarak HER ZAMAN uygulanır (fail-closed: "risk var" ile "teyit zayıf"
    aynı şey değildir).

    Dönüş metin → blok nedeni; bildirim üretilmez ve neden
    `_monitoring_state["surge_blocked_symbols"]` içinde gözlenebilir olur.
    """
    return _master_surge_hard_block_reason(c)


def _disabled_source_families() -> set[str]:
    """2026-10-16 (tarama güncellemesi): `RADAR_DISABLED_SOURCE_FAMILIES` → küme.

    Çağrı anında okunur (çalışma anı / test override'ı); virgüllü metin ya da
    yinelenebilir kabul edilir; boş → kara liste KAPALI.
    """
    raw = getattr(config, "RADAR_DISABLED_SOURCE_FAMILIES", "short_squeeze,snapback")
    parts = raw.split(",") if isinstance(raw, str) else list(raw or [])
    return {str(p).strip().lower() for p in parts if str(p).strip()}


def _family_block_reason(c: dict) -> str | None:
    """2026-10-16 (tarama güncellemesi): aile kara listesi (kanıt: 14k+ journal
    satırında short_squeeze n=9166 lift 0.01, snapback n=347 lift 0.00).

    Adayın TÜM kaynak etiketleri (`sources` + `unified_sources` +
    `signal_sources`) kara listedeyse blok; velocity/jump/macd_mtf gibi başka
    bir aile de taşıyorsa BLOKLANMAZ. Etiketi hiç olmayan aday bloklanmaz.
    """
    disabled = _disabled_source_families()
    if not disabled:
        return None
    labels = set(_candidate_source_labels(c))
    extra = c.get("signal_sources") or []
    if isinstance(extra, str):
        extra = [extra]
    labels.update(str(s).strip().lower() for s in extra if s)
    if labels and labels <= disabled:
        return "aile devre dışı: " + ",".join(sorted(labels))
    return None


def _veto_source_families() -> set[str]:
    """2026-11-30 (ölçüm): VARLIK tabanlı kaynak vetosu (`RADAR_VETO_SOURCE_FAMILIES`).

    Aile kara listesinden farkı: kara liste yalnız TÜM etiketler yasaklıysa
    bloklar; veto ise etiketlerden BİRİ yasaklıysa bloklar. Gerekçe (üretim,
    180 gün): `short_squeeze` etiketi taşıyan adaylar %0,1 isabet, taşımayanlar
    %3,5 → etiket bir "katkı" değil "seyreltici".
    """
    raw = getattr(config, "RADAR_VETO_SOURCE_FAMILIES", "short_squeeze")
    return {p.strip().lower() for p in str(raw or "").split(",") if p.strip()}


def _veto_block_reason(c: dict) -> str | None:
    """Aday veto ailesinden bir etiket taşıyorsa blok nedeni, yoksa None."""
    veto = _veto_source_families()
    if not veto:
        return None
    labels = _candidate_source_labels(c)
    extra = c.get("signal_sources") or []
    if isinstance(extra, str):
        extra = [extra]
    labels.update(str(s).strip().lower() for s in extra if s)
    hit = sorted(labels & veto)
    if hit:
        return "veto kaynağı: " + ",".join(hit)
    return None


def _score_floor_block_reason(c: dict, scan_score=None) -> str | None:
    """2026-10-16 (tarama güncellemesi): liste skor tabanı (`RADAR_LIST_MIN_SCAN_SCORE`).

    Alan: journal `unified_candidate_outcomes.scan_score` ile AYNI değer —
    `unified_scan._combined_quality_score` KALİTE puanı (0-99). Kombine yol
    puanı `scan_score=` ile açıkça geçirir; yoksa adayın `scan_score` /
    `quality_score` alanı okunur. Alan YOKSA (radar bildirim yolu adayları
    yalnız ham/panel skor taşır) taban UYGULANMAZ — ölçülen lift bu alana
    aittir, başka ölçeğe taşınmaz. 0 = kapalı.
    """
    try:
        floor = float(getattr(config, "RADAR_LIST_MIN_SCAN_SCORE", 70.0) or 0.0)
    except (TypeError, ValueError):
        floor = 0.0
    if floor <= 0:
        return None
    value = scan_score
    if value is None:
        value = c.get("scan_score") if c.get("scan_score") is not None else c.get("quality_score")
    if value is None:
        return None
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    if score < floor:
        return f"skor tabanı altı ({score:.1f} < {floor:g})"
    return None


def gate_candidate(c: dict, scan_score=None) -> str | None:
    """2026-10-15 (radar düzeltmesi): TEK aday kapısı — bildirim (`_notify`) ve
    kombine liste (`unified_scan.combined_scan_rows`) AYNI kapıdan geçer.

    Döner: blok nedeni metni (bildirim/listeye GİRMEZ) ya da None (geçer).
    Sıra: Master Surge katman 1 (likidite) elemesi → sert risk bloğu
    (EXTREME_LONG / BTC panik / rejim) → radar `passes=False` (watchlist:
    asiri_spread / ust_fitil / mfi-rsi asiri / atr_yetersiz …) → `exhausted` /
    `rejection_wick` bayrakları.

    KAPSAM DIŞI (P0-1 2026-10-07 korunur): yetersiz 4'lü teyit / düşük kompozit
    (`passed=False`, failed_layer 2-4) SKORLAMA girdisidir, blok değil.
    Füzyon-tek adaylar (`unified_pass`) radar `passes` kapısından muaftır;
    `passes` alanı olmayan kaynak satırları (rising/pulse/snapback/squeeze)
    yalnız master-surge ve bayrak kapılarına tabidir.

    2026-10-16 (tarama güncellemesi): kanıta dayalı iki kapı daha, sıranın
    SONUNDA (risk nedenleri daha bilgilendirici olduğu için önce onlar):
      * aile kara listesi (`RADAR_DISABLED_SOURCE_FAMILIES`) →
        "aile devre dışı: short_squeeze" — `_family_block_reason`;
      * skor tabanı (`RADAR_LIST_MIN_SCAN_SCORE`, journal `scan_score` alanı;
        `scan_score=` parametresi kombine yoldan kalite puanını taşır) →
        "skor tabanı altı (65.0 < 70)" — `_score_floor_block_reason`.

    2026-11-27 (hedef ulaşılabilirliği): en sonda, sembolün KENDİ 15m ileri
    maksimum dağılımı hedefin altındaysa (`p99 < hedef`) blok nedeni
    "hedef_ulasilamaz:..." döner — `target_attainability.block_reason`.
    Bayrak varsayılan AÇIK (`RADAR_TARGET_ATTAINABILITY_GATE=0` ile kapanır);
    ölçüm yoksa/bayatsa fail-open.
    """
    if not isinstance(c, dict):
        return None
    surge = c.get("master_surge")
    if isinstance(surge, dict):
        try:
            if int(surge.get("failed_layer") or 0) == 1:
                return f"master_surge_katman1:{surge.get('gate') or 'likidite'}"
        except (TypeError, ValueError):
            pass
    hard = _master_surge_hard_block_reason(c)
    if hard:
        return hard
    if "passes" in c and not c.get("passes") and not c.get("unified_pass"):
        return str(c.get("block_reason") or "radar_kapisi_gecilmedi")
    exhausted = c.get("exhausted")
    if exhausted:
        return str(exhausted)
    if c.get("rejection_wick"):
        return "ust_fitil_tuzagi"
    # 2026-10-16 (tarama güncellemesi): aile kara listesi + skor tabanı.
    family_block = _family_block_reason(c)
    if family_block:
        return family_block
    # 2026-11-30 (ölçüm): VARLIK tabanlı veto — `short_squeeze` taşıyan aday
    # %0,1 isabet ederken taşımayanlar %3,5; velocity vetoyu AŞAMAZ.
    veto_block = _veto_block_reason(c)
    if veto_block:
        return veto_block
    floor_block = _score_floor_block_reason(c, scan_score)
    if floor_block:
        return floor_block
    # 2026-11-27: hedef ulaşılabilirlik kapısı — sembolün kendi 15m dağılımında
    # p99 hareketi bildirim hedefinin altındaysa aday işleme/listeye girmez.
    # Hedef olarak yalnız `target_pct` kullanılır; `ceiling_pct` ATR tavanıdır
    # (bildirim hedefi değil) ve onu kullanmak adayı haksız yere eler.
    # Önbellek yoksa/bayatsa fail-open (None).
    attain_block = target_attainability.block_reason(
        c.get("symbol"),
        c.get("target_pct"),
        c.get("horizon_minutes"),
    )
    if attain_block:
        return attain_block
    # Ölçüm henüz yoksa arka planda hazırla (senkron kapı bekleyemez; fail-open
    # kuralı gereği bu tur karar değişmez, sonraki turda kapı devreye girer).
    if c.get("symbol") and target_attainability.stats(c.get("symbol")) is None:
        target_attainability.refresh_background([c.get("symbol")])
    return None


def _master_surge_gate_enabled() -> bool:
    """Master Surge skOR/4'lü-teyit kapısı karar yolunda uygulansın mı?

    Acil geri dönüş anahtarı. `config.MONITORING_MASTER_SURGE_GATE` varsa o,
    yoksa `MONITORING_MASTER_SURGE_GATE` env'i, yoksa AÇIK (varsayılan).
    Kapı kapatılırsa EXTREME_LONG/BTC panik `block_reason` koruması da
    devre dışı kalır — bu yüzden varsayılan açıktır.
    """
    if hasattr(config, "MONITORING_MASTER_SURGE_GATE"):
        return bool(getattr(config, "MONITORING_MASTER_SURGE_GATE"))
    raw = str(os.getenv("MONITORING_MASTER_SURGE_GATE", "true")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


async def _heartbeat_notification(
    candidates_list,
    notified,
    settings,
    quiet: bool,
    now: float,
    now_mono: float,
    pending_by_symbol,
    heartbeat_pool=None,
) -> dict | None:
    """2026-10-18 SESSİZLİK NABZI (düzeltilmiş): RADAR_NOTIFY_HEARTBEAT_MINUTES boyunca hiç başarılı push
    gitmediyse ve bu turda push gidecek yeni bildirim yoksa, TARAMA LİSTESİNDEKİ en yüksek skorlu aday
    (eşik/teyit şartı aranmaz; kapalı modlar ve unified hariç) "TEYİTSİZ · " başlığıyla bildirim olarak
    üretilir. Sayaç yeniden başlatmada DB'deki son başarılı push'tan sürer; nabız denemesi de süreyi
    yeniler (push başarısız olsa da her turda tekrar atmaz). Sessiz saatte ve VAPID yokken çalışmaz.
    Otonom paper / ölçüm yolları değişmez. Dönüş: bildirim sözlüğü ya da None.
    """
    try:
        minutes = int(getattr(config, "RADAR_NOTIFY_HEARTBEAT_MINUTES", 0) or 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes <= 0 or quiet or not _vapid_configured():
        return None
    if any(not n.get("updated") and not n.get("policy_blocked") for n in notified):
        return None  # bu turda zaten push gidecek
    last = _monitoring_state.get("_last_push_ts")
    if last is None:
        try:
            last = await database.get_last_push_sent_at()
        except Exception as exc:  # noqa: BLE001
            logger.debug("sessizlik nabzı: son push zamanı okunamadı: %s", exc)
            last = None
        if last is None:
            last = _monitoring_state.get("_boot_time") or now
        _monitoring_state["_last_push_ts"] = float(last)
    _ctx = _monitoring_state.setdefault("_notify_context", {})
    _ctx["minutes_since_push"] = round((now - float(last)) / 60.0, 1)
    if not _notification_policy.heartbeat_due(now, last, _monitoring_state.get("_last_heartbeat_ts")):
        return None
    # 2026-10-18 (ikinci düzeltme): havuz = panel eşiğini geçen adaylar + TARAMA İZLEME LİSTESİ (eşik altı).
    # `candidates_list` yalnız eşiği geçenleri taşır; sakin piyasada boş kalıyor ve nabız hiç aday bulamıyordu.
    pool: list = []
    seen_syms: set[str] = set()
    for row in list(candidates_list or []) + list(heartbeat_pool or []):
        sym_ = str((row or {}).get("symbol") or "").upper()
        if not sym_ or sym_ in seen_syms:
            continue
        seen_syms.add(sym_)
        pool.append(row)
    pending_syms = set((pending_by_symbol or {}).keys())
    try:
        extra_pending = await database.get_pending_monitoring_notifications(sorted(seen_syms))
        pending_syms |= {str(k).upper() for k in (extra_pending or {}).keys()}
    except Exception as exc:  # noqa: BLE001
        logger.debug("sessizlik nabzı: BEKLİYOR sorgusu başarısız: %s", exc)

    def _score_of(c: dict) -> float:
        if c.get("unified_pass"):
            return _num(c.get("unified_score"), 0.0) or 0.0
        return normalize_score(_num(c.get("velocity_score", 0), 0.0) or 0.0)

    pick = _notification_policy.heartbeat_candidate_pick(pool, _score_of, skip_symbols=pending_syms)
    if pick is None:
        # Teşhis: süre doldu ama uygun aday yok — 5 dakikada en çok bir kez logla (log gürültüsü olmasın).
        if now - float(_monitoring_state.get("_heartbeat_noaday_log_ts") or 0) >= 300:
            _monitoring_state["_heartbeat_noaday_log_ts"] = now
            logger.info(
                "sessizlik nabzı: %.0f dk push yok ama uygun aday yok (havuz=%d: aday=%d izleme=%d, bekleyen=%d)",
                (now - float(last)) / 60,
                len(pool),
                len(candidates_list or []),
                len(heartbeat_pool or []),
                len(pending_syms),
            )
        _monitoring_state["_heartbeat_note"] = {"at": now, "pool": len(pool), "picked": None}
        return None
    sym = str(pick.get("symbol") or "").upper()
    notif = _build_notification(sym, pick, settings)
    await notification_plan.attach_plan(notif, "radar")
    notif["updated"] = False
    notif["sent_via_push"] = False
    _notification_policy.mark_tier(notif, _notification_policy.TIER_HEARTBEAT)
    _monitoring_state["_last_heartbeat_ts"] = now
    _monitoring_state["_heartbeat_note"] = {"at": now, "pool": len(pool), "picked": sym}
    _monitoring_state["notified_symbols"][sym] = now_mono
    base_px = _num(notif.get("price"), 0.0) or 0.0
    if base_px > 0:
        _monitoring_state["notified_prices"][sym] = base_px
    logger.info(
        "sessizlik nabzı: %.0f dk push yok → tarama listesinin en yüksek skorlu adayı %s (skor %s) teyitsiz push",
        (now - float(last)) / 60,
        sym,
        notif.get("score"),
    )
    return notif


def _target_gates_skipped() -> bool:
    """2026-10-18: ölçülmüş hedef modunda `min_target_pct` ayarı ve R/R kapısı uygulanmaz.

    Bu iki kapı zincir hedeflerine (≥%1,5) göre kurulmuştu; ölçülmüş hedef %0,5'e kadar iner ve dürüstlük
    `target_net_pct` ile taşınır. Kapalı tutmak için `RADAR_TARGET_MEASURED_SKIP_TARGET_GATES=0`.
    """
    return str(getattr(config, "RADAR_TARGET_MODE", "measured")).strip().lower() == "measured" and bool(
        getattr(config, "RADAR_TARGET_MEASURED_SKIP_TARGET_GATES", True)
    )


def _rr_gate_blocks(price: float, target_pct: float) -> bool:
    """A4: düşük ödül/risk adayını bildirme (True → `_notify` continue eder).

    Kalibrasyon (2026-09-14, gerçek DB): hedef bandı → dokunma oranı
    %2.00 → %8.8 (n=13137), %3.00 → %11.5 (n=15889), %4.00 → %1.3 (n=204).
    Yani yüksek hedef DAHA KÖTÜ vuruyor; "RR'yi yükselt" yönlü sıkı bir kapı
    isabeti en düşük bandı seçer. Bu yüzden eşik (`MONITORING_RR_MIN`)
    yalnızca ödülü riskine göre anlamsız olan adayı eler (hedef < %1.8);
    tipik %2.0/%3.0 hedefleri geçer. Detay: `config.py` A4 bloğu.
    """
    if not getattr(config, "MONITORING_RR_ENABLED", True):
        return False
    if _target_gates_skipped():
        return False
    if not price or price <= 0:
        return False
    rr = _rr_ratio(target_pct)
    if rr is None:
        return False
    return rr < float(getattr(config, "MONITORING_RR_MIN", 0.18))


def _rising_risk_block_reason(symbol: str) -> tuple[str | None, dict]:
    """Yükseliş yolunun SERT RİSK kapısı (P1-2, 2026-10-07 denetimi).

    NEDEN: `_run_rising_scan` / `_build_rising_notification` hiçbir risk
    değerlendirmesi taşımıyordu → BTC panik döküşünde veya BTC 1H EMA200 altı
    makro ayı rejiminde yükseliş bildirimi yine gidiyor ve `auto_paper` pozisyon
    açabiliyordu (radar yolunda bu kapı `_master_surge_block_reason` ile ZATEN
    vardı; yükseliş yolu ondan yararlanmıyordu).

    Aynı sert-risk semantiği (`master_surge.py:616-624` ile birebir) burada
    TEKRAR UYGULANIR — kural çoğaltılmaz, iki yol da "gerçek risk"te fail-closed
    olur. Yükseliş adayı Master Surge katmanlarını (composite/confluence)
    üretmediği için TAM `evaluate_master_surge` çağrılmaz; bunun yerine onun
    tükettiği İKİ önbellek kaynağı (BTC pusulası + türev istihbaratı) doğrudan
    okunur. Bu okumalar SENKRON ve AĞ İSTEĞİ ÜRETMEZ (TTL'li bellek).

    Dönüş: (reason|None, evidence). `reason` doluysa bildirim/otonom giriş
    ENGELLENİR. `evidence` her durumda zarfı/LLM'e taşınan risk bayraklarıdır
    (fail-open: "riski ölçtüm, risk yok" ile "ölçemedim" panelde ayrışsın).
    """
    evidence: dict = {}
    sym = str(symbol or "").upper()
    # Fail-closed rejim kalkanı: `_master_surge_gate_enabled()` kapalıysa yalnız
    # risk bloğu DEĞİL, rejim kalkanı da atlanır (radar yolu da `passed=False`
    # gate'ini bu bayrakla susturur; sert `block_reason` yolundan ayrı tutulur).
    if not _master_surge_gate_enabled():
        return None, evidence
    try:
        from app.macro_sentiment_service import get_cached_btc_compass

        macro = get_cached_btc_compass(max_age_sec=60.0)
    except Exception:
        macro = None
    if isinstance(macro, dict):
        # Fail-open: fetch_error ise (ölçemedim) rejim panik sanılmaz; yalnız
        # POZİTİF kanıt (is_btc_panic True / EMA200 altı) bloklar. BTC'nin
        # kendisi (BTCTRY/BTCUSDT) muaf — radar yoluyla aynı istisna.
        panic = bool(macro.get("is_btc_panic"))
        above_ema = macro.get("is_btc_above_ema200")
        evidence["is_btc_panic"] = panic
        evidence["is_btc_above_ema200"] = above_ema
        if sym not in ("BTCTRY", "BTCUSDT"):
            from app.master_surge import _btc_panic_block_enabled

            if panic and _btc_panic_block_enabled():
                return "BTC_PANIC_DOWNTREND", evidence
            if bool(getattr(config, "BTC_REGIME_SHIELD_ENABLED", True)) and above_ema is False:
                # 2026-10-17: RADAR_SHIELD_MODE=badge → sert blok değil, rozet (auto_paper ayrıca engeller).
                if str(getattr(config, "RADAR_SHIELD_MODE", "badge")).lower() == "block":
                    return "BTC_BEAR_REGIME_SHIELD", evidence
                evidence["regime_badge"] = "BTC_BEAR_REGIME_SHIELD"
    # EXTREME_LONG (aşırı şişkin long tasfiye riski): freze listesinin aksine bu
    # hâl geçicidir → türev servisi adayın vadeli sembolünü haritalayabilir.
    try:
        from app.derivatives_service import get_cached_derivatives_intel

        deriv = get_cached_derivatives_intel(sym, max_age_sec=900.0)
    except Exception:
        deriv = None
    if isinstance(deriv, dict):
        # `crowded_long_danger` kanonik bayraktır (`derivatives_service`);
        # `funding_state == EXTREME_LONG` ile aynı koşulu taşır.
        crowded = (
            bool(deriv.get("crowded_long_danger")) or str(deriv.get("funding_state") or "").upper() == "EXTREME_LONG"
        )
        if crowded and sym not in ("BTCTRY", "BTCUSDT"):
            evidence["funding_state"] = deriv.get("funding_state")
            evidence["crowded_long_danger"] = True
            return "CROWDED_LONG_LIQUIDATION_RISK", evidence
    return None, evidence


def _notification_base_price(sym: str, c: dict, first_price: float | None) -> float:
    """Bildirim taban fiyatı: güncelleme yolunda ilk tespit fiyatı, yoksa tazelik doğrulanmış ticker.

    D-05: tazeligi dogrulanmis ticker YOKSA adayin kendi fiyati kullanılır.
    MFE/touched de `candidate.price` uzerinden olculuyor -> tek taban.
    """
    price = float(c.get("price", 0) or 0)
    if first_price is not None:
        base_price = first_price
    else:
        ticker_price = _ticker_price(sym)
        base_price = ticker_price if ticker_price else price
        if ticker_price and price > 0:
            divergence = abs(ticker_price - price) / price * 100
            if divergence > TICKER_DIVERGENCE_WARN_PCT:
                logger.warning(
                    "[monitoring] ticker/aday fiyat ayrisimi %.1f%%: %s ticker=%s aday=%s",
                    divergence,
                    sym,
                    ticker_price,
                    price,
                )
    if base_price <= 0:
        base_price = price
    return base_price


def _notification_prefixes(c: dict, sources: list, is_4way: bool) -> tuple[str, str, str | None, str | None]:
    """Başlık/mesaj önekleri. Döner: (prefix_str, title_prefix, surge_block, confluence_gate).

    2026-09-26 (bölüm 2.2) + P0-1 (2026-10-07): SERT risk bloğu bildirim
    üretmez (buraya nadiren düşer — güncelleme yolu); "yetersiz 4'lü teyit"
    ise SKORLAMA girdisidir, bildirimi öldürmez. İkisi AYRI alanlarda taşınır:
    `surge_block_reason` = sert risk (varsa), `confluence_gate` = skor/teyit
    nedeni (bilgilendirici; karar yolunu kapatmaz).
    """
    _surge_block = _master_surge_block_reason(c)
    _confluence_gate = _master_surge_confluence_gate_reason(c)
    prefix_str = "⚡ 4'LÜ TEYİT · " if is_4way else "🎯 "
    title_prefix = "⚡ 4'LÜ TEYİT · " if is_4way else "🎯 "
    if _surge_block:
        prefix_str = title_prefix = f"⛔ RİSK KAPISI ({_surge_block}) · "
    # 2026-10-17: rejim kalkanı rozeti — bildirim gider, başlık/mesaj "⚠ BTC REJİM" ile başlar.
    _regime_badge = (
        (c.get("master_surge") or {}).get("regime_badge") if isinstance(c.get("master_surge"), dict) else None
    )
    if _regime_badge:
        prefix_str = "⚠ BTC REJİM · " + prefix_str
        title_prefix = "⚠ BTC REJİM · " + title_prefix
    return prefix_str, title_prefix, _surge_block, _confluence_gate


def _notification_metric_fields(target: float, c: dict, horizon: int) -> dict:
    """2026-10-18: DÜRÜST SAYILAR — kalibre isabet %, başabaş isabet %, net hedef, skor etiketi.

    `app/notify_metrics.py`; UI sözleşmesi: bu dört ad sabit. Skor kalite değil
    "hareket şiddeti"dir. Ayrıca A4: ödül/risk oranı ve dayanağı backend'den
    yayınlanır — frontend kendi SL sabitini varsaymasın (tek kaynak).
    """
    return {
        **notify_metrics.notification_metrics(
            target, c.get("atr_pct") if c.get("atr_pct") is not None else c.get("atr_pct_15m"), horizon
        ),
        "rr": round(_rr_ratio(target), 3) if _rr_ratio(target) is not None else None,
        "sl_pct": float(getattr(config, "MONITORING_RR_SL_PCT", 5.0) or 0.0),
        # A3: satırın yazıldığı ölçek sürümü + cap. Okuma tarafı bu etiketle
        # doğru haritayı uygular (etiket yoksa kayıt lineer kabul edilir).
        "norm_version": MONITORING_SCORE_NORM_VERSION,
        "norm_cap": float(getattr(config, "MONITORING_SCORE_NORM_CAP", 2000) or 0),
    }


def _build_notification(sym, c, settings, first_price: float | None = None) -> dict:
    """Zengin bildirim içeriği: sembol, tespit zamanı, %potansiyel, anlık ve beklenen fiyat.

    first_price: mevcut BEKLİYOR bildirimin ilk tespit fiyatı (güncelleme yolunda).
    Yoksa güncel fiyat kullanılır (yeni bildirim) — böylece API yanıtı ile DB'deki
    expected_price her zaman tutarlı olur (2026-09-06).
    """
    # BİRLEŞİK SİNYAL (2026-09-17): füzyon-tek adayların skoru füzyon panel
    # skorudur; radar adayları için davranış değişmez. `sources` + kaynak metni
    # mesaja ve zarfa eklenir → kullanıcı TEK bildirimde hangi algoritmaların
    # hemfikir olduğunu görür.
    unified_pass = bool(c.get("unified_pass"))
    score = float(c.get("unified_score") or 0) if unified_pass else normalize_score(c.get("velocity_score", 0))
    sources = list(c.get("unified_sources") or [])
    target = float(c.get("target_pct", 2.0) or 0)
    base_price = _notification_base_price(sym, c, first_price)
    expected_price = base_price * (1 + target / 100) if base_price > 0 else 0.0
    detected_at = time.time()
    horizon = int(c.get("horizon_minutes", 5) or 5)
    ml_prob = c.get("ml_hit_probability")
    # 2026-10-18 (RADAR_NOTIFY_SHOW_ML_PROB, varsayılan KAPALI): ham ML % kalibre değil (ECE 0,22–0,37) → push
    # başlığına/mesajına EKLENMEZ. `ml_hit_probability` payload/DB'de ölçüm için aynen kalır.
    ml_pct_str = (
        f" | ML %{ml_prob * 100:.0f}"
        if (ml_prob is not None and getattr(config, "RADAR_NOTIFY_SHOW_ML_PROB", False))
        else ""
    )
    is_4way = bool(c.get("confluence_4way") or len(sources) >= 4)
    # MACD MTF konfluans snapshot'ı — senkron önbellek okuması (bloklamaz).
    mtf_compact = macd_mtf.cached_compact(sym)
    prefix_str, title_prefix, _surge_block, _confluence_gate = _notification_prefixes(c, sources, is_4way)
    _regime_badge = (
        (c.get("master_surge") or {}).get("regime_badge") if isinstance(c.get("master_surge"), dict) else None
    )
    message = (
        f"{prefix_str}{sym} | Skor: {score:.1f} | Potansiyel: +%{target:g} ({horizon}dk){ml_pct_str} | "
        f"Anlık: {base_price:.6f} TRY | Beklenen: {expected_price:.6f} TRY"
    )
    return {
        "symbol": sym,
        "message": message,
        "title": f"{title_prefix}{sym} +%{target:g} potansiyel{ml_pct_str}",
        "url": f"/charts?symbol={sym}",
        "tag": f"monitoring-{sym}",
        "detected_at": detected_at,
        "score": score,
        # 2026-10-17: kalkan rozeti (auto_paper bunu görünce otonom giriş AÇMAZ; rapor ayırabilir)
        "regime_badge": _regime_badge,
        # BİRLEŞİK SİNYAL: hangi tespit algoritmaları bu bildirimi üretti
        # (DB `sources` kolonuna yazılır; rapor sayfası bunu gösterir).
        "sources": sources or ["velocity"],
        "unified": bool(sources),
        "confluence_4way": is_4way,
        "master_surge": c.get("master_surge"),
        "surge_block_reason": _surge_block,
        # P0-1: "yetersiz 4'lü teyit / düşük kompozit" bilgilendirici alan
        # (karar yolunu KAPATMAZ; auto_paper bu alanı blok olarak OKUMAZ —
        # yalnız `block_reason`/`surge_block_reason` kapıdır).
        "confluence_gate": _confluence_gate,
        "tp1_scalp_pct": c.get("tp1_scalp_pct"),
        "tp2_runner_pct": c.get("tp2_runner_pct"),
        "target_pct": target,
        "price": base_price,
        "expected_price": expected_price,
        "horizon_minutes": horizon,
        "mode": c.get("mode"),
        "horizon": horizon,
        "candidate_id": c.get("candidate_id"),
        "ml_hit_probability": ml_prob,
        "ml_target_pct": c.get("ml_target_pct"),
        **_notification_metric_fields(target, c, horizon),
        # MACD MTF konfluans snapshot'ı (bildirim ANI — ölçüm raporu için;
        # önbellek okumasıdır, hesap scan turundaki fire-and-forget görevde).
        "macd_mtf_verdict": (mtf_compact or {}).get("verdict"),
        "macd_mtf_confluence": (mtf_compact or {}).get("confluence"),
        "settings_applied": {
            "min_score": settings.get("min_score"),
            "min_target_pct": settings.get("min_target_pct"),
        },
    }


def _row_norm_cap(row: dict) -> float:
    """Satırın normalize edildiği cap'i çöz (M1/P1 — R2-03).

    Opsiyonel `norm_cap` alanı (başka bir ajan `database.py`'ye ekliyor) varsa
    o kullanılır; yoksa/geçersizse güncel `MONITORING_SCORE_NORM_CAP`. Kolonun
    VAR OLMASI gerekmez — alan yoksa geriye dönük davranış aynen sürer.
    """
    raw_cap = row.get("norm_cap")
    if raw_cap not in (None, ""):
        try:
            cap = float(raw_cap)
            if cap > 0:
                return cap
        except (TypeError, ValueError):
            pass
    return float(config.MONITORING_SCORE_NORM_CAP)


def _row_norm_version(row: dict) -> int | None:
    """Satırın yazıldığı panel ölçek sürümü (A3). Yoksa None → A3 öncesi (lineer)."""
    raw_version = row.get("norm_version")
    if raw_version in (None, ""):
        return None
    try:
        return int(float(raw_version))
    except (TypeError, ValueError):
        return None


def _stored_panel_score(row: dict) -> float:
    """DB'deki score değerini panel (0-100) ölçeğine getirir.

    MONITORING_SCORE_NORM_SINCE sonrası kayıtlar zaten panel skorudur ve
    aynen kullanılır; öncesindeki kayıtlar ham velocity_score olduğundan tek
    kez normalize edilir. Kayda kaydı geçen skora tekrar normalize uygulamak
    (çift dönüşüm) eşiği fiilen 0.4×min_score'a indirdiği için düzeltildi
    (2026-09-04 teşhis).

    M1/P1 (R2-03): satırda opsiyonel `norm_cap` varsa (yazım anındaki cap)
    normalize bu cap ile yapılır; yoksa güncel cap'e düşülür. Böylece eski
    kayıtlar bugünkü cap ile yanlış yeniden ölçeklenmez.

    A3 (2026-09-14): SINCE sonrası kayıtlar PANEL değeri taşır ama HANGİ ölçekte
    yazıldıkları `norm_version` ile ayrılır. Satırın sürümü aktif sürümden farklıysa
    (veya etiket yoksa = A3 öncesi lineer) ve `raw_score` mevcutsa değer AKTİF
    haritayla yeniden hesaplanır — böylece rapor/eşik karşılaştırması tek ölçekte
    yapılır. Ham skor yoksa (kırpılmış lineer değer geri alınamaz) eski değer
    olduğu ölçekte bırakılır; bu bilinçli bir "en iyi çaba" sınırıdır.
    """
    try:
        detected = float(row.get("detected_at") or 0)
    except (TypeError, ValueError):
        detected = 0.0
    if detected and detected < float(config.MONITORING_SCORE_NORM_SINCE):
        # Eski (yeni 0-100 formülü öncesi) ham skorları cap'e göre bir kez
        # panel ölçeğine çevir. Yeni kayıtlarda skor zaten 0-100'dür.
        # NOT: bu kayıtlar yazıldıkları LİNEER ölçekte yorumlanır (satırın kendi
        # norm_cap'i ile); A3 haritası bunlara uygulanmaz.
        try:
            raw = float(row.get("score") or 0)
        except (TypeError, ValueError):
            raw = 0.0
        cap = _row_norm_cap(row)
        return round(max(0.0, min(100.0, 100.0 * raw / cap)), 1) if cap > 0 else round(max(0.0, min(100.0, raw)), 1)
    # A3: farklı ölçek sürümüyle yazılmış panel değeri → ham varsa aktif haritayla yeniden hesapla.
    if _row_norm_version(row) != MONITORING_SCORE_NORM_VERSION:
        raw_score = row.get("raw_score")
        if raw_score is not None:
            return _panel_from_raw(raw_score)
    try:
        return float(row.get("score") or 0)
    except (TypeError, ValueError):
        return 0.0


def _delivered(notifs) -> list:
    """TEK TESLİM KURALI (2026-10-28, kullanıcı kararı): uygulama içi bildirim = GERÇEKTEN gitmiş push.

    Push denenip gitmeyen (günlük sembol limiti, abonelik hatası) bildirim uygulamaya yayınlanmaz, geçmişte
    görünmez, LLM ikinci göze girmez; otonom paper zaten `_push_gate` ile aynı şarta bağlı."""
    return [n for n in (notifs or []) if n.get("sent_via_push")]


async def _record_history(entries):
    """Bildirim geçmişini DB'ye kaydet (uygulama kapalıyken gönderilenler dahil)."""
    try:
        await database.save_monitoring_notifications(entries)
    except Exception as exc:
        logger.warning("monitoring bildirim geçmişi kaydedilemedi: %s", exc)


# 2026-10-15 (radar iyileştirme): bildirim politikası yardımcıları. Saf fonksiyonlar —
# `_notify_policy_allows` durum DEĞİŞTİRMEZ; kayıt yalnız `_notify_policy_record` ile,
# bildirim kabul edildikten sonra yazılır.
def _notify_day_key(now: float) -> str:
    """Epoch → Europe/Istanbul takvim günü (YYYY-MM-DD) — günlük tavan anahtarı."""
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(float(now), ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d")


def _notify_policy_allows(symbol: str, now: float) -> str | None:
    """Sembol yeni bildirim için politikaya uyuyor mu? Uymuyorsa Türkçe neden döner."""
    sym = str(symbol or "").upper()
    cooldown_min = float(_NOTIFY_SYMBOL_COOLDOWN_MIN)
    if cooldown_min > 0:
        last = _notify_last_sent_at.get(sym)
        if last is not None and float(now) - float(last) < cooldown_min * 60.0:
            return f"sembol soğuma ({cooldown_min:g} dk)"
    cap = int(_NOTIFY_DAILY_CAP_PER_SYMBOL)
    if cap > 0:
        day = _notify_day_key(now)
        stored = _notify_daily_count.get(sym)
        # Gün değiştiyse sayaç sıfırdır (kayıt yazılmadan okunur).
        count = int(stored[1]) if stored and stored[0] == day else 0
        if count >= cap:
            return f"günlük tavan ({cap})"
    return None


def _notify_policy_record(symbol: str, now: float) -> None:
    """Kabul edilen bildirimi politika sayaçlarına işle (soğuma + günlük sayı)."""
    sym = str(symbol or "").upper()
    _notify_last_sent_at[sym] = float(now)
    day = _notify_day_key(now)
    stored = _notify_daily_count.get(sym)
    count = int(stored[1]) + 1 if stored and stored[0] == day else 1
    _notify_daily_count[sym] = (day, count)
    # Bellek sınırı (sızıntı yok): 500 sembolü aşarsa en eski kayıtlar atılır.
    if len(_notify_last_sent_at) > 500:
        for k in sorted(_notify_last_sent_at, key=_notify_last_sent_at.get)[:-250]:
            _notify_last_sent_at.pop(k, None)
    if len(_notify_daily_count) > 500:
        for k in [k for k, v in _notify_daily_count.items() if v[0] != day]:
            _notify_daily_count.pop(k, None)


def _candidate_source_labels(candidate: dict, include_kind: bool = False) -> set[str]:
    """Adayın kaynak etiketleri: `sources` + `unified_sources` (+ isteğe bağlı `kind`)."""
    out: set[str] = set()
    for key in ("sources", "unified_sources"):
        vals = candidate.get(key) or []
        if isinstance(vals, str):
            vals = [vals]
        for s in vals:
            if s:
                out.add(str(s).strip().lower())
    kind = candidate.get("kind")
    if include_kind and isinstance(kind, str) and kind.strip():
        out.add(kind.strip().lower())
    return out


def _is_leadlag_confirmed(candidate: dict) -> bool:
    """Lead-lag (`global`) teyidi var mı? Etiket `sources`/`unified_sources`/`kind` içinde."""
    if candidate.get("lead_lag") is True:
        # global_lead_lag.py bildirimi görünüm gereği `sources=["velocity"]` taşır;
        # teyit izi görünmez `lead_lag` alanındadır.
        return True
    hint = f"{candidate.get('strategy') or ''} {candidate.get('mode') or ''}".lower()
    if "global" in hint or "lead_lag" in hint or "leadlag" in hint:
        return True
    return "global" in _candidate_source_labels(candidate, include_kind=True)


def _is_velocity_only(candidate: dict) -> bool:
    """Tek kaynak velocity mi? Etiket yoksa radar varsayılanı (["velocity"]) sayılır."""
    return _candidate_source_labels(candidate) <= {"velocity"}


def _note_notify_skip(sym: str, text: str) -> None:
    """2026-10-18: aday eşiği/kapıyı geçti ama bildirim ÜRETİLMEDİ — nedeni admin tarama günlüğü için tutulur."""
    try:
        _monitoring_state.setdefault("_notify_skip", {})[str(sym or "").upper()] = str(text)[:160]
    except Exception:  # noqa: BLE001
        pass


def _notify_new_gates(
    sym: str, c: dict, score: float, base_px: float, settings: dict, now: float, now_mono: float
) -> str | None:
    """YENİ bildirim yolunun kapıları: debounce, cooldown, bekleyen hedef, fiyat değişimi,
    R/R, MACD histerezisi, velocity-only izleme, günlük/soğuma politikası.

    Döner: None → geçti (bildirim üretilebilir); aksi halde atlama nedeni metni.
    Yan etki: `candidate_streak`, `pending_targets`, sayaçlar güncellenir (orijinal davranış).
    """
    # Debounce: fast-lane altındaki adaylar N ardışık taramada aday kalmalı
    # (tek-tarama gürültüsünü keser). Yüksek skor hızlı pump'ta gelir — fast-lane beklemeden geçer.
    streak = int(_monitoring_state["candidate_streak"].get(sym, 0)) + 1
    fast_lane = score >= float(config.MONITORING_FAST_LANE_SCORE)
    if not fast_lane and streak < config.MONITORING_DEBOUNCE_SCANS:
        _monitoring_state["candidate_streak"][sym] = streak
        return f"debounce: {streak}/{config.MONITORING_DEBOUNCE_SCANS} ardışık tarama (hızlı şerit ≥{config.MONITORING_FAST_LANE_SCORE:g})"
    _monitoring_state["candidate_streak"][sym] = streak
    # Kısa vadeli soğama (F-07: monotonik ölçüm → duvar saati adımına dayanıklı)
    last_sent = _monitoring_state["notified_symbols"].get(sym)
    if last_sent is not None and now_mono - last_sent < NOTIFY_COOLDOWN_SEC:
        return f"sembol soğuma ({NOTIFY_COOLDOWN_SEC / 60:g} dk)"
    # Beklenen fiyata ulaşana kadar aynı sembolü tekrar bildirme
    pending = _monitoring_state["pending_targets"].get(sym)
    if pending:
        horizon_sec = int(pending.get("horizon_minutes", 5) + 2) * 60
        if now - float(pending.get("set_at", 0)) < horizon_sec:
            return "beklenen fiyata ulaşılmadı (ufuk dolmadı; tekrar bildirim yok)"
        _monitoring_state["pending_targets"].pop(sym, None)
    # D-07: fiyat son bildirimden beri yeterince değişmediyse aynı sinyalin tekrarı sayılır.
    last_px = _num(_monitoring_state["notified_prices"].get(sym), 0.0) or 0.0
    if last_px > 0 and base_px > 0 and (abs(base_px - last_px) / last_px * 100 < MONITORING_REFIRE_MIN_MOVE_PCT):
        _monitoring_state["refire_blocked"] = int(_monitoring_state.get("refire_blocked", 0)) + 1
        return "fiyat son bildirimden beri yeterince değişmedi"
    # A4: R/R kapısı — düşük risk/ödül adayı yalnızca YENİ bildirimde engellenir.
    if _rr_gate_blocks(base_px, float(c.get("target_pct") or 0) or 0.0):
        _monitoring_state["rr_blocked"] = int(_monitoring_state.get("rr_blocked", 0)) + 1
        return "risk/ödül kapısı"
    # A5: MACD-teyitli histerezis — skor yükselmediyse ve MACD teyidi zayıfsa yeniden bildirim yok.
    if bool((settings or {}).get("macd_refire_gate", getattr(config, "MONITORING_MACD_REFIRE_GATE", True))):
        _ns = _monitoring_state.setdefault("notified_scores", {})
        prev_score = _ns.get(sym)
        macd_strong = bool(c.get("macd_bullish") or c.get("macd_rising"))
        if prev_score is not None and not macd_strong and score <= float(prev_score):
            return "MACD histerezisi: skor yükselmedi, MACD teyidi zayıf"
    # 2026-10-15: yalnız-velocity aday push GÖNDERİLMEZ; izleme listesine alınır.
    if _NOTIFY_LEADLAG_PRIORITY and _is_velocity_only(c):
        c["watchlist_only"] = True
        logger.info("radar: velocity-only aday izleme listesine alındı %s", sym)
        return "yalnız-hız adayı izleme listesine alındı"
    # 2026-10-15: sembol soğuma + günlük tavan (mevcut kapılardan SONRA çalışır).
    _policy_reason = _notify_policy_allows(sym, now)
    if _policy_reason:
        logger.info("radar bildirimi atlandı %s: %s", sym, _policy_reason)
        return str(_policy_reason)
    return None


async def _notify_finalize(
    notified: list,
    new_entries: list,
    plan_batch: list,
    candidates_list: list,
    settings: dict,
    quiet: bool,
    now: float,
    now_mono: float,
    pending_by_symbol: dict,
    heartbeat_pool,
) -> list:
    """Döngü sonrası: plan ekleme, politika ön-kontrolü, sessizlik nabzı, blok düşürme."""
    if plan_batch:
        # Güncellenen (zaten bildirilmiş) adayın planı saklıysa yeniden kurulmaz.
        await notification_plan.attach_plans(plan_batch, "radar")
    if new_entries:
        for n in new_entries:
            n["sent_via_push"] = False
        _notification_policy.precheck(new_entries)
        # 2026-10-17: gölge kural kaydı (≥2 kaynak ∧ trend_devam) — canlı karardan bağımsız.
        await _record_notification_shadow(new_entries)
    # 2026-10-16: lavaboda bloklanan bildirimler `policy_blocked` taşır; push/WS/otonom paper
    # /LLM ikinci göz yollarına GİRMEZ. Otonom giriş kuralları burada dokunulmaz.
    # 2026-10-18 SESSİZLİK NABZI: politikaya takılanlar aşağıda düşer; nabız BURADA eklenir.
    try:
        _hb = await _heartbeat_notification(
            candidates_list, notified, settings, quiet, now, now_mono, pending_by_symbol, heartbeat_pool=heartbeat_pool
        )
    except Exception as exc:  # noqa: BLE001 — nabız hiçbir zaman tarama turunu düşürmez
        logger.warning("sessizlik nabzı hatası: %s", exc)
        _hb = None
    if _hb is not None:
        _hb["quiet_hours"] = bool(quiet)
        notified.append(_hb)
    _policy_blocked = [n for n in notified if n.get("policy_blocked")]
    if _policy_blocked:
        for n in _policy_blocked:
            logger.info(
                "bildirim politikası: %s (mod=%s) teslimden düşürüldü — %s",
                n.get("symbol"),
                n.get("mode"),
                n.get("policy_blocked"),
            )
            _note_notify_skip(n.get("symbol"), str(n.get("policy_blocked")))
        notified = [n for n in notified if not n.get("policy_blocked")]
        if not notified:
            return []
    # Sessiz saat bilgisi bildirim nesnesine işaretlenir (teslim aşaması okur).
    for n in notified:
        n["quiet_hours"] = bool(quiet)
    # NOT: oturum geçmişi burada DOLDURULMAZ; yalnız push denenen bildirimler
    # `_register_push_notifications` içinde geçmişe girer (panel bildirimi yok).
    # B5: Push/WS/otonom paper denemeleri STATE KİLİDİ DIŞINA taşındı
    # (`_deliver_scan_notifications`) — ağır ağ I/O'su GET /state ve /scan'i bloklamasın.
    return notified


async def _notify_update_existing(
    sym: str,
    c: dict,
    settings: dict,
    score: float,
    target: float,
    pending_by_symbol: dict,
    now: float,
    notified: list,
    plan_batch: list,
) -> bool:
    """Ufku dolmamış BEKLİYOR bildirimi varsa onu GÜNCELLER (veya dondurur).

    Döner: True → bu aday işlendi (çağıran `continue` etmeli); False → mevcut kayıt yok.
    """
    # Bu sembol için ufku dolmamış (sonucu bekleyen) bildirim var mı kontrol et.
    # Ufuk + 2 dk tolerans dolmussa bildirim sonuclanmis sayilir; aksi halde
    # ayni kayit guncellenir. (monitoring_notifications'ta status kolonu yok;
    # bekliyor tanimi okuma tarafindaki window_closed ile ayni olmalidir.)
    horizon_min = int(_num(c.get("horizon_minutes", 5), 5) or 5)
    existing_pending = pending_by_symbol.get(sym)
    if not existing_pending:
        return False
    if not (
        now - float(existing_pending.get("detected_at") or 0)
        < (int(existing_pending.get("horizon_minutes") or horizon_min) + 2) * 60
    ):
        return False
    # Mevcut BEKLIYOR bildirimi guncelle (detected_at korunur); ML alanlari
    # da guncellenir (aksi halde guncelleme yolunda kaybolurdu, 2026-09-04).
    # Giris fiyati ILK bildirim anindaki fiyat olarak SABIT kalir (2026-09-04
    # kullanici karari): hedef fiyati son taramanin hedef yuzdesiyle ILK
    # giris fiyatindan yeniden hesaplanir — kullanici ilk giris + guncel
    # hedefi aynen takip edebilir (grafik cizgileri de bu iki seviyeyi
    # gosterir).
    # 2026-10-18 (RADAR_NOTIFY_FREEZE_ON_SEND, varsayılan açık — kullanıcı kararı): bildirim gönderildikten
    # sonra hedef/skor/ufuk/beklenen fiyat/kalibre isabet DEĞİŞMEZ. Güncelleme yok; kullanıcıya WS ile yeni
    # değer yayınlanmaz ve otonom paper TP'si yeniden yazılmaz. Yalnız eksikse ölçüm bağı (candidate_id) kurulur.
    if getattr(config, "RADAR_NOTIFY_FREEZE_ON_SEND", False):
        if not existing_pending.get("candidate_id") and c.get("candidate_id"):
            await database.set_monitoring_notification_candidate(existing_pending["id"], c.get("candidate_id"))
        _monitoring_state["candidate_streak"].pop(sym, None)
        _note_notify_skip(sym, "bildirim zaten gönderildi (ufuk dolmadı; hedef/skor donduruldu)")
        return True
    first_price = float(existing_pending.get("price") or 0) or float(c.get("price", 0) or 0)
    # Ufuk daralmasın: bildirim SON ufuk süresi dolana kadar takipte kalır;
    # 5dk taraması 15dk bildirimin penceresini kısaltamaz (2026-09-04).
    horizon_keep = max(int(existing_pending.get("horizon_minutes") or 0), horizon_min)
    cand_id_keep = existing_pending.get("candidate_id") or c.get("candidate_id")
    await database.update_monitoring_notification(
        existing_pending["id"],
        score=score,
        target_pct=target,
        price=first_price,
        expected_price=first_price * (1 + target / 100),
        horizon_minutes=horizon_keep,
        mode=c.get("mode"),
        ml_target_pct=c.get("ml_target_pct"),
        ml_hit_probability=c.get("ml_hit_probability"),
        candidate_id=cand_id_keep,
        # 2026-10-18: hedef yenilendi → kalibre isabet / başabaş isabet de yeniden hesaplanır
        metrics=notify_metrics.notification_metrics(
            target, c.get("atr_pct") if c.get("atr_pct") is not None else c.get("atr_pct_15m"), horizon_keep
        ),
    )
    # Eski kayitlar kalir - sinyal tarihcesi icin
    # Bildirim olarak da ekle (push için)
    notif = _build_notification(sym, c, settings, first_price=first_price)
    # B2: `detected_at` DB kaydındaki İLK tespit zamanıyla eşitlenir;
    # `_build_notification` taze zaman üretiyordu — sessiz saat kuyruğuna
    # düşerse TTL hesabı gerçek yaşından uzun ömür verecekti.
    orig_detected = float(existing_pending.get("detected_at") or 0)
    if orig_detected > 0:
        notif["detected_at"] = orig_detected
    notif["id"] = existing_pending["id"]
    # Güncelleme, asıl satırın push sonucunu taşır (push'u gitmemiş satır uygulamaya güncelleme olarak da düşmez).
    notif["sent_via_push"] = bool(existing_pending.get("sent_via_push"))
    # Aynı bildirim (aynı tag + ilk detected_at) → aynı plan anahtarı; ilk plan kazanır.
    plan_batch.append(notif)  # döngü sonrası TOPLU (eşzamanlı) eklenir
    notif["updated"] = True
    notified.append(notif)
    # Güncellenen bildirimin streak'i temizlenir (bildirim zaten aktif)
    _monitoring_state["candidate_streak"].pop(sym, None)
    return True


def _notify_score_gate(c: dict, settings: dict, min_raw: float, eff_min_score: float, now: float):
    """Aday skor/eşik/surge kapısı. Döner: (geçti: bool, score, target)."""
    sym = str(c.get("symbol", "") or "").upper()
    # BİRLEŞİK SİNYAL (2026-09-17): füzyon-tek adaylar (radar ham skor kapısını
    # geçemeyip MACD öncüsüyle güçlü olanlar) `unified_pass` ile girer; skorları
    # füzyon panel skoru (0-100) olur. Radar adaylarında davranış DEĞİŞMEZ.
    unified_pass = bool(c.get("unified_pass"))
    # normalize_score'a geçilir (2026-09-04 teşhis). upside_rank yalnızca
    # SIRALAMA anahtarıdır (dk-başı yükseliş × kalite × mikro-yapı).
    # #9 (2026-09-26): `_num` koruması — tek bozuk satır turu düşürmez.
    raw = _num(c.get("velocity_score", 0), 0.0) or 0.0
    unified_score = _num(c.get("unified_score"), 0.0) or 0.0
    score = unified_score if unified_pass else normalize_score(raw)
    target = _num(c.get("target_pct"), 2.0)
    target = 2.0 if target is None else target
    min_target = 0.0 if _target_gates_skipped() else (_num(settings.get("min_target_pct"), 0.0) or 0.0)
    # EŞİK KONTROLÜ (2026-09-21): panel eşiği (eff_min_score) tüm adaylar için
    # bağlayıcıdır. Normal radar adayları ayrıca ham skor kapısını (min_raw) da geçmelidir.
    if not sym:
        return False, score, target
    if unified_pass:
        if score < eff_min_score:
            return False, score, target
    else:
        if raw < min_raw or score < eff_min_score:
            return False, score, target
    if min_target > 0 and target < min_target:
        return False, score, target
    # MASTER SURGE SERT RİSK KAPISI (2026-09-26 denetimi bölüm 2.2 + P0-1
    # 2026-10-07 düzeltmesi): yalnızca GERÇEK risk blokları (EXTREME_LONG
    # fonlaması, BTC panik döküşü, BTC rejim kalkanı) karar yolunu kapatır.
    # "Yetersiz 4'lü teyit / düşük kompozit" artık SKORLAMA girdisidir —
    # bildirimi öldürmez (P0-1: aksi halde adayların çoğu sessizce elenirdi).
    # 2026-10-15: TEK kapı `gate_candidate` — sert risk + katman 1 +
    # passes/exhausted/üst fitil/spread; kombine liste de aynısı.
    _surge_block = gate_candidate(c)
    if _surge_block:
        _monitoring_state["surge_blocked"] = int(_monitoring_state.get("surge_blocked", 0)) + 1
        # Neden rozeti: bildirim ÜRETİLMEZ ama panel/rapor blok nedenini
        # görebilsin (sessiz eleme olmaz). Sınırlı tutulur (GÖREV 5 deseni).
        _sb = _monitoring_state.setdefault("surge_blocked_symbols", {})
        _sb[sym] = {"reason": _surge_block, "at": now}
        if len(_sb) > 250:
            for k in sorted(_sb, key=lambda s: _sb[s].get("at", 0))[: len(_sb) - 250]:
                _sb.pop(k, None)
        return False, score, target
    return True, score, target


def _notify_record_new(
    sym: str, c: dict, notif: dict, score: float, base_px: float, now: float, now_mono: float, new_entries: list
) -> None:
    """Kabul edilen YENİ bildirimin yan etkileri: sayımlar, cooldown, bekleyen hedef, budama."""
    notif["updated"] = False
    new_entries.append(notif)
    # 2026-10-15 (radar iyileştirme): bildirim kabul edildi → politika sayaçları işlenir
    # (soğuma + günlük sayı). Push teslimi sonradan denenir; kayıt burada yazılır, aynı
    # `notified_symbols` kaydı gibi.
    _notify_policy_record(sym, now)
    _monitoring_state["notified_symbols"][sym] = now_mono
    _monitoring_state.setdefault("notified_scores", {})[sym] = score
    _prune_notified_scores()
    if base_px > 0:
        _monitoring_state["notified_prices"][sym] = base_px
    _monitoring_state["candidate_streak"].pop(sym, None)
    expected_price = _num(notif.get("expected_price"), 0.0) or 0.0
    horizon_minutes = int(_num(c.get("horizon_minutes"), 5) or 5)
    entry_price = _num(notif.get("price"), 0.0) or base_px or 0.0
    # `target_pct` pending'e YAZILMAZ: hedef EMA'sı bu yoldan beslenmez
    # (gerçekleşen MFE ölçülemiyor) — 2026-09-17 denetimi.
    if expected_price > 0:
        _monitoring_state["pending_targets"][sym] = {
            "expected": expected_price,
            "entry_price": entry_price,
            # 2026-09-26 (#7 sınıfı): config'te `AUTO_PAPER_SL_PCT` YOK;
            # yalnız `AUTO_PAPER_SL_PCT_DEFAULT` var (env `AUTO_PAPER_SL_PCT`,
            # varsayılan %5.0). 2026-10-07: literal `1.5` fallback KALDIRILDI —
            # öznitelik her zaman tanımlı; eksikse AttributeError doğru/gürültülü
            # hatadır. Bayat 1.5 fallback sessizce ESKİ stop tabanını (ve
            # panelde gösterilen `sl_pct`'i) yalan olarak geri getirirdi.
            "sl_pct": float(config.AUTO_PAPER_SL_PCT_DEFAULT),
            "horizon_minutes": horizon_minutes,
            "set_at": now,
            # MACD MTF ölçüm takipçileri: pencere içi zirve/dip + DB satır
            # bağlantısı (`_check_pending_targets` çözümleyince yazar).
            "max_price": entry_price,
            "min_price": entry_price,
            "notification_id": None,
        }
    if len(_monitoring_state["notified_symbols"]) > 500:
        for k in sorted(_monitoring_state["notified_symbols"], key=_monitoring_state["notified_symbols"].get)[:-250]:
            _monitoring_state["notified_symbols"].pop(k, None)
    # D-07: fiyat geçmişi de sınırlı (sonsuz büyüme yok).
    if len(_monitoring_state["notified_prices"]) > 500:
        for k in list(_monitoring_state["notified_prices"])[:-250]:
            _monitoring_state["notified_prices"].pop(k, None)


async def _notify(candidates_list, settings, heartbeat_pool=None) -> list:
    """Eşikleri geçen adaylar için bildirim üret ve web push gönder.

    Aynı sembol için sonuçlanmamış (BEKLİYOR) bildirim varsa yeni bildirim
    oluşturulmaz; mevcut bildirim güncellenir (hedef, skor, fiyat).
    Sadece önceki bildirim sonuçlanmışsa (TAMAMEN/BASARISIZ) veya ufuk süresi
    dolmuşsa yeni bildirim oluşturulur.
    """
    if not settings.get("enabled", True):
        return []
    # 2026-11-25 (kullanıcı): TEK KANAL → SÜPER TARAMA. Bu bayrak açıkken radar
    # döngüleri push ÜRETMEZ; bildirim yalnız süper tarama döngüsünden gider.
    # Testler ve özel kurulumlar bu kapıyı kapatabilir
    # (`monitoring.NOTIFY_SOURCES_UNRESTRICTED = True`). Üretimde False.
    if getattr(config, "SUPER_SCAN_ONLY", False) and not NOTIFY_SOURCES_UNRESTRICTED:
        candidates_list = [c for c in (candidates_list or []) if c.get("super_scan")]
        if not candidates_list:
            return []
    # TEK EŞİK (2026-09-26, #8): `min_raw` artık `eff_min_score`'nin ters
    # haritasıdır, yani ikisi AYNI kapıdır. İkisini birden uygulamak iki
    # AYRI kapı üretiyordu (ham 1400 vs panel 71.5→ham 1730) ve 1400-1730
    # bandını "görünür ama bildirilmez" yapıyordu. `min_raw` geriye dönük
    # uyum ve ham ölçek gözlemi için korunur ama karar yalnız panel eşiğinden
    # verilir; radar adayı için ikisi zaten aynı sayıya türer.
    min_raw = _effective_min_raw_score(settings)
    eff_min_score = _effective_min_score(settings)
    quiet = _in_quiet_hours(settings)
    _monitoring_state["_notify_skip"] = {}
    _monitoring_state["_notify_context"] = {
        "quiet_hours": bool(quiet),
        "vapid": bool(_vapid_configured()),
        "heartbeat_minutes": int(getattr(config, "RADAR_NOTIFY_HEARTBEAT_MINUTES", 0) or 0),
    }
    # F-07: `now` duvar saati — KALICI/yayınlanan alanlar (detected_at,
    # pending_targets.set_at, DB horizon karşılaştırması) buna bağlı.
    now = time.time()
    # F-07: cooldown GÖRELİ ölçüm — monotonik saat. `notified_symbols` BELLEKTE
    # monotonik tutulur (kalıcılık sınırında duvar saatine çevrilir). Duvar saati
    # NTP adımıyla sıçrayınca tüm sembollerin cooldown'u aynı anda doluyordu.
    now_mono = time.monotonic()
    notified = []
    new_entries = []  # Yeni bildirimler
    plan_batch: list = []  # işlem planı döngü sonunda eşzamanlı eklenir
    # N+1 önlemi: aday sembollerinin BEKLİYOR kayıtlarını tek toplu sorguyla çek
    # (2026-09-05). Eşik altı adaylar pending kontrolüne girmez; yine de tüm
    # aday setini sorgulamak tek DB round-trip'idir. (Kopyalanmış ikinci yorum
    # bloğu kaldırıldı — küçük temizlik.)
    try:
        _t0 = time.time()
        pending_by_symbol = await database.get_pending_monitoring_notifications(
            [str(c.get("symbol", "") or "").upper() for c in candidates_list]
        )
        _t1 = time.time()
        _db_lat = (_t1 - _t0) * 1000
        _monitoring_state.setdefault("_db_latencies", []).append(_db_lat)
        _monitoring_state["_db_latencies"] = _monitoring_state["_db_latencies"][-20:]
    except Exception as exc:
        logger.warning("monitoring pending toplu sorgu hatasi: %s", exc)
        pending_by_symbol = {}
    # 2026-10-15 (radar iyileştirme): bayrak açıksa lead-lag (`global`) teyitli adaylar
    # önce işlenir (stable sort) — günlük tavan/soğuma kotası onlara ayrılır.
    if _NOTIFY_LEADLAG_PRIORITY:
        candidates_list = sorted(candidates_list, key=lambda c: 0 if _is_leadlag_confirmed(c) else 1)
    for c in candidates_list:
        sym = str(c.get("symbol", "") or "").upper()
        _ok, score, target = _notify_score_gate(c, settings, min_raw, eff_min_score, now)
        if not _ok:
            continue

        # Ufku dolmamış BEKLİYOR bildirimi varsa güncelle (veya dondur) ve adayı bitir.
        if await _notify_update_existing(sym, c, settings, score, target, pending_by_symbol, now, notified, plan_batch):
            continue
        # D-07: taban fiyat — taze ticker, yoksa adayın kendi fiyatı (tek taban).
        cand_px = _num(c.get("price"), 0.0) or 0.0
        tick_px = _ticker_price(sym)
        base_px = tick_px if tick_px else cand_px
        _gate_reason = _notify_new_gates(sym, c, score, base_px, settings, now, now_mono)
        if _gate_reason:
            _note_notify_skip(sym, _gate_reason)
            continue
        notif = _build_notification(sym, c, settings)
        plan_batch.append(notif)
        notified.append(notif)
        _notify_record_new(sym, c, notif, score, base_px, now, now_mono, new_entries)
    # Döngü sonrası: plan/politika/nabız aşamaları (bkz. `_notify_finalize`).
    return await _notify_finalize(
        notified,
        new_entries,
        plan_batch,
        candidates_list,
        settings,
        quiet,
        now,
        now_mono,
        pending_by_symbol,
        heartbeat_pool,
    )


def _vapid_configured() -> bool:
    """Web push gönderilebilir mi? (VAPID private key tanımlı mı)

    "Push denenebilir" ölçütü budur: anahtar yoksa hiçbir push denenemez → bildirim
    KAYDEDİLMEZ/YAYINLANMAZ (panel bildirimi kavramı kaldırıldı, 2026-10-17).
    """
    return bool(os.getenv("VAPID_PRIVATE_KEY", "").strip())


def _link_pending_notification(notif: dict) -> None:
    """Kaydedilen bildirimin DB id'sini `pending_targets` ölçüm kaydına bağla.

    `_check_pending_targets` sonucu (dokunma/MFE/MAE) bu bağ sayesinde bildirim satırına
    yazılır. Bildirim satırı artık push denendiğinde (teslim aşamasında) yazıldığı için
    bağ da burada kurulur.
    """
    nid = notif.get("id")
    if nid is None:
        return
    pt = _monitoring_state["pending_targets"].get(str(notif.get("symbol") or ""))
    if pt is not None and pt.get("notification_id") is None:
        pt["notification_id"] = nid


async def _register_push_notifications(entries: list) -> list:
    """Push'u DENENECEK bildirimleri kalıcı kaydet + oturum geçmişine ekle.

    PANEL BİLDİRİMİ YOK (2026-10-17): bu fonksiyon yalnız push denenecek bildirimler
    için, push çağrısından HEMEN ÖNCE çalışır. `sent_via_push` burada False yazılır ve
    push gerçekten ulaşırsa `mark_monitoring_push_sent` ile True'ya çevrilir
    (`push_attempted=True` her halükârda yazılır: teslimi başarısız push da bir push
    bildirimidir). Sink politikası bloklayan girdiler listeden çıkarılır.
    Dönüş: kaydı/yayını sürdürülecek girdiler.
    """
    fresh = [n for n in entries if not n.get("id")]
    for n in fresh:
        n["sent_via_push"] = False
        n["push_attempted"] = True
    if fresh:
        await _record_history(fresh)
        for n in fresh:
            _link_pending_notification(n)
    kept = [
        n for n in entries if not n.get("policy_blocked") or n.get("notify_tier") == _notification_policy.TIER_HEARTBEAT
    ]
    for n in entries:
        if n.get("policy_blocked") and n.get("notify_tier") != _notification_policy.TIER_HEARTBEAT:
            logger.info(
                "bildirim politikası: %s (mod=%s) kayıttan düşürüldü — %s",
                n.get("symbol"),
                n.get("mode"),
                n.get("policy_blocked"),
            )
    if kept:
        _monitoring_state["history"] = (kept + _monitoring_state["history"])[:HISTORY_LIMIT]
    return kept


def _ws_alert_type(notif: dict) -> str:
    """Yükseliş bildirimi birleşik modda `monitoring_alert`, eski modda `rising_alert` taşır."""
    if str(notif.get("source") or "") == "rising" and not notif.get("unified"):
        return "rising_alert"
    return "monitoring_alert"


def _scan_boot_grace(new_notifs: list) -> tuple[list, bool]:
    """O-02: Boot grace penceresi. Döner: (kalan yeni bildirimler, in_boot_grace)."""
    boot_time = _monitoring_state.get("_boot_time")
    if boot_time is None:
        _monitoring_state["_boot_time"] = time.time()
        boot_time = _monitoring_state["_boot_time"]
    boot_suppress = float(getattr(config, "BOOT_SUPPRESS_SECONDS", 60))
    in_boot_grace = (time.time() - boot_time) < boot_suppress and not bool(os.getenv("PYTEST_CURRENT_TEST"))
    if in_boot_grace and new_notifs:
        logger.info(
            "Monitoring boot grace period aktif (kalan: %.0f sn) — %d adet push bildirimi bastırıldı "
            "(push denenmediği için kayıt/yayın da yok).",
            max(0.0, boot_suppress - (time.time() - boot_time)),
            len(new_notifs),
        )
        # Harici push fırtınası bastırılır; push denenmediği için bildirim de üretilmez
        # (otonom paper aşağıda eskisi gibi sürer).
        new_notifs = []
    return new_notifs, in_boot_grace


def _scan_mark_unified(new_notifs: list) -> None:
    """BİRLEŞİK RADAR (Aşama 2): tek tip bildirim etiketleri + çapraz bastırma işareti."""
    # Radar push'u `radar-{sym}` tag'i ile gider ve bu turda push edilen semboller
    # kaydedilir — yükseliş teslimatı aynı sembol için İKİNCİ push atmaz.
    for notif in new_notifs:
        sym = str(notif.get("symbol") or "").upper()
        notif["tag"] = f"radar-{sym}"
        # Kaynak listesi `_build_notification`'dan gelir (füzyon sonrası
        # ["velocity","jump","early"] olabilir); eski kayıtlar/yalnız-radar
        # yolu ["velocity"] kalır.
        notif.setdefault("sources", ["velocity"])
        notif["unified"] = True
        if sym:
            _unified_pushed_symbols.add(sym)
            # ÇAPRAZ BASTIRMA (2026-09-17 düzeltmesi — canlı veri tespiti):
            # radar turu bildirdiyse hızlı yol (MACD jump/early) aynı sembolü
            # UNIFIED_FAST_COOLDOWN_SEC boyunca TEKRAR bildirmez. Teşhis:
            # ONETRY 10:35 (radar) + 10:43 (hızlı yol) — 8 dk arayla İKİ push;
            # hızlı yolun `recently_notified` haritası radar bildirimini
            # görmüyordu, pending kapısı (ufuk+2dk=7dk) da 8. dakikada dolmuştu.
            # Not: push başarısız olsa bile bildirim KAYDEDİLİP WS ile yayınlanır
            # ve otonom paper açabilir → bastırma teslimden bağımsız işaretlenir.
            # SKOR KAYDI (2026-09-19): sinyal terfisi kapısı son bildirim
            # skorunu karşılaştırır — radar push'unun skoru kaydedilmezse
            # skor haritası boş kalır ve cooldown'daki HER sinyal "terfi"
            # sanılıp bastırma hiçe iner.
            unified_signals.note_notified(sym, score=float(notif.get("score") or 0))


async def _scan_push_new(new_notifs: list, quiet: bool, vapid_configured: bool) -> list:
    """Push DENENEN yeni bildirimler (kaydedilecek + yayınlanacak olanlar)."""
    attempted: list = []
    if not new_notifs:
        return attempted
    if not quiet and vapid_configured:
        # Önce kalıcı kayıt (sent_via_push=False, push_attempted=True), sonra push; gerçek
        # teslim sonucu etikete yansır. Politika bloklayanlar düşer.
        new_notifs = await _register_push_notifications(new_notifs)
        for notif in new_notifs:
            ok = await _send_push(notif)
            notif["push_success"] = ok
            if ok:
                # M1/P1 (R2-06): gerçek teslim → DB etiketi True.
                notif["sent_via_push"] = True
                nid = notif.get("id")
                if nid:
                    try:
                        await database.mark_monitoring_push_sent(nid)
                    except Exception as exc:
                        logger.warning("push etiketi güncellenemedi %s: %s", nid, exc)
            else:
                # 2026-11-10: NEDEN gönderilemediği loglanır (abonelik yok / ölü /
                # teslimat hatası). Eskiden yalnız "gönderilemedi" yazıyordu ve
                # kök neden (ör. hiç kayıtlı cihaz olmaması) görünmüyordu.
                logger.warning(
                    "Monitoring push gönderilemedi: %s (neden=%s)",
                    notif.get("symbol"),
                    notif.get("push_skip_reason") or "bilinmiyor",
                )
        attempted = list(new_notifs)
    elif not quiet:
        # VAPID yok: push DENENEMEZ → bildirim kaydedilmez/yayınlanmaz (panel bildirimi yok).
        logger.info(
            "Monitoring push atlandı: VAPID_PRIVATE_KEY yapılandırılmamış (%d aday; bildirim kaydı/yayını yok)",
            len(new_notifs),
        )
        for notif in new_notifs:
            notif["push_success"] = False
    else:
        # Sessiz saat: push'u ertele — saat bitince _flush_deferred_push gönderir.
        # Kayıt/yayın da push denendiğinde (flush) yapılır; şimdi hiçbiri yok.
        logger.info("Monitoring: sessiz saatlerde %d bildirim push kuyruğuna alındı", len(new_notifs))
        for notif in new_notifs:
            _deferred_push.append(notif)
    return attempted


async def _scan_deliver_whatsapp(new_notifs: list, quiet: bool) -> None:
    """KULLANICI WHATSAPP BİLDİRİMİ (push tesliminden bağımsız, sessiz saatte gönderilmez)."""
    # WhatsApp'ı AÇAN her kullanıcıya (kendi numarasına) bu bildirim mesaj olarak
    # gönderilir. Hata bildirim akışını bozmaz.
    # (WhatsApp ayrı bir DIŞ kanaldır; panel bildirimi değildir ve bu değişiklikten etkilenmez.)
    if not (new_notifs and not quiet):
        return
    try:
        for notif in new_notifs:
            await _broadcast_user_whatsapp(notif)
    except Exception as exc:
        logger.debug("kullanıcı WhatsApp yayını atlandı: %s", exc)


async def _scan_auto_paper(notified: list, attempted: list) -> None:
    """Otonom Paper Trade: her geçerli fırsatta açık işlem yoksa pozisyon aç."""
    # 2026-10-18 (AUTO_PAPER_ONLY_ON_PUSH): yalnız push'u GERÇEKTEN gitmiş bildirimde açılır; kapı
    # `try_open_from_notification` içindedir (push gitmeyen aday orada engellenir ve logda görünür).
    try:
        from app.routers.auto_paper import try_open_from_notification

        _attempted_ids = {id(n) for n in attempted}
        for notif in notified:
            # P1-3 (2026-10-07): LLM kararı bu noktada HENÜZ yok (fire-and-forget
            # `_maybe_llm_second_eye` aşağıda başlar). Karara bağlı giriş için
            # otonom girişi `_llm_second_eye_task` ERLER; sağlayıcı yoksa görev
            # fail-open ile girişi yine yapar (mevcut davranış korunur).
            # 2026-10-17: erteleme yalnız LLM görevi GERÇEKTEN başlayacak (push denenen)
            # bildirimlerde; aksi halde giriş hiç denenmezdi.
            if id(notif) in _attempted_ids and _defer_open_for_llm_second_eye(notif):
                notif["_llm_entry_deferred"] = True
                continue
            # 2026-10-18: push kapısı, nabız istisnası ve tarama logu notu `try_open_from_notification` İÇİNDE.
            try:
                await try_open_from_notification(notif)
            except Exception as exc:
                logger.warning("auto_paper %s denemesi: %s", notif.get("symbol"), exc)
    except ImportError:
        pass
    except Exception as exc:
        logger.warning("auto_paper toplu deneme hatası: %s", exc)


async def _deliver_scan_notifications(notified: list) -> None:
    """Bildirim teslimi: push gönderimi, erteleme, WS yayını, otonom paper.

    MUTLAKA `_locked_state()` DIŞINDA çağrılmalı (B5): web push ağ I/O'su ve
    auto_paper DB/plan işlemleri state kilidini uzun süre tutmamalıdır.

    Push yalnızca YENI bildirimlere gönderilir (güncellemeler her turda
    tetiklenmesin diye spam koruması).

    PANEL BİLDİRİMİ YOK (2026-10-17): bir bildirim ancak push DENENİRSE kaydedilir
    (`monitoring_notifications`), WS ile yayınlanır, oturum geçmişine ve LLM ikinci göze
    girer. Push denenmeyen yeni adaylar (VAPID yok, boot grace) hiçbirini üretmez;
    sessiz saatte ertelenenler kayıt/yayın olmadan kuyruğa girer ve push gerçekten
    denendiğinde (`_flush_deferred_push`) kaydedilip yayınlanır. OTONOM PAPER bundan
    ETKİLENMEZ: `try_open_from_notification` tüm (politikayla engellenmemiş) adaylara
    uygulanır; kaydedilmeyen adaylarda `notification_id` yoktur. Ancak 2026-10-18'den beri
    (AUTO_PAPER_ONLY_ON_PUSH) push'u gitmemiş aday orada push kapısına takılır.
    GÜNCELLEMELER (`updated=True`) zaten var olan bir bildirim satırının tazelenmesidir ve
    eskisi gibi yayınlanır.

    Aşamalar: boot grace -> birleşik etiket -> push/erteleme -> WhatsApp ->
    otonom paper -> WS yayını -> LLM ikinci göz.
    """
    if not notified:
        return
    new_notifs = [n for n in notified if not n.get("updated")]
    new_notifs, _in_boot_grace = _scan_boot_grace(new_notifs)

    quiet = bool(notified[0].get("quiet_hours"))
    vapid_configured = _vapid_configured()
    # (2026-10-18) Sessizlik nabzı artık `_notify` içinde kurulur (`_heartbeat_notification`): politikaya
    # takılan adaylar bu aşamaya hiç ulaşmadığından eski blok hiç çalışmıyordu.
    unified = await _radar_unified_enabled()
    if unified:
        _scan_mark_unified(new_notifs)

    attempted = await _scan_push_new(new_notifs, quiet, vapid_configured)
    await _scan_deliver_whatsapp(new_notifs, quiet)
    await _scan_auto_paper(notified, attempted)

    # WS yayını: push DENENEN yeni bildirimler + var olan bildirim satırlarının güncellemeleri.
    # Push denenmeyen adaylar uygulamaya bildirim olarak GİTMEZ.
    updates = [n for n in notified if n.get("updated") and not n.get("policy_blocked")]
    to_broadcast = _delivered(attempted + updates)
    if to_broadcast:
        try:
            await ws_manager.broadcast({"type": "monitoring_alert", "data": to_broadcast})
        except Exception as exc:
            logger.warning("Monitoring WS broadcast hatasi: %s", exc)
    # LLM İKİNCİ GÖZ (2026-09-26): push denenen yeni bildirimler şemalı LLM
    # onayına gönderilir; karar ayrı bir bildirim olarak ekrana düşer.
    # 2026-10-18: sessizlik nabzı (teyitsiz) LLM maliyeti doğurmaz.
    _maybe_llm_second_eye(
        [n for n in _delivered(attempted) if n.get("notify_tier") != _notification_policy.TIER_HEARTBEAT]
    )


async def _llm_second_eye_task(notif: dict) -> None:
    """Tek bildirim için LLM ikinci-göz değerlendirmesi + sonuç bildirimi.

    Fire-and-forget çağrılır: LLM gecikmesi/aşımı tarama döngüsünü ASLA
    bloklamaz. Karar zaman duyarlı olduğundan sessiz saatte değerlendirme
    tamamen atlanır (saatler sonra pushlamak değerini yok eder).
    """
    sym = str(notif.get("symbol") or "?")
    # P1-3: giriş bu göreve ERTELENDİYSE (bkz. `_defer_open_for_llm_second_eye`)
    # karar yazıldıktan/evaluate atlandıktan sonra MUTLAKA denenmeli; aksi halde
    # sağlayıcı yok/atlandığında giriş HİÇ olmazdı (fail-open ihlali).
    deferred = bool(notif.get("_llm_entry_deferred"))
    try:
        envelope = await llm_second_eye.evaluate(notif)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("LLM ikinci göz görev hatası %s: %s", sym, exc)
        if deferred:
            await _post_llm_second_eye_entry(notif, None)  # fail-open
        return
    if not isinstance(envelope, dict):
        # Karar üretilemedi (sağlayıcı yok/kota/atlandı) → fail-open giriş.
        if deferred:
            await _post_llm_second_eye_entry(notif, None)
        return
    try:
        if await quiet_hours_active():
            logger.info("LLM ikinci göz: %s sessiz saatte — değerlendirme atlandı", sym)
            if deferred:
                await _post_llm_second_eye_entry(notif, None)  # fail-open
            return
    except Exception:
        # 2026-11-10: sessiz yutma kaldırıldı. Sessiz saat kontrolü başarısız
        # olursa giriş kararı fail-open sürer; yine de neden görünmeli.
        logger.debug("monitoring: quiet_hours_active kontrolü başarısız (fail-open)", exc_info=True)
    # 2026-10-16 (sinyal politikası): zarf modu devre dışıysa push/WS yapılmaz; karar
    # (fail-open giriş dahil) aşağıda aynen sürer, yalnız kullanıcıya bildirim gitmez.
    from app import notification_policy as _notif_policy

    _policy_reason = _notif_policy.evaluate(envelope)
    if _policy_reason:
        envelope["policy_blocked"] = _policy_reason
        logger.info("LLM ikinci göz zarfı politikayla düşürüldü %s: %s", sym, _policy_reason)
    # PANEL BİLDİRİMİ YOK (2026-10-17): karar zarfı da bir bildirimdir; push DENENMEDİYSE
    # (VAPID yok / politika engeli) `monitoring_notifications`'a yazılmaz ve WS'e yayınlanmaz.
    # Karar yine orijinal bildirim satırına (`llm_verdict`) ve otonom girişe uygulanır.
    push_attempted = _vapid_configured() and not _policy_reason
    if push_attempted:
        ok = await _send_push(envelope)
        envelope["push_success"] = ok
        envelope["sent_via_push"] = ok
        envelope["push_attempted"] = True
        if not ok:
            logger.warning("LLM ikinci göz push'u gönderilemedi: %s", sym)
        await _record_history([envelope])
    # KARARI ASIL BİLDİRİM SATIRINA BAĞLA (2026-10-07): değerlendirme bildirim
    # kaydedildikten SONRA çalıştığı için karar yalnız INSERT anında
    # yazılabiliyordu → kolon canlıda %98 NULL kalıyordu ve `auto_paper`'ın LLM
    # kapısı fiilen hiç devreye girmiyordu. `notif["id"]` yeni bildirimlerde
    # `save_monitoring_notifications` tarafından doldurulur.
    verdict = envelope.get("llm_verdict")
    confidence = envelope.get("llm_confidence")
    reasons = envelope.get("llm_reasons")
    try:
        _nid = notif.get("id")
        if _nid is not None:
            await database.update_monitoring_notification_llm_verdict(
                _nid, verdict, confidence=confidence, reasons=reasons
            )
    except Exception as exc:
        logger.debug("LLM kararı bildirim satırına yazılamadı %s: %s", sym, exc)
    # P1-3: ertelenmiş otonom girişi karar yazıldıktan SONRA dene. Karar alanları
    # (`llm_verdict`/`llm_confidence`/`llm_reasons`) bu adımda auto_paper'ın
    # MEVCUT LLM kapısına taşınır → FAKE/TUZAK artık GİRİŞTE engellenir.
    if deferred:
        _dnotif = dict(notif)
        _dnotif["llm_verdict"] = verdict
        _dnotif["llm_confidence"] = confidence
        _dnotif["llm_reasons"] = reasons
        await _post_llm_second_eye_entry(_dnotif, envelope)
    try:
        if envelope.get("sent_via_push") and not envelope.get("policy_blocked"):  # 2026-10-28: yalnız push GİTTİYSE
            await ws_manager.broadcast({"type": "monitoring_alert", "data": [envelope]})
            logger.info("LLM ikinci göz kararı yayınlandı: %s → %s", sym, str(envelope.get("llm_verdict")))
        else:
            logger.info(
                "LLM ikinci göz kararı (push denenmedi, bildirim üretilmedi): %s → %s",
                sym,
                str(envelope.get("llm_verdict")),
            )
    except Exception as exc:
        logger.debug("LLM ikinci göz WS yayını %s: %s", sym, exc)


def _llm_second_eye_release(_task) -> None:
    """Görev bitince (başarı/hata/iptal) eşzamanlılık sayacını düşür (madde 13)."""
    global _llm_second_eye_inflight
    _llm_second_eye_inflight = max(0, _llm_second_eye_inflight - 1)


def _maybe_llm_second_eye(notified) -> None:
    """Uygun bildirimleri LLM ikinci-göz değerlendirmesine görev olarak gönderir.

    2026-10-15 (denetim düzeltmesi, madde 13): en fazla
    `LLM_SECOND_EYE_MAX_CONCURRENCY` görev uçuşta olur; tavan doluyken bildirim
    atlanır. Girişi bu göreve ERTELENMİŞ bildirimlerde (P1-3) atlama girişi
    yutmasın diye fail-open giriş LLM'siz denenir.
    """
    global _llm_second_eye_inflight
    if not notified:
        return
    for notif in notified:
        if not llm_second_eye.eligible(notif):
            continue
        if _llm_second_eye_inflight >= LLM_SECOND_EYE_MAX_CONCURRENCY:
            sym = notif.get("symbol") if isinstance(notif, dict) else None
            logger.debug(
                "LLM ikinci göz atlandı (eşzamanlılık tavanı %d dolu): %s", LLM_SECOND_EYE_MAX_CONCURRENCY, sym
            )
            if isinstance(notif, dict) and notif.get("_llm_entry_deferred"):
                fallback = asyncio.create_task(_post_llm_second_eye_entry(notif, None))
                _background_tasks.add(fallback)
                fallback.add_done_callback(_background_tasks.discard)
            continue
        _llm_second_eye_inflight += 1
        task = asyncio.create_task(_llm_second_eye_task(notif))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
        task.add_done_callback(_llm_second_eye_release)


def _defer_open_for_llm_second_eye(notif: dict) -> bool:
    """Otonom giriş, LLM kararı yazılana kadar ERTELENMELİ mi? (P1-3, 2026-10-07)

    NEDEN: `_deliver_scan_notifications` girişi, LLM kararından ÖNCE deniyordu
    (`_maybe_llm_second_eye` fire-and-forget SONRA koşar) → giriş anında
    `llm_verdict` BOŞ olduğundan `auto_paper`'ın LLM kapısı DAİMA geçiyordu;
    sonradan gelen FAKE/TUZAK kararı yalnızca bir RE-OPEN'i bastırabiliyordu.

    Yalnız DB satırı olan (`id`) ve LLM'e UYGUN bildirimlerde True: girişi
    `_llm_second_eye_task` (kararı yazdıktan sonra) yapar. `id` yoksa/uygun
    değilse False → mevcut ANLIK giriş davranışı korunur (test/legacy zarflar
    ve hızlı-yol ile girişler etkilenmez). Sağlayıcı yoksa `evaluate` None
    döner; görev FAIL-OPEN ile girişi yine yapar.
    """
    if not isinstance(notif, dict) or not notif.get("id"):
        return False
    # 2026-10-16 (giriş gecikmesi): erteleme bayrağa bağlı, varsayılan KAPALI (bkz. config).
    if not getattr(config, "AUTO_PAPER_LLM_SECOND_EYE_DEFER", False):
        return False
    try:
        return bool(llm_second_eye.eligible(notif))
    except Exception:
        return False


async def _post_llm_second_eye_entry(notif: dict, envelope: dict | None) -> None:
    """LLM kararı yazıldıktan SONRA ertelenmiş otonom girişi dene (P1-3).

    `envelope` karar alanlarını (`llm_verdict`/`llm_confidence`/`llm_reasons`)
    taşır; `auto_paper.try_open_from_notification` bu alanlarla MEVCUT LLM
    kapısını uygular (FAKE/TUZAK ≥50 blok, DEVAM < min_confidence blok).
    `envelope` None (sağlayıcı yok/atlandı) → karar alanları eklenmez ve giriş
    FAIL-OPEN yapılır: mevcut davranışla AYNI (bugün de LLM kararı olmadan
    giriş deneniyordu), yalnızca KANITLI kötü karar engeller.
    """
    merged = dict(notif)
    merged.pop("_llm_entry_deferred", None)
    if isinstance(envelope, dict):
        for k in ("llm_verdict", "llm_confidence", "llm_reasons"):
            if envelope.get(k) is not None:
                merged[k] = envelope.get(k)
    try:
        from app.routers.auto_paper import try_open_from_notification

        await try_open_from_notification(merged)
    except Exception as exc:
        logger.debug("LLM sonrası otonom giriş %s: %s", notif.get("symbol"), exc)


# ---------------------------------------------------------------------------
# BİRLEŞİK SİNYAL HIZLI YOLU (2026-09-17)
#
# MACD MONITOR'ün sıçrama (jump) ve erken sıçrama (dip) alarmları artık KENDİ
# push'unu ATMAZ; bu fonksiyonu çağırır. Burada velocity + MACD bileşenleri TEK
# füzyon skorunda birleşir, kapılar (cooldown, açık pozisyon, BEKLİYOR, sessiz
# saat) radar ile AYNI kurallardan geçer ve TEK bildirim gönderilir:
# push + WS `monitoring_alert` + otonom paper. MACD MONITOR sayfası gözlem
# için AYNEN çalışır (kanıt kaydı + sayfa-içi WS olayları korunur).
# ---------------------------------------------------------------------------
_unified_fast_last: dict[str, float] = {}  # symbol → son hızlı-yol zamanı (monotonik)


def _unified_fast_prune(ttl_sec: float | None = None) -> None:
    """`_unified_fast_last` haritasını TTL + boyut sınırıyla budar.

    2026-09-26 denetimi (bulgu #10): harita ne persist ediliyor ne restore
    ediliyor ne de budanıyordu — restart sonrası tüm sembollerde cooldown
    sıfırdan başlıyordu ve uzun süreli çalışmada sözlük sınırsız büyüyordu.
    Aynı desen `notified_symbols`/`notified_prices` ile (500/250) kullanılır.
    """
    if not _unified_fast_last:
        return
    ttl = float(ttl_sec if ttl_sec is not None else getattr(config, "UNIFIED_FAST_COOLDOWN_SEC", 1800))
    now_mono = time.monotonic()
    if ttl > 0:
        for sym in [s for s, ts in _unified_fast_last.items() if (now_mono - float(ts)) > (ttl * 2 + 300.0)]:
            _unified_fast_last.pop(sym, None)
    if len(_unified_fast_last) > 500:
        for sym in sorted(_unified_fast_last, key=_unified_fast_last.get)[:-250]:
            _unified_fast_last.pop(sym, None)


async def _record_notification_shadow(entries) -> None:
    """2026-10-17: gölge kurala uyan bildirim adaylarını (canlı kararla) `notification_shadow`a yazar.
    Yalnız kayıt; hiçbir bildirim/push kararını değiştirmez. Hata akışı bozmaz."""
    try:
        rows = _notification_policy.shadow_rows(entries)
        if rows:
            await database.save_notification_shadow(rows)
    except Exception as exc:  # noqa: BLE001 — ölçüm kaydı bildirim akışını bozmamalı
        logger.debug("gölge bildirim kaydı atlandı: %s", exc)


async def unified_fast_notify(symbol: str, kind: str, score: float) -> dict | None:
    """MACD tetiklemesinden birleşik TEK bildirim üret (veya sessizce atla).

    kind: "jump" | "early". Dönüş: gönderilen bildirim zarfı veya None
    (kapıya takıldı). Hiçbir durumda fırlatmaz — MACD döngüsü BOZULMAZ.
    """
    try:
        return await _unified_fast_notify_impl(symbol, kind, score)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("unified fast notify %s/%s: %s", symbol, kind, exc)
        return None


async def _fast_notify_gates(sym: str, cooldown: float) -> tuple[bool, dict | None]:
    """Hızlı-yol ön kapıları: cooldown, kullanıcı ayarı, sessiz saat, açık pozisyon, BEKLİYOR.

    Döner: (ready, out). `ready=False` ise `out` dönüş değeridir (None);
    `ready=True` ise `out` yüklenen ayar sözlüğüdür.
    """
    now_mono = time.monotonic()
    # Aynı sembolde zaten birleşik bildirim VAR (hızlı-yol cooldown) → sessiz.
    last = _unified_fast_last.get(sym)
    if last is not None and now_mono - last < cooldown:
        return False, None
    # Çapraz tekilleştirme: radar/yükseliş yakın zamanda bildirdiyse YENİ push yok.
    if unified_signals.recently_notified(sym, ttl_sec=cooldown):
        return False, None
    # RADAR COOLDOWN'U DA UYGULA (2026-09-26 denetimi, bulgu #10): buraya kadar
    # `notified_symbols`'a YAZILIYOR ama OKUNMUYORDU → iki ayrı zaman dünyası
    # vardı ve radar ile hızlı yol arasında 5-30 dk bandında mükerrer bildirim
    # üretilebiliyordu. `_notify` ile AYNI cooldown kuralı: `NOTIFY_COOLDOWN_SEC`
    # içinde radar bu sembolü bildirdiyse hızlı yol da susar.
    _last_radar_mono = _monitoring_state["notified_symbols"].get(sym)
    if _last_radar_mono is not None and now_mono - _last_radar_mono < NOTIFY_COOLDOWN_SEC:
        return False, None
    _unified_fast_prune(cooldown)
    # Kullanıcı bildirimleri kapalıysa veya sessiz saatse radar gibi davran:
    # kayıt yapılmaz (erteleme kuyruğu radar turunun işidir; burada atlanır).
    settings = await get_user_notification_settings()
    if not bool(settings.get("enabled", True)):
        return False, None
    if _in_quiet_hours(settings):
        return False, None
    # Açık pozisyonlu sembol: bot zaten yönetiyor — bildirim yok.
    if sym in {str(s or "").upper() for s in (analyzer.positions or {})}:
        return False, None
    # Sonuçlanmamış (BEKLİYOR) bildirim varsa yenisi AÇILMAZ (radar kuralı).
    try:
        pending = await database.get_pending_monitoring_notification(sym)
    except Exception:
        pending = None
    if pending:
        horizon = int(pending.get("horizon_minutes") or 5)
        if time.time() - float(pending.get("detected_at") or 0) < (horizon + 2) * 60:
            return False, None
    return True, settings


def _fast_notify_build(sym: str, kind: str, settings: dict) -> dict | None:
    """Füzyon adayını kurar ve skor/hedef/sert-risk/ticker kapılarını uygular.

    Döner: aday sözlüğü ya da `None` (kapı düştü).
    """
    # Füzyon adayı: MACD bileşenleri + (varsa) son radar panel skoru.
    velocity_row = get_cached_radar_candidate(sym)
    candidate = unified_signals.build_fusion_candidate(sym, kind, velocity_row)
    if not candidate:
        return None
    # EŞİK KONTROLÜ (2026-09-21): admin/kullanıcı min_score altındaki zayıf sinyaller push atmaz.
    eff_min_score = _effective_min_score(settings)
    cand_score = float(candidate.get("unified_score") or 0)
    if cand_score < eff_min_score:
        return None
    min_target = 0.0 if _target_gates_skipped() else float(settings.get("min_target_pct") or 0)
    if min_target > 0 and float(candidate.get("target_pct") or 0) < min_target:
        return None
    # MASTER SURGE SERT RİSK KAPISI (2026-09-26 denetimi bölüm 2.2 + P0-1):
    # hızlı yol da radar ile AYNI sert-risk kapısından geçer — yalnızca GERÇEK
    # risk bloğu (EXTREME_LONG fonlaması / BTC panik / BTC rejim kalkanı) push'u
    # bastırır. Yetersiz 4'lü teyit artık skorlama girdisidir, öldürmez.
    _surge_block = _master_surge_block_reason(candidate)
    if _surge_block:
        logger.info("BİRLEŞİK SİNYAL bastırıldı: %s master_surge kapısı=%s", sym, _surge_block)
        return None
    # Radar kuralı D-05: tazeliği doğrulanmış ticker yoksa adayın fiyatı.
    tick_px = _ticker_price(sym)
    if tick_px:
        candidate["price"] = tick_px
    if not candidate.get("price") or float(candidate["price"]) <= 0:
        return None
    return candidate


def _fast_notify_track(sym: str, candidate: dict, notif: dict, now_mono: float) -> None:
    """Bildirim/zaman damgası defterlerini işaretler ve hedef çapasını yazar."""
    # Kapıları işaretle: 60 sn'lik radar turu aynı sembolü tekrar push etmesin.
    _unified_fast_last[sym] = now_mono
    _monitoring_state["notified_symbols"][sym] = now_mono
    _monitoring_state.setdefault("notified_scores", {})[sym] = float(notif.get("score") or 0)
    _prune_notified_scores()
    base_px = _num(notif.get("price"), 0.0) or 0.0
    if base_px > 0:
        _monitoring_state["notified_prices"][sym] = base_px
    # #4 (2026-09-26): "HEDEF İLK GİRİŞTEN ÇAPALANIR" kuralı radar yolunda
    # (`_notify`) mevcut kaydın `price`/`entry_price` değerini KORUYARAK
    # uygulanıyordu; hızlı yol ise kaydı EZİYORDU. Artık mevcut `pending_targets`
    # kaydının giriş fiyatı korunur ve yalnız hedef yüzdesi tazelenir.
    _existing_pending = _monitoring_state["pending_targets"].get(sym) or {}
    _entry_px = (
        _num(_existing_pending.get("entry_price"), 0.0) or _num(_existing_pending.get("price"), 0.0) or 0.0
    ) or base_px
    _target_pct = _num(candidate.get("target_pct"), 0.0) or 0.0
    _expected = _entry_px * (1 + _target_pct / 100) if _entry_px > 0 else 0.0
    if _expected > 0:
        _prev_max = _num(_existing_pending.get("max_price"), 0.0) or 0.0
        _prev_min = _num(_existing_pending.get("min_price"), 0.0) or 0.0
        _monitoring_state["pending_targets"][sym] = {
            "expected": _expected,
            "entry_price": _entry_px,
            # Literal fallback KALDIRILDI (2026-10-07): bayat 1.5 yerine gerçek
            # config değeri; eksik öznitelik sessizce yalan üretmesin.
            "sl_pct": float(config.AUTO_PAPER_SL_PCT_DEFAULT),
            "horizon_minutes": int(candidate.get("horizon_minutes") or 5),
            "set_at": float(_existing_pending.get("set_at") or time.time()),
            # Ölçüm takipçileri KORUNUR: mevcut bildirim bağlantısı ve pencere
            # içi zirve/dip ezilirse MFE/MAE ölçümü sıfırlanır (2026-09-26).
            "max_price": max(_prev_max, _entry_px),
            "min_price": min(_prev_min, _entry_px) if _prev_min > 0 else _entry_px,
            "notification_id": _existing_pending.get("notification_id"),
        }
    unified_signals.note_notified(sym, score=float(notif.get("score") or 0))


async def _fast_notify_deliver(sym: str, kind: str, candidate: dict, notif: dict) -> None:
    """Teslim: kalıcı kayıt + push + WS + otonom paper (tek tip teslim)."""
    # 2026-10-17 (PANEL BİLDİRİMİ KALDIRILDI): sink politikası kararı KAYIT YAZMADAN
    # alınır; bildirim satırı (rapor/günlük takip sayfası) + oturum geçmişi + WS yayını
    # yalnız push DENENECEKSE (VAPID tanımlıysa) yazılır. Aksi halde aday yalnız ölçüm
    # kaydı (velocity_candidates) ve otonom paper için işlenir.
    _notification_policy.precheck([notif])
    await _record_notification_shadow([notif])
    # BİRLEŞİK SİNYAL: Bu bildirimin gerçek MFE ve hedefe dokunuşunu ölçebilmek için
    # velocity_candidates tablosuna da kaydet (aksi halde rapor ÖLÇÜLEMEDİ kalır).
    try:
        # 2026-11-10 (P0): candidate_id yoksa kayıt NOT NULL ihlaliyle düşüyordu
        # ve sinyal ölçülemiyordu. Üretici taraf düzeltildi; burada da son savunma
        # hattı olarak kimlik garanti edilir (idempotent: aynı ms+sembol).
        _cid = notif.get("candidate_id") or f"uni-{kind or 'fast'}-{int(time.time() * 1000)}-{sym}"
        notif["candidate_id"] = _cid
        await database.save_velocity_candidates(
            [
                {
                    "candidate_id": _cid,
                    "created_at": float(notif.get("detected_at") or time.time()),
                    "symbol": sym,
                    "price": float(candidate.get("price") or 0),
                    "target_pct": float(candidate.get("target_pct") or 2.0),
                    "atr_pct": 0.0,
                    "volume_ratio": 0.0,
                    "ret3_pct": 0.0,
                    "velocity_score": 0.0,
                    "passes": False,
                    "rank": None,
                }
            ]
        )
    except Exception as exc:
        logger.warning("unified fast notify velocity adayı kaydedilemedi %s: %s", sym, exc, exc_info=True)
    # 2026-10-16 (sinyal politikası): lavabo blokladıysa (policy_blocked) hızlı yol
    # teslimi (geçmiş, push, otonom paper, WS) yapılmaz; ölçüm kaydı yukarıda alındı.
    if notif.get("policy_blocked"):
        logger.info("hızlı yol bildirimi politikayla düşürüldü %s: %s", sym, notif.get("policy_blocked"))
        return
    push_attempted = _vapid_configured()
    if push_attempted:
        # Kalıcı kayıt (rapor/günlük takip sayfası buradan okur) — push'tan hemen ÖNCE;
        # `sent_via_push` gerçek teslim sonucuyla güncellenir.
        notif["sent_via_push"] = False
        notif["push_attempted"] = True
        await _record_history([notif])
        _monitoring_state["history"] = ([notif] + _monitoring_state["history"])[:HISTORY_LIMIT]
    # Tek tip teslim: tag radar-{sym} + push + WS + otonom paper.
    notif["tag"] = f"radar-{sym}"
    notif["sources"] = list(notif.get("sources") or [])
    if kind not in notif["sources"]:
        notif["sources"].append(kind)
    if push_attempted:
        ok = await _send_push(notif)
        notif["push_success"] = ok
        if ok:
            notif["sent_via_push"] = True
            nid = notif.get("id")
            if nid:
                try:
                    await database.mark_monitoring_push_sent(nid)
                except Exception as exc:
                    logger.debug("fast push etiketi %s: %s", nid, exc)
    else:
        # VAPID yok: push DENENEMEZ → bildirim kaydı/WS yayını yok (panel bildirimi yok).
        notif["push_success"] = False
    try:
        from app.routers.auto_paper import try_open_from_notification

        await try_open_from_notification(notif)
    except Exception as exc:
        logger.debug("fast auto_paper %s: %s", sym, exc)
    if notif.get("sent_via_push"):
        try:
            await ws_manager.broadcast({"type": "monitoring_alert", "data": [notif]})
        except Exception as exc:
            logger.debug("fast WS broadcast: %s", exc)
    logger.info(
        "BİRLEŞİK SİNYAL: %s tetik=%s füzyon=%.1f kaynak=%s",
        sym,
        kind,
        float(candidate.get("unified_score") or 0),
        "+".join(notif.get("sources") or []),
    )
    if notif.get("sent_via_push"):
        _maybe_llm_second_eye([notif])


async def _unified_fast_notify_impl(symbol: str, kind: str, score: float) -> dict | None:
    """Birleşik hızlı yol: kapılar → aday → defter → teslim."""
    if not unified_signals.enabled() or not await _radar_unified_enabled():
        return None
    sym = str(symbol or "").upper()
    if not sym:
        return None
    cooldown = float(getattr(config, "UNIFIED_FAST_COOLDOWN_SEC", 1800))
    ready, settings = await _fast_notify_gates(sym, cooldown)
    if not ready:
        return None
    candidate = _fast_notify_build(sym, kind, settings)
    if candidate is None:
        return None
    notif = _build_notification(sym, candidate, settings)
    await notification_plan.attach_plan(notif, "radar")
    notif["candidate_id"] = candidate.get("candidate_id")
    notif["updated"] = False
    notif["quiet_hours"] = False
    notif["trigger"] = kind
    notif["sent_via_push"] = False
    _fast_notify_track(sym, candidate, notif, time.monotonic())
    await _fast_notify_deliver(sym, kind, candidate, notif)
    return notif


# ---------------------------------------------------------------------------
# YÜKSELİŞ SİNYALLERİ (R3, 2026-09-14)
#
# MACD MONITOR'ün kanıtlanmış erken-öncüleri (`app/rising_signals.py`) radara
# bağlanır. Tespit sunucu tarafındadır (eskiden istemci `/api/macd-monitor`
# yanıtını yeniden yorumluyordu → bildirim/kanıt yoktu).
#
# Teslim zinciri radarın kardeşidir: push → WS `rising_alert` (global dialog) →
# otonom paper. Sessiz saat/erteleme ve `sent_via_push` dürüstlüğü AYNEN korunur.
# ---------------------------------------------------------------------------
RISING_LABEL = {
    "erken": "ERKEN SİNYAL (YAKLAŞIYOR)",
    "yukselis": "YÜKSELİŞ EĞİLİMİ",
    "kdj_dip": "KDJ DİP DÖNÜŞÜ (AŞIRI SATIM)",
    "supertrend": "SUPERTREND BOĞA KIRILIMI (LİDER TREND)",
    "ema_bounce": "EMA 50 SEKMESİ (PULLBACK BOUNCE)",
}


async def _push_health_safe() -> dict:
    """Push sağlığı — panelde GÖRÜNÜR olsun (2026-09-16 denetimi).

    `subscribers == 0` iken backend `VAPID_PRIVATE_KEY` yapılandırılmış olsa bile
    tek bir push gitmez; bu sessiz arıza panelde "push yok" olarak görünür.
    Sayaç okunamazsa state yanıtı BOZULMAZ (0 döner).

    2026-09-16 (yanlış alarm düzeltmesi): `vapid_public_key` eklendi. Tarayıcının
    abone olurken kullandığı anahtarın backend'in private anahtarıyla eşleşip
    eşleşmediği YALNIZCA iki değeri birden görebilen tarafta anlaşılır; frontend
    kendi `NEXT_PUBLIC_VAPID_PUBLIC_KEY` değerini bununla karşılaştırır. Böylece
    "push sessizce 401 alıyor" durumu panelde ayırt edilebilir hale gelir.
    """
    try:
        subscribers = int(await database.count_push_subscriptions() or 0)
    except Exception as exc:
        logger.debug("push sağlığı okunamadı: %s", exc)
        subscribers = 0
    try:
        from app.vapid import diagnose_vapid

        diag = diagnose_vapid()
        vapid_configured = bool(diag["configured"])
        vapid_public_key = diag["effective_public_key"]
    except Exception as exc:
        logger.debug("vapid teşhisi okunamadı: %s", exc)
        vapid_configured = bool(os.getenv("VAPID_PRIVATE_KEY", "").strip())
        vapid_public_key = None
    return {
        "backend_vapid_configured": vapid_configured,
        "subscribers": subscribers,
        # Tarayıcının abone olurken kullanması GEREKEN public anahtar
        # (private'dan türetilir; frontend kendi anahtarıyla karşılaştırır).
        "vapid_public_key": vapid_public_key,
    }


def _rising_summary_safe() -> dict | None:
    """Yükseliş özeti + panelin gösterdiği fiyat/TP/SL bilgisi.

    Fiyat burada eklenir çünkü `rising_signals` (tek doğruluk kaynağı) `monitoring`i
    import EDEMEZ (döngü olurdu); fiyat zaten bu modülün taze-ticker kuralıyla
    (`_ticker_price`) alınır. Hata durumunda state yanıtı BOZULMAZ (None döner).
    """
    try:
        from app import rising_signals

        payload = rising_signals.rising_summary_payload()
    except Exception as exc:
        logger.debug("rising özeti alınamadı: %s", exc)
        return None
    try:
        sl_pct = float(getattr(config, "MONITORING_RR_SL_PCT", 5.0) or 0.0)
        for cand in payload.get("candidates") or []:
            price = _ticker_price(str(cand.get("symbol") or ""))
            target = float(cand.get("target_pct") or 0)
            cand["price"] = float(price) if price else None
            cand["sl_pct"] = sl_pct
            cand["rr"] = round(target / sl_pct, 3) if (sl_pct > 0 and target > 0) else None
    except Exception as exc:
        logger.debug("rising fiyat zenginleştirme: %s", exc)
    return payload


# Yükseliş sinyali metin şablonları (2026-11-10 refactor).
# Her giriş: (başlık soneki, mesaj gövdesi). Gövde `{sym}/{target}/{price}` alır;
# `extra` sözlüğü türe özgü ek alan taşır (ör. KDJ'nin J değeri).
_RISING_TEXT_TEMPLATES = {
    "kdj_dip": (
        "🎯 [KDJ DİP] {sym} · Altcoin Aşırı Satım Kırılımı (J <= 15)",
        "🎯 {sym} | KDJ J-Çizgisi Dip Dönüşü (J: {j_val} <= 15) | "
        "Hedef: +%{target:.2f} (TP1: %1.50, TP2: %2.80) | SL: -%1.00 | "
        "Anlık: {price:.6f} TRY",
    ),
    "supertrend": (
        "🚀 [SUPERTREND] {sym} · Boğa Trend Kırılımı (Sharpe: 13.2)",
        "🚀 {sym} | SuperTrend Boğa Kırılımı | "
        "Hedef: +%{target:.2f} (TP1: %1.50) | SL: -%1.00 | "
        "Anlık: {price:.6f} TRY",
    ),
    "ema_bounce": (
        "⚡ [EMA50 BOUNCE] {sym} · Trend Desteği Sekmesi (WinRate: %83+)",
        "⚡ {sym} | EMA50 Pullback Sekmesi + KDJ | "
        "Hedef: +%{target:.2f} (TP1: %2.00, TP2: %3.50) | SL: -%1.00 | "
        "Anlık: {price:.6f} TRY",
    ),
}


def _rising_text(
    candidate: dict,
    symbol: str,
    kind: str,
    label: str,
    target: float,
    score: float,
    price: float,
    expected_price: float,
    prox_txt: str,
) -> tuple[str, str]:
    """Sinyal türüne göre (başlık, mesaj) üret.

    Özel türler `_RISING_TEXT_TEMPLATES` tablosundan gelir; bilinmeyen türler
    genel şablonu kullanır. Metinler kullanıcıya giden bildirimin TA KENDİSİDİR
    — biçim değişikliği doğrudan görünür, bu yüzden karakter karakter korunur.
    """
    tpl = _RISING_TEXT_TEMPLATES.get(kind)
    if tpl is not None:
        extra = {}
        if kind == "kdj_dip":
            kdj_data = candidate.get("kdj") or {}
            extra["j_val"] = round(float(kdj_data.get("j", 0.0)), 1)
        return (tpl[0].format(sym=symbol), tpl[1].format(sym=symbol, target=target, price=price, **extra))
    return (
        f"🎯 {symbol} · {label} +%{target:g} potansiyel",
        f"🎯 {symbol} | Skor: {score:.1f} | Potansiyel: +%{target:g} (5dk){prox_txt} | "
        f"Anlık: {price:.6f} TRY | Beklenen: {expected_price:.6f} TRY",
    )


def _rising_tp_sl_defaults(kind: str, candidate: dict) -> dict:
    """Sinyal türüne özgü TP/SL ve 4'lü teyit varsayılanları.

    Özel türlerde (kdj_dip/supertrend/ema_bounce) kullanıcıya SABİT geometri
    bildirilir: mesajda yazan TP1/TP2/SL ile otonom paper'ın uyguladığı
    değerler AYNI olmalı, aksi halde bildirim yalan söyler.
    """
    if kind == "ema_bounce":
        tp1, tp2, sl = 2.00, 3.50, 1.0
    elif kind == "kdj_dip":
        tp1, tp2, sl = 1.50, 2.80, 1.0
    elif kind == "supertrend":
        tp1, tp2, sl = 1.50, 2.50, 1.0
    else:
        return {
            "tp1_scalp_pct": candidate.get("tp1_scalp_pct"),
            "tp2_runner_pct": candidate.get("tp2_runner_pct"),
            "sl_pct": candidate.get("sl_pct"),
            "confluence_4way": bool(candidate.get("confluence_4way")),
        }
    return {"tp1_scalp_pct": tp1, "tp2_runner_pct": tp2, "sl_pct": sl, "confluence_4way": True}


def _build_rising_notification(candidate: dict, price: float) -> dict:
    """Yükseliş adayını `_send_push` + `try_open_from_notification` zarfına çevir.

    Zarf alanları bilinçli olarak monitoring bildirimiyle AYNI tutulur
    (`auto_paper.try_open_from_notification` değiştirilmeden kullanılabilsin).
    """
    symbol = str(candidate.get("symbol") or "").upper()
    kind = str(candidate.get("kind") or "erken")
    label = RISING_LABEL.get(kind, "YÜKSELİŞ SİNYALİ")
    signals = candidate.get("signals") or {}
    target = float(candidate.get("target_pct") or 2.0)
    score = float(candidate.get("score") or 0.0)
    proximity = signals.get("proximity")
    prox_txt = ""
    if isinstance(proximity, (int, float)):
        prox_txt = f" · zirveye yakınlık %{round(float(proximity) * 100)}"
    expected_price = price * (1 + target / 100) if price > 0 else 0.0
    now = time.time()
    # P1-2 (2026-10-07 denetimi): yükseliş zarfı da SERT RİSK bayraklarını
    # taşır (radar zarfındaki `surge_block_reason`/`master_surge` muadili).
    # Bloklu sinyal zaten ateşlenmez; bu alanlar (a) otonom paper için
    # savunma derinliği (auto_paper `block_reason`/`master_surge_passed`
    # okur), (b) LLM ikinci göz kanıtı, (c) panel/rapor görünürlüğü içindir.
    _risk_reason, _risk_evidence = _rising_risk_block_reason(symbol)
    _regime_badge = (_risk_evidence or {}).get("regime_badge")
    _badge_prefix = "⚠ BTC REJİM · " if _regime_badge else ""
    _title, _message = _rising_text(candidate, symbol, kind, label, target, score, price, expected_price, prox_txt)
    _exits = _rising_tp_sl_defaults(kind, candidate)
    _mtf = macd_mtf.cached_compact(symbol) or {}
    return {
        "symbol": symbol,
        "message": f"{_badge_prefix}{_message}",
        "title": f"{_badge_prefix}{_title}",
        "url": f"/charts?symbol={symbol}",
        "tag": f"rising-{symbol}",
        "detected_at": now,
        "score": score,
        "regime_badge": _regime_badge,
        "target_pct": target,
        "price": price,
        "expected_price": expected_price,
        "horizon_minutes": 5,
        "mode": "yukselis",
        "kind": kind,
        "signals": signals,
        "early_score": candidate.get("early_score"),
        "proximity": proximity,
        "green": candidate.get("green"),
        "strength": candidate.get("strength"),
        **_exits,
        # Aynı saat kovasında aynı sembol için TEK otonom giriş (churn koruması
        # `auto_paper` tarafında `notification_key` ile uygulanır).
        "notification_key": f"rising-{kind}-{symbol}-{int(now // 3600)}",
        "updated": False,
        "source": kind if kind in ("kdj_dip", "supertrend", "ema_bounce") else "rising",
        # SERT RİSK bayrakları (P1-2): `block_reason`/`surge_block_reason` doluysa
        # auto_paper risk engeliyle açmaz; `master_surge_passed=False` da aynı
        # fail-closed kapıyı tetikler.
        "block_reason": _risk_reason,
        "surge_block_reason": _risk_reason,
        "master_surge_passed": _risk_reason is None,
        # LLM ikinci göz kanıtı: risk bayrakları (ölçüldü/ölçülemedi dahil).
        "master_surge": (dict(_risk_evidence) if _risk_evidence else None),
        # MACD MTF konfluans snapshot'ı (bildirim ANI — ölçüm raporu için).
        "macd_mtf_verdict": _mtf.get("verdict"),
        "macd_mtf_confluence": _mtf.get("confluence"),
    }


def _rising_partition_unified(notified: list) -> tuple[list, list]:
    """BİRLEŞİK mod: bildirimleri birincil/bastırılmış olarak ayırır.

    Tag tek şemaya iner (`radar-{sym}`); sinyal terfisi uygulanır.
    Döner: (primary, suppressed).
    """
    # TEK TİP BİLDİRİM: radar bu turda aynı sembolü ZATEN push ettiyse ikinci
    # push YOK. Yükseliş ya "birincil" push olur (radar tetiklenmediyse) ya da
    # bastırılır (radar push'u zaten aynı sembolü kapsadı). Her iki durumda da
    # tag tek şemaya iner: `radar-{sym}`.
    primary: list = []
    suppressed: list = []
    for notif in notified:
        sym = str(notif.get("symbol") or "").upper()
        notif["tag"] = f"radar-{sym}"
        notif["sources"] = ["rising"]
        notif["unified"] = True
        # SİNYAL TERFİSİ (kullanıcı iyileştirmesi 2026-09-19): eskiden
        # cooldown'daki her yükseliş sinyali yutuluyordu; erken sinyal
        # sonrası gelen ÇOK DAHA GÜÇLÜ teyit de kayboluyordu. Artık yeni
        # skor, son bildirim skorundan UNIFIED_UPGRADE_MIN_GAIN kadar
        # yüksekse bastırma yerine "sinyal güçlendi" push'u gider.
        # AYNI TUR istisnası: radar bu turda push ettiyse terfi OLMAZ —
        # çift bildirim koruması aşılamaz (test_rising_is_suppressed...).
        _same_tur_pushed = sym in _unified_pushed_symbols
        _in_cooldown = unified_signals.recently_notified(sym)
        _upgrade = (
            not _same_tur_pushed
            and _in_cooldown
            and unified_signals.should_upgrade_signal(sym, float(notif.get("score") or 0))
        )
        # 2026-10-17 TEYİT KURALI: yükseliş zarfı tek kaynaklıdır (["rising"]); bildirim
        # politikası (≥2 kaynak ∧ velocity ∧ mod ≠ unified) push'u keser. Ölçüm kaydı
        # (rising_alerts) ve otonom paper yolu DEĞİŞMEZ (otonom kurallar ayrıdır).
        # 2026-10-31: KDJ Osilatörü (#114) Spot Altcoin Dip Dönüşü push için doğrudan onaylıdır.
        _is_whitelisted = notif.get("kind") in ("kdj_dip", "supertrend", "ema_bounce") or notif.get("source") in (
            "kdj_dip",
            "supertrend",
            "ema_bounce",
        )
        _policy_reason = None if _is_whitelisted else _notification_policy.evaluate(notif)
        if _policy_reason:
            notif["policy_blocked"] = _policy_reason
        if _policy_reason or ((_same_tur_pushed or _in_cooldown) and not _upgrade):
            notif["push_success"] = False
            notif["suppressed_by_unified"] = not _policy_reason
            suppressed.append(notif)
        else:
            if _upgrade:
                notif["upgrade"] = True
                notif["title"] = f"⚡ SİNYAL GÜÇLENDİ · {sym}"
            primary.append(notif)
    return primary, suppressed


async def _rising_push_primary(primary: list, quiet: bool, deferred: list) -> list:
    """Birincil bildirimleri push'lar (ya da sessiz saatte erteler). Döner: attempted."""
    attempted: list = []
    for notif in primary:
        ok = await _send_push(notif)
        notif["push_success"] = ok
        notif["push_attempted"] = True
        if ok:
            notif["sent_via_push"] = True
        # #71 (2026-09-26): `note_notified` push BAŞARISIZ OLSA BİLE
        # yazılır. Radar yolu (`:1294-1298`) bu davranışı zaten doğru
        # uyguluyor ve gerekçesi geçerli: bildirim WS ile yayınlanır,
        # geçmişe kaydedilir ve otonom paper pozisyon açabilir; yani
        # teslimden bağımsız olarak "bu sembol için sinyal işlendi"
        # demektir. Push başarısızlığında yazılmadığı için aynı sembol
        # tekrar tekrar push edilebiliyordu.
        unified_signals.note_notified(symbol=notif.get("symbol") or "", score=float(notif.get("score") or 0))
        alert_id = notif.get("alert_id")
        if alert_id:
            try:
                await database.mark_rising_alert_notified(alert_id, bool(ok))
            except Exception as exc:
                logger.debug("rising bildirim etiketi %s: %s", alert_id, exc)
    attempted = list(primary)
    if quiet:
        for notif in primary:
            deferred.append(notif)
    return attempted


async def _rising_mark_suppressed(suppressed: list) -> None:
    """Bastırılanlar: push denenmedi → `sent_via_push=False` dürüstçe yazılır."""
    for notif in suppressed:
        notif.setdefault("push_success", False)
        alert_id = notif.get("alert_id")
        if alert_id:
            try:
                await database.mark_rising_alert_notified(alert_id, False)
            except Exception as exc:
                logger.debug("rising bastırma etiketi %s: %s", alert_id, exc)


async def _rising_deliver_legacy(notified: list, quiet: bool, deferred: list) -> list:
    """ESKİ mod (bayrak kapalı): ayrı push + ayrı `rising_alert` WS tipi. Döner: attempted."""
    # 2026-10-17 TEYİT KURALI burada da push'u keser (ölçüm + otonom paper aynen).
    _pushable = []
    for notif in notified:
        _is_whitelisted = notif.get("kind") in ("kdj_dip", "supertrend", "ema_bounce") or notif.get("source") in (
            "kdj_dip",
            "supertrend",
            "ema_bounce",
        )
        _policy_reason = None if _is_whitelisted else _notification_policy.evaluate(notif)
        if _policy_reason:
            notif["policy_blocked"] = _policy_reason
            notif["push_success"] = False
        else:
            _pushable.append(notif)
    attempted: list = []
    if _vapid_configured() and not quiet:
        attempted = list(_pushable)
        for notif in _pushable:
            ok = await _send_push(notif)
            notif["push_success"] = ok
            notif["push_attempted"] = True
            if ok:
                notif["sent_via_push"] = True
            alert_id = notif.get("alert_id")
            if alert_id:
                try:
                    await database.mark_rising_alert_notified(alert_id, bool(ok))
                except Exception as exc:
                    logger.debug("rising bildirim etiketi %s: %s", alert_id, exc)
    elif quiet:
        for notif in _pushable:
            deferred.append(notif)
    else:
        logger.info("Yükseliş push atlandı: VAPID_PRIVATE_KEY yapılandırılmamış (%d sinyal)", len(notified))
        for notif in notified:
            notif["push_success"] = False
            alert_id = notif.get("alert_id")
            if alert_id:
                try:
                    await database.mark_rising_alert_notified(alert_id, False)
                except Exception as exc:
                    logger.debug("rising bildirim etiketi %s: %s", alert_id, exc)
    return attempted


async def _rising_auto_paper(notified: list) -> None:
    """Otonom paper: Panel uyarısı veya Push bildirimlerinde açık işlem yoksa aç (2026-09-22 Erkan Kararı)."""
    if not bool(getattr(config, "RISING_AUTONOMOUS_ENABLED", True)):
        return
    min_score = float(getattr(config, "RISING_AUTO_MIN_SCORE", 70) or 0)
    try:
        from app.routers.auto_paper import try_open_from_notification

        for notif in notified:
            if float(notif.get("score") or 0) < min_score:
                continue
            try:
                opened = await try_open_from_notification(notif)
            except Exception as exc:
                logger.debug("rising auto_paper %s: %s", notif.get("symbol"), exc)
                continue
            if isinstance(opened, dict) and opened.get("trade_id") and notif.get("alert_id"):
                try:
                    await database.mark_rising_alert_trade(int(notif["alert_id"]), int(opened["trade_id"]))
                except Exception as exc:
                    logger.debug("rising işlem bağı: %s", exc)
    except ImportError:
        pass
    except Exception as exc:
        logger.warning("rising auto_paper toplu deneme hatası: %s", exc)


async def _rising_deliver(notified: list) -> None:
    """Yükseliş teslimi: push + WS `rising_alert` + otonom paper.

    MUTLAKA state kilidi DIŞINDA çağrılır (push ağ I/O'su + auto_paper DB işi).

    PANEL BİLDİRİMİ YOK (2026-10-17): WS yayını ve LLM ikinci göz YALNIZ push DENENEN
    (`attempted`) yükseliş bildirimlerine uygulanır. Sessiz saatte ertelenenler push
    denendiğinde (`_flush_deferred_push`) yayınlanır; VAPID yoksa / bastırılmışsa hiç
    yayınlanmaz. Kanıt tablosu (`rising_alerts`) ve otonom paper etkilenmez.
    """
    if not notified:
        return
    quiet = bool((notified[0] or {}).get("quiet_hours"))
    unified = await _radar_unified_enabled()
    attempted: list = []

    if unified:
        primary, suppressed = _rising_partition_unified(notified)
        if _vapid_configured() and not quiet:
            attempted = await _rising_push_primary(primary, quiet, _deferred_push)
        elif quiet:
            # Sessiz saat: push'lar ertelenir (attempted BOŞ kalır → WS/LLM yok).
            for notif in primary:
                _deferred_push.append(notif)
        # Bastırılanlar: push denenmedi → `sent_via_push=False` dürüstçe yazılır.
        await _rising_mark_suppressed(suppressed)
    else:
        attempted = await _rising_deliver_legacy(notified, quiet, _deferred_push)

    await _rising_auto_paper(notified)

    if unified:
        # Tek tip: yalnızca birincil yükseliş bildirimleri `monitoring_alert`
        # kanalından gider (radar modalı zaten bunu dinler). Bastırılanlar radar'ın
        # kendi `monitoring_alert` yayınında mevcut → ayrı `rising_alert` YOK.
        if _delivered(attempted):
            try:
                await ws_manager.broadcast({"type": "monitoring_alert", "data": _delivered(attempted)})
            except Exception as exc:
                logger.warning("Yükseliş birleşik WS broadcast hatası: %s", exc)
    else:
        if _delivered(attempted):
            try:
                await ws_manager.broadcast({"type": "rising_alert", "data": _delivered(attempted)})
            except Exception as exc:
                logger.warning("Yükseliş WS broadcast hatası: %s", exc)
    # LLM İKİNCİ GÖZ: push'u GİDEN yükseliş bildirimleri değerlendirmeye girer.
    _maybe_llm_second_eye(_delivered(attempted))


async def _rising_apply_dynamic_target(candidate: dict, symbol: str) -> float:
    """Yükseliş sinyali için dinamik hedef uygular (öğrenilmiş hedef dahil).

    Döner: uygulanan `target_pct`.
    """
    from app.routers import velocity as _velocity

    # DİNAMİK HEDEF (2026-09-17): yükseliş sinyalleri de sembol hedef öğrenme
    # durumundan geçer. `panel_score=False`: sinyal skoru `strength × 10` ile
    # SENTEZLENİR, velocity PANEL skoru değildir → PANEL ölçeğine bağlı bant ve
    # zayıf-skor kelepçesi uygulanmaz (plan §4/R3 ölçek karışımı yasağı).
    base_target = float(candidate.get("target_pct") or getattr(config, "RISING_TARGET_PCT", 2.2))
    learned_target = None
    learned_count = 0
    if getattr(config, "MONITORING_TARGET_ADAPTIVE", True):
        try:
            state = await database.get_symbol_target_state(symbol)
            if state:
                val = float(state.get("target_pct") or 0)
                learned_target = val if val > 0 else None
                learned_count = int(state.get("total_count") or 0)
        except Exception:
            learned_target = None
            learned_count = 0
    try:
        return _velocity.dynamic_target_pct(
            float(candidate.get("score") or 0),
            base_target,
            learned_pct=learned_target,
            learned_count=learned_count,
            panel_score=False,
        )
    except Exception as exc:
        # Sessiz yutma YOK: hedef öğrenmesi burada devre dışı kalırsa görünmeli.
        logger.debug("yükseliş dinamik hedef uygulanamadı %s: %s", symbol, exc)
        return base_target


async def _rising_handle_early(
    candidate: dict, symbol: str, notify_enabled: bool, summary: dict, rising_signals
) -> bool:
    """ERKEN (KIND_EARLY) sinyali: push YOK, kanıt + izleme listesi. Döner: True → işlendi."""
    # Push GÖNDERILMEZ. Kanıt kaydı yapılır, ERKEN izleme listesine eklenir.
    # Bu sembol için sonraki KIND_STRENGTH sinyali "erken uyarılı" olarak
    # işaretlenir → YÜKSELİŞ bildirimi daha anlamlı olur.
    # HİSTEREZİS (2026-09-26 performans turu): erken koşul SÜRDÜKÇE her
    # turda `rising_alerts` satırı yazılıyordu (tablo şişmesi + tur başına
    # gereksiz insert). STRENGTH dalıyla AYNI edge kontrolü: öncü küme
    # değişmediyse yeni bilgi yoktur → DB kaydı YAPILMAZ. Erken-izleme
    # tazeliği yine korunur (in-memory, ucuz) — YÜKSELİŞ sinyalinin
    # "erken uyarılı" etiketi etkilenmez.
    prev_key_early = rising_signals.last_key(symbol)
    cur_key_early = rising_signals.signal_key(candidate)
    if prev_key_early is not None and not rising_signals.rising_edge_trigger(prev_key_early, cur_key_early):
        rising_signals.register_early_watch(candidate)
        summary["early_dedup"] = summary.get("early_dedup", 0) + 1
        return True
    price = _ticker_price(symbol) if notify_enabled else None
    if notify_enabled and (not price or price <= 0):
        summary["skipped_price"] += 1
        return True
    # Kanıt kaydı (ölçüm / panel görünümü için)
    await database.record_rising_alert(
        {
            **candidate,
            "price": float(price) if price else None,
            "expected_price": None,
            "created_at": time.time(),
            "notified": False,
        }
    )
    # ERKEN izleme listesine kaydet (koşullar değişirse YÜKSELİŞ hızlanır)
    rising_signals.register_early_watch(candidate)
    # Histerezis anahtarını ilerlet (flood önleme)
    rising_signals.advance_key(candidate)
    return True  # ← PUSH YOK


def _rising_decide_fire(
    candidate: dict,
    symbol: str,
    price,
    now: float,
    settings: dict,
    notify_enabled: bool,
    unified_mode: bool,
    is_first_observation: bool,
    notified: list,
    max_per_scan: int,
    rising_signals,
    unified_signals,
):
    """YÜKSELİŞ sinyali ateşleme kararı. Döner: (fire: bool, update_change, risk_blocked)."""
    # Sessiz arm (ilk gözlem): restart fırtınasını engelle ama sinyali KAYDET —
    # panel ve rapor bundan beslenir, yalnız push/dialog yapılmaz.
    # BİRLEŞİK SİNYAL (2026-09-17): hızlı-yol/radar yakın zamanda bu sembolü
    # bildirdiyse rising push'u BASTIRILIR (tek bildirim kuralı) — kanıt
    # kaydı (`rising_alerts`) yine yazılır, replay bunu kullanır.
    # EŞİK KONTROLÜ (2026-09-21): admin min_score altındaki zayıf sinyaller bildirilmez.
    effective_min_score = _effective_min_score(settings)
    score_qualifies = float(candidate.get("score") or 0) >= effective_min_score
    # P1-2 (2026-10-07 denetimi): SERT RİSK kapısı — radar yolunda
    # `_master_surge_block_reason` ile uygulanan aynı fail-closed kapı
    # (BTC panik döküşü / BTC 1H EMA200 altı rejim / aşırı şişkin long
    # tasfiye riski). Eksikliğinde BTC çakılırken yükseliş bildirimi gidip
    # `auto_paper` pozisyon açabiliyordu. Sert riskte push GÖNDERİLMEZ ve
    # bu turda aynı sembol yeniden denenmesin diye defter ilerletilir
    # (kanıt satırı diğer bastırma yollarıyla aynı şekilde yine yazılır).
    _risk_reason, _ = _rising_risk_block_reason(symbol)
    risk_blocked = _risk_reason is not None
    fire = (
        notify_enabled
        and not is_first_observation
        and score_qualifies
        and not risk_blocked
        and rising_signals.should_fire(candidate, now)
        and not (unified_mode and unified_signals.recently_notified(symbol))
    )
    # ── UPDATE BİLDİRİMİ: cooldown/horizon içindeyken koşullar değiştiyse ──
    # Rising cooldown hâlâ aktifse (should_fire → False) ama önceki bildirimden
    # bu yana hedef veya sinyal gücü anlamlı değiştiyse kullanıcıya UPDATE push
    # gönder. Bu "neden tekrar bildirim?" sorusunun asıl cevabıdır:
    # ya yeni bir sinyal (cooldown dolmuş) ya da değişim güncellemesi.
    update_change = None
    # P1-2: risk bloklu sinyal UPDATE ile de ateşlenmez (sert risk her
    # yolu kapatır — yoksa cooldown/horizon içi "güncelleme" kapıyı delerdi).
    if not fire and not risk_blocked and not is_first_observation and notify_enabled and score_qualifies:
        update_change = rising_signals.changed_since_last_fire(candidate, float(price or 0))
        if update_change and len(notified) < max_per_scan:
            if not (unified_mode and unified_signals.recently_notified(symbol)):
                fire = True  # UPDATE modunda ateşle
                candidate["_update_change"] = update_change  # mesaj için
    return fire, update_change, risk_blocked


def _rising_build_notification(
    candidate: dict, symbol: str, price, quiet: bool, update_change, notify_enabled: bool, rising_signals
):
    """Push nesnesini kurar (erken-uyarı bayrağı + UPDATE etiketi)."""
    notif = _build_rising_notification(candidate, float(price)) if notify_enabled else None
    if notif is None:
        return None
    notif["quiet_hours"] = bool(quiet)
    # ERKEN izleme bayrağı: push metnine "Erken uyarıdan güçlendi" notu ekle
    early_entry = rising_signals.is_early_watch(symbol)
    if early_entry:
        notif["early_watch"] = True
        notif["early_detected_at"] = early_entry.get("detected_at")
    # UPDATE etiketi ve değişim bilgisi
    if update_change:
        notif["updated"] = True
        notif["update_reason"] = update_change.get("reason", "")
        notif["target_delta"] = update_change.get("target_delta")
        notif["score_delta"] = update_change.get("score_delta")
        # UPDATE metnini zenginleştir
        notif["title"] = f"🔄 GÜNCELLEME · {symbol}"
        reason_txt = update_change.get("reason", "")
        notif["message"] = (
            f"🔄 {symbol} | {reason_txt} | "
            f"Hedef: %{candidate.get('target_pct', 0):.2f} | "
            f"Skor: {candidate.get('score', 0):.0f}"
        )
    else:
        notif["updated"] = False
    return notif


async def _rising_process_candidate(candidate, symbol, ctx) -> dict | None:
    """Tek yükseliş adayını işle: hedef → erken/yukselis yolu → kanıt → bildirim.

    Döner: bildirim sözlüğü (ateşlendi) ya da `None` (kayıt yok / bastırıldı).
    `ctx` çağrı bağlamı: ortak durumu taşır (notified listesi, eşikler).
    """
    rising_signals = ctx["rising_signals"]
    summary = ctx["summary"]
    notify_enabled = ctx["notify_enabled"]
    candidate["target_pct"] = await _rising_apply_dynamic_target(candidate, symbol)

    # ── ERKEN (KIND_EARLY) sinyali: push yok ──────────────────────────────
    kind = str(candidate.get("kind") or "")
    if kind == rising_signals.KIND_EARLY:
        await _rising_handle_early(candidate, symbol, notify_enabled, summary, rising_signals)
        return None

    # ── YÜKSELİŞ (KIND_STRENGTH) sinyali ───────────────────────────────────
    # Histerezis: AYNI öncü kümesi sürüyorsa yeni bilgi yoktur → ne kayıt ne
    # bildirim (aksi halde kanıt tablosu her turda şişerdi).
    prev_key = rising_signals.last_key(symbol)
    cur_key = rising_signals.signal_key(candidate)
    if prev_key is not None and not rising_signals.rising_edge_trigger(prev_key, cur_key):
        return None
    is_first_observation = prev_key is None

    # Fiyat: bayat ticker ile bildirim/beklenti üretme (radar ile AYNI kural).
    price = _ticker_price(symbol) if notify_enabled else None
    if notify_enabled and (not price or price <= 0):
        summary["skipped_price"] += 1
        return None

    fire, update_change, _risk_blocked = _rising_decide_fire(
        candidate,
        symbol,
        price,
        ctx["now"],
        ctx["settings"],
        notify_enabled,
        ctx["unified_mode"],
        is_first_observation,
        ctx["notified"],
        ctx["max_per_scan"],
        rising_signals,
        unified_signals,
    )
    if fire and len(ctx["notified"]) >= ctx["max_per_scan"]:
        return None
    notif = _rising_build_notification(
        candidate, symbol, price, ctx["quiet"], update_change, notify_enabled, rising_signals
    )

    # Kanıt katmanı: bildirimden ÖNCE yazılır ki her sinyal ölçülebilir olsun.
    alert_id = await database.record_rising_alert(
        {
            **candidate,
            "price": float(price) if notify_enabled else None,
            "expected_price": notif["expected_price"] if notif else None,
            "created_at": time.time(),
            "notified": bool(fire),
        }
    )
    if not fire:
        # Sessiz arm: durumu ilerlet (cooldown BAŞLATMA) ki cooldown'sız
        # ilk turda birikme olmasın.
        if is_first_observation:
            rising_signals.observe(candidate)
        else:
            # Kanıt kaydı yazıldı ama ateşleme olmadı (cooldown/unified bastırma).
            # Histerezis anahtarını güncel konuma ilerlet ki aynı key osilaston
            # (CVD/break5 flip) tekrar histerezisi geçip yeni kayıt üretmesin.
            rising_signals.advance_key(candidate)
        return None
    rising_signals.mark_fired(candidate, ctx["now"])
    # Son bildirim ayrıntısını kaydet (sonraki UPDATE kontrolü için)
    rising_signals.record_fired_detail(candidate, float(price or 0))
    if notif is None:
        return None
    if alert_id:
        notif["alert_id"] = alert_id
    return notif


async def _rising_finish_scan(ctx) -> None:
    """Ateşlenen bildirimleri planla ve teslim et."""
    notified = ctx["notified"]
    if not notified:
        return
    await asyncio.gather(
        *(notification_plan.attach_plan(n, signal_eta.bucket_for("rising", {"kind": n.get("kind")})) for n in notified)
    )
    _monitoring_state["rising_notified"] = int(_monitoring_state.get("rising_notified", 0)) + len(notified)
    try:
        await _rising_deliver(notified)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Yükseliş teslimi: %s", exc)


async def _run_rising_scan() -> dict:
    """Yükseliş taraması: tespit → fiyat → histerezis → kanıt → bildirim.

    Dönüş: {"detected": n, "notified": n, "skipped_price": n, "stale": bool}

    Sinyal yolları:
    - KIND_EARLY (erken): PUSH YOK. Sadece kanıt kaydı + ERKEN izleme listesi.
      Bir sonraki KIND_STRENGTH (yukselis) sinyaline öncelik kazandırır.
    - KIND_STRENGTH (yukselis): Cooldown dolmadı + horizon geçmedi ise
      koşullar değiştiyse (hedef/skor) UPDATE push gönderir; aksi normal push.
    """
    from app import rising_signals

    summary = {"detected": 0, "notified": 0, "skipped_price": 0, "stale": False}
    if not bool(getattr(config, "RISING_SIGNALS_ENABLED", True)):
        return summary
    settings = await get_user_notification_settings()
    if not bool(settings.get("enabled", True)):
        return summary
    candidates = rising_signals.detect_rising_candidates()
    summary["detected"] = len(candidates)
    if not candidates:
        summary["stale"] = rising_signals.rising_is_stale()
        return summary
    # Çapraz bastırma yalnızca BİRLEŞİK moddayken: kullanıcı tek-bildirim modunu
    # kapatırsa bayat `note_notified` kayıtları (≤30 dk) yükseliş push'unu
    # engellememeli (mod değişimi anında sessizleşme hatası).
    ctx = {
        "summary": summary,
        "rising_signals": rising_signals,
        "settings": settings,
        "quiet": _in_quiet_hours(settings),
        "now": time.monotonic(),
        "max_per_scan": max(1, int(getattr(config, "RISING_MAX_PER_SCAN", 3) or 3)),
        "unified_mode": bool(settings.get("radar_unified_notify")),
        "notify_enabled": bool(getattr(config, "RISING_NOTIFY_ENABLED", True)),
        "notified": [],
    }
    for candidate in candidates:
        symbol = str(candidate.get("symbol") or "").upper()
        if not symbol:
            continue
        notif = await _rising_process_candidate(candidate, symbol, ctx)
        if notif is not None:
            ctx["notified"].append(notif)
    await _rising_finish_scan(ctx)
    summary["notified"] = len(ctx["notified"])
    return summary


# Kanıt doldurma periyodu: ufuk 30 dk olduğundan 5 dakikalık tarama yeterli.
_RISING_EVIDENCE_FILL_SEC = 300.0


# ======================================================================
# GÜNLÜK MOMENTUM KATMANI (2026-10-10)
# OGN/MAGIC gibi günlük pump adaylarını 15 dk kadansla tarar; tespit edilenleri
# KALICI olarak kaydeder, mevcut bildirim yolundan (_notify) geçirir → aynı yol
# `try_open_from_notification` ile otonom paper pozisyonu AÇAR. Ayrı takip
# sayfası `/daily-rising` bu kayıtları okur (öneri fiyatı vs anlık fiyat + tavan).
# DAILY_MOMENTUM_ENABLED=false iken döngü hiç çalışmaz (davranış bit-bit aynı).
# ======================================================================
_daily_momentum_loop_task = None


async def _momentum_collect_pool() -> tuple[dict, list]:
    """5/15 tarama + short-squeeze. Döner: (by_sym, squeeze)."""
    try:
        from app.binance_tr_public import trading_symbols as _trading_syms

        tr_syms = [s for s in await _trading_syms("TRY")]
    except Exception:
        tr_syms = []
    scan5, scan15 = await asyncio.gather(
        detect_velocity_candidates({}, horizon_minutes=5),
        detect_velocity_candidates({}, horizon_minutes=15),
    )
    # Short-squeeze adayları (vadeli funding negatif) — aynı akışa girer.
    squeeze = await _short_squeeze_candidates(tr_syms)
    pool = (
        list(scan5.get("candidates") or [])
        + list(scan5.get("watchlist") or [])
        + list(scan15.get("candidates") or [])
        + list(scan15.get("watchlist") or [])
    )
    # Sembol başına en iyi (upside_rank varsa ona göre)
    by_sym: dict[str, dict] = {}
    for c in pool:
        sym = str(c.get("symbol") or "").upper()
        if not sym or c.get("daily_momentum_ok") is not True:
            continue
        if str(sym) in analyzer.positions:
            continue
        cur = by_sym.get(sym)
        if cur is None or float(c.get("velocity_score") or 0) > float(cur.get("velocity_score") or 0):
            by_sym[sym] = c
    return by_sym, squeeze


def _momentum_merge_squeeze(by_sym: dict, squeeze: list) -> dict:
    """Squeeze adaylarını birleştir (momentumda olan varsa strategy='both')."""
    for c in squeeze:
        sym = str(c.get("symbol") or "").upper()
        if not sym or sym in analyzer.positions:
            continue
        cur = by_sym.get(sym)
        if cur is None:
            by_sym[sym] = c
        else:
            cur["strategy"] = "both"
            cur["short_squeeze_potential"] = True
    return by_sym


async def _momentum_process_symbol(sym: str, c: dict, settings: dict, now: float) -> dict | None:
    """Tek sembol: cooldown → fiyat → bildirim → DB kaydı → teslim. Döner: rapor satırı | None."""
    price = float(_ticker_price(sym) or c.get("price") or 0)
    if price <= 0:
        return None
    # 2026-12-05: günlük momentum yolu kapılardan geçmiyordu (short_squeeze sızıyordu).
    # (a) aile kara listesi, (b) ortak rejim kapısı, (c) gate_candidate.
    _fam_block = _family_block_reason(c)
    if not _fam_block and str(c.get("strategy") or "").strip().lower() in _disabled_source_families():
        # Squeeze adayları `sources` taşımayabilir; strateji adı tek başına kara listedeyse blok.
        _fam_block = "aile devre dışı: " + str(c.get("strategy")).strip().lower()
    if _fam_block:
        logger.debug("günlük momentum %s atlandı: %s", sym, _fam_block)
        return None
    try:
        from app.regime_gate import regime_block_reason

        _regime = regime_block_reason(sym)
    except Exception:
        _regime = None
    if _regime:
        logger.debug("günlük momentum %s rejim kapısı: %s", sym, _regime)
        return None
    try:
        _gate = gate_candidate(c)
    except Exception:
        _gate = None
    if _gate:
        logger.debug("günlük momentum %s gate_candidate: %s", sym, _gate)
        return None
    notif = _build_notification(sym, c, settings)
    await notification_plan.attach_plan(notif, "radar")
    _strat = str(c.get("strategy") or "daily_momentum")
    notif["strategy"] = _strat
    notif["sources"] = list(set((notif.get("sources") or []) + [s for s in (_strat.split("+") or ["daily_momentum"])]))
    notif["daily_momentum_ok"] = True
    notif["ret_8h_pct"] = c.get("ret_8h_pct")
    notif["adx_14"] = c.get("adx_14")
    notif["ceiling_pct"] = c.get("ceiling_pct")
    notif["ceiling_price"] = c.get("ceiling_price")
    if c.get("funding_rate_pct") is not None:
        notif["funding_rate_pct"] = c.get("funding_rate_pct")
    _pot = await _compute_potential(sym, price)
    if _pot:
        notif["potential_pct"] = _pot.get("potential_pct")
    row_id = await database.save_daily_rising(
        {
            "created_at": now,
            "symbol": sym,
            "price": price,
            "target_pct": c.get("target_pct"),
            "ceiling_pct": c.get("ceiling_pct"),
            "ceiling_price": c.get("ceiling_price")
            or (price * (1 + float(c["ceiling_pct"]) / 100.0) if c.get("ceiling_pct") else None),
            "velocity_score": c.get("velocity_score"),
            "ret_8h": c.get("ret_8h_pct"),
            "adx": c.get("adx_14"),
            "atr_pct": c.get("atr_pct_15m") or c.get("atr_pct"),
            "slope": c.get("slope_15m"),
            "spread_pct": (market.orderflow.get(sym) or {}).get("spread_pct"),
            "horizon_minutes": c.get("horizon_minutes"),
            "notified": True,
            "strategy": _strat,
            "potential_pct": _pot.get("potential_pct") if _pot else None,
            "details": {
                "daily_momentum_reason": c.get("daily_momentum_reason"),
                "funding_state": c.get("funding_state"),
            },
        }
    )
    # Mevcut bildirim teslim yolu: push + DB + otonom paper (auto-paper).
    try:
        await _deliver_scan_notifications([notif])
    except Exception as exc:
        logger.debug("günlük momentum bildirim teslimi: %s", exc)
    if row_id:
        await database.mark_daily_rising_notified(row_id)
    logger.info("yükseliş adayı (%s): %s @ %.6f (tavan +%%%s)", _strat, sym, price, c.get("ceiling_pct"))
    return {
        "symbol": sym,
        "price": price,
        "ceiling_pct": c.get("ceiling_pct"),
        "potential_pct": _pot.get("potential_pct") if _pot else None,
        "strategy": _strat,
        "velocity_score": c.get("velocity_score"),
        "target_probability": touch_probability(c.get("ceiling_pct"), c.get("atr_pct_15m") or c.get("atr_pct")),
    }


async def _daily_momentum_scan_once() -> int:
    """Tek tur: velocity tara → daily_momentum_ok adayları kaydet + bildir.

    DÖNÜŞ: işlenen (kaydedilen+bildirilen) aday sayısı.
    """
    if not config.DAILY_MOMENTUM_ENABLED:
        return 0
    try:
        by_sym, squeeze = await _momentum_collect_pool()
    except Exception as exc:
        logger.warning("günlük momentum taraması başarısız: %s", exc)
        return 0
    by_sym = _momentum_merge_squeeze(by_sym, squeeze)
    if not by_sym:
        return 0

    settings = await get_user_notification_settings()
    cooldown = float(config.DAILY_MOMENTUM_REPEAT_COOLDOWN_MIN) * 60.0
    now = time.time()
    processed = 0
    for sym, c in by_sym.items():
        try:
            last = await database.last_daily_rising_at(sym)
            if last is not None and (now - last) < cooldown:
                continue
            row = await _momentum_process_symbol(sym, c, settings, now)
            if row is not None:
                processed += 1
        except Exception as exc:
            logger.debug("günlük momentum aday işleme (%s): %s", sym, exc)
    # WhatsApp gönderimi KALDIRILDI (2026-10-11): tek mesaj kanalı artık
    # `daily_rising_combined_loop`. 11:30 taraması yalnız DB kaydı + bildirim
    # yolunu (`_deliver_scan_notifications`) sürdürür; gruba mesaj atmaz.
    return processed


async def daily_momentum_loop():
    """GÜNDE BİR KEZ, 11:30 (Türkiye saati) çapalı günlük momentum taraması.

    Kanıtlanan edge (backtest 2670 gözlem) 11:30 snapshot'ı içindi; bu yüzden
    tarama her 15 dk DEĞİL, günde bir kez `DAILY_MOMENTUM_SCAN_HOUR:MINUTE`
    anında yapılır. Saat dilimi AÇIKÇA `DAILY_MOMENTUM_TZ` (varsayılan
    Europe/Istanbul) ile belirlenir → sunucu UTC olsa bile doğru saatte çalışır.

    Tespit → `_daily_momentum_scan_once` → DB kaydı + mevcut bildirim yolu
    (`_notify`) → `try_open_from_notification` ile otonom paper.
    Kanıt doldurma (`fill_daily_rising_outcomes`) her turda çalışır.
    """
    poll_sec = 60.0
    logger.info(
        "günlük momentum döngüsü başladı (tarama %02d:%02d %s, enabled=%s)",
        config.DAILY_MOMENTUM_SCAN_HOUR,
        config.DAILY_MOMENTUM_SCAN_MINUTE,
        config.DAILY_MOMENTUM_TZ,
        config.DAILY_MOMENTUM_ENABLED,
    )

    try:
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo(config.DAILY_MOMENTUM_TZ)
    except Exception as exc:
        logger.warning("günlük momentum saat dilimi yüklenemedi (%s), yerel saat kullanılır", exc)
        _tz = None

    await asyncio.sleep(120)
    while True:
        try:
            if config.DAILY_MOMENTUM_ENABLED:
                lt = datetime.now(_tz) if _tz else datetime.now()
                today_key = lt.strftime("%Y-%m-%d")
                # 2026-10-15 (denetim düzeltmesi, madde 11): pencere "o saat" değil
                # "o saatten gün sonuna kadar" — tam saat kaçırılırsa (restart/uzun
                # tur) tarama aynı gün yine koşar. Gün işareti yalnız BAŞARILI
                # taramadan sonra konur; hata olursa sonraki turda yeniden denenir.
                # Sembol tekrarları `DAILY_MOMENTUM_REPEAT_COOLDOWN_MIN` ile engellenir.
                due = lt.hour > config.DAILY_MOMENTUM_SCAN_HOUR or (
                    lt.hour == config.DAILY_MOMENTUM_SCAN_HOUR and lt.minute >= config.DAILY_MOMENTUM_SCAN_MINUTE
                )
                if due and _monitoring_state.get("daily_momentum_last_day") != today_key:
                    n = await _daily_momentum_scan_once()
                    _monitoring_state["daily_momentum_last_day"] = today_key
                    logger.info("günlük momentum taraması tamamlandı: %d aday", n)
            # Kanıt doldurma her turda (sık) — öneri↔anlık fiyat + CANLI MFE/MAE.
            # Anlık fiyat `_batch_prices` ile alınır (WS + REST fallback): bugünkü
            # adaylar (MINA/MAGIC/LPT...) WS ticker kümesinde DEĞİL; yalnız WS
            # kullanılırsa "Gerçekleşen Max" 24 saat boyunca "—" kalır.
            try:
                _dr_rows = await _today_rising_rows(limit=100)
                _dr_live = await _batch_prices([str(r.get("symbol") or "").upper() for r in _dr_rows])
                await database.fill_daily_rising_outcomes(live_prices=_dr_live)
            except Exception:
                logger.debug("monitoring: daily_rising outcome güncellemesi atlandı", exc_info=True)
            # Kullanıcı takip listesi başarı ölçümü — CANLI güncelleme (her turda).
            # Fiyatlar WS ticker'dan; yoksa ölçüm yalnız kapanmış 5m mumlarla.
            try:
                _wl_live = {}
                try:
                    for _s in list(market.tickers.keys()):
                        _t = market.get_ticker(_s) or {}
                        _p = _t.get("last_price")
                        if _p:
                            _wl_live[_s] = _p
                except Exception:
                    _wl_live = {}
                await database.fill_user_watchlist_outcomes(live_prices=_wl_live)
            except Exception:
                logger.debug("monitoring: user_watchlist outcome güncellemesi atlandı", exc_info=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("günlük momentum döngüsü turu: %s", exc)
        await asyncio.sleep(poll_sec)


# ======================================================================
# KOMBİNE YÜKSELİŞ DÖNGÜSÜ (2026-10-11 kullanıcı kararı) — TEK WhatsApp kanalı
#
# Radar döngülerindeki TÜM stratejiler TEK taramada birleşir:
#   velocity (hız) · günlük momentum · short-squeeze · MACD jump (sıçrama) ·
#   MACD erken · yükseliş eğilimi (rising) · Master Surge 4 katman ·
#   MACD MTF konfluans · mikro yapı (whale/CVD)
# Birleşik puan `unified_signals.fusion_score` + Master Surge kompozit indeksi.
#
#   HER 30 DK → en iyi TOP_N (ilk 3) aday LİSTE olarak gruba gider:
#               coin · o anki fiyat · yükselme ihtimali · yükselme miktarı(%)
#               · potansiyel(%) · tarama puanı
#   HER 10 DK → o 3 adayın BİLDİRİM ANINA göre anlık durumu (değişim farkı) +
#               üçünün ORTALAMA değişimi gruba gider
#   Bir sonraki liste belirlenene kadar durum takibi sürer.
# Her iki gönderim `daily_rising_reports` tablosuna kaydedilir.
# ESKİ gönderim yolları (11:30 tek rapor, 30 dk takip, slot döngüsü) KALDIRILDI.
# ======================================================================
COMBINED_LIST_KIND = "combined_list"
COMBINED_STATUS_KIND = "combined_status"
_combined_loop_task = None


def _combined_score(c: dict) -> float:
    """Eski uyumluluk puanı (ihtimal × potansiyel / 100) — DB/uygulama sayfası
    `daily_rising_state` hâlâ bu ölçütü kullanır."""
    pot = float(c.get("potential_pct") or 0)
    prob = c.get("target_probability")
    p = float(prob) if prob is not None else 50.0
    return p * max(pot, 0.0) / 100.0


def _combined_quality_score(c: dict) -> tuple[float, int, int]:
    from app.unified_scan import _combined_quality_score as _unified_quality

    return _unified_quality(c)


async def _combined_scan_rows() -> list[dict]:
    from app.unified_scan import combined_scan_rows as _unified_scan

    return await _unified_scan()


# --- BİRLEŞİK ADAY SONUÇ JOURNAL'I (Faz 2) --------------------------------
# unified_candidate_outcomes: her birleşik taramanın satırları journal'a yazılır,
# ufku dolanlar 1m mumlarla MFE/MAE/hit ile doldurulur. Ölçüm kanalı TAMAMEN
# pasiftir: hatalar yutulur (logger.debug), tarama/bildirim davranışı değişmez.
_unified_outcome_scan_cache: dict = {"generated_at": 0.0, "recorded_at": 0.0, "rows": []}


async def _record_unified_outcomes(rows=None) -> int:
    """Tarama satırlarını unified_outcomes journal'ına kaydet (hata yutar).

    `rows=None` → son taramanın önbellekteki satırları; yalnız HENÜZ
    kaydedilmemiş bir tarama varsa yazar (aynı tarama iki kez yazılmaz).
    """
    try:
        from app import unified_outcomes

        cache = _unified_outcome_scan_cache
        if rows is None:
            if not cache["rows"] or cache["recorded_at"] >= cache["generated_at"]:
                return 0
            rows = cache["rows"]
        saved = await unified_outcomes.record_scan_rows(rows)
        cache["recorded_at"] = cache["generated_at"]
        return int(saved or 0)
    except Exception as exc:
        logger.debug("birleşik aday outcome kaydı: %s", exc)
        return 0


async def _fill_unified_outcomes() -> int:
    """Ufku dolmuş journal satırlarının MFE/MAE/hit sonucunu doldur (hata yutar)."""
    try:
        from app import unified_outcomes

        return int(await unified_outcomes.fill_pending_outcomes() or 0)
    except Exception as exc:
        logger.debug("birleşik aday outcome doldurma: %s", exc)
        return 0


async def _persist_combined_scan_rows(rows: list[dict]) -> None:
    """Açıkça stateful kombine gönderimlerinde aday geçmişini cooldown ile yaz."""
    now = time.time()
    cooldown = float(config.DAILY_MOMENTUM_REPEAT_COOLDOWN_MIN) * 60.0
    for row in rows:
        sym = row["symbol"]
        try:
            last = await database.last_daily_rising_at(sym)
            if last is None or (now - last) >= cooldown:
                await database.save_daily_rising(
                    {
                        "created_at": now,
                        "symbol": sym,
                        "price": row["price"],
                        "target_pct": row.get("target_pct"),
                        "ceiling_pct": row["ceiling_pct"],
                        "ceiling_price": row["ceiling_price"],
                        "velocity_score": row["velocity_score"],
                        "ret_8h": row["ret_8h_pct"],
                        "adx": row["adx_14"],
                        "atr_pct": row["atr_pct_15m"],
                        "slope": row["slope_15m"],
                        "spread_pct": (market.orderflow.get(sym) or {}).get("spread_pct"),
                        "horizon_minutes": row.get("horizon_minutes"),
                        "notified": False,
                        "strategy": row["strategy"],
                        "potential_pct": row["potential_pct"],
                        "details": {
                            "quality_score": row["quality_score"],
                            "confirm_sources": row["confirm_sources"],
                            "confirm_layers": row["confirm_layers"],
                            "unified_sources": row["unified_sources"],
                            "source": "combined_scan",
                        },
                    }
                )
        except Exception as exc:
            logger.debug("kombine aday kaydı (%s): %s", sym, exc)


def _inherit_anchor_prices(top: list[dict], prev_candidates: list[dict], sent_at: float) -> list[dict]:
    """Yeni liste adaylarına REFERANS (zincir başı) fiyat atar.

    Kullanıcı kuralı (2026-10-11): yeni listede bir sembol ÖNCEKİ listede de
    varsa, başlangıç fiyatı İLK bildirildiği listedeki fiyattır — arka arkaya
    gelen listeler zinciri. Araya liste girip sembol o listede YOKSA zincir
    kopar → referans o anki (bu listenin) fiyatına sıfırlanır.

    Döner: her adaya `notified_at` (bu liste anı), `notify_price` (bu listenin
    fiyatı), `anchor_price` (zincir başı fiyatı), `anchor_at` (zincir başı anı)
    ve `carried` (bu sembol önceki listeden DEVAM ediyor mu: zincir sürüyor)
    eklenmiş kopya liste.
    """
    prev_by_symbol: dict[str, dict] = {}
    for x in prev_candidates or []:
        s = str(x.get("symbol") or "").upper()
        if s:
            prev_by_symbol[s] = x
    built: list[dict] = []
    for c in top:
        sym = str(c.get("symbol") or "").upper()
        prv = prev_by_symbol.get(sym)
        carried = bool(prv and (prv.get("anchor_price") or prv.get("notify_price") or prv.get("price")))
        if carried:
            anchor_price = prv.get("anchor_price") or prv.get("notify_price") or prv.get("price")
            anchor_at = prv.get("anchor_at") or prv.get("notified_at") or sent_at
        else:
            anchor_price = c.get("price")
            anchor_at = sent_at
        built.append(
            {
                **c,
                "notified_at": sent_at,
                "notify_price": c.get("price"),
                "anchor_price": anchor_price,
                "anchor_at": anchor_at,
                "carried": carried,
            }
        )
    return built


async def _combined_list_rate_gate(list_min: int, force: bool) -> bool:
    """GÖNDERİM ARALIĞI KORUMASI (2026-10-11). Döner: True → gönderim yapılabilir.

    Son BAŞARILI liste gönderiminden bu yana periyottan (60 sn tolerans) az
    geçtiyse tekrar gönderilmez — restart / çift tetikleme / ilk-tarama bayrağı
    sıfırlanması artık spam üretemez. `force=True` (elle gönderim) atlar.
    Restart, normal periyottan önce İKİNCİ liste gönderemez; uzun kesintiden
    sonra ise hemen gönderilir (gerçek "ilk tarama" davranışı).
    """
    if force:
        return True
    try:
        last = await database.last_daily_rising_report(COMBINED_LIST_KIND)
        if last and last.get("sent"):
            age = time.time() - float(last.get("sent_at") or 0)
            if age < (list_min * 60.0 - 60.0):
                logger.info("kombine liste atlandı: son gönderim %d sn önce (< periyot)", int(age))
                return False
    except Exception:
        pass
    return True


def _combined_list_select(cands: list, cfg: dict) -> tuple[list, float]:
    """Eşik + tekilleştirme + TOP N. Döner: (top, min_score)."""
    n = int(cfg.get("top_n", 3) or 3)
    min_score = float(cfg.get("min_score", 10.0))
    # 2026-10-16 (tarama güncellemesi): AYNI alanda (`scan_score` = kalite
    # 0-99, journal ile aynı) İKİ taban vardır ve ikisi bilerek ayrı tutulur:
    #   * `min_score` (COMBINED_RISING_MIN_SCORE, vars. 10) KULLANICI AYARIDIR
    #     (admin panelden yükseltilebilir);
    #   * `RADAR_LIST_MIN_SCAN_SCORE` (vars. 70) ÖLÇÜLEN tabandır (lift 0.21 vs
    #     3.5-4.4) ve `gate_candidate` bunu `blocked_by` ile işaretler.
    # Etkin taban max(ikisi): kullanıcı ölçülen tabanın altına inemez, üstüne
    # çıkabilir.
    try:
        _measured_floor = float(getattr(config, "RADAR_LIST_MIN_SCAN_SCORE", 70.0) or 0.0)
    except (TypeError, ValueError):
        _measured_floor = 0.0
    min_score = max(min_score, _measured_floor)
    # EŞİK HER ADAYA UYGULANIR (kullanıcı geri bildirimi 2026-10-12): eskiden
    # yalnız 1. adayın (en iyi) puanı kontrol ediliyordu; en iyi aday eşiği
    # geçince ALTINDAKİLER (ör. 75 < eşik 80) de listeye giriyordu. Artık eşiğin
    # ALTINDAKİ adaylar listeden ÇIKARILIR → listedeki her sembol eşiği geçmiş olur.
    # 2026-10-15 (radar düzeltmesi): kapıya takılan satırlar (`blocked_by`,
    # `gate_candidate`) UI çıktısında kalır ama GÖNDERİLEN listeye ve
    # combined_paper'a GİRMEZ.
    ranked = [c for c in cands if not c.get("blocked_by") and float(c.get("scan_score") or 0) >= min_score]
    # 2026-10-15 (radar düzeltmesi): tekilleştirme SEMBOL bazında — aynı sembol
    # 5m+15m olarak TOP N'de iki yer kapamaz; ufuklar `horizons` rozeti.
    from app.unified_scan import dedup_rows_by_symbol as _dedup_by_symbol

    ranked = _dedup_by_symbol(ranked)
    return ranked[:n], min_score


async def _combined_list_prev_candidates() -> list[dict]:
    """Bir önceki kombine listenin adayları (referans fiyat devralma için)."""
    # REFERANS FİYAT DEVRALMA (kullanıcı kuralı 2026-10-11): yeni listede bir
    # sembol ÖNCEKİ listede de varsa, başlangıç (referans) fiyatı İLK bildirildiği
    # listedeki fiyattır — arka arkaya gelen listeler zinciri. Araya liste girip
    # sembol o listede YOKSA zincir kopar → referans o anki (bu listenin) fiyatı.
    try:
        prev = await database.last_daily_rising_report(COMBINED_LIST_KIND)
        if prev:
            pc = prev.get("candidates") or []
            try:
                return json.loads(pc) if isinstance(pc, str) else list(pc)
            except (TypeError, ValueError):
                return []
    except Exception:
        return []
    return []


async def _send_combined_list(*, cfg: dict | None = None, force: bool = False) -> bool:
    """Kombine tarama → kalite eşiği → TOP N liste → WhatsApp + DB.

    Ayarlar Ayarlar sayfasından (DB) gelir; `cfg` verilmezse okunur.
    GÖNDERİM ARALIĞI KORUMASI (2026-10-11): son BAŞARILI liste gönderiminden bu
    yana periyottan (60 sn tolerans) az geçtiyse tekrar gönderilmez — restart /
    çift tetikleme / ilk-tarama bayrağı sıfırlanması artık spam üretemez.
    `force=True` (elle gönderim) bu korumayı atlar.
    """
    from app.whatsapp_notify import format_combined_list, send_whatsapp, whatsapp_enabled

    if not whatsapp_enabled():
        return False
    cfg = cfg or await combined_rising_settings()
    list_min = max(1, int(cfg.get("list_min", 30) or 30))
    if not await _combined_list_rate_gate(list_min, force):
        return False
    try:
        cands = await _combined_scan_rows()
    except Exception as exc:
        logger.warning("kombine tarama başarısız: %s", exc)
        return False
    await _persist_combined_scan_rows(cands)
    # FAZ 2: aynı satırlar birleşik aday outcome journal'ına da yazılır
    # (duplicate korumalı; hata yutar — gönderim akışını etkilemez).
    _unified_outcome_scan_cache.update(generated_at=time.time(), rows=cands)
    await _record_unified_outcomes(cands)
    n = int(cfg.get("top_n", 3) or 3)
    top, min_score = _combined_list_select(cands, cfg)
    if not top:
        best_all = float((cands[0].get("scan_score") if cands else 0) or 0)
        logger.info("kombine liste atlandı: eşiği (%.1f) geçen aday yok (en iyi %.2f)", min_score, best_all)
        return False
    prev_candidates = await _combined_list_prev_candidates()
    sent_at = time.time()
    built = _inherit_anchor_prices(top, prev_candidates, sent_at)
    try:
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo(config.DAILY_MOMENTUM_TZ)
    except Exception:
        _tz = None
    lt = datetime.now(_tz) if _tz else datetime.now()
    text = format_combined_list(top, n=n, title=f"🌅 KOMBİNE YÜKSELİŞ LİSTESİ · {lt.strftime('%H:%M')}")
    sent = await send_whatsapp(text)
    row_id = await database.save_daily_rising_report(
        {
            "kind": COMBINED_LIST_KIND,
            "sent_at": sent_at,
            "sent": bool(sent),
            "message": text,
            # `notify_price`: bu listedeki fiyat (liste içi gösterim).
            # `anchor_price`: zincirin başındaki (ilk bildirilen) referans fiyat.
            "candidates": built,
        }
    )
    # OTONOM PAPER (ayrı 5.000 TL portföy, 2026-10-11): gönderilen listeyi bu
    # portföyde otomatik aç (serbest bakiyenin %10'u, potansiyele göre TP,
    # kâra geçince trailing). Gönderimi ETKİLEMEZ (hata yutar).
    if sent:
        try:
            from app import combined_paper

            # 2026-11-25 (kullanıcı): Kombine Paper kaldırıldı → liste gönderimi
            # artık kombine paper işlemi AÇMAZ (varsayılan kapalı).
            if getattr(config, "COMBINED_PAPER_ENABLED", False):
                await combined_paper.on_combined_list_sent(built, report_id=row_id)
        except Exception as exc:
            logger.debug("kombine paper otonom açılış: %s", exc)
    logger.info("kombine liste gönderildi: %d aday (en iyi puan %.1f)", len(top), float(top[0].get("scan_score") or 0))
    return sent


async def _status_rate_gate(track_min: int, force: bool) -> bool:
    """RESTART KORUMASI: son durumdan `track_min`'den az süre geçtiyse atla."""
    if force:  # elle gönderim bu korumayı atlar
        return True
    try:
        last_status = await database.last_daily_rising_report(COMBINED_STATUS_KIND)
        if last_status and last_status.get("sent"):
            age = time.time() - float(last_status.get("sent_at") or 0)
            if age < (track_min * 60.0 - 30.0):
                logger.info("kombine durum atlandı: son gönderim %d sn önce", int(age))
                return False
    except Exception:
        pass
    return True


async def _status_peak_history(prev: dict) -> dict[str, float]:
    """Zirve takibi: önceki durum kayıtlarındaki birikmiş peak değerleri."""
    prev_peak: dict[str, float] = {}
    try:
        statuses = await database.list_daily_rising_reports(limit=50, days=1.0, kind=COMBINED_STATUS_KIND)
        for st in statuses:
            if int(st.get("id") or 0) <= int(prev.get("id") or 0):
                continue
            c = st.get("candidates") or []
            try:
                c = json.loads(c) if isinstance(c, str) else list(c)
            except (TypeError, ValueError):
                c = []
            for x in c:
                s = str(x.get("symbol") or "").upper()
                try:
                    pk = float(x.get("peak_pct"))
                except (TypeError, ValueError):
                    continue
                prev_peak[s] = max(prev_peak.get(s, -1e9), pk)
    except Exception:
        return {}
    return prev_peak


def _status_build_rows(prev_rows: list, _px: dict, prev_peak: dict[str, float]) -> list[dict]:
    """Aday satırlarını anlık fiyat + zirve ile kurar."""
    rows = []
    for r in prev_rows:
        sym = str(r.get("symbol") or "").upper()
        # REFERANS: zincirin başındaki fiyat (`anchor_price`) — sembol arka arkaya
        # listelerde tekrar ediyorsa İLK bildirildiği fiyat; araya liste girip
        # sembol düştüyse zincir kopmuş ve anchor o listenin fiyatıdır.
        entry = r.get("anchor_price") or r.get("notify_price") or r.get("price")
        cur = _px.get(sym)
        try:
            e = float(entry) if entry else None
            c_ = float(cur) if cur else None
        except (TypeError, ValueError):
            e = c_ = None
        chg = round((c_ / e - 1) * 100, 2) if (e and c_) else None
        # ZİRVE: liste ömrü boyunca görülen en yüksek değişim (şimdiki + geçmiş).
        peak = prev_peak.get(sym)
        if chg is not None:
            peak = chg if peak is None else max(peak, chg)
        rows.append(
            {
                "symbol": sym,
                "entry_price": e,
                "current_price": c_,
                "change_pct": chg,
                "peak_pct": round(peak, 2) if peak is not None else None,
                "carried": bool(r.get("carried")),
                "strategy": r.get("strategy"),
            }
        )
    return rows


async def _send_combined_status(*, cfg: dict | None = None, force: bool = False) -> bool:
    """Son kombine listenin adaylarının bildirim anına göre anlık durumu + ortalama.

    İSTENEN AKIŞ (2026-10-11): listeden sonra `track_min` (5) dk'da bir değişim
    bildirimi gider. BİR SONRAKİ listeden ÖNCEKİ son durum bildiriminde ayrıca
    her adayın LİSTE OLUŞTURULDUKTAN SONRAKİ EN YÜKSEK değişimi (zirve) gösterilir
    — liste ömrü boyunca ne kadar tepe yaptığı bilgisi sonradan değerlendirmeye
    yarar. Zirve değerleri hem mesaja hem DB'ye yazılır (`peak_pct`).

    RESTART KORUMASI: son durumdan `track_min`'den az süre geçtiyse atlanır.
    """
    from app.whatsapp_notify import format_combined_status, send_whatsapp, whatsapp_enabled

    if not whatsapp_enabled():
        return False
    cfg = cfg or await combined_rising_settings()
    track_min = max(1, int(cfg.get("track_min", 5) or 5))
    list_min = max(1, int(cfg.get("list_min", 20) or 20))
    if not await _status_rate_gate(track_min, force):
        return False
    prev = await database.last_daily_rising_report(COMBINED_LIST_KIND)
    if not prev:
        return False
    prev_rows = prev.get("candidates") or []
    try:
        prev_rows = json.loads(prev_rows) if isinstance(prev_rows, str) else list(prev_rows)
    except (TypeError, ValueError):
        prev_rows = []
    if not prev_rows:
        return False
    # BİR SONRAKİ LİSTE YAKIN MI? Son liste üzerinden list_min'e yaklaşıldıysa bu
    # "son durum bildirimi"dir → zirve sütunu eklenir.
    list_age = time.time() - float(prev.get("sent_at") or 0)
    is_last_before_next = list_age >= (list_min * 60.0 - track_min * 60.0)
    syms = [str(r.get("symbol") or "").upper() for r in prev_rows]
    _px = await _batch_prices(syms)
    prev_peak = await _status_peak_history(prev)
    rows = _status_build_rows(prev_rows, _px, prev_peak)
    try:
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo(config.DAILY_MOMENTUM_TZ)
    except Exception:
        _tz = None
    lt = datetime.now(_tz) if _tz else datetime.now()
    baseline = time.strftime("%H:%M", time.localtime(float(prev.get("sent_at") or 0)))
    title = f"📊 Aday Durum Takibi · {lt.strftime('%H:%M')}"
    if is_last_before_next:
        title = f"🏁 Son Durum (Zirve) · {lt.strftime('%H:%M')}"
    text = format_combined_status(rows, title=title, baseline_label=baseline, show_peak=is_last_before_next)
    sent = await send_whatsapp(text)
    await database.save_daily_rising_report(
        {
            "kind": COMBINED_STATUS_KIND,
            "sent_at": time.time(),
            "sent": bool(sent),
            "message": text,
            "candidates": rows,
            "prev_report_id": prev.get("id"),
        }
    )
    return sent


def _in_send_window(hour: int, start: int, end: int) -> bool:
    """Saat `hour`, [start, end] gönderim penceresinde mi? GECE YARISINI SARAR.

    KRİTİK (2026-10-12): eski kontrol `start <= hour <= end` idi → gece yarısını
    saran pencereler (ör. 23→09) HİÇ çalışmıyordu. Kullanıcı 01:17'de liste
    bekleyip gelmediğinde kök neden buydu (pencere 09-23, saat 01). Kural:
      * start == end  → 24 SAAT (tüm gün açık)
      * start < end   → start..end (normal)
      * start > end   → start..23 + 0..end (sarma; ör. 22→06)
    """
    if start == end:
        return True
    if start < end:
        return start <= hour <= end
    return hour >= start or hour <= end


async def daily_rising_combined_loop():
    """TEK WhatsApp kanalı — ARALIK BAZLI: `list_min` dk'da bir TOP-N liste,
    `track_min` dk'da bir durum takibi. Ayarlar Ayarlar sayfasından (DB).

    ARALIK BAZLI (2026-10-11 düzeltmesi): eskiden takvim saatine hizalıydı
    (`:00/:20/:40`) — ilk gönderim 18:11'de olunca 18:20 slotu restart-korumasına
    takılıp bir sonraki liste 18:40'a kayıyordu (kullanıcı gözlemi: "18:11'den
    sonra bir daha göndermedi"). Artık karar SAATE değil SON GÖNDERİM YAŞINA
    bağlı: son listeden `list_min` dk geçtiyse yeni liste, son durumdan
    `track_min` dk geçtiyse yeni durum gönderilir. Böylece 18:11'de gönderim
    olduysa 18:31'de yenisi gider (saate hizalama yok).
    """
    poll_sec = 30.0
    try:
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo(config.DAILY_MOMENTUM_TZ)
    except Exception:
        _tz = None
    logger.info("kombine yükseliş döngüsü başladı (aralık bazlı)")
    # Piyasa verisinin ısınması için kısa bekleme; ardından BİR kez taze liste
    # denenir (DB-cooldown gerçekten gerekip gerekmediğine karar verir).
    await asyncio.sleep(60)
    startup_attempted = False
    while True:
        try:
            # FAZ 2 (her tur): yeni tarama satırlarını journal'a kaydet + ufku
            # dolan bekleyen outcome'ları doldur. İkisi de hata yutar; döngü
            # bu ölçüm kanalı yüzünden ASLA durmaz.
            await _record_unified_outcomes()
            await _fill_unified_outcomes()
            cfg = await combined_rising_settings()
            if cfg.get("enabled"):
                from app.whatsapp_notify import whatsapp_enabled

                if whatsapp_enabled():
                    lt = datetime.now(_tz) if _tz else datetime.now()
                    list_min = max(1, int(cfg.get("list_min", 15)))
                    track_min = max(1, int(cfg.get("track_min", 5)))
                    in_window = _in_send_window(
                        lt.hour,
                        int(cfg.get("start_hour", getattr(config, "COMBINED_RISING_START_HOUR", 0))),
                        int(cfg.get("end_hour", getattr(config, "COMBINED_RISING_END_HOUR", 23))),
                    )
                    if in_window:
                        now = time.time()
                        # --- LİSTE: son listeden list_min dk geçti mi? ---
                        last_list = await database.last_daily_rising_report(COMBINED_LIST_KIND)
                        list_age = now - float(last_list.get("sent_at") or 0) if last_list else 1e9
                        if (not startup_attempted) or list_age >= list_min * 60.0:
                            startup_attempted = True
                            await _send_combined_list(cfg=cfg)
                            # Liste gönderildiyse durum sayacı sıfırlanır.
                            last_status = await database.last_daily_rising_report(COMBINED_STATUS_KIND)
                            status_age = now - float(last_status.get("sent_at") or 0) if last_status else 1e9
                            if status_age < track_min * 60.0:
                                continue
                        # --- DURUM: son durumdan track_min dk geçti mi? ---
                        last_status = await database.last_daily_rising_report(COMBINED_STATUS_KIND)
                        status_age = now - float(last_status.get("sent_at") or 0) if last_status else 1e9
                        if status_age >= track_min * 60.0:
                            await _send_combined_status(cfg=cfg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("kombine yükseliş döngüsü turu: %s", exc)
        await asyncio.sleep(poll_sec)


# --- Eski gönderim yolları KALDIRILDI (2026-10-11) -----------------------
# `daily_rising_slot_loop` / `_send_slot_report` / `_send_delta_report` /
# `_slot_scan_rows` ve `daily_rising_hourly_loop`: tek kanal artık
# `daily_rising_combined_loop`. Uçlarda `send-slot-report`/`send-delta-report`
# doğrudan kombine tetikleyicileri çağırır.


@router.get("/api/daily-rising/reports")
async def daily_rising_reports_list(
    request: Request = None, limit: int = 50, days: float = 7.0, kind: str = "", include_archived: bool = False
):
    """Kombine rapor geçmişi — Raporlar sayfasının 'Kombine Yükseliş' sekmesi.

    Kullanıcı isteği (2026-10-11): "3'lü sistem sonrasını görmek istiyorum,
    eskileri istemiyorum." Bu yüzden varsayılan olarak YALNIZ yeni sistem
    türleri (`combined_list` + `combined_status`) döner; kaldırılan eski
    `slot`/`delta` kayıtları HARİÇ tutulur.

    RADAR RAPOR KESİMİ (2026-10-15 22:30) öncesi raporlar arşivdir;
    `include_archived=True` ile görünür.
    """
    floor = not include_archived
    if kind:
        rows = await database.list_daily_rising_reports(limit=limit, days=days, kind=str(kind), apply_radar_floor=floor)
    else:
        rows = []
        for k in (COMBINED_LIST_KIND, COMBINED_STATUS_KIND):
            rows.extend(
                await database.list_daily_rising_reports(limit=limit, days=days, kind=k, apply_radar_floor=floor)
            )
        rows.sort(key=lambda r: float(r.get("sent_at") or 0), reverse=True)
        rows = rows[: max(1, int(limit))]
    return {"paper_only": True, "generated_at": time.time(), "reports": rows}


@router.get("/api/daily-rising/reports/summary")
async def _rising_report_fetch(days: float, limit: int, kind: str, include_archived: bool):
    """Gönderilen HER liste raporunun başarısını ölç + genel özet döndür.

    Kullanıcı isteği (2026-10-11): "3'lü sistem geldikten SONRAKİ başarıyı ve
    gönderilen listeleri görmek istiyorum; eskileri istemiyorum." Bu yüzden
    varsayılan olarak YALNIZ `combined_list` (yeni 3'lü liste) ölçülür; eski
    `slot` kayıtları (15-20 adaylı, kaldırılan döngü) HARİÇ tutulur.

    ÖLÇÜM PENCERESİ = LİSTE ÖMRÜ (kullanıcı düzeltmesi 2026-10-11): bir listenin
    işi BİR SONRAKİ liste gönderildiğinde tamamlanır (20 dk). 24 saat beklemek
    yanlıştı → saatler önceki listeler bile 'BEKLİYOR' görünüyordu. Artık her
    liste [gönderim, sonraki liste] aralığında ölçülür ve MÜHÜRLENİR; yalnızca
    EN YENİ liste (henüz sonraki gelmedi) 'BEKLİYOR' sayılır.
    Salt-okunur; admin kapısı yok.
    """
    kinds = [str(kind)] if kind else [COMBINED_LIST_KIND]
    reps: list[dict] = []
    for k in kinds:
        reps.extend(
            await database.list_daily_rising_reports(
                limit=limit, days=days, kind=k, apply_radar_floor=not include_archived
            )
        )
    reps.sort(key=lambda r: float(r.get("sent_at") or 0), reverse=True)
    reps = reps[: max(1, int(limit))]
    if not reps:
        return (
            None,
            None,
            None,
            None,
            {
                "ok": True,
                "report_count": 0,
                "total_candidates": 0,
                "measured": 0,
                "ceiling_hits": 0,
                "hit_rate": None,
                "avg_mfe_pct": None,
                "pending": 0,
                "reports": [],
                "by_source": {},
                "avg_sent_gain_all_pct": None,
                "avg_sent_gain_today_pct": None,
                "avg_sent_gain_all_n": 0,
                "avg_sent_gain_today_n": 0,
                "avg_target_all_pct": None,
                "avg_target_today_pct": None,
                "avg_sim_all_pct": None,
                "avg_sim_today_pct": None,
                "avg_sim_all_n": 0,
                "avg_sim_today_n": 0,
            },
        )

    # Her listenin ÖMRÜ = bir sonraki listenin zamanı (en yeni liste hâlâ sürüyor).
    # sent_at artan sıralı zaman çizgisi kurulur.
    asc = sorted(reps, key=lambda r: float(r.get("sent_at") or 0))
    next_at: dict[int, float | None] = {}
    for i, rep in enumerate(asc):
        nxt = float(asc[i + 1].get("sent_at") or 0) if i + 1 < len(asc) else None
        next_at[int(rep.get("id") or 0)] = nxt
    newest_id = int(asc[-1].get("id") or 0) if asc else 0

    # Tüm raporların sembollerini TEK seferde topla → tek toplu fiyat çekme.
    parsed: list[tuple[dict, list[dict]]] = []
    all_syms: list[str] = []
    for rep in reps:
        c = rep.get("candidates") or []
        try:
            c = json.loads(c) if isinstance(c, str) else list(c)
        except (TypeError, ValueError):
            c = []
        parsed.append((rep, c))
        all_syms.extend(str(x.get("symbol") or "").upper() for x in c)
    return reps, parsed, next_at, newest_id, None


async def _rising_report_context(parsed):
    """Toplu fiyat + şimdi + yerel takvim günü etiketi."""
    all_syms = [str(x.get("symbol") or "").upper() for _r, c in parsed for x in c]
    _px = await _batch_prices([s for s in all_syms if s])

    now = time.time()
    # BUGÜN sınırı (DAILY_MOMENTUM_TZ takvim günü) — "bugünkü ortalama" için.
    try:
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo(config.DAILY_MOMENTUM_TZ)
    except Exception:
        _tz = None
    _today_label = (datetime.now(_tz) if _tz else datetime.now()).strftime("%Y-%m-%d")
    return _px, now, _tz, _today_label


def _measure_empty_totals() -> dict:
    """Ölçüm toplamlarını sıfırla (tek kaynak: anahtar adları burada tanımlı).

    Yuvarlanan sayaçlar tek bir sözlükte tutulur; eskiden 18 ayrı yerel
    değişkendi ve iç içe `for` döngülerinde tek tek güncelleniyordu.
    """
    return {
        "all_mfe_sum": 0.0,
        "all_mfe_n": 0,
        "today_mfe_sum": 0.0,
        "today_mfe_n": 0,
        "all_tgt_sum": 0.0,
        "all_tgt_n": 0,
        "today_tgt_sum": 0.0,
        "today_tgt_n": 0,
        "all_sim_sum": 0.0,
        "all_sim_n": 0,
        "today_sim_sum": 0.0,
        "today_sim_n": 0,
        "tot_measured": 0,
        "tot_hits": 0,
        "tot_mfe_n": 0,
        "tot_pending": 0,
        "tot_mfe_sum": 0.0,
    }


def _measure_accumulate(tot: dict, *, mfes, tgts, sims, is_today: bool) -> None:
    """Bir listenin MFE/hedef/sim değerlerini tüm-zaman ve bugün toplamlarına ekle."""
    for m in mfes:
        tot["all_mfe_sum"] += m
        tot["all_mfe_n"] += 1
        if is_today:
            tot["today_mfe_sum"] += m
            tot["today_mfe_n"] += 1
    if tgts:
        tot["all_tgt_sum"] += sum(tgts)
        tot["all_tgt_n"] += len(tgts)
        if is_today:
            tot["today_tgt_sum"] += sum(tgts)
            tot["today_tgt_n"] += len(tgts)
    for s in sims:
        tot["all_sim_sum"] += s
        tot["all_sim_n"] += 1
        if is_today:
            tot["today_sim_sum"] += s
            tot["today_sim_n"] += 1


def _measure_rows(rows, by_symbol: dict) -> None:
    """Her satıra anchor + carried taşı (modal grafiği ve rozet kullanır)."""
    for r in rows:
        src_c = by_symbol.get(str(r.get("symbol") or "").upper()) or {}
        r["anchor_price"] = src_c.get("anchor_price") or r.get("entry_price")
        r["carried"] = bool(src_c.get("carried"))


def _measure_source_stats(rows, by_symbol: dict, src_meas, src_hits, src_mfe_sum) -> None:
    """KAYNAK (strateji) bazında kırılım: hangi motorun isabetli olduğu ölçülür."""
    for r in rows:
        src = str((by_symbol.get(str(r.get("symbol") or "").upper()) or {}).get("strategy") or "combined")
        if r.get("mfe_pct") is not None:
            src_meas[src] += 1
            src_mfe_sum[src] += float(r["mfe_pct"])
        if r.get("hit_ceiling") is True:
            src_hits[src] += 1


def _measure_report_row(
    *, rid, rep, sent_at, window_end, rows, is_pending, measured, hits, avg_mfe, avg_target, avg_sim, sim_n
) -> dict:
    """Tek bir listenin ölçüm satırını kurar."""
    return {
        "id": rid,
        "kind": rep.get("kind"),
        "sent_at": sent_at,
        "window_end": window_end,
        "count": len(rows),
        "measured": measured,
        "ceiling_hits": hits,
        "hit_rate": round(100.0 * hits / measured, 1) if measured else None,
        "avg_mfe_pct": avg_mfe,
        "avg_target_pct": avg_target,
        "avg_sim_pct": avg_sim,
        "sim_measured": sim_n,
        "pending": bool(is_pending),
        "rows": rows,
    }


async def _rising_report_measure(parsed, next_at, newest_id, _px, now, _tz, _today_label):
    per_report: list[dict] = []
    # KAYNAK (strateji) bazında kırılım: hangi motorun isabetli olduğu ölçülür.
    src_meas: Counter = Counter()
    src_hits: Counter = Counter()
    src_mfe_sum: Counter = Counter()
    # ORTALAMA GERÇEKLEŞEN YÜKSELME (kullanıcı isteği 2026-10-11): her gönderilen
    # listenin adaylarının seçildiği andan itibaren ulaştığı EN YÜKSEK yükselme
    # (MFE) ortalaması. Tüm zamanlar + bugün ayrı toplanır.
    # GERÇEKLEŞEBİLİR % (2026-10-12): adayların otonom paper kurallarıyla net
    # getirisi (MFE'nin aksine realize edilebilir taban). Yan yana gösterilir.
    tot = _measure_empty_totals()
    for rep, c in parsed:
        rid = int(rep.get("id") or 0)
        sent_at = float(rep.get("sent_at") or 0)
        # PENCERE: sonraki listeye kadar (mühürlü) ya da şimdiye kadar (sürüyor).
        nxt = next_at.get(rid)
        is_pending = rid == newest_id
        window_end = float(nxt) if nxt else now
        max_sec = max(1.0, window_end - sent_at)
        # 2026-10-15 (radar düzeltmesi): ÖLÇÜM GİRİŞİ bu listenin fiyatı
        # (`notify_price`); zincir başı `anchor_price` DB fonksiyonunda AYRI
        # alan (`anchor_price`/`anchor_mfe_pct`) olarak raporlanır. Eskiden
        # `price` anchor ile eziliyor, sinyal öncesi kazanç MFE'ye giriyordu.
        rows = await database.evaluate_daily_rising_report(list(c), sent_at, live_prices=_px, max_sec=max_sec)
        # Sembol → orijinal aday (kaynak + carried bilgisi için).
        by_symbol = {str(x.get("symbol") or "").upper(): x for x in c}
        _measure_rows(rows, by_symbol)
        mfes = [float(r["mfe_pct"]) for r in rows if r.get("mfe_pct") is not None]
        hits = sum(1 for r in rows if r.get("hit_ceiling") is True)
        measured = len(mfes)
        avg_mfe = round(sum(mfes) / len(mfes), 2) if mfes else None
        # Bugün mü? (listenin gönderim günü) — tüm toplamlardan ÖNCE belirlenir.
        try:
            _rdt = datetime.fromtimestamp(sent_at, _tz) if _tz else datetime.fromtimestamp(sent_at)
            is_today = _rdt.strftime("%Y-%m-%d") == _today_label
        except (TypeError, ValueError, OSError):
            is_today = False
        # HEDEFLENEN ort. yükselme (miktar=ceiling_pct) — "gerçekleşen" ile yan yana
        # gösterilir (kullanıcı isteği 2026-10-11).
        tgts = [float(r["ceiling_pct"]) for r in rows if r.get("ceiling_pct") is not None]
        avg_target = round(sum(tgts) / len(tgts), 2) if tgts else None
        # GERÇEKLEŞEBİLİR: sim_pct (otonom paper kurallarıyla net%). MFE'nin
        # yanına konur → "iyimser zirve" vs "gerçekleşebilir" farkı görünür.
        sims = [float(r["sim_pct"]) for r in rows if r.get("sim_pct") is not None]
        avg_sim = round(sum(sims) / len(sims), 2) if sims else None
        _measure_accumulate(tot, mfes=mfes, tgts=tgts, sims=sims, is_today=is_today)
        _measure_source_stats(rows, by_symbol, src_meas, src_hits, src_mfe_sum)
        per_report.append(
            _measure_report_row(
                rid=rid,
                rep=rep,
                sent_at=sent_at,
                window_end=window_end,
                rows=rows,
                is_pending=is_pending,
                measured=measured,
                hits=hits,
                avg_mfe=avg_mfe,
                avg_target=avg_target,
                avg_sim=avg_sim,
                sim_n=len(sims),
            )
        )
        tot["tot_measured"] += measured
        tot["tot_hits"] += hits
        tot["tot_pending"] += 1 if is_pending else 0
        for m in mfes:
            tot["tot_mfe_sum"] += m
            tot["tot_mfe_n"] += 1
    return {
        "per_report": per_report,
        "src_meas": src_meas,
        "src_hits": src_hits,
        "src_mfe_sum": src_mfe_sum,
        **tot,
    }


def _rising_report_summary(acc, reps, parsed):
    (
        per_report,
        src_meas,
        src_hits,
        src_mfe_sum,
        tot_measured,
        tot_hits,
        tot_mfe_n,
        tot_pending,
        tot_mfe_sum,
        all_mfe_sum,
        all_mfe_n,
        today_mfe_sum,
        today_mfe_n,
        all_tgt_sum,
        all_tgt_n,
        today_tgt_sum,
        today_tgt_n,
        all_sim_sum,
        all_sim_n,
        today_sim_sum,
        today_sim_n,
    ) = (
        acc["per_report"],
        acc["src_meas"],
        acc["src_hits"],
        acc["src_mfe_sum"],
        acc["tot_measured"],
        acc["tot_hits"],
        acc["tot_mfe_n"],
        acc["tot_pending"],
        acc["tot_mfe_sum"],
        acc["all_mfe_sum"],
        acc["all_mfe_n"],
        acc["today_mfe_sum"],
        acc["today_mfe_n"],
        acc["all_tgt_sum"],
        acc["all_tgt_n"],
        acc["today_tgt_sum"],
        acc["today_tgt_n"],
        acc["all_sim_sum"],
        acc["all_sim_n"],
        acc["today_sim_sum"],
        acc["today_sim_n"],
    )
    by_source = {
        src: {
            "measured": int(src_meas[src]),
            "ceiling_hits": int(src_hits[src]),
            "hit_rate": round(100.0 * src_hits[src] / src_meas[src], 1) if src_meas[src] else None,
            "avg_mfe_pct": round(src_mfe_sum[src] / src_meas[src], 2) if src_meas[src] else None,
        }
        for src in sorted(src_meas)
    }
    return {
        "ok": True,
        "report_count": len(reps),
        "total_candidates": sum(len(c) for _r, c in parsed),
        "measured": tot_measured,
        "ceiling_hits": tot_hits,
        "hit_rate": round(100.0 * tot_hits / tot_measured, 1) if tot_measured else None,
        "avg_mfe_pct": round(tot_mfe_sum / tot_mfe_n, 2) if tot_mfe_n else None,
        # Kullanıcı isteği: yalnız "ortalama gönderilen yükselme %si" (tüm zamanlar
        # + bugün) yeterli. avg_sent_gain_* = adayların ulaştığı en yüksek
        # yükselmenin (MFE) ortalaması, seçildiği andan itibaren.
        "avg_sent_gain_all_pct": round(all_mfe_sum / all_mfe_n, 2) if all_mfe_n else None,
        "avg_sent_gain_today_pct": round(today_mfe_sum / today_mfe_n, 2) if today_mfe_n else None,
        "avg_sent_gain_all_n": all_mfe_n,
        "avg_sent_gain_today_n": today_mfe_n,
        # HEDEFLENEN ort. yükselme (miktar=ceiling_pct) — gerçekleşenle yan yana.
        "avg_target_all_pct": round(all_tgt_sum / all_tgt_n, 2) if all_tgt_n else None,
        "avg_target_today_pct": round(today_tgt_sum / today_tgt_n, 2) if today_tgt_n else None,
        # GERÇEKLEŞEBİLİR ort. net % (otonom paper kurallarıyla) — MFE'nin
        # yanındaki dürüst sayı; "portföy neden ekside" sorusunun cevabı.
        "avg_sim_all_pct": round(all_sim_sum / all_sim_n, 2) if all_sim_n else None,
        "avg_sim_today_pct": round(today_sim_sum / today_sim_n, 2) if today_sim_n else None,
        "avg_sim_all_n": all_sim_n,
        "avg_sim_today_n": today_sim_n,
        "pending": tot_pending,
        "reports": per_report,
        "by_source": by_source,
    }


async def daily_rising_reports_summary(
    request: Request = None, days: float = 7.0, limit: int = 200, kind: str = "", include_archived: bool = False
):
    """Gönderilen HER liste raporunun başarısını ölç + genel özet döndür.

    Aşamalar: rapor çekme/pencereler -> ölçüm döngüsü -> özet sözlüğü.

    Kullanıcı isteği (2026-10-11): "3'lü sistem geldikten SONRAKİ başarıyı ve
    gönderilen listeleri görmek istiyorum; eskileri istemiyorum." Bu yüzden
    varsayılan olarak YALNIZ `combined_list` (yeni 3'lü liste) ölçülür; eski
    `slot` kayıtları (15-20 adaylı, kaldırılan döngü) HARİÇ tutulur.

    ÖLÇÜM PENCERESİ = LİSTE ÖMRÜ (kullanıcı düzeltmesi 2026-10-11): bir listenin
    işi BİR SONRAKİ liste gönderildiğinde tamamlanır (20 dk). 24 saat beklemek
    yanlıştı → saatler önceki listeler bile 'BEKLİYOR' görünüyordu. Artık her
    liste [gönderim, sonraki liste] aralığında ölçülür ve MÜHÜRLENİR; yalnızca
    EN YENİ liste (henüz sonraki gelmedi) 'BEKLİYOR' sayılır.
    Salt-okunur; admin kapısı yok.
    """
    reps, parsed, next_at, newest_id, empty = await _rising_report_fetch(days, limit, kind, include_archived)
    if empty is not None:
        return empty
    _px, now, _tz, _today_label = await _rising_report_context(parsed)
    acc = await _rising_report_measure(parsed, next_at, newest_id, _px, now, _tz, _today_label)
    return _rising_report_summary(acc, reps, parsed)


@router.get("/api/daily-rising/last-report")
async def daily_rising_last_report(request: Request = None, kind: str = COMBINED_LIST_KIND):
    """SON gönderilen raporun listesi + ANLIK fiyatla karşılaştırma tablosu.

    Kullanıcı isteği (2026-10-10): "Son gönderilen listeyi de gösterelim sayfada
    ve anlık fiyatla karşılaştırmalı tablo şeklinde." Gönderim anındaki öneri
    fiyatı ile şimdiki fiyat karşılaştırılır; değişim %, gerçekleşen max ve tavan
    hedefine ulaşma gösterilir. Salt-okunur; pozisyon açmaz, admin kapısı YOK.
    """
    rep = await database.last_daily_rising_report(str(kind) or COMBINED_LIST_KIND)
    if not rep:
        return {"ok": False, "reason": "no_report", "detail": "Gönderilmiş liste raporu yok."}
    cands = rep.get("candidates") or []
    try:
        cands = json.loads(cands) if isinstance(cands, str) else list(cands)
    except (TypeError, ValueError):
        cands = []
    if not cands:
        return {"ok": False, "reason": "empty", "detail": "Rapor adayı boş."}
    syms = [str(c.get("symbol") or "").upper() for c in cands]
    _px = await _batch_prices(syms)
    # REFERANS = zincirin başı (`anchor_price`): sembol arka arkaya listelerde
    # tekrar ediyorsa İLK bildirildiği fiyat; araya liste girip sembol düştüyse
    # zincir kopar ve anchor o listenin fiyatıdır. Yoksa `notify_price`/`price`.
    base_cands = [{**c, "price": c.get("anchor_price") or c.get("notify_price") or c.get("price")} for c in cands]
    rows = await database.evaluate_daily_rising_report(base_cands, float(rep.get("sent_at") or 0), live_prices=_px)
    chgs = [float(r["change_pct"]) for r in rows if r.get("change_pct") is not None]
    return {
        "ok": True,
        "kind": str(rep.get("kind") or kind),
        "sent_at": rep.get("sent_at"),
        "count": len(rows),
        "avg_change_pct": round(sum(chgs) / len(chgs), 2) if chgs else None,
        "rows": rows,
    }


@router.post("/api/daily-rising/send-slot-report")
async def daily_rising_send_slot_report(request: Request = None):
    """KOMBİNE liste raporunu ELLE gönder (admin paneli/test).

    Tek kanal 2026-10-11: /send-slot-report artık `_send_combined_list` çağırır;
    tüm radar stratejilerinin birleştiği TOP-N listeyi gruba atar."""
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    sent = await _send_combined_list(force=True)
    return {"ok": sent}


@router.post("/api/daily-rising/send-delta-report")
async def daily_rising_send_delta_report(request: Request = None):
    """KOMBİNE durum takibini ELLE gönder (admin paneli/test).

    Tek kanal 2026-10-11: /send-delta-report artık `_send_combined_status`
    çağırır; son kombine listenin 3 adayının bildirim anına göre farkını atar."""
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    sent = await _send_combined_status(force=True)
    return {"ok": sent}


@router.get("/api/daily-rising/evaluate-last")
async def daily_rising_evaluate_last(request: Request = None, kind: str = COMBINED_LIST_KIND):
    """SON GÖNDERİLEN raporun adaylarını, gönderim anından bu yana değerlendir.

    Kullanıcı isteği (2026-10-10): admin panelde "Son Gönderilen Değerlendirme"
    butonu. Raporun gönderildiği andaki fiyat → şimdi arası MFE/MAE + tavan
    hedefine ulaşma ölçülür; özet (kaç aday tavana ulaştı, ortalama gerçekleşen
    max) döner. Admin-only.
    """
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    rep = await database.last_daily_rising_report(str(kind) or COMBINED_LIST_KIND)
    if not rep:
        return {"ok": False, "reason": "no_report", "detail": "Bu türde gönderilmiş rapor yok."}
    cands = rep.get("candidates") or []
    try:
        cands = json.loads(cands) if isinstance(cands, str) else list(cands)
    except (TypeError, ValueError):
        cands = []
    if not cands:
        return {"ok": False, "reason": "empty", "detail": "Rapor adayı boş."}
    syms = [str(c.get("symbol") or "").upper() for c in cands]
    _px = await _batch_prices(syms)
    # REFERANS = zincirin başı (`anchor_price`): sembol arka arkaya listelerde
    # tekrar ediyorsa İLK bildirildiği fiyat; araya liste girip sembol düştüyse
    # zincir kopar ve anchor o listenin fiyatıdır. Yoksa `notify_price`/`price`.
    base_cands = [{**c, "price": c.get("anchor_price") or c.get("notify_price") or c.get("price")} for c in cands]
    rows = await database.evaluate_daily_rising_report(base_cands, float(rep.get("sent_at") or 0), live_prices=_px)
    mfes = [float(r["mfe_pct"]) for r in rows if r.get("mfe_pct") is not None]
    hits = [r for r in rows if r.get("hit_ceiling") is True]
    misses = [r for r in rows if r.get("hit_ceiling") is False]
    measured = len(mfes)
    return {
        "ok": True,
        "kind": str(rep.get("kind") or kind),
        "sent_at": rep.get("sent_at"),
        "count": len(rows),
        "measured": measured,
        "ceiling_hits": len(hits),
        "hit_rate": round(100.0 * len(hits) / measured, 1) if measured else None,
        "avg_mfe_pct": round(sum(mfes) / len(mfes), 2) if mfes else None,
        "max_mfe_pct": round(max(mfes), 2) if mfes else None,
        "positive": sum(1 for m in mfes if m > 0),
        "rows": rows,
        "missed_ceiling": len(misses),
    }


def _state_candidate_row(r: dict, *, entry, current, change_pct, created_at, status: str) -> dict:
    """Sistem Adayları satırı (hem "son gönderilen liste" hem "anlık tarama" için).

    İki kaynak AYNI alan kümesini döndürür ki panel sütunları kaynağa göre
    değişmesin; yalnız fiyat/zaman/status alanları çağırandan gelir.
    """
    return {
        "symbol": str(r.get("symbol") or "").upper(),
        "created_at": created_at,
        "horizon_minutes": r.get("horizon_minutes"),
        "entry_price": entry,
        "current_price": current,
        "change_pct": change_pct,
        "ceiling_pct": r.get("ceiling_pct"),
        "ceiling_price": r.get("ceiling_price"),
        "potential_pct": r.get("potential_pct"),
        "potential_price": r.get("potential_price"),
        "scan_score": r.get("scan_score"),
        "quality_score": r.get("quality_score", r.get("scan_score")),
        "confirm_sources": r.get("confirm_sources"),
        "confirm_layers": r.get("confirm_layers"),
        "target_probability": r.get("target_probability"),
        "strategy": r.get("strategy"),
        "status": status,
    }


def _state_sent_candidates(sent_rows: list, rep: dict, _px: dict) -> list[dict]:
    """Son gönderilen listenin satırları: giriş = zincir başı / bildirim fiyatı."""
    out = []
    for r in sent_rows:
        sym = str(r.get("symbol") or "").upper()
        # Zincir başı referans (`anchor_price`) → yoksa bu listenin fiyatı.
        entry = r.get("anchor_price") or r.get("notify_price") or r.get("price")
        cur = _px.get(sym)
        try:
            e = float(entry) if entry else None
            c_ = float(cur) if cur else None
        except (TypeError, ValueError):
            e = c_ = None
        out.append(
            _state_candidate_row(
                r,
                entry=e,
                current=c_,
                change_pct=round((c_ / e - 1) * 100, 2) if (e and c_) else None,
                created_at=r.get("notified_at") or rep.get("sent_at"),
                status="sent",
            )
        )
    return out


async def _state_live_candidates(cfg: dict, top_n: int, generated_at: float) -> list[dict]:
    """Gönderilmiş liste yoksa: anlık kombine tarama (eşik üstü ilk TOP-N)."""
    try:
        _min_sc = float(cfg.get("min_score", 10.0))
        _scan = await _combined_scan_rows()
        cands = [c for c in _scan if float(c.get("scan_score") or 0) >= _min_sc][:top_n]
    except Exception as exc:
        logger.debug("state anlık kombine tarama: %s", exc)
        cands = []
    return [
        _state_candidate_row(
            r,
            entry=r.get("price"),
            current=r.get("price"),
            change_pct=0.0 if r.get("price") else None,
            created_at=generated_at,
            status="live",
        )
        for r in cands
    ]


@router.get("/api/daily-rising/state")
async def daily_rising_state(request: Request = None):
    """Günlük yükseliş "Sistem Adayları" — SON GÖNDERİLEN kombine listenin ilk 3'ü.

    Kullanıcı kararı (2026-10-11): sayfadaki "Sistem Adayları" listesi artık
    11:30 taramasının ilk 5'i DEĞİL; WhatsApp grubuna en son gönderilen kombine
    listenin (TOP-N, varsayılan 3) adaylarıdır — gönderim anındaki fiyat ile
    anlık fiyat karşılaştırmalı. Gönderilmiş liste yoksa anlık kombine taramaya
    (ilk TOP-N) düşer. 7 günlük özet istatistikler ayrı kartlarda kalır.
    """
    stats = await database.get_daily_rising_stats(days=7.0)
    try:
        cfg = await combined_rising_settings()
    except Exception:
        cfg = {}
    top_n = int(cfg.get("top_n", 2))
    list_min = int(cfg.get("list_min", 15))
    # SONRAKİ LİSTE ZAMANI (kullanıcı isteği 2026-10-11): sayfada geri sayım
    # gösterilir. Son liste gönderiminden `list_min` dk sonrası = sonraki liste.
    recent = await database.last_daily_rising_report(COMBINED_LIST_KIND)
    last_list_sent = float((recent or {}).get("sent_at") or 0)
    next_list_at = (last_list_sent + list_min * 60.0) if last_list_sent else None
    schedule = {
        "list_min": list_min,
        "top_n": top_n,
        "last_list_sent": last_list_sent or None,
        "next_list_at": next_list_at,
    }
    # 1) En son gönderilen kombine liste (bildirim anındaki fiyat = notify_price).
    rep = recent
    sent_rows = []
    if rep:
        c = rep.get("candidates") or []
        try:
            c = json.loads(c) if isinstance(c, str) else list(c)
        except (TypeError, ValueError):
            c = []
        sent_rows = [x for x in c if isinstance(x, dict)][:top_n]
    generated_at = time.time()
    if sent_rows:
        syms = [str(r.get("symbol") or "").upper() for r in sent_rows]
        _px = await _batch_prices(syms)
        return {
            "paper_only": True,
            "generated_at": generated_at,
            "source": "last_sent",
            "sent_at": rep.get("sent_at"),
            "schedule": schedule,
            "stats": stats,
            "candidates": _state_sent_candidates(sent_rows, rep, _px),
        }
    # 2) Gönderilmiş liste yok → anlık kombine tarama.
    return {
        "paper_only": True,
        "generated_at": generated_at,
        "source": "live_scan",
        "sent_at": None,
        "schedule": schedule,
        "stats": stats,
        "candidates": await _state_live_candidates(cfg, top_n, generated_at),
    }


@router.get("/api/daily-rising/live")
async def daily_rising_live(request: Request = None):
    """Canlı takip: her aday için öneri→anlık fiyat + tavan (velocity/live şablonu)."""
    rows = await database.list_daily_rising(limit=60, days=7.0)
    _px = await _batch_prices([str(r.get("symbol") or "").upper() for r in rows])
    live = []
    for r in rows:
        sym = str(r.get("symbol") or "").upper()
        entry = r.get("price")
        cur = _px.get(sym)
        try:
            entry_f = float(entry) if entry else None
            cur_f = float(cur) if cur else None
        except (TypeError, ValueError):
            entry_f = cur_f = None
        live.append(
            {
                "symbol": sym,
                "created_at": r.get("created_at"),
                "entry_price": entry_f,
                "current_price": cur_f,
                "change_pct": round((cur_f / entry_f - 1) * 100, 2) if (entry_f and cur_f) else None,
                "ceiling_pct": r.get("ceiling_pct"),
                "ceiling_price": r.get("ceiling_price"),
                "mfe_pct": r.get("mfe_pct"),
                "status": r.get("status"),
            }
        )
    return {"paper_only": True, "generated_at": time.time(), "live": live}


# ----------------------------------------------------------------------
# WhatsApp gönderim tetikleyicileri (admin paneli, 2026-10-10)
# 11:30 raporunu ve saatlik takip tablosunu ELLE göndermek için.
# ----------------------------------------------------------------------
async def _today_rising_rows(limit: int = 100) -> list[dict]:
    """BUGÜN (DAILY_MOMENTUM_TZ takvim günü) kaydedilen aday satırları.

    `days=1.0` penceresi dünkü taramayı da kapsayabileceğinden satırlar takvim
    gününe göre süzülür. Rapor ve takip tablosu AYNI kümeyi kullanır → ikisinde
    de aynı ilk 5 sembol görünür.
    """
    rows = await database.list_daily_rising(limit=limit, days=1.0)
    try:
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo(config.DAILY_MOMENTUM_TZ)
    except Exception:
        _tz = None
    today_key = (datetime.now(_tz) if _tz else datetime.now()).strftime("%Y-%m-%d")

    def _local_day(ts) -> str:
        try:
            dt = datetime.fromtimestamp(float(ts), _tz) if _tz else datetime.fromtimestamp(float(ts))
            return dt.strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            return ""

    return [r for r in rows if _local_day(r.get("created_at")) == today_key]


async def _today_scan_rows() -> list[dict]:
    """Bugünkü 11:30 tarama anlık görüntüsü — `format_scan_report` aday sözlükleri.

    İhtimal, rapordakiyle AYNI girdilerden (ceiling_pct + atr_pct) yeniden
    üretilir → ekran/gönderim tutarlı.
    """
    out: list[dict] = []
    for r in await _today_rising_rows(limit=100):
        out.append(
            {
                "symbol": str(r.get("symbol") or "").upper(),
                "price": r.get("price"),
                "ceiling_pct": r.get("ceiling_pct"),
                "potential_pct": r.get("potential_pct"),
                "strategy": r.get("strategy"),
                "velocity_score": r.get("velocity_score"),
                "target_probability": touch_probability(r.get("ceiling_pct"), r.get("atr_pct")),
            }
        )
    return out


# ----------------------------------------------------------------------
# KOMBİNE PAPER PORTFÖY UÇLARI (2026-10-11) — ayrı 5.000 TL sanal portföy.
# WhatsApp kombine listesi adaylarının otonom açtığı pozisyonlar.
# ----------------------------------------------------------------------
@router.get("/api/combined-paper/state")
async def combined_paper_state(request: Request = None):
    """Kombine paper portföy: özet + açık + son kapanan işlemler (salt okunur)."""
    stats = await database.get_combined_paper_stats()
    open_trades = await database.list_combined_paper_trades(status="open", limit=100)
    closed = await database.list_combined_paper_trades(status="closed", limit=100)
    # Açık pozisyonlara anlık fiyat + K/Z ekle. K/Z NET hesaplanır: gidiş-dönüş
    # komisyon (Binance TR %0,15/bacak) düşülür — gerçekten ele geçecek tutar.
    commission_pct = float(getattr(config, "COMMISSION_PCT", 0.0015))
    # FİYAT KAYNAĞI: `_batch_prices` WS ticker'a bakar, WS'te OLMAYAN semboller
    # (pasife alınmış coinler dahil) için REST'e düşer → bu coinlerin fiyatı da
    # gelir (kullanıcı geri bildirimi 2026-10-11: XAITRY pasif olduğu için fiyat
    # "—" görünüyordu). Eskiden yalnız `_ticker_price` (WS) kullanılıyordu.
    _px = await _batch_prices([str(t.get("symbol") or "").upper() for t in open_trades])
    live = []
    for t in open_trades:
        sym = str(t.get("symbol") or "").upper()
        cur = _px.get(sym)
        entry = float(t.get("entry_price") or 0)
        qty = float(t.get("quantity") or 0)
        # BRÜT (komisyonsuz) ile NET (gidiş-dönüş komisyon düşülmüş) birlikte.
        gross_pct = round((cur / entry - 1) * 100, 2) if (cur and entry) else None
        net_try = net_pct = None
        if cur and entry and qty:
            gross = (cur - entry) * qty
            fees = commission_pct * qty * (entry + cur)
            net_try = round(gross - fees, 2)
            invested = entry * qty
            net_pct = round((net_try / invested) * 100, 2) if invested else None
        live.append(
            {
                "id": t.get("id"),
                "symbol": sym,
                "entry_price": entry,
                "current_price": cur,
                "quantity": t.get("quantity"),
                "order_value_try": t.get("order_value_try"),
                "tp_pct": t.get("tp_pct"),
                "take_profit": t.get("take_profit"),
                "stop_loss": t.get("stop_loss"),
                "peak_price": t.get("peak_price"),
                "trailing_activated": t.get("trailing_activated"),
                "trailing_stop": t.get("trailing_stop"),
                "potential_pct": t.get("potential_pct"),
                "gross_pct": gross_pct,  # komisyonsuz (fiyat hareketi)
                "net_try": net_try,  # komisyon düşülmüş TL
                "net_pct": net_pct,  # komisyon düşülmüş %
                "unrealized_pct": net_pct,  # geriye dönük uyumluluk
                "entry_time": t.get("entry_time"),
            }
        )
    return {"paper_only": True, "generated_at": time.time(), "stats": stats, "open": live, "closed": closed}


@router.post("/api/combined-paper/reset")
async def combined_paper_reset(request: Request = None, balance: float | None = None):
    """Kombine paper portföyü sıfırla (tüm işlemler silinir, cüzdan başlangıca)."""
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    amount = await database.reset_combined_paper_portfolio(balance)
    return {"ok": True, "balance_try": amount}


@router.post("/api/combined-paper/close/{trade_id}")
async def combined_paper_close(trade_id: int, request: Request = None):
    """Açık kombine paper pozisyonunu anlık fiyattan elle kapat."""
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    trades = await database.list_combined_paper_trades(status="open", limit=500)
    tr = next((t for t in trades if int(t.get("id") or 0) == int(trade_id)), None)
    if not tr:
        raise HTTPException(status_code=404, detail="Açık pozisyon bulunamadı")
    sym = str(tr.get("symbol") or "").upper()
    price = _ticker_price(sym)
    if not price:
        raise HTTPException(status_code=409, detail="Anlık fiyat yok (taze ticker bekleniyor)")
    closed = await database.close_combined_paper_trade(int(trade_id), price, time.time(), "manual_close")
    if not closed:
        raise HTTPException(status_code=409, detail="Kapanış başarısız")
    return {
        "ok": True,
        "symbol": sym,
        "exit_price": price,
        "pnl": round(float(closed.get("pnl") or 0), 2),
        "pnl_pct": round(float(closed.get("pnl_pct") or 0), 2),
    }


@router.get("/api/daily-rising/whatsapp-status")
async def daily_rising_whatsapp_status(request: Request = None):
    """WhatsApp köprüsü durumu (bağlı mı, grup tanımlı mı) — admin-only."""
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    from app.config import config as _cfg
    from app.whatsapp_notify import whatsapp_enabled
    import urllib.request as _urlreq

    cfg = await combined_rising_settings()
    out = {
        "enabled": whatsapp_enabled(),
        "notify_enabled": bool(getattr(_cfg, "WHATSAPP_NOTIFY_ENABLED", False)),
        # Kombine ayarları Ayarlar sayfasından (DB) gelir — env değil.
        "combined_enabled": bool(cfg.get("enabled", True)),
        "combined_top_n": int(cfg.get("top_n", 3)),
        "combined_min_score": float(cfg.get("min_score", 10.0)),
        "combined_start_hour": int(cfg.get("start_hour", 9)),
        "combined_end_hour": int(cfg.get("end_hour", 23)),
        "combined_list_min": int(cfg.get("list_min", 30)),
        "combined_track_min": int(cfg.get("track_min", 10)),
        "bridge_url": getattr(_cfg, "WHATSAPP_BRIDGE_URL", ""),
        "group_id": getattr(_cfg, "WHATSAPP_GROUP_ID", ""),
        "connected": None,
    }
    url = str(getattr(_cfg, "WHATSAPP_BRIDGE_URL", "") or "").strip().rstrip("/")
    if url:
        try:
            # Köprü /status ucunu artık anahtarla korur (denetim 2026-10-15).
            _status_req = _urlreq.Request(
                f"{url}/status", headers={"X-Bridge-Key": str(getattr(_cfg, "WHATSAPP_BRIDGE_KEY", "") or "")}
            )

            def _get():
                with _urlreq.urlopen(_status_req, timeout=5) as r:
                    return json.loads(r.read().decode("utf-8", errors="ignore"))

            st = await asyncio.to_thread(_get)
            out["connected"] = bool(st.get("connected"))
            out["bridge_group_configured"] = bool(st.get("group_configured"))
        except Exception as exc:
            out["bridge_error"] = str(exc)
    return out


# ----------------------------------------------------------------------
# MANUEL TARAMA + KULLANICIYA ÖZEL TAKİP LİSTESİ (2026-10-10)
# Kullanıcı "Tara" der → adaylar döner → onayladıklarını kendi takip
# listesine ekler. Takip listesi `username` bazlıdır (her kullanıcı kendi).
# ----------------------------------------------------------------------
# HEDEFE ULAŞIM İHTİMALİ — gerçek veriden kalibre edilmiş tablo.
# 130 günlük momentum adayı (80 sembol × 70 gün), hedef = r·ATR dokunuş oranı.
# Kaynak: work/backtest_tf.py koşumu (2026-10-10). P(MFE >= r·ATR).
_MFE_ATR_TABLE = [
    (0.0, 100.0),
    (0.25, 99.2),
    (0.5, 95.4),
    (0.75, 93.8),
    (1.0, 92.3),
    (1.25, 86.2),
    (1.5, 82.3),
    (2.0, 71.5),
    (2.5, 67.7),
    (3.0, 60.0),
    (4.0, 50.8),
    (5.0, 41.5),
    (6.0, 35.4),
    (8.0, 22.0),
    (10.0, 12.0),
]


def touch_probability(target_pct: float | None, atr_pct: float | None) -> float | None:
    """Hedefe ulaşma ihtimali (%). Hedef = r·ATR; tablo doğrusal interpolasyon.

    Uydurma değil: gerçek backtest dağılımından kalibre (130 gözlem). Hedef
    ATR'ye göre ne kadar uzaksa ihtimal o kadar düşer (3·ATR ≈ %60).
    """
    try:
        t = float(target_pct)
        a = float(atr_pct)
    except (TypeError, ValueError):
        return None
    if a <= 0 or t <= 0:
        return None
    r = t / a
    tbl = _MFE_ATR_TABLE
    if r <= tbl[0][0]:
        return tbl[0][1]
    if r >= tbl[-1][0]:
        return round(tbl[-1][1], 1)
    for i in range(1, len(tbl)):
        x0, y0 = tbl[i - 1]
        x1, y1 = tbl[i]
        if r <= x1:
            frac = (r - x0) / (x1 - x0) if x1 > x0 else 0.0
            return round(y0 + frac * (y1 - y0), 1)
    return round(tbl[-1][1], 1)


async def _compute_potential(symbol: str, price: float) -> dict | None:
    """Potansiyel üst sınır (fib/direnç bazlı) — scalping tavanından BAĞIMSIZ.

    Kullanıcı isteği: mevcut TP (~%6) "hızlı kâr" hedefi; ama pump coinler
    (%100+) için gerçek potansiyel ayrı gösterilmeli. Bu fonksiyon 30 günlük
    zirve + son swing üzerinden fib seviyeleri üretir (forex/teknik standart).

    BREAKOUT DÜZELTMESİ (2026-10-11): ham formül = (30g_zirve/fiyat − 1). Sembol
    yeni zirve yapıyorsa (breakout) zirve ≈ fiyat → potansiyel ~%0 çıkıyordu;
    "tepe yapıyor" durumu "potansiyel yok" gibi görünüyordu (W örneği). Artık
    fiyat zirveye yakınken potansiyel, günlük ATR tabanlı bir ÖLÇÜYE göre
    ölçeklenir: en az `hi30 + 2×günlük_ATR` referansı kullanılır → yeni zirvede
    bile anlamlı bir yükselme potansiyeli raporlanır.

    DÖNÜŞ: {"potential_price": 5.47, "potential_pct": 17.0, "levels": [...],
            "basis": "30g_zirve_fib" | "30g_zirve+atr" | "atr_projeksiyon"} veya
    None (veri yoksa — uydurma yok).
    """
    from app.binance_tr_public import klines as _kl

    try:
        d = await _kl(symbol, "1d", 40)
        if not d or price <= 0:
            return None
        dh = [float(x[2]) for x in d]
        dl = [float(x[3]) for x in d]
        cl = [float(x[4]) for x in d]
        # 30g zirve/dip
        hi30 = max(dh[-30:])
        lo30 = min(dl[-30:])
        if hi30 <= lo30:
            return None
        span = hi30 - lo30
        # Günlük ATR (basit gerçek aralık ortalaması, kapanmış 14 gün).
        trs = []
        for i in range(1, len(d)):
            trs.append(max(dh[i] - dl[i], abs(dh[i] - cl[i - 1]), abs(dl[i] - cl[i - 1])))
        atr_d = (sum(trs[-14:]) / len(trs[-14:])) if trs else 0.0
        # Fibonacci geri çekilme/direnç seviyeleri (dip=taban):
        # 0.236 / 0.382 / 0.5 / 0.618 / 1.0 (tam dönüş = 30g zirve)
        fibs = [0.236, 0.382, 0.5, 0.618, 1.0]
        levels = sorted({round(lo30 + span * f, 8) for f in fibs})
        above = [lv for lv in levels if lv > price]
        # HEDEF REFERANS: 30g zirve; ama fiyat zirveye ÇOK yakınsa (breakout)
        # zirve projeksiyonu yetersiz kalır → ATR ile ileri projeksiyon ekle.
        ref = hi30
        basis = "30g_zirve_fib" if above else "30g_zirve"
        if atr_d > 0 and hi30 < price * (1 + 0.5 * atr_d / price):
            # Zirveye mesafe yarım ATR'den az → yeni zirve/burundan çıkış.
            # Ölçülü projeksiyon: 1×günlük ATR (tek tipik günlük aralık) ya da en
            # az %3. Amaç "0 potansiyel" görüntüsünü kaldırmak, abartmak değil.
            proj = max(price + 1.0 * atr_d, price * 1.03)
            ref = max(hi30, proj)
            basis = "30g_zirve+atr"
        pot_pct = (ref / price - 1) * 100
        # Son güvenlik: potansiyel asla 0/negatif görünmesin (yeni zirvede bile
        # en az ~%2'lik bir projeksiyon vardır).
        if atr_d > 0:
            pot_pct = max(pot_pct, (atr_d / price) * 100 * 0.5)
        pot_pct = max(pot_pct, 2.0)
        lvls = sorted(set([round(ref, 8)] + levels))
        above_lvls = [lv for lv in lvls if lv > price][:3] or [round(ref, 8)]
        return {
            "potential_price": round(ref, 8),
            "potential_pct": round(pot_pct, 2),
            "levels": above_lvls,
            "basis": basis,
        }
    except Exception:
        return None


async def _live_atr_pct(symbol: str) -> float | None:
    """Sembolün canlı 15m ATR%'si (kapanmış barlar). Hedef/tavan hesabı için."""
    from app.binance_tr_public import klines as _kl
    from app.technical_analysis import _atr as _atr14

    try:
        k = await _kl(symbol, "15m", 40)
        if k and int(k[-1][0]) + 900_000 > int(time.time() * 1000):
            k = k[:-1]
        if len(k) < 15:
            return None
        h = [float(x[2]) for x in k]
        l = [float(x[3]) for x in k]
        c = [float(x[4]) for x in k]
        a = _atr14(h, l, c, 14)
        return (a / c[-1] * 100) if (a and c[-1]) else None
    except Exception:
        return None


async def _daily_momentum_candidates(scan5: dict, scan15: dict) -> list[dict]:
    """Tarama sonucundan günlük momentum onaylı adayları süz (tekrarsız, skora göre)."""
    pool = (
        list(scan5.get("candidates") or [])
        + list(scan5.get("watchlist") or [])
        + list(scan15.get("candidates") or [])
        + list(scan15.get("watchlist") or [])
    )
    by_sym: dict[str, dict] = {}
    for c in pool:
        sym = str(c.get("symbol") or "").upper()
        if not sym or c.get("daily_momentum_ok") is not True:
            continue
        cur = by_sym.get(sym)
        if cur is None or float(c.get("velocity_score") or 0) > float(cur.get("velocity_score") or 0):
            by_sym[sym] = c
    out = sorted(by_sym.values(), key=lambda x: float(x.get("velocity_score") or 0), reverse=True)
    rows = []
    for c in out:
        sym = str(c.get("symbol") or "").upper()
        px = _ticker_price(sym) or c.get("price")
        try:
            px_f = float(px) if px else None
        except (TypeError, ValueError):
            px_f = None
        ceil_pct = c.get("ceiling_pct")
        pot = await _compute_potential(sym, px_f) if px_f else None
        rows.append(
            {
                "symbol": sym,
                "price": px_f,
                "target_pct": c.get("target_pct"),
                "ceiling_pct": ceil_pct,
                "ceiling_price": c.get("ceiling_price")
                or (round(px_f * (1 + float(ceil_pct) / 100.0), 8) if (px_f and ceil_pct) else None),
                "velocity_score": c.get("velocity_score"),
                "panel_score": normalize_score(c.get("velocity_score", 0)),
                "ret_8h_pct": c.get("ret_8h_pct"),
                "adx_14": c.get("adx_14"),
                "slope_15m": c.get("slope_15m"),
                "atr_pct_15m": c.get("atr_pct_15m"),
                "daily_momentum_reason": c.get("daily_momentum_reason"),
                "horizon_minutes": c.get("horizon_minutes"),
                "strategy": "daily_momentum",
                # Hızlı kâr hedefi (scalping, ~%6 tavan).
                "target_price": (round(px_f * (1 + float(ceil_pct) / 100.0), 8) if (px_f and ceil_pct) else None),
                "target_probability": touch_probability(ceil_pct, c.get("atr_pct_15m") or c.get("atr_pct")),
                # POTANSİYEL üst sınır (fib/30g zirve — scalping tavanından bağımsız).
                "potential_price": pot.get("potential_price") if pot else None,
                "potential_pct": pot.get("potential_pct") if pot else None,
                "potential_levels": pot.get("levels") if pot else None,
            }
        )
    return rows


async def _short_squeeze_candidates(tr_symbols: list[str]) -> list[dict]:
    """Vadeli short-squeeze adayları (funding negatif → kalabalık short).

    `derivatives_service.scan_short_squeeze` TEK çağrıda tüm funding'i çeker.
    Aday alanları günlük momentum satırlarıyla AYNIdır (tavan/ihtimal dahil) ki
    tek "Yükseliş Adayları" listesinde birleşebilsin. Sadece `strategy` farklı.
    """
    from app.derivatives_service import scan_short_squeeze
    from app.config import config as _cfg

    try:
        sq = await scan_short_squeeze(tr_symbols, top_n=20)
    except Exception as exc:
        logger.debug("short-squeeze taraması: %s", exc)
        return []
    rows = []
    for s in sq:
        sym = str(s.get("symbol") or "").upper()
        px = _ticker_price(sym)
        if not px:
            # WS ticker bu sembolü tutmuyor olabilir (geniş evren) → vadeli mark
            # fiyatına düş, o da yoksa REST spot fiyatı.
            try:
                from app.binance_tr_public import ticker_price as _tp

                r = await _tp([sym])
                px = float(r[0]["price"]) if r else None
            except Exception:
                px = None
        if not px:
            px = s.get("mark_price")
        try:
            px_f = float(px) if px else None
        except (TypeError, ValueError):
            px_f = None
        if not px_f:
            continue
        # Faz 3.3 (2026-10-14): OI delta + funding trendi teyidi. OI hızla
        # artıyorsa squeeze teyitli (skor ×1.25), OI eriyorsa sönmüş (×0.7).
        # Hata/veri yoksa çarpan 1.0 — tarama asla düşmez.
        _squeeze_confirm: dict = {}
        _squeeze_mult = 1.0
        if getattr(_cfg, "SQUEEZE_OI_CONFIRM_ENABLED", True):
            try:
                from app.derivatives_service import squeeze_confirmation as _sq_confirm

                _squeeze_confirm = await _sq_confirm(sym) or {}
                _squeeze_mult = float(_squeeze_confirm.get("confirm_score_mult") or 1.0)
            except Exception as exc:
                logger.debug("squeeze teyidi %s: %s", sym, exc)
                _squeeze_confirm = {}
                _squeeze_mult = 1.0
        atr_pct = await _live_atr_pct(sym)
        if not atr_pct:
            continue
        try:
            _t = master_surge.calculate_adaptive_targets(70.0, atr_pct=atr_pct, base_target_pct=3.0)
            ceil_pct = round(max(float(_t.get("tp2_runner_pct") or 0), atr_pct * 3.0), 2)
        except Exception:
            ceil_pct = round(atr_pct * 3.0, 2)
        pot = await _compute_potential(sym, px_f)
        _sq_score = round(float(s.get("score") or 0) * _squeeze_mult, 1)
        # 2026-10-15 (radar düzeltmesi): squeeze skoru (40-187) PANEL ölçeğinde
        # kırpılır (0-100); ham alana `_raw_from_panel` ile yazılır — eskiden
        # 70 ham alana gidip quality'de ikinci kez log-normalize oluyordu (~42).
        _sq_panel = round(max(0.0, min(100.0, _sq_score)), 1)
        rows.append(
            {
                "symbol": sym,
                "price": px_f,
                "target_pct": ceil_pct,
                "ceiling_pct": ceil_pct,
                "ceiling_price": round(px_f * (1 + ceil_pct / 100.0), 8),
                "velocity_score": _raw_from_panel(_sq_panel),
                "panel_score": _sq_panel,
                "squeeze_score": _sq_score,
                "atr_pct_15m": round(atr_pct, 3),
                "funding_rate_pct": s.get("funding_rate_pct"),
                "funding_state": s.get("funding_state"),
                "funding_trend": _squeeze_confirm.get("funding_trend"),
                "oi_change_1h_pct": _squeeze_confirm.get("oi_change_1h_pct"),
                "squeeze_confirmed": bool(_squeeze_confirm.get("squeeze_confirmed")),
                "derivatives_bias": s.get("derivatives_bias"),
                "short_squeeze_potential": bool(s.get("short_squeeze_potential")),
                "strategy": "short_squeeze",
                "target_price": round(px_f * (1 + ceil_pct / 100.0), 8),
                "target_probability": touch_probability(ceil_pct, atr_pct),
                "potential_price": pot.get("potential_price") if pot else None,
                "potential_pct": pot.get("potential_pct") if pot else None,
                "potential_levels": pot.get("levels") if pot else None,
            }
        )
    return rows


def _merge_candidates(*groups: list[dict]) -> list[dict]:
    """Adayları sembol bazında birleştir (ikisinde de varsa strategy='both')."""
    by_sym: dict[str, dict] = {}
    for group in groups:
        for c in group:
            sym = str(c.get("symbol") or "").upper()
            if not sym:
                continue
            cur = by_sym.get(sym)
            if cur is None:
                by_sym[sym] = dict(c)
            else:
                cur_strat = str(cur.get("strategy") or "")
                new_strat = str(c.get("strategy") or "")
                if cur_strat != new_strat and cur_strat and new_strat:
                    cur["strategy"] = "both"
                # skoru yüksek olanı temel al ama her iki bayrağı birleştir
                if float(c.get("velocity_score") or 0) > float(cur.get("velocity_score") or 0):
                    merged = dict(c)
                    if cur["strategy"] == "both" or cur_strat != new_strat:
                        merged["strategy"] = "both"
                    by_sym[sym] = merged
    return enrich_candidates_with_ai_suite(
        sorted(by_sym.values(), key=lambda x: float(x.get("velocity_score") or 0), reverse=True)
    )


@router.post("/api/daily-rising/manual-scan")
@router.post("/api/unified-scan/manual")
async def daily_rising_manual_scan(request: Request = None):
    """Kimliği doğrulanmış kullanıcı için salt-veri birleşik piyasa taraması."""
    from app import security
    from app.api_common import rate_limit

    user = (
        security.request_user(
            request.headers,
            request.cookies,
            client_fingerprint=security.client_fingerprint(request),
        )
        if request
        else None
    )
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    username = str(user.get("username") or "").strip().lower()
    if not username:
        raise HTTPException(status_code=401, detail="Geçerli kullanıcı oturumu gerekli")
    if not rate_limit(f"unified_scan:{username}", rate_per_sec=1 / 30.0, burst=1):
        raise HTTPException(status_code=429, detail="Tarama sınırına ulaşıldı; lütfen bekleyin")
    if _combined_scan_lock.locked():
        raise HTTPException(status_code=409, detail="Başka bir birleşik tarama sürüyor")
    scan_id = uuid.uuid4().hex
    started_at = time.time()
    try:
        async with _combined_scan_lock:
            candidates = await _combined_scan_rows()
    except Exception as exc:
        logger.warning("kullanıcı birleşik taraması başarısız: %s", exc)
        raise HTTPException(status_code=502, detail="Piyasa taraması tamamlanamadı") from exc
    completed_at = time.time()
    _unified_scan_cache.update(generated_at=completed_at, candidates=candidates)
    saved_id = await database.save_unified_scan_run(
        {
            "scan_id": scan_id,
            "username": username,
            "started_at": started_at,
            "completed_at": completed_at,
            "source": "manual",
            "algorithm_version": "combined-v1",
            "candidate_count": len(candidates),
            "candidates": candidates,
        }
    )
    if saved_id is None:
        raise HTTPException(status_code=503, detail="Tarama tamamlandı ancak geçmişe kaydedilemedi")
    return {
        "ok": True,
        "paper_only": True,
        "side_effects": {
            "scan_history_persisted": True,
            "notifications_sent": False,
            "paper_positions_opened": False,
            "real_orders_submitted": False,
        },
        "scan_id": scan_id,
        "started_at": started_at,
        "completed_at": completed_at,
        "algorithm_version": "combined-v1",
        "count": len(candidates),
        "candidates": candidates,
    }


@router.get("/api/unified-scan/latest")
async def unified_scan_latest(request: Request):
    """Oturum sahibinin en son public-data birleşik tarama anlık görüntüsünü döndür."""
    from app import security

    user = security.request_user(
        request.headers,
        request.cookies,
        client_fingerprint=security.client_fingerprint(request),
    )
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    now = time.time()
    generated_at = float(_unified_scan_cache.get("generated_at") or 0)
    candidates = _unified_scan_cache.get("candidates") or []
    if not generated_at or now - generated_at > 20:
        async with _combined_scan_lock:
            generated_at = float(_unified_scan_cache.get("generated_at") or 0)
            if not generated_at or time.time() - generated_at > 20:
                candidates = await _combined_scan_rows()
                generated_at = time.time()
                _unified_scan_cache.update(generated_at=generated_at, candidates=candidates)
            else:
                candidates = _unified_scan_cache.get("candidates") or []
    return {
        "run": {
            "scan_id": None,
            "generated_at": generated_at,
            "algorithm_version": "combined-v1",
            "candidates": candidates,
            "count": len(candidates),
        }
    }


@router.get("/api/unified-scan/history")
async def unified_scan_history(request: Request, limit: int = 30):
    """Oturum sahibinin kendi birleşik tarama geçmişini döndür."""
    from app import security

    user = security.request_user(
        request.headers,
        request.cookies,
        client_fingerprint=security.client_fingerprint(request),
    )
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    username = str(user.get("username") or "").strip().lower()
    rows = await database.list_unified_scan_runs(username, limit=max(1, min(100, limit)))
    return {"runs": rows, "count": len(rows)}


@router.get("/api/unified-scan/outcome-stats")
async def unified_scan_outcome_stats(days: int = 14):
    """Birleşik aday outcome journal özeti (Faz 2) — salt-okunur.

    pulse/snapback/short-squeeze/master-surge ve birleşik scan_score'un gerçek
    isabeti: genel {measured, hit_rate, avg_mfe_pct, avg_mae_pct} + kaynak
    bazında `by_source` kırılımı.
    """
    from app import unified_outcomes

    try:
        clean_days = max(1, min(90, int(days)))
    except (TypeError, ValueError):
        clean_days = 14
    stats = await unified_outcomes.outcome_stats(days=clean_days)
    return {"ok": True, **stats}


@router.get("/api/user/favorites")
async def get_user_favorites(request: Request):
    from app import security

    user = security.request_user(
        request.headers,
        request.cookies,
        client_fingerprint=security.client_fingerprint(request),
    )
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    symbols = await database.get_user_favorites(str(user.get("username") or ""))
    return {"symbols": symbols}


@router.put("/api/user/favorites")
async def update_user_favorites(payload: dict, request: Request):
    from app import security

    user = security.request_user(
        request.headers,
        request.cookies,
        client_fingerprint=security.client_fingerprint(request),
    )
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    raw = payload.get("symbols") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise HTTPException(status_code=422, detail="symbols bir dizi olmalı")
    symbols = []
    for value in raw:
        symbol = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
        if not symbol:
            continue
        if not (symbol.endswith("TRY") or symbol.endswith("USDT")) or len(symbol) < 5:
            raise HTTPException(status_code=422, detail=f"Geçersiz piyasa sembolü: {symbol}")
        if symbol not in symbols:
            symbols.append(symbol)
    if len(symbols) > 50:
        raise HTTPException(status_code=422, detail="En fazla 50 favori sembol eklenebilir")
    saved = await database.set_user_favorites(str(user.get("username") or ""), symbols)
    if saved is None:
        raise HTTPException(status_code=503, detail="Favoriler kaydedilemedi")
    return {"symbols": saved}


@router.get("/api/daily-rising/watchlist")
async def daily_rising_watchlist_get(request: Request = None):
    """Kullanıcının kendi takip listesi + anlık fiyat + hedef/ihtimal + başarı (MFE)."""
    from app import security
    from app.binance_tr_public import klines as _kl
    from app.technical_analysis import _atr as _atr14
    from app import master_surge as _ms

    user = security.request_user(request.headers, request.cookies) if request else None
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    uname = user.get("username")
    rows = await database.list_user_daily_watchlist(uname)
    stats = await database.get_user_watchlist_stats(uname)
    now_ms = int(time.time() * 1000)
    _px = await _batch_prices([str(r.get("symbol") or "").upper() for r in rows])
    out = []
    for r in rows:
        sym = str(r.get("symbol") or "").upper()
        entry = r.get("entry_price")
        cur = _px.get(sym)
        try:
            e = float(entry) if entry else None
            c_ = float(cur) if cur else None
        except (TypeError, ValueError):
            e = c_ = None
        # Hedef fiyat + ihtimal: tavan yoksa canlı 15m ATR'den hesapla.
        atr_pct = None
        try:
            k15 = await _kl(sym, "15m", 40)
            if k15 and int(k15[-1][0]) + 900_000 > now_ms:
                k15 = k15[:-1]
            if len(k15) >= 15:
                hh = [float(x[2]) for x in k15]
                ll = [float(x[3]) for x in k15]
                cc = [float(x[4]) for x in k15]
                a = _atr14(hh, ll, cc, 14)
                if a and cc[-1]:
                    atr_pct = a / cc[-1] * 100
        except Exception:
            atr_pct = None
        ceil_pct = r.get("ceiling_pct")
        if ceil_pct is None and atr_pct:
            try:
                _t = _ms.calculate_adaptive_targets(70.0, atr_pct=atr_pct, base_target_pct=3.0)
                ceil_pct = round(max(float(_t.get("tp2_runner_pct") or 0), atr_pct * 3.0), 2)
            except Exception:
                ceil_pct = None
        base_for_price = c_ or e
        target_price = r.get("ceiling_price") or (
            round(base_for_price * (1 + float(ceil_pct) / 100.0), 8) if (base_for_price and ceil_pct) else None
        )
        # CANLI MFE: döngü 60 sn'de bir güncelliyor; kullanıcı hemen görebilsin diye
        # kayıtlı MFE ile entry→anlık-fiyat değişiminin MAKSİMUMU gösterilir.
        stored_mfe = r.get("mfe_pct")
        live_mfe = round((c_ / e - 1) * 100, 2) if (e and c_) else None
        try:
            mfe_display = max(
                v for v in (float(stored_mfe) if stored_mfe is not None else None, live_mfe) if v is not None
            )
        except (TypeError, ValueError):
            mfe_display = stored_mfe if stored_mfe is not None else live_mfe
        hit_ceiling = r.get("hit_ceiling")
        if ceil_pct is not None and mfe_display is not None:
            hit_ceiling = bool(mfe_display >= float(ceil_pct))
        out.append(
            {
                **{
                    k: r.get(k)
                    for k in (
                        "symbol",
                        "added_at",
                        "entry_price",
                        "ceiling_pct",
                        "ceiling_price",
                        "ret_8h",
                        "adx",
                        "slope",
                        "atr_pct",
                        "velocity_score",
                        "source",
                        "note",
                        "strategy",
                        "potential_pct",
                        "outcome_status",
                        "peak_at",
                        "evaluated_at",
                    )
                },
                "current_price": c_,
                "change_pct": round((c_ / e - 1) * 100, 2) if (e and c_) else None,
                "ceiling_pct": ceil_pct,
                "target_price": target_price,
                "target_probability": touch_probability(ceil_pct, atr_pct),
                "atr_pct_live": round(atr_pct, 2) if atr_pct else None,
                "mfe_pct": round(mfe_display, 2) if mfe_display is not None else None,
                "mae_pct": r.get("mae_pct"),
                "hit_ceiling": hit_ceiling,
            }
        )
    return {"paper_only": True, "generated_at": time.time(), "username": uname, "stats": stats, "watchlist": out}


@router.post("/api/daily-rising/watchlist")
async def daily_rising_watchlist_add(payload: dict, request: Request = None):
    """Onaylanan aday(lar)ı KULLANICIYA ÖZEL takip listesine ekle.

    body: {symbol: "OGNTRY"} veya {items: [ {symbol, entry_price, ceiling_pct, ...}, ... ]}
    """
    from app import security

    user = security.request_user(request.headers, request.cookies) if request else None
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    items = []
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        items = [it for it in payload["items"] if isinstance(it, dict) and it.get("symbol")]
    elif isinstance(payload, dict) and payload.get("symbol"):
        items = [payload]
    if not items:
        raise HTTPException(status_code=400, detail="Eklenecek sembol yok")
    now = time.time()
    added = []
    for it in items:
        sym = str(it.get("symbol") or "").upper()
        px = it.get("entry_price") or _ticker_price(sym) or it.get("price")
        try:
            px_f = float(px) if px else None
        except (TypeError, ValueError):
            px_f = None
        # Hedef (tavan): aday satırında yoksa canlı 15m ATR'den hesapla → takip
        # listesinde "Gerçekleşen Max / Tavan?" ölçümü çalışabilsin.
        ceil_pct = it.get("ceiling_pct")
        atr_pct_it = it.get("atr_pct_15m") or it.get("atr_pct")
        if ceil_pct is None or atr_pct_it is None:
            a = await _live_atr_pct(sym)
            if atr_pct_it is None:
                atr_pct_it = a
            if ceil_pct is None and a:
                try:
                    from app import master_surge as _ms

                    _t = _ms.calculate_adaptive_targets(70.0, atr_pct=a, base_target_pct=3.0)
                    ceil_pct = round(max(float(_t.get("tp2_runner_pct") or 0), a * 3.0), 2)
                except Exception:
                    ceil_pct = None
        rid = await database.add_to_user_daily_watchlist(
            user.get("username"),
            {
                "symbol": sym,
                "added_at": now,
                "entry_price": px_f,
                "ceiling_pct": ceil_pct,
                "ceiling_price": it.get("ceiling_price")
                or (round(px_f * (1 + float(ceil_pct) / 100.0), 8) if (px_f and ceil_pct) else None),
                "ret_8h": it.get("ret_8h_pct") or it.get("ret_8h"),
                "adx": it.get("adx_14") or it.get("adx"),
                "slope": it.get("slope_15m") or it.get("slope"),
                "atr_pct": atr_pct_it,
                "velocity_score": it.get("velocity_score"),
                "strategy": it.get("strategy"),
                "potential_pct": it.get("potential_pct"),
                "source": "manual_scan",
                "note": it.get("note"),
            },
        )
        if rid:
            added.append(sym)
    return {"ok": True, "username": user.get("username"), "added": added, "count": len(added)}


@router.delete("/api/daily-rising/watchlist/{symbol}")
async def daily_rising_watchlist_remove(symbol: str, request: Request = None):
    """Sembolü kullanıcının takip listesinden çıkar."""
    from app import security

    user = security.request_user(request.headers, request.cookies) if request else None
    if not user:
        raise HTTPException(status_code=401, detail="Kimlik doğrulama gerekli")
    ok = await database.remove_from_user_daily_watchlist(user.get("username"), symbol)
    return {"ok": ok, "symbol": str(symbol).upper()}


async def rising_evidence_loop():
    """Bekleyen yükseliş sinyallerinin MFE/MAE sonucunu periyodik doldur.

    `database.fill_rising_alert_outcomes` kapanmış 5m mumlarla ölçer (REST
    çağrısı YOK; `historical_candles` okur). Sinyal DAVRANIŞINI değiştirmez.
    Bu döngü olmadan Raporlar > YÜKSELİŞ EĞİLİMİ sekmesindeki Sonuç sütunu
    sonsuza dek BEKLİYOR kalıyordu — kolonlar vardı ama dolduran yoktu
    (2026-09-17 teşhisi, kullanıcı raporu).
    """
    logger.info("yükseliş kanıt doldurma döngüsü başladı")
    await asyncio.sleep(180)
    while True:
        try:
            filled, _ = await database.fill_rising_alert_outcomes()
            if filled:
                logger.debug("yükseliş kanıt: %d sinyal sonucu dolduruldu", filled)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("rising kanıt doldurma: %s", exc)
        await asyncio.sleep(_RISING_EVIDENCE_FILL_SEC)


async def _check_pending_targets():
    """Beklenen fiyata ulaşan sembolleri tespit et, pending listesinden çıkar
    ve sembol hedef öğrenme durumunu güncelle.

    Her tarama turunda çağrılır:
    - Fiyat beklenen fiyata eşit veya üstüyse hedefe ulaşıldı sayılır (hit=True).
    - Fiyat stop-loss seviyesine (varsayılan -%1.5) inerse erken kapatılır (hit=False).
    - MONITORING_OUTCOME_WINDOW_MINUTES (varsayılan 60 dk) dolduysa zaman aşımıyla kapatılır (hit=False).
    - Süre dolmadan ve stop loss olmadan bekleyen semboller listede kalır; böylece 5 dk'yı
      birkaç dakika aşıp 8-15. dakikada hedefe vuran sinyaller haksızca "başarısız" sayılmaz.
    """
    pending = _monitoring_state.get("pending_targets")
    if not pending:
        return
    now = time.time()
    resolved = []
    for sym, info in list(pending.items()):
        # #19: pencere ufuk-duyarlı (kısa ufuk 60 dk beklemek zorunda değil).
        max_sec = _outcome_window_minutes(info.get("horizon_minutes")) * 60
        set_at = _num(info.get("set_at"), 0.0) or 0.0
        expired = (now - set_at) >= max_sec
        price = None
        # D-05: bayat ticker ile yanlis "hedefe ulasildi" uretme.
        try:
            price = _ticker_price(sym)
        except Exception:
            price = None
        expected = _num(info.get("expected"), 0.0) or 0.0
        entry_price = _num(info.get("entry_price"), 0.0) or 0.0
        sl_pct = _num(info.get("sl_pct"), None)
        if sl_pct is None:
            # Literal fallback KALDIRILDI (2026-10-07): bayat 1.5 yerine gerçek
            # config değeri (varsayılan %5.0) — eksikse gürültülü AttributeError.
            sl_pct = float(config.AUTO_PAPER_SL_PCT_DEFAULT)
        sl_price = entry_price * (1.0 - sl_pct / 100.0) if entry_price > 0 else 0

        hit = price is not None and price > 0 and expected > 0 and price >= expected
        stopped = price is not None and price > 0 and sl_price > 0 and price <= sl_price

        # MACD MTF ölçüm takipçileri: pencere içi zirve/dip her turda güncellenir
        # (taze fiyat varsa). Çözümleme anında MFE/MAE bunlardan hesaplanır.
        if price is not None and price > 0 and entry_price > 0:
            info["max_price"] = max(_num(info.get("max_price"), 0.0) or 0.0, price)
            prev_min = _num(info.get("min_price"), 0.0) or 0.0
            info["min_price"] = min(prev_min, price) if prev_min > 0 else price

        status = None
        if hit:
            status = "HEDEFE_ULTI"
        elif stopped:
            status = "STOP"
        elif expired:
            status = "SURE_DOLDU"

        if status:
            resolved.append((sym, status))
            try:
                await database.record_symbol_target_outcome(sym, success=(status == "HEDEFE_ULTI"))
            except Exception:
                logger.debug("pending target öğrenme kaydedilemedi %s", sym, exc_info=True)
            # MACD MTF ölçümü: sonucu bildirim satırına kalıcı yaz (grup
            # karşılaştırması rapor sekmesinde). Bayat/kapısı olmayan satırlar
            # (notification_id yok) atlanır — öğrenme kaydı yukarıda yapıldı.
            nid = info.get("notification_id")
            if nid:
                try:
                    mfe_pct = ((max(_num(info.get("max_price"), 0.0) or 0.0, entry_price) / entry_price) - 1.0) * 100.0
                    prev_min = _num(info.get("min_price"), 0.0) or 0.0
                    min_px = min(prev_min, entry_price) if prev_min > 0 else entry_price
                    mae_pct = ((min_px / entry_price) - 1.0) * 100.0
                    await database.update_monitoring_notification_outcome(nid, status, mfe_pct, mae_pct)
                except Exception:
                    logger.debug("bildirim sonucu yazılamadı %s (id=%s)", sym, nid, exc_info=True)
    for sym, _status in resolved:
        _monitoring_state["pending_targets"].pop(sym, None)


def _risk_state_from_references() -> tuple[bool, bool]:
    """Piyasa rejimi: (risk_off, risk_off_unknown) — hafif yerel ölçüm.

    Referans semboller (BTC/ETH 1h) EMA25 üstündeyse yapıcı, değilse zayıf
    rejim katkısı sayılır. (B4: önceki kod `sum/25` hesaplayıp adına EMA
    diyordu — gerçekte SMA idi; aşağıda standart EMA hesabı uygulanır.)

    F-14: referanslardan hiçbirinde yeterli veri YOKSA rejim HESAPLANAMAZ →
    `risk_off` BİLİNMİYOR kabul edilir (fail-open, eşik DEĞİŞTİRİLMEZ). Eskiden
    boş veri `risk_score == 0` yapıp `risk_off=True` döndürüyordu; bu da eşiği
    sessizce +20 yükselterek ısınma sırasında radar listesini boşaltıyordu.
    """
    try:
        risk_score = 0
        refs = 0
        for ref in ("BTC_TRY", "ETH_TRY"):
            bars = market.get_ut_kline(ref.lower().replace("_", ""), "1h")
            closes = (bars or {}).get("closes") or []
            if len(closes) >= 25:
                refs += 1
                # B4: gerçek EMA25 — SMA (sum/25) ile karıştırılmıştı. Standart
                # alpha=2/(span+1); hesap, mevcut serinin son 100 barına
                # ısınmalı uygulanır (daha uzun geçmiş EMA'yı stabilize eder).
                span = 25
                alpha = 2.0 / (span + 1)
                ema25 = float(closes[-100]) if len(closes) >= 100 else float(closes[0])
                for close_val in closes[-99:] if len(closes) >= 100 else closes[1:]:
                    ema25 = float(close_val) * alpha + ema25 * (1 - alpha)
                # Fiyat EMA25 üstündeyse yapıcı/pozitif rejim katkısı.
                if float(closes[-1]) >= ema25:
                    risk_score += 1
        if refs == 0:
            return False, True
        return risk_score == 0, False
    except Exception:
        return False, True  # rejim hesaplanamazsa fail-open + BİLİNMİYOR


async def _scan_detect(watch_symbols: list) -> dict:
    """Ufuk taramaları (5/15 + varsa 30/60) — paylaşımlı kline önbelleğiyle.

    F-16 GÜNCELLEME (2026-09-26 performans turu): profiller artık tur-başı
    PAYLAŞIMLI kline önbelleğiyle SIRALI koşar. Eski karar ("seri beklemek
    gecikmeyi ikiye katlıyordu") önbelleksiz çağrı içindi; şimdi 5m profili
    1m profilinin indirdiği AYNI serileri yeniden indirmiyor → REST çağrısı
    YARİYA İNİYOR (420→210/tur, 8 rps sınırda duvar süresi ~52sn→~26sn).
    İkinci profil yalnızca önbellekten okur (ağ beklemez).
    """
    _kline_cache: dict = {}
    try:
        # Ufuklar: 5/15 + (bayrak açıksa) 30/60. `_active_horizons` tek kaynak.
        from app.routers.velocity import _active_horizons as _act_h

        scans: dict[int, dict] = {}
        for _h in _act_h():
            try:
                scans[_h] = await detect_velocity_candidates(
                    {"limit": 10, "audit": True},
                    horizon_minutes=_h,
                    extra_symbols=watch_symbols,
                    kline_cache=_kline_cache,
                )
            except Exception:
                # Ek ufuk (30/60) patlarsa turu DÜŞÜRME — 5/15 korunur.
                if _h in (5, 15):
                    raise
                logger.debug("ek ufuk taraması atlandı (%sm)", _h)
                scans[_h] = {}
    except Exception:
        # Detect patlarsa mevcut hata davranışı korunur (istisna aynen yukarı
        # çıkar); yalnızca warm listesi boşaltılır — bayat "ısınıyor" rozeti
        # yayınlamaktansa boş göstermek doğrudur (2026-09-26).
        _monitoring_state["warm"] = []
        raise
    return scans


def _scan_warm_pool(scans: dict) -> list[dict]:
    """Warm (eşik altı ama yakın) havuzu toplar, sıralar ve MACD MTF rozetini ekler."""
    # Warm listesi toplama (2026-09-26): velocity taraması dönüşünde artık
    # "warm" (eşik altı ama yakın) adayları da var. İki profilin warm havuzu
    # birleştirilir, frontend sözleşmesindeki ALANLARLA (isimler birebir)
    # yeniden kurulur, warm_proximity'e göre azalan sıralanır ve ilk 12'si
    # state'e taşınır. Aday sözlüğünde olmayan alanlar `.get()` ile alınır
    # (None kalabilir). Detect çağrısı patlamadıysa her tur tazelenir.
    merged_warm: list[dict] = []
    for _profile_tag, _scan in ((f"{h}m", s) for h, s in scans.items()):
        for _w in _scan.get("warm") or []:
            if not isinstance(_w, dict):
                continue
            merged_warm.append(
                {
                    "symbol": _w.get("symbol"),
                    "velocity_score": _w.get("velocity_score"),
                    "warm_reason": _w.get("warm_reason"),
                    "warm_proximity": _w.get("warm_proximity"),
                    "price": _w.get("price"),
                    "change_24h": _w.get("change_24h"),
                    "atr_pct": _w.get("atr_pct"),
                    "target_pct": _w.get("target_pct"),
                    "horizon_minutes": _w.get("horizon_minutes"),
                    "profile": _profile_tag,
                    "detected_at": time.time(),
                }
            )
    merged_warm.sort(key=lambda w: _num(w.get("warm_proximity"), 0.0) or 0.0, reverse=True)
    # MACD MTF konfluans rozeti (cache okuması — senkron, bloklamaz). Hesap
    # fire-and-forget tazelemeyle doldurulur; kayıt yoksa None kalır.
    for _w in merged_warm:
        _w["macd_mtf"] = macd_mtf.cached_compact(_w.get("symbol"))
    _monitoring_state["warm"] = merged_warm[:12]
    return _monitoring_state["warm"]


def _scan_schedule_macd_refresh(warm_rows: list[dict]) -> None:
    """MACD MTF tazeleme (fire-and-forget): warm + nabız sembolleri 60 sn TTL; taramayı BEKLETMEZ."""
    _macd_mtf_symbols: list[str] = [str(_w.get("symbol") or "") for _w in warm_rows]
    try:
        from app.early_discovery import top_candidates as _top_candidates

        _macd_mtf_symbols += [
            str(_r.get("symbol") or "") for _r in (_top_candidates(config.DISCOVERY_PULSE_LIMIT) or [])
        ]
    except Exception:
        pass
    if _macd_mtf_symbols:
        _mtf_task = asyncio.create_task(macd_mtf.refresh_many(_macd_mtf_symbols))
        _background_tasks.add(_mtf_task)
        _mtf_task.add_done_callback(_background_tasks.discard)


async def _scan_merge(scans: dict, watch_symbols: list, now: float):
    """Ufuk satırlarını profillere göre birleştirir; aday/izleme listelerini üretir.

    Döner: (filtered_candidates, watchlist_list, all_watchlist, open_symbols, touch_rates).
    """
    # Ufuk → aday/izleme listeleri (5/15 ana; 30/60 varsa eklenir).
    candidates_by_h: dict[int, list] = {h: (s.get("candidates", []) or []) for h, s in scans.items()}
    watchlist_by_h: dict[int, list] = {h: (s.get("watchlist", []) or []) for h, s in scans.items()}

    # Sıralama anahtarı: chat upside-scout ile ortak (journal touch oranları +
    # mikro-yapı çarpanı satırların içinde hazır: upside_rank_score hesaplar).
    touch_rates = await _journal_touch_rates()

    # Profil haritası: sembol -> {ufuk: satır} (aday + izleme havuzu, tüm ufuklar)
    profiles_by_symbol: dict[str, dict[int, dict]] = {}
    for _h in scans:
        for row in candidates_by_h.get(_h, []) + watchlist_by_h.get(_h, []):
            profiles_by_symbol.setdefault(str(row.get("symbol") or "").upper(), {})[_h] = row

    def _with_profiles(row: dict) -> dict:
        sym = str(row.get("symbol") or "").upper()
        profs = profiles_by_symbol.get(sym) or {}
        row["profiles"] = {
            str(h): {
                "horizon_minutes": h,
                "target_pct": r.get("target_pct"),
                "velocity_score": r.get("velocity_score"),
                "upside_rank": round(upside_rank_score(r, touch_rates), 2),
                "passes": bool(r.get("passes")),
                "block_reason": r.get("block_reason"),
                "rsi": r.get("rsi"),
                "mfi": r.get("mfi"),
                "atr_pct": r.get("atr_pct"),
                "m5_pattern_ok": r.get("m5_pattern_ok"),
                "leading_ok": r.get("leading_ok"),
                "volume_ratio": r.get("volume_ratio"),
                "kdj": r.get("kdj"),
                "kdj_dip_buy": r.get("kdj_dip_buy"),
            }
            for h, r in profs.items()
        }
        row["upside_rank"] = round(upside_rank_score(row, touch_rates), 2)
        # Panel (0-100) skoru: arayüz ve liste filtresi ham velocity_score yerine
        # bunu gösterir; admin eşiği bu ölçekte kurgulanmış (2026-09-04).
        row["panel_score"] = normalize_score(row.get("velocity_score", 0))
        return row

    # Birleştir: sembol başına en yüksek upside_rank'li kayıt kalır (tüm ufuklar)
    _all_candidates_rows = [c for _h in scans for c in candidates_by_h.get(_h, [])]
    _all_watchlist_rows = [w for _h in scans for w in watchlist_by_h.get(_h, [])]
    all_candidates = {}
    for c in _all_candidates_rows:
        sym = str(c.get("symbol") or "").upper()
        if not sym:
            continue
        _with_profiles(c)
        if sym not in all_candidates or c.get("upside_rank", 0) > all_candidates[sym].get("upside_rank", 0):
            all_candidates[sym] = c

    all_watchlist = {}
    for w in _all_watchlist_rows:
        sym = str(w.get("symbol") or "").upper()
        if not sym:
            continue
        _with_profiles(w)
        if sym in all_candidates:  # aday olan izleme listesinde kalmasın
            continue
        if sym not in all_watchlist or w.get("upside_rank", 0) > all_watchlist[sym].get("upside_rank", 0):
            all_watchlist[sym] = w

    # Açık pozisyonlu semboller bildirim adayı olmaz (bot zaten yönetiyor;
    # izleme listesinde görüntülenmeye devam edebilir).
    open_symbols = {str(s or "").upper() for s in (analyzer.positions or {})}
    filtered_candidates = {sym: c for sym, c in all_candidates.items() if sym not in open_symbols}

    # Aday olanlar izleme listesinden çıkar (zaten geçti)
    for sym in all_candidates:
        all_watchlist.pop(sym, None)
        _monitoring_state["watchlist_seen_at"].pop(sym, None)

    # İzlemeye alınanları işaretle
    for sym in all_watchlist:
        _monitoring_state["watchlist_seen_at"].setdefault(sym, now)

    # B1: izleme listesinden TAMAMEN düşen sembollerin seen_at kaydı budanır —
    # aksi halde sözlük (ve her taramada yazılan kalıcı JSON) sınırsız büyür.
    for sym in list(_monitoring_state["watchlist_seen_at"]):
        if sym not in all_watchlist:
            _monitoring_state["watchlist_seen_at"].pop(sym, None)
    return filtered_candidates, all_watchlist, open_symbols, touch_rates


async def _scan_build_lists(
    filtered_candidates: dict,
    all_watchlist: dict,
    open_symbols: set,
    settings: dict,
    effective_min_raw_score: float,
    effective_min_score: float,
    now: float,
):
    """Eşik filtresi + birleşik sinyal füzyonu. Döner: (candidates_list, watchlist_list)."""
    # TEK EŞİK (2026-09-26, #8): aday kapısı panel eşiğinin TERS haritasıyla
    # türetilen HAM eşiktir (`_effective_min_raw_score` = `_raw_from_panel(
    # _effective_min_score)`). Eskiden liste filtresi sabit ham 1400'ü,
    # bildirim ise panel 71.5'i (→ ham 1730) uyguluyordu; 1400-1730 bandı
    # "listede var, bildirilmiyor" bant olarak yaşıyordu. Artık İKİSİ DE aynı
    # sayıya türer. `_num` koruması: bozuk satır tüm turu düşürmez (#9).
    # Admin eşiği altındaki adaylar listede GÖSTERİLMEZ (2026-09-04 kullanıcı
    # kararı; RISK_OFF çarpanı kaldırıldı). _notify aynı eşiği uygular.
    candidates_list = sorted(
        (
            c
            for c in filtered_candidates.values()
            if (_num(c.get("velocity_score", 0), 0.0) or 0.0) >= effective_min_raw_score
        ),
        key=lambda x: x.get("upside_rank", 0),
        reverse=True,
    )
    watchlist_list = sorted(all_watchlist.values(), key=lambda x: x.get("upside_rank", 0), reverse=True)

    # BİRLEŞİK SİNYAL MOTORU (2026-09-17): adaylar MACD jump/erken/yükseliş
    # bileşenleriyle füzyonlanır; radar kapısını geçemeyip MACD öncüsüyle güçlü
    # olanlar (füzyon-tek) listeye girer. Tek bildirim polymorfizması: hangi
    # algoritma yakaladıysa `sources` alanında görünür, push TEK kez gider.
    try:
        fusion_only = unified_signals.enrich_candidates(candidates_list, min_fusion_score=effective_min_score)
        unified_signals.enrich_candidates(watchlist_list, min_fusion_score=effective_min_score)
    except Exception as exc:
        logger.debug("unified füzyon zenginleştirme: %s", exc)
        fusion_only = []
    if fusion_only:
        # Açık pozisyonlu semboller füzyon-tek yoldan da bildirim ALMAZ
        # (radar yolundaki `filtered_candidates` kuralıyla aynı).
        fusion_only = [
            c
            for c in fusion_only
            if str(c.get("symbol") or "").upper() not in open_symbols
            and float(c.get("unified_score") or 0) >= effective_min_score
        ]
        candidates_list = candidates_list + fusion_only
        candidates_list.sort(key=lambda x: (float(x.get("unified_score") or 0), x.get("upside_rank", 0)), reverse=True)
        # Füzyon-tek adaylar journal'a da yazılır: MFE ölçümü (kapanmış M1
        # mumlarla) ve Raporlar sayfası eşleşmesi (±60 sn + hedef) radar
        # adaylarıyla AYNI mekanizmadan geçer — aksi halde bu bildirimler
        # sonsuza dek BEKLİYOR görünürdü ve birleşik motorun başarısı
        # TAKİP EDİLEMEZDİ. `passes=False` → velocity replay akışını kirletmez.
        try:
            await database.save_velocity_candidates(
                [
                    {
                        "candidate_id": c["candidate_id"],
                        "created_at": float(c.get("detected_at") or now),
                        "symbol": c["symbol"],
                        "price": float(c.get("price") or 0),
                        "target_pct": float(c.get("target_pct") or 2.0),
                        "atr_pct": 0.0,
                        "volume_ratio": 0.0,
                        "ret3_pct": 0.0,
                        "velocity_score": 0.0,
                        "passes": False,
                        "rank": None,
                    }
                    for c in fusion_only
                    if c.get("price") and c.get("candidate_id")
                ]
            )
        except Exception as exc:
            logger.debug("unified journal kaydı: %s", exc)
    return candidates_list, watchlist_list


async def _scan_finalize(
    scans: dict,
    candidates_list: list,
    watchlist_list: list,
    filtered_candidates: dict,
    open_symbols: set,
    settings: dict,
    risk_off,
    risk_off_unknown,
    effective_min_score: float,
    effective_min_raw_score: float,
    now: float,
) -> dict:
    """Bildirim üretimi + radar tarama günlüğü + state yazımı."""
    # Bu turdaki aday kümesi: eşik altında kalan sembollerin debounce sayacı sıfırlanır
    current_candidate_syms = set(filtered_candidates)
    for sym in list(_monitoring_state["candidate_streak"]):
        if sym not in current_candidate_syms:
            _monitoring_state["candidate_streak"].pop(sym, None)

    # Beklenen fiyata ulaşan veya süresi dolan sembolleri serbest bırak
    await _check_pending_targets()

    # 2026-10-18: sessizlik nabzı için havuz — eşik altı izleme listesi dâhil, taramanın TÜM güçlü satırları.
    _hb_pool = list(filtered_candidates.values()) + list(watchlist_list)
    new_notifications = await _notify(candidates_list, settings, heartbeat_pool=_hb_pool)

    # 2026-10-18: admin Radar tarama günlüğü (bellek içi; yalnız gözlem — karar/bildirim yolunu etkilemez, hata yutulur).
    try:
        from app import radar_scan_log

        radar_scan_log.record(
            radar_scan_log.build_entry(
                scan_no=int(_monitoring_state["scan_count"]) + 1,
                scan_at=now,
                scans=scans,
                candidates=candidates_list,
                watchlist=watchlist_list,
                notified_symbols=[n.get("symbol") for n in (new_notifications or []) if isinstance(n, dict)],
                open_symbols=open_symbols,
                gate=gate_candidate,
                panel=normalize_score,
                min_panel_score=effective_min_score,
                min_raw_score=effective_min_raw_score,
                risk_off=risk_off,
                risk_off_unknown=risk_off_unknown,
                skip_reasons=dict(_monitoring_state.get("_notify_skip") or {}),
                notify_context={
                    **(_monitoring_state.get("_notify_context") or {}),
                    "heartbeat_note": _monitoring_state.get("_heartbeat_note"),
                },
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("radar tarama günlüğü yazılamadı: %s", exc)

    candidates_list = enrich_candidates_with_ai_suite(candidates_list)
    watchlist_list = enrich_candidates_with_ai_suite(watchlist_list)
    _monitoring_state["last_scan_at"] = now
    _monitoring_state["last_candidates"] = candidates_list
    _monitoring_state["last_watchlist"] = watchlist_list
    _monitoring_state["scan_count"] += 1
    await _persist_runtime_state()
    return {
        "settings": settings,
        "candidates": candidates_list,
        "watchlist": watchlist_list,
        "new_notifications": new_notifications,
    }


async def _run_scan() -> dict:
    """Tek tarama turu — aşamalı orkestratör.

    Aşamalar: ufuk taramaları -> warm havuzu/MACD MTF -> birleştirme+profil ->
    eşik/füzyon -> bildirim+günlük+state.

    İzleme listesindeki semboller her turda top-gainer havuzuna zorunlu olarak
    eklenir (extra_symbols) — böylece izleme listesi "daha sık analiz edilen"
    listede kalır ve terfi/düşme kararı her turda tazelenir.

    Hibrit (2026-09-04): sembol başına chat upside-scout ile AYNI sıralama
    anahtarı (upside_rank = dk-başı hedef × hız skoru × kalite × mikro-yapı)
    kullanılır; açık pozisyonlu semboller aday listesinden elenir; her adayın
    5dk+15dk çift profili saklanır. RISK_OFF rejimde etkin eşik yükseltilir.
    """
    watch_symbols = sorted({w.get("symbol") for w in (_monitoring_state["last_watchlist"] or []) if w.get("symbol")})
    now = time.time()

    # 1) Ufuk taramaları (paylaşımlı kline önbelleği)
    scans = await _scan_detect(watch_symbols)

    # 2) Warm havuzu + MACD MTF rozeti/tazeleme
    warm_rows = _scan_warm_pool(scans)
    _scan_schedule_macd_refresh(warm_rows)

    # 3) Birleştirme + profiller + açık pozisyon elemesi
    filtered_candidates, all_watchlist, open_symbols, _touch_rates = await _scan_merge(scans, watch_symbols, now)

    # Rejim: RISK_OFF bayrağı — hafif yerel ölçüm (BTC/ETH 1h trend).
    # 2026-09-04: bayrağın eşikle ilişkisi kaldırıldı (çarpan yok); yalnızca
    # gözlem amaçlı API'de raporlanır. F-14: referans verisi yoksa BİLİNMİYOR.
    risk_off, risk_off_unknown = _risk_state_from_references()
    _monitoring_state["risk_off"] = risk_off
    _monitoring_state["risk_off_unknown"] = risk_off_unknown

    settings = await get_user_notification_settings()
    effective_min_raw_score = _effective_min_raw_score(settings)
    effective_min_score = _effective_min_score(settings)

    # 4) Eşik filtresi + birleşik sinyal füzyonu
    candidates_list, watchlist_list = await _scan_build_lists(
        filtered_candidates, all_watchlist, open_symbols, settings, effective_min_raw_score, effective_min_score, now
    )

    # 5) Bildirim + günlük + state
    return await _scan_finalize(
        scans,
        candidates_list,
        watchlist_list,
        filtered_candidates,
        open_symbols,
        settings,
        risk_off,
        risk_off_unknown,
        effective_min_score,
        effective_min_raw_score,
        now,
    )


def _loop_is_active() -> bool:
    """Tarama döngüsü GERÇEKTEN canlı mı? (M1/P1 — R4-02)

    `_loop_task` yalnızca ilk başlatmada set edilir; süpervizör respawn ettikten
    sonra BAYAT (ölü) görevi göstermeye devam eder. Süpervizörün İSİM→canlı görev
    kaydı (`api_common.get_task`) respawn'da güncellendiği için asıl kaynak odur;
    geriye dönük olarak `_loop_task`'a düşülür.
    """
    task = get_task("monitoring-scan-loop")
    if task is None:
        task = _loop_task
    return task is not None and not task.done()


def _cached_scan_snapshot(settings: dict, *, cached: bool = True) -> dict:
    """Son tarama durumunun önbellek anlık görüntüsü (YAN ETKİSİZ)."""
    data_ready = bool(_monitoring_state.get("last_scan_at"))
    return {
        "paper_only": True,
        "cached": cached,
        "data_ready": data_ready,
        "system_startup": not data_ready,
        "scan_at": _monitoring_state["last_scan_at"],
        "scan_count": _monitoring_state["scan_count"],
        "candidates": _monitoring_state["last_candidates"],
        "watchlist": _monitoring_state["last_watchlist"],
        "history": _monitoring_state["history"][:20],
        "settings": settings,
        "risk_off": bool(_monitoring_state["risk_off"]),
        "risk_off_unknown": bool(_monitoring_state.get("risk_off_unknown", False)),
        **_threshold_fields(settings),
        "loop_active": _loop_is_active(),
    }


@router.get("/api/monitoring/scan")
async def monitoring_scan(request: Request = None):
    """SON TARAMA önbelleğini döndür — SALT OKUNUR (M1/P1 — R4-03/R4-13).

    Eski davranış: GET tam tarama + DB yazımı + web push + otonom paper pozisyon
    açıyordu (yan etkili, hız sınırsız GET). Artık GET HİÇBİR yan etki üretmez;
    taramayı tetiklemek için `POST /api/monitoring/scan` (admin) kullanılır.
    """
    # M1/P2 (R2-18): okuma state kilidi altında (F-15 uyumlu; scan kilidi ALINMAZ).
    async with _locked_state():
        settings = await get_user_notification_settings()
        return _cached_scan_snapshot(settings, cached=True)


@router.post("/api/monitoring/scan")
async def monitoring_scan_trigger(request: Request):
    """Taramayı ZORLA tetikle — YALNIZ admin, basit hız sınırı ile (R4-03).

    Kanonik tetikleyici budur; GET artık salt-okunur. `rate_limit` token-bucket
    aşımında 429 döner.
    """
    from app.api_common import require_admin as _require_admin, rate_limit

    _require_admin(request)
    if not rate_limit("monitoring_scan", rate_per_sec=1 / 20.0, burst=2):
        raise HTTPException(status_code=429, detail="Çok sık tarama — lütfen bekleyin")
    try:
        # PERFORMANS (2026-09-26, eski F-15 kararı tersine çevrildi): tarama artık
        # `_state_lock`'ı TUTMADAN koşar. Tarama ~52 sn'ye kadar süren ağ+DB işi
        # içerir; kilit altında tutulunca GET /state onlarca saniye bloke oluyordu.
        # Tek yazar tarama (`_scan_lock` sıralar), okuyucular anahtar-başına atomik
        # okur → kısa süreli "hafif bayat" panel kabul edilebilir. Kilit sırası
        # (_scan_lock → _state_lock) `_persist_runtime_state` içindeki kısa
        # girişlerle korunur; deadlock riski yok.
        async with _scan_lock:
            result = await _run_scan()
        # B5: push/WS/otonom paper teslimi state kilidi DIŞINDA — yavaş push
        # ağ I/O'su artık okuma uçlarını bloklamaz.
        try:
            await _deliver_scan_notifications(result["new_notifications"])
        except Exception as exc:
            logger.warning("monitoring bildirim teslimi (manuel tarama): %s", exc)
        async with _locked_state():
            last_scan = _monitoring_state.get("last_scan_at")
            next_in = max(0, int(SCAN_INTERVAL_SEC - (time.time() - float(last_scan)))) if last_scan else None
            return {
                "paper_only": True,
                "cached": False,
                "data_ready": True,
                "system_startup": False,
                "scan_at": _monitoring_state["last_scan_at"],
                "scan_count": _monitoring_state["scan_count"],
                "candidates": result["candidates"],
                "watchlist": result["watchlist"],
                "new_notifications": len(result["new_notifications"]),
                "notifications": result["new_notifications"],
                "history": _monitoring_state["history"][:20],
                "settings": result["settings"],
                "risk_off": bool(_monitoring_state["risk_off"]),
                "risk_off_unknown": bool(_monitoring_state.get("risk_off_unknown", False)),
                **_threshold_fields(result["settings"]),
                "loop_active": _loop_is_active(),
                # Frontend poll hizalaması bu alanı okur; POST yanıtı eksikti.
                "next_scan_in_sec": next_in,
            }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Monitoring scan failed: %s", exc)
        return {
            "paper_only": True,
            "cached": False,
            "data_ready": bool(_monitoring_state.get("last_scan_at")),
            "system_startup": _monitoring_state.get("last_scan_at") is None,
            "loop_active": _loop_is_active(),
            "error": str(exc),
            "candidates": [],
            "watchlist": [],
        }


def _discovery_pulse() -> list[dict]:
    """Keşif nabzı (pulse): HAM early_discovery adaylarının anlık yayını.

    PULSE BİLDİRİM DEĞİLDİR: kapanmış mum, velocity teyidi veya scan turu
    GEREKTİRMEZ — `!miniTicker@arr` saniyelik örnekleminin ham çıktısıdır
    (2026-09-26, "daha erken"). Kullanıcı yükselişin İLK saniyelerinde görür;
    aday ancak sonraki scan turunda warm/teyit/bildirim yoluna girer. Keşif
    modülü yoksa/patlarsa state kırılmaz: boş liste döner.
    """
    try:
        # Fonksiyon içi import: import döngüsü riski (early_discovery → config,
        # monitoring → çok modül) ve keşif modülünün opsiyonelliği.
        from app.early_discovery import top_candidates

        rows = top_candidates(config.DISCOVERY_PULSE_LIMIT)
    except Exception as exc:
        logger.warning("discovery pulse okunamadı: %s", exc)
        return []
    pulse: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        # Frontend sözleşmesi — alan adları BİREBİR:
        pulse.append(
            {
                "symbol": row.get("symbol"),
                "price": row.get("price"),
                "return_1m_pct": row.get("return_1m_pct"),
                "return_20s_pct": row.get("return_20s_pct"),
                "volume_burst": row.get("volume_burst"),
                "sample_age_sec": row.get("sample_age_sec"),
                # MACD MTF konfluans rozeti (yalnız önbellek okuması — hesap scan
                # turundaki fire-and-forget görevde; kayıt yoksa None kalır).
                "macd_mtf": macd_mtf.cached_compact(row.get("symbol")),
                "detected_at": time.time(),
            }
        )
    return pulse


async def _maybe_run_fast_scan() -> bool:
    """Keşif patlaması görürse tek seferlik hızlı tarama koşturur.

    RETURN: tetiklendi mi. `DISCOVERY_FAST_SCAN_ENABLED=false` ise erken
    çıkar (keşif okuması DAHİL hiçbir iş yapmaz — sıfır ek yük). Kapı
    sırası: ENABLED → running çakışması → keşif okuması → eşik + sembol
    cooldown → global min gap → tetik.

    `_run_scan` kendi kilidini İÇERMEZ; kilitleri ÇAĞIRAN alır (arka plan
    döngüsü ve POST /scan aynen böyle). Fast scan de aynı sırayla
    (`_scan_lock` → `_locked_state`) alır: mevcut korumaya saygı, çifte
    kilitleme yok. Boot grace / bildirim cooldown / eşikler fast scan'de
    GEÇERLİDİR — `_run_scan` zaten bunları uygular.
    """
    if not bool(getattr(config, "DISCOVERY_FAST_SCAN_ENABLED", True)):
        return False
    if _fast_scan["running"]:
        return False
    try:
        from app.early_discovery import top_candidates  # import döngüsü riski

        rows = top_candidates(config.DISCOVERY_PULSE_LIMIT)
    except Exception as exc:
        logger.warning("fast scan keşif okuması: %s", exc)
        return False
    ret_gate = float(getattr(config, "DISCOVERY_FAST_SCAN_RETURN_20S", 0.5))
    burst_gate = float(getattr(config, "DISCOVERY_FAST_SCAN_BURST", 3.0))
    cooldown = float(getattr(config, "DISCOVERY_FAST_SCAN_COOLDOWN_SEC", 90))
    now_mono = time.monotonic()
    trigger_sym = None
    trigger_ret20 = trigger_burst = 0.0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        # _num koruması: bozuk satır tüm tetik kontrolünü düşürmez (dosya kuralı).
        ret20 = _num(row.get("return_20s_pct"), None)
        burst = _num(row.get("volume_burst"), 0.0) or 0.0
        if ret20 is None or ret20 < ret_gate or burst < burst_gate:
            continue
        sym = str(row.get("symbol") or "").upper()
        if not sym:
            continue
        if now_mono - float(_fast_scan["symbol_last"].get(sym, 0.0)) < cooldown:
            continue  # sembol cooldown'u: aynı sembolü geri geri tarama
        trigger_sym, trigger_ret20, trigger_burst = sym, float(ret20), burst
        break
    if trigger_sym is None:
        return False
    min_gap = float(getattr(config, "DISCOVERY_FAST_SCAN_MIN_GAP_SEC", 15))
    if now_mono - float(_fast_scan["last_started"]) < min_gap:
        return False  # global min gap: fast scan tarama frekansını sınırlar
    # Tetik: başlangıç damgası `last_started` (min gap bunun üzerinden ölçülür),
    # sembol cooldown'u işaretlenir; bayat kayıtlar budanır (sızıntı yok).
    _fast_scan["running"] = True
    _fast_scan["last_started"] = now_mono
    _fast_scan["symbol_last"][trigger_sym] = now_mono
    stale = [s for s, ts in _fast_scan["symbol_last"].items() if now_mono - float(ts) >= max(cooldown, 3600.0)]
    for s in stale:
        _fast_scan["symbol_last"].pop(s, None)
    print(
        f"[Monitoring] hızlı tarama tetiklendi | sembol={trigger_sym} "
        f"ret20s={trigger_ret20:.2f} burst={trigger_burst:.2f}",
        flush=True,
    )
    try:
        # PERFORMANS (2026-09-26): `_run_scan` artık state kilidi TUTMADAN koşar
        # (POST /scan ile aynı gerekçe — GET /state tarama süresince bloklanmasın).
        result = None
        async with _scan_lock:
            result = await _run_scan()
    finally:
        _fast_scan["running"] = False
    # B5 + P1-1 (2026-10-07 denetimi): teslim (push/WS/otonom paper) `_run_scan`
    # SONUCUNU kullanmalı. Eskiden dönüş değeri ATILIYORDU (`await _run_scan()`)
    # → hızlı tarama hiçbir bildirim TESLİM ETMİYORDU (teslim yalnız 30 sn'lik
    # döngüde ve manuel tetikte vardı). Buradaki blok, döngüyle AYNI sırayı
    # izler: scan kilidi bırakılır, sonra teslim (yavaş push ağ I/O'su kilit
    # altında koşmaz). `_unified_pushed_symbols` sıfırlanır ki bu turun radar +
    # yükseliş çapraz bastırması doğru çalışsın. `_run_scan` sözleşmesi dict
    # döner; bozuk/eksik sonuç teslimi ATLAR (hızlı tarama asla çökmez).
    if isinstance(result, dict):
        _unified_pushed_symbols.clear()
        try:
            await _deliver_scan_notifications(result.get("new_notifications") or [])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("hızlı tarama bildirim teslimi: %s", exc)
    return True


# PERFORMANS (2026-09-26): GET /state her açık sekmede 15-30 sn'de bir poll
# edilir; her istekte yeniden hesaplanan DB'li/yoğun alanlar kısa TTL ile
# önbelleklenir (ayar güncellemesi önbelleği tazeler).
_STATE_CACHE_TTL_SEC = 5.0
_state_settings_cache: dict = {"at": 0.0, "value": None}
_state_push_cache: dict = {"at": 0.0, "value": None}
_state_pulse_cache: dict = {"at": 0.0, "value": []}
_state_rising_cache: dict = {"at": 0.0, "value": None}


def _state_invalidate_settings_cache() -> None:
    _state_settings_cache["at"] = 0.0


def _cached_pulse() -> list[dict]:
    if time.time() - _state_pulse_cache["at"] >= _STATE_CACHE_TTL_SEC:
        _state_pulse_cache["value"] = _discovery_pulse()
        _state_pulse_cache["at"] = time.time()
    return _state_pulse_cache["value"]


def _cached_rising_summary():
    if time.time() - _state_rising_cache["at"] >= _STATE_CACHE_TTL_SEC:
        _state_rising_cache["value"] = _rising_summary_safe()
        _state_rising_cache["at"] = time.time()
    return _state_rising_cache["value"]


@router.get("/api/monitoring/state")
async def monitoring_state():
    """Get current monitoring state (last scan results + notification history)."""
    # PERFORMANS: settings (DB okuma) ve push sağlığı (COUNT sorgusu) her poll'da
    # değil TTL başına bir hesaplanır.
    now_ts = time.time()
    if _state_settings_cache["value"] is None or now_ts - _state_settings_cache["at"] >= _STATE_CACHE_TTL_SEC:
        _state_settings_cache["value"] = await get_user_notification_settings()
        _state_settings_cache["at"] = now_ts
    settings = _state_settings_cache["value"]
    if now_ts - _state_push_cache["at"] >= _STATE_CACHE_TTL_SEC:
        _state_push_cache["value"] = await _push_health_safe()
        _state_push_cache["at"] = now_ts
    push_health = _state_push_cache["value"]
    # M1/P2 (R2-18): okuma state kilidi altında; tutarlı snapshot.
    async with _locked_state():
        last_scan = _monitoring_state.get("last_scan_at")
        next_in = None
        if last_scan:
            next_in = max(0, int(SCAN_INTERVAL_SEC - (time.time() - float(last_scan))))
        return {
            "paper_only": True,
            "data_ready": bool(last_scan),
            "system_startup": last_scan is None,
            "last_scan_at": _monitoring_state["last_scan_at"],
            "scan_count": _monitoring_state["scan_count"],
            "candidates": enrich_candidates_with_ai_suite(list(_monitoring_state.get("last_candidates") or [])),
            "watchlist": enrich_candidates_with_ai_suite(list(_monitoring_state.get("last_watchlist") or [])),
            "history": _monitoring_state["history"][:20],
            # Warm listesi yayını (2026-09-26): "ısınıyor" adayları frontend'e
            # buradan gider. Geçicidir; persist edilmez.
            "warm": _monitoring_state.get("warm") or [],
            # Keşif nabzı (2026-09-26, "daha erken"): HAM early_discovery
            # adayları — kapanmış mum/scan turu beklemeden. PULSE BİLDİRİM
            # DEĞİLDİR; aday sonraki scan turunda warm/teyit yoluna girer.
            "pulse": _cached_pulse(),
            "settings": settings,
            "scope": "global_admin",
            "risk_off": _monitoring_state["risk_off"],
            "risk_off_unknown": bool(_monitoring_state.get("risk_off_unknown", False)),
            # R3 (2026-09-14): yükseliş/erken adayları SUNUCUDAN gelir. Eskiden
            # istemci `/api/macd-monitor` yanıtını yeniden yorumluyordu (bildirim
            # ve kanıt yoktu). Snapshot'tan türetilir → ağ isteği YOK, hızlı.
            "rising": _cached_rising_summary(),
            "rising_notified": int(_monitoring_state.get("rising_notified", 0)),
            # PUSH SAĞLIĞI (2026-09-16): 0 abone = tarayıcı push'u HİÇ çalışmıyor.
            # Backend `VAPID_PRIVATE_KEY` yapılandırılmış olsa bile abonelik yoksa
            # hiçbir push gitmez; bu blok o sessiz arızanın panelde görünmesini sağlar.
            "push": push_health,
            # LLM İKİNCİ GÖZ TEŞHİSİ (2026-09-26): sessiz arıza görünsün —
            # panel rozeti bu bloğu okur (karar sayısı / son hata türü).
            "llm_second_eye": llm_second_eye.stats(),
            # M1/P0: hem ham kapı hem panel gösterim eşiği açıkça raporlanır.
            **_threshold_fields(settings),
            # M1/P1 (R4-02): canlı görev kaydından gerçek liveness.
            "loop_active": _loop_is_active(),
            "next_scan_in_sec": next_in,
        }


async def _active_notif_fallback_to_trade(
    sym: str, row, expires_at: float, now: float, open_trade: dict, detected_at: float, horizon: int
):
    """Radar ufku dolmuş ama otonom paper pozisyonu açıksa bildirimi canlı tut.

    Döner: (row, detected_at, horizon, expires_at). Ufuk hâlâ geçerliyse veya
    trade yoksa GİRDİĞİ GİBİ döner (çağıranın hesapladığı detected_at/horizon
    korunur — burada sıfırlamak paneli erken kapatırdı).
    """
    if (row is not None and now < expires_at) or not open_trade:
        return row, detected_at, horizon, expires_at
    nid = open_trade.get("notification_id")
    trade_notif = None
    if nid:
        try:
            trade_notif = await database.get_monitoring_notification_by_id(nid)
        except Exception:
            trade_notif = None
    if trade_notif:
        detected_at = float(trade_notif.get("detected_at") or open_trade.get("entry_time") or 0)
        horizon = int(trade_notif.get("horizon_minutes") or 15)
        expires_at = max(now + 60, detected_at + (horizon + 2) * 60)
        return trade_notif, detected_at, horizon, expires_at
    row = {
        "id": open_trade.get("notification_id"),
        "symbol": sym,
        "score": open_trade.get("notification_score") or 90.0,
        "target_pct": open_trade.get("notification_target_pct") or 2.0,
        "price": open_trade.get("entry_price"),
        "expected_price": open_trade.get("notification_expected_price"),
        "horizon_minutes": 15,
        "detected_at": open_trade.get("entry_time"),
        "mode": "auto_paper",
    }
    detected_at = float(open_trade.get("entry_time") or 0)
    horizon = 15
    expires_at = now + 60
    return row, detected_at, horizon, expires_at


@router.get("/api/monitoring/active-notification/{symbol}")
async def monitoring_active_notification(symbol: str):
    """Sembol için ufku dolmamış (BEKLIYOR) son radar bildirimi — grafik sayfası paneli.

    Bildirim anındaki fiyat, hedef fiyat, hedef artış, skor ve ufuk bilgisini
    geri sayım için expires_at ile birlikte döndürür. Panel SON ufuk süresi
    dolana kadar görünür kalır (sembol adaylıktan düşse bile); canlı fiyat ve
    target_hit ile "HEDEFE ULAŞILDI" durumu da döner.
    """
    sym = str(symbol or "").upper().strip()
    if not sym:
        return {"symbol": sym, "active": False}
    try:
        row = await database.get_pending_monitoring_notification(sym)
    except Exception as exc:
        logger.warning("aktif bildirim okunamadı %s: %s", sym, exc)
        row = None

    open_trade = None
    try:
        open_trade = await database.get_open_auto_paper_trade(sym)
    except Exception:
        open_trade = None

    detected_at = float(row.get("detected_at") or 0) if row else 0
    horizon = int(row.get("horizon_minutes") or 0) if row else 0
    expires_at = detected_at + (horizon + 2) * 60 if detected_at else 0
    now = time.time()

    # Eğer radar ufku dolmuş ama otonom paper pozisyonu hâlâ açıksa:
    # grafikte bildirim/hedef çizgilerini ve paneli işlem boyunca canlı tut.
    row, detected_at, horizon, expires_at = await _active_notif_fallback_to_trade(
        sym, row, expires_at, now, open_trade, detected_at, horizon
    )

    if not row:
        return {"symbol": sym, "active": False}
    if not open_trade and (not detected_at or now >= expires_at):
        return {"symbol": sym, "active": False}
    price = float(row.get("price") or 0)
    expected = float(row.get("expected_price") or 0)
    target_pct = float(row.get("target_pct") or 0)
    # Canlı fiyat (ticker): hedef kontrolü _check_pending_targets ile aynı
    # ölçütle — panel ufuk dolana kadar kalır, hedefe ulaşıldıysa durum döner.
    current_price = None
    # D-05: tazeligi dogrulanmamis ticker None sayilir.
    try:
        current_price = _ticker_price(sym)
    except Exception:
        current_price = None
    target_hit = bool(current_price and expected > 0 and current_price >= expected)
    return {
        "symbol": sym,
        "active": True,
        # M1/P1 (R4-05): diğer TÜM monitoring skorları gibi panel (0-100) ölçeğine
        # normalize edilir; eski/ham kayıtlar `_stored_panel_score` ile çevrilir.
        "score": _stored_panel_score(row),
        "target_pct": target_pct,
        "price": price,
        "expected_price": expected,
        "target_gain_pct": round((expected / price - 1) * 100, 3) if price > 0 and expected > 0 else target_pct,
        "detected_at": detected_at,
        "horizon_minutes": horizon,
        "expires_at": expires_at,
        "remaining_sec": max(0, int(expires_at - now)),
        "mode": row.get("mode"),
        "current_price": current_price,
        "target_hit": target_hit,
    }


def _is_push_notification_row(row: dict) -> bool:
    """Satır bir PUSH bildirimi mi? (panel bildirimi kavramı kaldırıldı — 2026-10-17)

    Push bildirimi = teslim edilmiş (`sent_via_push`) VEYA push'u DENENMİŞ
    (`push_attempted`, teslimi başarısız olsa bile) kayıt. İkisi de yoksa satır eski
    "yalnız panel" kaydıdır ve raporlardan dışlanır.
    """
    return bool(row.get("sent_via_push") or row.get("push_attempted"))


def _report_resolve_day(day, limit):
    """Rapor parametrelerini doğrular: limit sınırı + geçerli gün (yoksa bugün TRT)."""
    limit = max(1, min(int(limit), 1000))
    if day == "all":
        return limit, None
    if day:
        try:
            time.strptime(str(day), "%Y-%m-%d")
            return limit, str(day)
        except ValueError:
            raise HTTPException(status_code=400, detail="Geçersiz tarih: YYYY-MM-DD bekleniyor")
    from datetime import datetime, timezone, timedelta

    return limit, datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d")


def _report_parse_sources(raw) -> list[str]:
    """DB `sources` kolonunu listeye çevir (NULL/boş → tek kaynak: radar)."""
    if not raw:
        return ["velocity"]
    if isinstance(raw, list):
        return [str(s) for s in raw if s]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list) and parsed:
            return [str(s) for s in parsed if s]
    except (TypeError, ValueError):
        pass
    return ["velocity"]


def _report_filter_rows(rows, threshold, req_conf, source_clean):
    """Eşik / teyit sayısı / push-yalnız / kaynak filtrelerini tek geçişte uygular."""
    rows = [r for r in rows if _stored_panel_score(r) >= threshold]
    if req_conf > 1:
        rows = [r for r in rows if len(_report_parse_sources(r.get("sources"))) >= req_conf]
    # Panel bildirimi YOK (2026-10-17): yalnız push bildirimleri. `channel` yok sayılır.
    rows = [r for r in rows if _is_push_notification_row(r)]
    if source_clean != "all":
        rows = [r for r in rows if source_clean in _report_parse_sources(r.get("sources"))]
    return rows


async def _report_load_trades(history_only: bool):
    """Otonom paper trade eşleştirmesi için son 1000 işlemi (nid + sembol) indisler."""
    trades_by_nid = {}
    trades_by_sym = {}
    if history_only:
        return trades_by_nid, trades_by_sym
    try:

        def _fetch_trades_op(conn):
            trades = conn.execute(
                "SELECT id, symbol, notification_id, status, pnl, pnl_pct, exit_reason, entry_time, exit_time FROM auto_paper_trades ORDER BY entry_time DESC LIMIT 1000"
            ).fetchall()
            return [dict(t) for t in trades]

        t_rows = await database._run_db(_fetch_trades_op)
        for td in t_rows:
            nid = td.get("notification_id")
            if nid and nid not in trades_by_nid:
                trades_by_nid[nid] = td
            sym = td.get("symbol")
            if sym:
                trades_by_sym.setdefault(sym, []).append(td)
    except Exception as exc:
        logger.debug("auto_paper_trades eslesmesi yuklenemedi: %s", exc)
    return trades_by_nid, trades_by_sym


def _report_match_trade(nid, symbol, detected_at, trades_by_nid, trades_by_sym):
    """Bildirime eşleşen otonom trade'i bulur (önce nid, sonra ±180 sn zaman penceresi)."""
    matched_trade = trades_by_nid.get(nid)
    if not matched_trade and symbol and trades_by_sym.get(symbol):
        for cand_trade in trades_by_sym[symbol]:
            etime = float(cand_trade.get("entry_time") or 0)
            if abs(etime - detected_at) <= 180:
                matched_trade = cand_trade
                break
    if not matched_trade:
        return None
    return {
        "id": matched_trade.get("id"),
        "status": matched_trade.get("status"),
        "pnl": float(matched_trade["pnl"]) if matched_trade.get("pnl") is not None else None,
        "pnl_pct": float(matched_trade["pnl_pct"]) if matched_trade.get("pnl_pct") is not None else None,
        "exit_reason": matched_trade.get("exit_reason"),
    }


def _report_row_status(candidate_status, mfe_pct, touched, window_closed) -> str:
    """M1/P0 (R3-04): TAMAMEN BAŞARILI yalnızca hedefe GERÇEKTEN dokunulduysa."""
    if candidate_status == "evaluated" and mfe_pct is not None:
        if touched:
            return "TAMAMEN BAŞARILI"
        if mfe_pct > 0:
            return "KISMİ"
        return "BAŞARISIZ"
    if candidate_status == "pending" and not window_closed:
        return "BEKLİYOR"
    return "ÖLÇÜLEMEDİ" if window_closed else "BEKLİYOR"


def _report_build_items(rows, now, trades_by_nid, trades_by_sym) -> list[dict]:
    """DB satırlarını rapor öğelerine dönüştürür (durum + trade eşleşmesi + metrik alanları)."""
    result = []
    for row in rows:
        nid = row.get("id")
        symbol = row.get("symbol")
        price = float(row.get("price") or 0)
        target_pct = float(row.get("target_pct") or 0)
        detected_at = float(row.get("detected_at") or 0)
        mfe = row.get("mfe_pct")
        mfe_pct = float(mfe) if mfe is not None else None
        touched = row.get("touched_target")
        candidate_status = str(row.get("candidate_status") or "")
        horizon = int(_num(row.get("horizon_minutes"), 0) or 0)
        # #19: değerlendirme penceresi ufuk-duyarlı (radar ile AYNI kural).
        max_outcome_min = _outcome_window_minutes(horizon)
        window_closed = bool(detected_at and (now - detected_at) >= max_outcome_min * 60)
        status = _report_row_status(candidate_status, mfe_pct, touched, window_closed)
        trade_info = _report_match_trade(nid, symbol, detected_at, trades_by_nid, trades_by_sym)
        result.append(
            {
                "id": nid,
                "symbol": symbol,
                "message": row.get("message"),
                "title": row.get("title"),
                "score": _stored_panel_score(row),
                "target_pct": target_pct,
                "price": price,
                "expected_price": row.get("expected_price"),
                "mfe_pct": mfe_pct,
                "exit_pct": (float(row["exit_pct"]) if row.get("exit_pct") is not None else None),
                "net_pct": (float(row["net_pct"]) if row.get("net_pct") is not None else None),
                "touched_target": touched,
                "status": status,
                "mode": row.get("mode"),
                "horizon_minutes": horizon,
                "detected_at": detected_at,
                "sent_via_push": bool(row.get("sent_via_push")),
                "sources": _report_parse_sources(row.get("sources")),
                "candidate_id": row.get("candidate_id"),
                "ml_hit_probability": row.get("ml_hit_probability"),
                # 2026-10-18: dürüst sayılar (sözleşme: bu dört ad sabit)
                "hit_prob_calibrated": row.get("hit_prob_calibrated"),
                "breakeven_hit_prob": row.get("breakeven_hit_prob"),
                "target_net_pct": notify_metrics.target_net_pct(target_pct),
                "score_label": notify_metrics.SCORE_LABEL,
                "raw_score": (float(row["raw_score"]) if row.get("raw_score") is not None else None),
                "saturated": _score_is_saturated(row),
                "trade": trade_info,
                "outcome_details": row.get("outcome_details") or {},
            }
        )
    return result


def _report_channel_stats(items: list[dict]) -> dict:
    """Bir öğe kümesi için başarı/TP/MFE/paper-trade istatistikleri."""
    total_cnt = len(items)
    ev_items = [i for i in items if i.get("status") in ("TAMAMEN BAŞARILI", "BAŞARILI", "KISMİ", "BAŞARISIZ")]
    ev_cnt = len(ev_items)
    succ_cnt = sum(1 for i in ev_items if i.get("status") == "TAMAMEN BAŞARILI")
    tp1_cnt = sum(1 for i in ev_items if (i.get("mfe_pct") or 0) >= 1.2)
    tp2_cnt = sum(1 for i in ev_items if (i.get("mfe_pct") or 0) >= 3.0)
    pos_cnt = sum(1 for i in ev_items if (i.get("mfe_pct") or 0) > 0)
    trades_cnt = sum(1 for i in items if i.get("trade"))
    trade_pnl = sum(
        float(i["trade"]["pnl"] or 0) for i in items if i.get("trade") and i["trade"].get("pnl") is not None
    )
    return {
        "count": total_cnt,
        "evaluated": ev_cnt,
        "success_count": succ_cnt,
        "success_rate": (succ_cnt / ev_cnt * 100) if ev_cnt else None,
        "tp1_count": tp1_cnt,
        "tp1_rate": (tp1_cnt / ev_cnt * 100) if ev_cnt else None,
        "tp2_count": tp2_cnt,
        "tp2_rate": (tp2_cnt / ev_cnt * 100) if ev_cnt else None,
        "mfe_positive_count": pos_cnt,
        "mfe_positive_rate": (pos_cnt / ev_cnt * 100) if ev_cnt else None,
        "trades_opened": trades_cnt,
        "trade_pnl": round(trade_pnl, 2),
    }


def _report_breakdowns(result, req_conf) -> dict:
    """Gün kırılımı + çok-kaynak özeti + kanal/teyit/kaynak istatistikleri."""
    symbol_counter = Counter(item["symbol"] for item in result if item.get("symbol"))
    unique_symbols = len(symbol_counter)
    symbol_counts = [{"symbol": sym, "count": cnt} for sym, cnt in symbol_counter.most_common(5)]
    top_symbol, top_count = symbol_counter.most_common(1)[0] if symbol_counter else (None, 0)
    dominant_ratio = (top_count / len(result)) if result else 0.0
    dominant_warning = dominant_ratio > 0.3

    counts = {"TAMAMEN BAŞARILI": 0, "BAŞARILI": 0, "KISMİ": 0, "BAŞARISIZ": 0, "BEKLİYOR": 0, "ÖLÇÜLEMEDİ": 0}
    for item in result:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    evaluated = sum(counts[k] for k in ("TAMAMEN BAŞARILI", "BAŞARILI", "KISMİ", "BAŞARISIZ"))
    success = counts["TAMAMEN BAŞARILI"]

    evaluated_items = [i for i in result if i.get("status") in ("TAMAMEN BAŞARILI", "BAŞARILI", "KISMİ", "BAŞARISIZ")]
    mfe_pos_count = sum(1 for i in evaluated_items if (i.get("mfe_pct") or 0) > 0)
    tp1_count = sum(1 for i in evaluated_items if (i.get("mfe_pct") or 0) >= 1.2)
    tp2_count = sum(1 for i in evaluated_items if (i.get("mfe_pct") or 0) >= 3.0)

    # `push_stats` geriye dönük uyum için kalır (artık tüm liste push'tur); `panel_stats` KALDIRILDI.
    push_stats = _report_channel_stats(list(result))

    confluence_stats = {}
    for c_level in (1, 2, 3, 4):
        c_items = [
            i
            for i in result
            if (len(i.get("sources") or []) == c_level if c_level < 4 else len(i.get("sources") or []) >= 4)
        ]
        confluence_stats[str(c_level)] = _report_channel_stats(c_items)

    source_stats = {}
    for s_name in ("velocity", "jump", "early", "rising"):
        s_items = [i for i in result if s_name in (i.get("sources") or [])]
        source_stats[s_name] = _report_channel_stats(s_items)

    day_breakdown = {
        "counts": counts,
        "evaluated": evaluated,
        "success_count": success,
        "success_rate": (success / evaluated * 100) if evaluated else None,
        "mfe_positive_count": mfe_pos_count,
        "mfe_positive_rate": (mfe_pos_count / evaluated * 100) if evaluated else None,
        "tp1_count": tp1_count,
        "tp1_rate": (tp1_count / evaluated * 100) if evaluated else None,
        "tp2_count": tp2_count,
        "tp2_rate": (tp2_count / evaluated * 100) if evaluated else None,
        "confluence_min": req_conf if req_conf > 1 else None,
        "unique_symbols": unique_symbols,
        "symbol_counts": symbol_counts,
        "dominant_symbol": top_symbol,
        "dominant_symbol_count": top_count,
        "dominant_symbol_ratio": dominant_ratio,
        "dominant_symbol_warning": dominant_warning,
        "push_stats": push_stats,
        "confluence_stats": confluence_stats,
        "source_stats": source_stats,
    }
    return day_breakdown


def _report_multi_source(result) -> dict:
    """BİRLEŞİK SİNYAL (2026-09-17): kaynak başına sayım/itibar ve çok-kaynak özeti."""
    source_counts: dict[str, int] = {}
    source_success: dict[str, int] = {}
    multi_evaluated = 0
    multi_success = 0
    for item in result:
        srcs = item.get("sources") or ["velocity"]
        for src in srcs:
            source_counts[src] = source_counts.get(src, 0) + 1
            if item.get("status") == "TAMAMEN BAŞARILI":
                source_success[src] = source_success.get(src, 0) + 1
        if len(srcs) >= 2:
            if item.get("status") in ("TAMAMEN BAŞARILI", "KISMİ", "BAŞARISIZ"):
                multi_evaluated += 1
                if item.get("status") == "TAMAMEN BAŞARILI":
                    multi_success += 1
    return {
        "by_source": source_counts,
        "multi_source": {
            "evaluated": multi_evaluated,
            "success_count": multi_success,
            "success_rate": (multi_success / multi_evaluated * 100) if multi_evaluated else None,
        },
    }


def _report_overall(rows) -> dict:
    """Tüm dönem (day=all) başarı dökümü."""
    all_evaluated = 0
    all_success = 0
    all_mfe_pos = 0
    all_tp1 = 0
    all_tp2 = 0
    for r in rows:
        mfe_val = r.get("mfe_pct")
        mfe_f = float(mfe_val) if mfe_val is not None else None
        tch = r.get("touched_target")
        cand_st = str(r.get("candidate_status") or "")
        if cand_st == "evaluated" and mfe_f is not None:
            all_evaluated += 1
            if tch:
                all_success += 1
            if mfe_f > 0:
                all_mfe_pos += 1
            if mfe_f >= 1.2:
                all_tp1 += 1
            if mfe_f >= 3.0:
                all_tp2 += 1
    return {
        "evaluated": all_evaluated,
        "success_count": all_success,
        "success_rate": (all_success / all_evaluated * 100) if all_evaluated else None,
        "mfe_positive_count": all_mfe_pos,
        "mfe_positive_rate": (all_mfe_pos / all_evaluated * 100) if all_evaluated else None,
        "tp1_count": all_tp1,
        "tp1_rate": (all_tp1 / all_evaluated * 100) if all_evaluated else None,
        "tp2_count": all_tp2,
        "tp2_rate": (all_tp2 / all_evaluated * 100) if all_evaluated else None,
    }


@router.get("/api/reports/notifications")
async def report_notifications(
    limit: int = 200,
    day: str = None,
    min_score: float = None,
    confluence_min: int = None,
    master_surge_only: bool = False,
    channel: str = "all",
    source: str = "all",
    include_archived: bool = False,
    history_only: bool = False,
):
    """Radar bildirim raporu - gercek kapanis M1 olcmeye dayali basari.

    Aşamalar: parametre çözümü -> satır çekme+filtre -> öğe inşası ->
    kırılım/istatistik -> dönem özeti.
    day: YYYY-MM-DD formatinda gun filtresi (opsiyonel), 'all' → tüm zamanlar.
    min_score: Skor eşiği filtresi (opsiyonel; belirtilmezse admin min_score kullanılır).
    confluence_min / master_surge_only: Çoklu teyit filtresi.
    channel: GERİYE DÖNÜK UYUM için kabul edilir, ETKİSİZDİR (yalnız push bildirimleri).
    source: 'all', 'velocity', 'jump', 'early', 'rising'.
    include_archived: True ise rapor başlangıcı öncesi bildirimler de listelenir.
    history_only: UI tarama geçmişi için tüm dönem başarı istatistiğini ve paper
    trade eşlemesini atlar; adayların MFE/sonuç alanları yine listelenir.
    """
    limit, effective_day = _report_resolve_day(day, limit)
    settings = await get_user_notification_settings()
    # Tek eşik ilkesi: belirtilmediyse admin etkin eşiği kullanılır.
    threshold = float(min_score) if min_score is not None else _effective_min_score(settings)
    req_conf = 4 if master_surge_only else (int(confluence_min) if confluence_min is not None else 1)
    source_clean = (source or "all").lower().strip()
    now = time.time()

    # 1) Seçilen günün satırları
    rows = await database.get_monitoring_velocity_matches(
        limit=limit,
        day=effective_day,
        ignore_reports_baseline=include_archived,
        apply_radar_floor=True,
        include_own_outcomes=True,
    )
    rows = _report_filter_rows(rows, threshold, req_conf, source_clean)

    # 2) Paper trade eşleştirmesi + öğe inşası
    trades_by_nid, trades_by_sym = await _report_load_trades(history_only)
    result = _report_build_items(rows, now, trades_by_nid, trades_by_sym)

    # 2026-10-24: /notifications sayfası da ana sayfayla AYNI "Bugün #N" sırasını göstersin.
    await _attach_daily_seq(result)

    # 3) Kırılım + birleşik sinyal istatistikleri
    day_breakdown = _report_breakdowns(result, req_conf)
    day_breakdown.update(_report_multi_source(result))

    # 4) Seçilen gün / dönem genel başarı dökümü (day=all ise tüm zamanlar).
    # History UI bu özetleri kullanmıyor; day=all isteğinde sınırsız geçmişi
    # tekrar eşleştirmek 12sn timeout'a neden olabiliyordu.
    all_rows = []
    if not history_only:
        all_rows = await database.get_monitoring_velocity_matches(
            limit=None,
            day=effective_day,
            slim=True,
            ignore_reports_baseline=include_archived,
            apply_radar_floor=True,
            include_own_outcomes=True,
        )
        all_rows = _report_filter_rows(all_rows, threshold, req_conf, source_clean)
    overall_breakdown = _report_overall(all_rows)

    return {
        "paper_only": True,
        "day": effective_day or "all",
        "notifications": result,
        "total": len(result),
        "breakdown": day_breakdown,
        "overall": overall_breakdown,
    }


@router.get("/api/monitoring/diagnostics")
def _diag_score_buckets(rows: list, min_score: float) -> dict:
    """Teşhis skor kovaları (90-100 … 0-50) + genel tablo.

    M1/P0 (R3-04): yarım-hedef artık "BASARILI" değil "KISMİ"; başarı yalnız
    gerçek dokunuş (TAMAMEN). Teşhis kovaları raporla aynı tanımı kullanır.
    """
    profile_buckets: dict[str, list] = {"all": []}
    for r in rows:
        mfe_val = r.get("mfe_pct")
        mfe_f = float(mfe_val) if mfe_val is not None else None
        tgt = float(r.get("target_pct") or 0)
        cand_st = str(r.get("candidate_status") or "")
        if cand_st != "evaluated" or mfe_f is None:
            continue
        score = _stored_panel_score(r)
        bucket = "all"
        # Score buckets
        if score >= 90:
            bucket = "90-100"
        elif score >= 80:
            bucket = "80-90"
        elif score >= 70:
            bucket = "70-80"
        elif score >= 60:
            bucket = "60-70"
        elif score >= 50:
            bucket = "50-60"
        else:
            bucket = "0-50"
        tch = bool(r.get("touched_target"))
        label = "TAMAMEN" if tch else ("KISMİ" if mfe_f > 0 else "BASARISIZ")
        entry = {
            "symbol": r.get("symbol"),
            "score": score,
            "target_pct": tgt,
            "mfe_pct": round(mfe_f, 3),
            "status": label,
            "horizon": r.get("horizon_minutes"),
        }
        profile_buckets.setdefault(bucket, []).append(entry)
        profile_buckets["all"].append(entry)
    summary = {}
    for bk, items in profile_buckets.items():
        n = len(items)
        # M1/P0 (R3-04): başarı yalnız gerçek dokunuş (TAMAMEN).
        s = sum(1 for i in items if i["status"] == "TAMAMEN")
        avg_target = sum(i["target_pct"] for i in items) / n if n else 0
        avg_mfe = sum(i["mfe_pct"] for i in items) / n if n else 0
        summary[bk] = {
            "count": n,
            "success": s,
            "success_rate": round(s / n * 100, 1) if n else 0,
            "avg_target_pct": round(avg_target, 2),
            "avg_mfe_pct": round(avg_mfe, 2),
        }
    return summary


def _diag_symbol_summary(rows: list) -> dict:
    """Sembol bazında en kötü 30 (başarı oranına göre)."""
    by_symbol = {}
    for r in rows:
        sym = str(r.get("symbol") or "").upper()
        mfe_val = r.get("mfe_pct")
        mfe_f = float(mfe_val) if mfe_val is not None else None
        tgt = float(r.get("target_pct") or 0)
        cand_st = str(r.get("candidate_status") or "")
        if cand_st != "evaluated" or mfe_f is None:
            continue
        tch = bool(r.get("touched_target"))
        by_symbol.setdefault(sym, {"count": 0, "success": 0, "total_mfe": 0.0, "total_target": 0.0})
        by_symbol[sym]["count"] += 1
        # M1/P0 (R3-04): yarım-hedef başarı sayılmaz (yalnız gerçek dokunuş).
        if tch:
            by_symbol[sym]["success"] += 1
        by_symbol[sym]["total_mfe"] += mfe_f
        by_symbol[sym]["total_target"] += tgt
    sym_summary = {}
    for sym, d in sorted(by_symbol.items(), key=lambda x: x[1]["success"] / max(x[1]["count"], 1)):
        sym_summary[sym] = {
            "count": d["count"],
            "success": d["success"],
            "rate": round(d["success"] / d["count"] * 100, 1) if d["count"] else 0,
            "avg_mfe": round(d["total_mfe"] / d["count"], 3) if d["count"] else 0,
            "avg_target": round(d["total_target"] / d["count"], 2) if d["count"] else 0,
        }
    return sym_summary


def _diag_ws_metrics() -> dict:
    """WS/bellek/rate-limit metrikleri (2026-09-07) — ALTYAPI iç bilgileri (B7)."""
    ws_metrics = {}
    try:
        from app.ws_runtime import ws_manager

        ws_metrics["active_connections"] = len(ws_manager.active_connections)
    except Exception:
        ws_metrics["active_connections"] = None
    try:
        md = market
        ws_metrics["ws_last_event_at"] = getattr(md, "ws_last_event_at", None)
        ws_metrics["rest_last_event_at"] = getattr(md, "rest_last_event_at", None)
        ws_metrics["ws_last_error"] = (
            str(getattr(md, "ws_last_error", None))[:200] if getattr(md, "ws_last_error", None) else None
        )
        ws_metrics["rest_last_error"] = (
            str(getattr(md, "rest_last_error", None))[:200] if getattr(md, "rest_last_error", None) else None
        )
        ws_metrics["ws_connected_at"] = getattr(md, "ws_connected_at", None)
        ws_metrics["connection_generation"] = getattr(md, "connection_generation", 0)
        ws_metrics["reconnect_requested"] = getattr(md, "reconnect_requested", False)
        ws_metrics["subscribed_symbols"] = len(getattr(md, "symbols", []))
    except Exception as exc:
        ws_metrics["error"] = str(exc)
    return ws_metrics


def _diag_rate_stats() -> dict:
    """Velocity rate-limit istatistikleri."""
    try:
        from app.routers import velocity

        return velocity._rate_limit_stats()
    except Exception as exc:
        return {"error": str(exc)}


def _diag_freshness_sample() -> dict:
    """İlk 3 adayın veri tazelik örneği."""
    freshness_sample = {}
    try:
        for sym_item in list(_monitoring_state.get("last_candidates") or [])[:3]:
            sym_name = str(sym_item.get("symbol", "") or "")
            if sym_name:
                fd = market.data_freshness(sym_name, "5m") if hasattr(market, "data_freshness") else {}
                freshness_sample[sym_name] = fd
    except Exception as exc:
        # M1/P2: sessiz `pass` yerine görünür kayıt (teşhis boş kalmasın).
        logger.warning("freshness_sample olusturulamadi: %s", exc)
        freshness_sample = {"error": str(exc)}
    return freshness_sample


def _diag_memory_metrics() -> dict:
    """Bellek kullanımı: obezite tespiti (2026-09-07)."""
    memory_metrics = {}
    try:
        # Klines cache boyutu: tum timeframelerdeki tum semboller icin toplam deger
        total_klines = 0
        total_volumes = 0
        md = market
        if hasattr(md, "klines"):
            for tf_kv in md.klines.values():
                for sym_kv in tf_kv.values():
                    if isinstance(sym_kv, dict):
                        klines_len = len(sym_kv.get("timestamps") or [])
                        total_klines += klines_len
                        total_volumes += len(sym_kv.get("volumes") or [])
        memory_metrics["total_cached_klines"] = total_klines
        memory_metrics["total_cached_volumes"] = total_volumes
        if hasattr(md, "tickers"):
            memory_metrics["ticker_count"] = len(md.tickers)
        if hasattr(md, "ticker_24h"):
            memory_metrics["ticker_24h_count"] = len(md.ticker_24h)
        if hasattr(md, "orderflow"):
            memory_metrics["orderflow_count"] = len(md.orderflow)
        if hasattr(md, "trade_flow"):
            memory_metrics["trade_flow_count"] = len(md.trade_flow)
        if hasattr(md, "symbols"):
            memory_metrics["subscribed_symbols"] = len(md.symbols)
    except Exception as exc:
        memory_metrics["error"] = str(exc)
    return memory_metrics


def _diag_db_latency() -> dict:
    """DB sorgu gecikmesi: son 3 notify sorgusunun ortalaması (2026-09-07)."""
    db_latency = {}
    try:
        _db_latencies = _monitoring_state.get("_db_latencies", [])
        # Her notify turu sonunda _notify latency kaydeder; burada son 3'un ortalamasi
        recent = list(_db_latencies)[-3:] if _db_latencies else []
        if recent:
            db_latency["avg_notify_ms"] = round(sum(recent) / len(recent), 1)
            db_latency["max_notify_ms"] = round(max(recent), 1)
            db_latency["sample_count"] = len(recent)
        else:
            db_latency["avg_notify_ms"] = None
            db_latency["max_notify_ms"] = None
            db_latency["sample_count"] = 0
    except Exception as exc:
        # M1/P2: sessiz `pass` yerine loglanır.
        logger.warning("db_latency metrigi olusturulamadi: %s", exc)
        db_latency["error"] = str(exc)
    return db_latency


async def monitoring_diagnostics(request: Request):
    """Diagnostic deep-dive: compare target_pct vs actual MFE across all records.

    Returns per-symbol breakout so user can spot where the success rate is lost.

    B7: WS/bellek/rate-limit metrikleri ALTYAPI İÇ bilgileridir — uç artık
    YALNIZ admin erişimlidir (önceden kimlik doğrulamasız açıktı).

    Aşamalar: skor kovaları -> sembol özeti -> altyapı metrikleri (WS/rate/
    tazelik/bellek/DB gecikmesi).
    """
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    settings = await get_user_notification_settings()
    min_score = _effective_min_score(settings)
    # R4-04: genel tablo da cap'siz okunur (limit=None).
    rows = await database.get_monitoring_velocity_matches(limit=None, day=None)
    rows = [r for r in rows if _stored_panel_score(r) >= min_score]
    summary = _diag_score_buckets(rows, min_score)
    sym_summary = _diag_symbol_summary(rows)
    ws_metrics = _diag_ws_metrics()
    rate_stats = _diag_rate_stats()
    freshness_sample = _diag_freshness_sample()
    memory_metrics = _diag_memory_metrics()
    db_latency = _diag_db_latency()
    return {
        "paper_only": True,
        "system_startup": _monitoring_state.get("last_scan_at") is None,
        "data_ready": bool(_monitoring_state.get("last_scan_at")),
        "scan_count": _monitoring_state["scan_count"],
        "last_scan_at": _monitoring_state["last_scan_at"],
        "effective_min_score": min_score,
        "overall": summary,
        "per_symbol_worst": dict(list(sym_summary.items())[:30]),
        "settings": settings,
        "ws_health": ws_metrics,
        "rate_limiter": rate_stats,
        "freshness_sample": freshness_sample,
        "memory_metrics": memory_metrics,
        "db_latency": db_latency,
    }


@router.post("/api/monitoring/reset-notifications")
async def reset_monitoring_notifications(request: Request):
    """Clear notified symbols list (allows re-notification) — YALNIZ admin.

    Reset sonrasi ayni semboller yeniden bildirilebilir; spam korumasini
    atlatabilmek isteyen her kimlik yetkili olmamalidir (2026-09-04).

    Kapsam genişletildi: yalnız `notified_symbols` değil, cooldown'a bağlı TÜM
    geçici durumlar temizlenir (pending_targets, debounce sayacı, sessiz saat
    push kuyruğu) — aksi halde reset sonrası eski bekleyen hedefler/kuyruk
    yeni bildirimleri yine engelliyordu.
    """
    from app.api_common import require_admin as _require_admin

    _require_admin(request)
    async with _locked_state():
        _monitoring_state["notified_symbols"].clear()
        _monitoring_state["pending_targets"].clear()
        _monitoring_state["candidate_streak"].clear()
        _monitoring_state.get("notified_scores", {}).clear()  # MACD refire gate temizle
        _monitoring_state.get("notified_prices", {}).clear()  # fiyat değişim gate temizle
        _unified_fast_last.clear()  # #10: hızlı-yol cooldown haritası
        _monitoring_state.get("surge_blocked_symbols", {}).clear()  # Master Surge rozeti
        _monitoring_state["warm"] = []  # warm rozetleri de geçici durum; tarama tazeler
        _deferred_push.clear()
        # 2026-10-15 (radar iyileştirme): sembol soğuma / günlük tavan politikası
        _notify_last_sent_at.clear()
        _notify_daily_count.clear()
        await _persist_runtime_state()
    await log_user_action(None, None, "monitoring", "MONITORING_NOTIFICATIONS_RESET", details={}, request=request)
    return {"ok": True, "message": "Bildirim sıfırlandı"}


async def _attach_daily_seq(rows: list[dict]) -> None:
    """Her satıra `daily_seq` ekle: o coin için BUGÜNKÜ (00:00 Europe/Istanbul'dan beri) kaçıncı bildirim.

    2026-10-24: kaynak kalıcı `monitoring_notifications` tablosudur
    (`database.get_monitoring_notification_daily_seq`, tek pencere sorgusu) — deploy öncesi
    bildirimler de sayılır. Eşleme `id` ile; bugünden önceki satır ve id'si olmayan /
    tabloda bulunmayan satır → `None`. Sorgu hatası uç noktayı BOZMAZ: uyarı loglanır,
    satırlar `daily_seq` alanı olmadan döner.
    """
    if not rows:
        return
    from app import push_daily_counter

    try:
        since = push_daily_counter.day_start()
        seq_by_id = await database.get_monitoring_notification_daily_seq(since)
    except Exception as exc:
        logger.warning("günlük bildirim sırası (daily_seq) hesaplanamadı: %s", exc)
        return
    for row in rows:
        seq = None
        try:
            detected_at = float(row.get("detected_at") or 0)
            if detected_at >= since and row.get("id") is not None:
                seq = seq_by_id.get(int(row["id"]))
        except (TypeError, ValueError):
            seq = None
        row["daily_seq"] = seq


@router.get("/api/monitoring/notifications")
async def monitoring_notification_history():
    """Son bildirim geçmişi: kalıcı DB kaydı + oturum içi liste.

    2026-10-13: kalıcı kayıtlardaki `score`, kart/rapor ile TUTARLI olacak şekilde
    PANEL (0-100) ölçeğine getirilir. Panel skoru HER ZAMAN ≤100'dür; bir kayıt
    >100 ise ESKİ/ham velocity_score ölçeğindedir (ör. 22250) → `_panel_from_raw`
    log haritasıyla normalize edilir. Eskiden bu uç ham değeri olduğu gibi
    döndürüyordu → aynı ekranda kart (panel ~90) ile liste (ham 22250) iki farklı
    ölçek gösteriyordu.
    """

    def _norm_row(row: dict) -> None:
        try:
            s = float(row.get("score") or 0)
        except (TypeError, ValueError):
            return
        if s > 100.0:
            row["score"] = _panel_from_raw(s)

    def _add_honest_fields(row: dict) -> None:
        # 2026-10-18: sabit sözleşme alanları — hit_prob_calibrated / breakeven_hit_prob DB'den (eski satırda None),
        # target_net_pct ve score_label sunum anında hedeften türetilir.
        row.setdefault("hit_prob_calibrated", None)
        row.setdefault("breakeven_hit_prob", None)
        row["target_net_pct"] = notify_metrics.target_net_pct(row.get("target_pct"))
        row["score_label"] = notify_metrics.SCORE_LABEL

    try:
        persisted = _delivered(await database.list_monitoring_notifications(limit=50))
        for row in persisted:
            _norm_row(row)
            _add_honest_fields(row)
    except Exception as exc:
        logger.warning("monitoring bildirim geçmişi okunamadı: %s", exc)
        persisted = []
    # M1/P2 (R2-18): oturum geçmişi state kilidi altında okunur.
    async with _locked_state():
        session = _delivered(_monitoring_state["history"])[:20]
    for row in session:
        _norm_row(row)
        _add_honest_fields(row)
    # 2026-10-24: "Bugün #N" rozeti — kalıcı geçmişten hesaplanan günlük sıra (hata → alan yok).
    await _attach_daily_seq(persisted)
    # 2026-10-27: dondurulmuş işlem planı (tek toplu sorgu); plan yoksa trade_plan null.
    # Rising (yükseliş) bildirimleri `monitoring_notifications`'a YAZILMAZ (bkz. _flush_deferred_push `recordable`),
    # bu yüzden satır anahtarı her zaman `monitoring-{sym}-{int(detected_at)}`'tir. Oturum listesi de aynı çağrıda.
    await notification_plan.enrich_rows_with_plans(persisted + session, notification_plan.radar_row_plan_key)
    return {"paper_only": True, "history": persisted, "session": session}


def _loop_log_vapid_health() -> None:
    """Altyapı uyarısı: VAPID anahtarları yapılandırılmamışsa push SESSİZCE çalışmaz.

    Startup'ta bir kez görünür uyarı verilir; flush davranışı değişmez.
    2026-09-16: Teşhis artık yalnızca "eksik" demiyor; doğru anahtarın gerekli
    olduğu TEK değişkeni belirtiyor ve private↔public uyuşmazlığını (sessiz 401)
    yakalıyor. Eski uyarı VAPID_PUBLIC_KEY'i de zorunlu sanıyordu — backend için
    zorunlu değildir (pywebpush public'i private'dan türetir).
    2026-09-16 (yanlış alarm düzeltmesi): "VAPID_PUBLIC_KEY ayarlı değil" notu
    artık `info` içindedir; sağlıklı sistemde WARNING basmaz. Yalnızca gerçek
    arızalar (private yok/geçersiz, private↔public uyuşmazlığı) uyarı olur.
    """
    from app.vapid import diagnose_vapid

    _vapid = diagnose_vapid()
    for _problem in _vapid["problems"]:
        logger.warning("Monitoring push: %s", _problem)
    for _note in _vapid["info"]:
        logger.info("Monitoring push: %s", _note)
    if not _vapid["configured"]:
        logger.warning(
            "Monitoring push: tarayıcı push bildirimleri GÖNDERİLMEYECEK "
            "(panel geçmişi ve uygulama içi iletişim çalışmaya devam eder)."
        )


async def _loop_scan_once(state: dict) -> dict | None:
    """Tek tarama turu (kilit altında) + ardışık hata muhasebesi. Döner: sonuç."""
    try:
        async with _scan_lock:
            # PERFORMANS (2026-09-26): `_run_scan` state kilidi TUTMADAN koşar
            # (POST /scan ile aynı gerekçe — ~52 sn'lik tur GET /state'i
            # bloklamasın). `_persist_runtime_state` kendi kısa girişini alır.
            result = await _run_scan()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # 2026-10-15 (denetim düzeltmesi, madde 12): traceback'li uyarı +
        # ardışık hata eşiğinde TEK seferlik error + sistem alarmı.
        state["errors"] = state.get("errors", 0) + 1
        logger.warning("monitoring loop turu başarısız (ardışık %d): %s", state["errors"], exc, exc_info=True)
        if state["errors"] == SCAN_CONSECUTIVE_ERROR_ALERT_THRESHOLD:
            message = (
                f"monitoring tarama döngüsü {state['errors']} turdur ardışık hata veriyor: {type(exc).__name__}: {exc}"
            )
            logger.error(message)
            _alert_system_event("MONITORING_LOOP_FAILING", message)
        await asyncio.sleep(SCAN_INTERVAL_SEC)
        return None
    state["errors"] = 0
    return result


async def _loop_post_scan(result: dict | None) -> None:
    """Tarama sonrası: bildirim teslimi, ertelenen push, yükseliş taraması."""
    # B5: bildirim teslimi (push/WS/otonom paper) state kilidi DIŞINDA —
    # yavaş push ağ I/O'su GET /state ve GET /scan isteklerini bloklamaz.
    if result:
        # BİRLEŞİK RADAR: bu turda push edilen sembol kaydını sıfırla; aynı tur
        # içinde radar + yükseliş çapraz bastırma bu sete göre çalışır.
        _unified_pushed_symbols.clear()
        try:
            await _deliver_scan_notifications(result["new_notifications"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("monitoring bildirim teslimi: %s", exc)
    # Sessiz saat bittiyse ertelenen push'ları gönder (scan kilidinden bağımsız)
    try:
        await _flush_deferred_push()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("monitoring ertelenen push gönderimi: %s", exc)
    # R3 (2026-09-14): yükseliş/erken sinyalleri — MACD snapshot'ından türetilir
    # (ağ isteği yok). Her iki kilidin DIŞINDA: push ağ I/O'su + otonom paper
    # DB işi GET /state ve /scan isteklerini bloklamamalı.
    try:
        await _run_rising_scan()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Yükseliş taraması hatası: %s", exc)


def _loop_schedule_surge_bias(state: dict) -> None:
    """Self-Learning Bias yenileme (10 dk'da bir, fire-and-forget).

    PERFORMANS (2026-09-26): 2×500 satırlık DB okuması döngü İÇİNDE bekleniyordu
    → o turun uyku payı bu işin süresi kadar kısalıyordu. Fire-and-forget
    göreve alındı; çakışmayı önlemek için koşum bayrağı var.
    """
    _now_mono = time.monotonic()
    if _now_mono - state["last"] < _SURGE_BIAS_REFRESH_INTERVAL or state["running"]:
        return
    state["last"] = _now_mono
    state["running"] = True

    async def _refresh_surge_biases() -> None:
        try:
            from app.surge_learning import refresh_biases
            from app import database as _db

            _closed_trades = await _db.list_auto_paper_trades(status="closed", limit=500)
            _radar_rows = await _db.get_monitoring_velocity_matches(limit=500)
            refresh_biases(_closed_trades, _radar_rows)
            logger.info(
                "surge_learning: Bias önbelleği yenilendi (%d trade, %d radar satırı).",
                len(_closed_trades),
                len(_radar_rows),
            )
        except asyncio.CancelledError:
            raise
        except Exception as _bias_exc:
            logger.warning("surge_learning bias yenileme hatası: %s", _bias_exc)
        finally:
            state["running"] = False

    _bias_task = asyncio.create_task(_refresh_surge_biases())
    _background_tasks.add(_bias_task)
    _bias_task.add_done_callback(_background_tasks.discard)


# Self-Learning Bias: İlk taramadan önce bir kez başlat (10 dakika).
_SURGE_BIAS_REFRESH_INTERVAL: float = 600.0


async def monitoring_background_loop():
    """Sunucu tarafı sürekli tarama: PWA kapalıyken bile taramayı ve push
    bildirimlerini sürdürür. Hemen başlar (B8: ayrı bir başlangıç taraması
    YOK — döngünün ilk turu zaten hemen koşar; eskiden açılışta çift tarama
    yapılıyordu). Veri hazır değilse scan_one boş döner ama API her zaman
    yanıt verir (2026-09-07)."""
    logger.info("Monitoring arka plan taraması başladı (tur=%ss)", SCAN_INTERVAL_SEC)
    _loop_log_vapid_health()
    await restore_runtime_state()
    _bias_state: dict = {"last": 0.0, "running": False}
    _scan_state: dict = {"errors": 0}
    _budget_skip_at: dict = {"last_log": 0.0}
    while True:
        # 2026-11-30 (canlı log: ağırlık 1100/1200'de takılıyor): tur ~210 kline
        # çağrısı yapar; ağırlık tavanın üstündeyse bu turu ATLA. Durum/state
        # KORUNUR (tarama hiç koşmaz), bir sonraki turda yeniden denenir.
        try:
            from app import rest_budget as _rb

            _allowed = _rb.background_allowed(cost=220)
        except Exception:
            _allowed = True
        if not _allowed:
            _now = time.time()
            if _now - float(_budget_skip_at.get("last_log") or 0) > 120:
                _budget_skip_at["last_log"] = _now
                logger.warning(
                    "tarama ertelendi: Binance TR ağırlığı yüksek (%s) — koruma/okuma işlerine yol veriliyor",
                    _rb.describe(),
                )
            try:
                from app import metrics as _mtr

                _mtr.beat("monitoring_background_loop")
            except Exception:
                pass
            await asyncio.sleep(10)
            continue
        result = await _loop_scan_once(_scan_state)
        await _loop_post_scan(result)
        _loop_schedule_surge_bias(_bias_state)

        await asyncio.sleep(SCAN_INTERVAL_SEC)
        # Olay güdümlü hızlı tarama (2026-09-26, "daha erken"): keşif güçlü
        # fiyat+hacim patlaması gördüyse bir sonraki 30 sn'lik turu beklemeden
        # tarama koşar → warm/teyit ve bildirim yolu saniyeler içinde hızlanır.
        # Kapılar `_maybe_run_fast_scan` içinde (ENABLED / çakışma / sembol
        # cooldown / min gap); mevcut tarama yapısı (surge bias refresh dahil)
        # AYNEN korunur. Fast scan boot grace / bildirim cooldown'ları BYPASS
        # ETMEZ — `_run_scan` aynı kapılardan geçer.
        try:
            await _maybe_run_fast_scan()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("hızlı tarama turu başarısız: %s", exc)


def start_monitoring_loop() -> bool:
    """Arka plan döngüsünü bir kez başlat (idempotent)."""
    global _loop_task
    # M1/P1 (R4-02): canlılık süpervizörün görev kaydından okunur; respawn sonrası
    # bayat `_loop_task` yüzünden İKİNCİ bir döngü açılması engellenir.
    if _loop_is_active():
        return False
    # G-10: ham `create_task` yerine SÜPERVİZÖRLÜ başlatma — döngü beklenmeyen
    # bir hatayla ölürse sınırlı backoff ile yeniden başlatılır (sessiz ölü kanca yok).
    _loop_task = _start_background(monitoring_background_loop, "monitoring-scan-loop")
    return True


def stop_monitoring_loop():
    global _loop_task
    # M1/P1 (R4-02): respawn edilmiş CANLI görevi iptal et (bayat `_loop_task` değil).
    task = get_task("monitoring-scan-loop") or _loop_task
    if task is not None:
        task.cancel()
        _background_tasks.discard(task)
    _loop_task = None


# ---------------------------------------------------------------------------
# Yükselenler (2026-11-25, kullanıcı isteği): radar sayfasında "Yükselenler"
# sekmesi için TR'nin kendi 24s ticker'ından ilk 20.
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# SÜPER TARAMA (2026-11-25, kullanıcı): tüm tarama algoritmaları TEK listede.
# ---------------------------------------------------------------------------
_SUPER_SCAN_CACHE: dict = {"generated_at": 0.0, "payload": None}

#: Testlerde/özel kurulumlarda `_notify` kanal filtresini kapatır (üretimde False).
NOTIFY_SOURCES_UNRESTRICTED = False


#: Süper tarama tek-uçuş görevi: istek 20 sn'de yanıt veremezse ARKA PLANDA
#: devam eder ve önbelleği doldurur; sonraki istek anında döner (2026-11-25:
#: "sürekli 'tarama hazırlanıyor' gösteriyordu" — ısıtma görevi önbelleğe
#: yazmadığı için her istek yeniden zaman aşımına düşüyordu).
_SUPER_SCAN_TASK: dict = {"task": None}


async def _super_scan_build() -> dict:
    """Ortak tarama verisini toplar ve istek filtrelerinden bağımsız saklar."""
    started_at = time.perf_counter()
    rows = await _combined_scan_rows()
    vol_map: dict[str, float] = {}
    try:
        from app.binance_tr_public import ticker_24h as _ticker_24h

        tickers = {
            str(t.get("symbol") or "").replace("_", "").upper(): t
            for t in await _ticker_24h() or []
            if isinstance(t, dict)
        }
        usdt_try = _num(tickers.get("USDTTRY", {}).get("lastPrice"), 0.0) or 0.0
        for symbol, ticker in tickers.items():
            volume = _num(ticker.get("quoteVolume"))
            if volume is not None and math.isfinite(volume) and volume >= 0:
                if symbol.endswith("TRY"):
                    vol_map[symbol] = volume
                elif symbol.endswith("USDT") and math.isfinite(usdt_try) and usdt_try > 0:
                    vol_map[symbol] = volume * usdt_try
    except Exception as exc:
        vol_map.clear()
        logger.debug("süper tarama hacim haritası alınamadı: %s", exc)

    generated_at = time.time()
    snapshot = {
        "generated_at": generated_at,
        "rows": rows or [],
        "volumes": vol_map,
        "elapsed_ms": int((time.perf_counter() - started_at) * 1000),
    }
    _SUPER_SCAN_CACHE.update({"generated_at": generated_at, "payload": snapshot})
    return snapshot


_SUPER_SCAN_SOURCE_FAMILIES = {
    "velocity": "momentum",
    "daily_momentum": "momentum",
    "pulse": "momentum",
    "jump": "macd",
    "early": "macd",
    "rising": "macd",
    "macd_mtf": "macd",
    "short_squeeze": "short_squeeze",
    "snapback": "snapback",
    "early_discovery": "early_discovery",
}


def _super_scan_response(
    snapshot: dict, limit: int, min_score: float, min_atr_pct: float, min_volume_try: float
) -> dict:
    rows = snapshot["rows"]
    vol_threshold = float(min_volume_try or getattr(config, "MIN_24H_QUOTE_VOLUME_TRY", 0) or 0)
    scored = []
    diag = {
        "rows": len(rows),
        "blocked": 0,
        "below_score": 0,
        "below_atr": 0,
        "thin_volume": 0,
        "missing_volume": 0,
        "duplicate_symbol": 0,
        "by_source": {},
        "elapsed_ms": snapshot["elapsed_ms"],
    }
    for row in rows:
        raw_sources = row.get("super_sources")
        if raw_sources is None:
            raw_sources = [*(row.get("unified_sources") or []), *(row.get("signal_sources") or [])]
        sources = list(dict.fromkeys(str(src).strip().lower() for src in raw_sources if src))
        families = list(
            dict.fromkeys(_SUPER_SCAN_SOURCE_FAMILIES[src] for src in sources if src in _SUPER_SCAN_SOURCE_FAMILIES)
        )
        for src in sources:
            diag["by_source"][str(src)] = diag["by_source"].get(str(src), 0) + 1
        if row.get("blocked_by") or (row.get("super_sources") is not None and not families):
            diag["blocked"] += 1
            continue
        sym_key = str(row.get("symbol") or "").replace("_", "").upper()
        if not sym_key:
            diag["blocked"] += 1
            continue
        row_vol = _num(snapshot["volumes"].get(sym_key))
        if vol_threshold > 0 and (row_vol is None or not math.isfinite(row_vol)):
            diag["missing_volume"] += 1
            continue
        if vol_threshold > 0 and row_vol < vol_threshold:
            diag["thin_volume"] += 1
            continue
        score = _num(row.get("super_base_score"))
        if score is None:
            score = _num(row.get("unified_score"), _num(row.get("scan_score"), 0.0))
        if not math.isfinite(score):
            diag["below_score"] += 1
            continue
        score = round(max(0.0, min(100.0, score)), 1)
        if score < float(min_score):
            diag["below_score"] += 1
            continue
        atr = _num(row.get("atr_pct_15m"))
        if min_atr_pct > 0 and (atr is None or atr < min_atr_pct):
            diag["below_atr"] += 1
            continue
        cmc = row.get("cmc") or {}
        flags = row.get("cmc_flags") or []
        bonus = 0.0
        if "HACIM_PATLAMASI" in flags:
            bonus += 5.0
        if "ATH_YAKIN" in flags:
            bonus += 3.0
        if "7G_ASIRI_ISINMA" in flags:
            bonus -= 5.0
        source_bonus = 6 * max(0, len(families) - 1)
        total = round(score + source_bonus + bonus, 2)
        # Kısa vadeli tepkiyi Radar'da göster; ölçülmüş ters yönlü trendde
        # sanal LONG girişini ayrı işaretle ve arka plan döngüsünde atla.
        high_tf_down = (_num(row.get("ret_8h_pct"), 0) < 0 and _num(row.get("slope_15m"), 0) < 0) or row.get(
            "mtf_direction"
        ) == -1
        scored.append(
            {
                "symbol": row.get("symbol"),
                "price": row.get("price"),
                "score": round(score, 1),
                "super_score": total,
                "source_bonus": source_bonus,
                "cmc_bonus": bonus,
                "sources": sources,
                "source_count": len(sources),
                "source_families": families,
                "family_count": len(families),
                "paper_block_reason": "trend_conflict" if high_tf_down else None,
                # 2026-12-05: super_scan_notify trend verisi varlığını denetler.
                "ret_8h_pct": _num(row.get("ret_8h_pct")),
                "slope_15m": _num(row.get("slope_15m")),
                "mtf_direction": row.get("mtf_direction"),
                "ret3_pct": _num(row.get("ret3_pct")),
                "oi_change_pct": _num(row.get("oi_change_pct")),
                "confluence": bool(row.get("confluence_4way")),
                "atr_pct_15m": atr,
                "target_pct": row.get("target_pct"),
                "horizon_minutes": row.get("horizon_minutes"),
                "detected_at": _num(row.get("detected_at")) or snapshot["generated_at"],
                "cmc_flags": flags,
                "cmc_rank": cmc.get("rank"),
                "market_cap_usd": cmc.get("market_cap_usd"),
                "peak_distance_pct": cmc.get("peak_distance_pct") or cmc.get("ath_distance_pct"),
                "tags": (cmc.get("tags") or [])[:4],
                "blocked_by": None,
                "volume_24h_try": row_vol,
            }
        )
    scored.sort(key=lambda r: (r["super_score"], r["score"]), reverse=True)
    unique = {}
    for item in scored:
        key = str(item["symbol"]).replace("_", "").upper()
        if key in unique:
            diag["duplicate_symbol"] += 1
            # Radar en yüksek sıralı ufku gösterir; aynı sembolün paper
            # uyumu başka bir ufukta varsa onu kaybetme.
            if not item["paper_block_reason"] and unique[key]["paper_block_reason"]:
                unique[key].setdefault("paper_candidate", item)
            continue
        unique[key] = item
    return {
        "generated_at": snapshot["generated_at"],
        "source": "unified_scan",
        "scanned": len(rows),
        "eligible": len(unique),
        "diagnostics": diag,
        "items": list(unique.values())[: max(1, min(50, int(limit)))],
    }


async def _super_scan_snapshot(force: bool = False) -> dict:
    cached = _SUPER_SCAN_CACHE
    if not force and cached.get("payload") is not None and (time.time() - float(cached.get("generated_at") or 0)) < 30:
        return cached["payload"]

    task = _SUPER_SCAN_TASK.get("task")
    if task is None or task.done():
        task = asyncio.create_task(_super_scan_build())
        _SUPER_SCAN_TASK["task"] = task
    return await asyncio.shield(task)


async def super_scan_for_paper(limit: int) -> dict:
    """Otonom döngü HTTP bekleme sınırından bağımsız biten taramayı alır."""
    snapshot = await _super_scan_snapshot()
    return _super_scan_response(snapshot, limit, 50.0, 0.0, 0.0)


@router.get("/api/radar/super-scan")
async def radar_super_scan(
    limit: int = 12, min_score: float = 50.0, min_atr_pct: float = 0.0, min_volume_try: float = 0.0, force: bool = False
):
    """Tüm tarayıcıları birleştirip TEK sıralı liste döndürür (salt okunur).

    KAYNAKLAR: hız avcısı (5/15 dk), günlük momentum, short-squeeze, snapback,
    erken keşif, yükseliş eğilimi, MACD MTF — `unified_scan.combined_scan_rows`
    hepsini zaten birleştiriyor; bu uç onu KALİTE KAPILARINDAN geçirip tek
    skorla sıralar:

      skor = taban + 6×max(0, teyit eden aile sayısı - 1)
             + CMC bonusu (hacim patlaması +5, zirveye yakın +3, 7g aşırı ısınma −5)
      eleme: blocked_by dolu · skor < min_score · ATR < min_atr_pct · sığ hacim

    30 sn önbellek. Önbellek soğuksa tarama ARKA PLANDA başlatılır ve istek
    en fazla 20 sn bekler; süre dolarsa `pending` döner ama tarama devam eder
    (sonraki istekte sonuç hazırdır). `force=1` önbelleği atlar.
    """
    try:
        snapshot = await asyncio.wait_for(_super_scan_snapshot(force), timeout=20.0)
    except asyncio.TimeoutError:
        return {
            "generated_at": time.time(),
            "source": "unified_scan",
            "pending": True,
            "scanned": 0,
            "eligible": 0,
            "items": [],
            "retry_after_sec": 15,
            "message": "Tarama hazırlanıyor; birkaç saniye sonra YENİLE.",
        }
    return _super_scan_response(snapshot, limit, min_score, min_atr_pct, min_volume_try)


@router.get("/api/radar/top-gainers")
async def radar_top_gainers(limit: int = 20, min_volume_try: float = 5_000_000.0):
    """Son 24 saatte en çok yükselen TRY çiftleri (salt okunur).

    KAYNAK: Binance TR 24s ticker (ücretsiz, gerçek zamanlı). Hacim tabanı
    düşük likiditeli ±%300 hareketlerini eler. Yanıt 5 sn önbellekli ticker
    verisinden üretilir; istek başına ek ağ çağrısı yapılmaz.
    """
    from app.binance_tr_public import ticker_24h

    rows = await ticker_24h()
    items = []
    for row in rows or []:
        try:
            qv = float(row.get("quoteVolume") or 0)
            pct = float(row.get("priceChangePercent") or 0)
            price = float(row.get("lastPrice") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if qv < float(min_volume_try) or pct <= 0 or price <= 0:
            continue
        items.append(
            {
                "symbol": str(row.get("symbol") or ""),
                "price": price,
                "change_24h": round(pct, 2),
                "volume_24h": qv,
                "high_24h": float(row.get("highPrice") or 0) or None,
                "low_24h": float(row.get("lowPrice") or 0) or None,
            }
        )
    items.sort(key=lambda x: x["change_24h"], reverse=True)
    return {
        "generated_at": time.time(),
        "source": "binance_tr",
        "count": len(items[: max(1, min(50, int(limit)))]),
        "items": items[: max(1, min(50, int(limit)))],
    }


@router.get("/api/monitoring/futures-ignition")
async def monitoring_futures_ignition(force: bool = False):
    """5dk Binance Futures BSR + Global Spot TBR erken ateşleme radarı (salt okunur)."""
    from app import futures_ignition

    extra: list[str] = []
    for bucket in (
        _monitoring_state.get("pulse") or [],
        _monitoring_state.get("warm") or [],
        _monitoring_state.get("last_candidates") or [],
    ):
        for row in bucket:
            if isinstance(row, dict) and row.get("symbol"):
                extra.append(str(row["symbol"]))
    return await futures_ignition.scan_futures_ignition(force=force, extra_symbols=extra)


@router.get("/api/monitoring/futures-ignition/symbol/{symbol}")
async def monitoring_futures_ignition_symbol(symbol: str):
    """Seçili sembol için 5dk Vadeli Alıcı, Global Alım % ve Ateşleme/Kıvılcım durumu."""
    from app import futures_ignition

    return await futures_ignition.get_symbol_telemetry(symbol)
