"""Optional serial device pointing for pseudo-AR (E18 hardware path).

A microcontroller/IMU board can stream its current pointing direction as one
line per sample, e.g.::

    45.2,180.0
    alt=45.2 az=180.0
    {"alt": 45.2, "az": 180.0}

The reader runs in a daemon thread, parses each line, and emits a Qt signal
``(altitude, azimuth)``.  Qt delivers it to the GUI thread through the normal
queued connection, so callers may move the chart safely.
"""
from __future__ import annotations

import json
import math
import re
import threading
from time import monotonic
from typing import Optional, Tuple

from PySide6.QtCore import QObject, Signal, Slot, Qt

try:
    import serial
    from serial.tools import list_ports
    SERIAL_AVAILABLE = True
except ImportError:  # optional dependency
    serial = None
    list_ports = None
    SERIAL_AVAILABLE = False

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_PAIR_RE = re.compile(rf"({_NUMBER})(?:\s*[,;]\s*|\s+)({_NUMBER})")
_FIELD_RE = re.compile(rf"\b(altitude|alt|pitch|azimuth|az|yaw)\s*[:=]\s*({_NUMBER})(?=$|[\s,;])", re.I)


def _normalize(alt, az) -> Optional[Tuple[float, float]]:
    if isinstance(alt, bool) or isinstance(az, bool):
        return None
    try:
        a = float(alt)
        z = float(az)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(a) and math.isfinite(z)):
        return None
    if a < -90.0 or a > 90.0:
        return None
    return a, z % 360.0


def parse_pointing_line(line: str) -> Optional[Tuple[float, float]]:
    """Parse one device line → ``(altitude, azimuth)`` or None."""
    s = (line or "").strip()
    if not s:
        return None

    # JSON form
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except (ValueError, TypeError):
            return None
        if isinstance(obj, dict):
            alt = obj.get("alt", obj.get("altitude", obj.get("pitch")))
            az = obj.get("az", obj.get("azimuth", obj.get("yaw")))
            return _normalize(alt, az)

    # key=value / key:value
    fields = {name.lower(): value for name, value in _FIELD_RE.findall(s)}
    if fields:
        alt = fields.get("alt", fields.get("altitude", fields.get("pitch")))
        az = fields.get("az", fields.get("azimuth", fields.get("yaw")))
        return _normalize(alt, az)

    # plain "alt,az"
    pair = _PAIR_RE.fullmatch(s)
    if pair:
        return _normalize(*pair.groups())
    return None


class SerialPointingSource(QObject):
    pointing = Signal(float, float)
    status = Signal(str)
    disconnected = Signal()
    _sample = Signal(object, float, float)
    _connection = Signal(object, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._latest = None
        self._sample_pending = False
        self._stop = threading.Event()
        self._ser = None
        self._lock = threading.Lock()
        self._sample.connect(self._publish_sample, Qt.ConnectionType.QueuedConnection)
        self._connection.connect(self._publish_status, Qt.ConnectionType.QueuedConnection)
        if parent is not None:
            parent.destroyed.connect(self.stop)

    @Slot(object, float, float)
    def _publish_sample(self, session, alt, az):
        with self._lock:
            if session is not self._stop or session.is_set() or self._latest is None:
                return
            stamp, alt, az = self._latest
            self._sample_pending = False
        if monotonic() - stamp < 3:
            self.pointing.emit(alt, az)

    @Slot(object, str, bool)
    def _publish_status(self, session, text, ended):
        if session is self._stop and not session.is_set():
            self.status.emit(text)
            if ended:
                self.disconnected.emit()

    @staticmethod
    def available_ports() -> list:
        if not SERIAL_AVAILABLE:
            return []
        try:
            return [(p.device, p.description or "") for p in list_ports.comports()]
        except Exception:
            return []

    @staticmethod
    def is_available() -> bool:
        return SERIAL_AVAILABLE

    def start(self, port: str, baud: int = 115200) -> bool:
        self.stop()
        if not SERIAL_AVAILABLE:
            self.status.emit("未安装 pyserial，无法启用串口设备指向")
            return False
        port = (port or "").strip()
        if not port:
            self.status.emit("请选择或输入串口名称")
            return False
        self._stop = threading.Event()
        self._latest = None
        self._sample_pending = False
        self._thread = threading.Thread(
            target=self._run, args=(port, int(baud), self._stop), daemon=True)
        self._thread.start()
        return True

    def _run(self, port: str, baud: int, session):
        handle = None
        try:
            handle = serial.Serial(port, baud, timeout=1.0)
            with self._lock:
                if session.is_set():
                    return
                self._ser = handle
            self._connection.emit(session, f"已连接 {port} @ {baud}", False)
            pending = bytearray()
            discard = False
            while not session.is_set():
                raw = (handle.read_until(b"\n", size=513) if isinstance(handle, serial.SerialBase)
                       else handle.readline())
                if not raw:
                    continue
                # PySerial may return a fragment on timeout. Only newline completes a sample.
                if len(pending) + len(raw) > 512:
                    pending.clear()
                    discard = True
                if not discard:
                    pending.extend(raw)
                if not raw.endswith(b"\n"):
                    continue
                point = None if discard else parse_pointing_line(pending.decode("utf-8", "replace"))
                pending.clear()
                discard = False
                if point is not None:
                    with self._lock:
                        if session is not self._stop or session.is_set():
                            break
                        self._latest = (monotonic(), *point)
                        dispatch = not self._sample_pending
                        self._sample_pending = True
                    if dispatch:
                        self._sample.emit(session, *point)
        except Exception as e:
            if not session.is_set():
                reason = "连接失败" if handle is None else "串口连接已断开"
                self._connection.emit(session, f"{reason}：{e}", True)
        finally:
            with self._lock:
                if self._ser is handle:
                    self._ser = None
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        with self._lock:
            handle, self._ser = self._ser, None
        try:
            if handle is not None:
                handle.close()
        except Exception:
            pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._thread = None
