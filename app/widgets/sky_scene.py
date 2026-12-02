"""Shared sky scene data layer (E14, stage 1).

Both the 2D QPainter renderer and the OpenGL renderer used to duplicate the
same eight ``SkyCalculator`` calls (stars, planets, sun, moon, constellation
lines, DSOs, DSO visibility, minor bodies).  This module is the single source
of truth for that snapshot; the renderers keep their own painting backends.

The snapshot is computed in a worker thread and applied on the GUI thread, so
the renderer widgets never mutate a scene while it is being read.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from app.api import astronomy_api
from app.config import config
from app.core.time_utils import to_site
from app.api.adsb_api import (fetch_aircraft, add_aircraft_trajectories,
                              apply_cached_aircraft_identities)


@dataclass
class SceneSnapshot:
    stars: list = field(default_factory=list)
    planets: list = field(default_factory=list)
    sun: Optional[dict] = None
    moon: Optional[dict] = None
    const_lines: dict = field(default_factory=dict)
    dsos: list = field(default_factory=list)
    dso_visibility: list = field(default_factory=list)
    minor: list = field(default_factory=list)
    observed_at: Optional[datetime] = None
    city: str = ""
    latitude: float = 0.0
    longitude: float = 0.0
    device_name: str = ""


class SkyScene:
    """Holds the current scene snapshot shared by all renderers."""

    def __init__(self):
        self.snapshot: Optional[SceneSnapshot] = None
        self.stars: list = []
        self.planets: list = []
        self.sun: Optional[dict] = None
        self.moon: Optional[dict] = None
        self.const_lines: dict = {}
        self.dsos: list = []
        self.dso_visibility: list = []
        self.minor: list = []
        self.satellites: list = []
        self.aircraft: list = []

    @staticmethod
    def compute(dt: datetime, device_config: dict, is_pro: bool, *, include_dso=False) -> SceneSnapshot:
        """Run the astronomy queries; safe in a background thread."""
        sky = astronomy_api.sky
        mag_limit = device_config["mag_limit"]
        device_name = device_config["name"]
        city = config.city_name
        lat = config.latitude
        lon = config.longitude
        obs_at = to_site(dt)
        return SceneSnapshot(
            observed_at=obs_at, city=city,
            latitude=lat, longitude=lon, device_name=device_name,
            stars=sky.get_bright_stars_altaz(
                dt, mag_limit, device_name=device_name),
            planets=sky.get_planet_positions(dt),
            sun=sky.get_sun_position(dt),
            moon=sky.get_moon_position(dt),
            const_lines=sky.get_constellation_lines(dt),
            dsos=sky.get_dso_list(),
            dso_visibility=sky.get_dso_visibility(dt) if is_pro or include_dso else [],
            minor=sky.get_minor_bodies(dt) if is_pro else [],
        )

    def apply(self, snap: SceneSnapshot) -> SceneSnapshot:
        """Install a completed snapshot (main thread only)."""
        self.snapshot = snap
        self.stars = snap.stars
        self.planets = snap.planets
        self.sun = snap.sun
        self.moon = snap.moon
        self.const_lines = snap.const_lines
        self.dsos = snap.dsos
        self.dso_visibility = snap.dso_visibility
        self.minor = snap.minor
        return snap

    @staticmethod
    def compute_network(dt: datetime, include_aircraft: bool = True):
        """Background network refresh shared by 2D/GL (TLE + ADS-B)."""
        bg = astronomy_api.sky.get_satellite_positions_bg(dt)
        sats = astronomy_api.compute_satellites_bg(bg)
        aircraft = []
        if include_aircraft:
            try:
                aircraft = [dict(ac) for ac in (fetch_aircraft(dt) or [])]
                if aircraft:
                    add_aircraft_trajectories(aircraft)
                    apply_cached_aircraft_identities(aircraft)
            except Exception:
                aircraft = []
        return sats, aircraft

    def apply_network(self, satellites, aircraft) -> None:
        self.satellites = satellites or []
        self.aircraft = aircraft or []

    def apply_network_to(self, chart) -> None:
        chart._satellites = self.satellites
        chart._aircraft = self.aircraft
        if hasattr(chart, "sync_selected_aircraft"):
            chart.sync_selected_aircraft()

    def apply_to(self, chart) -> None:
        """Copy the current snapshot into a renderer's public data fields."""
        chart._stars = self.stars
        chart._planets = self.planets
        chart._sun = self.sun
        chart._moon = self.moon
        chart._const_lines = self.const_lines
        chart._dsos = self.dsos
        chart._dso_visibility = self.dso_visibility
        chart._minor = self.minor
        if self.snapshot is not None:
            chart._scene_observed_at = self.snapshot.observed_at
            chart._scene_latitude = self.snapshot.latitude
            chart._scene_longitude = self.snapshot.longitude
