"""Shared moon-phase geometry for the 2D and GL renderers."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainterPath

from app.api.astronomy_api import moon_illumination


def moon_bright_path(center: QPointF, radius: float, phase: float,
                     steps: int = 32) -> QPainterPath:
    """Return the illuminated lunar disk as a screen-space path.

    ``phase``: 0 = new moon, 0.25 = first quarter, 0.5 = full, 1 = new again.
    Waxing phases are lit on the right; waning phases on the left.
    """
    phase = float(phase) % 1.0
    rx = max(0.0, float(radius))
    if rx <= 0 or moon_illumination(phase) <= 0.001:
        return QPainterPath()

    alpha = 2.0 * math.pi * phase
    cos_a = math.cos(alpha)
    left_pts = []
    right_pts = []
    for i in range(steps + 1):
        yn = -1.0 + 2.0 * i / steps
        chord = rx * math.sqrt(max(0.0, 1.0 - yn * yn))
        y = center.y() + yn * rx
        if phase < 0.5:
            lx = center.x() + cos_a * chord
            rxp = center.x() + chord
        else:
            lx = center.x() - chord
            rxp = center.x() - cos_a * chord
        left_pts.append(QPointF(lx, y))
        right_pts.append(QPointF(rxp, y))

    path = QPainterPath()
    path.moveTo(left_pts[0])
    for p in left_pts[1:]:
        path.lineTo(p)
    for p in reversed(right_pts):
        path.lineTo(p)
    path.closeSubpath()
    return path
