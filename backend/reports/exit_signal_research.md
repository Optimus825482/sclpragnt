# Daha Başarılı Çıkış Sinyali — Derin Araştırma Raporu

Tarih: 2026-10 · Kapsam: akademik + ampirik literatür taraması, kendi ölçümlerimizle karşılaştırma
Soru (Erkan): "Hedef en az zararla çıkmak değil, **maksimum kârı alıp çıkmak**. Tepeyi tam bilemeyeceğimize göre 'artık dönebilir' kararını daha başarılı nasıl üretiriz?"

---

## 0. Özet — 7 bulgu, 4 uygulanabilir adım

| # | Bulgu | Kaynak | Bizde karşılığı |
|---|---|---|---|
| 1 | Çıkış kuralı eklemek, 8.810 eşleştirilmiş testte yıllık getiriyi **%89,8 vakada DÜŞÜRDÜ** (medyan −7,7 puan) | SpreadAtlas (2026) | Beklentiyi çıkıştan değil, giriş seçiciliğinden beklemeliyiz |
| 2 | Trailing stop ancak stop mesafesi **gürültü tabanını aştığında** kazandırır; taban ≈ **0,38 ATR**, en iyi bölge **0,8–1,0 ATR** | Viaggi, SSRN (2026) | Sabit %1,2 eşiği yerine **ATR birimi** |
| 3 | ATR çarpanında **düz/duyarsız bölge** var (k ∈ 3,5–7,0 günlük); optimizasyon aşırı-uyum üretir | Fonseca, *Mathematics* (2026) | Çarpanı ince ayarlamaya çalışmayacağız, bant seçeceğiz |
| 4 | Kâr-al tetikleyicileri **yön tahmini değil, volatilite zamanlaması**; tetik sonrası dönüş oranı ~%50 (yazı-tura) | Tanaka, Zenodo (2026) | "Tepe sinyali" arayışının sınırı: kazanç yön değil **varyans azaltma** |
| 5 | Hayatta kalan tek uygulanabilir avantaj: **pasif maker limit** ile çıkış (+0,25 Sharpe) | Tanaka (2026) | Komisyon = en büyük kaldıraç (aşağıda) |
| 6 | Mikro-yapı sinyalleri gerçek ama **zayıf**; standart perakende komisyonla **hiçbir strateji ayakta kalmıyor** | Pindza, *Frontiers* (2026) | CVD/taker tek başına beklenti üretmez (bizim J≈0,01–0,13 ölçümümüzle aynı) |
| 7 | Order-flow imbalance 100 ms'de getiri varyansının ~%7,5'ini açıklıyor, **30 saniyeden sonra ekonomik değeri yok** | Garaj, Charles Univ. (2026) | 60 sn / 5 dk pencereli CVD çok yavaş — sadece "tükeniş teyidi" olarak kullanılmalı |

**Sonuç cümlesi:** Literatür ve kendi ölçümümüz aynı yeri gösteriyor — *daha iyi bir tepe-tespit göstergesi* aramak verimsiz. Kârı büyüten üç gerçek kol: **(a) giriş seçiciliği, (b) ATR'ye ölçekli geniş izleme + rejim değişim tespiti, (c) komisyon/kayma maliyetini düşüren icra (maker limit)**.

> **Bölüm 6 (doğrulanmış gerçek tarife) bu raporun en sert sonucudur:** Bronz tarifede taker+taker gidiş-dönüş **%0,40**. Ölçülen en iyi politika brütte +%0,09, en iyi filtre+çıkış kombinasyonu brütte +%0,28 → maker dışında hiçbir kombinasyon pozitif değil. Yani panelin 180 günlük **−%0,46/işlem** sonucu neredeyse tamamen **komisyondur**; çıkış kuralı değil.

---

## 1. Literatür detayı

### 1.1 Çıkış kuralı eklemek çoğu zaman zarar veriyor
SpreadAtlas 8.810 eşleştirilmiş backtest (giriş kuralı aynı, tek fark çıkış kuralı) yaptı. 13 farklı çıkış tipi (SL %1/2/3, trailing %2/3/5, TP %1/2/3, kombinasyonlar, 12/48 bar sonra çıkış).
- Yıllık getiri çıkış kuralıyla **yükseldi: %6,8** · değişmedi %3,5 · **düştü %89,8**
- Medyan değişim **−7,7 puan**; ikinci dönemde yükselen oran sadece %13,7
- Yani "stop koy, kâr al" refleksi, giriş kenarı zayıfsa **kenarı yiyor**.

