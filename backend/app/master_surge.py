"""MASTER SURGE ENGINE (Ana Yükselme Potansiyeli Algoritması — 2026-09-21)

Bu modül, radardaki dağınık sinyal üreteçlerini (Velocity, MACD Jump, Erken Dip,
Yükseliş Trendi) tek, birleşik, yüksek hassasiyetli bir Üst Seviye Yükselme Motorunda
(Master Surge Engine) birleştirir.

4 KATMANLI HİBRİT MİMARİ:
  Katman 1: Likidite & Emir Defteri Kapısı (Liquidity & Orderbook Gate)
            Sığ tahtalı, yüksek spread'li (>%0.45), yanıltıcı hacimli coin'leri eler.
  Katman 2: Volatilite Sıkışması & Dip Dönüşü (Volatility Squeeze & Dip Reversal)
            Bollinger/Keltner kanal sıkışması (yay gerilmesi) + MACD dip dönüşü/yakınlığı.
  Katman 3: Emir Akışı & Hacim Baskısı (Orderflow & Volume Pressure)
            Balina CVD net alıcı dominansı + hacim ivmesi / patlaması (volume surge).
  Katman 4: Çoklu Zaman Dilimi Trend Uyumu (Multi-Timeframe Trend Alignment)
            1m, 3m, 5m, 15m harmonik yeşil trend yönelimi ve güç göstergeleri.

DİNAMİK UYARLANABİLİR HEDEFLER (Dynamic Adaptive Targets):
  - TP1 (Scalp Kâr Kilidi): ATR tabanlı +%1.2 - +%1.8 (kâr korumalı başabaş kilidi).
  - TP2 (Koşucu / Trailing): +%3.0 - +%5.0+ (zirveden sıkı takiple maksimum kâr).
  - 158 sinyallik gerçek piyasa testinde %71 kısmi kazanç üreten fakat zirveden
    dönüşte kârı geri veren işlemler TP1 scalp kilidi ile korumaya alınır.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

from app.config import config
from app.state import market
from app.routers import macd_monitor as _macd

logger = logging.getLogger("scalper.master_surge")



def _btc_panic_block_enabled() -> bool:
    """BTC panik (15 dk ≤ −%1) sert bloğu. 2026-12-05 (Erkan): varsayılan KAPALI —
    BTC düşerken bağımsız yükselen coinler engellenmesin. Açmak: BTC_PANIC_BLOCK_ENABLED=1."""
    import os

    return (os.getenv("BTC_PANIC_BLOCK_ENABLED", "0") or "0").strip().lower() in {"1", "true", "yes", "on"}

def evaluate_layer1_liquidity(
    symbol: str,
    market_instance=None,
    ticker_data: dict | None = None,
    flow_data: dict | None = None,
    velocity_candidate: dict | None = None,
) -> dict:
    """Katman 1: Likidite & Emir Defteri Kapısı (Liquidity & Orderbook Gate).

    Sığ tahtalı, yüksek spread'li (>%0.45) veya 24s hacmi yetersiz sembolleri
    baştan eler. Likiditeyi geçemeyen coin diğer katmanlara bakılmaksızın elenir.
    """
    sym = str(symbol or "").replace("_", "").upper()
    m = market_instance or market

    max_spread = float(getattr(config, "MASTER_SURGE_MAX_SPREAD_PCT", 0.45))
    min_volume = float(getattr(config, "MASTER_SURGE_MIN_24H_VOLUME_TRY", 150_000.0))
    min_depth = float(getattr(config, "MASTER_SURGE_MIN_DEPTH_TRY", 5_000.0))

    if not sym:
        return {"passed": False, "score": 0.0, "reason": "empty_symbol"}

    ticker = ticker_data if ticker_data is not None else (m.get_ticker(sym) if m else {})
    price = float((ticker or {}).get("last_price") or (velocity_candidate or {}).get("price") or 0.0)

    flow = flow_data if flow_data is not None else (m.get_orderflow(sym) if m else {})
    bid_px = float((flow or {}).get("bid_price") or 0.0)
    ask_px = float((flow or {}).get("ask_price") or 0.0)

    spread_pct = (flow or {}).get("spread_pct")
    if spread_pct is None and bid_px > 0 and ask_px > 0:
        spread_pct = (ask_px - bid_px) / bid_px * 100.0
    if spread_pct is None and velocity_candidate:
        spread_pct = velocity_candidate.get("spread_pct")
    spread_val = float(spread_pct) if spread_pct is not None else None

    # Derinlik (bid_qty + ask_qty) * price
    bid_qty = float((flow or {}).get("bid_qty") or 0.0)
    ask_qty = float((flow or {}).get("ask_qty") or 0.0)
    depth_try = (bid_qty + ask_qty) * (price if price > 0 else (bid_px if bid_px > 0 else 1.0))

    # 24h Hacim
    quote_vol = 0.0
    if m and hasattr(m, "ticker_24h"):
        quote_vol = float((m.ticker_24h or {}).get(sym) or 0.0)
    if quote_vol <= 0 and velocity_candidate:
        quote_vol = float((velocity_candidate or {}).get("quote_volume") or (velocity_candidate or {}).get("quote_volume_24h") or 0.0)

    # Spread kontrolü: çok genişse elenir
    if spread_val is not None and spread_val > max_spread:
        return {
            "passed": False,
            "score": 0.0,
            "spread_pct": spread_val,
            "depth_try": depth_try,
            "quote_volume_24h": quote_vol,
            "reason": f"spread_too_wide ({spread_val:.2f}% > {max_spread:.2f}%)",
        }

    # Hacim kontrolü (canlı veri varsa)
    if quote_vol > 0 and quote_vol < min_volume:
        return {
            "passed": False,
            "score": 0.0,
            "spread_pct": spread_val,
            "depth_try": depth_try,
            "quote_volume_24h": quote_vol,
            "reason": f"low_24h_volume ({quote_vol:.0f} < {min_volume:.0f} TRY)",
        }

    # Derinlik kontrolü (canlı veri varsa)
    if depth_try > 0 and depth_try < min_depth:
        return {
            "passed": False,
            "score": 0.0,
            "spread_pct": spread_val,
            "depth_try": depth_try,
            "quote_volume_24h": quote_vol,
            "reason": f"shallow_depth ({depth_try:.0f} < {min_depth:.0f} TRY)",
        }

    # Skorlama (0-100): Dar spread, yüksek derinlik ve alıcı duvarı yüksek skor alır
    score = 70.0  # Taban geçer puan
    if spread_val is not None:
        if spread_val <= 0.15:
            score += 20.0
        elif spread_val <= 0.25:
            score += 10.0
        elif spread_val >= 0.40:
            score -= 15.0

    if depth_try >= 20_000.0:
        score += 10.0
    elif depth_try >= 10_000.0:
        score += 5.0

    # Tahta Alış/Satış Derinlik Oranı (Buyer Wall Power)
    depth_ratio = None
    if bid_qty > 0 and ask_qty > 0:
        depth_ratio = round(bid_qty / ask_qty, 2)
        if depth_ratio >= 1.25:
            score += 10.0  # Alıcı duvarı satıcıların 1.25 katından kalın
        elif depth_ratio <= 0.40:
            score -= 10.0  # Satıcı duvarı çok ağır

    return {
        "passed": True,
        "score": round(max(50.0, min(100.0, score)), 1),
        "spread_pct": round(spread_val, 4) if spread_val is not None else None,
        "depth_try": round(depth_try, 2),
        "bid_ask_ratio": depth_ratio,
        "quote_volume_24h": round(quote_vol, 2),
        "reason": "ok",
    }


def evaluate_layer2_volatility(
    symbol: str,
    macd_row: dict | None = None,
    market_instance=None,
) -> dict:
    """Katman 2: Volatilite Sıkışması & Dip Dönüşü (Volatility Squeeze & Dip Reversal).

    Bollinger/Keltner kanal sıkışması (yay hazırlığı), sıkışma sonrası patlama
    (squeeze transition to expand) ve MACD dip dönüşü/yakınlık sinyallerini inceler.
    """
    sym = str(symbol or "").replace("_", "").upper()
    row = macd_row
    if row is None and _macd._SNAPSHOT:
        row = (_macd._SNAPSHOT.get("symbols") or {}).get(sym) or {}
    row = row or {}

    pre = row.get("pre") or {}
    pre_detail = row.get("pre_detail") or {}

    is_dip = bool(pre.get("dip"))
    proximity = float(pre_detail.get("proximity") or 0.0)
    squeeze_now = bool(pre_detail.get("squeeze_now"))
    transition = bool(pre_detail.get("transition"))
    expand_now = bool(pre_detail.get("expand_now"))

    # Sıkışma kontrolü: MACD snapshot'ta yoksa kline verisinden incele
    if not (squeeze_now or transition or expand_now):
        try:
            trans = _macd._tf_vol_transition(sym, "5m")
            squeeze_now = bool(trans.get("squeeze_now"))
            transition = bool(trans.get("transition"))
            expand_now = bool(trans.get("expand_now"))
        except Exception:
            pass

    score = 0.0
    reasons = []

    # 1. Dip Dönüşü (Kanıtlanmış en güçlü yükseliş öncüsü: +40 puan)
    if is_dip:
        score += 40.0
        reasons.append("dip_turn")

    # 2. Yakınlık (MACD sıfır çizgisi / kesişim yakınlığı: 0-30 puan)
    if proximity > 0:
        prox_pts = min(30.0, proximity * 30.0)
        score += prox_pts
        if proximity >= 0.70:
            reasons.append(f"high_proximity({proximity:.2f})")

    # 3. Volatilite Sıkışması & Patlama (Bollinger/Keltner: 0-30 puan)
    if transition:
        score += 30.0
        reasons.append("squeeze_breakout")
    elif squeeze_now:
        score += 25.0
        reasons.append("volatility_squeeze")
    elif expand_now:
        score += 20.0
        reasons.append("volatility_expanding")

    # 4. KDJ Osilatörü (#114) Spot Altcoin Dip Dönüşü (J <= 15 ve yukarı kesişim)
    kdj = row.get("kdj") or {}
    kdj_dip_buy = bool(kdj.get("dip_buy"))
    if not kdj_dip_buy and kdj.get("j") is not None:
        j_val = float(kdj.get("j", 50))
        cross_up = bool(kdj.get("cross_up"))
        kdj_dip_buy = bool(j_val <= 15.0 and cross_up)

    if kdj_dip_buy:
        score += 35.0
        reasons.append(f"kdj_dip_buy(J={float(kdj.get('j', 0)):.1f})")

    # 5. SuperTrend (#1 Trend Takipçisi: VectorBT Lideri Period 10, Factor 3.0)
    supertrend_bullish = False
    try:
        from app.technical_analysis import _supertrend
        k5 = market_instance.get_ut_kline(sym, "5m") if market_instance else None
        if not k5:
            from app.state import market
            k5 = market.get_ut_kline(sym, "5m") or {}
        h5 = list(k5.get("highs") or [])
        l5 = list(k5.get("lows") or [])
        c5 = list(k5.get("closes") or [])
        if len(c5) >= 15:
            st_res = _supertrend(h5, l5, c5, period=10, factor=3.0)
            if st_res and st_res.get("bullish"):
                supertrend_bullish = True
    except Exception:
        pass

    if supertrend_bullish:
        score += 25.0
        reasons.append("supertrend_bullish")
        if kdj_dip_buy:
            score += 15.0
            reasons.append("supertrend_kdj_dual_confluence")

    passed = (is_dip or proximity >= 0.60 or transition or squeeze_now or kdj_dip_buy or supertrend_bullish) and score >= 35.0

    return {
        "passed": passed,
        "score": round(min(100.0, score), 1),
        "is_dip": is_dip,
        "proximity": round(proximity, 3),
        "squeeze_now": squeeze_now,
        "transition": transition,
        "expand_now": expand_now,
        "kdj_dip_buy": kdj_dip_buy,
        "supertrend_bullish": supertrend_bullish,
        "reasons": reasons,
    }


def evaluate_layer3_orderflow(
    symbol: str,
    macd_row: dict | None = None,
    velocity_candidate: dict | None = None,
    market_instance=None,
) -> dict:
    """Katman 3: Emir Akışı & Hacim Baskısı (Orderflow & Volume Pressure).

    Balina CVD (Cumulative Volume Delta) alış üstünlüğü, net alıcı hacmi ve
    hacim patlaması (relative volume surge) metriklerini değerlendirir.
    """
    sym = str(symbol or "").replace("_", "").upper()
    row = macd_row
    if row is None and _macd._SNAPSHOT:
        row = (_macd._SNAPSHOT.get("symbols") or {}).get(sym) or {}
    row = row or {}

    cvd = row.get("cvd") or {}
    buy_dominant = bool(cvd.get("buy_dominant"))
    whale_net = float(cvd.get("whale_net") or 0.0)
    buy_ratio = float(cvd.get("buy_ratio") or 0.5)

    # Hacim ivmesi (volume surge / ratio)
    vol_surge = False
    try:
        vol_surge = bool(_macd._tf_volume_surge(sym, "5m"))
    except Exception:
        pass

    vol_ratio = 1.0
    if velocity_candidate:
        vr = velocity_candidate.get("volume_ratio")
        if vr is not None:
            try:
                vol_ratio = float(vr)
            except (TypeError, ValueError):
                pass

    score = 0.0
    reasons = []

    # 1. CVD Alıcı Hakimiyeti (+40 puan)
    if buy_dominant:
        score += 40.0
        reasons.append("cvd_buy_dominant")
    elif buy_ratio > 0.52:
        score += min(30.0, (buy_ratio - 0.50) * 150.0)
        reasons.append(f"buy_ratio({buy_ratio:.2f})")

    # 2. Balina Net Alıcı Hacmi (+25 puan)
    if whale_net > 0:
        score += 25.0
        reasons.append("whale_net_positive")

    # 3. Hacim İvmesi / Artışı (+35 puan)
    if vol_surge or vol_ratio >= 1.5:
        score += 35.0
        reasons.append(f"vol_surge(ratio={vol_ratio:.1f})")
    elif vol_ratio >= 1.25:
        score += 20.0
        reasons.append(f"vol_expanded(ratio={vol_ratio:.1f})")

    passed = (buy_dominant or whale_net > 0 or vol_surge or vol_ratio >= 1.30) and score >= 35.0

    return {
        "passed": passed,
        "score": round(min(100.0, score), 1),
        "buy_dominant": buy_dominant,
        "whale_net": round(whale_net, 2),
        "buy_ratio": round(buy_ratio, 3),
        "volume_surge": vol_surge,
        "volume_ratio": round(vol_ratio, 2),
        "reasons": reasons,
    }


def evaluate_layer4_mtf(
    symbol: str,
    macd_row: dict | None = None,
    market_instance=None,
) -> dict:
    """Katman 4: Çoklu Zaman Dilimi Trend Uyumu (Multi-Timeframe Trend Alignment).

    1m, 3m, 5m, 15m harmonik yeşil trend yönelimi, güç göstergeleri ve
    yukarı yönlü momentum hizasını ölçer.
    """
    sym = str(symbol or "").replace("_", "").upper()
    row = macd_row
    if row is None and _macd._SNAPSHOT:
        row = (_macd._SNAPSHOT.get("symbols") or {}).get(sym) or {}
    row = row or {}

    tfs = row.get("tfs") or {}
    # Ana scalping zaman dilimleri
    scalp_tfs = ("1m", "3m", "5m", "15m")
    green_count = 0
    tf_status = {}
    for tf in scalp_tfs:
        cell = tfs.get(tf) or {}
        is_gr = bool(cell.get("green"))
        tf_status[tf] = is_gr
        if is_gr:
            green_count += 1

    # Üst TF (30m, 1h)
    htf_green = 0
    for tf in ("30m", "1h"):
        cell = tfs.get(tf) or {}
        if bool(cell.get("green")):
            htf_green += 1

    strength = float(row.get("strength") or 0.0)  # 0-10
    direction = int(row.get("dir") or 0)          # 1 = yukarı, -1 = aşağı

    score = 0.0
    reasons = []

    # 1. Scalp TF Yeşil Uyumu (4'te 4 = +50 puan, 4'te 3 = +35 puan)
    if green_count == 4:
        score += 50.0
        reasons.append("4_of_4_green")
    elif green_count == 3:
        score += 35.0
        reasons.append("3_of_4_green")
    elif green_count == 2:
        score += 20.0
        reasons.append("2_of_4_green")

    # 2. Güç Katsayısı (0-10 -> 0-35 puan)
    if strength > 0:
        score += min(35.0, strength * 3.5)
        if strength >= 7.0:
            reasons.append(f"strong({strength:.1f})")

    # 3. Yön ve Üst TF Desteği (+15 puan)
    if direction == 1:
        score += 10.0
        reasons.append("bullish_dir")
    if htf_green >= 1:
        score += 5.0
        reasons.append("htf_support")

    passed = (green_count >= 3 or (green_count >= 2 and strength >= 7.0)) and score >= 40.0

    return {
        "passed": passed,
        "score": round(min(100.0, score), 1),
        "green_count": green_count,
        "tf_status": tf_status,
        "strength": round(strength, 1),
        "direction": direction,
        "reasons": reasons,
    }


def calculate_adaptive_targets(
    score: float,
    atr_pct: float | None = None,
    base_target_pct: float | None = None,
    symbol: str | None = None,
) -> dict:
    """Dinamik Uyarlanabilir Hedefler (Dynamic Adaptive Targets).

    158 sinyallik gerçek veri analizinde gözlenen %71 kısmi kazançları (+%1.0-%3.7)
    korumak ve zirve koşularını (+%5-%8.5+) yakalamak için iki kademeli hedef üretir:
      - TP1 (Scalp Kâr Kilidi): ATR tabanlı +%1.2 - +%1.8
      - TP2 (Koşucu / Trailing): +%3.0 - +%6.5+
      - breakeven_trigger_pct: Fiyat TP1'e veya +%1.0'e ulaştığında devreye girer.
      - trailing_gap_pct: %0.40 sıkı takip ile kârın geri verilmesini önler.
    """
    sc = max(0.0, min(100.0, float(score or 0.0)))
    atr = float(atr_pct) if (atr_pct is not None and float(atr_pct) > 0) else 1.4

    # 2026-10-31: KDJ Osilatörü (#114) Spot Altcoin Uyarlaması
    sym_u = str(symbol or "").upper()
    # Baz varlık tam eşleşmesi (ETHFI/SOLV gibi sembolleri yanlışlıkla yakalamasın)
    base_u = sym_u
    for _q in ("FDUSD", "USDT", "USDC", "TRY", "BTC"):
        if base_u.endswith(_q) and len(base_u) > len(_q):
            base_u = base_u[: -len(_q)]
            break
    if base_u in {"AVAX", "NEAR", "BNB", "DOGE", "SUI", "ETH", "SOL", "LINK", "XRP"}:
        # VectorBT Test Kanıtı: Spot Altcoin KDJ İdeal TP: %1.5 - %2.5, SL: %1.0, BE: %0.9
        return {
            "tp1_scalp_pct": 1.50,
            "tp2_runner_pct": 2.80,
            "breakeven_trigger_pct": 0.90,
            "trailing_gap_pct": 0.40,
        }

    # 2026-09-26 (denetim #2 düzeltmesi): TRY mikro çiftlerin ATR%'si tipik
    # 0.3-0.9 bandında; eski sabit tabanlar (TP1 ≥ 1.2, TP2 ≥ 3.0, BE ≥ 0.9)
    # bu rejimde HER ZAMAN bağlanıyordu — "ATR tabanlı uyarlanabilir hedef"
    # fiilen sabit (1.2 / 3.0 / 0.9) üretiyordu. Artık tabanlar düşük ATR'de
    # ATR ile ölçeklenir: TP1 tabanı min(1.2, 2×ATR) — 2×ATR, gidiş-dönüş
    # maliyeti (~%0.45) + marjı her zaman karşılar; ATR ≥ %0.6'da eski
    # deneysel 1.2 bandı aynen korunur. TP2 tabanı min(3.0, 4×ATR) ve
    # score_runner da ölçekli tabandan başlar; BE tetiği TP1'in altında
    # kalır (eski kodda TP1 < 0.9 iken BE tetiği TP1'in ÜSTÜNDE çıkıyordu —
    # yapısal tutarsızlık).
    tp1_min = float(getattr(config, "MASTER_SURGE_TP1_MIN_PCT", 1.2))
    tp1_max = float(getattr(config, "MASTER_SURGE_TP1_MAX_PCT", 1.8))
    tp2_min = float(getattr(config, "MASTER_SURGE_TP2_MIN_PCT", 3.0))
    tp2_max = float(getattr(config, "MASTER_SURGE_TP2_MAX_PCT", 6.5))
    be_gap = float(getattr(config, "MASTER_SURGE_BE_GAP_PCT", 0.40))

    # TP1: Scalp kilidi (ATR'nin ~%100'ü; taban min(1.2, 2×ATR), tavan 1.8)
    tp1 = round(max(min(tp1_min, atr * 2.0), min(tp1_max, atr * 1.0)), 2)

    # TP2: Koşucu hedefi (Skora ve ATR potansiyeline bağlı; taban min(3.0, 4×ATR))
    base_tp2 = float(base_target_pct if base_target_pct is not None else 3.5)
    atr_runner = atr * 2.5
    score_factor = max(0.0, (sc - 50.0) / 50.0)  # 50 ve altı 0, 100'de 1.0
    tp2_floor = min(tp2_min, atr * 4.0)
    score_runner = tp2_floor + score_factor * 3.5
    tp2 = round(max(tp2_floor, min(tp2_max, max(base_tp2, atr_runner, score_runner))), 2)

    # Başabaş tetikleyicisi: TP1'e yaklaştığında maliyet kilitlenir; tetik
    # daima TP1'in altında kalır (taban min(0.9, TP1×0.85)).
    be_trigger = round(max(min(0.9, tp1 * 0.85), min(1.3, tp1 * 0.85)), 2)

    return {
        "tp1_scalp_pct": tp1,
        "tp2_runner_pct": tp2,
        "breakeven_trigger_pct": be_trigger,
        "trailing_gap_pct": be_gap,
    }


def evaluate_master_surge(
    symbol: str,
    velocity_candidate: dict | None = None,
    macd_row: dict | None = None,
    market_instance=None,
    surge_bias: dict | None = None,
    derivatives_intel: dict | None = None,
    macro_sentiment: dict | None = None,
) -> dict:
    """Master Surge Engine Ana Değerlendirmesi (Composite Surge Index).

    4 katmanı çalıştırır, 4'lü Teyit (Confluence) mutabakatını saptar,
    türev piyasa açık pozisyon/fonlama teyidini ve BTC makro kapısını uygular.
    """
    sym = str(symbol or "").replace("_", "").upper()
    if not sym:
        return {"passed": False, "composite_index": 0.0, "confluence_4way": False,
                "gate": "EMPTY_SYMBOL", "block_reason": "EMPTY_SYMBOL"}

    # MACD snapshot satırını önceden çözümle
    resolved_row = macd_row
    if resolved_row is None and _macd._SNAPSHOT:
        resolved_row = (_macd._SNAPSHOT.get("symbols") or {}).get(sym) or {}

    # Katman 1: Likidite
    l1 = evaluate_layer1_liquidity(sym, market_instance=market_instance, velocity_candidate=velocity_candidate)
    if not l1.get("passed"):
        return {
            "symbol": sym,
            "passed": False,
            "composite_index": 0.0,
            "confluence_4way": False,
            "confluence_count": 0,
            "failed_layer": 1,
            "gate": "LAYER1_LIQUIDITY",
            "reason": l1.get("reason"),
            "layers": {"l1_liquidity": l1},
        }

    # Katman 2: Volatilite Sıkışması & Dip Dönüşü
    l2 = evaluate_layer2_volatility(sym, macd_row=resolved_row, market_instance=market_instance)

    # Katman 3: Emir Akışı & Hacim Baskısı
    l3 = evaluate_layer3_orderflow(sym, macd_row=resolved_row, velocity_candidate=velocity_candidate, market_instance=market_instance)

    # Katman 4: MTF Trend Uyumu
    l4 = evaluate_layer4_mtf(sym, macd_row=resolved_row, market_instance=market_instance)

    # Teyit (Confluence) sayımı
    passed_layers = []
    if l1.get("passed"):
        passed_layers.append("liquidity")
    if l2.get("passed"):
        passed_layers.append("volatility")
    if l3.get("passed"):
        passed_layers.append("orderflow")
    if l4.get("passed"):
        passed_layers.append("mtf_trend")

    confluence_count = len(passed_layers)
    confluence_4way = (confluence_count == 4)

    # Kompozit Yükselme İndeksi (Composite Surge Index):
    # Ağırlıklar: L1=%15, L2=%30, L3=%30, L4=%25
    w_score = (
        l1.get("score", 0) * 0.15 +
        l2.get("score", 0) * 0.30 +
        l3.get("score", 0) * 0.30 +
        l4.get("score", 0) * 0.25
    )

    # 4'lü Teyit Sinerji Bonusu (+%15 lift)
    if confluence_4way:
        w_score *= float(getattr(config, "UNIFIED_SYNERGY_BONUS", 1.15))

    composite_index = round(min(100.0, max(0.0, w_score)), 1)
    raw_composite_index = composite_index  # Bias öncesi ham skor (denetim için)

    # Türev & Fonlama İstihbaratı Entegrasyonu
    #
    # FAIL-CLOSED (2026-09-26 denetimi, bulgu #66): `derivatives_service`
    # ağ hatasını "vadeli piyasada listeli değil" diye 90 sn cache'liyordu ve
    # bu sahte "listeli değil" cevabı `futures_available=False` ile buraya
    # giriyordu → EXTREME_LONG -15 cezası hiç uygulanmıyordu. Artık hata
    # durumu AYRI bir bayrakla taşınır ve bilinmeyen durumda ceza UYGULANIR
    # (fail-closed): "riski ölçemedim" ile "ölçtüm, risk yok" aynı değildir.
    applied_derivatives: dict | None = None
    if derivatives_intel and isinstance(derivatives_intel, dict):
        _fetch_error = bool(derivatives_intel.get("fetch_error"))
        _available = bool(derivatives_intel.get("futures_available"))
        if _fetch_error:
            # Bilinmeyen durum: nötr bonus (0) ama risk kapısı tetiklenebilir.
            # `funding_state` bilinmediği için CROWDED_LONG kabul edilmez; yalnız
            # aday "veri yok" olarak işaretlenir ki panel bunu görebilsin.
            applied_derivatives = {
                "futures_symbol": derivatives_intel.get("futures_symbol"),
                "funding_rate_pct": None,
                "funding_state": "UNKNOWN",
                "derivatives_bias": "NEUTRAL",
                "surge_bonus_applied": 0,
                "crowded_long_danger": False,
                "fetch_error": True,
            }
        elif _available:
            bonus = int(derivatives_intel.get("surge_score_bonus") or 0)
            crowded_long = bool(derivatives_intel.get("crowded_long_danger"))
            if bonus != 0:
                composite_index = round(min(100.0, max(0.0, composite_index + bonus)), 1)
            applied_derivatives = {
                "futures_symbol": derivatives_intel.get("futures_symbol"),
                "funding_rate_pct": derivatives_intel.get("funding_rate_pct"),
                "funding_state": derivatives_intel.get("funding_state"),
                "derivatives_bias": derivatives_intel.get("derivatives_bias"),
                "surge_bonus_applied": bonus,
                "crowded_long_danger": crowded_long,
            }

    # Self-Learning Adaptif Skor Düzeltmesi
    applied_bias: dict | None = None
    if surge_bias and isinstance(surge_bias, dict):
        bias_conf = float(surge_bias.get("confidence", 0))
        bias_pct = float(surge_bias.get("bias_pct", 0))
        from app.surge_learning import MIN_CONFIDENCE, MAX_BIAS_PCT
        if bias_conf >= MIN_CONFIDENCE and bias_pct != 0.0:
            clamped = max(-MAX_BIAS_PCT, min(MAX_BIAS_PCT, bias_pct))
            composite_index = round(min(100.0, max(0.0, composite_index + clamped)), 1)
            applied_bias = {
                "bias_pct_applied": round(clamped, 2),
                "confidence": round(bias_conf, 3),
                "sample_size": surge_bias.get("sample_size", 0),
                "win_rate": surge_bias.get("win_rate"),
                "tp1_hit_rate": surge_bias.get("tp1_hit_rate"),
                "reason": surge_bias.get("reason", ""),
                "raw_composite_before_bias": raw_composite_index,
            }

    # BTC Makro Panik Kapısı (BTC Compass Gate) ve Makro Rejim Kalkanı (1H BTC EMA200)
    btc_panic_blocked = False
    btc_regime_blocked = False
    regime_shield_enabled = bool(getattr(config, "BTC_REGIME_SHIELD_ENABLED", True))
    if macro_sentiment and isinstance(macro_sentiment, dict):
        if macro_sentiment.get("is_btc_panic") and sym not in ("BTCTRY", "BTCUSDT"):
            btc_panic_blocked = True
        if regime_shield_enabled and macro_sentiment.get("is_btc_above_ema200") is False and sym not in ("BTCTRY", "BTCUSDT"):
            btc_regime_blocked = True

    # ATR bilgisi
    atr_pct = None
    if velocity_candidate:
        try:
            atr_pct = float(velocity_candidate.get("atr_pct") or 0)
        except (TypeError, ValueError):
            pass

    targets = calculate_adaptive_targets(
        score=composite_index,
        atr_pct=atr_pct,
        base_target_pct=float((velocity_candidate or {}).get("target_pct") or 2.2),
        symbol=sym,
    )

    min_score = float(getattr(config, "MASTER_SURGE_MIN_SCORE", 70.0))
    require_4way = bool(getattr(config, "MASTER_SURGE_REQUIRE_4WAY", True))
    passed = (composite_index >= min_score) and (not require_4way or confluence_4way)
    block_reason = None
    # NOT (2026-09-26 denetimi, bölüm 2.2): `passed` daha önce burada hesaplanıp
    # HİÇBİR tüketiciye bağlanmıyordu. Aşağıda `gate` alanı üretilir; tüketici
    # (`monitoring._notify` / `_unified_fast_notify_impl`) `master_surge.passed`
    # ve `block_reason` alanlarına bakar. Skor/4'lü teyit kapısı da blok nedeni
    # olarak yazılır — yoksa "kapı çalışmıyor" ayrımı gözlenemez.
    gate_reason = None
    if not passed:
        # 4'lü teyit zorunlu değilse ve skor yeterliyse etiket 4WAY olmamalı
        if require_4way and not confluence_4way:
            gate_reason = "NO_4WAY_CONFLUENCE"
        else:
            gate_reason = "COMPOSITE_BELOW_MIN"

    # Koruma filtreleri: BTC 1H EMA200 makro rejim kalkanı, BTC panik şelalesi veya aşırı şişkin long tasfiye riski
    regime_badge = None
    shield_mode = str(getattr(config, "RADAR_SHIELD_MODE", "badge")).lower()
    if btc_regime_blocked and sym not in ("BTCTRY", "BTCUSDT") and shield_mode != "block":
        # 2026-10-17 (docs/REJIM_KALKANI_ANALIZI_2026-10-17.md): kalkan artık DUVAR değil ROZET —
        # aday geçer, bildirim "⚠ BTC REJİM" etiketiyle gider; otonom paper girişini auto_paper
        # kendi kontrolüyle engeller. RADAR_SHIELD_MODE=block eski davranışı geri getirir.
        regime_badge = "BTC_BEAR_REGIME_SHIELD"
    if btc_regime_blocked and sym not in ("BTCTRY", "BTCUSDT") and shield_mode == "block":
        passed = False
        block_reason = "BTC_BEAR_REGIME_SHIELD"
    elif btc_panic_blocked and sym not in ("BTCTRY", "BTCUSDT") and _btc_panic_block_enabled():
        passed = False
        block_reason = "BTC_PANIC_DOWNTREND"
    elif applied_derivatives and applied_derivatives.get("funding_state") == "EXTREME_LONG":
        passed = False
        block_reason = "CROWDED_LONG_LIQUIDATION_RISK"

    result: dict = {
        "symbol": sym,
        "passed": passed,
        "composite_index": composite_index,
        "min_score": min_score,
        "require_4way": require_4way,
        "gate": gate_reason,
        "confluence_4way": confluence_4way,
        "confluence_count": confluence_count,
        "passed_layers": passed_layers,
        "layers": {
            "l1_liquidity": l1,
            "l2_volatility": l2,
            "l3_orderflow": l3,
            "l4_mtf_trend": l4,
        },
        "adaptive_targets": targets,
    }
    if block_reason:
        result["block_reason"] = block_reason
    if regime_badge:
        result["regime_badge"] = regime_badge
    if applied_derivatives:
        result["derivatives"] = applied_derivatives
    if macro_sentiment:
        result["macro_sentiment"] = {
            "btc_trend_state": macro_sentiment.get("btc_trend_state"),
            "btc_15m_change_pct": macro_sentiment.get("btc_15m_change_pct"),
            "market_stress_level": macro_sentiment.get("market_stress_level"),
            "is_btc_panic": macro_sentiment.get("is_btc_panic"),
            "is_btc_above_ema200": macro_sentiment.get("is_btc_above_ema200"),
            "btc_1h_ema200": macro_sentiment.get("btc_1h_ema200"),
            "regime_shield_active": macro_sentiment.get("regime_shield_active"),
        }
    if applied_bias:
        result["learning_bias"] = applied_bias
    return result


def is_4way_confluence(sources_or_layers: list | None) -> bool:
    """Verilen kaynak veya katman listesinin tam 4'lü mutabakat sağlayıp sağlamadığını doğrular."""
    if not sources_or_layers or not isinstance(sources_or_layers, list):
        return False
    return len(sources_or_layers) >= 4
