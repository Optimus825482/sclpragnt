"""Günlük net K/Z gün atfı testleri (2026-12-01 düzeltmesi).

HATA: satış yalnız "son alımın günü" ise işleniyordu → dün alıp bugün satan
kullanıcının gerçekleşen kârı bugünün GÜNLÜK NET K/Z'sine hiç girmiyordu.
"""

from __future__ import annotations

from app.main import _day_pnl_attribution

GUN = 86_400_000
BUGUN = 1_800_000_000_000          # keyfi "bugün 00:00" (ms)
YARIN = BUGUN + GUN


def test_dun_al_bugun_sat_gunluk_kz_bugune_yazilir():
    dun_alim = BUGUN - 3 * 3600 * 1000
    bugun_satis = BUGUN + 2 * 3600 * 1000
    gosterim, gunluk = _day_pnl_attribution(bugun_satis, dun_alim, BUGUN, YARIN)
    assert gunluk is True, "satış bugün gerçekleşti → günlük K/Z'ye girmeli"
    assert gosterim is False, "gösterim günü alımın günü (dün) kalır"


def test_ayni_gun_isi_hem_gosterim_hem_gunluk():
    alim = BUGUN + 3600_000
    satis = BUGUN + 2 * 3600_000
    gosterim, gunluk = _day_pnl_attribution(satis, alim, BUGUN, YARIN)
    assert gosterim is True and gunluk is True


def test_dun_satilan_islem_bugunku_gunluge_girmez():
    alim = BUGUN - 2 * GUN
    satis = BUGUN - GUN + 3600_000     # dün
    gosterim, gunluk = _day_pnl_attribution(satis, alim, BUGUN, YARIN)
    assert gosterim is False and gunluk is False


def test_alim_yoksa_satis_kendi_gunune_duser():
    satis = BUGUN + 3600_000
    gosterim, gunluk = _day_pnl_attribution(satis, None, BUGUN, YARIN)
    assert gosterim is True and gunluk is True