**Bize anlamı:** Mevcut sistemimizin 180 günlük gerçek sonucu (3.396 işlem, ort. −%0,46) tam bu tabloya uyuyor. Çıkış kuralını mükemmelleştirmek −%0,46'yı +%1 yapmaz; girişi ve maliyeti düzeltmeden olmaz.

### 1.2 Trailing stop'un doğru ölçeği: ATR ve gürültü tabanı
Viaggi (SSRN 6432558) girişleri **rastgeleleştirerek** sadece çıkış mekaniğini izole etti; sabit stop ile trailing'i aynı 1:1 risk-ödül yapısından başlattı ki fark sadece dinamik davranıştan gelsin. DAX, NASDAQ, Altın; intraday + swing.
- Hesaplanan **gürültü tabanı ≈ 0,38 ATR** (%95 bootstrap GA [0,12; 0,53])
- Trailing, stop mesafesi bu bandı aştığında sistematik olarak avantajlı
- **En güçlü bölge 0,8–1,0 ATR**

**Bize anlamı:** Sabit `%1,2` retreat eşiği semboller arası ölçeklenmiyor. 1 dk ATR'si %0,3 olan sembolde 1,2 = 4 ATR (çok geniş, kârın çoğu geri verilir), ATR'si %1,5 olanda 0,8 ATR (gürültüde stop). **Eşiği ATR'ye çevirmek ölçülebilir bir iyileştirme.**

### 1.3 Aşırı-uyum tuzağı ve intrabar sıralama yanlılığı
Fonseca (*Mathematics* 14(12):2182, 2026): 18 yıl NASDAQ-100, point-in-time evren, CSCV ile 14 konfigürasyonlu ATR çarpan ızgarası → **k ∈ [3,5; 7,0] aralığında CAGR neredeyse düz (10,28–10,39)**. Ayrıca "stop-exit sequencing violations" adlı bir yanlılık sınıfı tanımlıyor: aynı barda hem TP hem SL seviyesi görülürse hangisinin önce geldiği bilinemez.

**Bize anlamı:** (a) ATR çarpanını 0,05 adımlarla optimize etmek sahte kazanç üretir — bant seçip bırakacağız. (b) Bizim merdiven testi mum kapanışıyla çalışıyor; **aynı mum içinde TP ve stop çakışması yok** ama gerçek dolumda sıralama belirsiz → ölçümümüz iyimser değil, *belirsiz*; canlıda muhafazakâr varsayım (kötü sıralama) kullanılmalı.

### 1.4 Kâr-al tetikleri yön tahmin etmiyor
Tanaka (Zenodo 20840128, 2026): ~696 gün saatlik veri, 8 tetik varyantı, kripto long-short portföyü.
- Tetik sonrası dönüş oranı **tüm spesifikasyonlarda ~%50**
- En iyi yön filtresi ~%53, **çoklu-test düzeltmesinden sonra kayboluyor**
- P&L ayrıştırması: Sharpe artışı **getiri artışı değil, volatilite düşüşü**
- Tek icra-dayanıklı varyant: **sabit bant + pasif maker limit** → +0,25 Sharpe, Bonferroni p≈0,53 (yani istatistiksel olarak kanıtlanmış değil)

**Bize anlamı:** "Zirveden %1,2 düşünce çık" kuralının yaptığı iş büyük ölçüde **volatilite kesmek**. Bu kötü değil — ama ona "tepe tespiti" diye bakarsak yanılırız ve gereksiz metrik ekleyip sinyali bozarız. Ayrıca bizim ölçtüğümüz `+0,23%` filtre üstünlükleri de aynı çoklu-test riskine tabi: **11 politika × 5 gösterge × 12 eşik = ~660 test** yaptık, Bonferroni ile anlamlılık eşiği çok yüksek. Bu yüzden filtreleri "kanıtlanmış" değil, "umut verici" sayıyorum.

