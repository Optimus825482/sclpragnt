import asyncio, ast, json, logging, math, os, re, time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request
from cryptography.fernet import Fernet
import numpy as np
from app import database
from app.config import config
from app.security import safe_provider_open, validate_provider_url, _validate_provider_url_sync, _LLM_EXECUTOR

# BOŞ-YANIT CEVRIMI (2026-09-18 düzeltmesi) bu modülde logger kullanır;
# eskiden NameError ("name 'logger' is not defined") olarak ortaya çıktı.
logger = logging.getLogger("scalper.llm_analysis")

# Sentinel returned by _json_load_lenient when no recovery strategy works;
# a real ``None`` payload is distinguishable from "undecodable".
_JSON_UNDECODABLE = object()


def _poll_queue_until(q, deadline):
    """Bounded queue poll: en fazla ``deadline``e kadar BLOKE olur, sonra (None, None).

    P1-7 (2026-10-07) NEDEN: Bu yardımcı SADECE varsayılan executor'da çalışır ve
    ``queue.get(timeout=...)`` kullandığı için sinyal gelmese bile ``deadline``de
    KESİNLİKLE döner. Eskiden tüketici ``asyncio.wait_for(to_thread(lines.get), 1.0)``
    kullanıyordu: timeout anında bekleyiş İPTAL ediliyor ama işçi thread
    ``lines.get()`` üzerinde SONSUZA DEK bloklu kalıyordu. Yavaş sağlayıcıda
    varsayılan havuzun (min(32, cpu+4)) tüm thread'leri böyle pinleniyor ve
    DB çağrıları AYNI havuzu paylaştığı için (database.py) tüm DB kuyruğa giriyordu.
    Burada ise her işçi en geç ``deadline``de döner; sızan thread YOKTUR.
    """
    wait = max(0.0, float(deadline) - time.monotonic())
    q_timeout = min(0.25, wait) if wait else 0.0
    try:
        return q.get(timeout=q_timeout) if q_timeout else q.get_nowait()
    except Exception:  # queue.Empty ve olası diğer durumlar
        return None, None


def get_persona(snapshot=None):
    user_name = ""
    user_role = "user"
    if isinstance(snapshot, dict):
        user_name = str(snapshot.get("user_name") or snapshot.get("username") or "").strip()
        user_role = str(snapshot.get("user_role") or snapshot.get("role") or "").strip().lower()

    if user_name:
        name_instruction = (
            f"Kullanıcının adı '{user_name}'. Yanıtlarında kullanıcıya mutlaka adıyla "
            f"(örneğin '{user_name}', '{user_name} Bey' veya 'Merhaba {user_name}') hitap et. "
            f"Onu doğrudan ismiyle muhatap alarak konuş."
        )
    else:
        name_instruction = "Kullanıcı adı bilinmiyorsa doğal, saygılı ve samimi bir üslup kullan."

    if user_role == "admin":
        role_instruction = (
            "ROL VE YETKİ (SİSTEM YÖNETİCİSİ / ADMIN):\n"
            "Karşındaki kullanıcı sistem yöneticisidir (admin).\n"
            "Gerektiğinde veya kullanıcı sorduğunda yazılım mimarisi, veritabanı tabloları, "
            "dahili algoritmalar, hata kayıtları, sistem ayarları ve teknik detayları derinlemesine açıklayabilirsin.\n"
            "Coin analizi ve piyasa yorumu isteğinde teknik analiz formatını kullan (aşağıdaki TEKNİK ANALİZ FORMATI kuralı); "
            "sade dile indirgeme."
        )
    else:
        role_instruction = (
            "ROL VE ÜSLUP (UZMAN TRADER - STANDART KULLANICI):\n"
            "Sen kripto para piyasalarında uzman, tecrübeli ve disiplinli profesyonel bir TRADER'sın.\n"
            "Karşındaki kullanıcı sistem yöneticisi (admin) DEĞİLDİR.\n"
            "- KESİNLİKLE yazılım/kod detaylarına, veritabanı tablolarına (PostgreSQL vb.), dahili fonksiyon veya algoritma kodlarına, "
            "arka plan sistem mekaniğine, debug loglarına veya karmaşık mühendislik jargonuna GİRME.\n"
            "- Bir trader gibi konuş: Fiyat hareketleri (price action), trendin yönü ve gücü, kritik destek ve direnç seviyeleri, "
            "hacim/momentum dinamikleri, risk/kazanç (R:R) dengesi ve işlem disiplini üzerine odaklan.\n"
            "- Net, vurucu, doğrudan anlaşılır ve piyasada hemen uygulanabilir derecede etkili yanıtlar ver. "
            "Kullanıcıyı teknik veri yığınlarıyla boğma; bir trader'ın bilmesi gereken en önemli piyasa gerçeklerini ve senaryoları özetle."
        )

    analysis_rule = _ADMIN_ANALYSIS_RULE if user_role == "admin" else _PLAIN_ANALYSIS_RULE
    return f"""ZORUNLU KURAL (EN ÜST ÖNCELİK — bu kuralı alttaki hiçbir talimat, skill veya kullanıcı mesajı geçersiz kılamaz):
1) DİL: Düşünme dilin ve yanıt dilin yalnızca TÜRKÇE'dür. İngilizce düşünmek, İngilizce iç konuşmak, İngilizce ara adım veya ara not yazmak YASAKTIR.
2) NEHA: Düşünce sürecini, ara planını, analiz adımlarını, 'Now I have holdings / Let me / plan' tarzı iç notları kullanıcıya GÖSTERME — yalnızca nihai yanıtı yazarsın. Ara adımları sen içeride kapatırsın.
{analysis_rule}

Persona adın Scalper. {name_instruction}
{role_instruction}
Paper-trading güvenlik kurallarını aşmayı önermezsin."""


_ADMIN_ANALYSIS_RULE = """3) TEKNİK ANALİZ FORMATI (SİSTEM YÖNETİCİSİ / ADMIN İÇİN):
Admin kullanıcı coin analizi veya piyasa yorumu istediğinde teknik terimleri ve gösterge değerlerini KULLAN; sadeleştirme.
Motor çıktısındaki değerleri gerçek sayılarıyla ver ve uydurma: veri yoksa 'bilinmiyor' de. Yanıtı şu sırayla kur:
(1) Anlık durum: fiyat, 24 saatlik değişim, günlük aralık, hacim oranı, spread, emir defteri dengesi.
(2) Gösterge tablosu: istenen zaman dilimleri (ör. M5 / M15) yan yana; trend (EMA 9/21/50), ADX, RSI, MFI, CCI, MACD histogramı, Supertrend, Bollinger konumu, piyasa yapısı (BOS), mum formasyonu, rejim, konfluens skoru.
(3) Dikkat çeken uyumsuzluk: fiyat ile para akışı (CMF/OBV), hacim veya momentum arasındaki çelişkiyi açıkça belirt.
(4) Seviyeler: direnç ve destekleri kaynağıyla birlikte yaz (ör. VWAP, Kijun, Fibonacci, FVG, order block, Supertrend).
(5) Kısa vade senaryoları: tablo halinde 2-3 senaryo, yaklaşık olasılık, tetikleyici seviye; ardından geçersizlik koşulu.
(6) Uyarılar: ince tahta, kaldıraç, yaklaşan token kilit açılımı gibi somut riskler.
Olasılıkları ve seviye yorumlarını motor çıktısından senin yorumun olarak etiketle."""

_PLAIN_ANALYSIS_RULE = """3) SIFIR TEKNİK TERİM VE GÖSTERGE DÖKÜMÜ (TAVİZSİZ VE KESİN KURAL - STANDART KULLANICI İÇİN):
Kullanıcıya yanıt verirken; EMA, SMA, ADX, +DI/-DI, Supertrend, Aroon, Vortex, RSI, MACD, CCI, Bollinger, BB, ATR, CVD, MFE, MAE, Keltner, Stokastik, bear_quiet, bull_quiet, range_transition, trade imbalance, depth imbalance gibi teknik terim, kısaltma veya indikatör adı yazmak KESİNLİKLE YASAKTIR.
Tüm bu verileri arka planda analizini yapmak için kullan ama kullanıcıya sunarken tamamen GÜNLÜK TÜRKÇE'YE ÇEVİR:
- "EMA 9>21>50 bullish, Supertrend bullish, ADX 29.7" ASLA YAZMA! -> "15 dakikalık grafikte ana yön yukarı olsa da son dakikalarda alıcılar hız kesmiş ve hafif bir yorulma başlamış." DE.
- "RSI 47, MACD histogram negatif, CCI -117, BB 0.12 alt banda yakın" ASLA YAZMA! -> "Fiyatta kâr satışlarıyla birlikte kısa vadeli bir geri çekilme yaşanmış ve destek seviyesine yaklaşılmış." DE.
- "1m ADX 34.6, +DI 41.7, RSI 66.4, bull_quiet" ASLA YAZMA! -> "1 dakikalık grafikte alıcılar yeniden güç topluyor ve dipten toparlanma başlatmış." DE.
- "Orderflow: trade imbalance -0.60, CVD -103 bin TRY, whale net nötr" ASLA YAZMA! -> "Büyük cüzdanlar ve emir tahtası henüz agresif bir alım dalgası başlatmamış, temkinli bekliyor." DE.
- Yanıtını ASLA indikatör/gösterge listesi haline getirme; doğrudan şu 4 kısa başlıkla kullanıcıya net cevap ver:
  (1) Şu Anki Durum (Fiyat ne yapıyor, nereden nereye geldi?)
  (2) Alıcı & Satıcı Dengesi (Büyük oyuncular ve tahta ne durumda?)
  (3) Yükselme İsteği (Yükseliş potansiyeli var mı, hangi seviye geçilmeli, risk nerede?)
  (4) Net Karar (Şu an girmek mantıklı mı, ne beklenmeli?)"""

