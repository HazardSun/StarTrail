#!/usr/bin/env python3
import filecmp
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from app import __version__

BASE = Path(__file__).resolve().parent
ZIP_NAME = f"StarTrail_v{__version__}.zip"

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

def prepare_openssl(internal):
    """Check only the DLLs linked by this Python's _ssl extension."""
    import _ssl
    from PyInstaller.depend.bindepend import get_imports

    dependencies = get_imports(_ssl.__file__, search_paths=[str(Path(_ssl.__file__).parent)])
    for name, resolved in dependencies:
        if not name.lower().startswith(("libssl", "libcrypto")):
            continue
        if not resolved:
            raise RuntimeError(f"Cannot resolve Python OpenSSL dependency: {name}")
        target = internal / name
        if target.exists():
            if not filecmp.cmp(resolved, target, shallow=False):
                raise RuntimeError(f"Conflicting OpenSSL DLL: {target} (Python requires {resolved})")
        else:
            shutil.copy2(resolved, target)


def prune_qt(internal):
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

    return killed_size


def publish(stage, base, bundle, archive):
    dist = base / "dist"
    # Two simultaneous builds can stage independently. Serialize just the two renames.
    with (dist / ".publish.lock").open("a+b") as lock:
        lock.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        replace_release(stage, base, bundle, archive)


def replace_release(stage, base, bundle, archive):
    dist = base / "dist"
    target = dist / bundle.name
    backup = stage / "previous-release"
    if target.exists():
        target.rename(backup)
    try:
        bundle.rename(target)
        try:
            os.replace(archive, base / archive.name)
        except BaseException:
            target.rename(bundle)
            raise
    except BaseException:
        if backup.exists():
            backup.rename(target)
        raise


def build(base=BASE):
    for name in ("de421.bsp", "data/hyg_stars.json", "data/dso_catalog.json",
                 "data/minor_bodies.json", "data/constellations.json", "data/models/denoiser.onnx"):
        if not (base / name).is_file():
            raise FileNotFoundError(f"Required build resource is missing: {name}")

    dist = base / "dist"
    dist.mkdir(exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".startrail-build-", dir=dist))
    cmd = [
        sys.executable, "-m", "PyInstaller", "--windowed", "--onedir", "--noconfirm",
        "--clean", "--noupx", "--name", "StarTrail", "--distpath", str(stage / "dist"),
        "--workpath", str(stage / "work"), "--specpath", str(stage),
        "--additional-hooks-dir", str(base / "pyinstaller_hooks"),
        "--add-data", f"{base / 'data'}{os.pathsep}data",
        "--add-data", f"{base / 'de421.bsp'}{os.pathsep}.",
    ]
    # The standard hooks collect Qt's platform and image plugins, software GL,
    # PyOpenGL's array handlers, Skyfield data and NumPy's native libraries.
    # Collecting whole wheels also ships Qt Designer, test suites and thousands
    # of duplicate Python sources alongside their compiled PYZ entries.
    cmd.extend(["--hidden-import", "socks"])
    cmd.extend(["--collect-data", "tzdata"])
    for name in EXCLUDE:
        cmd.extend(["--exclude-module", name])
    cmd.append(str(base / "main.py"))

    print(f"Building StarTrail in {stage}", flush=True)
    subprocess.run(cmd, cwd=base, check=True)
    bundle = stage / "dist" / "StarTrail"
    if not (bundle / "StarTrail.exe").is_file():
        raise FileNotFoundError(f"PyInstaller did not produce an executable in {bundle}")
    internal = bundle / "_internal"
    removed = prune_qt(internal)
    if sys.platform == "win32":
        prepare_openssl(internal)
        # PyWinRT's hook must collect both projection tables and native extensions.
        subprocess.run([str(bundle / "StarTrail.exe"), "--check-location-backend"],
                       cwd=bundle, check=True, timeout=20)
        subprocess.run([str(bundle / "StarTrail.exe"), "--check-equipment-backend"],
                       cwd=bundle, check=True, timeout=60)
        subprocess.run([str(bundle / "StarTrail.exe"), "--check-observing-backend"],
                       cwd=bundle, check=True, timeout=90)
        # The standard onnxruntime hook collects its capi directory's native libraries.
        # Test DLL loading and CPU inference even on build machines with no DX12 GPU.
        subprocess.run([str(bundle / "StarTrail.exe"), "--check-enhancement-backend"],
                       cwd=bundle, check=True, timeout=60)
    archive = stage / ZIP_NAME
    shutil.make_archive(str(archive.with_suffix("")), "zip", bundle)
    publish(stage, base, bundle, archive)
    shutil.rmtree(stage)
    print(f"Build OK!  EXE: {dist / 'StarTrail' / 'StarTrail.exe'}")
    print(f"Removed {removed / 1048576:.0f} MB of unused Qt assets")
    print(f"ZIP: {base / ZIP_NAME}")


if __name__ == "__main__":
    build()
