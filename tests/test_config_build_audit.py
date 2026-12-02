import json
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

import build
from app import config as config_module
from app.api import client
from app.core import background_worker


def test_damaged_settings_preserve_valid_fields_and_can_save(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", path)
    path.write_text(json.dumps({
        "save": "old", "is_pro": True, "mode": "professional", "latitude": 10**400,
        "device_index": float("inf"), "utc_offset_minutes": "1e999",
        "pro_settings": {"gl_renderer": "false", "pointing_enabled": "0",
                         "sat_max_mag": {}, "minor_max_mag": "7.5"},
        "city_name": "Perth",
    }), encoding="utf-8-sig")
    cfg = config_module.Config()
    assert cfg.is_pro and cfg.city_name == "Perth"
    assert (cfg.latitude, cfg.device_index, cfg.utc_offset_minutes) == (39.9042, 0, None)
    assert cfg.pro_settings["gl_renderer"] is False
    assert cfg.pro_settings["pointing_enabled"] is False
    assert cfg.pro_settings["sat_max_mag"] == 99
    assert cfg.pro_settings["minor_max_mag"] == 7.5
    cfg.save()
    assert "save" not in json.loads(path.read_text(encoding="utf-8"))


def test_two_instances_keep_unrelated_edits_and_a_coherent_site(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    first, second = config_module.Config(), config_module.Config()
    first.city_name, first.latitude, first.longitude, first.utc_offset_minutes = "伦敦", 51.5, 0, 0
    first.pro_settings["observation_location"] = {"city": "伦敦"}
    first.api_keys["nasa"] = "example"
    first.save()
    second.pro_settings["night_vision"] = True
    second.save()
    restored = config_module.Config()
    assert restored.city_name == "伦敦" and restored.utc_offset_minutes == 0
    assert restored.api_keys["nasa"] == "example" and restored.pro_settings["night_vision"]
    # The new site shares Beijing's original latitude and offset in this instance.
    second.city_name, second.longitude = "另一站点", 121.
    second.save()
    restored = config_module.Config()
    assert (restored.city_name, restored.latitude, restored.longitude, restored.utc_offset_minutes) == (
        "另一站点", 39.9042, 121., 480)
    assert "observation_location" not in restored.pro_settings


def test_close_session_releases_all_connection_pools(monkeypatch):
    sessions = [Mock() for _ in range(3)]
    for key, obj in zip(("_SESSION", "_DIRECT_SESSION", "_WIKI_SESSION"), sessions):
        monkeypatch.setattr(client, key, obj)
    client.close_session()
    client.close_session()
    for obj in sessions:
        obj.close.assert_called_once()


def test_cache_separates_queries_and_response_languages(monkeypatch):
    fetch = Mock(side_effect=["first", "second", "third"])
    monkeypatch.setattr(client, "_request_get", fetch)
    monkeypatch.setattr(client, "_CACHE", client.collections.OrderedDict())
    url = "https://example.test/search"
    assert client.cached_get(url, {"a": "b&c=d"}) == "first"
    assert client.cached_get(url, {"a": "b", "c": "d"}) == "second"
    assert client.cached_get(url, {"c": "d", "a": "b"}) == "second"
    assert client.cached_get(url, {"a": "b&c=d"}, headers={"Accept-Language": "zh"}) == "third"
    assert fetch.call_count == 3


def test_downgrade_requires_public_endpoint_and_public_parameters():
    public = "https://celestrak.org/observations"
    assert client._may_fallback_http(public + "?format=json")
    assert not client._may_fallback_http(public + "?api_key=fixture")
    assert not client._may_fallback_http(public, headers={"X-Api-Key": "fixture"})
    assert not client._may_fallback_http("https://example:fixture@celestrak.org/observations")


def test_cleared_background_tasks_release_callbacks(monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    pending = []
    monkeypatch.setattr(background_worker.QThreadPool, "start", lambda pool, task: pending.append(task))
    result = Mock()
    background_worker.run_in_background(lambda: 42, on_finished=result)
    assert background_worker.cancel_all()
    assert not background_worker._ALIVE
    app.processEvents()
    result.assert_not_called()


@pytest.fixture
def release(tmp_path):
    for name in ("data/models/denoiser.onnx", "data/dso_catalog.json", "data/hyg_stars.json",
                 "data/minor_bodies.json", "data/constellations.json", "de421.bsp"):
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.touch()
    dist = tmp_path / "dist" / "StarTrail"
    dist.mkdir(parents=True)
    (dist / "StarTrail.exe").write_bytes(b"previous release")
    (tmp_path / build.ZIP_NAME).write_bytes(b"previous zip")
    (tmp_path / "__pycache__").mkdir()
    return tmp_path


@pytest.mark.parametrize("failure", ["compiler", pytest.param("location", marks=pytest.mark.skipif(
    sys.platform != "win32", reason="Windows location backend")), "archive", "publish", None])
def test_build_preserves_previous_release_on_failure(release, monkeypatch, failure):
    def compile_bundle(cmd, **kw):
        if cmd[-1] in ("--check-location-backend", "--check-equipment-backend", "--check-observing-backend",
                       "--check-enhancement-backend"):
            assert Path(cmd[0]).is_file() and kw["check"]
            if failure == "location":
                raise subprocess.CalledProcessError(1, cmd)
            return
        if failure == "compiler":
            raise subprocess.CalledProcessError(1, cmd)
        bundle = Path(cmd[cmd.index("--distpath") + 1]) / "StarTrail"
        (bundle / "_internal").mkdir(parents=True)
        (bundle / "StarTrail.exe").write_bytes(b"new release")

    monkeypatch.setattr(build.subprocess, "run", compile_bundle)
    monkeypatch.setattr(build, "prepare_openssl", lambda path: None)
    if failure == "archive":
        monkeypatch.setattr(build.shutil, "make_archive", Mock(side_effect=OSError("disk full")))
    if failure == "publish":
        monkeypatch.setattr(build.os, "replace", Mock(side_effect=PermissionError("zip busy")))
    app = release / "dist" / "StarTrail" / "StarTrail.exe"
    zip_path = release / build.ZIP_NAME
    if failure:
        with pytest.raises((OSError, subprocess.CalledProcessError)):
            build.build(release)
        assert app.read_bytes() == b"previous release"
        assert zip_path.read_bytes() == b"previous zip"
    else:
        build.build(release)
        assert app.read_bytes() == b"new release"
        with zipfile.ZipFile(zip_path) as archive:
            assert archive.read("StarTrail.exe") == b"new release"
    assert (release / "__pycache__").is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL layout")
def test_openssl_handles_actual_names_and_preserves_conflicts(tmp_path, monkeypatch):
    bindepend = pytest.importorskip("PyInstaller.depend.bindepend")
    source = tmp_path / "libssl-3.dll"
    source.write_bytes(b"Python library")
    internal = tmp_path / "_internal"
    internal.mkdir()
    qt = internal / "libssl-3-x64.dll"
    qt.write_bytes(b"Qt library")
    monkeypatch.setattr(bindepend, "get_imports", lambda *a, **k: {(source.name, str(source))})
    build.prepare_openssl(internal)
    target = internal / source.name
    assert target.read_bytes() == source.read_bytes()
    assert qt.read_bytes() == b"Qt library"
    target.write_bytes(b"conflict")
    with pytest.raises(RuntimeError, match="Conflicting"):
        build.prepare_openssl(internal)
    assert target.read_bytes() == b"conflict"