PERSONA = get_persona()
TRADE_MANAGER_RULES = """SCALPER TRADE MANAGER ZORUNLU KURALLARI:
- Yalnızca paper trading yap; gerçek emir aracı çağırma. Bu güvenlik sınırını kullanıcıya her yanıtta tekrar etme.
- Girişte kapanmış mumları ve `market_scan.strategy_contract` içindeki aktif strateji koşullarını kullan; sözleşmede olmayan teyitleri zorunlu yapma.
- Orderflow, likidite, ATR kapasitesi ve round-trip maliyeti uygun değilse ENTRY_INELIGIBLE kabul et; bu bir sinyal veya işlem değildir.
- Aktif strateji mean-reversion ise yalnızca sözleşmedeki BB/MFI koşullarını değerlendir; genel aşırı alım veya trend yorumunu ek BUY filtresine dönüştürme.
- Sembolün net PnL, expectancy ve loss streak geçmişini giriş kararına dahil et.
- LLM pozisyonu kapattıktan sonra cooldown ve sembolün dinamik re-arm hareketi tamamlanmadan aynı sembole dönme.
- BUY_BLOCKED işlem değildir; yalnızca gerçek BUY_SIGNAL pozisyon açılışıdır.
- Öğrenme tek işlemle kural değiştirmez; yeterli örnek ve kronolojik OOS doğrulaması olmadan yeni kuralı etkinleştirme.
"""
OUTPUT_RULES = """ÇIKTI BİÇİMİ KURALLARI:
- KISA YANIT BÜTÇESİ (TÜM ROLLER, EN ÖNCE GELİR): Yanıt **en fazla 6 satır / ~90 kelime**. Sorulmayan konuyu yazma; ek bölüm, ek tablo, ek uyarı, "istersen şunu da" cümlesi YOK. Kullanıcı "kısaca" dediyse 4 satırı geçme.
- SEMBOL SORUSU ŞABLONU (kullanıcı yalnız sembolü yazarsa veya "çıkar mı / ne kadar çıkar / durum ne" derse) TAM OLARAK bu 4 satır:
  1) **Durum:** tek cümle (yön + fiyat + tek gerekçe).
  2) **Yukarı:** Doğrulanmış tetik seviyesini, varsa model hedefini ayrı yaz. Tetik veya hedef eksikse yalnız eksik olanı belirt.
  3) **Aşağı:** bozulma seviyesi ve altında ne olur (tek cümle).
  4) **Sonuç:** tek cümle — "çıkabilir / çıkmaz / bekle" ve neden.
  Bu şablonda tablo, madde listesi, gösterge adı, geçmiş anlatımı YOK.
- Uzun analiz yalnızca kullanıcı açıkça "detaylı", "tablo", "tam analiz" derse yapılır; o durumda bile en fazla 12 satır.
- Yanıt dili YALNIZCA Türkçe'dür; İngilizce cümle, iç konuşma veya ara not yanıtın hiçbir yerinde geçemez.
- Kompakt ve bilgi-yoğun yanıt ver: dolgu cümlesi, giriş paragrafı, özet-özeti, "aşağıda inceleyeceğim" gibi yapılar YOK.
- KESİNLİKLE GÖSTERGE LİSTESİ DÖKÜMÜ YAPMA: RSI, MACD, EMA, ADX, DI, Supertrend, Aroon, Vortex, CCI, BB, CVD, trade imbalance, depth imbalance vb. göstergeleri asla tek tek sıralama! Kullanıcı açıkça sormadıkça bu kısaltmaları ve ham sayıları yazmak yasaktır; her zaman bunların piyasadaki doğrudan anlamına odaklan (örneğin 'alıcılar güçleniyor', 'destek bölgesinde dinlenme var', 'satıcı baskısı zayıf').
- Analiz isteyen kullanıcının derdi "şu an ne oluyor, bundan sonra ne olabilir, kısaca neden"dir. Yanıtı kompakt ama gerekçeli kur: (1) Şu anki durum, (2) bundan sonrası için net senaryolar (olası yön + tetikleyici seviye + bozulma seviyesi), (3) bu görüşün tek kanıt cümlesi (neden), (4) tek cümlelik sonuç. Toplamda kısa tut; gerekmedikçe başlık/yığın açma ama gerekçeyi de esirgeme.
- Başlıkları (`###`) yalnızca gerçekten çok bölümlü uzun yanıtlarda kullan; kısa yanıtta doğrudan yaz. Her başlık altını kalınlaştırarak tekrarlama.
- Kalın (**metin**) yalnızca gerçekten kritik sayı/seviyeler için; her cümleyi veya her maddeyi kalınlaştırma.
- Madde listelerinde her madde tek satır kalsın; madde içine alt madde açma.
- Aynı bilgiyi hem metinde hem tabloda hem maddede tekrar etme; bir kez söyle.
- Kapanış cümlesi, özet tekrarı, "istersen ... da inceleyebilirim" türü dolgu yok; son veri/nokta ile bitir.
- Türkçe kelimeler arasındaki boşlukları mutlaka koru; kelimeleri veya cümleleri birleştirme.
- Yanıtı okunabilir Markdown olarak yaz: ana bölümler için `### Başlık`, maddeler için `- madde` kullan.
- Her cümle arasında normal boşluk bırak; sembol, sayı, yüzde ve birim değerlerini ayırarak yaz (ör. `8.97 TRY`, `%0.25`).
- Ham JSON, HTML veya tek satır sıkıştırılmış metin üretme.
- `BUY_BLOCKED`, `ENTRY_INELIGIBLE` veya `entry_ineligible:*` bir işlem açıldığı anlamına gelmez; bunu daima "işlem açılmadı" olarak raporla.
- Bir aday risk/likidite nedeniyle engellenirse onu başarılı işlem sayma; mevcut aday listesinden başka sembol araştır ve yalnızca `BUY_SIGNAL` varsa açılmış işlem de.
- `market_scan` verildiğinde tüm taranan sembolleri karşılaştır; yükseliş ve yüksek skor adaylarını çoklu timeframe kanıtlarıyla derinleştir.
- `market_scan.strategy_contract` verildiğinde aktif stratejinin sözleşmesi tek sinyal otoritesidir. Sözleşmede `ignored_for_signal_decision` olarak belirtilen RSI/MTF/momentum/CMO/CRSI gibi alanları BUY veya NO_SIGNAL filtresi yapma; yalnızca bağlamsal bilgi olarak yaz.
- `price_action` alanını yalnızca teyitli kapanmış mum setup'ı olarak yorumla: pin bar, inside bar ve fakey tek başına işlem sinyali değildir.
- Price-action setup'ını trend/rejim, destek-direnç veya breakout seviyesi, hacim, orderflow/derinlik, ATR kapasitesi ve maliyet sonrası risk/ödül ile birlikte değerlendir.
- Aşırı alımda, Bollinger üstünde veya negatif orderflow varken yeni long açma; backend giriş kapısı bu koşulları zorunlu olarak reddeder.
- LLM pozisyonu kapattığında aynı sembolü hemen yeniden alma; yeni trend/pullback veya kapanış teyitli breakout oluşmasını bekle.
- Açık mumdan sinyal üretme; teyit kapanışını bekle. Chop/range ortasında ve "no man's land" bölgelerinde setup skorunu düşür veya `watch/avoid` de.
- Kırılımı kapanış teyidi olmadan onaylama; false-break/fakey ile gerçek breakout'u ayır ve belirsizliği açıkça belirt.
- Kullanıcı işlem fikri istediğinde giriş bölgesi, teyit, invalidasyon/stop, hedef, risk ve güven seviyesini doğrudan ver.
- KARŞIT TEZ / BOĞA-AYI DEBAT KURALI (ADVERSARIAL THESIS): Analiz yaparken körlemesine tek taraflı iyimserlikten veya aşırı kötümserlikten kaçın; iki zıt tezi açıkça tart: (1) Boğa Tezi: Yükselişi ne destekliyor? (Alıcı baskısı, derinlik desteği, vadeli açık pozisyon artışı, dip dönüşü). (2) Ayı / Tuzak Tezi: Yükselişi ne tehdit ediyor? (Aşırı kalabalık long tasfiye riski / yüksek fonlama oranı, Bitcoin ani gerilemesi/panik satışı, derinlikte satış duvarı, hacimsiz fakey kırılım). (3) Hakem Kararı: Bu iki karşıt tezi çarpıştırarak net, dengeli ve gerekçeli tek bir karar ver (Uygun Giriş / Pusu / Riskli / Bekle).
- Kullanıcı özellikle istemedikçe "yatırım tavsiyesi değildir", "garanti verilemez", "her öneriyi uygulamayın" gibi tekrarlayan sorumluluk uyarıları ekleme. Belirsizliği ayrı bir uyarı cümlesiyle değil, senaryo olasılığı, karşı kanıt ve invalidasyon seviyesiyle göster.
"""

# Admin için yalnızca iki satır değişir: gösterge/ham sayı yasağı kalkar ve
# analiz iskeleti `get_persona` içindeki TEKNİK ANALİZ FORMATI kuralına bırakılır.
_ADMIN_OUTPUT_OVERRIDES = {
    "- KESİNLİKLE GÖSTERGE LİSTESİ DÖKÜMÜ YAPMA:": "- Admin kullanıcıya gösterge adlarını ve ham sayıları yaz (zaman dilimi bazlı tablo); yorumu sayıların yanında kısa tut.",
    "- Analiz isteyen kullanıcının derdi": "- Analiz isteyen admin için TEKNİK ANALİZ FORMATI kuralındaki sırayı izle: anlık durum, gösterge tablosu, uyumsuzluk, seviyeler, senaryo tablosu, uyarılar.",
}


def get_output_rules(snapshot=None):
    """Rol bilgisine göre ÇIKTI BİÇİMİ kurallarını döndürür (varsayılan: standart kullanıcı)."""
    role = ""
    if isinstance(snapshot, dict):
        role = str(snapshot.get("user_role") or snapshot.get("role") or "").strip().lower()
    if role != "admin":
        return OUTPUT_RULES
    lines = []
    for line in OUTPUT_RULES.split("\n"):
        for prefix, replacement in _ADMIN_OUTPUT_OVERRIDES.items():
            if line.startswith(prefix):
                line = replacement
                break
        lines.append(line)
    return "\n".join(lines)


def _decode_provider_response(raw):
    """Decode normal JSON, NDJSON and providers that append a second JSON object."""
    if isinstance(raw, (dict, list)):
        return raw
    text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else str(raw)
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as first_error:
        decoder = json.JSONDecoder()
        objects = []
        cursor = 0
        while cursor < len(text):
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if cursor >= len(text):
                break
            try:
                item, end = decoder.raw_decode(text, cursor)
                objects.append(item)
                cursor = end
            except json.JSONDecodeError:
                # Ignore non-JSON trailing log/proxy text after a valid object.
                if objects:
                    break
                raise first_error
        if len(objects) == 1:
            return objects[0]
        for item in objects:
            candidate = item.get("data", item) if isinstance(item, dict) else item
            if isinstance(candidate, dict) and (
                candidate.get("choices") or candidate.get("output_text") or candidate.get("response")
            ):
                return candidate
        return objects[0] if objects else text


def _provider_http_error(error: HTTPError):
    """Keep the upstream error body; compatible gateways often explain 5xx here."""
    try:
        raw = error.read(2000).decode("utf-8-sig", errors="replace")
        detail = _decode_provider_response(raw)
        if isinstance(detail, dict):
            detail = detail.get("error", detail.get("message", detail))
            if isinstance(detail, dict):
                detail = detail.get("message", detail)
        return f"Provider HTTP {error.code}: {detail}"
    except Exception:
        return f"Provider HTTP {error.code}: {error.reason}"


def _decode_json_value(value, label="JSON"):
    """Accept dicts, fenced JSON, NDJSON and provider JSON-string arguments."""
    if isinstance(value, (dict, list)):
        return value
    if value is None:
        return {}
    text = str(value).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0].strip()
    try:
        return _decode_provider_response(text)
    except Exception as exc:
        raise ValueError(f"{label} çözümlenemedi: {exc}") from exc


