"""Moving-target handoff and mount-side ephemeris tests. All hardware calls are simulated."""
import threading
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from astropy import units as u
from astropy.coordinates import FK5, SkyCoord
from astropy.time import Time
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from app.api import observing_catalog
from app.api.alpaca_mount import AlpacaMount, MountError
from app.config import config
from app.main_window import MainWindow


@pytest.mark.parametrize("edited", ["ra", "dec"])
def test_workbench_equipment_camera_and_manual_handoff(monkeypatch, edited):
    from app.views import observing_view
    qt = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.nav_buttons["observing"].click()
    workbench = window.stacked.currentWidget()
    target = {"id":"minor:1", "name":"Ceres", "ra_deg":115.5, "dec_deg":25.0,
              "ephemeris_key":"horizons:1;"}
    workbench.finder.target = target
    instant = datetime(2026,11,23,6,tzinfo=timezone.utc)
    monkeypatch.setattr(observing_view,"site_now",lambda:instant)
    position = observing_catalog.target_position(target,instant)
    assert position
    workbench.tabs.setCurrentIndex(0)
    send = next(b for b in workbench.tabs.currentWidget().findChildren(QPushButton)
                if b.text() == "交给器材")
    equipment = window._get_or_create_view("equipment")
    reference = Mock()
    reference.marks.side_effect = lambda objects: list(objects)
    equipment.image = reference
    equipment._camera = {}
    send.click()
    assert window.stacked.currentWidget() is equipment
    assert equipment._ephemeris_key == target["ephemeris_key"]
    mark = equipment._camera["target"][0]
    assert mark[0] == "Ceres" and mark[1:] == pytest.approx(position[:2],abs=1e-6)
    mount = Mock()
    equipment.mount = mount
    monkeypatch.setattr(equipment,"_job",lambda action, done, failed:done(action()))
    monkeypatch.setattr(QMessageBox,"question",lambda *args: QMessageBox.StandardButton.Yes)
    equipment.go.setEnabled(True)
    equipment.go.click()
    mount.slew.assert_called_once()
    assert mount.slew.call_args.kwargs == {"ephemeris_key":"horizons:1;"}

    spin = getattr(equipment,edited)
    spin.setValue(spin.value()+0.125)
    assert equipment._ephemeris_key is None
    assert equipment._camera["target"] == [("Ceres",equipment.ra.value(),equipment.dec.value())]
    equipment.go.setEnabled(True)
    equipment.go.click()
    assert mount.slew.call_args.kwargs == {"ephemeris_key":None}
    assert mount.slew.call_args.args[:2] == (equipment.ra.value(), equipment.dec.value())
    equipment._camera = equipment.mount = None
    window.close()
    assert qt is not None


@pytest.fixture
def simulated_mount(monkeypatch):
    mount = AlpacaMount("http://127.0.0.1:11111",0)
    writes = []
    values = dict(canslewasync=True, atpark=False, slewing=False, tracking=True,
                  sitelatitude=51.4779, sitelongitude=0.0, equatorialsystem=2)
    def driver_call(method, member, **fields):
        if method == "GET":
            return values[member]
        writes.append((member,fields))
    monkeypatch.setattr(mount,"call",driver_call)
    # The application's saved site deliberately disagrees with the simulated mount.
    monkeypatch.setattr(config,"latitude",-33.8688)
    monkeypatch.setattr(config,"longitude",151.2093)
    return mount,writes


def test_driver_resolves_fresh_moving_direction_at_its_site_and_submission_time(monkeypatch, simulated_mount):
    mount,writes = simulated_mount
    instant = datetime(2026,11,23,6,tzinfo=timezone.utc)
    monkeypatch.setattr(Time,"now",classmethod(lambda cls:Time(instant)))
    key = {"ephemeris_key":"horizons:1;"}
    resolve = observing_catalog.target_position
    ra,dec,alt,_ = resolve(key,instant,51.4779,0.)
    assert alt > 30
    watched = Mock(wraps=resolve)
    monkeypatch.setattr(observing_catalog,"target_position",watched)
    # A preview from another time was deliberately left at a different sky position.
    mount.slew(11.,-10.,threading.Event(),ephemeris_key=key["ephemeris_key"])
    watched.assert_called_once_with(key,instant,51.4779,0.)
    assert len(writes) == 1 and writes[0][0] == "slewtocoordinatesasync"
    expected = SkyCoord(ra*u.deg,dec*u.deg,frame="icrs").transform_to(FK5(equinox="J2000"))
    assert writes[0][1]["RightAscension"] == pytest.approx(expected.ra.hour)
    assert writes[0][1]["Declination"] == pytest.approx(expected.dec.deg)


@pytest.mark.parametrize("key,when,reason",[
    ("horizons:1;",datetime(2024,11,23,12,tzinfo=timezone.utc),"无可用的站心星历"),
    ("sun",datetime(2026,11,23,12,tzinfo=timezone.utc),"距离太阳不足"),
])
def test_missing_ephemeris_or_near_sun_never_submits_motion(simulated_mount,monkeypatch,key,when,reason):
    mount,writes = simulated_mount
    monkeypatch.setattr(Time,"now",classmethod(lambda cls:Time(when)))
    with pytest.raises(MountError,match=reason):
        mount.slew(120.,25.,threading.Event(),ephemeris_key=key)
    assert writes == []
