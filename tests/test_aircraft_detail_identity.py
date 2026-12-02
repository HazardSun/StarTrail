import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QLabel
from shiboken6 import isValid

from app.widgets import body_detail_panel as details


@pytest.fixture
def services(monkeypatch):
    app = QApplication.instance() or QApplication([])
    registry, wiki = [], []
    monkeypatch.setattr(details, "request_aircraft_identity",
                        lambda icao, callback: registry.append((icao, callback)))
    monkeypatch.setattr(details, "run_in_background",
                        lambda fn, **callbacks: wiki.append(callbacks["on_finished"]))
    return app, registry, wiki


def card_texts(panel):
    return [label.text() for label in panel._ac_block.findChildren(QLabel)]


def test_airframe_data_reaches_open_panel_before_wiki(services):
    app, registry, wiki = services
    body = {"type": "aircraft", "callsign": "CCA123", "icao": "780abc", "name": "CCA123"}
    panel = details.BodyDetailPanel(body)
    assert registry[0][0] == body["icao"] and not wiki
    assert "正在查询…" in card_texts(panel)
    assert panel._open_btn.isHidden() and panel._search_term() == ""
    registry[0][1]({"identity_status": "ok", "aircraft_model": "Airbus A321-271NX",
                     "aircraft_type": "A21N", "registration": "B-TEST",
                     "identity_source": "Aircraft register"})
    assert {"Airbus A321-271NX", "A21N", "B-TEST", "Aircraft register"} <= set(card_texts(panel))
    assert "aircraft_model" not in body
    assert panel._fr24[1].endswith("/data/aircraft/b-test")
    assert panel._search_term() == "Airbus A321-271NX" and len(wiki) == 1
    wiki[0]({"ok": False, "reason": "network"})
    assert panel._open_btn.isEnabled() and "Airbus A321-271NX" in card_texts(panel)
    panel.close()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(panel)


@pytest.mark.parametrize(("status", "message"), [
    ("not_found", "暂无机型记录"), ("unavailable", "机型资料暂时不可用"),
])
def test_missing_registration_does_not_search_callsign(services, status, message, monkeypatch):
    app, registry, wiki = services
    body = {"type": "aircraft", "callsign": "CCA123", "icao": "780abc", "name": "CCA123"}
    first = details.BodyDetailPanel(body)
    first.reject()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    second = details.BodyDetailPanel(body)
    registry[0][1]({"identity_status": "ok", "aircraft_model": "obsolete"})
    registry[1][1]({"identity_status": status})
    assert message in card_texts(second) and "obsolete" not in card_texts(second)
    assert not wiki and second._open_btn.isHidden()
    monkeypatch.setattr(details.webbrowser, "open", lambda *_: pytest.fail("unexpected callsign search"))
    second._open_page()


def test_old_wiki_lookup_cannot_replace_updated_airframe(services):
    _, registry, wiki = services
    panel = details.BodyDetailPanel({"type": "aircraft", "icao": "abcdef", "aircraft_type": "A320"})
    assert "空客 A320" in card_texts(panel) and len(wiki) == 1
    registry[0][1]({"identity_status": "ok", "aircraft_type": "B738", "aircraft_model": "737-800"})
    assert len(wiki) == 2
    wiki[1]({"ok": True, "extract": "737", "page_url": "https://en.wikipedia.org/wiki/Boeing_737"})
    wiki[0]({"ok": True, "extract": "A320"})
    assert panel._extract.text() == "737"
    assert {"737-800", "B738"} <= set(card_texts(panel))