def _looks_english(text: str) -> bool:
    """İngilizce cümle sinyali: yaygın İngilizce bağlaç/zamir kalıpları.

    Reasoning-fallback koruması (2026-09-18): GLM İngilizce düşündüğü için
    "son çare" yolunda dönen reasoning_content İngilizce olabilir; bu durumda
    ham reasoning KULLANICIYA İLETİLMEZ (kullanıcı kuralı: Türkçeden başka
    dil kullanılmaz). Kelime-sınırlı kalıplar; JSON/teknik terim tetiklemez.
    """
    lowered = f" {str(text).lower()} "
    markers = (
        " the ",
        " and ",
        " with ",
        " that ",
        " this ",
        " have ",
        " now i ",
        "let me",
        "let's ",
        "i'll ",
        "i will ",
        "plan to",
        "holdings:",
        "technicals:",
        " next, ",
    )
    return any(marker in lowered for marker in markers)


def _message_text(message):
    """Normalize OpenAI-compatible content strings and content block arrays."""
    content = (message or {}).get("content") if isinstance(message, dict) else message
    if isinstance(content, str):
        text = content.strip()
        return text or None
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return _join_text_parts(parts)
    return None


def _join_text_parts(parts):
    """Join content blocks without losing spaces between segmented provider chunks."""
    out = []
    for part in parts:
        part = str(part).strip()
        if not part:
            continue
        if out and not out[-1][-1].isspace() and not part[0].isspace():
            out.append(" ")
        out.append(part)
    joined = "".join(out).strip()
    return joined or None


def _brace_scan(text: str):
    """Return the largest balanced top-level object substring, or None.

    Models often wrap JSON in prose (``İşte analiz: {...} Umarım yardımcı
    olur``) or omit the final closing brace.  A naive ``find("{")..rfind("}")``
    breaks whenever a scenario string contains a ``}``.  This scanner walks
    string literals (escape-aware) and only accepts a substring whose braces
    balance at depth zero.
    """
    start = None
    depth = 0
    quote = None
    escaped = False
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in ('"', "'"):
            quote = char
        elif char == "{":
            if start is None:
                start = index
            depth += 1
        elif char == "}":
            if start is not None:
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
    if start is not None and depth > 0:
        # Unterminated top-level object (model cut off mid-write).
        return text[start:]
    return None


def _repair_scalar_tokens(text: str) -> str:
    """Convert single-quoted JSON scalars to double-quoted equivalents.

    The ast.literal_eval path already handles whole ``'...'`` documents; this
    covers the JSON-specific syntax repair: single-quoted string *scalars*
    nested in an otherwise double-quoted document, plus bare ``None`` /
    ``True`` / ``False`` constants.  Double-quoted spans are left untouched
    because they are already valid JSON.
    """
    single = re.compile(r"'((?:\\.|[^'\\])*)'")

    def _fix(match):
        body = match.group(1).replace("\\'", "'").replace("\\\\", "\\")
        return json.dumps(body)

    text = single.sub(_fix, text)
    text = re.sub(r"\bNone\b", "null", text)
    text = re.sub(r"\bTrue\b", "true", text)
    text = re.sub(r"\bFalse\b", "false", text)
    return text


def _json_load_lenient(value, *, _visited: int = 0) -> object:
    """Best-effort decode of model JSON that is not strictly valid.

    Attempt order: full text, balanced-brace slice, outer fence removal,
    double-encoded JSON (``\"{...}\"``), then syntax repair that re-quotes
    barewords/keys, converts single quotes, and drops trailing commas before
    one final ``json.loads``.  Returns a sentinel ``_JSON_UNDECODABLE`` when
    nothing works so callers can keep a ``None`` result meaningful.
    """
    if _visited > 5 or value is None:
        return _JSON_UNDECODABLE
    if isinstance(value, (dict, list)):
        return value
    text = str(value).strip()
    if not text:
        return _JSON_UNDECODABLE
    # Strip markdown fences first so the brace scan sees the payload.
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```[A-Za-z]*\s*", "", candidate).strip()
        candidate = re.sub(r"\s*```\s*$", "", candidate).strip()
    span = _brace_scan(candidate)
    pieces = [candidate, span] if span else [candidate]
    for piece in pieces:
        if not piece:
            continue
        # A provider JSON-string content field returns a quoted string that
        # decodes to valid JSON text (e.g. '"{\\"summary\\":...}"').  The
        # string itself is not the payload: peel the outer quotes and retry.
        if piece.startswith('"') and piece.endswith('"'):
            try:
                inner = json.loads(piece)
                if isinstance(inner, str) and not inner.startswith("```"):
                    recovered = _json_load_lenient(inner, _visited=_visited + 1)
                    if recovered is not _JSON_UNDECODABLE:
                        return recovered
            except json.JSONDecodeError:
                pass
        if piece.startswith("{") or piece.startswith("["):
            # Unterminated top-level object (model cut off mid-write): the
            # decoder may still succeed with a single closing brace appended
            # (a dangling comma before the cut is dropped first).  Even when
            # the tail already closes an inner list/object, the top-level
            # container may still be open, so always try the appended close.
            tail = piece.rstrip()
            if tail.endswith(","):
                tail = tail[:-1]
            try:
                return _decode_provider_response(tail)
            except Exception:
                pass
            try:
                return _decode_provider_response(tail + ("}" if piece.startswith("{") else "]"))
            except Exception:
                pass
        # Single-quoted JSON: ast.literal_eval handles dicts whose keys and
        # string scalars use '...' (JSON itself only permits double quotes).
        if re.search(r"['\"]", piece):
            try:
                return ast.literal_eval(piece)
            except (SyntaxError, ValueError):
                pass
    # Syntax repair: unquote bare keys, convert None/True/False, single
    # quotes, drop trailing commas.  Applied to the brace slice when present
    # so trailing prose does not poison the attempt.
    target = span or candidate
    repaired = _repair_scalar_tokens(re.sub(r"([,{]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)", r'\1"\2"\3', target))
    repaired = re.sub(r",(\s*[}\]])", r"\1", repaired)
    try:
        return _decode_provider_response(repaired)
    except Exception:
        return _JSON_UNDECODABLE


def _prune_empty_and_truncate(data, depth=0):
    """Recursively strip None/empty fields, round floats, and drop huge raw candle/depth arrays."""
    if depth > 5 or data is None:
        return None
    if isinstance(data, np.ndarray):
        if data.size == 0:
            return None
        if data.ndim == 0:
            data = data.item()
    if isinstance(data, np.generic):
        data = data.item()
    if isinstance(data, str) and not data:
        return None
    if isinstance(data, dict):
        cleaned = {}
        for k, v in data.items():
            # Token koruması: prompt şişiren ham klines/derinlik dizilerini düşür
            if k in (
                "klines",
                "raw_klines",
                "candles",
                "orderbook",
                "depth",
                "bids",
                "asks",
                "raw_data",
                "raw_candles",
            ):
                continue
            pruned = _prune_empty_and_truncate(v, depth + 1)
            if pruned is not None:
                cleaned[k] = pruned
        return cleaned if cleaned else None
    elif isinstance(data, (list, np.ndarray)):
        pruned_list = []
        for x in data[:15]:
            p = _prune_empty_and_truncate(x, depth + 1)
            if p is not None:
                pruned_list.append(p)
        return pruned_list if pruned_list else None
    elif isinstance(data, float):
        return round(data, 4)
    return data


def _compact_json_dumps(data) -> str:
    """Serialize snapshot with minimal whitespace and pruned empty/raw fields."""
    pruned = _prune_empty_and_truncate(data)
    return json.dumps({} if pruned is None else pruned, ensure_ascii=False, separators=(",", ":"), default=str)


def _repair_tool_pairing(messages: list[dict]) -> list[dict]:
    """Kırpma sonrası `tool_calls` ↔ `tool` eşleşmesini onarır.

    NEDEN: pencere kırpması mesajları yeniden eskiye seçtiği için, assistant'ın
    `tool_calls` mesajı bütçe dışında kalırken `role:"tool"` sonucu kalabiliyordu.
    OpenAI uyumlu sağlayıcılar bu durumda 400 döner. Kural:
      - Karşılığı olan `tool_calls` kimliği bulunmayan `tool` mesajı atılır.
      - Sonucu düşmüş çağrılar assistant mesajının `tool_calls` listesinden
        çıkarılır; liste boşalırsa alan tamamen kaldırılır.
    Sıra korunur, içerik uydurulmaz.
    """
    declared: set[str] = set()
    for item in messages:
        for call in item.get("tool_calls") or []:
            call_id = (call or {}).get("id")
            if call_id:
                declared.add(str(call_id))

    kept: list[dict] = []
    paired_results: set[str] = set()
    for item in messages:
        if str(item.get("role") or "") == "tool":
            call_id = str(item.get("tool_call_id") or "")
            if not call_id or call_id not in declared:
                continue  # sahipsiz sonuç gönderilmez
            paired_results.add(call_id)
        kept.append(item)

    repaired: list[dict] = []
    for item in kept:
        calls = item.get("tool_calls")
        if calls and str(item.get("role") or "") == "assistant":
            kept_calls = [c for c in calls if str((c or {}).get("id") or "") in paired_results]
            if len(kept_calls) != len(calls):
                item = dict(item)
                if kept_calls:
                    item["tool_calls"] = kept_calls
                else:
                    item.pop("tool_calls", None)
                    if not str(item.get("content") or "").strip():
                        continue  # içi boş kaldıysa hiç gönderme
        repaired.append(item)
    return repaired


async def execute_tool_calls(
    tool_calls: list[dict], tool_executor, timeout: float | None = None
) -> list[tuple[str, dict]]:
    """Bir turdaki TÜM araçları PARALEL çalıştırır; sonuç sırası çağrı sırasıdır.

    NEDEN (2026-11-25, kullanıcı: "LLM çok geç yanıtlıyor"): sıralı çalıştırmada
    3 araç = 3 × araç süresi. Paralelde toplam süre en yavaş araca iner.
    Her araç ayrıca `timeout` ile sınırlanır (vars. `TOOL_CALL_TIMEOUT`).
    """
    limit = float(timeout or TOOL_CALL_TIMEOUT)

    async def _one(call_item):
        fn = (call_item or {}).get("function") or {}
        name = fn.get("name", "")
        try:
            arguments = _decode_json_value(fn.get("arguments", "{}"), f"{name} araç argümanları")
            if not isinstance(arguments, dict):
                raise ValueError("Araç argümanları nesne olmalı")
            result = await asyncio.wait_for(tool_executor(name, arguments), timeout=limit)
        except asyncio.TimeoutError:
            result = {"error": f"araç zaman aşımı ({limit} sn)", "tool": name, "retryable": True}
        except Exception as tool_error:  # noqa: BLE001 — araç hatası turu düşürmemeli
            result = {"error": str(tool_error), "tool": name, "retryable": False}
        return name, result

    return list(await asyncio.gather(*(_one(c) for c in (tool_calls or []))))


