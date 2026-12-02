#!/usr/bin/env python3
import sys
import os
import traceback

if __name__ == "__main__" and sys.argv[1:] in (
    ["--check-enhancement-backend"], ["--check-enhancement-directml"]
):
    try:
        from app.api.npu_enhancer import check_backend
        check_backend(require_directml=sys.argv[1] == "--check-enhancement-directml")
    except Exception:
        if sys.stderr:
            traceback.print_exc()
        sys.exit(1)
    sys.exit(0)

if __name__ == "__main__" and sys.argv[1:] == ["--check-observing-backend"]:
    from datetime import datetime, timezone
    from tempfile import TemporaryDirectory
    try:
        with TemporaryDirectory() as profile:
            for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
                os.environ[name] = profile
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
            from PySide6.QtWidgets import QApplication
            from app.api import specialty
            from app.api.observing_catalog import get_catalog, target_position
            from app.api.observing_plan import plan_night
            from app.api.observing_sites import ObservingSite
            from app.views.observing_view import ObservingView
            qt = QApplication([])
            view = ObservingView()
            view.catalog = view.finder.catalog = get_catalog()
            view.search.setText("NGC 224")
            view._search()
            view._add_target()
            target, = view.planner.targets
            when = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)
            site = ObservingSite("格林尼治", 51.48, 0, 45, "Europe/London")
            night, = plan_night(site, when.date(), [target], [])
            ceres = view.catalog.search("Ceres")[0]
            ready = (target["id"] == "M031" and any(night.geometric)
                     and target_position(ceres, when) is not None
                     and len(specialty.terrain(when)[3]) == 4)
            view.close()
            specialty.sky._eph.close()
    except Exception as exc:
        if sys.stderr is not None:
            print(exc, file=sys.stderr)
        ready = False
    sys.exit(0 if ready else 1)

# This check exercises the frozen native projection without opening Settings,
# reading the user's configuration, contacting a service, or requesting access.
if __name__ == "__main__" and sys.argv[1:] == ["--check-location-backend"]:
    try:
        from winrt.windows.devices.geolocation import Geolocator, PositionSource
        from winrt.windows.foundation import AsyncStatus

        ready = (callable(Geolocator.request_access_async)
                 and callable(Geolocator.get_geoposition_async)
                 and PositionSource.SATELLITE.name == "SATELLITE"
                 and AsyncStatus.COMPLETED.name == "COMPLETED")
    except Exception as exc:
        if sys.stderr is not None:
            print(exc, file=sys.stderr)
        ready = False
    sys.exit(0 if ready else 1)


# Validate the packaged native image and WCS stack without opening any device.
if __name__ == "__main__" and sys.argv[1:] == ["--check-equipment-backend"]:
    try:
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import cv2
        import numpy as np
        from astropy.io import fits
        from astropy.coordinates import TETE
        from astropy.utils import iers

        with TemporaryDirectory() as profile:
            for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
                os.environ[name] = profile
            from app.api.observing_image import open_solved_image
            header = fits.Header({"CTYPE1": "DEC--TAN", "CTYPE2": "RA---TAN",
                                  "CRVAL1": 20., "CRVAL2": 80., "CRPIX1": 4., "CRPIX2": 6.,
                                  "CDELT1": .01, "CDELT2": -.01})
            path = Path(profile) / "latitude-first.fits"
            fits.writeto(path, np.zeros((11, 7), dtype=np.uint8), header)
            image = open_solved_image(path)
            mark, = image.marks([("target", 80., 20.)])
            coordinates_ok = (np.allclose(image.center, (80., 20.))
                              and np.allclose(image.sky_at(.5, .5), (80., 20.))
                              and np.allclose(mark[1:], (3., 5.)))
        matrix = np.eye(2, dtype=np.float32)
        ok = coordinates_ok and np.allclose(cv2.gemm(matrix, matrix, 1, None, 0), matrix)
    except Exception as exc:
        if sys.stderr is not None:
            print(exc, file=sys.stderr)
        ok = False
    sys.exit(0 if ok else 1)


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# 崩溃处理器必须在**任何第三方 import 之前**安装：
# PySide6 / skyfield 本身在冻结包里也可能因缺 DLL 而 import 失败，若处理器装在
# 它们之后，那类失败就会退化成无日志的静默闪退。本段只依赖标准库。
# ---------------------------------------------------------------------------

_crash_installed = False


