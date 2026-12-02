"""Batched sky projections. Horizontal unit vectors use east, up, north axes."""
import math
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen


def horizontal_vectors(alt_deg, az_deg):
    alt, az = np.deg2rad(alt_deg), np.deg2rad(az_deg)
    horizontal = np.cos(alt)
    return np.column_stack((horizontal * np.sin(az), np.sin(alt), horizontal * np.cos(az)))


def map_coordinates(vectors, key, cx, cy, radius, look_alt, look_az):
    east, up, north = vectors.T
    if key == "dome":
        pitch, yaw = math.radians(look_alt), math.radians(look_az)
        sy, cyaw = math.sin(yaw), math.cos(yaw)
        sp, cp = math.sin(pitch), math.cos(pitch)
        ahead = sy * east + cyaw * north
        depth = cp * ahead + sp * up
        x = cx * depth + radius * (cyaw * east - sy * north)
        y = cy * depth - radius * (cp * up - sp * ahead)
        return x, y, depth

    altitude = np.rad2deg(np.arcsin(np.clip(up, -1., 1.)))
    if key == "pano":
        az = (np.rad2deg(np.arctan2(east, north)) + 180.) % 360. - 180.
        return cx + radius * az / 180., cy + radius * (.5 - altitude / 90.), np.ones_like(up)
    zenith_distance = 90. - altitude
    if key == "stereo":
        radial = np.tan(np.deg2rad(np.minimum(zenith_distance, 90.)) / 2)
    elif key == "ortho":
        radial = np.sin(np.deg2rad(zenith_distance))
    elif key == "equidistant":
        radial = zenith_distance / 90.
    else:
        radial = np.sqrt(zenith_distance / 90.)
    radial = np.where(altitude < 0, 1. - altitude / 90., radial)
    norm = np.hypot(east, north)
    scale = np.divide(radius * radial, norm, out=np.zeros_like(radial), where=norm > 0)
    # Circular zenith sky map viewed from inside: East is left, West is right.
    return cx - scale * east, cy - scale * north, np.ones_like(up)


def gl_coordinates(vectors, mvp, w, h):
    # The scalar GL overlay maps a sky sphere of radius 5 through this same matrix.
    matrix = np.asarray(mvp.copyDataTo()).reshape(4, 4)
    clip = vectors @ (5. * matrix[:, :3].T) + matrix[:, 3]
    x, y, z, depth = clip.T
    return .5 * w * (x + depth), .5 * h * (depth - y), depth, z


def _divide(x, y, depth, valid):
    divisor = np.where(valid, depth, 1.)
    return x / divisor, y / divisor, valid


def project_map(vectors, key, cx, cy, radius, look_alt, look_az):
    x, y, depth = map_coordinates(vectors, key, cx, cy, radius, look_alt, look_az)
    return _divide(x, y, depth, depth > 1e-5)


def gl_screen(vectors, mvp, w, h):
    x, y, depth, z = gl_coordinates(vectors, mvp, w, h)
    return _divide(x, y, depth, (z > -depth) & (z < depth))


def sky_line_pen(color, logical_width, style, dpr):
    """Use Qt's antialiased hairline rasterizer for fine astronomical guides.

    Keep the physical dash period and compensate brightness for the thinner stroke.
    A fractional non-cosmetic dashed pen makes Qt tessellate every individual dash.
    """
    width = logical_width * dpr
    ink = QColor(color)
    ink.setAlpha(round(min(255, ink.alpha() * width)))
    pen = QPen(ink, 1.)
    pen.setCosmetic(True)
    if style == Qt.PenStyle.DotLine:
        pen.setDashPattern([width, 2*width])
    elif style == Qt.PenStyle.DashLine:
        pen.setDashPattern([4*width, 2*width])
    return pen


HORIZON_TICKS = horizontal_vectors(np.zeros(72), np.arange(0, 360, 5))


def _equatorial_vectors(ra, dec):
    ra, dec = np.deg2rad(ra), np.deg2rad(dec)
    return np.column_stack((np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)))


def _to_horizontal(vectors, lst, latitude):
    x, y, z = vectors.T
    sidereal, lat = math.radians(15 * lst), math.radians(latitude)
    cs, ss = math.cos(sidereal), math.sin(sidereal)
    cl, sl = math.cos(lat), math.sin(lat)
    meridian = cs * x + ss * y
    return np.column_stack((cs*y - ss*x, cl*meridian + sl*z, cl*z - sl*meridian))


def _join(curves):
    points = np.concatenate(curves)
    offsets = np.cumsum([0, *(len(curve) for curve in curves)])
    starts = np.concatenate([np.arange(a, b-1) for a, b in zip(offsets[:-1], offsets[1:])])
    return points, offsets, starts


@lru_cache(maxsize=1)
def _equatorial_grid():
    dec = np.arange(-80, 81, 4)
    ra = np.arange(0, 361, 4)
    curves = [_equatorial_vectors(np.full_like(dec, angle), dec) for angle in range(0, 360, 30)]
    curves += [_equatorial_vectors(ra, np.full_like(ra, angle)) for angle in (-60,-30,0,30,60)]
    return _join(curves)


