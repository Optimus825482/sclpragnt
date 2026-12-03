---
name: spot-futures-divergence-analyst
description: Binance TR spot, Binance Global spot ve Binance Futures 5dk verilerini birlikte inceleyerek sembol analizi, iki coin karşılaştırması, spot-vadeli uyumsuzluk (tuzak) tespiti ve açık pozisyon kâr takip (trailing stop) planı üreten taşınabilir ajan becerisi.
---

# Spot-Vadeli Uyumsuzluk & Karşılaştırma Analisti

Bu beceri; **Binance TR spot**, **Binance Global spot** ve **Binance Futures** verilerini aynı anda okuyarak tek bir coini analiz etmek, iki veya daha fazla coini yan yana kıyaslamak ve açık pozisyon için kâr kilitleme / çıkış planı üretmek için kullanılır.

## 1. Ne Zaman Kullanılır?
- Kullanıcı tek bir coin sorduğunda ("OPGTRY ne olur?", "gireyim mi / tutayım mı / çıkayım mı?")
- Kullanıcı iki veya daha fazla coini kıyasladığında ("STRKTRY vs OPGTRY", "hangisi daha sağlam?")
- Vadeli ateşleme radarı veya momentum taramasından gelen bir adayın **gerçek alım mı yoksa vadeli tuzağı mı** olduğunu doğrulamak gerektiğinde.

## 2. 4 Katmanlı Veri Toplama Protokolü

Her aday için aşağıdaki 4 katmanı eksiksiz topla (ScalperAgent içinde doğrudan `compare_spot_futures_symbols` aracını çağır):

1. **Katman 1 — Binance TR Spot:**
   - `5m` ve `15m` mumlar: `EMA20`, `SMA99`, son 20 bar tepeye uzaklık (`dd_from_high_pct`), `15dk / 1s / 4s` getiriler.
   - `5dk Hacim Oranı` (yeni açılan mumun ilk 3 dakikasında bir önceki kapanmış barın oranı korunur; mum başı `0.03×` sıfırlaması tuzağına düşülmez).
   - `Üst Satış Baskısı (Üst Fitil %)`: son ve bir önceki `5m` mumun üst fitil oranı.
   - Top-10 Emir Defteri: `Best Bid/Ask`, `Spread (bps)`, `Alıcı TRY / Satıcı TRY` ve `Emir Defteri Dengesi`.
2. **Katman 2 — Binance Global Spot (`*USDT`):**
   - 24 saatlik değişim (`%`) ve 24s Global hacim (`$M`).
   - Son 3–4 `5m` barda **Global Alım %** (`taker_buy_quote / quote_volume`) ve son 3 `1m` barda anlık akış.
3. **Katman 3 — Binance Futures Perpetual (`*USDT`):**
   - Son 5 `5m` barda **Vadeli Alıcı Gücü (`buySellRatio`)** dizisi (`1.00×` dengeli, `1.60×+` çok güçlü alıcı, `0.80×` altı satıcı baskısı).
4. **Katman 4 — Uyumsuzluk & Karar Kuralları:**
   - **Sağlıklı Uyum (2. Dalga / Temiz Giriş):** `Vadeli Alıcı ≥ 1.30×`, `Global Alım ≥ %55`, `EMA20 mesafesi ≤ +%2.5`, `Üst Fitil < %35`, yüksek likidite (`Global Hacim ≥ $10M`).
   - **Vadeli-Spot Uyumsuzluğu (Tuzak Riski):** `Vadeli Alıcı ≥ 1.60×` **AMA** `Global Alım < %42` (özellikle sığ tahtada `< $5M`). *Yorum:* Vadeli taraf tek başına fiyat itiyor ama Global spot eşlik etmiyor; tepeden kovalanmaz, açık pozisyon varsa trailing stop sıkılaştırılır.
   - **Aşırı Uzama / Fitil Reddi:** `EMA20 mesafesi > +%3.5` veya `Üst Fitil ≥ %55` → tepeden kovalanmaz, düzeltme beklenir.
   - **Açık Pozisyon Yönetimi (`C2_RUNNER_12PCT`):**
     - Tepe `+%1.5` görüldüğünde stop maliyete çekilir (`giriş × 1.0015`, başabaş koruması).
     - Tepe `+%2.5` görüldüğünde tepe noktasının `%1.5` altı kâr takip (trailing) stop olarak izlenir (`tepe × 0.985`).
     - `Vadeli Alıcı < 0.80×` ve `Global Alım < %38` görülürse alıcı tükenişi kabul edilip kâr korunarak çıkılır.

## 3. Çıktı Formatı (Öz Türkçe, Jargonsuz)

- **Karşılaştırma yapılıyorsa** önce yan yana sade bir tablo sun:
  `24s / Global Hacim` · `15dk / 1s / 4s` · `5dk EMA20 Uzaklığı` · `Tepeye Uzaklık` · `Vadeli Alıcı Gücü` · `Global Spot Alım` · `TR Defter / Spread` · `5dk Hacim / Üst Fitil`.
- **Net Hüküm:**
  - Yeni giriş için hangi sembolün neden önde olduğunu 2–3 cümlede söyle.
  - Kullanıcının açık pozisyonu varsa (giriş fiyatı biliniyorsa) **net `TUT` / `ÇIK` / `Kâr Kilidi (₺)`** seviyesini ver.
- **Disiplin:** Paper-only / risk kurallarına sadık kal; asla stop kaldırma veya tepeden kör alım önerme.
