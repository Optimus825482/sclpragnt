"""Ortak pytest ayarları.

2026-10-17: TEYİT KURALI (`RADAR_NOTIFY_CONFIRM_RULE_ENABLED`, varsayılan açık) bildirim mekaniğini
sınayan eski testlerin tek kaynaklı örneklerini keserdi. Bu testler kuralı değil sessiz saat / cooldown /
push dürüstlüğü gibi mekanikleri sınar → test paketinde kural varsayılan KAPALI. Kuralın kendisi
`test_notification_policy.py::ConfirmRuleTests` içinde açıkça açılarak sınanır.
"""
import pytest


_RULE_TEST_CLASSES = {"ConfirmRuleTests", "SingleSourceTierTests", "HeartbeatTests"}


@pytest.fixture(autouse=True)
def _confirm_rule_off_by_default(request, monkeypatch):
    if request.node.cls is not None and request.node.cls.__name__ in _RULE_TEST_CLASSES:
        return
    from app.config import config
    monkeypatch.setattr(config, "RADAR_NOTIFY_CONFIRM_RULE_ENABLED", False, raising=False)
    # 2026-10-18: ikinci kademe ve sessizlik nabzı da mekanik testlerde kapalı (kendi sınıflarında açık).
    monkeypatch.setattr(config, "RADAR_NOTIFY_SINGLE_SOURCE_MIN_SCORE", 0.0, raising=False)
    monkeypatch.setattr(config, "RADAR_NOTIFY_HEARTBEAT_MINUTES", 0, raising=False)
    # 2026-10-18: bildirim sayıları dürüstleştirme bayrakları. Eski testler ZİNCİR hedefini (skor kademesi,
    # net-kâr tabanı, öğrenilmiş hedef, ML karışımı) ve eski kapıları sınar → paket varsayılanı eski davranış;
    # yeni davranış `test_notify_metrics.py` içinde bayraklar AÇIKÇA kurularak sınanır.
    monkeypatch.setattr(config, "RADAR_TARGET_MODE", "chain", raising=False)
    # 2026-10-18: net hedef tabanı ve gönderim sonrası donma da eski testlerde KAPALI (kendi sınıflarında açık).
    monkeypatch.setattr(config, "RADAR_TARGET_MIN_NET_PCT", 0.0, raising=False)
    monkeypatch.setattr(config, "RADAR_NOTIFY_FREEZE_ON_SEND", False, raising=False)
    # 2026-10-18: otonom hız avcısı girişinin push şartı eski testlerde KAPALI (kendi sınıfında açık).
    monkeypatch.setattr(config, "AUTO_PAPER_ONLY_ON_PUSH", False, raising=False)
    monkeypatch.setattr(config, "RADAR_TARGET_ML_BLEND_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "RADAR_NOTIFY_SHOW_ML_PROB", True, raising=False)
    monkeypatch.setattr(config, "RADAR_FUSION_TARGET_DYNAMIC", False, raising=False)
    # 2026-11-25: TEK KANAL → süper tarama kapısı. `_notify` artık yalnız
    # süper tarama adaylarını geçirir; mekanik testler eski davranışı sınar →
    # paket varsayılanında kanal filtresi KAPALI. Kapının kendisi
    # `test_super_scan_channel.py` içinde açıkça sınanır.
    from app.routers import monitoring as _monitoring
    monkeypatch.setattr(_monitoring, "NOTIFY_SOURCES_UNRESTRICTED", True, raising=False)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_plan: notification_plan.build_plan gerçek (stub'sız) çalışsın")


@pytest.fixture(autouse=True)
def _stub_build_plan(request, monkeypatch):
    """Testler canlı Binance'e gitmesin: build_plan varsayılan None (real_plan işaretiyle kapatılır)."""
    if request.node.get_closest_marker("real_plan"):
        return
    from unittest.mock import AsyncMock
    from app import notification_plan
    monkeypatch.setattr(notification_plan, "build_plan", AsyncMock(return_value=None))


@pytest.fixture(autouse=True)
def _reset_binance_client_id_memory():
    """3703 sonrası 'bu anahtarla clientId gönderme' hafızası süreç geneli; testler arasında sızmasın."""
    from app import binance_tr_private
    binance_tr_private._CLIENT_ID_DISABLED_KEYS.clear()
    yield
    binance_tr_private._CLIENT_ID_DISABLED_KEYS.clear()


@pytest.fixture(autouse=True)
def _auto_paper_fills_schema_flag_reset():
    """2026-12-05 (R1): `init_db` çalıştıran testler kısmi-satış şema bayrağını
    süreç genelinde açar; eski şemalı sahte/sqlite bağlantı testlerine sızmasın."""
    from app import database
    database._mark_auto_paper_fills_schema_ready(False)
    yield
    database._mark_auto_paper_fills_schema_ready(False)


@pytest.fixture(autouse=True)
def _calibration_override_reset():
    """2026-12-05: Kalibrasyon sekmesi etkin artefaktı bellek içi override ile kurar;
    testler arasında sızmasın (dosya yedeği davranışı varsayılan)."""
    from app import exit_calibration_mfe, meta_label
    exit_calibration_mfe.set_active_override(None, clear=True)
    meta_label.set_active_override(None, clear=True)
    yield
    exit_calibration_mfe.set_active_override(None, clear=True)
    meta_label.set_active_override(None, clear=True)
