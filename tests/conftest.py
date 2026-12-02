import copy
import os
from pathlib import Path
import tempfile

import pytest


_ROOT = Path(__file__).resolve().parents[1]
_SANDBOX = _ROOT / ".test-runtime"
_SANDBOX.mkdir(exist_ok=True)
_SESSION = Path(tempfile.mkdtemp(prefix="pytest-", dir=_SANDBOX))
_ENV = {key: os.environ.get(key) for key in (
    "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
    "QT_QPA_PLATFORM", "PYTHONDONTWRITEBYTECODE",
)}
for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
    os.environ[key] = str(_SESSION)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
tempfile.tempdir = str(_SESSION)


def pytest_configure(config):
    config.option.basetemp = str(_SESSION / "tmp")


@pytest.fixture(autouse=True)
def isolated_app_state(monkeypatch):
    import requests
    from app.config import config
    from app.core.shutdown import set_shutting_down
    from app.api import system_monitor

    def deny_network(*args, **kwargs):
        raise requests.ConnectionError("Network disabled in offline tests")

    monkeypatch.setattr(requests.sessions.Session, "request", deny_network)
    monkeypatch.setattr(system_monitor, "get_gpu_info", lambda: None)
    monkeypatch.setattr(system_monitor, "get_vulkan_info", lambda: {
        "available": False, "devices": [], "version": None,
    })
    before = {k: copy.deepcopy(v) for k, v in vars(config).items()
              if not k.startswith("_") and not callable(v)}
    config.mode = "beginner"
    config.device_index = 0
    config.latitude, config.longitude = 39.9042, 116.4074
    config.utc_offset_minutes = 480
    config.api_keys = {"nasa": "", "openweather": ""}
    config.pro_settings.update(gl_renderer=False, sky_projection="zenith",
                               pointing_enabled=False)
    set_shutting_down(False)
    yield
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication
    from app.core.background_worker import _IDENTITY_POOL, _SCENE_POOL
    from PySide6.QtCore import QThreadPool

    app = QApplication.instance()
    if app:
        set_shutting_down(True)
        for window in app.topLevelWidgets():
            for timer in window.findChildren(QTimer):
                timer.stop()
            window.hide()
            window.deleteLater()
        QThreadPool.globalInstance().waitForDone(10000)
        _SCENE_POOL.waitForDone(10000)
        _IDENTITY_POOL.waitForDone(10000)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    for key, value in before.items():
        setattr(config, key, value)
    set_shutting_down(False)


def pytest_unconfigure(config):
    for key, value in _ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    tempfile.tempdir = None
