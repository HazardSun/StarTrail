"""Geometry and metadata shared by the sky renderers across camera movement."""
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPen

from app.api.astronomy_api import dso_category
from app.config import config
from app.widgets.sky_lines import gl_screen, horizontal_vectors, project_map


@dataclass
class Catalog:
    source: list
    rows: list
    vectors: np.ndarray
    visibility: list | None = None
    filters: tuple = ()
    magnitudes: np.ndarray | None = None
    dot_styles: tuple = ()
    dot_style_ids: np.ndarray | None = None


def stars(chart):
    cache = getattr(chart, "_star_catalog", None)
    if cache is None or cache.source is not chart._stars:
        rows = [s for s in chart._stars if s.get("altitude", -90) >= 0]
        vectors = horizontal_vectors([s["altitude"] for s in rows], [s.get("azimuth", 0) for s in rows])
        cache = chart._star_catalog = Catalog(chart._stars, rows, vectors)
    return cache


def deep_sky(chart):
    cutoff = min(chart._device_config["mag_limit"], config.pro_settings.get("dso_max_mag", 99))
    min_alt = config.pro_settings.get("dso_min_alt", 0)
    show_other = getattr(
        chart, "_show_dso_other",
        any(getattr(chart, f"_show_dso_{c}", True) for c in ("nebula", "cluster", "galaxy")),
    )
    categories = tuple(
        c for c in ("nebula", "cluster", "galaxy")
        if getattr(chart, f"_show_dso_{c}", True)
    ) + (("other",) if show_other else ())
    filters = cutoff, min_alt, categories
    cache = getattr(chart, "_dso_catalog", None)
    if (cache is not None and cache.source is chart._dsos
            and cache.visibility is chart._dso_visibility and cache.filters == filters):
        return cache

    positions = {v["id"]: v for v in chart._dso_visibility if "id" in v}
    rows = []
    for obj in chart._dsos:
        if not isinstance(obj, dict) or obj.get("mag", 99) > cutoff:
            continue
        pos = positions.get(obj.get("id"))
        if not pos or pos.get("azimuth") is None:
            continue
        alt = pos.get("altitude")
        if alt is None or alt <= 0 or alt < min_alt:
            continue
        obj_type = obj.get("type", "")
        category = dso_category(obj_type)
        if category not in categories:
            continue
        hit = dict(obj, type="dso", obj_type=obj_type, altitude=alt, azimuth=pos["azimuth"],
                   altitude_str=alt, mag=obj.get("mag", 99))
        brightness = max(0., min(1., (12. - hit["mag"]) / 8.))
        rows.append((hit, category, brightness))
    rows.sort(key=lambda r: (r[0]["mag"], -r[0]["altitude"]))
    vectors = horizontal_vectors([r[0]["altitude"] for r in rows], [r[0]["azimuth"] for r in rows])
    magnitudes = np.asarray([r[0]["mag"] for r in rows])
    styles = {}
    style_ids = []
    for _, category, brightness in rows:
        style = category, round(35 + brightness * 60), 2 + round(brightness * 2)
        style_ids.append(styles.setdefault(style, len(styles)))
    cache = chart._dso_catalog = Catalog(chart._dsos, rows, vectors, chart._dso_visibility, filters,
                                          magnitudes, tuple(styles), np.asarray(style_ids, dtype=np.int32))
    return cache


@dataclass
class ProjectedPoints:
    catalog: Catalog
    indices: np.ndarray
    x: np.ndarray
    y: np.ndarray

    def labeled(self, count=None):
        # Only construct Qt objects for the markers drawn one at a time.
        return ((self.catalog.rows[i], QPointF(px, py)) for i, px, py in
                zip(self.indices[:count].tolist(), self.x[:count].tolist(), self.y[:count].tolist()))

    def __iter__(self):
        return self.labeled()


def projected(chart, catalog, w, h, *, frame=None, limit=None):
    if frame is None:
        x, y, valid = gl_screen(catalog.vectors, chart._proj * chart._view, w, h)
    else:
        x, y, valid = project_map(catalog.vectors, chart._projection, *frame, chart._dome_alt, chart._dome_az)
    indices = np.flatnonzero(valid & (x > 0) & (x < w) & (y > 0) & (y < h))
    if frame is None and catalog.magnitudes is not None:
        # Preserve the GL overlay's on-screen tie breaker among equal magnitudes.
        indices = indices[np.lexsort((-y[indices], catalog.magnitudes[indices]))]
    if limit is not None:
        indices = indices[:limit]
    return ProjectedPoints(catalog, indices, x[indices], y[indices])


@lru_cache(maxsize=512)
def dot_pen(color, alpha, radius):
    tint = QColor(color)
    tint.setAlpha(alpha)
    return QPen(tint, 2 * radius, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)


def paint_dso_dots(painter, visible, labeled_count, hits, colors, hit_name):
    indices = visible.indices[labeled_count:]
    if not len(indices):
        return
    x, y = visible.x[labeled_count:], visible.y[labeled_count:]
    table = visible.catalog
    for i, px, py in zip(indices.tolist(), x.tolist(), y.tolist()):
        record = table.rows[i][0]
        hits.append(dict(record, name=hit_name(record), sx=px, sy=py))

    ids = table.dot_style_ids[indices]
    order = np.argsort(ids, kind="stable")
    starts = np.r_[0, np.flatnonzero(np.diff(ids[order])) + 1]
    ends = np.r_[starts[1:], len(order)]
    grouped_x, grouped_y = x[order], y[order]
    # Draw groups in the same order as their first visible object, preserving
    # the blending order where two categories overlap.
    for group in np.argsort(order[starts]):
        a, b = starts[group], ends[group]
        category, alpha, radius = table.dot_styles[ids[order[a]]]
        painter.setPen(dot_pen(colors[category], alpha, radius))
        painter.drawPointsNp(grouped_x[a:b], grouped_y[a:b])
