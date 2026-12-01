"""Düzeltme/tepe etiketleme testleri (app/hft_labeling.py).

Ölçülen gerçek: çekilmelerin %60-77'si düzeltme → eşik sembole göre seçilmeli.
"""

from __future__ import annotations

from app import hft_labeling as L


def _event(ret, label, hold, **kw):
    e = {"minute": 0, "peak": 100.0, "label": label, "hold_ret": hold,
         "run_pct": 3.0, "ret_pct": ret, "cvd_5m": 0.0, "buy_ratio": 0.5,
         "depth_imbalance": 0.0, "big_net_5m": 0.0, "vol_ratio": 1.0}
    e.update(kw)
    return e


def test_policy_scan_tutmanin_zarar_oldugu_esigi_secer():
    # 0,8 ve 1,2 eşiklerinde tut getirisi negatif; 2,0'da pozitif
    events = [_event(0.9, 1, -1.5) for _ in range(12)] + \
             [_event(0.9, 0, -0.8) for _ in range(8)] + \
             [_event(1.3, 1, -2.0) for _ in range(10)] + \
             [_event(1.3, 0, -0.2) for _ in range(10)] + \
             [_event(2.2, 0, +1.6) for _ in range(20)]
    scan = L.policy_scan(events)
    assert scan["recommended"]["retreat_pct"] == 0.8, "en küçük kârlı çıkış eşiği seçilmeli"
    assert scan["recommended"]["hold_ret"] < 0


def test_policy_scan_cikis_kenari_yoksa_none():
    # hiçbir eşikte tutmak zarar değil → çıkış kenarı yok
    events = [_event(0.9, 0, +0.6) for _ in range(25)] + \
             [_event(1.4, 0, +1.1) for _ in range(25)] + \
             [_event(2.2, 0, +1.8) for _ in range(25)]
    scan = L.policy_scan(events)
    assert scan["recommended"] is None


def test_davranis_profili_alanlari():
    events = [_event(0.9, 1, -1.2, cvd_5m=-90000) for _ in range(15)] + \
             [_event(0.9, 1, -0.9, cvd_5m=-80000) for _ in range(10)] + \
             [_event(0.9, 0, -0.4, cvd_5m=+50000) for _ in range(20)]
    prof = L.build_behavior_profile(events)
    assert prof is not None
    assert prof["exit_edge"] is True
    assert prof["best_retreat_pct"] == 0.8
    assert 0 <= prof["base_tepe_orani"] <= 100
    assert prof["driver"] and prof["driver"]["name"] in L.DRIVERS


def test_az_orneklemde_profil_uretilmez():
    assert L.build_behavior_profile([_event(0.9, 1, -1.0) for _ in range(5)]) is None


def test_exit_edge_yoksa_esik_yukselir():
    """exit_edge=False → tek zayıf çekilmede çıkılmaz (eşik yükselir)."""
    from app.exit_signals import Snapshot, decide
    prof = {"drivers": [{"name": "depth_imbalance", "threshold": -0.1}],
            "behavior": {"exit_edge": False, "best_retreat_pct": 0.8}}
    snap = Snapshot(price=4.70, peak_price=4.75, atr_pct=0.4, depth_imbalance=-0.9)
    assert decide(snap, prof)["decision"] == "TUT"      # %1,06 < 2,5
    snap2 = Snapshot(price=4.55, peak_price=4.75, atr_pct=0.4, depth_imbalance=-0.9)
    assert decide(snap2, prof)["decision"] == "CIK"     # %4,2 > 2,5


def test_heal_behavior_bos_sonuc_baglanti_ile_calisir():
    """Davranış tamamlama: veri yoksa boş liste döner (işçi döngüsü kırılmaz)."""
    from app import hft_inline

    class FakeConn:
        def execute(self, *a, **k):
            class R:
                def fetchall(self_inner):
                    return []
            return R()

        def commit(self):
            return None

    assert hft_inline.heal_behavior_conn(FakeConn(), 1) == []


def _testere_serisi(n_dk: int = 60 * 40) -> dict:
    """Deterministik testere: 60 dk periyot, ~3% genlik (30 dk pencerede %2+ koşu)."""
    import math

    px = {}
    for i in range(n_dk):
        p = 100 + 1.5 * math.sin(2 * math.pi * i / 60.0)
        px[i] = (p + 0.005, p - 0.005, p)
    return px


def test_surucu_verisi_yokken_de_fiyatla_etiketlenir():
    """2026-12-01: `hft_minute_features` SEYREK (20.160 dakikada 3.978 satır) →
    '5 dakikada 3 özellik' şartı hiç sağlanmıyor, hiç olay bulunamıyordu.
    Etiketleme fiyatla yapılmalı; sürücüler yalnız varsa eklenir."""
    ev = L.detect_events(_testere_serisi(), {})   # sürücü YOK
    assert len(ev) > 10, "fiyat varsa olay bulunmalı"
    assert ev[0]["cvd_5m"] is None, "sürücü yoksa alan None olmalı"


def test_fiyat_only_profil_uretici_yok():
    ev = L.detect_events(_testere_serisi(), {})
    prof = L.build_behavior_profile(ev)
    assert prof is not None
    assert prof["driver"] is None, "sürücü verisi yokken driver None olmalı"
    assert prof["base_tepe_orani"] is not None
