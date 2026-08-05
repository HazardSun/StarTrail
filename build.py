#!/usr/bin/env python3
import shutil, subprocess, sys, os
from pathlib import Path

BASE = Path(__file__).parent
DIST = BASE / "dist"
PYTHON = sys.executable

os.chdir(BASE)

EXCLUDE = [
    "PySide6.Qt3DAnimation", "PySide6.Qt3DCore", "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput", "PySide6.Qt3DLogic", "PySide6.Qt3DRender",
    "PySide6.QtAxContainer", "PySide6.QtBluetooth", "PySide6.QtCharts",
    "PySide6.QtConcurrent", "PySide6.QtDataVisualization", "PySide6.QtDBus",
    "PySide6.QtDesigner", "PySide6.QtGraphs", "PySide6.QtGraphsWidgets",
    "PySide6.QtHelp", "PySide6.QtHttpServer", "PySide6.QtLocation",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetworkAuth", "PySide6.QtNfc",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning", "PySide6.QtPrintSupport", "PySide6.QtQuick",
    "PySide6.QtQuick3D", "PySide6.QtQuickControls2", "PySide6.QtQuickTest",
    "PySide6.QtQuickWidgets", "PySide6.QtRemoteObjects", "PySide6.QtScxml",
    "PySide6.QtSensors", "PySide6.QtSerialBus", "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio", "PySide6.QtSql", "PySide6.QtStateMachine",
    "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtTest",
    "PySide6.QtTextToSpeech", "PySide6.QtUiTools", "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets", "PySide6.QtWebSockets", "PySide6.QtWebView",
    "PySide6.QtXml", "PySide6.QtCanvasPainter",
    "skyfield.tests", "skyfield.data.hipparcos",
    # Large ML packages not used at runtime
    "torch", "torchvision", "tensorflow", "transformers",
    "scipy", "scipy.special", "scipy.spatial", "scipy.stats", "scipy.linalg",
    "scipy.io", "scipy.sparse", "scipy.optimize", "scipy.fft", "scipy.signal",
    "sklearn", "pandas", "matplotlib", "PIL", "PIL.ImageFilter",
    "openpyxl", "cffi", "pycparser", "lxml", "fsspec", "pydantic",
    "rich", "pygments", "jinja2", "regex",
    "win32com",
]

# 构建前置断言：必需的数据文件必须存在，否则 PyInstaller 会静默打成残缺包
for req in ["de421.bsp", "data"]:
    if not (BASE / req).exists():
        print(f"  ERROR: 构建所需文件缺失: {req}")
        sys.exit(2)

cmd = [str(PYTHON), "-m", "PyInstaller",
       "--windowed", "--onedir", "--noconfirm", "--clean", "--noupx",
       "--name", "StarTrail",
       "--add-data", f"data{os.pathsep}data",
       "--add-data", f"de421.bsp{os.pathsep}.",
       "--collect-all", "PySide6",
       "--collect-all", "skyfield",
       "--collect-all", "psutil",
       "--collect-all", "numpy"]

for m in EXCLUDE:
    cmd.extend(["--exclude-module", m])

cmd.append(str(BASE / "main.py"))

print("Building StarTrail...")
print(f"Excluded {len(EXCLUDE)} Python modules")
print()

proc = subprocess.run(cmd, capture_output=False)

exe_dir = DIST / "StarTrail"
exe_path = exe_dir / "StarTrail.exe"

