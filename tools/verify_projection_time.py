"""离屏验证：5 种投影 + 时间模拟。产出 tools/_proj_*.png。"""
import os
import sys
import time
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import config  # noqa: E402
from app.api.astronomy_api import sky, DEVICE_CONFIGS, radec_to_altaz  # noqa: E402
from app.widgets.sky_projection import PROJECTIONS, PROJECTION_NAMES  # noqa: E402
from app.widgets.star_chart import StarChart  # noqa: E402


def main():
    app = QApplication(sys.argv)
    config.mode = "professional"
    dt = datetime.now()

    t0 = time.time()
    stars = sky.get_bright_stars_altaz(dt, DEVICE_CONFIGS[0]["mag_limit"],
                                       device_name=DEVICE_CONFIGS[0]["name"])
    planets = sky.get_planet_positions(dt)
    sun = sky.get_sun_position(dt)
    moon = sky.get_moon_position(dt)
    dsos = sky.get_dso_list()
    vis = sky.get_dso_visibility(dt)
    print(f"data: stars={len(stars)} planets={len(planets)} dso={len(dsos)} vis={len(vis)} "
          f"in {time.time()-t0:.1f}s")

    polaris = radec_to_altaz(2.5303, 89.264, config.latitude, config.longitude, dt)
    print(f"Polaris alt={polaris.alt_deg:.1f} az={polaris.az_deg:.1f}")

    chart = StarChart()
    chart.resize(1100, 760)
    chart._device_config = DEVICE_CONFIGS[0]
    chart._stars = stars
    chart._planets = planets
    chart._sun = sun
    chart._moon = moon
    chart._dsos = dsos
    chart._dso_visibility = vis
    chart._minor = []
    chart._satellites = []
    chart._aircraft = []
    chart.show()
    app.processEvents()

    for key, name in PROJECTIONS:
        chart.set_projection(key)
        chart.update()
        app.processEvents()
        pix = chart.grab()
        path = f"tools/_proj_{key}.png"
        pix.save(path)
        cx, cy = chart.width() / 2, chart.height() / 2
        radius = chart._base_radius(chart.width(), chart.height())
        p = chart._sky_to_screen(polaris.alt_deg, polaris.az_deg, cx, cy, radius)
        print(f"{PROJECTION_NAMES[key]:6s} saved {path}  "
              f"polaris=({p.x():.0f},{p.y():.0f}) center=({cx:.0f},{cy:.0f})")

    chart.set_projection("zenith")
    print("sim start:", chart.current_time().strftime("%Y-%m-%d %H:%M:%S"))
    chart.set_simulation_time(dt)
    chart.step_time(3600)
    print("+1h:", chart.current_time().strftime("%Y-%m-%d %H:%M:%S"))
    chart.set_time_speed(600)
    time.sleep(1.2)
    app.processEvents()
    print("after 600x 1.2s:", chart.current_time().strftime("%Y-%m-%d %H:%M:%S"))
    chart.reset_time()
    print("reset simulating:", chart.is_simulating())


if __name__ == "__main__":
    main()
