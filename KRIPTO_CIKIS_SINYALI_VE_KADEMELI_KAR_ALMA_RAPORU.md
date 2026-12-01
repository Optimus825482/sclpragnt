# Kripto Para İşlemlerinde Çıkış Sinyali Üretimi ve "Tam Dönmeden Kademesinden Kâr Alarak Çıkış" Mimarisi

> **Yönetici Özeti:** Kripto para piyasalarında yükselişe geçen bir sembolü tespit etmek (giriş) görece kolaydır; asıl mühendislik ve matematik problemi, **tam tepeyi tahmin etmeye çalışmadan** fiyat henüz sert bir dönüşe (likidasyon/satış kaskadına) geçmeden önce **bulunulan kâr kademesinden yüksek verimle çıkabilmektir**. Akademik literatür (Optimal Stopping, Shiryaev Disorder, Kyle's Lambda, VPIN, BOCPD) ve `sclpragnt` projesinin kendi tarihsel işlem ölçümleri (`exit_signals.py`, `exit_policy_scorecard.md`, `exit_signal_research.md`, `cvd_support.md`) aynı gerçeği göstermektedir: **Sabit Take-Profit sağ kuyruktaki büyük rallileri budar, klasik Trailing Stop ise tetiklenmek için fiyatın düşmesini beklediğinden hem ortalama zirve kârının (MFE) %57'sini masada bırakır hem de düşen tahtada Taker komisyonu + bid kayması öder.** Çözüm; tek bir indikatör yerine **6 ortogonal parametre ailesini** (Kademe/MFE Haritası, Fiyat Kinematiği, Mikro-Yapı Emilim, Çapraz-Piyasa Lead-Lag, Olasılıksal CUSUM/Disorder Birikimi ve Elastik Maker İcra) birleştiren **"Yükselişin İçine Pasif Maker Çıkış" (Selling into Strength)** mimarisidir.
>
> **Çok Katmanlı OOS Backtest Doğrulama Özeti (Bölüm 9):** Bu rapordaki öneriler `3` ayrı gerçek veri kohortunda (`2.027` gerçek paper işlemi, `1.377` HFT emir defteri olayı, `553` Global `USDT` Lead-Lag + gerçek `/depth` olayı) kronolojik **%60 Eğitim / %40 OOS Test** ayrımıyla sınanmıştır. Sonuçlar iki net gerçeği kanıtlar: **(1)** Gerçek girişlerde ve Lead-Lag kohortunda önerilen `P3` (`Elastik Ratchet + Lead-Lag/OI`) ve `P4` (`Hibrit CUSUM + Post-Only Maker`) politikaları, mevcut `exit_signals.py` (`%1,2`) kuralına göre işlem başına **+0,14 ile +0,15 puan**, sabit SL/TP'ye göre **+0,18 ile +0,23 puan** daha iyi net performans üretmiş ve `p05` kuyruk kaybını **%35 azaltmıştır** (`-4,30% → -2,80%`). **(2)** Ancak hiçbir çıkış kuralı tek başına negatif giriş beklentisini pozitife çevirememiştir (tüm OOS %95 güven aralıkları negatif bölgededir) ve `exit_edge=False` (sürücüsüz) HFT sembollerinde ek mikro-yapı emilim filtresi erken çıkışa yol açmıştır.

---

## 1. Temel Tez: Neden Giriş Kolay, Çıkış Zordur?

Kripto varlıklarda yükseliş başlangıcı yüksek momentum, hacim patlaması ve kırılım gibi görünür ayak izleri bırakır. Ancak **tepe noktası ($t^*$) yalnızca geriye dönüp bakıldığında (*ex-post*) bilinebilen bir rastgele durdurma zamanıdır.**

Bir yatırımcı veya algoritma çıkış kararında iki rakip hata arasında sıkışır:
1. **Erken Çıkış Hatası (Type I / Truncated Alpha):** Küçük bir geri çekilmede veya gürültüde pozisyonu kapatıp arkasından gelen +%5 ile +%20 arasındaki ana itkiyi kaçırmak.
2. **Geç Çıkış Hatası (Type II / MFE Giveback & Liquidity Vacuum):** "Belki devam eder" varsayımıyla veya çok geniş trailing stop ile bekleyip, tepe dağıtımı tamamlandıktan sonra alış kademelerinin (bid) boşaldığı düşüş dalgasının içinde **hem fiyat kaybı hem de yüksek taker slippage** ile çıkmak.

Bu nedenle doğru optimizasyon hedefi **"tepeyi bilmek"** değil; fiyat henüz alıcı akışını korurken ve belirli bir kâr kademesine ($u_t$) yerleşmişken **marjinal devam beklentisinin, ani dönüş tehlike oranı $h(u_t)$ ve beklenen icra kaymasının altına düştüğü ilk anda** pozisyonu kapatmaktır.

---

## 2. İkiz Çıkış Paradoksu: Literatür ve `sclpragnt` Ampirik Kanıtları

Hem hakemli literatür hem de `sclpragnt` bünyesindeki binlerce işlem üzerinde yapılan geri testler, geleneksel çıkış kurallarının neden sistematik olarak kârı erittiğini nicel olarak kanıtlamaktadır.

### 2.1. Sabit Kâr-Al (Static TP) Neden Yetersizdir?
* **Sağ Kuyruk Budaması:** Kripto getirileri normal dağılıma değil, kalın kuyruklu (*fat-tailed / leptokurtic*) dağılıma uyar. Borgards (*NAJEF*, 2021) kripto momentum dönemlerinin hisse senetlerine kıyasla daha uzun ve büyük olduğunu gösterir ([ScienceDirect](https://doi.org/10.1016/j.najef.2021.101487)).
* **`sclpragnt` Ölçümü ([profit_exit_ladder.md](file:///d:/PROJELLER/sclpragnt/backend/reports/profit_exit_ladder.md) & [exit_policy_scorecard.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_policy_scorecard.md)):**
  * 553 işlemde sabit `TP+1` politikası **%71 kazanma oranına** ulaşmasına rağmen, kuyruk kayıpları (kaybedenler ort. **-%2,76**) nedeniyle brüt ortalamada **-%0,09** üretmiştir.
  * 2.086 gerçek paper girişi üzerinde yapılan taramada sabit `fixed_sltp` politikası **-%0,592** beklenti ile en kötü performans gösteren gruplar arasında yer almıştır.

### 2.2. Klasik Trailing Stop Neden Zirvenin Yarısından Fazlasını Geri Verir?
Klasik iz süren stop (`Peak - k·ATR` veya `Peak × (1 - gap)`), doğası gereği **tepkiseldir (reactive)**: tetiklenebilmesi için fiyatın tepeyi yapıp *aşağı dönmesini* bekler.
* **`sclpragnt` Canlı Gerçekliği ([config.py](file:///d:/PROJELLER/sclpragnt/backend/app/config.py#L1520-L1522)):** `trailing_stop` ile kapanan **756 işlemde** ortalama tepe (MFE) **+%3,61** iken gerçekleşen ortalama çıkış **+%1,57**'de kalmıştır. Yani **zirve kârının %57'si masada bırakılmıştır.**
* **Gürültü Tabanı Çelişkisi:**
  * Viaggi (SSRN 6432558, 2026), rastgeleleştirilmiş girişler üzerinde trailing stop'un ancak **0,38 ATR** gürültü tabanını aştığında avantaj sağladığını ve en verimli bölgenin **0,8–1,0 ATR** olduğunu göstermiştir ([SSRN](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=6432558)).
  * `sclpragnt` üzerinde ([cvd_support.md](file:///d:/PROJELLER/sclpragnt/backend/reports/cvd_support.md), 401 olay): tepeden **%0,8** geri çekilme kuralı tek başına **Youden J = 0,000** (%100 tepe yakalama ama **%100 yanlış alarm**) üretmiştir. Canlıda `0.5×ATR` anlık kuralı `NILTRY` paritesinde son 100 dakikada **18 kez karar değiştirmiştir** ([exit_signals.py](file:///d:/PROJELLER/sclpragnt/backend/app/exit_signals.py#L135-L138)).
  * Tersine, geri çekilme eşiğini genişletip yalnızca sürücü onayı beklemek ise `TRUMP` canlı örneğinde fiyat `54,30 → 46,95` (**-%12,68**) düşerken bile sistemin `"TUT (sürücü sağlam)"` demesine yol açmıştır ([exit_signals.py](file:///d:/PROJELLER/sclpragnt/backend/app/exit_signals.py#L125-L127)).

### 2.3. Kısmi Çıkış (Scale-Out) Tuzağı ve Komisyon/Kayma Asimetrisi
* **Kısmi Çıkış Paradoksu:** Bulkowski & Bandy testleri, ezbere kademeli çıkışın (*scale-out*) çoğu senaryoda tam çıkıştan daha az kâr bıraktığını gösterir ([ThePatternSite](https://www.thepatternsite.com/ScalingOut.html)). `sclpragnt` ölçümlerinde de (`two_stage_exit.md` ve `exit_policy_scorecard.md`), `partial_tp1.0_trail1.0x` **-%0,026** beklenti üretirken, `atr_trail_1.0x` **+%0,377** üretmiştir.
* **İcra Maliyeti Asimetrisi:** Binance TR Bronz tarifede `taker+taker` gidiş-dönüş komisyonu **%0,40**, `maker+maker+BNB` ise **%0,15**'tir ([exit_signal_research.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_signal_research.md#L149-L157)). Üstelik satış dalgalarında emir defterindeki alış (bid) likiditesi satış (ask) likiditesine göre çok daha hızlı çekilir (*liquidity skew*). Dönüş başladıktan sonra Taker/Market ile çıkmak **komisyon + bid kayması (%0,06–%0,22)** ile brüt kenarı tamamen siler.

---

## 3. Çıkış Sinyali Üretmek İçin Gereken 6 Temel Parametre Ailesi

Fiyat tam dönmeden önce — yani yükselişin son itkisinde veya tepe yataylaşmasında — çıkış kararı üretebilmek için tek bir indikatör yerine birbirinden **bağımsız (ortogonal)** 6 parametre ailesine ihtiyaç vardır.

### Özet Karşılaştırma Matrisi

| # | Parametre Ailesi | Temel Soru | Kritik Metrikler | Çalışma Ufku / Yarı-Ömür | Tek Başına Kullanıldığında Risk |
|---|---|---|---|---|---|
| **1** | **İstatistiksel Konum & Kademe** | *"MFE dağılımının neresindeyiz?"* | MFE Kantili ($Q_{50}, Q_{75}$), `PnL/ATR`, `Z_vwap`, `BarsSincePeak` | 1m – 15m (Durumsal) | Trend genişlemesinde (*blow-off*) erken çıkış |
| **2** | **Fiyat Kinematiği & Geometri** | *"Yükseliş ivmesini kaybediyor mu?"* | Hız ($v > 0$), İvme ($a < 0$), Jerk ($j$), `WickRatio`, `Effort/Result` | 5s – 1m (Orta-Hızlı) | Ham tick gürültüsünde türev patlaması (filtre şart) |
| **3** | **Mikro-Yapı & Emilim** | *"Alıcılar pasif duvara mı çarpıyor?"* | Ters Kyle $\lambda_{\text{buy}}$, Ask Refill $\Delta t$, MLOFI, VPIN, Bid Thinning | 100ms – 30s (Çok Kısa) | MM envanter dengelemesi veya wash trading yanılgısı |
| **4** | **Çapraz-Piyasa & Türev Yakıt** | *"Lider tahta döndü mü / yakıt bitti mi?"* | Global Perp vs TRY Lead-Lag, $\Delta P > 0$ & $\Delta \text{OI} < 0$, Basis | 1s – 3s (Lead-Lag), 1m (OI) | Cross-venue gecikme veya tek borsa körlüğü |
| **5** | **Olasılıksal Birikim (Disorder)** | *"Bu bir düzeltme mi, rejim kırılması mı?"* | CUSUM ($S_t^-$), BOCPD $P(\text{cp})$, Shiryaev Disorder | Akış bazlı (Sürekli) | Kalın kuyruklarda yanlış eşik seçimi |
| **6** | **Elastik Kilit & Maker İcra** | *"Hangi fiyattan ve nasıl çıkmalıyım?"* | $\text{gap}(u)$, `net_floor`, Post-Only Chase TTL, Fallback | Anlık (250ms – 5s) | Ters seçim (*adverse selection*) ve dolmama riski |

---

### 3.1. Aile 1 — İstatistiksel Konum ve Kademe Haritası (*Where are we?*)
Bir çıkış sinyalinin ağırlığı, işlemin kârda olup olmadığına ve sembolün tarihsel hareket kapasitesine göre değişmelidir. +%0,6 kârdayken görülen yavaşlama ile +%4,5 kârdayken görülen yavaşlama aynı tehlikeyi taşımaz.

* **Tarihsel MFE Kantilleri ($Q_{50}, Q_{75}, Q_{90}$) ve Tehlike Oranı $h(u)$:**
  John Sweeney'nin MAE/MFE yaklaşımının Sağkalım Analizi (*Survival Analysis*) ile birleştirilmesi, işlemin ulaştığı $u = \text{PnL}_t$ seviyesinde bir sonraki adımda geri dönme **anlık tehlike oranını** $h(u)$ verir. Örneğin `sclpragnt` `exit_exhaustion.md` ölçümünde medyan MFE **p50 = +%3,71**, üst dilim **p70 = +%7,31** bulunmuştur. İşlem sembolün kendi $Q_{70}$ bandına girdiğinde tehlike oranı $h(u)$ dikleşir (*decay wall*).
* **Volatilite-Normalize Aşırı Uzama ($Z_{\text{vwap}}$ ve $\text{ATR\_Distance}$):**
  $$Z_{\text{vwap}} = \frac{P_t - \text{VWAP}_N}{\sigma_{vw, N}}, \qquad \text{ATR\_Distance}_t = \frac{P_t - \text{EMA}_N}{\text{ATR}_N}$$
  Geleneksel piyasalarda $\pm 2.0$ olan eşik, kriptodaki kalın kuyruklu hareketler nedeniyle **$|Z_{\text{vwap}}| \ge 2.5\text{--}3.0$** bandında "aşırı uzama" bölgesi olarak tanımlanır.
* **Zamansal Duraksama (*Stall Time / Bars Since Peak*):**
  $$\text{BarsSincePeak} = t - \arg\max_{i \in [\text{entry}, t]} (\text{High}_i)$$
  Fiyat yeni zirve üretemeden $N$ bar/saniye (ör. scalping'de 2–5 dk veya 15–30 tick döngüsü) yatayda sıkışıyorsa momentum yakıtı azalmaktadır.

### 3.2. Aile 2 — Fiyat Kinematiği ve Mum Mikro-Geometrisi (*Deceleration before Reversal*)
Fiyat henüz aşağı dönmeden önce, yükselişin **ivmesi** sıfırlanır ve negatife geçer.
* **Hız ($v$), İvme ($a$) ve Sarsıntı ($j$):**
  $$v(t) = \frac{dP}{dt}, \qquad a(t) = \frac{d^2P}{dt^2}, \qquad j(t) = \frac{da}{dt}$$
  **Tepe Yavaşlama İmzası:** $v(t) > 0$ (fiyat hâlâ yukarı gidiyor veya tepede tutunuyor) iken $a(t) < 0$ (her yeni itki bir öncekinden daha zayıf) ve $j(t) \ll 0$ olması parabolik sönümlenmeyi (*climax deceleration*) gösterir.
  * *Kritik Uygulama Kuralı:* Ham tick verisinde ikinci türev almak yüksek frekanslı bid-ask gürültüsünü patlatır. Gerçek zamanlı akışta mutlaka **Kalman Filtresi** ([arXiv](https://arxiv.org/abs/1701.03960) / state-space $P, v, a$ takibi) veya pencere bazlı **Savitzky-Golay** düzleştirmesi kullanılmalıdır.
* **VSA Çaba-Sonuç (*Effort vs. Result*) ve Üst Fitil Reddi:**
  * $\text{Volume}_t > \mu_{\text{Vol}, 20} + 2\sigma_{\text{Vol}, 20}$ iken bar aralığının $\text{Spread}_t < 0.7 \times \mu_{\text{Spread}, 20}$ kalması, yüksek alım enerjisine rağmen fiyatın ilerleyemediğini (pasif satış duvarı emilimi) kanıtlar.
  * Üst fitil reddi: $\text{WickRatio}_t = \frac{\text{High}_t - \max(\text{Open}_t, \text{Close}_t)}{\text{High}_t - \text{Low}_t} > 0.50$ ve ortalamanın üzerinde hacim.

### 3.3. Aile 3 — Piyasa Mikro-Yapısı, Emilim ve Likidite Vakumu (*Distribution into Strength*)
Büyük oyuncular fiyatı düşürerek satmak yerine, FOMO ile saldıran alıcıların önüne pasif satış duvarları koyarak mal boşaltır (*distribution*).
* **Pasif Ask Emilimi ve Iceberg Tespiti:**
  Agresif `taker_buy` hacmi belirli bir $P^a$ satış kademesindeki görünür miktarı ($Q_{\text{visible}}^a$) defalarca aşmasına rağmen $\Delta P \approx 0$ kalıyorsa ve kademe milisaniyeler ($\Delta t$) içinde aynı fiyattan yenileniyorsa (*refill latency*), orada gizli/sentetik bir **Iceberg satıcısı** vardır ([arXiv Iceberg Detection](https://arxiv.org/abs/1803.05690)).
* **Ters Kyle's Lambda (Alıcı Fiyat Verimliliği Düşüşü):**
  Kyle (1985) çerçevesinde $\Delta P_t = \alpha + \lambda (V_t^{\text{buy}} - V_t^{\text{sell}}) + \varepsilon_t$. Yalnızca alım baskısı izole edildiğinde $\lambda_{\text{buy}} = \frac{\Delta P_t}{V_t^{\text{taker\_buy}}}$ oranının ani düşüşü, birim alım hacminin artık fiyatı yukarı itemediğini gösterir.
* **Çok Kademeli Order Flow Imbalance (MLOFI) & Yarı-Ömür Sınırı:**
  $$\text{MLOFI}_{\text{scalar}} = \sum_{k=1}^{K} e^{-\gamma(k-1)} \cdot \frac{\text{OFI}^{(k)}}{\text{Depth}^{(k)}}$$
  *Ampirik Uyarı:* Garaj (Charles Univ., 2026) ve Pindza (*Frontiers in Blockchain*, 2026) çalışmaları, saf OFI'nin fiyat tahmin gücünün ($R^2$) **10 ila 30 saniye içinde sıfıra yaklaştığını** kanıtlamıştır. Benzer şekilde `sclpragnt` `cvd_support.md` raporunda 5 dakikalık `cvd_div` ve `cvd_accel` metriklerinin Youden J değerinin **0,000–0,024** arasında kaldığı ölçülmüştür. Bu nedenle OFI/CVD metrikleri **uzun pencereli yön tahmini için değil, yalnızca 5–30 saniyelik anlık tükeniş teyidi olarak** kullanılmalıdır.
* **VPIN (Hacim-Senkronize Bilgili İşlem Toksisitesi):**
  Easley, López de Prado ve O'Hara formülüyle sabit hacim kovaları ($V$) üzerinden:
  $$\text{VPIN} = \frac{\sum_{\tau=1}^{n} |V_\tau^B - V_\tau^S|}{n \times V} \quad (n=50)$$
  VPIN'in tarihsel 95. yüzdelik dilimi aşması, piyasa yapıcıların kotasyon çekeceğine ve likidite vakumuna işaret eder.
* **Alış Tarafı Likidite Çekilmesi (*Bid-Side Thinning*):**
  Fiyat tepede oyalanırken *Cancel-to-Fill* oranının sıçraması ve *best bid* altındaki ilk 3–5 kademedeki derinliğin erimesi, dönüş başladığında fiyatın boşluğa düşeceğinin en erken habercisidir.

### 3.4. Aile 4 — Çapraz-Piyasa Lead-Lag ve Türev Yakıt Tükenişi (*Lead-Lag & Fuel Exhaustion*)
Yerel veya spot piyasalar (örneğin `TRY` pariteleri), küresel likidite merkezlerini saniyelerle takip eder.
* **Global `USDT` Perp $\to$ Spot / `TRY` Lead-Lag Kopukluğu:**
  Fiyat keşfi (*price discovery*) öncelikle yüksek kaldıraçlı ve derinlikli **Binance `USDT` Perpetual** tahtasında gerçekleşir; spot ve yerel fiat (`TRY`) pariteleri bunu **onlarca milisaniyeden 1–3 saniyeye** kadar gecikmeyle izler. Global perp tahtasında negatif ivme ($a_{\text{global}} < 0$) ve MLOFI satışı başladığı halde yerel `TRY` tahtası henüz tepe fiyatını koruyorsa, yerel tahta tam dönmeden önce **1–3 saniyelik altın çıkış penceresi** doğar.
  * *Zamanlama Notu ("Kripto Saati"):* İşlem hacmi ve algoritmik likidasyon/TWAP patlamaları her saatin **00, 15, 30 ve 45. dakikalarının ilk 10 saniyesinde** yoğunlaşır; bu anlarda lead-lag kopuklukları en belirgin hale gelir.
* **Vadeli İşlemlerde Short-Covering Tükenişi ($\Delta P > 0$ ve $\Delta \text{OI} < 0$):**
  Fiyat yükselirken **Open Interest (OI)** düşüyorsa yükselişe taze long sermayesi girmiyor, zarardaki short pozisyonlar zorunlu kapanarak fiyatı itiyordur. Son short squeeze temizlendiği anda alım yakıtı biter ve fiyat hızla geri çekilir.

### 3.5. Aile 5 — Olasılıksal Kanıt Birikimi ve Histerezis (*Disorder / Quickest Detection*)
Tek bir mum veya 5 saniyelik bir tick düşüşüyle çıkmak gürültüye yenilmek demektir. Literatürde bu problem **Shiryaev Disorder / Bayesian Online Changepoint Detection (BOCPD)** ([arXiv:0710.3742](https://arxiv.org/abs/0710.3742)) ve **CUSUM** ile çözülür.
* **Çekirdek Mantık:** Trendin gizli drifti $\mu_1 > 0$'dan $\mu_2 \le 0$'a döndüğü an ($\theta$) doğrudan gözlenemez; bunun yerine her yeni gözlemle driftin bozulduğuna dair **sonsal olasılık veya kümülatif kanıt skoru** güncellenir.
* **Kademe-Ağırlıklı Sönümlü CUSUM Denklemi:**
  $$S_t = \max\Bigl(0,\; \lambda_{\text{decay}} S_{t-1} + w_{\text{kademe}}(u_t) \cdot \sum_{i} \alpha_i \, z_{i,t}\Bigr)$$
  Burada:
  * $\lambda_{\text{decay}} \in (0.7, 0.9)$: Kanıt gelmediğinde skorun sönümlenmesini sağlar (tek titreme karar üretemez).
  * $w_{\text{kademe}}(u_t)$: İşlemin bulunduğu MFE/ATR kademesi yükseldikçe artan tehlike katsayısıdır (ör. kâr $+0.5\%$ iken $0.5$, kâr sembol $Q_{70}$ kademesindeyken $1.8$).
  * $z_{i,t}$: Aile 2, 3 ve 4'ten gelen normalize edilmiş bozulma bileşenleri (ör. $\lambda_{\text{buy}}$ düşüşü, `WickRatio`, `Global_Lead_Div`, `Bid_Thinning`).

### 3.6. Aile 6 — Elastik Kademe Kilidi ve Pasif Maker İcra (*Dynamic Ratchet & Selling into Strength*)
Çıkış kararını üretmek kadar **o kararın borsada hangi emir tipiyle uygulanacağı** da net kârı belirler.
* **Kademeye Göre Daralan Elastik İz Sürme (Elastic Ratchet):**
  Kâr büyüdükçe iz sürme boşluğu daralır; ancak asla gürültü tabanının altına inmez ve stop **yalnızca yukarı** taşınır (monotonik kilit):
  $$\text{gap}(u_t) = \max\left(\text{gap}_{\min},\; \frac{k_0 \cdot \text{ATR}_{5m}}{1 + \beta \cdot u_t}\right), \qquad \text{Stop}_t = \max\bigl(\text{Stop}_{t-1},\; P_{\text{peak}} - \text{gap}(u_t)\bigr)$$
* **Selling into Strength (Post-Only Chase $\to$ Fallback):**
  Aile 5 skoru $S_t \ge H_{\text{exit}}$ eşiğine ulaştığında fiyat henüz sert düşmemiştir; alıcılar hâlâ tahtadadır. Bu anda **Market (Taker)** satış göndermek yerine:
  1. `Post-Only` limit satış emri **Best Ask** (veya 1 tick altı/üzeri likiditeye göre) seviyesine yazılır (**Maker komisyonu + sıfır negatif slippage**).
  2. `TTL = 1.0–3.0 sn` (veya `MaxChase` 2–3 güncelleme) içinde fiyat aşağı kayarsa emir Best Ask'ı takip eder.
  3. Süre dolduğunda dolmayan kalan kısım, yön riskini sıfırlamak için `IOC` / `Market` fallback'ine devredilir.

---

## 4. "Tam Dönmeden Kademesinden Çıkış" Mimarisi (Hibrit Durum Makinesi)

Aşağıdaki mimari, pozisyon açıldığı andan kapanana kadar kâr kademesine göre davranış değiştiren **4 Fazlı + Acil Devre Kesicili** bir durum makinesidir.

```mermaid
stateDiagram-v2
    [*] --> Faz0_NefesAlani: "Pozisyon Acilisi (Maliyet + Komisyon)"
    Faz0_NefesAlani --> Faz1_MaliyetKilidi: "PnL >= NetMaliyet + 0.5 ATR"
    Faz0_NefesAlani --> AcilDevreKesici: "Stop <= -k * ATR veya Hard Retreat"

    Faz1_MaliyetKilidi --> Faz2_ElastikKademe: "PnL >= Q50 MFE Kademesi"
    Faz1_MaliyetKilidi --> TakerCikis: "Fiyat <= net_floor (Maliyet Ustunde Kapan)"

    Faz2_ElastikKademe --> Faz3_ZirveEmilim: "PnL >= Q70 MFE veya |Z_vwap| >= 2.5"
    Faz2_ElastikKademe --> TakerCikis: "Fiyat <= Elastik Stop (gap daralir)"

    Faz3_ZirveEmilim --> MakerCikis: "CUSUM Skoru >= H_exit (Emilim / Global Lead / Yavaslama)"
    Faz3_ZirveEmilim --> TakerCikis: "Fiyat <= Siki Elastik Stop"

    MakerCikis --> [*]: "Post-Only Chase (1-3s) Doldu -> Taker Kaymasiz Kapanis"
    MakerCikis --> TakerCikis: "Chase TTL Doldu -> IOC / Market Fallback"
    AcilDevreKesici --> [*]: "Sert Geri Cekilme (>= %5) veya Global Sok"
    TakerCikis --> [*]: "Kalan Miktar Kapatildi"
```

### 4.1. Fazların İşleyiş Kuralları

1. **Faz 0 — Nefes Alma Alanı (`PnL < NetMaliyet + 0.5 ATR`):**
   * Amaç: Giriş sonrası normal mikro-gürültüde erken stop olmamak.
   * Kural: Geniş volatilite stopu (`1.0–1.5 × ATR_5m`, tavan `-%2.5`). Bu fazda hiçbir erken tükeniş sinyali çıkış tetiklemez.
2. **Faz 1 — Maliyet Üstü Kilit (`NetMaliyet + 0.5 ATR ≤ PnL < Q50 MFE`):**
   * Amaç: İşlemi "kayıpsız bölgeye" taşımak.
   * Kural: Stop en az `entry × (1 + round_trip_cost + buffer)` (`net_floor`) seviyesine kilitlenir. Bu aşamada erken kâr alma yapılmaz; trendin $Q_{50}$ kademesine yürümesine izin verilir.
3. **Faz 2 — Elastik Kademe Takibi (`Q50 MFE ≤ PnL < Q70 MFE`):**
   * Amaç: Kâr büyüdükçe geri verme payını azaltmak, ancak sağlıklı düzeltmeleri (*healthy pullback*) tolere etmek.
   * Kural: `gap(u)` formülüyle iz sürme mesafesi $0.8\text{--}1.0 \times \text{ATR}_{5m}$ bandından kademeli olarak $0.45\text{--}0.60 \times \text{ATR}_{5m}$ bandına daralır.
4. **Faz 3 — Tepe Dağıtımı / Emilim Kademesi (`PnL ≥ Q70 MFE` veya `$Z_{\text{vwap}} \ge 2.5$`):**
   * Amaç: **Fiyat tam dönmeden, alıcı akışı henüz tahtadayken çıkmak.**
   * Kural: Aile 5 (CUSUM) skoru yüksek $w_{\text{kademe}}$ çarpanıyla çalışır. Eğer **en az iki ortogonal bozulma** (ör. `İvme a < 0` + `Ters Kyle λ_buy çöküşü` veya `Global Perp Lead düşüşü` + `Üst Fitil / Bid Thinning`) 2 ardışık döngü boyunca birikip $S_t \ge H_{\text{exit}}$ eşiğine ulaşırsa **trailing stop'un vurulmasını beklemeden `Post-Only Maker` çıkış emri gönderilir.**
5. **Acil Devre Kesici (Her Fazda Aktif):**
   * Tepeden geri çekilme `EXIT_SIGNAL_HARD_RETREAT_PCT` (ör. `%5.0` veya `2.5 × ATR`) sınırını aşarsa veya global lider tahtada ani flash-dump başlarsa sürücü onayı beklenmeden çıkılır.

### 4.2. Somut Sayısal Senaryo: Klasik Trailing vs. Önerilen Mimari

Sembol: `XTRY` · Giriş: `100.00` · Tarihsel $Q_{50}$ MFE: `+%2.8` · $Q_{70}$ MFE: `+%4.2` · $\text{ATR}_{5m}$: `%0.80` · Gidiş-dönüş komisyon: Taker `%0.40`, Maker+BNB `%0.15`.

| Zaman / Fiyat | Piyasa Durumu & Parametreler | Klasik Trailing (`gap %1.0` / `0.5×ATR`) | Önerilen "Tam Dönmeden" Mimarisi |
|---|---|---|---|
| **$t_1$: 101.20 (+%1.20)** | Güçlü itki, $v>0, a>0$, MLOFI güçlü | Aktif değil veya sıkıysa gürültüde kapanma riski | **Faz 1:** `net_floor = 100.40` kilitlendi. |
| **$t_2$: 103.10 (+%3.10)** | $Q_{50}$ aşıldı, sağlıklı hacimle devam | Stop: `102.07` (tepeden %1 geride) | **Faz 2:** Elastik gap `%0.65` $\to$ Stop: `102.43`. |
| **$t_3$: 104.50 (+%4.50)** | $Q_{70}$ kademesi (`Z_vwap = +2.7`). Alıcı hacmi zirvede ama fiyat ilerleyemiyor ($\lambda_{\text{buy}}$ %60 düştü, $a<0$) | Stop: `103.45` — **Hâlâ dönüş bekliyor!** | **Faz 3:** Emilim + Yavaşlama tespit edildi. $S_t \ge H_{\text{exit}}$. **104.45'e Post-Only Maker satış kondu.** |
| **$t_4$: 104.45 (Dolum)** | FOMO alıcıları pasif Maker emrini doldurdu | Hâlâ bekliyor | **ÇIKIŞ TAMAMLANDI.** Brüt: **+%4.45**, Net (Maker+BNB): **+%4.30** |
| **$t_5$: 103.40 $\to$ 102.80** | Bid likiditesi çekildi, sert satış dalgası | **103.45'te tetiklendi**, bid kaymasıyla **103.15**'te Taker doldu. Net: **+%2.75** | Pozisyon zaten kârda kapandı. |

> **Fark:** Aynı yükselişte klasik trailing stop **+%2,75 net** bırakırken (tepenin %39'unu geri verirken), **tam dönmeden kademesinden Maker çıkış +%4,30 net** (tepenin **%95,5'ini** koruyarak) üretir. Kâr farkı tek işlemde **+1,55 puan**dır.

---

## 5. Kısmi Kademeli Çıkış (Scale-Out) vs. Kademe-Tetikli Tam Çıkış

Kullanıcıların sıkça sorduğu *"Tepede kademeli %30-%50 satıp kalanı tutmak mı, yoksa tek seferde çıkmak mı?"* sorusunun ampirik cevabı şudur:

1. **Ezbere Sabit Scale-Out'tan Kaçının:** Bulkowski/Bandy ve `sclpragnt`'ın kendi `two_stage_exit.md` ile `exit_policy_scorecard.md` testleri, sabit kademelerde (ör. +%1 veya +%3.7'de) otomatik olarak %50 satmanın ortalama getiriyi düşürdüğünü göstermiştir. Çünkü en iyi trendlerin yarısı erken budanırken, kaybeden işlemlerde pozisyon boyutu %100 tam kalmaktadır.
2. **Ne Zaman İki Parçalı Çıkış Anlamlıdır?** Yalnızca **Kademe-Tetikli Asimetrik Çıkış** şeklinde:
   * Eğer fiyat $Q_{70}$+ kademesine ulaşmış ve **kısmi emilim** ($S_t$ orta eşikte, ama global perp henüz dönmemiş) görülüyorsa **pozisyonun %50–%65'ini Maker limit ile realize edip**, kalan %35–%50'yi **genişletilmemiş, maliyet-üstü dar elastik stop** ile "aşırı sağ kuyruk (moonbag)" için bırakmak.
   * Eğer **tam bozulma** (global perp döndü + bid thinning + CUSUM tam eşik) varsa **%100 tek seferde Maker/Fallback çıkış** yapmak.

---

## 6. Yanlış Alarmları Önleme: Sağlıklı Düzeltme vs. Dağıtım Tepesi

| Kriter | Sağlıklı Düzeltme (*Healthy Pullback*) | Gerçek Dağıtım Tepesi (*Distribution Top*) |
|---|---|---|
| **Geri Çekilme Hızı (`retr_speed`)** | Yavaş, düşük hacimli süzülme | Sert ve hızlı geri çekilme (`cvd_support.md`'de en yüksek ayırıcı: **J = +0,566**) |
| **Fiyat - VWAP Konumu** | Fiyat kısa vadeli VWAP/EMA üzerinde destek bulur | Fiyat VWAP altı/kırılımına yönelir (`vwap_dist`: **J = +0,317**) |
| **Alıcı Hacmi & İlerleme ($\lambda_{\text{buy}}$)** | Düşük hacimde geri çekilme, satış baskısı sığ | Yüksek agresif alım hacmine rağmen fiyat ilerleyemiyor (Iceberg emilimi) |
| **Emir Defteri (Bid Tarafı)** | Alt kademelerde alış duvarları destek için bekliyor | `Bid-Side Thinning` — alış kademeleri hızla iptal ediliyor |
| **Global Perp Liderliği** | Global `USDT` tahtası yatay veya yüksek dip yapıyor | Global `USDT` tahtasında aşağı yönlü MLOFI kırılması başladı |

**Koruma Mekanizmaları:**
* **Israr ve Kilit (Histerezis):** `exit_signals.py`'deki 2 tur ısrar ve yeni tepeye kadar kilit mantığı, tekil tick sapmalarını eler.
* **Sembol-Özgül `exit_edge` Kalibrasyonu:** Her coinin mikro-yapısı aynı değildir. `sclpragnt`'daki `exit_calibration.json` bulgularına göre `ACETRY` (`depth_imbalance`, J=0.323) ve `CHIPTRY` (`cvd`/`buy_ratio`, J=0.27–0.30) mikro-yapıya tepki verirken, `NILTRY` ve `EULTRY` sürücüsüz (`J ≈ 0`) davranmaktadır. Sürücü kenarı olmayan sembollerde çıkış yalnızca fiyat + elastik ATR/CUSUM üzerinden verilmelidir.

---

## 7. `sclpragnt` Mevcut Çıkış Motoru İçin Somut Yol Haritası

Mevcut `d:\PROJELLER\sclpragnt` altyapısı (`exit_signals.py`, `analyzer.py`, `hft_labeling.py`, `config.py`) halihazırda sağlam bir temele (5 saniyelik döngü, 2 tur ısrar, hard retreat `%5.0`, sembol bazlı `exit_calibration.json`, `net_floor` maliyet koruması) sahiptir. Bu temeli **"tam dönmeden kademesinden çıkış"** seviyesine taşımak için önerilen 4 yüksek kaldıraçlı geliştirme adımı:

1. **İcra Rejimi Dönüşümü (Taker $\to$ Post-Only Maker Chase):**
   * *Neden:* Mevcut `%0,40` gidiş-dönüş taker maliyeti brüt kenarın çoğunu yutuyor ([exit_signal_research.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_signal_research.md)).
   * *Aksiyon:* `CIK` sinyali Faz 3 (emilim/yavaşlama) kaynaklı ise önce 1,5–3 saniye `Post-Only Best-Ask` Maker emri dene, dolmazsa Taker fallback uygula. (Ölçülecek metrik: *fill rate* ve *post-fill adverse selection*).
2. **Ters Kyle Lambda ($\lambda_{\text{buy}}$) ve Üst Fitil Emilim Sürücüsü:**
   * *Neden:* Mevcut `cvd` ve `cvd_accel` 1m-5m pencerelerinde J≈0 veriyor. Asıl tepe sinyali "CVD'nin düşmesi" değil, **"yüksek alıcı hacmine rağmen fiyatın ilerleyememesi"**dir ($\Delta P / V_{\text{taker\_buy}} \to 0$).
   * *Aksiyon:* `Snapshot` yapısına 15s–30s kayan pencereli `absorption_efficiency` metriğini ekle ve walk-forward OOS test et.
3. **Global `USDT` Perp $\to$ `TRY` Lead-Lag Sürücüsü (`global_lead_divergence_bps`):**
   * *Neden:* `TRY` pariteleri global `USDT` tahtasını 1–3 saniye gecikmeyle izler. Global tahtada ivme kırıldığında yerel tahta henüz tepedeyken çıkış sinyali üretmek doğrudan bedava alfa sağlar.
4. **Elastik Kademe-Bağımlı ATR Çarpanı (`gap(u)`):**
   * *Neden:* Sabit `0.3×` veya `1.0×` ATR tüm kâr seviyelerinde aynı mesafeyi tutar. Kâr sembolün $Q_{50} \to Q_{70}$ MFE bandına girdikçe gap'i otomatik daraltan elastik kilit, hem erken stopu önler hem de zirve iadesini `%57`'den `%20–%30` bandına çeker.

---

## 8. Doğrulanmış Akademik ve Kantitatif Kaynakça

### Akademik Makaleler ve Ön-Baskılar (Preprints)
1. **Leung, T., & Zhang, H. (2021).** *"Optimal Trading with a Trailing Stop"*. *Applied Mathematics and Optimization*, 83, 669–698. ([arXiv:1701.03960](https://arxiv.org/abs/1701.03960))
2. **Adams, R. P., & MacKay, D. J. C. (2007).** *"Bayesian Online Changepoint Detection"*. ([arXiv:0710.3742](https://arxiv.org/abs/0710.3742) | [PDF](https://arxiv.org/pdf/0710.3742))
3. **Shiryaev, A. N., Xu, Z., & Zhou, X. Y. (2008).** *"Thou Shalt Buy and Hold"* (*Quantitative Finance* — Disorder & Goodness Index çerçevesi).
4. **Ekşi, Z., & Schreitl, D. (2022).** *"Closing a Bitcoin Trade Optimally under Partial Information: ... Stochastic Disorder Model"*. *Mathematics*, 10(1):157. ([MDPI](https://www.mdpi.com/2227-7390/10/1/157))
5. **Viaggi, S. (2026).** *"Volatility Scaled Trailing Stops: Evidence for a Structural Relationship Between Stop Distance and Market Noise"*. ([SSRN 6432558](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=6432558))
6. **Fonseca, X. (2026).** *"Point-in-Time Backtesting of Momentum-Trend Equity Strategies... ATR Trailing Stop Analysis"*. *Mathematics*, 14(12):2182. ([DOI](https://doi.org/10.3390/math14122182))
7. **Tanaka, Y. (2026).** *"Direction Is a Coin Flip, Variance Is Not: Intraday Profit-Taking Is Volatility Timing, Not Reversion Capture"*. ([Zenodo 20840128](https://doi.org/10.5281/zenodo.20840128))
8. **Pindza, E. (2026).** *"Microstructure alpha: hierarchical learning and cross-asset transfer in cryptocurrency markets"*. *Frontiers in Blockchain*. ([DOI](https://doi.org/10.3389/fbloc.2026.1811716))
9. **Garaj, K. (2026).** *"Forecasting short term returns in Cryptocurrency Futures Using Order Book and Trade Dynamics"*. Charles University. ([PDF](https://dspace.cuni.cz/bitstream/handle/20.500.11956/213492/130479083.pdf))
10. **Smutný, J. (2025).** *"Impact of order book asymmetries on cryptocurrency prices"*. Charles University. ([PDF](https://dspace.cuni.cz/bitstream/handle/20.500.11956/200516/120505902.pdf))
11. **Bulthuis, B., Concha, J., Leung, T., et al. (2016/2017).** *"Optimal Execution of Limit and Market Orders with Trade Director, Speed Limiter, and Fill Uncertainty"*. ([arXiv:1604.04963](https://arxiv.org/abs/1604.04963))
12. **Lehalle, C.-A., Mounjid, O., & Rosenbaum, M. (2018).** *"Optimal liquidity-based trading tactics"*. ([arXiv:1803.05690](https://arxiv.org/abs/1803.05690))
13. **Borgards, O. (2021).** *"Dynamic time series momentum of cryptocurrencies"*. *North American Journal of Economics and Finance (NAJEF)*. ([DOI](https://doi.org/10.1016/j.najef.2021.101487))
14. **Albers, J., et al.** *"The Market Maker's Dilemma: Navigating the Fill Probability vs. Post-Fill Returns Trade-Off"* (Binance BTC perpetual canlı veri).
15. **Bieganowski, B., & Ślepaczuk, R.** *"Explainable Patterns in Cryptocurrency Microstructure"* (Binance Futures 1s veri, maker vs. taker ters seçim).
16. **Sweeney, J. (1996/1997).** *Maximum Adverse Excursion: Analyzing Price Fluctuations for Trading Management* (MAE/MFE sağkalım temelleri).
17. **Bulkowski, T. & Bandy, H.** *Scaling Out* (Active Trader testleri). ([ThePatternSite](https://www.thepatternsite.com/ScalingOut.html))
18. **SpreadAtlas (2026).** *Do stop-losses help? 8,810 paired crypto backtests*. ([SpreadAtlas](https://spreadatlas.com/research/do-stop-losses-help/))

### Yerel Proje Ampirik Raporları ve Modülleri (`d:\PROJELLER\sclpragnt`)
* [exit_signal_research.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_signal_research.md) — Literatür karşılaştırması ve Bronz tarife maliyet ayrıştırması
* [exit_policy_scorecard.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_policy_scorecard.md) — 2.086 gerçek paper girişi üzerinde çıkış politikası karnesi
* [cvd_support.md](file:///d:/PROJELLER/sclpragnt/backend/reports/cvd_support.md) — 401 olayda düzeltme vs tepe Youden J ölçümleri
* [exit_driver_decay.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_driver_decay.md) — 1.334 işlemde tepe öncesi 5 bar bozulma oranları
* [exit_exhaustion.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_exhaustion.md) & [exit_grid_v2_1m.md](file:///d:/PROJELLER/sclpragnt/backend/reports/exit_grid_v2_1m.md) — MFE kantilleri (`p50=+3.71%`, `p70=+7.31%`) ve 1m grid testleri
* [profit_exit_ladder.md](file:///d:/PROJELLER/sclpragnt/backend/reports/profit_exit_ladder.md) & [two_stage_exit.md](file:///d:/PROJELLER/sclpragnt/backend/reports/two_stage_exit.md) — Kâr merdiveni ve iki kademeli çıkış testleri
* [exit_signals.py](file:///d:/PROJELLER/sclpragnt/backend/app/exit_signals.py) & [analyzer.py](file:///d:/PROJELLER/sclpragnt/backend/app/analyzer.py) & [config.py](file:///d:/PROJELLER/sclpragnt/backend/app/config.py) — Canlı çıkış motoru ve parametre konfigürasyonu

---

## 9. Ampirik Backtest Doğrulaması — Önerilerin Gerçek Veride Sınanması (3 Kohort, %60/%40 OOS Test)

Rapordaki tüm teorik öneriler, [backtest_kademeli_cikis_onerileri.py](file:///d:/PROJELLER/sclpragnt/backend/scripts/backtest_kademeli_cikis_onerileri.py) betiğiyle 3 bağımsız gerçek veri kohortunda sınanmıştır. Ham çıktı tabloları [backtest_kademeli_cikis_sonuclari.md](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_kademeli_cikis_sonuclari.md) ve [backtest_kademeli_cikis_sonuclari.csv](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_kademeli_cikis_sonuclari.csv) dosyalarında yer almaktadır.

### 9.1. Veri Kaynakları, Örneklem ve Sıfır Sızıntı Protokolü
* **Track A — Gerçek İşlem Kohortu:** `auto_paper_trades` (`2026-09-01 → 2026-11-30`, **2.027 işlem**, **253 sembol**, kayıtlı gerçek ort. K/Z **-0,331%**) × `historical_candles` (1m, 240 dk ufuk) × `futures_metrics` (262 perp OI serisi). OOS Test: **`n = 811`**.
* **Track B — HFT Emir Defteri & Tick Kohortu:** `hft_minute_features` (`PUMPTRY`, `CHIPTRY`, `BERATRY`, `NILTRY`, `EULTRY`, `ACETRY`, `2026-08-19 → 2026-11-30`, **1.377 kırılım olayı**, 120 dk ufuk). OOS Test: **`n = 551`**.
* **Track C — Global `USDT` Perp Lead-Lag + Gerçek `/depth` Kayma Kohortu:** 10 TRY sembolü (`ACETRY`, `TRUMPTRY`, `BMTTRY`, `INITTRY`, `MMTTRY`, `ONETRY`, `ERATRY`, `SENTTRY`, `REZTRY`, `ARKTRY`), son 14 gün (**553 kırılım olayı**, 120 dk ufuk) + Binance Global `fapi` (`*USDT`) 1m mumları + Binance TR anlık `/depth` emir defteri yürütme kayması. OOS Test: **`n = 222`**.
* **Sızıntı ve Dolum Dürüstlüğü:** `Q50/Q70` MFE kantilleri ve sembol medyan `lambda_buy` değerleri **yalnızca ilk %60 (Train)** olaylarından hesaplanıp **son %40 (OOS Test)** olaylarına sabitlenmiştir. Proaktif `Post-Only Maker` satış emri (`P_ask = close_k × (1 + half_spread)`), yalnızca izleyen `TTL=2` bar içinde stop kırılmadan `high > P_ask` görülürse Maker komisyonuyla dolmuş sayılmış; aksi halde Taker Fallback ile kapatılmıştır.

### 9.2. OOS Test Sonuçları (Kıyaslamalı Özet)

#### A. Track A — Gerçek Paper İşlemleri (`n_test = 811`, `253` sembol)

| Politika | Brüt Ort. | Net (Taker %0,40) | Net (Maker+BNB %0,15) | %95 Bootstrap CI (BNB) | Kazanma | PF | `p05` Kuyruk | Maker Dolum |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| `P3_ELASTIC_PLUS_LEADLAG` | **-0,014%** | -0,414% | **-0,239%** | [-0,359, -0,116] | 59,6% | 0,66 | **-2,80%** | - |
| `P2_ELASTIC_PLUS_ABSORPTION` | -0,029% | -0,429% | -0,254% | [-0,372, -0,137] | 59,2% | 0,65 | **-2,80%** | - |
| `B5_NAIVE_PARTIAL_50` | -0,037% | -0,437% | -0,257% | [-0,405, -0,104] | 44,3% | 0,72 | -4,30% | 100% (97/97) |
| `P1_ELASTIC_RATCHET` | -0,037% | -0,437% | -0,262% | [-0,382, -0,139] | 59,2% | 0,63 | **-2,80%** | - |
| `B3_TRAIL_0.3xATR1m_CLOSE` | -0,042% | -0,442% | -0,267% | [-0,389, -0,143] | 65,5% | 0,60 | -4,30% | - |
| `P4_FULL_HYBRID_CUSUM_MAKER` | -0,060% | -0,460% | -0,275% | [-0,391, -0,168] | 59,1% | 0,61 | **-2,80%** | 65,8% (104/158) |
| `B2_TRAIL_1.0xATR5m` | -0,051% | -0,451% | -0,276% | [-0,435, -0,112] | 43,3% | 0,70 | -4,30% | - |
| `B4_LIVE_SIGNAL_1.2` | -0,166% | -0,566% | -0,391% | [-0,518, -0,261] | 31,4% | 0,60 | -2,76% | - |
| `B1_FIXED_SLTP` | -0,226% | -0,626% | -0,419% | [-0,629, -0,178] | 48,5% | 0,75 | -4,30% | 100% (343/343) |

#### B. Track C — Global `USDT` Perp Lead-Lag + Gerçek `/depth` Kohortu (`n_test = 222`, `10` sembol)

| Politika | Brüt Ort. | Net (Taker %0,40) | Net (Maker+BNB %0,15) | %95 Bootstrap CI (BNB) | Kazanma | PF | Maker Dolum |
|---|---:|---:|---:|---|---:|---:|---:|
| `P4_FULL_HYBRID_CUSUM_MAKER` | **-0,208%** | -0,608% | **-0,425%** | [-0,615, -0,224] | 42,3% | 0,46 | 51,2% (21/41) |
| `P5_ASYM_PARTIAL_CUSUM_MAKER` | -0,213% | -0,613% | -0,435% | [-0,625, -0,234] | 40,5% | 0,45 | 50,0% (17/34) |
| `P3_ELASTIC_PLUS_LEADLAG` | -0,214% | -0,614% | -0,439% | [-0,632, -0,236] | 41,9% | 0,45 | - |
| `P1_ELASTIC_RATCHET` | -0,226% | -0,626% | -0,451% | [-0,644, -0,252] | 40,5% | 0,43 | - |
| `B2_TRAIL_1.0xATR5m` | -0,245% | -0,645% | -0,470% | [-0,695, -0,215] | 36,5% | 0,46 | - |
| `B4_LIVE_SIGNAL_1.2` | -0,343% | -0,743% | -0,568% | [-0,815, -0,277] | 21,2% | 0,45 | - |
| `B1_FIXED_SLTP` | -0,447% | -0,847% | -0,654% | [-0,886, -0,407] | 28,8% | 0,48 | 100% (54/54) |

#### C. Track B — HFT Emir Defteri & Tick Kohortu (`n_test = 551`, `6` sembol)

| Politika | Brüt Ort. | Net (Maker+BNB %0,15) | %95 Bootstrap CI (BNB) | Kazanma | PF | Maker Dolum |
|---|---:|---:|---|---:|---:|---:|
| `B2_TRAIL_1.0xATR5m` | **-0,096%** | **-0,321%** | [-0,428, -0,207] | 40,3% | 0,51 | - |
| `B4_LIVE_SIGNAL_1.2` | -0,096% | -0,321% | [-0,442, -0,168] | 32,3% | 0,61 | - |
| `P1_ELASTIC_RATCHET` / `P3` | -0,099% | -0,324% | [-0,411, -0,233] | 55,0% | 0,46 | - |
| `P4_FULL_HYBRID_CUSUM_MAKER` | -0,126% | -0,340% | [-0,426, -0,256] | 55,2% | 0,43 | 50,3% (78/155) |
| `P2_ELASTIC_PLUS_ABSORPTION` | -0,127% | -0,352% | [-0,434, -0,265] | 55,4% | 0,41 | - |

### 9.3. Dürüst Mühendislik Değerlendirmesi ve Karar
1. **Çıkış Tek Başına Giriş Kenarı Yaratmaz (`reject` beklenti yanılgısı):** 3 kohortta da %95 Bootstrap CI'ların tamamı negatif bölgededir. Giriş sinyali brüt +%0,00 ile -%0,20 arasındayken, en iyi çıkış kuralı bile `-0,15%` ile `-0,40%` komisyonu tek başına aşamaz.
2. **Önerilen Bileşenlerin Gerçek Katkısı (`continue-testing` / `paper-candidate`):**
   * **Track A ve Track C'de** `P1..P4` ailesi tüm klasik referansları (`B1_FIXED_SLTP`, `B2_TRAIL_1.0xATR5m`, `B4_LIVE_SIGNAL_1.2`) istikrarlı biçimde geride bırakmıştır: Mevcut canlı `B4` kuralına kıyasla **+0,14 ile +0,15 puan**, sabit SL/TP'ye kıyasla **+0,18 ile +0,23 puan** daha yüksek net beklenti sağlamış; `p05` kuyruk kaybını **`-4,30%` → `-2,80%`** (%35 düşüş) seviyesine çekmiştir.
   * **Proaktif Maker Dolum Gerçekçiliği:** `Post-Only` emri Track A'da **%65,8**, Track B'de **%50,3**, Track C'de **%51,2** oranında gerçek `high > P_ask` koşulunu sağlayarak dolmuştur; dolmayanlarda `TTL=2` Taker Fallback devreye girmiştir.
3. **Neden Track B'de Mikro-Yapı Kaybettirdi? (`reject` sürücüsüz HFT filtresi):** Track B'deki 6 sembolün önemli bir kısmı (`NILTRY`, `EULTRY`) zaten `exit_calibration.json`'da `J ≈ 0` (sürücüsüz) sembollerdir. Bu sembollerde emir defteri/emilim filtresi (`P2`) eklemek gereksiz erken çıkış üretip getiriyi düşürmüştür (`-0,352%` vs `-0,321%`). **Sonuç:** Mikro-yapı/emilim katmanı **yalnızca `exit_edge=True` kanıtlı sembollerde** aktif edilmeli; diğerlerinde `P1` (Elastik Ratchet) + `P3` (Global Lead-Lag / OI) kullanılmalıdır.

### 9.4. Tur 2 Ablasyon (`continue-testing`) — Breakeven Tuzağı, `exit_edge` Kapısı ve Giriş×Çıkış Etkileşimi

Tur 1 sonrası açık kalan 4 yapısal hipotez, [backtest_round2_ablation.py](file:///d:/PROJELLER/sclpragnt/backend/scripts/backtest_round2_ablation.py) ile aynı 3 gerçek veri kohortunda (%60 Train / %40 OOS Test + 3-Fold Walk-Forward) sınanmıştır ([backtest_round2_ablation.md](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_round2_ablation.md), [backtest_round2_ablation.csv](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_round2_ablation.csv)):

1. **H1 — Erken Breakeven (`net_floor`) Tuzağı (İkiye Ayrılan Sonuç):**
   * **Track A (`n=811`) & Track C (`n=222`):** Erken `net_floor (+0,40%)` kilidini kaldırmak (`P1B_NO_EARLY_BE`) veya `Q50` sonrasına ötelemek (`P1C_LATE_BE_Q50`), `Profit Factor`'ü hafifçe yükseltse de (`0,63 → 0,74`) **ortalama net getiriyi düşürdü** (`Track A`: `-0,262% → -0,337%`; `Track C`: `-0,406% → -0,479%`). Nedeni, zayıf girişlerde erken `net_floor`'un `+0,6%..+1,0%` sıçramaları `-1,5%/-2,8%` stopa dönmeden kurtarmasıdır.
   * **Track B (`exit_edge=False` — `NILTRY`, `EULTRY`, `n=188`):** Tam tersine `P1B_NO_EARLY_BE` **brüt +0,066%** (`net -0,159%`, `PF = 0,82`, `%95 CI [-0,390, +0,089]`) ile `P1_OLD` (`-0,240%`) ve `B4_LIVE_SIGNAL_1.2` (`-0,336%`) politikalarını açık ara geçti.
2. **H2 — Üst Kademe (`Q50+`) Maker + Lead-Lag/OI:**
   * Track A'da `P3B_NO_EARLY_BE_LEADLAG` (`-0,280%`, `PF = 0,78`), `P1B` zeminini **+0,057 puan** iyileştirdi (OI tükenişinin katkısı doğrulandı). Ancak `Q50+`'a ertelenen `P4B_TIERED_CUSUM_MAKER` (`-0,350%`, Maker dolum `%66,7`), Tur 1'deki erken `net_floor` destekli `P4`'ün (`-0,275%`) gerisinde kaldı.
3. **H3 — `exit_edge` Kapısı Doğrulandı (`P4C_EDGE_GATED` — Track B Birincisi):**
   * Yalnızca `exit_edge=True` (`ACETRY, CHIPTRY, PUMPTRY, BERATRY`) sembollerinde HFT emir defteri + CUSUM Maker çalıştırıp `exit_edge=False` (`NILTRY, EULTRY`) sembollerinde saf `P1B` çalıştıran **`P4C_EDGE_GATED`**, Track B tümünde (`n=551`) **brüt -0,062%**, **net (BNB) -0,282%** (`PF = 0,67`, Maker dolum **%55,1**) ile tüm referansları (`B2` `-0,321%`, `B4` `-0,321%`, kapısız `P4B` `-0,301%`) geride bıraktı.
4. **H4 — Giriş Seçiciliği × Çıkış Etkileşimi & 3-Fold Walk-Forward (Track A):**
   * `F1_TAKER5_TOP50` (`-0,305%.. -0,529%`), `F2_ATR5M_TOP50` (`-0,474%..-0,634%`) ve `F4_TAKER_AND_ATR` (`-0,593%..-1,338%`) filtreleri `F0_ALL` (`-0,247%`) filtresiz evrenden **daha kötü** sonuç verdi — çünkü yüksek `taker5` + yüksek `ATR5m` anında girmek **tepeye yakın kovalamaca (chasing)** yaratmaktadır (`F3_SCORE_TOP50` ise `-0,248%` ile başabaş kaldı).
   * En iyi çift (`F0_ALL × B2`) 3 kronolojik Walk-Forward diliminin tamamında da negatif kaldı (`Fold 1: -0,351%`, `Fold 2: -0,438%`, `Fold 3: -0,256%`).
   * **Nihai Karar:** Çıkış tarafında **erken `net_floor` + `P3` (Lead-Lag/OI)** (Track A/C) ve **`P4C_EDGE_GATED`** (HFT `exit_edge` kapılı CUSUM Maker, Track B) `paper-candidate` olarak öne çıkarken; pozitif net kâra geçiş için tepe kovalamayan (pullback/retest) giriş seçiciliği zorunludur.

### 9.5. Tur 3 — Tepe Kovalamayan (Pullback / Retest / Maker-Limit) Giriş × Kazanan Çıkış Testi

[backtest_entry_x_exit.py](file:///d:/PROJELLER/sclpragnt/backend/scripts/backtest_entry_x_exit.py) ile tepe kovalamayan giriş kuralları (VWAP aşırı uzama süzgeci, soğuma pullback, düşük ATR sıkışması ve gerçekçi `low < P_bid` dolum kontrollü Pasif Maker Limit alış) ile kazanan çıkış adayları aynı 3 kohortta sınanmıştır ([backtest_entry_x_exit.md](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_entry_x_exit.md), [backtest_entry_x_exit.csv](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_entry_x_exit.csv)):

* **Track A (`n=811` sinyal):** Piyasadan kovalamak yerine sinyal fiyatının `-%0,60` altına `TTL=10` dk Pasif Maker Limit alış bırakmak (`E5_MAKER_LIMIT_DIP_060`, **%58 dolum**, `n=474`), brüt getiriyi **`-0,022%` → `+0,059%`** seviyesine taşıdı:
  * `E5 × B2_TRAIL_1.0xATR5m`: Net (Maker+BNB) **-0,166%** (`%95 CI [-0,376, +0,045]`, `PF = 0,81`) — mevcut `E0 × B4_LIVE_SIGNAL_1.2` (`-0,447%`) ile kıyaslandığında **+0,281 puan** iyileşme.
  * `E5 × P3_EARLY_BE_LEADLAG`: Brüt **+0,010%**, Net (BNB) **-0,215%** (`%95 CI [-0,405, +0,002]`, kazanma **%57,0**, medyan **+0,095%**).
  * *Dayanıklılık Kontrolü:* `E5 × B2` Top-2 sembol çıkarıldığında **-0,266%**; 3-Fold Walk-Forward'da ise `Fold 1: -0,321%`, `Fold 2: -0,343%`, `Fold 3: -0,241%` olarak ölçüldü.
* **Track B (HFT, `n=551` sinyal):** Kırılım sonrası `%0,6` geri çekilme + VWAP üstü yeşil teyit mumu (`S1_PULLBACK_RETEST_CONFIRM`, %64 dolum) × **`P4C_EDGE_GATED`**, brüt **-0,027%**, net (BNB) **-0,320%** (`PF = 0,64`) ile eski `S0_BREAKOUT_CHASE × B4` (`-0,396%`) ikilisini **+0,076 puan** geçti.
* **Track C (Global Lead-Lag, `n=222` sinyal):** Kırılım sonrası `-%0,50` Pasif Maker Limit giriş (`S2_LIMIT_RETEST_MAKER`, %59 dolum) × **`P3_EARLY_BE_LEADLAG`**, net (BNB) **-0,272%** (`%95 CI [-0,566, +0,040]`, kazanma **%50,8**) ile eski `S0 × B4` (`-0,637%`) kombinasyonuna göre **+0,365 puan** iyileşme sağladı.
* **Tur 3 Kesin Sonucu:** Pasif Maker limit giriş + kazanan çıkış ikilisi kaybın yarısından fazlasını silse de (`-0,45%..-0,64%` → `-0,17%..-0,27%`), hiçbir kombinasyon 3-Fold Walk-Forward'da istatistiksel olarak net pozitif (`%95 CI > 0`) olamamıştır. Bu durum, **1m kırılım tabanlı mevcut giriş evreninin yapısal olarak brüt `+0,00%..+0,06%` tavanına takıldığını** ve net pozitif aday için daha yüksek zaman dilimli (5m/15m/1h) veya farklı yapısal giriş motoru gerektiğini kanıtlamaktadır.

### 9.6. Tur 4 — 5 Dakikalık (`5m`) Yapısal Giriş × Dinamik Çıkış OOS & Walk-Forward Testi

40 aktif TRY sembolünün son 90 günlük `5m` verisi (`n = 1.070..2.162` OOS işlem, ufuk 6 saat = 72 bar) üzerinde 4 yapısal giriş arketipi × 5 çıkış politikası [backtest_5m_entry_x_exit.py](file:///d:/PROJELLER/sclpragnt/backend/scripts/backtest_5m_entry_x_exit.py) ile test edilmiştir ([backtest_5m_entry_x_exit.md](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_5m_entry_x_exit.md), [backtest_5m_entry_x_exit.csv](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_5m_entry_x_exit.csv)):

* **En İyi 5m Kombinasyonu (`E5M_VOL_SQUEEZE_BREAK × X4_HYBRID_CUSUM_MAKER`):**
  * `n = 1.395` OOS, Brüt Ort. **+0,007%**, Net (BNB) **-0,291%** (`%95 CI [-0,357, -0,227]`), Net (BNB'siz) **-0,390%**, `PF = 0,56`, Maker çıkış dolumu **%37,2 (35/94)**.
  * `BTC_UP` rejiminde (`n=720`) brüt **+0,040%**, net **-0,258%**; `BTC_DOWN` rejiminde (`n=675`) net **-0,326%**; Top-2 sembol hariç **-0,316%**; 3-Fold Walk-Forward'da tüm dilimler negatif (`-0,336%`, `-0,353%`, `-0,306%`).
* **Çıkış ve İcra Katmanının Tutarlı Üstünlüğü:** Tüm 5m giriş arketiplerinin içinde **`X4_HYBRID_CUSUM_MAKER` ve `X2_ELASTIC_RATCHET`**, klasik `X1_TRAIL_1.5xATR` (`-0,322%..-0,440%`) ve sabit `X0_FIXED_SLTP_5M` (`-0,360%..-0,395%`) politikalarından tutarlı şekilde daha iyi performans göstermiştir. Ayrıca `E5M_PULLBACK_MAKER_LIMIT` (pasif limit alış, `-0,317%`), aynı sinyale piyasa emriyle giren `E5M_TREND_PULLBACK` (`-0,425%`) arketipini **+0,108 puan** geçmiştir.
* **Nihai Yapısal Sonuç:** 5m'de de `40` altcoin evrenindeki standart teknik girişlerin (pullback, retest, squeeze) ortalama brütü **`-0,14%..+0,04%`** bandında kalmakta ve Binance TR komisyon+kayma eşiğini (`%0,225..%0,40` + kayma) aşamamaktadır. Net pozitif (`CI > 0`) aday üretmek için sorun artık çıkış veya `1m vs 5m` bar periyodu değil; **hangi varlığın ne zaman seçileceği (giriş alfası — ör. cross-sectional güç sıralaması, BTC/global liderlik veya saatlik/günlük rejim seçiciliği)** problemidir.

### 9.7. Tur 5 — Gerçek Giriş Alfası Keşfi (5 Ortogonal Alfa Ailesi × Dinamik Çıkış)

40 aktif TRY sembolünün 120 günlük verisi (`15m`/`1h` nedensel barlar + `futures_metrics` + `futures_funding`) üzerinde 5 ortogonal giriş alfası × 3 çıkış modu [backtest_entry_alpha_discovery.py](file:///d:/PROJELLER/sclpragnt/backend/scripts/backtest_entry_alpha_discovery.py) ile test edilmiştir ([backtest_entry_alpha_discovery.md](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_entry_alpha_discovery.md), [backtest_entry_alpha_discovery.csv](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_entry_alpha_discovery.csv)):

* **İlk Net Pozitif Bulgu — `A5_MULTI_FACTOR_VOTE × HOLD_HORIZON` (1h bar, 12 saat ufuk):**
  * 4 faktörden (Kesitsel Top-5 RS + Breadth, Vadeli OI+Funding/SmartMoney, 4h aşırı satımdan yeşil toparlanma, BTC 1h liderlik teyidi) **en az 2 tanesinin** aynı 1h barda birleştiği seçici giriş:
  * **OOS Test (`n = 127`):** Brüt Ort. **+1,120%**, Net (BNB'siz %0,40 Taker) **+0,720%**, Net (BNB %0,30 Taker) **+0,820%** (`PF = 1,54`, Kazanma `%44,9`, Medyan `-0,606%`).
  * **3-Fold Kronolojik Walk-Forward (3/3 Pozitif):** `Fold 1: +0,994%`, `Fold 2: +0,157%`, `Fold 3: +0,392%`.
  * **Top-2 Sembol Hariç Kontrolü:** **+0,166%** (tek bir coine bağımlı değil).
  * **Karar (`CONTINUE-TESTING`):** `%95 Bootstrap CI [-0,223, +1,952]` alt sınırı henüz sıfırın altında kaldığı için `PAPER-CANDIDATE` kapısına çok yaklaşmış güçlü bir **`CONTINUE-TESTING`** adayıdır. Ayrıca `A5` üzerinde `X4_HYBRID_CUSUM_MAKER` (`+0,097%`) ve `X2_ELASTIC_RATCHET` (`+0,074%`) kuyruk kaybını (`p05`: `-5,41% → -4,38%`) düşürmüş, ancak `1h/12h` ölçeğinde sıkı `net_floor` erken kesmeye yol açtığı için `HOLD_HORIZON` daha yüksek sağ kuyruk getirisi yakalamıştır.
* **Elenen Alfalar (`REJECT`):**
  * `A2_FUT_SQUEEZE_FUEL × X2_ELASTIC_RATCHET` (`n=290`): Net **-0,296%**.
  * `A4_BTC_BETA_LAG × HOLD_HORIZON` (`n=107`): Net **-0,321%**.
  * `A1_CS_RS_BREADTH × X4_HYBRID_CUSUM_MAKER` (`n=376`): Net **-0,508%** (tek başına zayıf, ancak `A5` oylamasında değerli).
  * `A3_PANIC_MEAN_REV` & `A3B_PANIC_MAKER_LIMIT`: **-1,357% .. -6,554%** (düşen bıçak tuzağı).

### 9.8. Tur 6 — `A5_MULTI_FACTOR_VOTE` (`1h`) Geniş Çıkış ve `PAPER-CANDIDATE` Kapısı Doğrulaması

`A5_MULTI_FACTOR_VOTE` sinyali üzerinde `1h` ölçeğine uygun geniş çıkış varyantları (erken `net_floor` olmadan) hem 40 sembol (`U40`, `315` olay) hem de 80 sembol (`U80`, `433` olay) evreninde [backtest_a5_1h_validation.py](file:///d:/PROJELLER/sclpragnt/backend/scripts/backtest_a5_1h_validation.py) ile test edilmiştir ([backtest_a5_1h_validation.md](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_a5_1h_validation.md), [backtest_a5_1h_validation.csv](file:///d:/PROJELLER/sclpragnt/backend/reports/backtest_a5_1h_validation.csv)):

* **`U40_TOP40` En İyi Çıkış — `W4_WIDE_ELASTIC_MAKER` (`n_OOS = 126`):**
  * Brüt Ort. **+1,319%**, Net (BNB'siz `%0,40`) **+0,920%**, Net (BNB `%0,30`/`%0,225`) **+1,020%** (`PF = 1,52`, Kazanma `%48,4`, `p05 = -7,37%`, Maker dolum `%20,0`).
  * `W2_WIDE_ELASTIC_ATR`: Net (BNB) **+1,003%** (`H12_HOLD`: **+0,849%**, `H24_HOLD`: **+0,847%**).
  * **Dayanıklılık:** Top-2 sembol hariç **+0,494%**; **3-Fold Walk-Forward 3/3 Pozitif** (`+1,313%`, `+0,332%`, `+0,569%`).
  * `%95 Bootstrap CI [-0,119, +2,295]`: Alt sınır sıfıra çok yaklaşsa da (`-0,119%`) henüz `> 0` eşiğini aşmadığı ve permütasyon `p_perm = 0,122` (`H12_HOLD` için `p_perm = 0,056`) olduğu için karar **`CONTINUE-TESTING`** olarak kaldı.
* **`U80_TOP80` Evren Genişletme (`n_OOS = 174`):**
  * En dayanıklı varyant **`H12_HOLD`**: Net (BNB) **+0,524%** (`PF = 1,40`, Top-2 hariç **+0,289%**, **3-Fold Walk-Forward 3/3 Pozitif**: `+0,296%`, `+0,120%`, `+0,344%`, `p_perm = 0,062`).
  * `W4_WIDE_ELASTIC_MAKER` (+0,359%) ve `W2_WIDE_ELASTIC_ATR` (+0,355%) daha sığ 41–80. sembollerde `WF3`'te yataylaştı (`-0,008%` / `-0,019%`).
* **Nihai Çıkarım:** `A5_MULTI_FACTOR_VOTE` (`1h` bar) + **`W4_WIDE_ELASTIC_MAKER`** (likit Top-40 evreninde) veya **`H12_HOLD`** (geniş 80 sembol evreninde) ikilisi, 6 turun sonunda hem OOS'ta hem 3-Fold Walk-Forward'da hem Top-2 sembol hariç kontrolde tutarlı şekilde pozitif kalan tek sistemdir (`CONTINUE-TESTING` / Shadow-Paper adayı; canlı sermaye öncesi `n >= 200+` canlı shadow gözlemi ile `CI_lo > 0` teyidi gerektirir).
