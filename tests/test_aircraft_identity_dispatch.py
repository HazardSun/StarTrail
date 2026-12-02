from unittest.mock import Mock

from PySide6.QtWidgets import QApplication

from app.widgets import aircraft_identity as identity


def test_card_and_dialog_share_the_request_and_receive_separate_records(monkeypatch):
    app = QApplication.instance() or QApplication([])
    submit = Mock()
    monkeypatch.setattr(identity, "run_identity_background", submit)
    card, dialog = Mock(), Mock()
    identity.request_aircraft_identity(" 7807b6 ", card)
    identity.request_aircraft_identity("7807B6", dialog)
    submit.assert_called_once()
    assert submit.call_args.kwargs["args"] == ("7807B6",)
    submit.call_args.kwargs["on_finished"]({"aircraft_type": "E190", "identity_status": "ok"})
    card_data, dialog_data = card.call_args.args[0], dialog.call_args.args[0]
    assert card_data == dialog_data and card_data is not dialog_data
    assert dialog_data["aircraft_type"] == "E190"

    identity.request_aircraft_identity("7807B6", card)
    assert submit.call_count == 2
    submit.call_args.kwargs["on_error"](TimeoutError())
    assert card.call_args.args[0] == {"identity_status": "unavailable"}
    assert not app._aircraft_identity_requests


def test_model_display_falls_back_to_verified_type_or_lookup_state():
    assert identity.aircraft_model_text({"model": "未知", "aircraft_type": "b738"},
                                        include_code=True) == "波音 737-800（B738）"
    assert identity.aircraft_model_text({"aircraft_type": "TEST"}) == "TEST"
    assert identity.aircraft_model_text({"aircraft_type": "ZZZZ", "model": "N/A",
                                         "identity_status": "loading"}) == "正在查询…"
