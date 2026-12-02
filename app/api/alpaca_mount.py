"""Small ASCOM Alpaca telescope client. Pointing reads never initiate a slew."""

import itertools
import math
import secrets
import threading
from urllib.parse import urlsplit

import requests


class MountError(RuntimeError):
    pass


def _valid_coords(ra_deg, dec_deg):
    return (
        isinstance(ra_deg, (int, float))
        and not isinstance(ra_deg, bool)
        and isinstance(dec_deg, (int, float))
        and not isinstance(dec_deg, bool)
        and math.isfinite(ra_deg)
        and math.isfinite(dec_deg)
        and 0 <= ra_deg < 360
        and -90 <= dec_deg <= 90
    )


class AlpacaMount:
    def __init__(self, endpoint, device=0):
        parts = urlsplit(endpoint.strip())
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("请输入设备服务器的 HTTP(S) 地址与端口")
        self.url = endpoint.strip().rstrip("/") + f"/api/v1/telescope/{int(device)}"
        self.client_id = secrets.randbelow(65535) + 1
        self.transactions = itertools.count(1)
        self.motion_lock = threading.Lock()
        self._submitted = None

    def call(self, method, member, **fields):
        tx = next(self.transactions)
        args = dict(fields, ClientID=self.client_id, ClientTransactionID=tx)
        # Device addresses are contacted directly, including LAN addresses.
        with requests.Session() as session:
            session.trust_env = False
            res = session.request(
                method,
                self.url + "/" + member,
                params=args if method == "GET" else None,
                data=args if method == "PUT" else None,
                timeout=(2, 4),
                allow_redirects=False,
            )
            res.raise_for_status()
            reply = res.json()
        if (
            not isinstance(reply, dict)
            or type(reply.get("ErrorNumber")) is not int
            or reply.get("ClientTransactionID", tx) != tx
        ):
            raise MountError("Alpaca 响应格式或事务号不匹配")
        if reply["ErrorNumber"]:
            raise MountError(f"{member} · {reply.get('ErrorMessage') or reply['ErrorNumber']}")
        return reply.get("Value")

    def connect(self):
        was_connected = self.call("GET", "connected")
        if type(was_connected) is not bool:
            raise MountError("无法确认驱动连接状态")
        if not was_connected:
            self.call("PUT", "connected", Connected="true")
        try:
            return self.read()
        except Exception:
            if not was_connected:
                try:
                    self.call("PUT", "connected", Connected="false")
                except Exception:
                    pass
            raise

    def read(self):
        if self.call("GET", "connected") is not True:
            raise MountError("赤道仪驱动已断开")
        alt = self.number("altitude", -90, 90)
        az = self.number("azimuth", 0, 360)
        moving = self.call("GET", "slewing")
        if type(moving) is not bool:
            raise MountError("驱动未返回有效运动状态")
        return alt, az % 360, moving

    def number(self, key, low, high):
        value = self.call("GET", key)
        if type(value) not in (float, int) or not low <= value <= high:
            raise MountError(f"驱动返回无效 {key}")
        return value

    def slew(self, ra_deg, dec_deg, cancelled, ephemeris_key=None):
        from datetime import timezone
        from astropy import units as u
        from astropy.coordinates import FK4, FK5, TETE, AltAz, EarthLocation, SkyCoord, get_sun
        from astropy.time import Time
        from astropy.utils import iers

        if not ephemeris_key and not _valid_coords(ra_deg, dec_deg):
            raise MountError("赤经/赤纬超出范围")
        if self.call("GET", "canslewasync") is not True:
            raise MountError("该驱动不支持异步赤道 GoTo")
        if self.call("GET", "atpark") is not False or self.call("GET", "slewing") is not False:
            raise MountError("设备处于停放或运动状态，无法开始新的 GoTo")
        if self.call("GET", "tracking") is not True:
            raise MountError("请先在驱动中启用恒星跟踪")
        lat = self.number("sitelatitude", -90, 90)
        lon = self.number("sitelongitude", -180, 180)
        site = EarthLocation.from_geodetic(lon * u.deg, lat * u.deg)
        epoch = self.call("GET", "equatorialsystem")
        now = Time.now()
        if ephemeris_key:
            from app.api.observing_catalog import target_position
            position = target_position({"ephemeris_key": ephemeris_key},
                                       now.to_datetime(timezone=timezone.utc), lat, lon)
            if position is None:
                raise MountError("此时无可用的站心星历，无法发送 GoTo")
            ra_deg, dec_deg = position[:2]
            if not _valid_coords(ra_deg, dec_deg):
                raise MountError("赤经/赤纬超出范围")
        frames = {
            1: TETE(obstime=now, location=site),
            2: FK5(equinox="J2000"),
            3: FK5(equinox="J2050"),
            4: FK4(equinox="B1950"),
        }
        if type(epoch) is not int or epoch not in frames:
            raise MountError("驱动未报告可转换的赤道坐标系")
        target = SkyCoord(ra_deg * u.deg, dec_deg * u.deg, frame="icrs")
        with iers.conf.set_temp("auto_download", False):
            horizon = AltAz(obstime=now, location=site)
            direction = target.transform_to(horizon)
            if direction.alt.deg <= 0:
                raise MountError("目标在该驱动观测地点的地平线以下")
            if direction.separation(get_sun(now).transform_to(horizon)).deg < 5:
                raise MountError("目标距离太阳不足 5°，已阻止通用 GoTo")
            mount_coords = target.transform_to(frames[epoch])
        with self.motion_lock:
            if cancelled.is_set():
                raise MountError("已取消待发送的 GoTo")
            self._submitted = cancelled
            self.call(
                "PUT",
                "slewtocoordinatesasync",
                RightAscension=mount_coords.ra.hour,
                Declination=mount_coords.dec.deg,
            )

    def abort(self, submitted=None):
        with self.motion_lock:
            if submitted is not None and submitted is not self._submitted:
                return
            self.call("PUT", "abortslew")
            self._submitted = None
