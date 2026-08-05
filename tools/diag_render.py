import os, sys, time, datetime, traceback

ROOT = r"C:\Users\sunxi\Documents\opencode\星迹"
os.chdir(ROOT)
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from app.widgets.gl_hybrid_chart import GLHybridChart
from app.widgets.star_chart import StarChart
from app.api.astronomy_api import sky, DEVICE_CONFIGS, compute_satellites_bg


def load_data():
    dt = datetime.datetime.now()
    stars = sky.get_bright_stars_altaz(dt, 99)
    planets = sky.get_planet_positions(dt)
    sun = sky.get_sun_position(dt)
    moon = sky.get_moon_position(dt)
    dsos = sky.get_dso_list()
    minor = sky.get_minor_bodies(dt)
    sats = []
    try:
        sats = compute_satellites_bg(sky.get_satellite_positions_bg())
    except Exception as e:
        print("sat err", e)
    print(f"DATA: stars={len(stars)} planets={len(planets)} sun={bool(sun)} "
          f"moon={bool(moon)} dsos={len(dsos)} minor={len(minor)} sats={len(sats)}")
    return dict(stars=stars, planets=planets, sun=sun, moon=moon,
                dsos=dsos, minor=minor, satellites=sats)


def main():
    app = QApplication(sys.argv)
    data = load_data()

    # ── GL renderer ──
    gl = GLHybridChart()
    gl.resize(900, 700)
    gl._device_config = DEVICE_CONFIGS[0]
    gl._stars = data["stars"]; gl._planets = data["planets"]
    gl._sun = data["sun"]; gl._moon = data["moon"]
    gl._dsos = data["dsos"]; gl._minor = data["minor"]
    gl._satellites = data["satellites"]
    gl.show()
    app.processEvents()
    print("GL _gl_ok =", getattr(gl, "_gl_ok", "UNSET"))
    try:
        gl.paintGL()
    except Exception as e:
        print("GL PAINT ERROR:", repr(e)); traceback.print_exc()
    app.processEvents()
    try:
        fb = gl.grabFramebuffer()
        fb.save("tools/_diag_gl.png")
        print("GL framebuffer saved tools/_diag_gl.png size=", fb.width(), fb.height())
    except Exception as e:
        print("GL grab err:", repr(e))

    # ── 2D renderer ──
    sc = StarChart()
    sc.resize(900, 700)
    sc._device_config = DEVICE_CONFIGS[0]
    sc._stars = data["stars"]; sc._planets = data["planets"]
    sc._sun = data["sun"]; sc._moon = data["moon"]
    sc._dsos = data["dsos"]; sc._minor = data["minor"]
    sc._satellites = data["satellites"]
    sc.show()
    app.processEvents()
    sc.update()
    app.processEvents()
    try:
        pix = sc.grab()
        pix.save("tools/_diag_2d.png")
        print("2D grab saved tools/_diag_2d.png size=", pix.width(), pix.height())
    except Exception as e:
        print("2D grab err:", repr(e)); traceback.print_exc()


if __name__ == "__main__":
    from app.api.astronomy_api import compute_satellites_bg
    main()
