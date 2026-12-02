"""Shared interaction/state layer for the 2D and GL renderers (E14, stage 2).

The two renderers still own their painting code, but layer visibility,
device selection, camera FOV, hover hit testing, double-click
details and refresh cadence are identical.  Keeping them here prevents the
two backends from drifting apart again.
"""
from __future__ import annotations

import time
from collections import deque
from PySide6.QtCore import QTimer, Signal
from shiboken6 import isValid

from app.api.astronomy_api import DEVICE_CONFIGS, dso_category
from app.config import config
from app.core.time_utils import site_now
from app.widgets.aircraft_identity import request_aircraft_identity

HOVER_RADIUS = 12


def _target_key(hit):
    kind = hit.get("type")
    for field in ("id", "norad", "hip"):
        if hit.get(field):
            return kind, field, hit[field]
    if kind == "star" and "ra" in hit and "dec" in hit:
        return kind, hit.get("name"), hit["ra"], hit["dec"]
    if kind in ("sun", "moon"):
        return (kind,)
    return (kind, hit["name"]) if hit.get("name") else None


def _with_selected_identity(row, selected):
    """Keep an airframe's resolved identity across fresh position samples."""
    merged = dict(row)
    for key in ("aircraft_model", "model", "aircraft_type", "registration", "operator",
                "registered_owner", "year", "serial", "identity_source", "identity_status"):
        if selected.get(key) and not merged.get(key):
            merged[key] = selected[key]
    return merged


