"""One foreground Windows location request. Opening the settings page is passive."""
import math
from datetime import datetime, timedelta, timezone
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from app.api.location_api import LocationFix, LocationUnavailable, _find_nearest_city, validate_coords


def system_fix(position):
    coord = position.coordinate
    point = coord.point.position
    lat, lon = validate_coords(point.latitude, point.longitude)
    source = coord.position_source.name
    if source == "DEFAULT":
        raise LocationUnavailable("Windows 返回了预设默认位置，请选择城市或手动输入观测坐标")
    if source == "IP_ADDRESS":
        raise LocationUnavailable("Windows 仅提供 IP 出口位置，可单独选择「IP 粗略估算」")
    stamp = coord.timestamp
    if not isinstance(stamp, datetime) or stamp.tzinfo is None:
        raise LocationUnavailable("Windows 定位缺少有效的采样时间")
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    if not -30 <= age <= 120:
        raise LocationUnavailable("Windows 尚未获得近期的位置读数")
    accuracy = coord.accuracy
    if not isinstance(accuracy, (int, float)) or not math.isfinite(accuracy) or accuracy < 0:
        accuracy = None
    label = {
        "SATELLITE": "卫星定位（GNSS/GPS）", "WI_FI": "Wi-Fi 定位",
        "CELLULAR": "蜂窝网络定位", "OBFUSCATED": "系统模糊位置",
    }.get(source, "系统定位（来源未知）")
    return LocationFix(_find_nearest_city(lat, lon) or "设备位置", lat, lon,
                       label, accuracy_m=accuracy)


class WindowsLocationRequest(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll)
        self.operation = None
        self.locator = None
        self._uninit = None
        self.stage = ""

    def start(self):
        """Call synchronously from the user's click on the foreground Qt thread."""
        self.cancel()
        try:
            from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
            from winrt.windows.devices.geolocation import Geolocator

            init_apartment(ApartmentType.SINGLE_THREADED)
            self._uninit = uninit_apartment
            self.stage = "授权"
            self.operation = Geolocator.request_access_async()
            self.deadline = monotonic() + 60
            self.timer.start()
        except ImportError:
            self._fail("此安装缺少 Windows 定位组件，请选择城市或手动输入坐标")
        except (OSError, RuntimeError) as exc:
            self._fail(self._error_text(exc))

    def _start_position(self):
        from winrt.windows.devices.geolocation import Geolocator, PositionAccuracy

        self.stage = "定位"
        self.locator = Geolocator()
        self.locator.desired_accuracy = PositionAccuracy.HIGH
        self.operation = self.locator.get_geoposition_async(timedelta(minutes=1), timedelta(seconds=15))
        self.deadline = monotonic() + 20

    def _poll(self):
        if self.operation is None:
            return
        try:
            status = self.operation.status.name
            if status == "STARTED":
                if monotonic() >= self.deadline:
                    self._fail(f"Windows {self.stage}超时，可重试或手动输入坐标")
                return
            if status == "CANCELED":
                self._fail("Windows 定位请求已取消")
                return
            result = self.operation.get_results()  # Raises the native HRESULT for ERROR.
            if self.stage == "授权":
                if result.name != "ALLOWED":
                    self._fail("Windows 未授予定位权限，请检查「设置 → 隐私和安全性 → 位置」")
                    return
                self._start_position()
                return
            fix = system_fix(result)
        except LocationUnavailable as exc:
            self._fail(str(exc))
            return
        except (OSError, RuntimeError, AttributeError, TypeError, ValueError) as exc:
            self._fail(self._error_text(exc))
            return
        self.cancel()
        self.finished.emit(fix)

    @staticmethod
    def _error_text(exc):
        code = (getattr(exc, "winerror", 0) or 0) & 0xffffffff
        if code in (5, 0x80070005):
            return "Windows 已拒绝定位，请检查系统位置与桌面应用访问权限"
        if code in (1460, 0x800705B4):
            return "Windows 定位超时，可重试或手动输入坐标"
        return "Windows 未取得位置，请检查位置服务和可用定位设备，或手动输入坐标"

    def _fail(self, message):
        self.cancel()
        self.failed.emit(message)

    def cancel(self):
        self.timer.stop()
        if self.operation is not None:
            try:
                self.operation.cancel()
            except (OSError, RuntimeError):
                pass
        self.operation = self.locator = None
        if self._uninit is not None:
            self._uninit()
            self._uninit = None