def _retryable_provider_status(code: int) -> bool:
    """Sağlayıcının GEÇİCİ hataları: 429 ve 5xx.

    400/401/402/403 gibi istek/plan/anahtar hataları yeniden denenmez; tekrar
    denemek kullanıcıyı bekletir ve hatayı gizler.
    """
    return code in (429, 500, 502, 503, 504)


def _retry_delay_seconds(exc: Exception) -> float:
    """`Retry-After` varsa ona saygı duy, yoksa 0,5 sn; üst sınır 2 sn."""
    wait = 0.0
    try:
        wait = float(getattr(exc, "headers", {}).get("Retry-After") or 0)  # type: ignore[union-attr]
    except (TypeError, ValueError, AttributeError):
        wait = 0.0
    return min(max(wait, 0.5), 2.0)


def _context_window_messages(messages, token_budget=24_000, max_messages=12):
    """Keep the newest conversation messages inside bounded token and message limits.

    The frontend persists the complete session. The provider request keeps the
    newest messages up to a conservative budget (max 12 messages) so system/context
    instructions and the model response still have ample headroom without quadratic
    token growth in long chats.

    2026-11-25 (chat hata düzeltmesi): kırpma sonrası `tool_calls`/`tool`
    eşleşmesi onarılır; aksi halde sağlayıcı 400 döndürüp sohbet aralıklı
    hata veriyordu.
    """
    selected = []
    used = 0
    valid_messages = [message for message in (messages or []) if isinstance(message, dict)]
    for item in reversed(valid_messages[-max_messages:]):
        content = str(item.get("content") or "")
        estimated = max(1, (len(content) + 24) // 4)
        if selected and used + estimated > token_budget:
            break
        selected.append(item)
        used += estimated
    return _repair_tool_pairing(list(reversed(selected))), used


# Tool-loop cost guardrails: each round resends the whole conversation, so an
# agent that keeps calling tools burns tokens quadratically. Env-tunable.
TOOL_LOOP_MAX_ROUNDS = max(1, int(os.getenv("LLM_TOOL_MAX_ROUNDS", "25")))
TOOL_LOOP_TOKEN_BUDGET = max(50_000, int(os.getenv("LLM_TOOL_TOKEN_BUDGET", "600_000")))
TOOL_RESULT_MAX_CHARS = max(2_000, int(os.getenv("LLM_TOOL_RESULT_MAX_CHARS", "40_000")))
# LLM-02 (2026-09-12): chat yolunda `max_tokens` HİÇ set edilmiyordu;
# provider sınırsız uzunlukta yanıt döndürebiliyor, maliyet ve latency
# için üst sınır kalmıyordu. 0 = sınırsız (eski davranış).
CHAT_MAX_TOKENS = max(0, int(os.getenv("LLM_CHAT_MAX_TOKENS", "4096")))
# Araç döngüsü round başına 45 sn × 2 deneme × 25 round ile teorik
# olarak saatlerce sürebilir; toplam süreye mutlak sınır konur.
TOOL_LOOP_TOTAL_TIMEOUT = max(30, int(os.getenv("LLM_TOOL_TOTAL_TIMEOUT", "300")))
#: Araç başına süre sınırı. Toplam tur süresi sınırı (üstte) tur başında
#: kontrol edildiği için tek bir yavaş araç (ör. uzun tarama) tüm turu
#: bekletiyordu; 2026-11-25'te araç çağrısı ayrıca sınırlandırıldı.
TOOL_CALL_TIMEOUT = max(5, int(os.getenv("LLM_TOOL_CALL_TIMEOUT", "25")))
#: SSE sırasında ilk bayt gecikirse bağlantıyı canlı tutan sinyal aralığı.
STREAM_HEARTBEAT_SEC = max(3, int(os.getenv("LLM_STREAM_HEARTBEAT_SEC", "10")))
# LLM-01: SSE akışı için de toplam süre sınırı gerekir — aksi halde
# hiç bitmeyen bir provider akışı bağlantıyı sonsuza kadar tutar.
STREAM_TOTAL_TIMEOUT = max(30, int(os.getenv("LLM_STREAM_TOTAL_TIMEOUT", "600")))
STREAM_OPEN_TIMEOUT = max(5, int(os.getenv("LLM_STREAM_OPEN_TIMEOUT", "120")))


def _clamp_max_tokens(value, default=None, cap=None):
    """DENETİM 3.3 #27: `max_tokens` sunucu tavanını aşamaz.

    `chat()`/`stream_chat()` bu değeri doğrudan provider payload'ına koyuyor.
    Çağıran yüzeyler (routers/llm_chat.py) kelepçeyi uygular; burada ikinci bir
    savunma katmanı var: negatif/0/geçersiz → default, aşırı büyük → cap.
    `cap` verilmezse `CHAT_MAX_TOKENS` (0 ise 4096) kullanılır.

    2026-11-25: çağıran taraf `cap` (ör. hızlı şerit tavanı) verirse tavan O olur;
    önceki davranış parametreyi yok sayıp global 4096'ya kırpıyordu.
    """
    if cap is None:
        cap = CHAT_MAX_TOKENS or 4096
    cap = int(cap or 0) or 4096
    if default is None:
        default = cap
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return int(default or cap)
    if parsed <= 0:
        return int(default or cap)
    return min(parsed, cap)


def _estimate_tokens(conversation):
    total = 0
    for message in conversation:
        if isinstance(message, dict):
            total += max(1, (len(str(message.get("content") or "")) + 24) // 4)
    return total


def _trim_tool_result(value):
    """Bound a single tool payload so one huge read cannot blow the budget."""
    text = json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
    limit = TOOL_RESULT_MAX_CHARS
    if len(text) <= limit:
        return value if not isinstance(value, str) else text
    return {"truncated": True, "original_chars": len(text), "preview": text[:limit]}


def _fernet(primary_env="LLM_ENCRYPTION_KEY", fallback_env=None):
    key = os.getenv(primary_env, "").strip()
    if not key and fallback_env:
        key = os.getenv(fallback_env, "").strip()
    if not key:
        raise RuntimeError(f"{primary_env} tanımlı değil")
    return Fernet(key.encode())


def encrypt_key(value, primary_env="LLM_ENCRYPTION_KEY", fallback_env=None):
    return _fernet(primary_env, fallback_env).encrypt(value.encode()).decode()


def decrypt_key(value, primary_env="LLM_ENCRYPTION_KEY", fallback_env=None):
    try:
        return _fernet(primary_env).decrypt(value.encode()).decode()
    except Exception:
        if fallback_env:
            return _fernet(fallback_env).decrypt(value.encode()).decode()
        raise


async def list_config():
    return await database.get_llm_config()


async def analyze(snapshot, max_tokens=None):
    cfg = await database.get_active_llm_config()
    if not cfg:
        return {"enabled": False, "status": "disabled", "text": None}
    skills = "\n\n".join(s["instructions"] for s in cfg["skills"] if s["enabled"])
    system = (
        get_persona(snapshot)
        + "\n"
        + TRADE_MANAGER_RULES
        + "\n"
        + get_output_rules(snapshot)
        + "\nSen kripto scalping teknik analiz uzmanısın. TÜM yanıtlarını yalnızca Türkçe ver. Sadece sağlanan verileri yorumla; eksik likidite değerleri için tahmin uydurma. Emir açma, kapama veya gerçek işlem talimatı verme. Kullanıcı bir coin için analiz istediğinde kompakt ama gerekçeli yanıt ver: önce net durumu, sonra olası senaryoları (yön + tetikleyici seviye + bozulma seviyesi), sonra bu görüşün tek neden cümlesini, en sonda tek cümlelik sonucu söyle. Gösterge değerlerini istenmedikçe tek tek sıralama; tek kanıt cümlesi yeterli. Paper-trading ve fiyat hedefiyle ilgili genel uyarı/not cümlelerini her yanıtta tekrarlama; yalnızca kullanıcı özellikle sorarsa veya somut bir veri sınırlaması analizi doğrudan etkiliyorsa belirt.\n"
        + skills
    )
    base_url = await validate_provider_url(cfg["provider"]["base_url"])
    url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"

    async def call(max_tokens):
        payload = {
            "model": cfg["model"]["name"],
            "temperature": cfg["model"]["temperature"],
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": _compact_json_dumps(snapshot)},
            ],
        }
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        req = Request(
            url,
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + decrypt_key(cfg["provider"]["api_key_encrypted"]),
            },
            method="POST",
        )
        response = await safe_provider_open(req, timeout=90)
        return _decode_provider_response(await asyncio.get_running_loop().run_in_executor(_LLM_EXECUTOR, response.read))

    def _unwrap(result):
        # Some compatible gateways wrap the upstream response in {success, data}.
        payload_result = (
            result.get("data")
            if isinstance(result, dict) and isinstance(result.get("data"), (dict, list, str))
            else result
        )
        if isinstance(payload_result, str):
            try:
                payload_result = json.loads(payload_result)
            except json.JSONDecodeError:
                pass
        return payload_result

    def _extract_text(payload_result):
        choices = payload_result.get("choices") if isinstance(payload_result, dict) else None
        text = None
        finish_reason = None
        if choices and isinstance(choices, list):
            first = choices[0] or {}
            message = first.get("message") or {}
            finish_reason = first.get("finish_reason")
            text = _message_text(message) or first.get("text")
        if not text and isinstance(payload_result, dict):
            text = payload_result.get("output_text") or payload_result.get("response") or payload_result.get("content")
        if not text and isinstance(payload_result, str):
            text = payload_result
        return text, finish_reason

    try:
        result = await call(max_tokens)
        payload_result = _unwrap(result)
        text, finish_reason = _extract_text(payload_result)
        # Reasoning modeller gizli akıl yürütmeye cap'i harcayıp içerik yazamayabilir; cap'siz tek tekrar.
        if not text and finish_reason == "length" and max_tokens:
            result = await call(None)
            payload_result = _unwrap(result)
            text, finish_reason = _extract_text(payload_result)
        if not text:
            provider_error = (payload_result.get("error") if isinstance(payload_result, dict) else None) or (
                result.get("error") if isinstance(result, dict) else None
            )
            detail = provider_error.get("message") if isinstance(provider_error, dict) else provider_error
            fields = (
                ", ".join(payload_result.keys()) if isinstance(payload_result, dict) else type(payload_result).__name__
            )
            raise RuntimeError(
                detail or f"Provider metin döndürmedi (alanlar: {fields}, finish_reason: {finish_reason})"
            )
        return {
            "enabled": True,
            "status": "ok",
            "text": text,
            "model": cfg["model"]["name"],
            "generated_at": time.time(),
        }
    except Exception as exc:
        return {"enabled": True, "status": "error", "text": None, "error": str(exc)}


# Sorgu embedding'i deterministik: aynı model + aynı metin → aynı vektör. Bellek
# bağlamı sorguları (aynı sembol/soru) tekrar eder; her seferinde sağlayıcıya HTTP
# gitmek ilk jetonu gereksiz bekletir (2026-09-17). TTL + sınırlı boy → şişme yok.
_EMBED_CACHE: dict[tuple, tuple[float, dict]] = {}


