"""Uygulamada bulunmayan ama analiz için gereken dış veriler (salt-okunur LLM araçları).

Sohbet asistanı analiz yaparken yalnız uygulamanın kendi motorlarına bağımlı
kalmasın diye üç genel kaynak eklenir:

* ``get_coin_fundamentals``  — CoinGecko: piyasa değeri, FDV, dolaşım oranı, ATH mesafesi.
* ``get_global_crypto_market`` — CoinGecko /global: toplam piyasa değeri, BTC/ETH hâkimiyeti.
* ``get_global_price_check`` — Binance Global USDT paritesi ile TR fiyatının farkı.

Güvenlik: yalnız SABİT, bilinen sunuculara istek atılır (SSRF yok); modele
dönen metinler veridir, talimat değildir. Her çağrı kısa zaman aşımı ve
önbellekle sınırlıdır; hata durumunda ``ok: False`` döner, tahmin üretilmez.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

COINGECKO = "https://api.coingecko.com/api/v3"
BINANCE_GLOBAL_BASES = ("https://api.binance.me", "https://api.binance.com")
_TIMEOUT = 6.0
_CACHE_TTL = {"fundamentals": 300.0, "global": 300.0, "price_check": 15.0}
_cache: dict[str, tuple[float, dict]] = {}

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,15}$")

EXTERNAL_INTEL_TOOLS = [
    {"type": "function", "function": {
        "name": "get_coin_fundamentals",
        "description": (
            "Uygulamada olmayan temel veriler: coinin dolar piyasa değeri, tam seyreltilmiş değeri (FDV), "
            "dolaşımdaki/toplam arz oranı, zirveye (ATH) ve dibe uzaklık, 7/30 günlük değişim (CoinGecko). "
            "Düşük dolaşım oranı gelecekte satış baskısı (kilit açılımı) riskini anlamak için kullanılır. Salt okunur."),
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}}},
    {"type": "function", "function": {
        "name": "get_global_crypto_market",
        "description": (
            "Tüm kripto piyasasının genel durumu: toplam piyasa değeri, 24 saatlik değişim, Bitcoin ve Ethereum "
            "hâkimiyeti (CoinGecko). Altcoin analizinde piyasanın genel yönünü görmek için kullanılır. Salt okunur."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_global_price_check",
        "description": (
            "Binance Global'deki USDT fiyatı ile Binance TR TRY fiyatını karşılaştırır: TR'de prim/iskonto yüzdesi, "
            "global 24 saatlik değişim ve hacim. Küresel piyasanın TR'den önde mi geride mi olduğunu gösterir. Salt okunur."),
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}}},
]
EXTERNAL_INTEL_TOOL_NAMES = frozenset(t["function"]["name"] for t in EXTERNAL_INTEL_TOOLS)


def _base_symbol(value) -> str:
    """``INITTRY`` / ``INIT_TRY`` / ``init`` → ``INIT``; geçersizse boş string."""
    text = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
    for suffix in ("TRY", "USDT"):
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    return text if _SYMBOL_RE.match(text) else ""


def _get_json_sync(url: str):
    req = Request(url, headers={"User-Agent": "ScalperAgent/4.0", "Accept": "application/json"})
    with urlopen(req, timeout=_TIMEOUT) as resp:  # noqa: S310 - sabit, bilinen sunucular
        return json.loads(resp.read().decode("utf-8", errors="replace"))


async def _get_json(url: str):
    return await asyncio.to_thread(_get_json_sync, url)


def _cached(kind: str, key: str):
    hit = _cache.get(f"{kind}:{key}")
    if hit and time.time() - hit[0] < _CACHE_TTL[kind]:
        return hit[1]
    return None


def _store(kind: str, key: str, value: dict) -> dict:
    _cache[f"{kind}:{key}"] = (time.time(), value)
    if len(_cache) > 256:  # sınırsız büyümeyi önle
        for old in sorted(_cache, key=lambda k: _cache[k][0])[:64]:
            _cache.pop(old, None)
    return value


def _num(value, digits: int = 4):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if number == number else None


async def get_coin_fundamentals(args: dict) -> dict:
    sym = _base_symbol((args or {}).get("symbol"))
    if not sym:
        return {"ok": False, "error": "Geçerli bir sembol verilmedi."}
    if (hit := _cached("fundamentals", sym)) is not None:
        return hit
    try:
        found = await _get_json(f"{COINGECKO}/search?query={quote(sym)}")
        exact = [c for c in (found.get("coins") or []) if str(c.get("symbol", "")).upper() == sym]
        if not exact:
            return {"ok": False, "symbol": sym, "error": "CoinGecko'da bu sembol bulunamadı."}
        # Aynı sembolü taşıyan sahte/küçük projelerden kaçınmak için en iyi piyasa değeri sırası.
        coin = min(exact, key=lambda c: c.get("market_cap_rank") or 10**9)
        detail = await _get_json(
            f"{COINGECKO}/coins/{quote(str(coin['id']))}"
            "?localization=false&tickers=false&community_data=false&developer_data=false")
        market = detail.get("market_data") or {}
        circulating, total = _num(market.get("circulating_supply"), 0), _num(market.get("total_supply"), 0)
        result = {
            "ok": True, "source": "coingecko", "symbol": sym, "name": detail.get("name"),
            "market_cap_rank": detail.get("market_cap_rank"),
            "price_usd": _num((market.get("current_price") or {}).get("usd"), 8),
            "market_cap_usd": _num((market.get("market_cap") or {}).get("usd"), 0),
            "fully_diluted_valuation_usd": _num((market.get("fully_diluted_valuation") or {}).get("usd"), 0),
            "circulating_supply": circulating, "total_supply": total,
            "circulating_ratio_pct": round(circulating / total * 100, 1) if circulating and total else None,
            "ath_usd": _num((market.get("ath") or {}).get("usd"), 8),
            "from_ath_pct": _num((market.get("ath_change_percentage") or {}).get("usd"), 1),
            "from_atl_pct": _num((market.get("atl_change_percentage") or {}).get("usd"), 1),
            "change_24h_pct": _num(market.get("price_change_percentage_24h"), 2),
            "change_7d_pct": _num(market.get("price_change_percentage_7d"), 2),
            "change_30d_pct": _num(market.get("price_change_percentage_30d"), 2),
            "note": "Kilit açılım takvimi bu kaynakta yok; dolaşım oranı düşükse ileride arz artışı olabilir.",
        }
        return _store("fundamentals", sym, result)
    except Exception as exc:  # ağ/limit/şema hatası: tahmin üretme
        return {"ok": False, "symbol": sym, "error": f"Temel veriler alınamadı: {type(exc).__name__}"}


async def get_global_crypto_market(args: dict | None = None) -> dict:
    if (hit := _cached("global", "all")) is not None:
        return hit
    try:
        data = (await _get_json(f"{COINGECKO}/global")).get("data") or {}
        dominance = data.get("market_cap_percentage") or {}
        result = {
            "ok": True, "source": "coingecko",
            "total_market_cap_usd": _num((data.get("total_market_cap") or {}).get("usd"), 0),
            "market_cap_change_24h_pct": _num(data.get("market_cap_change_percentage_24h_usd"), 2),
            "btc_dominance_pct": _num(dominance.get("btc"), 1),
            "eth_dominance_pct": _num(dominance.get("eth"), 1),
            "active_cryptocurrencies": data.get("active_cryptocurrencies"),
        }
        return _store("global", "all", result)
    except Exception as exc:
        return {"ok": False, "error": f"Genel piyasa verisi alınamadı: {type(exc).__name__}"}


async def _binance_global_json(path: str):
    last: Exception | None = None
    for base in BINANCE_GLOBAL_BASES:
        try:
            return await _get_json(f"{base}{path}")
        except Exception as exc:  # sıradaki yedek adrese geç
            last = exc
    raise last or RuntimeError("Binance Global erişilemedi")


async def get_global_price_check(args: dict) -> dict:
    sym = _base_symbol((args or {}).get("symbol"))
    if not sym:
        return {"ok": False, "error": "Geçerli bir sembol verilmedi."}
    if (hit := _cached("price_check", sym)) is not None:
        return hit
    try:
        tr, glob, fx = await asyncio.gather(
            _binance_global_json(f"/api/v3/ticker/price?symbol={sym}TRY"),
            _binance_global_json(f"/api/v3/ticker/24hr?symbol={sym}USDT"),
            _binance_global_json("/api/v3/ticker/price?symbol=USDTTRY"),
        )
        tr_price, usdt_price, usdt_try = float(tr["price"]), float(glob["lastPrice"]), float(fx["price"])
        implied_try = usdt_price * usdt_try
        premium = (tr_price / implied_try - 1) * 100 if implied_try else None
        result = {
            "ok": True, "source": "binance_global", "symbol": sym,
            "tr_price_try": tr_price, "global_price_usdt": usdt_price, "usdt_try": usdt_try,
            "global_price_in_try": round(implied_try, 6),
            "tr_premium_pct": round(premium, 2) if premium is not None else None,
            "global_change_24h_pct": _num(glob.get("priceChangePercent"), 2),
            "global_quote_volume_usdt": _num(glob.get("quoteVolume"), 0),
            "reading": "Eksi değer: TR'de iskonto (TR geride); artı değer: TR'de prim.",
        }
        return _store("price_check", sym, result)
    except Exception as exc:
        return {"ok": False, "symbol": sym, "error": f"Global fiyat karşılaştırması alınamadı: {type(exc).__name__}"}


async def dispatch(name: str, args: dict | None, default_symbol: str = ""):
    """Bilinen dış-veri aracını çalıştırır; tanımıyorsa ``None`` döner (çağıran devam eder)."""
    args = dict(args or {})
    if name == "get_coin_fundamentals":
        return await get_coin_fundamentals({**args, "symbol": args.get("symbol") or default_symbol})
    if name == "get_global_crypto_market":
        return await get_global_crypto_market(args)
    if name == "get_global_price_check":
        return await get_global_price_check({**args, "symbol": args.get("symbol") or default_symbol})
    return None