if proc.returncode == 0 and exe_path.exists():
    internal = exe_dir / "_internal"
    pyside = internal / "PySide6"
    plugins = internal / "PySide6" / "plugins"

    killed_size = 0

    # 注意：opengl32sw.dll / d3dcompiler_*.dll 是软件 OpenGL 回退层，
    # 在 RDP / 虚拟机 / 老 Intel 驱动上缺它们会导致 QOpenGLWidget 直接 abort 黑屏，
    # 因此**不能删除**。
    dll_kill = [
        "Qt6WebEngineCore.dll", "Qt6Quick.dll", "Qt6Quick3D*.dll",
        "Qt6QuickControls2*.dll", "Qt6QuickDialogs2*.dll",
        "Qt6QuickTemplates2*.dll", "Qt6QuickTest.dll", "Qt6QuickWidgets.dll",
        "Qt6Qml.dll", "Qt6Qml*.dll", "Qt6Designer.dll",
        "Qt6Pdf.dll", "Qt6PdfWidgets.dll",
        "Qt6WebChannel.dll", "Qt6WebSockets.dll",
        "Qt6Positioning.dll", "Qt6Location.dll",
        "Qt6Multimedia*.dll", "Qt6Serial*.dll",
        "Qt6Bluetooth.dll", "Qt6Nfc.dll",
        "Qt6Sensors.dll", "Qt6SerialBus.dll",
        "Qt6SpatialAudio.dll", "Qt6TextToSpeech.dll",
        "Qt6VirtualKeyboard.dll",
        "avcodec-*.dll", "avformat-*.dll", "avutil-*.dll",
        "swresample-*.dll", "swscale-*.dll",
    ]
    if pyside and pyside.exists():
        for pat in dll_kill:
            for f in pyside.glob(pat):
                killed_size += f.stat().st_size
                f.unlink()

        for dirname in ["qml", "QtQuick", "QtQuick3D", "QtQml"]:
            d = pyside / dirname
            if d.exists():
                killed_size += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
                shutil.rmtree(d, ignore_errors=True)

    if plugins and plugins.exists():
        for sub_dir in ["multimedia", "playlistformats", "position", "sensorgestures",
                        "sqldrivers", "webview"]:
            d = plugins / sub_dir
            if d.exists():
                killed_size += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
                shutil.rmtree(d, ignore_errors=True)
        for f in plugins.glob("*.webp"):
            killed_size += f.stat().st_size
            f.unlink()

    # ══ 修正：强制使用与 _ssl.pyd 同版本的 OpenSSL DLL ══
    # PyInstaller 的 --collect-all PySide6 会把 Qt 自带的 OpenSSL（如 3.2.3）收进
    # _internal 并覆盖 Python 配套的 OpenSSL（3.5.7）。_ssl.pyd 链接的是 3.5.7 的
    # 导出函数，加载时会报「找不到指定的程序」→ 整个 ssl 模块不可用 → 所有 HTTPS
    # （维基/天气）全挂。这里用 _ssl 模块所在目录的同名 DLL 强制覆盖，保证 Python
    # 与 Qt 共用同一份（3.5.7）OpenSSL，二者 ABI 兼容。
    try:
        import _ssl as _ssl_mod  # noqa: F401  (ensure it imports in build env)
        _ssl_dir = os.path.dirname(_ssl_mod.__file__)
        for _dll in ("libssl-3-x64.dll", "libcrypto-3-x64.dll"):
            _src = os.path.join(_ssl_dir, _dll)
            _dst = internal / _dll
            if os.path.exists(_src):
                shutil.copyfile(_src, _dst)
                print(f"  Patched OpenSSL: {_dll} <- {_src}")
            else:
                print(f"  WARN: OpenSSL source missing: {_src}")
    except Exception as _e:  # noqa: BLE001
        print(f"  WARN: OpenSSL patch failed: {_e}")

    total_mb = sum(f.stat().st_size for f in exe_dir.rglob("*") if f.is_file()) / 1048576
    killed_mb = killed_size / 1048576
    print()
    print("=" * 50)
    print(f"  Build OK!  EXE: {exe_path}")
    print(f"  Removed: {killed_mb:.0f} MB of unused Qt assets")
    print(f"  Final size: {total_mb:.0f} MB")
    print("=" * 50)

    zip_name = "StarTrail_v1.2.0.zip"
    zip_path = BASE / zip_name
    if zip_path.exists():
        zip_path.unlink()
    shutil.make_archive(str(zip_path.with_suffix("")), "zip", exe_dir)
    zip_mb = zip_path.stat().st_size / 1048576
    print(f"  ZIP: {zip_name} ({zip_mb:.0f} MB)")

    # 成功后才清理构建中间产物（失败时保留 build/ 与 warn 日志便于排查）
    for p in [BASE / "build", BASE / "__pycache__"]:
        shutil.rmtree(p, ignore_errors=True)
    for p in BASE.rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)
    spec = BASE / "StarTrail.spec"
    if spec.exists():
        spec.unlink()
else:
    print()
    print(f"  Build FAILED (code: {proc.returncode})")
    print("  构建产物与 warn 日志保留在 build/ 与 dist/，便于排查缺失模块。")
    # 以非零退出码终止，避免 CI / 脚本把坏包误判为成功
    sys.exit(proc.returncode or 1)