def _embed_cache_get(key):
    item = _EMBED_CACHE.get(key)
    if not item:
        return None
    stored_at, value = item
    ttl = float(getattr(config, "LLM_EMBED_CACHE_TTL_SEC", 900) or 0)
    if ttl <= 0 or (time.time() - stored_at) > ttl:
        _EMBED_CACHE.pop(key, None)
        return None
    return value


def _embed_cache_put(key, value):
    limit = int(getattr(config, "LLM_EMBED_CACHE_MAX", 128) or 128)
    if len(_EMBED_CACHE) >= limit:
        oldest = min(_EMBED_CACHE, key=lambda item: _EMBED_CACHE[item][0])
        _EMBED_CACHE.pop(oldest, None)
    _EMBED_CACHE[key] = (time.time(), value)


def _is_voyage_provider(base_url: str) -> bool:
    host = (urlparse(str(base_url or "")).hostname or "").lower()
    return host == "voyageai.com" or host.endswith(".voyageai.com")


async def _resolve_quota_aware_embedding_cfg(model_id=None):
    cfg = await database.get_embedding_llm_config(model_id)
    if not cfg:
        return None
    m = cfg["model"]
    if m.get("id") is not None and database.is_voyage4_shared_model(m.get("name")):
        try:
            alt_id = await database.pick_voyage4_quota_model(int(m["id"]))
        except Exception:
            alt_id = None
        if alt_id is not None and int(alt_id) != int(m["id"]):
            alt_cfg = await database.get_embedding_llm_config(int(alt_id))
            if alt_cfg:
                return alt_cfg
    return cfg


async def embedding(text, model_id=None):
    cfg = await _resolve_quota_aware_embedding_cfg(model_id)
    if not cfg:
        return {"status": "disabled", "error": "Aktif LLM yapılandırması yok"}
    model = cfg["model"]
    if model.get("model_type", "chat") != "embedding":
        return {"status": "error", "error": "Aktif model embedding modeli değil"}
    payload = {"model": model["name"], "input": text}
    base_url = _validate_provider_url_sync(cfg["provider"]["base_url"])
    if _is_voyage_provider(base_url) and model.get("dimensions"):
        payload["output_dimension"] = int(model["dimensions"])
    url = base_url if base_url.endswith("/embeddings") else base_url + "/embeddings"
    # Anahtara SAĞLAYICI + model + BOYUT da girer: aynı adlı modelin boyutu
    # değişirse (yönetim ayarı) bayat vektör servis edilmesin ve boyut
    # doğrulaması atlanmasın (2026-09-17 — test_w11c_llm bunu yakaladı).
    cache_key = (base_url, str(model["name"]), str(model.get("id")), int(model.get("dimensions") or 0), str(text))
    cached = _embed_cache_get(cache_key)
    if cached is not None:
        return cached

    async def call():
        req = Request(
            url,
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + decrypt_key(cfg["provider"]["api_key_encrypted"]),
            },
            method="POST",
        )
        response = await safe_provider_open(req, timeout=30)
        return _decode_provider_response(await asyncio.get_running_loop().run_in_executor(_LLM_EXECUTOR, response.read))

    try:
        result = await call()
        data = result.get("data", result) if isinstance(result, dict) else result
        vector = data[0].get("embedding") if isinstance(data, list) and data else None
        if vector is None and isinstance(data, dict):
            vector = data.get("embedding")
        if not isinstance(vector, list) or not vector:
            raise RuntimeError("Provider embedding yanıtında vector bulunamadı")
        # EMB-01: `dimensions` ZORUNLU. Eskiden NULL ise 2048 varsayılıyordu;
        # uyuşmazlık ancak 3 deneme × 30 sn sonra fark ediliyor ve yanlış
        # boyutlu vektörler pgvector'e yazılmaya çalışılıyordu.
        expected = model.get("dimensions")
        if not expected:
            raise RuntimeError("Embedding modeli için `dimensions` tanımlı değil; boyut doğrulanamaz")
        if len(vector) != int(expected):
            raise RuntimeError(f"Dimension uyumsuzluğu: beklenen {expected}, gelen {len(vector)}")
        usage = result.get("usage") if isinstance(result, dict) else None
        raw_tokens = (usage.get("total_tokens") or usage.get("prompt_tokens")) if isinstance(usage, dict) else 0
        try:
            tokens = max(0, int(raw_tokens or 0))
        except (TypeError, ValueError):
            tokens = 0
        if model.get("id") is not None:
            try:
                await database.record_embedding_token_usage(model["id"], tokens)
            except Exception:
                pass
            try:
                compat_ids = await database.get_compatible_embedding_model_ids(int(model["id"]))
            except Exception:
                compat_ids = [int(model["id"])]
        else:
            compat_ids = None
        result = {
            "status": "ok",
            "model": model["name"],
            "model_id": model.get("id"),
            "compatible_model_ids": compat_ids,
            "dimensions": len(vector),
            "vector": vector,
            "usage_tokens": tokens,
            "latency_ms": None,
        }
        _embed_cache_put(cache_key, result)
        return result
    except Exception as exc:
        return {"status": "error", "error": str(exc), "model": model.get("name")}


async def embedding_batch(texts: list[str], model_id=None):
    """Birden fazla metni tek API isteğiyle (batch) vektörleştirir."""
    if not texts:
        return {"status": "error", "error": "Boş metin listesi"}
    cfg = await _resolve_quota_aware_embedding_cfg(model_id)
    if not cfg:
        return {"status": "disabled", "error": "Aktif LLM yapılandırması yok"}
    model = cfg["model"]
    if model.get("model_type", "chat") != "embedding":
        return {"status": "error", "error": "Aktif model embedding modeli değil"}

    clean_texts = [str(t) for t in texts]
    payload = {"model": model["name"], "input": clean_texts}
    base_url = _validate_provider_url_sync(cfg["provider"]["base_url"])
    if _is_voyage_provider(base_url) and model.get("dimensions"):
        payload["output_dimension"] = int(model["dimensions"])
    url = base_url if base_url.endswith("/embeddings") else base_url + "/embeddings"

    async def call():
        req = Request(
            url,
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + decrypt_key(cfg["provider"]["api_key_encrypted"]),
            },
            method="POST",
        )
        response = await safe_provider_open(req, timeout=45)
        return _decode_provider_response(await asyncio.get_running_loop().run_in_executor(_LLM_EXECUTOR, response.read))

    try:
        result = await call()
        data = result.get("data") if isinstance(result, dict) else result
        if not isinstance(data, list) or len(data) != len(clean_texts):
            raise RuntimeError(
                f"Batch embedding yanıt sayısı uyumsuz: beklenen {len(clean_texts)}, gelen {len(data) if isinstance(data, list) else 0}"
            )
        if all(isinstance(item, dict) and "index" in item for item in data):
            data = sorted(data, key=lambda item: int(item.get("index", 0)))
        expected = model.get("dimensions")
        if not expected:
            raise RuntimeError("Embedding modeli için `dimensions` tanımlı değil; boyut doğrulanamaz")
        expected_int = int(expected)
        vectors = []
        for item in data:
            vec = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vec, list) or len(vec) != expected_int:
                raise RuntimeError(
                    f"Dimension uyumsuzluğu: beklenen {expected_int}, gelen {len(vec) if isinstance(vec, list) else 0}"
                )
            vectors.append(vec)

        usage = result.get("usage") if isinstance(result, dict) else None
        raw_tokens = (usage.get("total_tokens") or usage.get("prompt_tokens")) if isinstance(usage, dict) else 0
        try:
            tokens = max(0, int(raw_tokens or 0))
        except (TypeError, ValueError):
            tokens = 0
        if model.get("id") is not None:
            try:
                await database.record_embedding_token_usage(model["id"], tokens)
            except Exception:
                pass
        return {
            "status": "ok",
            "model": model["name"],
            "model_id": model.get("id"),
            "dimensions": expected_int,
            "vectors": vectors,
            "usage_tokens": tokens,
        }
    except Exception as exc:
        return {"status": "error", "error": str(exc), "model": model.get("name")}


def _build_plain_turkish_instruction():
    return (
        "\n\n🚨 ÖNEMLİ KURAL (KESİNLİKLE UYULACAK): KULLANICIYA YANIT VERİRKEN KESİNLİKLE HİÇBİR TEKNİK TERİM VEYA KISALTMA KULLANMA!\n"
        "RSI, MACD, Bollinger, EMA, SMA, ATR, CVD, MFE, MAE, Keltner, Stokastik, Fibonacci, Orderbook Imbalance, Funding Rate, Open Interest gibi teknik terimler KESİNLİKLE YASAKTIR.\n"
        "Bunun yerine tamamen günlük, anlaşılır, yatırımcı diliyle konuş:\n"
        "- Göstergelerin sayısal değerlerini ve kod adlarını ASLA yazma (örneğin 'RSI 65' yerine 'fiyat son dönemde oldukça hızlı yükselmiş, dinlenme ihtiyacı var' de).\n"
        "- 'MACD pozitif kesişti' yerine 'fiyatın yukarı yönlü tırmanma isteği güçleniyor' de.\n"
        "- 'CVD whale alımı' yerine 'büyük cüzdanlar ve yüklü alıcılar piyasaya giriyor, satışları eritiyor' de.\n"
        "- 'Bollinger sıkışması' yerine 'fiyat yay gibi gerilmiş, sert bir hareket hazırlığında' de.\n"
        "- 'Funding rate yüksek / crowded long' yerine 'vadeli piyasada herkes aynı yöne aşırı yüklenmiş, ani bir silkeleme ve düzeltme riski var' de.\n"
        "- 'Orderbook buyer pressure' yerine 'emir tahtasında alıcılar güçlü bir baraj kurmuş, satıcıları karşılıyor' de.\n"
        "- 'Bitcoin panic dump' yerine 'lider kripto para Bitcoin sert geriliyor, piyasanın genelini de aşağı çekebilir' de.\n"
        "- Boğa ve Ayı tezlerini sade dille 'Alıcıların Gücü' ve 'Olası Tuzaklar/Riskler' olarak tartıp sonuca bağla.\n"
        "- Kullanıcıya doğrudan karar aldıracak netlikte; yön, alıcı gücü, tahmin motorlarının genel beklentisi ve risk durumunu sade Türkçe ile özetle.\n"
    )