@lru_cache(maxsize=4)
def equatorial_grid(lst, latitude):
    points, offsets, starts = _equatorial_grid()
    return _to_horizontal(points, lst, latitude), offsets, starts


GRID_LABELS = [f"{hour}h" for hour in range(0, 24, 2)] + ["-60°", "-30°", "天赤道", "+30°", "+60°"]


@lru_cache(maxsize=2)
def horizon_grid(dome):
    az = np.arange(0, 361, 2 if dome else 3)
    curves = [horizontal_vectors(np.full_like(az, angle), az) for angle in ((30,60) if dome else (0,30,60))]
    if dome:
        alt = np.arange(0, 91, 3)
        curves += [horizontal_vectors(alt, np.full_like(alt, angle)) for angle in range(0, 360, 45)]
    return _join(curves)


def constellation_vectors(chart, lst, latitude):
    lines = chart._const_lines
    cached = getattr(chart, "_const_equatorial", None)
    if cached is None or cached[0] is not lines:
        pairs = np.asarray([edge for group in lines.values() for edge in group], dtype=float).reshape(-1, 2)
        cached = lines, _equatorial_vectors(*pairs.T)
        chart._const_equatorial = cached
        chart._const_horizontal = None
    key = (round(lst, 3), latitude)
    horizontal = chart._const_horizontal
    if horizontal is None or horizontal[0] != key:
        horizontal = key, _to_horizontal(cached[1], lst, latitude)
        chart._const_horizontal = horizontal
    return horizontal[1]


def _clip_segments(coords, starts, w, h, up, seam):
    """Clip homogeneous line segments before perspective division or Qt dash stroking."""
    x, y, depth = coords[:3]
    # Clip just beyond the edge to retain antialiased strokes on the last pixel.
    planes = [x + 2*depth, (w+2)*depth - x, y + 2*depth, (h+2)*depth - y, depth-1e-5]
    if up is not None:
        planes.append(up)
    if len(coords) == 4:
        planes.extend((depth + coords[3], depth - coords[3]))
    # Only boundary-crossing edges need plane intersections. Most edges are
    # wholly outside the camera or can be projected without clipping.
    planes = np.stack(planes)
    outside = planes < 0
    ends = starts + 1
    keep = ~(outside[:, starts] & outside[:, ends]).any(axis=0)
    if seam is not None:
        keep &= np.abs(x[starts] - x[ends]) <= seam
    starts, ends = starts[keep], ends[keep]
    crossing = (outside[:, starts] | outside[:, ends]).any(axis=0)
    begin, end = np.zeros(len(starts)), np.ones(len(starts))
    if crossing.any():
        a, b = planes[:, starts[crossing]], planes[:, ends[crossing]]
        entering, leaving = a < 0, b < 0
        t = np.divide(a, a - b, out=np.zeros_like(a), where=entering | leaving)
        begin[crossing] = np.where(entering, t, 0.).max(axis=0)
        end[crossing] = np.where(leaving, t, 1.).min(axis=0)
        keep = begin <= end
        starts, ends, begin, end = starts[keep], ends[keep], begin[keep], end[keep]

    def at(t):
        a = 1 - t
        d = a * depth[starts] + t * depth[ends]
        return (a*x[starts] + t*x[ends])/d, (a*y[starts] + t*y[ends])/d
    return starts, np.column_stack((*at(begin), *at(end)))


def _path(indices, edges):
    path = QPainterPath()
    previous = -2
    last_x = last_y = 0.
    for index, (x0, y0, x1, y1) in zip(indices.tolist(), edges.tolist()):
        if index != previous+1 or abs(x0-last_x) > 1e-6 or abs(y0-last_y) > 1e-6:
            path.moveTo(x0, y0)
        path.lineTo(x1, y1)
        previous, last_x, last_y = index, x1, y1
    return path


def grid_paths(mesh, coords, w, h, *, equatorial=False, seam=None):
    vectors, offsets, starts = mesh
    up = vectors[:, 1]
    indices, edges = _clip_segments(coords, starts, w, h, up if equatorial else None, seam)
    split = indices.searchsorted(offsets)
    if equatorial:
        x, y, depth = coords[:3]
        visible = (depth > 1e-5) & (x >= 0) & (x < w*depth) & (y >= 0) & (y < h*depth)
        scores = np.where(visible, up, -2.)
    result = []
    for n, (a, b) in enumerate(zip(split[:-1], split[1:])):
        path = _path(indices[a:b], edges[a:b])
        label, point = "", None
        if equatorial:
            i = offsets[n] + np.argmax(scores[offsets[n]:offsets[n+1]])
            if scores[i] > 0.20791169081775934:  # sin(12 degrees)
                label, point = GRID_LABELS[n], QPointF(x[i]/depth[i], y[i]/depth[i])
        result.append((path, label, point))
    return result


def constellation_path(vectors, coords, w, h, seam=None):
    indices, edges = _clip_segments(coords, np.arange(0,len(vectors),2), w, h, vectors[:,1], seam)
    return _path(indices, edges)