### 1.5 Mikro-yapı: gerçek ama zayıf, ve çok kısa ömürlü
- Pindza (*Frontiers in Blockchain* 2026): 3M+ dakikalık gözlem, 6 kripto, 9 mikro-yapı ölçüsü, purged walk-forward → özellikler istikrarlı seçiliyor, **ama gerçekçi borsa ücretleriyle hiçbir strateji ayakta kalmıyor**; bir coinden diğerine transfer olmuyor. En sağlam özellikler: **range tabanlı spread vekilleri ve gerçekleşen volatilite**.
- Garaj (Charles Univ. 2026): BTC perp, 100 ms, 20 seviye derinlik → OFI 100 ms ufkunda OOS getiri varyansının **~%7,5'ini** açıklıyor, **30 saniyeden sonra ekonomik anlam yok**.
- Smutný (Charles Univ. 2025): emir defteri asimetrisi kısa vadeli getirileri anlamlı öngörüyor; **sermaye baskısının büyük olduğu taraf** sonraki hareketi daha çok etkiliyor (bizim `depth_imbalance` özelliğini destekliyor, ama kısa ufukta).
- Doan & Vo (*British Accounting Review* 2025): spot/futures/opsiyon order imbalance'ları birbirinin getiri ve volatilite öngörüsünü iyileştiriyor — tek başına değil, **birleşince**.

**Bize anlamı:** `cvd5/cvd15/taker5` 60 sn–5 dk pencereleriyle "tepe" ayırt etmeye çalışmak, literatürün "sinyal 30 sn'de ölüyor" bulgusuyla çelişiyor. Bu göstergeleri **yön kararı** için değil, **tükeniş/teyit** için ve **kısa pencereyle** kullanmalıyız.

### 1.6 Kısmi kâr alma: çelişkili kanıt
- Bulkowski / Bandy (Active Trader 2009, testler): **kademeli çıkış (scale out) her testte tam çıkıştan daha az kâr** bıraktı — "daha az kâr istiyorsan kademeli çık".
- MemeAssist 53 pozisyonluk *paper* kohort (2026, strateji-seçilmiş, küçük örnek): sabit TP çıkışları ort. **+%11,2**, izlemeli momentum-fade çıkışları **+%52,7**; sabit stop −%40,1. Model kuralı: **erken kısmi TP + kalanı izlemeli taban**. (Kendi metodoloji notları: kayma/gecikme yok, popülasyon iddiası değil.)

**Bize anlamı:** Kısmi TP'nin kendisi kâr *azaltıcı* (Bulkowski daha güçlü kanıt); ama MemeAssist'in farkı kalan pozisyonu **izlemeli tabana** bırakması. Yani "TP1 + kalanı geniş ATR izi" kombinasyonu, "TP1 + kalanı hemen kapat"tan iyi. Bizim ölçümümüz de aynı yöne bakıyor: TP+1 kazanma %71 ama ortalama −%0,09 → kısmi TP tek başına yetmiyor.

### 1.7 "Artık dönebilir" kararının formel hali: rejim değişim (disorder) modeli
Ekşi & Schreitl (*Mathematics* 10(1):157, 2022): kısmi gözlenebilir **digital-drift / bozulma (disorder) modeli** ile Bitcoin long pozisyonu optimal kapatma. Fikir: driftin **değişme zamanı** rasgele bir yoğunlukla (intensity) gelir; gözlemledikçe bu değişimin **sonsal olasılığı** güncellenir; olasılık eşiği aşınca çıkılır.
- Getiri 9%–1153% arası, **giriş tarihine aşırı duyarlı**
- Yazarların kendi uyarısı: "her işlemde başarıyı garanti eden nihai araç değil"

Lee & Leung (*Int. J. Financial Engineering*, 2020): OU sürecine oturtulmuş **optimize çıkış kuralı** kârlılığı artırıyor ve devir hızını düşürüyor (pairs trading; ama mantık genel: çıkışı süreç modeline bağla, sabit eşiğe değil).

**Bize anlamı:** Erkan'ın istediği "belirli bir noktadan sonra artık dönebilir" kararı, literatürde **değişim-noktası / CUSUM benzeri sonsal olasılık** olarak modelleniyor. Bu, tek eşikli "zirveden %X düştü" kuralından yapısal olarak farklı: kanıt biriktikçe karar güçlenir, tek bir titreme kararı çevirmez — bizim `PERSIST_SEC` filtremizin formel versiyonu.

### 1.8 Momentum bağlamı (neden izleme geniş olmalı)
Borgards (*NAJEF* 2021): kriptoda momentum dönemleri **hisseye göre daha uzun ve daha büyük**, fiyat itkileri momentum yönünde; Grobys vd. (*FMPM* 2025): kripto momentumu **şiddetli çöküşlere** açık, volatilite yönetimi çöküşleri azaltıyor.

**Bize anlamı:** Trend devam ederken erken kesmek (sıkı iz) en pahalı hata. Volatiliteye ölçekli, geniş iz + çöküş koruması doğru kombinasyon.

---

## 2. Kendi ölçümümüzle birleştirme