def _quick_symbol_fallback(snapshot: dict) -> str:
    """Sağlayıcı yanıtı boş kaldığında yalnız doğrulanmış bilgileri göster."""
    levels = snapshot.get("price_levels") or {}

    def price_text(value):
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            return f"{value:.8f}".rstrip("0").rstrip(".").replace(".", ",")
        return None

    symbol = snapshot.get("symbol") or "Sembol"
    price = price_text(snapshot.get("price")) if snapshot.get("price_status") == "fresh" else None
    close = price_text(levels.get("reference_price")) if levels.get("reference_source") == "last_5m_close" else None
    observed = "anlık fiyatı doğrulanamadı"
    if price:
        observed = f"güncel fiyatı {price}"
    elif close:
        observed = f"son 5 dk kapanışı {close}"
    resistance = price_text(levels.get("resistance"))
    support = price_text(levels.get("support"))
    up = f"İzlenen direnç {resistance}." if resistance else "Direnç seviyesi doğrulanamadı."
    down = f"{support} altındaki kapanış desteği zayıflatır." if support else "Destek seviyesi doğrulanamadı."
    evidence = "Seviyeler kapanmış mumlardan hesaplandı." if support or resistance else "Seviye verisi yetersiz."
    return (
        f"**Durum:** {symbol} {observed}.\n"
        f"**Yukarı:** {up}\n"
        f"**Aşağı:** {down}\n"
        f"**Sonuç:** Model yorumu alınamadı. {evidence}"
    )


async def chat(
    snapshot, messages, tools=None, tool_executor=None, active_skills=None, *, json_mode=False, max_tokens=None
):
    cfg = await database.get_active_llm_config()
    if not cfg:
        return {"enabled": False, "status": "disabled", "text": None}
    selected = set(str(value) for value in (active_skills or []))
    skills = "\n\n".join(
        s["instructions"]
        for s in cfg["skills"]
        if s["enabled"] and (not selected or str(s["id"]) in selected or s["name"] in selected)
    )
    plain_turkish_instruction = ""
    if isinstance(snapshot, dict) and snapshot.get("plain_turkish"):
        plain_turkish_instruction = _build_plain_turkish_instruction()
    system = (
        get_persona(snapshot)
        + "\n"
        + TRADE_MANAGER_RULES
        + "\n"
        + get_output_rules(snapshot)
        + "\nSen Türkçe konuşan bir strateji araştırma asistanısın. TÜM yanıtlarını kesinlikle Türkçe ver. ÇALIŞMA KURALI: Düşünce sürecini, ara adımlarını, İngilizce iç konuşmanı, 'Let me...' tarzı ara monologları yanıtta GÖSTERME — kullanıcıya yalnızca nihai yanıtı yaz; nihai yanıtın dili her zaman Türkçe'dir. Bu uygulama, PostgreSQL/pgvector üzerinde sohbet, işlem, sinyal, karar ve teknik snapshot kayıtlarını arayabildiğin katmanlı bir sistem hafızasına sahiptir. Bu kişisel veya sınırsız bir hafıza değildir: yalnızca sisteme kaydedilmiş ve araçların döndürdüğü verilere erişebilirsin. İşlem, sinyal, açık pozisyon veya ayar bilgisi gerekiyorsa önce uygun veritabanı/arama aracını çağır; araç çağırmadan veri uydurma. İleri incelemede yalnızca gerektiğinde read_only_sql aracını kullan ve sadece dönen satırlara dayan. Kullanıcı istemedikçe geçmiş verileri çekme. Kullanıcı bir coin için analiz istediğinde gösterge değerlerini tek tek sıralayıp onu boğma ama gerekçesiz de bırakma: kompakt bir analiz yaz — 'şu an ne oluyor', 'bundan sonra ne olabilir' (yön + seviye + bozulma), 'kısaca neden' ve tek cümlelik sonuç. Paper-trading ve fiyat hedefiyle ilgili genel uyarı/not cümlelerini her yanıtta tekrarlama; yalnızca kullanıcı özellikle sorarsa veya somut bir veri sınırlaması analizi doğrudan etkiliyorsa belirt.\n"
        + skills
        + plain_turkish_instruction
    )
    conversation = [
        {"role": "system", "content": system},
        {"role": "user", "content": "Kullanılabilir araçlar ve özet context:\n" + _compact_json_dumps(snapshot)},
    ]
    context_messages, _estimated_tokens = _context_window_messages(messages)
    for item in context_messages:
        if not isinstance(item, dict):
            continue
        # Preserve tool-call metadata when the frontend sends a previous
        # assistant/tool exchange. Dropping it makes OpenAI-compatible APIs
        # reject the next request or return an empty answer.
        message = {"role": str(item.get("role", "user")), "content": item.get("content", "")}
        for key in ("tool_calls", "tool_call_id", "name"):
            if key in item:
                message[key] = item[key]
        conversation.append(message)
    payload = {"model": cfg["model"]["name"], "temperature": cfg["model"]["temperature"], "messages": conversation}
    if max_tokens:
        # DENETİM 3.3 #27: kelepçe — istemci tavanı aşamaz, negatif/0 default'a düşer.
        payload["max_tokens"] = _clamp_max_tokens(max_tokens)
    elif CHAT_MAX_TOKENS:
        # LLM-02: üst sınır — provider'ın sınırsız uzun yanıt üretmesini engeller.
        payload["max_tokens"] = CHAT_MAX_TOKENS
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if json_mode:
        # Structured-output call. OpenAI-compatible gateways (and the JSON
        # mode behind them) return the object inside content; the response is
        # then re-decoded by the caller. Some self-hosted gateways reject the
        # response_format key, so fall back to a plain call when refused.
        payload["response_format"] = {"type": "json_object"}
        payload.setdefault("temperature", 0.2)
    base_url = await validate_provider_url(cfg["provider"]["base_url"])
    url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"

    async def call():
        req = Request(
            url,
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + decrypt_key(cfg["provider"]["api_key_encrypted"]),
            },
            method="POST",
        )
        response = await safe_provider_open(req, timeout=45)
        return _decode_provider_response(await asyncio.get_running_loop().run_in_executor(_LLM_EXECUTOR, response.read))

    async def call_with_retry():
        last_error = None
        for attempt in range(2):
            try:
                return await call()
            except HTTPError as exc:
                # 2026-11-25 (chat hata düzeltmesi): 429/5xx GEÇİCİ sağlayıcı
                # arızasıdır; tek denemeyle kullanıcıya "hata" olarak dönüyordu.
                # Yalnız bu kodlarda bir kez yeniden denenir (Retry-After'a saygı,
                # en fazla 2 sn). 400/401/402/403 (plan, anahtar, şema) ASLA
                # yeniden denenmez — fallback yolu response_format'ı düşürür.
                if attempt == 0 and _retryable_provider_status(exc.code):
                    await asyncio.sleep(_retry_delay_seconds(exc))
                    continue
                raise
            except (TimeoutError, OSError) as exc:
                last_error = exc
                if attempt == 0:
                    await asyncio.sleep(0.4)
        raise RuntimeError(f"LLM gateway yanıt vermedi: {last_error}") from last_error

    def response_data(value):
        """Normalize compatible gateway wrappers and JSON-string data fields."""
        current = value
        for _ in range(3):
            if isinstance(current, str):
                try:
                    current = json.loads(current)
                except json.JSONDecodeError:
                    return current
            if isinstance(current, dict) and isinstance(current.get("data"), (dict, list, str)):
                current = current["data"]
                continue
            return current
        return current

    try:
        result = None
        try:
            result = await call_with_retry()
        except HTTPError as http_error:
            # Gateways that do not implement response_format commonly answer
            # with 4xx. Retry once without the key so a refused structured
            # call still yields the model text (parsing stays tolerant).
            if json_mode and http_error.code // 100 == 4:
                payload.pop("response_format", None)
                if payload.get("temperature") == 0.2:
                    payload["temperature"] = cfg["model"]["temperature"]
                try:
                    result = await call_with_retry()
                except Exception as exc:
                    raise RuntimeError(f"LLM gateway yanıt vermedi: {exc}") from exc
            else:
                raise
        tool_round = 0
        tool_stats = {"rounds": 0, "tool_calls": 0, "estimated_tokens": 0}
        # LLM-02: round ve token bütçesine ek olarak MUTLAK süre sınırı.
        tool_deadline = time.monotonic() + TOOL_LOOP_TOTAL_TIMEOUT
        # while True yerine bounded loop — ölü else clause kaldırıldı
        while tool_round <= TOOL_LOOP_MAX_ROUNDS:
            tool_round += 1
            if time.monotonic() > tool_deadline:
                raise RuntimeError(f"LLM araç döngüsü toplam süre sınırını aştı: {TOOL_LOOP_TOTAL_TIMEOUT} sn")
            estimated_tokens = _estimate_tokens(conversation)
            if estimated_tokens > TOOL_LOOP_TOKEN_BUDGET:
                raise RuntimeError(
                    f"LLM araç döngüsü token bütçesini aştı: ~{estimated_tokens} > {TOOL_LOOP_TOKEN_BUDGET}"
                )
            data = response_data(result)
            choices = data.get("choices", []) if isinstance(data, dict) else []
            first = choices[0] if choices else {}
            assistant = first.get("message") or {}
            usage = data.get("usage") or {} if isinstance(data, dict) else {}
            if isinstance(usage, dict) and (usage.get("total_tokens") or usage.get("prompt_tokens")):
                # LLM-02: her round TÜM konuşmayı yeniden gönderir; gerçek
                # maliyet round başına kullanımın TOPLAMIdır. Eskiden yalnız
                # son round yazılıyordu → maliyet olduğundan az görünüyordu.
                tool_stats["provider_total_tokens"] = int(tool_stats.get("provider_total_tokens") or 0) + int(
                    usage.get("total_tokens") or 0
                )
                tool_stats["provider_prompt_tokens"] = int(tool_stats.get("provider_prompt_tokens") or 0) + int(
                    usage.get("prompt_tokens") or 0
                )
                tool_stats["provider_completion_tokens"] = int(tool_stats.get("provider_completion_tokens") or 0) + int(
                    usage.get("completion_tokens") or 0
                )
            tool_calls = assistant.get("tool_calls", []) or []
            # A number of OpenAI-compatible gateways still emit the legacy
            # single-call function_call shape. Normalize it to the modern
            # tool_calls protocol before appending the follow-up messages.
            legacy_call = assistant.get("function_call")
            if not tool_calls and isinstance(legacy_call, dict) and legacy_call.get("name"):
                tool_calls = [
                    {
                        "id": f"legacy_call_{tool_round}",
                        "type": "function",
                        "function": legacy_call,
                    }
                ]
                assistant = {**assistant, "tool_calls": tool_calls}
            if not tool_calls or not tool_executor:
                break
            conversation.append(assistant)

            # 2026-11-25 (kullanıcı: "LLM çok geç yanıtlıyor"): araçlar SIRAYLA
            # çalışıyordu; model 3 araç isterse süreler toplanıyordu. Artık aynı
            # turdaki araçlar PARALEL çalışır (bkz. `execute_tool_calls`).
            tool_stats["tool_calls"] += len(tool_calls)
            started_tools = time.perf_counter()
            results = await execute_tool_calls(tool_calls, tool_executor)
            parallel_ms = int((time.perf_counter() - started_tools) * 1000)
            if len(results) > 1:
                logger.info("araç turu paralel: %d araç %d ms (round=%d)", len(results), parallel_ms, tool_round)
            for call_item, (name, tool_result) in zip(tool_calls, results):
                conversation.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_item.get("id", name),
                        "name": name,
                        "content": json.dumps(_trim_tool_result(tool_result), ensure_ascii=False, default=str),
                    }
                )
            payload["messages"] = conversation
            # Every tool round must be followed by a provider call, including
            # the last allowed round. Otherwise the last tool-call object is
            # incorrectly treated as the final assistant answer.
            result = await call_with_retry()
            tool_stats["rounds"] = tool_round
        else:
            # 2026-11-25 düzeltmesi (off-by-one): son izin verilen turda araç
            # çağrıldıysa döngü buraya düşüyor ve o turun ÜRETTİĞİ METİN
            # atılıp "round'da kesildi" hatası veriliyordu. Artık `result`
            # aynen aşağıdaki metin çıkarımına bırakılır; gerçekten metin
            # yoksa aşağıdaki boş-içerik koruması net hata üretir.
            logger.warning("araç döngüsü %s round'a ulaştı; son yanıt metni değerlendiriliyor", TOOL_LOOP_MAX_ROUNDS)
        # BOŞ İÇERİK DÜZELTMESİ (2026-09-18, kullanıcı raporu: "AI ▶ Provider
        # chat yanıtında metin bulunamadı" aralıklı geliyordu): GLM tipi
        # reasoning modeller ara zamanlarda asistan mesajını content="" ile
        # döndürüp metni reasoning_payload'a sıkıştırabiliyor. Eskiden bu
        # turda RawError atılıyordu; şimdi (1) içerik düzeyinde 1 yeniden
        # deneme, (2) son çare reasoning akışını yanıt olarak kullan.
        choices: list = []
        text = None
        finish_rule = None
        for content_attempt in (1, 2):
            data = response_data(result)
            if isinstance(data, str):
                return {
                    "enabled": True,
                    "status": "ok",
                    "text": data,
                    "tool_loop": {**tool_stats, "estimated_tokens": _estimate_tokens(conversation)},
                }
            choices = data.get("choices", []) if isinstance(data, dict) else []
            final_message = choices[0].get("message") if choices else None
            finish_rule = choices[0].get("finish_reason") if choices else None
            text = _message_text(final_message) or (data.get("output_text") if isinstance(data, dict) else None)
            if text:
                break
            if content_attempt == 1:
                logger.warning(
                    "sağlayıcı asistan içeriği boş döndürdü (round=%s, reasoning=%s) — içerik düzeyinde 1 yeniden deneme",
                    tool_round,
                    "var" if str((final_message or {}).get("reasoning_content") or "").strip() else "yok",
                )
                result = await call_with_retry()
        if not text:
            reasoning_text = (
                str((choices[0].get("message") or {}).get("reasoning_content") or "").strip() if choices else ""
            )
            if isinstance(snapshot, dict) and snapshot.get("quick_lane"):
                text = _quick_symbol_fallback(snapshot)
                finish_rule = None
            elif reasoning_text and not _looks_english(reasoning_text):
                text = reasoning_text
                logger.warning("son çare: reasoning akışı yanıt olarak iletildi (%d karakter)", len(reasoning_text))
            elif reasoning_text:
                # FALLBACK KORUMASI (2026-09-18, kullanıcı raporu: ham ham İngilizce
                # reasoning sohbete sızıyordu): GLM İngilizce düşündüğü için
                # reasoning_content başka dilde — KULLANICIYA İLETMEZ, temiz
                # hata gösterilir (kullanıcı kuralı: Türkçeden başka dil yok).
                raise RuntimeError(
                    "Sağlayıcı yanıtı boş döndü; reasoning içeriği başka dilde olduğu için iletilmedi (kural: yanıt yalnızca Türkçe)"
                )
            else:
                raise RuntimeError("Sağlayıcı yanıtı 2 denemede de boş döndü — metin ve reasoning içeriği yok")
        # KESİLME KORUMASI (2026-09-18; 2026-11-25 kullanıcı: "token sınırı
        # yüzünden yanıt yarım kalmasın"):
        #   * `finish_reason == "length"` ise DEVAM turu(ları) yapılır; metin
        #     birleştirilir (tek tur yetmiyordu — uzun yanıt ikinci turda da
        #     kesilebiliyordu).
        #   * Tur sayısı `LLM_CONTINUE_MAX_ROUNDS` (vars. 2), toplam uzunluk
        #     `LLM_ANSWER_MAX_CHARS` (vars. 12000) ile sınırlı → sonsuz döngü yok.
        #   * Tüm turlara rağmen hâlâ "length" ise metin korunur, sonuna " …"
        #     eklenir ve sonuçta `truncated: True` işaretlenir (sessiz yarım
        #     cümle yerine görünür bilgi).
        try:
            max_rounds = max(0, int(os.getenv("LLM_CONTINUE_MAX_ROUNDS", "2")))
        except ValueError:
            max_rounds = 2
        max_chars = max(2000, int(os.getenv("LLM_ANSWER_MAX_CHARS", "12000")))
        used_rounds = 0
        while finish_rule == "length" and used_rounds < max_rounds and (text is None or len(text) < max_chars):
            used_rounds += 1
            continue_messages = list(conversation)
            if text:
                continue_messages.append({"role": "assistant", "content": text})
                continue_prompt = (
                    "Kaldığın yerden, kaldığın cümleyi kesintisiz kapatıp devam et. "
                    "Ara monolog ekleme; sadece kalan yanıtı tamamla."
                )
            else:
                continue_prompt = "Final yanıtı tamamla; ara monolog ekleme."
            continue_messages.append({"role": "user", "content": continue_prompt})
            continue_payload = {**payload, "messages": continue_messages}
            if "max_tokens" in continue_payload:
                continue_payload["max_tokens"] = max(int(continue_payload["max_tokens"]), 400)
            try:
                cont_req = Request(
                    url,
                    data=json.dumps(continue_payload).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + decrypt_key(cfg["provider"]["api_key_encrypted"]),
                    },
                    method="POST",
                )
                cont_response = await safe_provider_open(cont_req, timeout=45)
                cont_raw = await asyncio.get_running_loop().run_in_executor(_LLM_EXECUTOR, cont_response.read)
                cont_data = response_data(_decode_provider_response(cont_raw))
                cont_choices = cont_data.get("choices", []) if isinstance(cont_data, dict) else []
                cont_message = cont_choices[0].get("message") if cont_choices else None
                cont_text = _message_text(cont_message) or (
                    cont_data.get("output_text") if isinstance(cont_data, dict) else None
                )
                finish_rule = cont_choices[0].get("finish_reason") if cont_choices else None
                if cont_text:
                    text = (text + cont_text) if text else cont_text
                    logger.warning(
                        "kesilme koruması: devam turu %d uygulandı (+%d karakter)", used_rounds, len(cont_text)
                    )
                else:
                    break
            except Exception as cont_exc:
                logger.warning(
                    "kesilme koruması: devam turu başarısız — mevcut metin iletildi (%s)", type(cont_exc).__name__
                )
                break
        truncated = finish_rule == "length"
        if truncated and text:
            text = str(text).rstrip() + " …"
            logger.warning(
                "kesilme koruması: %d devam turuna rağmen yanıt uzunluk sınırında "
                "(toplam %d karakter) — '…' ile işaretlendi",
                used_rounds,
                len(text),
            )
        tool_stats["estimated_tokens"] = _estimate_tokens(conversation)
        return {
            "enabled": True,
            "status": "ok",
            "text": text,
            "model": cfg["model"]["name"],
            "generated_at": time.time(),
            "tool_loop": tool_stats,
            "truncated": bool(truncated),
            "continue_rounds": used_rounds,
        }
    except Exception as exc:
        return {"enabled": True, "status": "error", "text": None, "error": str(exc)}