def _native_message_box(title: str, text: str) -> None:
    """不依赖 Qt 的原生弹窗。

    ``QMessageBox`` 需要已存在的 ``QApplication``；在 import 期或 QApplication
    创建失败时调用它，Qt 会直接 ``qFatal`` 终止进程（比原始异常更难排查）。
    因此这里在 Windows 上走 ``user32.MessageBoxW``，其他平台降级为 stderr。
    """
    try:
        if sys.platform.startswith("win"):
            import ctypes
            # MB_OK | MB_ICONERROR | MB_SETFOREGROUND
            ctypes.windll.user32.MessageBoxW(None, str(text), str(title), 0x10 | 0x10000)
            return
    except Exception:
        pass
    try:
        sys.__stderr__.write(f"[{title}] {text}\n")
    except Exception:
        pass


def _install_crash_handler():
    """把未捕获异常写到本地日志文件并弹窗，避免 --windowed 下静默闪退。"""
    global _crash_installed
    if _crash_installed:
        return
    log_dir = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    log_path = os.path.join(log_dir, "StarTrail", "startup.log")
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
    except Exception:
        log_path = os.path.join(os.path.expanduser("~"), "startup.log")

    # 冻结（--windowed）环境下 sys.stderr 为 None，traceback 无处可去；重定向到日志文件
    if getattr(sys, "frozen", False):
        try:
            sys.stderr = open(log_path, "a", encoding="utf-8")
            sys.stdout = open(log_path, "a", encoding="utf-8")
        except Exception:
            pass

    def _hook(etype, exc, tb):
        msg = "".join(traceback.format_exception(etype, exc, tb))
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            pass
        # 只有在 QApplication 已存在时才用 Qt 弹窗，否则用原生弹窗，
        # 避免「没有 QApplication 就构造 QWidget」触发的 qFatal abort。
        shown = False
        try:
            from PySide6.QtWidgets import QApplication as _QApp, QMessageBox as _QMB
            if _QApp.instance() is not None:
                _QMB.critical(None, "星迹启动错误",
                              f"程序遇到未处理的错误：\n\n{msg[-2000:]}")
                shown = True
        except Exception:
            shown = False
        if not shown:
            _native_message_box(
                "星迹启动错误",
                f"程序遇到未处理的错误：\n\n{msg[-1500:]}\n\n详细日志：{log_path}",
            )

    sys.excepthook = _hook
    _crash_installed = True


_install_crash_handler()

from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtGui import QFont
from PySide6.QtCore import Qt

# 高分屏清晰渲染（必须在 QApplication 创建前设置）
QApplication.setHighDpiScaleFactorRoundingPolicy(
    Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
)

from app.main_window import MainWindow
from app.theme import Theme


def main():
    from app import __version__
    app = QApplication(sys.argv)
    app.setApplicationName("星迹 StarTrail")
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")

    _install_crash_handler()

    Theme.apply_dark_palette(app)

    app.setStyleSheet(f"""
        QToolTip {{
            background: {Theme.BG_CARD};
            color: {Theme.TEXT_PRIMARY};
            border: 1px solid {Theme.DIVIDER};
            border-radius: 4px;
            padding: 4px 8px;
            font-size: 11px;
        }}
        QLabel {{ background: transparent; }}
        QFrame {{ background: transparent; }}
    """)

    try:
        window = MainWindow()
    except Exception:
        traceback.print_exc()
        try:
            QMessageBox.critical(
                None, "星迹启动错误",
                "主窗口初始化失败，程序即将退出。详情见 startup.log。",
            )
        except Exception:
            pass
        sys.exit(1)
    window.show()

    # 网络自诊 / 面板验证：满足任一条件即开启——
    #   - 环境变量 STARTRAIL_DIAG=1；
    #   - StarTrail.exe 同目录存在 _diag_.txt 标记文件。
    # 开启后会把代理检测结果 + 各站点「走代理/直连」连通情况写入
    # %LOCALAPPDATA%\StarTrail\net_diag.log，并自动弹一个天体面板验证后台回调。
    from app.api.client import _diag_marker_exists, run_net_diag
    if _diag_marker_exists():
        import threading
        threading.Thread(target=run_net_diag, daemon=True).start()
        from PySide6.QtCore import QTimer
        from app.widgets.body_detail_panel import BodyDetailPanel

        QTimer.singleShot(
            2500,
            lambda: BodyDetailPanel({"type": "sun", "name": "太阳"}, parent=window),
        )

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
