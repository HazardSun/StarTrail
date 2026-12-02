"""天球投影：地平坐标 (Alt/Az) ↔ 屏幕坐标。

四种圆图投影都把天顶放在图心、地平线放在外圈，只有径向压缩方式不同；
地平全景把 360° 方位铺成横轴，球幕以观察者为球心，朝给定方向做透视投影。

``alt < 0`` 的点会落到地平圈之外（全景模式下落到地平线以下），调用方据此
自行决定是否绘制。球幕投影返回相机前方的点，后方的方向返回 None。
"""
import math

from PySide6.QtCore import QPointF

PROJECTIONS = (
    ("dome", "球幕天空"),
    ("zenith", "天顶圆图"),
    ("stereo", "立体投影"),
    ("equidistant", "等距天顶"),
    ("ortho", "正射半球"),
    ("pano", "地平全景"),
)

PROJECTION_KEYS = tuple(key for key, _ in PROJECTIONS)
PROJECTION_NAMES = dict(PROJECTIONS)

CIRCULAR_KEYS = ("zenith", "stereo", "equidistant", "ortho")
DOME_INITIAL_ALT = 25.0
DOME_INITIAL_AZ = 180.0
DOME_VERTICAL_FOV = 76.0


def is_circular(key: str) -> bool:
    return key in CIRCULAR_KEYS


def _radial_factor(key: str, alt_deg: float) -> float:
    """天顶距 z=90-alt 的径向压缩函数 f(z)，f(0)=0、f(90)=1。"""
    z = 90.0 - max(-90.0, min(90.0, float(alt_deg)))
    if z > 90.0:
        # 地平线以下继续线性外推，保证轨迹不会在正射模式下折回圈内
        return 1.0 + (z - 90.0) / 90.0
    z = max(0.0, z)
    if key == "stereo":
        return math.tan(math.radians(z) / 2.0)
    if key == "equidistant":
        return z / 90.0
    if key == "ortho":
        return math.sin(math.radians(z))
    return math.sqrt(z / 90.0)


def project(key: str, alt_deg: float, az_deg: float,
            cx: float, cy: float, radius: float, *,
            look_alt=DOME_INITIAL_ALT, look_az=DOME_INITIAL_AZ) -> QPointF | None:
    alt = max(-90.0, min(90.0, float(alt_deg)))
    az = float(az_deg) % 360.0
    if key == "dome":
        # Resolve a horizontal unit vector along the camera's right, up and
        # forward axes. Here radius is the focal length in logical pixels.
        pitch, delta, height = map(math.radians, (look_alt, az - look_az, alt))
        horizontal = math.cos(height)
        ahead = horizontal * math.cos(delta)
        vertical = math.sin(height)
        forward = ahead * math.cos(pitch) + vertical * math.sin(pitch)
        if forward <= 1e-5:
            return None
        right = horizontal * math.sin(delta)
        up = vertical * math.cos(pitch) - ahead * math.sin(pitch)
        return QPointF(cx + radius * right / forward, cy - radius * up / forward)

    if key == "pano":
        az_norm = ((az + 180.0) % 360.0) - 180.0
        x = cx + az_norm / 180.0 * radius
        y = cy + (1.0 - alt / 90.0) * radius - radius / 2.0
        return QPointF(x, y)

    r = radius * _radial_factor(key, alt)
    rad = math.radians(az)
    # Looking upward from Earth with North at top places East on screen left.
    return QPointF(cx - r * math.sin(rad), cy - r * math.cos(rad))


def unproject(key: str, sx: float, sy: float,
              cx: float, cy: float, radius: float, *,
              look_alt=DOME_INITIAL_ALT, look_az=DOME_INITIAL_AZ):
    """屏幕坐标 → ``{"altitude", "azimuth"}``；落在可视区域外返回 None。"""
    if radius <= 0:
        return None
    dx, dy = sx - cx, sy - cy
    if key == "dome":
        right, up = dx / radius, -dy / radius
        pitch = math.radians(look_alt)
        horizontal = math.cos(pitch) - up * math.sin(pitch)
        vertical = math.sin(pitch) + up * math.cos(pitch)
        return {"altitude": math.degrees(math.atan2(vertical, math.hypot(horizontal, right))),
                "azimuth": (look_az + math.degrees(math.atan2(right, horizontal))) % 360}

    if key == "pano":
        if abs(dx) > radius * (1.0 + 1e-9) or abs(dy) > radius * (0.5 + 1e-9):
            return None
        az = (dx / radius * 180.0) % 360.0
        alt = max(-90.0, min(90.0, 90.0 * (0.5 - dy / radius)))
        return {"altitude": alt, "azimuth": az}

    dist = math.hypot(dx, dy)
    if dist > radius * (1.0 + 1e-9):
        return None
    f = min(1.0, dist / radius)
    if key == "stereo":
        alt = 90.0 - math.degrees(2.0 * math.atan(f))
    elif key == "equidistant":
        alt = 90.0 - 90.0 * f
    elif key == "ortho":
        alt = 90.0 - math.degrees(math.asin(f))
    else:
        alt = 90.0 - 90.0 * f * f
    if dist < 0.5:
        az = 0.0
    else:
        az = math.degrees(math.atan2(-dx, -dy)) % 360.0
    return {"altitude": alt, "azimuth": az}


def altitude_ring_radius(key: str, alt_deg: float, radius: float) -> float:
    """圆图投影中某高度的等高度圈半径（全景模式不适用）。"""
    return radius * _radial_factor(key, alt_deg)


def drag_dome(anchor, start_alt, start_az, start_pos, pos, cx, cy, focal):
    """Keep the grabbed sky direction on the pointer while keeping the horizon level."""
    right, up = (pos.x() - cx) / focal, (cy - pos.y()) / focal
    norm = math.sqrt(1 + right * right + up * up)
    altitude = math.radians(anchor["altitude"])
    k = math.sin(altitude) * norm / math.hypot(1, up)
    # At a pole, a level camera cannot drag the zenith to an arbitrary
    # off-axis pixel. Continue turning smoothly when the grab has no solution.
    delta = pos - start_pos
    guess_alt = start_alt + math.degrees(math.atan2(delta.y(), focal))
    smooth = (max(-90., min(90., guess_alt)), (start_az - math.degrees(delta.x() / focal)) % 360.)
    if abs(k) > 1.0 + 1e-10 or abs(anchor["altitude"]) > 89.999:
        return smooth
    a = math.asin(max(-1., min(1., k)))
    tilt = math.atan(up)
    pitches = [(math.degrees(v - tilt) + 180) % 360 - 180 for v in (a, math.pi - a)]
    valid = [p for p in pitches if -90.0 <= p <= 90.0]
    if not valid:
        return smooth
    pitch = min(valid, key=lambda p: abs(p - guess_alt))
    pitch_rad = math.radians(pitch)
    horizontal = math.cos(pitch_rad) - up * math.sin(pitch_rad)
    if abs(pitch) > 89.5 or math.hypot(right, horizontal) < 1e-2:
        return smooth
    az = anchor["azimuth"] - math.degrees(math.atan2(right, horizontal))
    return pitch, az % 360.
