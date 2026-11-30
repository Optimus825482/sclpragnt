# Sürücü Tükenişi Analizi — yükseliş ölmeden önce görünüyor mu?

- İşlem: 1334 · 1m mum · tepe barı tespit edilip **öncesindeki** sürücüler incelendi

## 1) Tepe ÖNCESİNDE (son 5 bar) sürücü bozulması

| Sürücü | Bozulma oranı |
|---|---:|
| Hacim kuruması (son5 / önceki10 < 0,80) | **%22** |
| Para girişi zayıflaması (taker alıcı oranı -0,03) | **%30** |
| Likidite azalması (işlem sayısı < 0,85) | **%23** |
| Büyük satış artışı (ortalama emir ≥ 1,25× + akış satıcıda) | **%9** |
| **En az 2 sürücü birden** | **%27** |

## 2) Tükeniş bayrağı tepeye kaç dakika ÖNCE yanıyor?

- Sinyal veren işlem: **1292/1334** (%97)
- Medyan ön süre: **93 dk** · ortalama 102 dk
- %25 dilim 31 dk · %75 dilim 170 dk

## 3) Tükeniş görülen vs görülmeyen işlemde tepe sonrası düşüş (puan)

- Tükeniş VAR  : medyan **3.30** puan (n=325)
- Tükeniş YOK  : medyan **4.52** puan (n=864)

## 4) Politikaya dönüşünce (1m, komisyon %0,2)

| Politika | Beklenti | %95 CI |
|---|---:|---|
| iz süren 0,3×ATR1m (taban) | **+0.506%** | [+0.422, +0.590] |
| tükeniş ≥2 sürücü + duraklama → çık | **+0.675%** | [+0.572, +0.774] |
| tükeniş ≥3 sürücü + duraklama → çık | **+0.675%** | [+0.573, +0.775] |
| tükeniş ≥2 + duraklama + kâr ≥%2 | **+0.677%** | [+0.574, +0.778] |
| tükeniş ≥2 (duraklama aranmadan) | **+0.647%** | [+0.546, +0.745] |