| Ölçümümüz (554 işlem) | Literatür karşılığı | Yorum |
|---|---|---|
| Tüm çıkış politikaları brüt ~%0, komisyonla hepsi negatif | SpreadAtlas %89,8 · Pindza "hiçbir strateji ücretlerle ayakta kalmıyor" | Çıkış optimizasyonu kenar yaratmıyor; **maliyet** belirleyici |
| En iyi kazanma/medyan: TP+1 (71%/+1,00) ve GV30 (68%/+0,61) | Bulkowski: kademeli çıkış kâr azaltır · MemeAssist: TP+izleme iyi | "Küçük kâr kilitle + kalanı izle" en savunulabilir |
| cvd15 J +0,127 · taker5 +0,090 · cvd_div +0,003 | Garaj: 30 sn sonra ölü · Pindza: zayıf | CVD ıraksama **kullanılmamalı**; taker5 sadece teyit |
| ATR iz (0,5×) kötü performans | Viaggi: <0,8 ATR gürültüde stop | Bizim 0,5× çok dardı — **genişletmek** gerekir |
| Giriş filtresi taker5 üst yarı +%0,23 | Tanaka: %53 filtre çoklu-testte kayboluyor | Umut verici ama **kanıtlanmadı** |

---

## 3. Uygulanabilir 4 adım (ölçüme dayalı, env ile geri alınabilir)

### Adım 1 — Eşiği ATR birimine çevir (en yüksek beklenen fayda/emek)
`EXIT_SIGNAL_MIN_RETREAT_ATR=1.0` (Viaggi: 0,8–1,0; gürültü tabanı 0,38) — `min_retreat_pct` sembolün 5 dk ATR'sinin 1,0 katı olarak hesaplanır, alt sınır mevcut ölçülmüş eşik, üst sınır `max(2.5, tepe*2)` mantığı korunur.
Ölçüm: mevcut 554 işlemde sabit %1,2 vs 1,0 ATR vs 1,5 ATR → ortalama/medyan/kazanma + MFE koruma oranı. **Aynı veri, aynı kod, sadece eşik ifadesi değişir.**

### Adım 2 — Rejim değişim (CUSUM/disorder) çıkış çekirdeği
Zirveden düşüş yerine: her turda (a) geri çekilme derinliği ATR cinsinden, (b) alıcı oranı düşüşü, (c) VWAP60 altına kayma, (d) hacim tükenişi — dördünü **log-olasılık oranı** gibi biriktir; skor eşiği aşınca ÇIK, kanıt azalınca skor sönümlenir (`decay`). Bu, `PERSIST_SEC` filtresinin yerini alır ve "tek titreme kararı çevirmez" garantisini matematiksel hale getirir.
Ölçüm: aynı 554 işlemde sabit eşik vs birikimli skor; hedef MFE'nin %40'ından fazlasını korumak (şu an ~%30).

### Adım 3 — İcra: maker limit giriş+çıkış (maliyet kaldıracı)
Tanaka'nın hayatta kalan tek dayanıklı bulgusu. **Doğrulanmış tarife (Bronz, 0–10M TRY/30g): maker %0,1000 · taker %0,2000** (BNB %25 indirimle %0,075 / %0,150). Yani gidiş-dönüş: **taker+taker %0,40 · taker/maker %0,30 · maker+maker %0,20 · maker+maker+BNB %0,15**.
Ölçüm: `exit_signal_log` + emir defteri spread verisiyle "limit dolar mı" oranı. Girişler de maker'a çekilebilirse maliyet **%0,40 → %0,15** düşer; bu tek başına panelin işlem başına kaybının **%0,25'ini** siler.

### Adım 4 — Giriş seçiciliği (tek gerçek kenar kaynağı)
SpreadAtlas ve Pindza'nın ortak sonucu: kenar girişte. Bizim ölçümde `taker5` üst yarı +%0,23, `cvd5` üst yarı +%0,20. Bunu **çoklu-test kontrolüyle** yeniden ölçmek gerekir (train/test ayrımı + Bonferroni). Geçerse canlıda "giriş uygun mu" bayrağı olur; geçmezse **kenar yok** deriz ve beklentiyi düşürürüz.

---

