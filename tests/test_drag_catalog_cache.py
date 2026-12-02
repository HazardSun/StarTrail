from types import SimpleNamespace

import pytest

from app.config import config
from app.widgets import sky_catalog_render as render


class CountedList(list):
    iterations = 0

    def __iter__(self):
        self.iterations += 1
        return super().__iter__()


def test_catalog_join_survives_camera_motion_and_rebuilds_for_filters_or_snapshot():
    config.pro_settings.update(dso_min_alt=10, dso_max_mag=15)
    targets = CountedList([
        {"id": "A", "type": "星团", "mag": 4.0},
        {"id": "B", "type": "星系", "mag": 9.5},
        {"id": "C", "type": "星云", "mag": 3.0},
    ])
    positions = CountedList([{"id": "A", "altitude": 20., "azimuth": 180.},
                             {"id": "B", "altitude": 30., "azimuth": 180.},
                             {"id": "C", "altitude": -1., "azimuth": 180.}])
    chart = SimpleNamespace(_dsos=targets, _dso_visibility=positions, _device_config={"mag_limit": 12},
                            _projection="dome", _dome_alt=20, _dome_az=180)
    frame = (250, 200, 180)
    catalog = render.deep_sky(chart)
    drawn = list(render.projected(chart, catalog, 500, 400, frame=frame))
    assert [row[0]["id"] for row, pt in drawn] == ["A", "B"]
    assert drawn[0][1].x() == pytest.approx(250)
    assert drawn[0][1].y() == pytest.approx(200)
    scans = targets.iterations, positions.iterations
    chart._dome_az = 0
    assert render.deep_sky(chart) is catalog
    assert not list(render.projected(chart, catalog, 500, 400, frame=frame))
    assert (targets.iterations, positions.iterations) == scans

    chart._show_dso_cluster = False
    assert [row[0]["id"] for row in render.deep_sky(chart).rows] == ["B"]
    chart._device_config = {"mag_limit": 6}
    assert not render.deep_sky(chart).rows
    chart._dso_visibility = [{"id": "C", "altitude": 60., "azimuth": 15.}]
    assert [row[0]["id"] for row in render.deep_sky(chart).rows] == ["C"]
    chart._dsos = []
    assert not render.deep_sky(chart).rows


def test_star_cache_owns_its_snapshot_and_omits_below_horizon_stars():
    chart = SimpleNamespace(_stars=[{"name": "first", "altitude": 0., "azimuth": 40.},
                                    {"name": "hidden", "altitude": -10., "azimuth": 170.}])
    first = render.stars(chart)
    assert [r["name"] for r in first.rows] == ["first"]
    assert render.stars(chart) is first
    chart._stars = [{"name": "replacement", "altitude": 55., "azimuth": 170.}]
    assert [r["name"] for r in render.stars(chart).rows] == ["replacement"]
