"""Yerel takip aracı: daha sık kontrol + gürültü filtresi korunur (2026-12-01).

Kullanıcı isteği: "live_exit_check.py kontrollerini sıklaştır".
Ölçüm: üç uç toplamı ~1.3 sn (defter 0.34 · akış 0.61 · mum 0.32).
Çözüm: tür bazlı TTL önbellek (defter her tur taze, akış/mum seyrek).

TUZAK: ısrar filtresi TUR sayıyordu; 15 sn → 5 sn olunca 2 tur = 30 sn yerine
10 sn olur ve kural küçük dalgalanmada döner (ölçülen gürültü filtresi bozulur).
Bu yüzden artık TUR + SÜRE birlikte aranır.
"""

from __future__ import annotations

import pathlib

KOK = pathlib.Path(__file__).resolve().parents[1]
KAYNAK = KOK / "scripts" / "live_exit_check.py"


def _m() -> str:
    return KAYNAK.read_text(encoding="utf-8")


def test_israr_tur_ve_sure_birlikte():
    m = _m()
    assert "PERSIST_SEC = 30.0" in m, "varsayılan eski ölçümün karşılığı olmalı"
    assert '_STREAK[sym] >= PERSIST_TURNS and sure >= PERSIST_SEC' in m


def test_tur_araligi_ve_ttl_ayarlari():
    m = _m()
    assert 'ap.add_argument("--gap", type=float, default=5.0' in m
    assert '"--flow-refresh"' in m and '"--stall-refresh"' in m
    assert '"--turbo"' in m
    assert "def _cached(" in m


def test_defter_her_turda_taze():
    """`depth_state` önbelleğe alınmamalı — en hızlı sinyal odur."""
    m = _m()
    i = m.index("            dep = depth_state(sym)")
    blok = m[i:i + 600]
    assert "dep = depth_state(sym)" in blok
    assert 'sym}:flow"' in blok and 'sym}:stall"' in blok
    assert '_cached(f"{sym}:depth"' not in m


def test_persist_suresi_env_ile_ayarlanir(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("lec_test", KAYNAK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("EXIT_SIGNAL_PERSIST_SEC", "")
    assert mod.env_num("EXIT_SIGNAL_PERSIST_SEC", 30.0) == 30.0
    monkeypatch.setenv("EXIT_SIGNAL_PERSIST_SEC", "45")
    assert mod.env_num("EXIT_SIGNAL_PERSIST_SEC", 30.0) == 45.0


def test_evaluate_ag_cagrisi_yapmadan_calisir():
    """depth/flow/stall_d verilirse evaluate AĞA ÇIKMAMALI (hızlı tur)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("lec_test2", KAYNAK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def patlat(*a, **k):
        raise AssertionError("ağa çıkılmamalı")

    mod.depth_state = patlat
    mod.flow_state = patlat
    mod.stall_state = patlat
    r = mod.evaluate("ACETRY", 4.457, -0.10,
                     depth={"mid": 4.5, "imb": 0.1, "bid_n": 1, "ask_n": 1,
                            "spread_pct": 0.01, "walls": []},
                     flow={"ratio": 0.6, "cvd": 100, "big_buy": 10, "big_sell": 5,
                           "buy": 10, "sell": 5, "n": 3, "big_thr": 1},
                     stall_d={"stall": False, "vol_prev": 1, "vol_last5": 1,
                              "high5": 4.6, "high_prev": 4.5, "atr": 0.01,
                              "high_15m": 4.6})
    assert r["price"] == 4.5
    assert abs(r["pnl"] - 0.96) < 0.05


def test_vwap60_gercekten_60_mum_kullanir(monkeypatch):
    """Kusur (canlı log): fonksiyon 20 mum çekiyordu ama etiketi 'vwap60'tı.

    Log: vwap60 +2.70 → +0.99 → −0.09 (dakikalar içinde işaret değiştiriyordu).
    Artık 60 mum çekilir; VWAP 60 mumdan, duraklama/ATR son 20 mumdan hesaplanır.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location("lec_vwap", KAYNAK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 60 mum: ilk 40 tanesi 100 fiyat/hacim 1, son 20 tanesi 200 fiyat/hacim 1
    mumlar = []
    base = 1_700_000_000_000
    for i in range(60):
        fiyat = 100.0 if i < 40 else 200.0
        mumlar.append([base + i * 60_000, str(fiyat), str(fiyat + 0.5),
                       str(fiyat - 0.5), str(fiyat), "1", 0, "1000", 10, "0.5", "500", "0"])
    cagrilar = {}

    def sahte_api(path, **q):
        cagrilar["limit"] = q.get("limit")
        return mumlar

    monkeypatch.setattr(mod, "api", sahte_api)
    r = mod.stall_state("TEST")
    assert cagrilar["limit"] == 60, "60 mum istenmeli"
    # 60 mumun VWAP'ı: (40*100 + 20*200)/60 = 133.33 ; 20 mumun VWAP'ı 200 olurdu
    assert abs(r["vwap60"] - (40 * 100 + 20 * 200) / 60) < 0.01, \
        f"vwap60 60 mumdan hesaplanmalı, bulunan {r['vwap60']}"
    # duraklama/ATR son 20 mumla (200 seviyesi)
    assert r["high5"] == 200.5
