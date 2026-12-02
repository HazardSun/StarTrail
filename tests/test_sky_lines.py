import numpy as np
import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D

from app.api.astronomy_api import radec_to_altaz
from app.widgets import sky_lines as lines
from app.widgets.sky_projection import PROJECTION_KEYS, project


@pytest.mark.parametrize("key", PROJECTION_KEYS)
def test_batched_map_points_match_the_chart(key):
    alt = np.array([-40., 0., 15., 42., 60., 90.])
    az = np.array([360., 179.99, .01, 280., 181., 30.])
    vectors = lines.horizontal_vectors(alt, az)
    x, y, valid = lines.project_map(vectors, key, 540, 380, 475, 28, 160)
    for i, (a, z) in enumerate(zip(alt, az)):
        p = project(key, a, z, 540, 380, 475, look_alt=28, look_az=160)
        assert bool(valid[i]) == (p is not None)
        if p is not None:
            assert (x[i], y[i]) == pytest.approx((p.x(), p.y()), abs=1e-6)


def test_gl_grid_uses_the_same_camera_as_stars():
    matrix = QMatrix4x4()
    matrix.perspective(70., 1.6, .1, 100.)
    matrix.rotate(-55, 1, 0, 0)
    vectors = lines.horizontal_vectors([63, 45, 11, -37, -80], [110, 180, 273, 120, 0])
    x, y, valid = lines.gl_screen(vectors, matrix, 1200, 750)
    for i, vec in enumerate(vectors):
        p = matrix.map(QVector3D(*(vec * 5)))
        assert bool(valid[i]) == (-1 < p.z() < 1)
        if valid[i]:
            assert (x[i], y[i]) == pytest.approx(((1+p.x())*600, (1-p.y())*375), abs=.002)


def test_equatorial_grid_follows_site_and_sidereal_time():
    for lst, latitude in ((16, -44), (1.5, 90), (20, 39)):
        vectors, offsets, _ = lines.equatorial_grid(lst, latitude)
        # Sample declination +20 degrees on the 4h RA meridian.
        idx = offsets[2] + 25
        ref = radec_to_altaz(4, 20, latitude, 0, lst_hours=lst)
        assert np.allclose(vectors[idx], lines.horizontal_vectors([ref.alt_deg], [ref.az_deg])[0])


def test_lines_clip_at_front_viewport_horizon_and_panorama_wrap():
    starts = np.array([0, 2, 4])
    x = np.array([250., 100., -100., 300., 990., 5.])
    y = np.array([150., -150., 80., 100., 0., 200.])
    depth = np.array([1., -1., 1., 1., 1., 1.])
    up = np.array([.5, .25, -.2, .2, -1., -.2])
    idx, edges = lines._clip_segments((x,y,depth), starts, 500, 300, up, None)
    assert idx.tolist() == [0, 2]
    assert np.allclose(edges, [[250,150,502,150], [100,90,300,100]])
    idx, _ = lines._clip_segments((x[4:], y[4:], depth[4:]), np.array([0]), 1000, 300, None, 600)
    assert len(idx) == 0
