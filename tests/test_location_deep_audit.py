from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from app.api import location_api as loc
from app.api import windows_location as native
from app.config import config
from app.core import background_worker
from app.views.settings_view import SettingsView


@pytest.fixture
def qt():
    return QApplication.instance() or QApplication([])


def geoposition(source="SATELLITE", age=0):
    coordinate = NS(point=NS(position=NS(latitude=0.0, longitude=-40.2)),
                    position_source=NS(name=source), accuracy=13.6,
                    timestamp=datetime.now(timezone.utc) - timedelta(seconds=age))
    return NS(coordinate=coordinate)


def operation(status, result=None):
    return NS(status=NS(name=status), get_results=Mock(return_value=result), cancel=Mock())


def test_windows_permissions_and_success_through_settings(qt, monkeypatch):
    # Substitute the WinRT module before the foreground click on every platform.
    import sys
    permission = operation("COMPLETED", NS(name="ALLOWED"))
    position = operation("COMPLETED", geoposition())
    locator = Mock(get_geoposition_async=Mock(return_value=position))
    cls = Mock(return_value=locator, request_access_async=Mock(return_value=permission))
    projection = NS(Geolocator=cls, PositionAccuracy=NS(HIGH="high"))
    runtime = NS(ApartmentType=NS(SINGLE_THREADED=2), init_apartment=Mock(), uninit_apartment=Mock())
    monkeypatch.setitem(sys.modules, "winrt.windows.devices.geolocation", projection)
    monkeypatch.setitem(sys.modules, "winrt.runtime", runtime)
    writes = Mock()
    monkeypatch.setattr(config, "save", writes)
    view = SettingsView()
    cls.request_access_async.assert_not_called()
    view.device_locate_btn.setEnabled(True)
    view.device_locate_btn.click()
    cls.request_access_async.assert_called_once_with()
    cls.assert_not_called()
    view._windows_request._poll()
    cls.assert_called_once_with()
    locator.get_geoposition_async.assert_called_once_with(timedelta(minutes=1), timedelta(seconds=15))
    writes.assert_not_called()
    view._windows_request._poll()
    writes.assert_called_once_with()
    runtime.uninit_apartment.assert_called_once_with()
    assert (config.latitude, config.longitude, config.utc_offset_minutes) == (0, -40.2, None)
    assert "GNSS/GPS" in view.locate_status.text() and "14 米" in view.locate_status.text()


@pytest.mark.parametrize(("status", "access", "message"), [
    ("COMPLETED", "DENIED", "权限"),
    ("COMPLETED", "UNSPECIFIED", "权限"),
    ("STARTED", None, "超时"),
    ("CANCELED", None, "取消"),
    ("ERROR", None, "未取得位置"),
])
def test_windows_unsuccessful_request_keeps_site(qt, monkeypatch, status, access, message):
    view = SettingsView()
    request = view._windows_request
    writes = Mock()
    monkeypatch.setattr(config, "save", writes)
    monkeypatch.setattr(request, "_start_position", Mock())
    op = operation(status, NS(name=access))
    if status == "ERROR":
        op.get_results.side_effect = OSError("sensor unavailable")
    request.stage = "授权"
    request.deadline = 0
    request.operation = op
    request._poll()
    assert message in view.locate_status.text() and "已保留" in view.locate_status.text()
    assert request.operation is None and view.ip_locate_btn.isEnabled()
    op.cancel.assert_called_once()
    request._start_position.assert_not_called()
    writes.assert_not_called()


@pytest.mark.parametrize(("source", "label"), [
    ("WI_FI", "Wi-Fi"), ("CELLULAR", "蜂窝"), ("OBFUSCATED", "模糊"), ("UNKNOWN", "来源未知")])
def test_system_sources_are_accurately_named(source, label):
    fix = native.system_fix(geoposition(source))
    assert label in fix.description()
    assert "GPS" not in fix.description()


@pytest.mark.parametrize(("source", "age"), [("DEFAULT", 0), ("IP_ADDRESS", 0),
                                             ("SATELLITE", 500), ("WI_FI", -600)])
def test_does_not_report_default_network_or_stale_as_live_device(source, age):
    with pytest.raises(loc.LocationUnavailable):
        native.system_fix(geoposition(source, age))


@pytest.mark.parametrize(("lat", "lon"), [(None, 2), (1, False), (91, 0), (0, -181),
                                         (float("nan"), 5), (float("inf"), 0)])
def test_bad_coordinates_are_rejected(lat, lon):
    with pytest.raises(loc.LocationUnavailable):
        loc.validate_coords(lat, lon)


