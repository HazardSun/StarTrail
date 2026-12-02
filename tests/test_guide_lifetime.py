from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from app.core import background_worker
from app.views import sky_view
from app.widgets.star_chart import StarChart


@pytest.fixture
def pending_guide(monkeypatch):
    app = QApplication.instance() or QApplication([])
    submit = Mock()
    monkeypatch.setattr(background_worker, "run_in_background", submit)
    monkeypatch.setattr(StarChart, "refresh", lambda self: None)
    # Trigger the guide's delayed startup explicitly, without sleeping.
    monkeypatch.setattr(sky_view, "safe_single_shot", lambda *args: None)
    holder = QWidget()
    sidebar = QVBoxLayout(holder)
    view = sky_view.SkyView(sidebar)
    view._guide_delay_elapsed()
    submit.assert_called_once()
    yield view, holder, submit
    app.processEvents()


def test_guide_result_attaches_to_sidebar(pending_guide):
    view, holder, submit = pending_guide
    submit.call_args.kwargs["on_finished"]({"targets": [{"name": "Vega"}]})
    assert holder.layout().itemAt(0).widget() is view._guide_card
    assert view._guide_panel.parentWidget() is view._guide_card.content_layout().parentWidget()


@pytest.mark.parametrize("destroy", ["view", "sidebar"])
@pytest.mark.parametrize("outcome", ["on_finished", "on_error"])
def test_late_guide_result_after_destruction(pending_guide, monkeypatch, destroy, outcome):
    view, holder, submit = pending_guide
    widget = view if destroy == "view" else holder
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)

    retry = Mock()
    monkeypatch.setattr(sky_view, "safe_single_shot", retry)
    result = {"targets": [{"name": "Vega"}]} if outcome == "on_finished" else OSError()
    submit.call_args.kwargs[outcome](result)
    view._guide_delay_elapsed()
    assert view._guide_card is None
    assert not view._guide_loading
    retry.assert_not_called()
    submit.assert_called_once()
