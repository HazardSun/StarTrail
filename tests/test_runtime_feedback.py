from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from app.api import system_monitor, wiki_api


def test_hud_keeps_only_one_hardware_probe_in_flight(monkeypatch):
    from app.widgets import hud_panel

    app = QApplication.instance() or QApplication([])
    jobs = []
    monkeypatch.setattr(hud_panel, "run_in_background", lambda fn, **callbacks: jobs.append((fn, callbacks)))
    monkeypatch.setattr(hud_panel, "get_vulkan_info", Mock(return_value={"available": True, "version": "1.3"}))
    monkeypatch.setattr(hud_panel, "get_gpu_info", lambda: None)
    widget = hud_panel.HudPanel()
    assert not widget._timer.isActive()
    for _ in range(15):
        widget._refresh()
    assert len(jobs) == 1
    hud_panel.get_vulkan_info.assert_not_called()
    fn, callbacks = jobs.pop()
    callbacks["on_finished"](fn())
    widget._refresh()
    assert "1.3" in widget._lines[3].text() and len(jobs) == 1
    widget.close()


def test_multi_gpu_csv_keeps_adapter_and_metrics_together(monkeypatch):
    monkeypatch.setattr(system_monitor.subprocess, "check_output", lambda *a, **kw:
        "GPU A, 11, 256, 4096\nGPU B, 94, 1024, 8192")
    info = system_monitor._query_nvidia_gpu()
    assert (info["name"], info["util"], info["mem_total"]) == ("GPU A", 11, 4096)


def test_gpu_utilization_combines_processes_only_on_the_same_physical_engine():
    from app.api.windows_gpu import busiest_engine
    prefix = "luid_0x00000000_0x00000"
    samples = [
        (f"pid_7_{prefix}001_phys_0_eng_0_engtype_3D", 32),
        (f"pid_8_{prefix}001_phys_0_eng_0_engtype_3D", 29),
        (f"pid_7_{prefix}001_phys_0_eng_1_engtype_Copy", 47),
        (f"pid_8_{prefix}002_phys_0_eng_0_engtype_3D", 68),
    ]
    assert busiest_engine(samples[:3]) == (1, 61)
    assert busiest_engine(samples) == (2, 68)
    assert busiest_engine([(samples[0][0], 0)]) == (1, 0)
    assert busiest_engine([]) is None


@pytest.mark.parametrize("status", [429, 503])
def test_article_outage_is_not_a_missing_object(monkeypatch, status):
    get = Mock(return_value={"error": "http_error", "code": status})
    monkeypatch.setattr(wiki_api, "cached_get", get)
    monkeypatch.setattr(wiki_api, "get_wiki_session", lambda: None)
    result = wiki_api.fetch_wiki_summary({"type":"moon", "name":"月亮"})
    assert result["reason"] == "network" and get.call_count == 1


def test_detail_image_prefers_preview_and_limits_stream(monkeypatch):
    result = wiki_api._build_ok({"extract":"正文", "thumbnail":{"source":"preview"},
                                 "originalimage":{"source":"full"}}, "zh", "M31")
    assert result["image_url"] == "preview"
    from unittest.mock import MagicMock
    response = MagicMock(status_code=200, headers={})
    response.__enter__.return_value = response
    session = Mock()
    session.get.return_value = response
    monkeypatch.setattr(wiki_api, "get_wiki_session", lambda: session)
    response.iter_content.return_value = [b"image"]
    assert wiki_api.fetch_image_bytes("preview") == b"image"
    response.iter_content.return_value = [bytes(1024*1024)] * 9
    assert wiki_api.fetch_image_bytes("full") is None
    assert response.__exit__.call_count == 2