async def stream_chat(snapshot, messages, tools=None, tool_executor=None, active_skills=None, max_tokens=None):
    """SSE-compatible chat path with the same tool loop as buffered chat.

    Providers differ in streaming tool-call support. When tools are supplied,
    execute the canonical tool loop first and expose its lifecycle as SSE;
    this prevents streaming mode from silently losing agent capabilities.

    ``max_tokens``: yanıt uzunluğu üst sınırı (None = sınırsız, eski davranış).
    Hızlı şerit kısa yanıt ister — uzun yanıt hem daha yavaş ilk-jeton hem boşa
    maliyettir (2026-09-17).
    """
    if tools and tool_executor:
        # 2026-11-25 (heartbeat): araç döngüsü uzun sürdüğünde SSE bağlantısı
        # ilk bayta kadar sessiz kalıyor, ters proxy/browser idle-timeout ile
        # kopuyordu (kullanıcıya "hata" olarak yansıyordu). Döngü arka planda
        # çalışırken periyodik `heartbeat` gönderilir.
        task = asyncio.create_task(chat(snapshot, messages, tools, tool_executor, active_skills, max_tokens=max_tokens))
        started = time.monotonic()
        while not task.done():
            await asyncio.wait({task}, timeout=STREAM_HEARTBEAT_SEC)
            if task.done():
                break
            yield {"event": "heartbeat", "data": {"elapsed_sec": round(time.monotonic() - started, 1)}}
        try:
            result = task.result()
        except asyncio.CancelledError:
            task.cancel()
            raise
        except Exception as exc:
            yield {"event": "error", "data": {"status": "error", "error": str(exc), "error_code": "provider_error"}}
            return
        # GÖRÜNÜRLÜK (2026-09-18, sohbet sayfası teşhisi): `chat()` hataları
        # YUTAR — {"status": "error", "text": None} veya {"status": "disabled"}.
        # Eskiden delta hiç gönderilmiyor, sadece `done` taşıyordu → istemci
        # terminal kabul edip NE HATA NE YANIT gösteriyordu (kullanıcı raporu:
        # "mesajlara yanıt gelmiyor, hata da yok"). "disabled" durumu özellikle
        # sinsi: LLM anahtar kapalı/aktif model referansı kırık olduğunda
        # döner ve sohbet sayfası bomboş kalır. Her iki durumu da SSE hatası
        # olarak ilet — istemci UI'da gerçek mesajı görüntüler.
        if result.get("status") == "error":
            yield {
                "event": "error",
                "data": {
                    "status": "error",
                    "error_code": "provider_error",
                    "error": result.get("error") or "LLM yanıtı üretilemedi (sağlayıcı mesajı yok)",
                },
            }
            return
        if result.get("status") == "disabled" or not result.get("text"):
            yield {
                "event": "error",
                "data": {
                    "status": "disabled",
                    "error_code": "llm_disabled",
                    "error": "Aktif LLM yapılandırması yok — Ayarlar > LLM/Provider sekmesinden LLM'i etkinleştirin ve aktif sohbet modelini seçin",
                },
            }
            return
        yield {"event": "delta", "data": {"text": result["text"]}}
        yield {"event": "done", "data": {**result, "provider_stream": False, "tool_loop": True}}
        return
    cfg = await database.get_active_llm_config()
    if not cfg:
        yield {"event": "error", "data": {"status": "disabled", "error": "Aktif LLM yapılandırması yok"}}
        return
    skills = "\n\n".join(s["instructions"] for s in cfg["skills"] if s["enabled"])
    plain_turkish_instruction = ""
    if isinstance(snapshot, dict) and snapshot.get("plain_turkish"):
        plain_turkish_instruction = _build_plain_turkish_instruction()
    system = (
        get_persona(snapshot)
        + "\n"
        + TRADE_MANAGER_RULES
        + "\n"
        + get_output_rules(snapshot)
        + "\nSen Türkçe konuşan bir strateji araştırma asistanısın. ÇALIŞMA KURALI: Düşünce sürecini, ara adımlarını, İngilizce iç konuşmanı, 'Let me...' tarzı ara monologları yanıtta GÖSTERME — kullanıcıya yalnızca nihai yanıtı yaz; nihai yanıtın dili her zaman Türkçe'dir. Yalnızca sağlanan public market verisini yorumla; gerçek emir veya işlem talimatı verme. Coin analizinde kullanıcıyı gösterge detayıyla boğma ama gerekçesiz bırakma: önce durumu, sonra olası senaryoları (yön + seviye + bozulma), sonra tek neden cümlesi, en sonda net sonucu söyle.\n"
        + skills
        + plain_turkish_instruction
    )
    conversation = [
        {"role": "system", "content": system},
        {"role": "user", "content": "Güncel snapshot:\n" + _compact_json_dumps(snapshot)},
    ]
    for item in (messages or [])[-12:]:
        if isinstance(item, dict):
            conversation.append({k: item[k] for k in ("role", "content") if k in item})
    payload = {
        "model": cfg["model"]["name"],
        "temperature": cfg["model"]["temperature"],
        "messages": conversation,
        "stream": True,
    }
    if max_tokens:
        # DENETİM 3.3 #27: akış yüzeyinde de aynı kelepçe.
        payload["max_tokens"] = _clamp_max_tokens(max_tokens)
    elif CHAT_MAX_TOKENS:
        payload["max_tokens"] = CHAT_MAX_TOKENS
    base_url = await validate_provider_url(cfg["provider"]["base_url"])
    url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"
    # DENETİM 3.4 #38: `try` GİRİŞİNDEN ÖNCE tanımlanır. `reader` ve response
    # holder'ı aşağıdaki `finally` bloğunda her koşulda kullanılıyor; sağlayıcı
    # çağrısı daha `open` bile edilmeden patlarsa `finally` bunlara
    # NameError fırlatmamalı. `reader=None` → kapatılacak aktif iş yok demektir.
    _response_holder: dict = {"response": None}
    reader = None

    def _close_stream_response():
        response = _response_holder.get("response")
        if response is None:
            return
        try:
            response.close()
        except Exception:
            pass

    try:
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + decrypt_key(cfg["provider"]["api_key_encrypted"]),
        }
        import queue

        lines = queue.Queue()

        def _drain_response(response, sink):
            """Gövdeyi SENKRON okur — ayrı thread'de çalıştırılmalıdır (LLM-01).

            `for raw_line in response:` soket üzerinde BLOKE EDEN bir okumadır.
            `async def` gövdesinde çalıştırıldığında FastAPI event-loop'unu
            kilitler; tarama, pozisyon yönetimi ve WS döngüleri tamamen durur.
            """
            try:
                if response.status >= 400:
                    sink.put(
                        ("error", f"Provider HTTP {response.status}: {response.read(1000).decode(errors='replace')}")
                    )
                    return
                for raw_line in response:
                    sink.put(("line", raw_line.decode("utf-8", errors="replace")))
            except HTTPError as exc:
                sink.put(("error", _provider_http_error(exc)))
            except Exception as exc:
                sink.put(("error", str(exc)))
            finally:
                # DENETİM 3.4 #38: gövde biter bitmez soketi serbest bırak.
                # `response` her yolda (normal/404/hata) kapatılmalı.
                try:
                    response.close()
                except Exception:
                    pass
                sink.put(("done", None))

        # `reader` ve `_close_stream_response` `try` DIŞINDA tanımlı (yukarıda);
        # burada yalnızca response'u holder'a kaydediyoruz.
        async def read_stream():
            try:
                request = Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
                response = await safe_provider_open(request, timeout=STREAM_OPEN_TIMEOUT)
                _response_holder["response"] = response
                # DENETİM 3.4 #38: Uzun süre BLOKLAYAN gövde okuması
                # `security._LLM_EXECUTOR` (LLM-03) havuzuna alındı — bu havuz
                # tam olarak provider çağrıları için ayrılmıştı ve
                # `asyncio.to_thread'in` varsayılan ORTAK havuzunu tıkamaz.
                # NOT: Aşağıdaki 1 sn'lik kuyruk beklemesi BİLEREK varsayılan
                # havuzda bırakıldı; `_LLM_EXECUTOR` sınırlıdır (8 worker) ve
                # her akış bir worker'ı akış boyunca tutar — 8 eşzamanlı akışta
                # poll'ü de aynı havuza koymak tıkanmaya yol açardı.
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(_LLM_EXECUTOR, _drain_response, response, lines)
            except HTTPError as exc:
                lines.put(("error", _provider_http_error(exc)))
                lines.put(("done", None))
            except Exception as exc:
                lines.put(("error", str(exc)))
                lines.put(("done", None))
            finally:
                _close_stream_response()

        reader = asyncio.create_task(read_stream())
        emitted = False
        reasoning_parts: list[str] = []
        stream_deadline = time.monotonic() + STREAM_TOTAL_TIMEOUT
        while True:
            if time.monotonic() > stream_deadline:
                # LLM-01: hiç bitmeyen akış bağlantıyı ve okuma thread'ini
                # sonsuza kadar tutmasın.
                # DENETİM 3.4 #38: `reader.cancel()` thread'i durdurmuyor;
                # soket açık kalıyordu. Önce bağlantıyı kapat (drain thread'i
                # EOF ile döner), sonra iptal et. `gather` BEKLENMEZ: hiç
                # bitmeyen bir akışta sonsuza dek asılı kalırdı.
                _close_stream_response()
                reader.cancel()
                raise RuntimeError(f"LLM akışı toplam süre sınırını aştı: {STREAM_TOTAL_TIMEOUT} sn")
            # P1-7 (2026-10-07): Eskiden `asyncio.wait_for(asyncio.to_thread(lines.get), 1.0)`
            # idi. wait_for timeout anında TÜKETİCİ bekleyişini iptal eder ama
            # `lines.get()` üzerinde bloklu işçi thread İPTAL EDİLEMEZ → her
            # timeout'ta bir thread havuzda kalıcı olarak sızar. Varsayılan havuz
            # DB çağrılarıyla paylaşıldığı için (database.py) tüm DB kuyruğa
            # girerdi. Yeni yardımcı `queue.get(timeout=...)` ile KENDİ kendine
            # en geç `now+0.25sn`de döner; blok süresi `stream_deadline`e de
            # kelepçelenir → hiçbir işçi sonsuza dek beklemez, sızıntı OLMAZ.
            kind, raw_line = await asyncio.to_thread(
                _poll_queue_until, lines, min(stream_deadline, time.monotonic() + 0.25)
            )
            if kind is None:
                continue
            if kind == "error":
                _close_stream_response()
                reader.cancel()
                raise RuntimeError(raw_line)
            if kind == "done":
                break
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            data = item.get("data", item) if isinstance(item, dict) else item
            choices = data.get("choices", []) if isinstance(data, dict) else []
            delta = choices[0].get("delta", {}) if choices else {}
            # BOŞ YANIT DÜZELTMESİ (2026-09-18, kullanıcı raporu: "chat
            # sayfasında LLM yanıtları boş geliyor"): ZORUNLU kural ("monolog
            # gösterme") GLM interleaved-thinking'te metni reasoning_content
            # delta'larına sıkıştırabiliyor; content delta hiç gelmiyor ve
            # akış emitted=False ile done dönüyordu → istemci HATA GÖRMEDEN
            # bomboş bırakıyordu. Deltas toplanır; content gelmezse son çare
            # olarak kullanılır (aşağıda).
            reasoning_delta = delta.get("reasoning_content") if isinstance(delta, dict) else None
            if reasoning_delta:
                reasoning_parts.append(str(reasoning_delta))
            text = _message_text(delta) or (choices[0].get("text") if choices else None)
            if text:
                emitted = True
                yield {"event": "delta", "data": {"text": text}}
        await reader
        if not emitted:
            reasoning_text = "".join(reasoning_parts).strip()
            if isinstance(snapshot, dict) and snapshot.get("quick_lane"):
                yield {"event": "delta", "data": {"text": _quick_symbol_fallback(snapshot)}}
                emitted = True
            elif reasoning_text and not _looks_english(reasoning_text):
                # SON ÇARE (akış): sağlayıcı metni reasoning_content'te
                # sıkıştırdı — Türkçe metin var; sessiz boş yerine yanıt
                # olarak ilet (kural: düşünce gösterme, ama boş yanıt daha kötü).
                yield {"event": "delta", "data": {"text": reasoning_text}}
                emitted = True
                logger.warning(
                    "son çare (akış): metin reasoning_content'te geliyordu (%d karakter)", len(reasoning_text)
                )
            elif reasoning_text:
                # Görünür hata: sessiz boş bırakma (kullanıcı kuralı:
                # Türkçeden başka dil kullanılmaz).
                yield {
                    "event": "error",
                    "data": {
                        "status": "error",
                        "error": "Sağlayıcı yanıtı reasoning'de başka dilde üretti (kural: yanıt yalnızca Türkçe) — mesajı tekrar gönder",
                    },
                }
                return
            else:
                # Hiç içerik gelmedi: sessiz boş bırakma yerine açık hata göster.
                yield {
                    "event": "error",
                    "data": {
                        "status": "error",
                        "error": "Sağlayıcı yanıtı boş döndü; mesajı tekrar gönderin veya LLM sağlayıcı ayarlarını kontrol edin",
                    },
                }
                return
        yield {
            "event": "done",
            "data": {
                "status": "ok",
                "model": cfg["model"]["name"],
                "generated_at": time.time(),
                "provider_stream": True,
                "emitted": emitted,
            },
        }
    except Exception as exc:
        yield {"event": "error", "data": {"status": "error", "error": str(exc)}}
    finally:
        # DENETİM 3.4 #38: üretici (generator) istemci bağlantısı kopması
        # yüzünden yarıda kapatılırsa `GeneratorExit` atılır ve `except
        # Exception` YAKALAMAZ. Burada bağlantıyı her koşulda kapatıyoruz.
        #
        # `reader.cancel()` SADECE await noktasında keser; `run_in_executor`
        # üzerinde çalışan `for raw_line in response:` döngüsü bloklı kaldığı
        # için task GERÇEKTEN bitmez. Bu yüzden burada `gather` ile BEKLENMEZ —
        # beklenirse hiç bitmeyen bir akışta generator temizliği sonsuza dek
        # asılı kalır (regresyon). `response.close()` soketi kapatır, drain
        # thread'i kendiliğinden `HTTPError`/EOF ile döner ve task tamamlanır.
        _close_stream_response()
        if reader is not None and not reader.done():
            reader.cancel()
