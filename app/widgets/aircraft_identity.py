"""Share an in-flight airframe lookup between the sky card and the details dialog."""
import traceback

from PySide6.QtWidgets import QApplication

from app.api import adsb_api
from app.core.background_worker import run_identity_background
from app.core.shutdown import is_shutting_down


def _known(value):
    text = value.strip() if isinstance(value, str) else ""
    return "" if text.upper() in {"-", "--", "----", "N/A", "UNKNOWN", "NULL", "NONE", "未知"} else text


def aircraft_model_text(record, *, include_code=False):
    """Present the reported airframe model, its ICAO designator, or the lookup state."""
    code = _known(record.get("aircraft_type")).upper()
    if code == "ZZZZ":
        code = ""
    name = (_known(record.get("aircraft_model")) or _known(record.get("model"))
            or adsb_api.ICAO_TYPE_NAMES.get(code, ""))
    if name and code and include_code and name.upper() != code:
        return f"{name}（{code}）"
    if name or code:
        return name or code
    return {"loading": "正在查询…", "unavailable": "机型资料暂时不可用"}.get(
        record.get("identity_status"), "暂无机型记录")


def request_aircraft_identity(icao, callback):
    """Request from the GUI thread. Each subscriber gets its own result on that thread."""
    app = QApplication.instance()
    if app is None or is_shutting_down():
        return
    pending = getattr(app, "_aircraft_identity_requests", None)
    if pending is None:
        app._aircraft_identity_requests = pending = {}
        app.aboutToQuit.connect(pending.clear)
    key = str(icao or "").strip().upper()
    if key in pending:
        pending[key].append(callback)
        return
    pending[key] = [callback]

    def deliver(result):
        for subscriber in pending.pop(key, ()):
            try:
                subscriber(dict(result))
            except Exception:
                traceback.print_exc()

    run_identity_background(adsb_api.lookup_aircraft_identity, args=(key,), on_finished=deliver,
                            on_error=lambda _: deliver({"identity_status": "unavailable"}))