## 4. Yapmayacaklarımız (kanıtla çürütülen fikirler)
- **CVD ıraksaması ile tepe yakalama** — J +0,003 (bizim ölçüm), 30 sn sonra ölü (Garaj). Bırakıldı.
- **Sıkı ATR izi (0,5×) veya dar trailing** — gürültü tabanı 0,38 ATR; 0,5× neredeyse tabanın içinde (Viaggi). Bizim ölçümde de en kötülerden.
- **ATR çarpanını ince optimize etmek** — Fonseca'nın düz bölgesi + aşırı-uyum riski.
- **Statik kısmi TP'yi tek başına kullanmak** — Bulkowski: kârı azaltıyor.
- **Yeni "sihirli gösterge" eklemek** — Pindza: mikro-yapı bilgisi gerçek ama ücret seviyesinde sömürülemiyor; ölçmeden eklemek sadece gürültü.

---

## 5. Kaynaklar
1. SpreadAtlas, *Do stop-losses help? 8,810 paired crypto backtests* (2026) — https://spreadatlas.com/research/do-stop-losses-help/
2. S. Viaggi, *Volatility Scaled Trailing Stops: Evidence for a Structural Relationship Between Stop Distance and Market Noise*, SSRN 6432558 (2026) — https://papers.ssrn.com/sol3/papers.cfm?abstract_id=6432558
3. X. Fonseca, *Point-in-Time Backtesting of Momentum-Trend Equity Strategies… ATR Trailing Stop Analysis*, Mathematics 14(12):2182 (2026) — https://doi.org/10.3390/math14122182
4. Y. Tanaka, *Direction Is a Coin Flip, Variance Is Not: Intraday Profit-Taking … Is Volatility Timing, Not Reversion Capture*, Zenodo 20840128 (2026) — https://doi.org/10.5281/zenodo.20840128
5. E. Pindza, *Microstructure alpha: hierarchical learning and cross-asset transfer in cryptocurrency markets*, Frontiers in Blockchain (2026) — https://doi.org/10.3389/fbloc.2026.1811716
6. K. Garaj, *Forecasting short term returns in Cryptocurrency Futures Using Order Book and Trade Dynamics*, Charles Univ. (2026) — https://dspace.cuni.cz/bitstream/handle/20.500.11956/213492/130479083.pdf
7. J. Smutný, *Impact of order book asymmetries on cryptocurrency prices*, Charles Univ. (2025) — https://dspace.cuni.cz/bitstream/handle/20.500.11956/200516/120505902.pdf
8. B. H. Doan & D. H. Vo, *The interconnection between net buying pressures in derivatives and spot markets*, British Accounting Review (2025) — https://doi.org/10.1016/j.bar.2025.101702
9. Z. Ekşi & D. Schreitl, *Closing a Bitcoin Trade Optimally under Partial Information: … Stochastic Disorder Model*, Mathematics 10(1):157 (2022) — https://www.mdpi.com/2227-7390/10/1/157
10. D. Lee & T. Leung, *On the efficacy of optimized exit rule for mean reversion trading*, Int. J. Financial Engineering (2020) — https://doi.org/10.1142/s2424786320500243
11. T. Bulkowski, *Scaling Out* (Bandy, Active Trader 2009 testleri) — https://www.thepatternsite.com/ScalingOut.html
12. MemeAssist, *Take Profit vs Trailing Stop: Fixed 53-Position Paper Cohort* (2026) — https://memeassist.com/learn/memecoin-take-profit-vs-trailing-stop
13. O. Borgards, *Dynamic time series momentum of cryptocurrencies*, NAJEF (2021) — https://doi.org/10.1016/j.najef.2021.101487
14. K. Grobys vd., *Cryptocurrency momentum has (not) its moments*, FMPM (2025) — https://doi.org/10.1007/s11408-025-00474-9
15. juitindev, *pump-fade* — look-ahead bias: +%8,01 → −%5,60 (2026) — https://github.com/juitindev/pump-fade

> Not: 5, 6, 7 no.lu çalışmalar tez/doktora seviyesinde; 12 no.lu kohort küçük ve paper — kanıt hiyerarşisinde alt sırada. Buna karşılık 1, 2, 3, 4, 5 hakemli/preprint ve doğrudan bizim sorunumuza cevap veriyor.

---

## 6. Doğrulanmış gerçek tarife ve sonuçları (Erkan'ın ekran görüntüsü, Bronz/Standart)

| Kalem | Tek yön | Gidiş-dönüş |
|---|---|---|
| Maker (limit) | %0,1000 | **%0,20** |
| Taker (piyasa) | %0,2000 | **%0,40** |
| Taker giriş / maker çıkış | %0,20 + %0,10 | %0,30 |
| Maker+maker, BNB %25 indirimli | %0,075 | **%0,15** |