class SkyChartMixin:
    scene_ready = Signal()

    def record_swap(self):
        if getattr(self, "_frame_drawn", False):
            self._frame_drawn = False
            self.record_frame()

    def record_frame(self):
        now = time.perf_counter()
        if not hasattr(self, "_frame_times"):
            self._frame_times = deque()
        frames = self._frame_times
        frames.append(now)
        while frames and frames[0] < now - 1:
            frames.popleft()

    def recent_fps(self):
        frames = getattr(self, "_frame_times", ())
        if len(frames) < 2 or time.perf_counter() - frames[-1] > 1:
            return 0.0
        elapsed = frames[-1] - frames[0]
        return (len(frames) - 1) / elapsed if elapsed > 0 else 0.0

    def accepts_updates(self):
        return isValid(self) and not self._retired

    def retire(self):
        self._retired = True
        self._refresh_pending = False
        self._refresh_generation += 1
        for timer in self.findChildren(QTimer):
            timer.stop()
        self.hide()

    # ── refresh cadence ────────────────────────────────────────────────
    def _scene_key(self):
        return (config.latitude, config.longitude, config.city_name, config.utc_offset_minutes,
                self._device_index, self._device_config["mag_limit"], config.is_pro,
                getattr(self, "_projection", "") == "dome", getattr(self, "_sim_dt", None))

    def ensure_fresh(self):
        """Reuse an equivalent request during startup or a brief return to the sky."""
        self._sync_live_context()
        key = self._scene_key()
        if self._refresh_inflight and key == getattr(self, "_active_scene_key", None):
            return
        if (key == getattr(self, "_applied_scene_key", None) and not self._refresh_inflight
                and time.monotonic() - self._last_scene_update < 60):
            if hasattr(self, "invalidate_static_cache"):
                self.invalidate_static_cache()
            self.update()
            return
        self.refresh()

    def _live_key(self):
        if not config.is_pro or getattr(self, "_sim_dt", None) is not None:
            return None
        return (config.latitude, config.longitude, config.pro_settings.get("show_iss_track", True))

    def _sync_live_context(self):
        key = self._live_key()
        previous = getattr(self, "_live_context", key)
        self._live_context = key
        if previous != key:
            self._pending_network = None
            self._scene.apply_network([], [])
            self._scene.apply_network_to(self)
            self._aircraft_warnings = []
            if self._selected_obj and self._selected_obj.get("type") in ("aircraft", "satellite"):
                self._selected_obj = None
            if key is not None:
                self._refresh_network()

    def _refresh_network(self):
        from app.core.background_worker import run_in_background

        key = self._live_key()
        if (key is None or not self.accepts_updates()
                or getattr(self, "_pending_network", None) is not None):
            return
        token = self._pending_network = object()
        dt = site_now()

        def finish(result=None):
            if self.accepts_updates() and self._pending_network is token:
                self._pending_network = None
                if result is not None and key == self._live_key():
                    self._on_network_done(result)

        run_in_background(lambda: self._scene.compute_network(dt, include_aircraft=key[2]),
                          on_finished=finish, on_error=lambda _: finish())

    @staticmethod
    def _refresh_interval_ms():
        return 60000 if config.pro_settings.get("auto_refresh", False) else 600000

    def apply_refresh_interval(self):
        try:
            self._refresh_timer.start(self._refresh_interval_ms())
        except Exception:
            pass

    # ── layer/device/camera state ──────────────────────────────────────
    def set_show(self, key, value):
        setattr(self, f"_show_{key}", value)
        if hasattr(self, "invalidate_static_cache"):
            self.invalidate_static_cache()
        self.update()

    def set_device(self, index):
        self._device_index = index
        self._device_config = DEVICE_CONFIGS[index]
        self.refresh()

    def set_camera_fov(self, params):
        self._camera_fov = params
        self.update()

    def dso_layer_enabled(self):
        return (self._show_dso and config.pro_settings.get("show_dso", True)
                and (config.is_pro or getattr(self, "_projection", None) == "dome"))

    def dso_matches_filters(self, obj, visibility):
        if not self.dso_layer_enabled():
            return False
        category = dso_category(obj.get("type", ""))
        if category == "other":
            show_cat = getattr(
                self, "_show_dso_other",
                any(getattr(self, f"_show_dso_{c}", True) for c in ("nebula", "cluster", "galaxy")),
            )
        else:
            show_cat = getattr(self, f"_show_dso_{category}", True)
        if not show_cat or not visibility:
            return False
        cutoff = min(self._device_config["mag_limit"], config.pro_settings.get("dso_max_mag", 99))
        altitude = visibility.get("altitude", -90)
        return (obj.get("mag", 99) <= cutoff and altitude > 0
                and altitude >= config.pro_settings.get("dso_min_alt", 0))

    # ── hit testing / details ──────────────────────────────────────────
    def _hit_items(self):
        return []

    def _hit_test(self, pos):
        best = None
        best_dist = HOVER_RADIUS * 2
        x, y = pos.x(), pos.y()
        for item in self._hit_items():
            d = abs(item["sx"] - x) + abs(item["sy"] - y)
            if d < best_dist:
                best_dist = d
                best = item
        return best

    def _toggle_selection(self, hit):
        previous = self._selected_obj
        if not hit:
            self._selected_obj = None
            return
        if hit.get("type") != "aircraft":
            key = _target_key(hit)
            same = previous and (key == _target_key(previous) if key is not None else hit == previous)
            self._selected_obj = None if same else hit
            return
        address = (hit.get("icao") or "").lower()
        if previous and previous.get("type") == "aircraft" and address and (
                previous.get("icao") or "").lower() == address:
            self._selected_obj = None
            return
        selected = self._selected_obj = dict(hit)
        if not address or (selected.get("aircraft_type") and
                           (selected.get("aircraft_model") or selected.get("model"))):
            return
        selected["identity_status"] = "loading"

        def apply_identity(info):
            if self.accepts_updates() and self._selected_obj is selected:
                selected.update(info)
                self.update()

        request_aircraft_identity(address, apply_identity)

    def sync_selected_aircraft(self):
        selected = self._selected_obj
        if not selected or selected.get("type") != "aircraft":
            return
        address = (selected.get("icao") or "").lower()
        for row in self._aircraft:
            if address and (row.get("icao") or "").lower() == address:
                selected.update(_with_selected_identity(row, selected))
                selected["name"] = row.get("callsign") or "未知"
                return
        self._selected_obj = None

    def mouseDoubleClickEvent(self, event):
        """双击天体→详情面板；双击空白→刷新数据，不改变当前视角。"""
        pos = event.position()
        hit = self._hit_test(pos)
        if hit:
            from app.widgets.body_detail_panel import BodyDetailPanel
            selected = self._selected_obj
            if (hit.get("type") == "aircraft" and selected and selected.get("type") == "aircraft"
                    and hit.get("icao") and hit["icao"].lower() == (selected.get("icao") or "").lower()):
                hit = _with_selected_identity(hit, selected)
            BodyDetailPanel(hit, parent=self.window())
        else:
            self.refresh()
