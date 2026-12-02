"""Sample the camera/eyepiece boundary on its tangent plane, then project onto the chart."""

import math
from itertools import pairwise

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen


def tangent_direction(alt, az, right, up):
    a, z = math.radians(alt), math.radians(az)
    ca, sa, cz, sz = math.cos(a), math.sin(a), math.cos(z), math.sin(z)
    # Positive sensor X is increasing azimuth. At the zenith choose azimuth zero.
    horizontal = ca - up * sa
    east = horizontal * sz + right * cz
    north = horizontal * cz - right * sz
    return (
        math.degrees(math.atan2(sa + up * ca, math.hypot(east, north))),
        math.degrees(math.atan2(east, north)) % 360,
    )


def frame_path(params, center, project, seam=None):
    path = QPainterPath()
    if not center or not params or not params.get("show", True):
        return path
    x = math.tan(math.radians(params["fov_h_deg"]) / 2)
    y = math.tan(math.radians(params["fov_v_deg"]) / 2)
    rot = math.radians(params.get("rotation", 0))
    co, si = math.cos(rot), math.sin(rot)
    if params.get("circular"):
        points = [
            (x * math.cos(i * math.tau / 96), y * math.sin(i * math.tau / 96)) for i in range(97)
        ]
    else:
        corners = [(-x, -y), (x, -y), (x, y), (-x, y), (-x, -y)]
        points = [
            (ax + (bx - ax) * i / 16, ay + (by - ay) * i / 16)
            for (ax, ay), (bx, by) in pairwise(corners)
            for i in range(16)
        ]
        points.append(corners[-1])
    previous = None
    for dx, dy in points:
        alt, az = tangent_direction(
            center["altitude"], center["azimuth"], dx * co + dy * si, dy * co - dx * si
        )
        pt = project(alt, az)
        if pt is not None:
            if previous is None or (seam and abs(pt.x() - previous.x()) > seam):
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        previous = pt
    return path


def paint_frame(painter, path, params):
    if path.isEmpty():
        return
    painter.save()
    painter.setPen(QPen(QColor("#ff7777"), 1.5))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    rect = path.boundingRect()
    painter.drawText(
        rect.topLeft() - QPointF(0, 4), f"{params['fov_h_deg']:.2f}° × {params['fov_v_deg']:.2f}°"
    )
    painter.restore()