> Önceki hesaplarımda %0,20 gidiş-dönüş varsaymıştım. **Gerçek taker+taker %0,40 — iki katı.** Rapor tabloları bu yüzden fazla iyimserdi.

### 6.1 Stop-loss boyutu eklendikten sonra politika tablosu (554 işlem, 10 sembol)

İlk tabloda hiçbir politikada stop yoktu; ortalama kuyruk kayıplarıyla sıfırlanıyordu (TP+1: kazananlar +%1,00, kaybedenler ort. −%2,76). Sert stop + muhafazakâr sıralama (aynı mumda stop, TP'den önce) eklendiğinde:

| Politika | Brüt ort. | Medyan | Kazanma | Net (maker+BNB %0,15) | Net (taker %0,40) |
|---|---|---|---|---|---|
| **SL1.0-CANLI** | **+0,09%** | −0,55% | %34 | −0,06% | −0,31% |
| TP+8 | +0,07% | −0,31% | %44 | −0,08% | −0,33% |
| SL1.5-CANLI | +0,06% | −0,46% | %36 | −0,09% | −0,34% |
| SL0.5-CANLI | +0,06% | −0,50% | %23 | −0,09% | −0,34% |
| CANLI1.2 (bugünkü canlı kural) | +0,04% | −0,46% | %36 | −0,11% | −0,36% |
| ZAMAN30 | +0,03% | −0,21% | %42 | −0,12% | −0,37% |
| SL1.0-GV30 | +0,02% | −1,00% | %46 | −0,13% | −0,38% |
| TP+1 (stopsuz) | −0,09% | +1,00% | %71 | −0,24% | −0,49% |
| GV30 (stopsuz) | −0,04% | +0,60% | %68 | −0,19% | −0,44% |

Stop eklemek ortalamayı iyileştiriyor (+0,09 vs +0,04) ama **kazanma oranını düşürüyor** (%34). Net sonuç: stop'lu politikalarda medyan negatif, stopsuz politikalarda medyan pozitif ama ortalama negatif. **Hiçbiri %0,20'lik maker maliyetini karşılamıyor.**

### 6.2 Giriş filtresi + stop'lu çıkış + gerçek komisyon (asıl karar tablosu)

| Gösterge (üst yarı) | Brüt | Net maker+BNB | Net taker |
|---|---|---|---|
| **cvd5 üst yarı** | **+0,28%** | **+0,13%** | −0,12% |
| taker5 üst yarı | +0,23% | +0,08% | −0,17% |
| cvd15 üst yarı | +0,22% | +0,07% | −0,18% |
| cvd_div üst yarı | +0,14% | −0,01% | −0,26% |
| vwap_dist üst yarı | +0,07% | −0,08% | −0,33% |

**Tek pozitif hücre: maker+maker+BNB ile cvd5/taker5 filtresi → +0,13% / +0,08% per işlem.** Bu, 1–2 hafta gerçek veriyle doğrulanmadan canlıya alınacak bir kenar değil; ama %0,13'lük bir kenarın bile **komisyon rejimine** bağlı olduğunu gösteriyor.

### 6.3 Panelin gerçek −%0,46/işlem kaybının ayrıştırması

180 gün, 3.396 işlem, ort. −%0,46. Ölçülen komisyon taker+taker **−%0,40**. Kalan **−%0,06** brüt kenar (ölçümümüzdeki ~%0 ile uyumlu).
**Sonuç: panel para kaybetmiyor, komisyon ödüyor.** Çıkış kuralını değiştirmek bu denklemi çevirmez; **komisyon rejimini değiştirmek** (maker-only + BNB) işlem başına ~%0,25 kazandırır ve stratejiyi başabaşın üstüne taşıyabilir *eğer* brüt kenar +%0,15'i aşarsa.

### 6.4 Karar (ölçüme dayalı)
1. **Bugünkü haliyle 1 dk scalping TRY paritelerinde yapısal olarak negatif.** Taker ile matematiksel olarak imkânsız (ihtiyaç +%0,40 brüt, ölçülen +%0,09).
2. Pozitif olma şartı üçlü: **maker giriş + maker çıkış + BNB indirimi** (%0,15) **ve** brüt kenar ≥ %0,15. Filtreli ölçüm +%0,28 veriyor → teorik olarak mümkün, gerçek dolumla kanıtlanmadı.
3. Bu yüzden sıradaki iş **sinyal iyileştirmek değil, icra modelini değiştirmek**: limit emir dolum oranını ölçmek. Dolum oranı düşükse kenar kayma ile geri gider.