def test_ip_estimate_uses_egress_only_and_does_not_change_site(monkeypatch):
    data = {"success": True, "country_code": "EC", "latitude": 0, "longitude": -78.4,
            "city": "Quito", "region": "Pichincha", "timezone": {"offset": -18000}}
    response = Mock(json=Mock(return_value=data))
    session = Mock(get=Mock(return_value=response))
    monkeypatch.setattr(loc, "get_session", lambda: session)
    original = (config.latitude, config.longitude, config.utc_offset_minutes)
    with pytest.raises(loc.LocationUnavailable, match="VPN"):
        loc.ip_estimate("北京", 39, 116)
    fix = loc.ip_estimate("自定义位置", -1, -77)
    assert fix.latitude == 0 and fix.utc_offset_minutes == -300
    url = session.get.call_args.args[0]
    assert url == "https://ipwho.is/" and not session.get.call_args.kwargs["allow_redirects"]
    assert (config.latitude, config.longitude, config.utc_offset_minutes) == original
    assert loc.get_full_address() is None
    assert session.get.call_count == 2


def test_manual_change_supersedes_late_ip_reply(qt, monkeypatch):
    monkeypatch.setattr(SettingsView, "_refresh_pointing_ports", lambda self: None)
    callbacks = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, **kw: callbacks.append(kw))
    view = SettingsView()
    view.ip_locate_btn.click()
    view._locate_ip()
    assert len(callbacks) == 1
    view.lat_spin.setValue(-24)
    view.lon_spin.setValue(21)
    view._apply_manual_coords()
    cb = callbacks[0]
    cb["on_finished"](loc.LocationFix("旧结果", 44, -96, "IP 出口估算", -360))
    cb["on_error"](RuntimeError("旧请求失败"))
    assert view.accept_ip_btn.isHidden()
    assert (config.latitude, config.longitude) == (-24, 21)
    assert "已应用自定义坐标" in view.locate_status.text()


def test_manual_changes_cancel_native_pending_reading(qt):
    view = SettingsView()
    op = operation("STARTED")
    view._windows_request.operation = op
    view._location_busy(True)
    view.city_combo.setCurrentText("上海")
    op.cancel.assert_called_once()
    assert view._windows_request.operation is None
    view._windows_request._poll()
    assert (config.city_name, config.latitude) == ("上海", loc.get_coords("上海")[0])


def test_ip_preview_acceptance_persistence_quarter_hour_and_site_switch(qt, monkeypatch, tmp_path):
    import app.config as config_module
    monkeypatch.setattr(SettingsView, "_refresh_pointing_ports", lambda self: None)
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    fix = loc.LocationFix("示例观测站", 27.5, 85.2, "IP 出口估算", 345, address="示例地区 · 示范市")
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, **kw: kw["on_finished"](fix))
    view = SettingsView()
    before = (config.city_name, config.latitude, config.longitude)
    view.ip_locate_btn.click()
    assert (config.city_name, config.latitude, config.longitude) == before
    assert not view.accept_ip_btn.isHidden()
    view.accept_ip_btn.click()
    assert view.tz_combo.currentData() == 345
    assert (config.city_name, config.latitude, config.longitude) == ("示例观测站", 27.5, 85.2)
    assert loc.get_full_address() == fix.address
    loaded = config_module.Config()
    assert (loaded.city_name, loaded.utc_offset_minutes) == (fix.city, 345)
    restored = SettingsView()
    assert restored.city_combo.currentText() == fix.city
    assert "IP 出口估算" in restored.locate_status.text()
    restored.city_combo.setCurrentText("上海")
    assert loc.get_full_address() is None and restored.city_combo.findText(fix.city) == -1
    assert config.utc_offset_minutes == restored.tz_combo.currentData() == 480


def test_manual_six_decimals_and_description_survive_reload(qt, monkeypatch, tmp_path):
    import app.config as config_module
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    view = SettingsView()
    view.lat_spin.setValue(-8.123456)
    view.lon_spin.setValue(120.654321)
    view._apply_manual_coords()
    stored = config_module.Config()
    assert (stored.latitude, stored.longitude) == (-8.123456, 120.654321)
    assert stored.pro_settings["observation_location"]["description"] == "手动坐标"
    assert "8.123456" in view.coord_label.text()


def test_disk_write_failure_restores_site_and_timezone(qt, monkeypatch):
    view = SettingsView()
    previous = (config.city_name, config.latitude, config.longitude, config.utc_offset_minutes)
    monkeypatch.setattr(config, "save", Mock(side_effect=PermissionError("read-only directory")))
    view.city_combo.setCurrentText("上海")
    assert "保存失败" in view.locate_status.text()
    assert (config.city_name, config.latitude, config.longitude, config.utc_offset_minutes) == previous
    assert view.city_combo.currentText() == previous[0]
    view.tz_combo.setCurrentIndex(view.tz_combo.findData(345))
    assert config.utc_offset_minutes == view.tz_combo.currentData() == previous[3]
