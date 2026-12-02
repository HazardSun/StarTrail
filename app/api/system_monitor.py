import collections
import ctypes
import ctypes.util
import os
import struct
import subprocess
import sys
import threading
import time
import weakref

_GPU_QUERY_TIME = float("-inf")
_GPU_INFO = None
_GPU_LOCK = threading.Lock()
_VULKAN_QUERY_TIME = float("-inf")
_VULKAN_INFO = None
_VULKAN_LOCK = threading.Lock()
# 用弱引用持有星图控件：模块级强引用会让整棵控件树（含纹理、缓存位图）
# 在视图切换 / 窗口关闭后仍无法回收，是一处稳定的内存泄漏。
_STAR_CHART_REF = None
# deque(maxlen) 的 append 是原子的且自动丢弃最旧元素，
# 免去 "append + pop(0)" 在多后台线程并发写入时的竞态。
_NET_LATENCIES = collections.deque(maxlen=20)


def set_star_chart_ref(chart):
    global _STAR_CHART_REF
    if chart is None:
        _STAR_CHART_REF = None
        return
    try:
        _STAR_CHART_REF = weakref.ref(chart)
    except TypeError:
        # 不支持弱引用的对象（极少见）退化为直接持有
        _STAR_CHART_REF = lambda c=chart: c


def _star_chart():
    """解引用星图控件；已被回收或已析构时返回 None。"""
    ref = _STAR_CHART_REF
    if ref is None:
        return None
    try:
        obj = ref()
    except Exception:
        return None
    if obj is None:
        return None
    # Qt 控件的 C++ 对象可能已析构，Python 包装仍在；探测一次属性即可判定
    try:
        obj.objectName()
    except RuntimeError:
        return None
    except Exception:
        pass
    return obj


def get_cpu_percent():
    """Return overall CPU usage percentage."""
    try:
        import psutil
        return round(psutil.cpu_percent(interval=0), 1)
    except Exception:
        return 0.0


def get_memory_info():
    """Return (used_gb, total_gb, percent)."""
    try:
        import psutil
        mem = psutil.virtual_memory()
        used = mem.used / (1024 ** 3)
        total = mem.total / (1024 ** 3)
        return round(used, 1), round(total, 1), mem.percent
    except Exception:
        return 0.0, 0.0, 0


def _query_nvidia_gpu():
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            timeout=3, stderr=subprocess.DEVNULL, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        if out:
            parts = out.splitlines()[0].rsplit(",", 3)
            if len(parts) >= 4:
                return {
                    "name": parts[0].strip(),
                    "util": max(0, min(100, int(parts[1].strip()))),
                    "mem_used": int(parts[2].strip()),
                    "mem_total": int(parts[3].strip()),
                    "api": "OpenGL/NV",
                    "source": "nvidia-smi",
                }
    except Exception:
        pass
    return None


def _query_windows_gpu():
    if sys.platform != "win32":
        return None
    from app.api.windows_gpu import sample_gpu
    try:
        return sample_gpu()
    except (AttributeError, OSError):
        return None


def get_gpu_info():
    """Read device utilization in a background worker, coalescing simultaneous probes."""
    global _GPU_QUERY_TIME, _GPU_INFO
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        return None  # 无头测试不需要启动 PowerShell/性能计数器
    now = time.monotonic()
    cache_ttl = 10 if _GPU_INFO is not None else 15
    if (now - _GPU_QUERY_TIME) < cache_ttl:
        return _GPU_INFO
    with _GPU_LOCK:
        now = time.monotonic()
        cache_ttl = 10 if _GPU_INFO is not None else 15
        if (now - _GPU_QUERY_TIME) < cache_ttl:
            return _GPU_INFO
        info = _query_windows_gpu() or _query_nvidia_gpu()
        _GPU_INFO = info
        _GPU_QUERY_TIME = now
        return info


_VK_VENDORS = {0x1002: "AMD", 0x8086: "Intel", 0x10DE: "NVIDIA", 0x5143: "Qualcomm"}


def _enumerate_vulkan_devices(loader):
    """通过 Vulkan loader 枚举物理设备（不创建渲染上下文）。"""
    try:
        class VkApplicationInfo(ctypes.Structure):
            _fields_ = [
                ("sType", ctypes.c_int), ("pNext", ctypes.c_void_p),
                ("pApplicationName", ctypes.c_void_p), ("applicationVersion", ctypes.c_uint32),
                ("pEngineName", ctypes.c_void_p), ("engineVersion", ctypes.c_uint32),
                ("apiVersion", ctypes.c_uint32),
            ]

        class VkInstanceCreateInfo(ctypes.Structure):
            _fields_ = [
                ("sType", ctypes.c_int), ("pNext", ctypes.c_void_p),
                ("flags", ctypes.c_uint32),
                ("pApplicationInfo", ctypes.POINTER(VkApplicationInfo)),
                ("enabledLayerCount", ctypes.c_uint32),
                ("ppEnabledLayerNames", ctypes.POINTER(ctypes.c_void_p)),
                ("enabledExtensionCount", ctypes.c_uint32),
                ("ppEnabledExtensionNames", ctypes.POINTER(ctypes.c_void_p)),
            ]

        app = VkApplicationInfo(0, None, None, 0, None, 0, 0)
        ci = VkInstanceCreateInfo(1, None, 0, ctypes.pointer(app), 0, None, 0, None)
        instance = ctypes.c_void_p()
        create = loader.vkCreateInstance
        create.argtypes = [ctypes.POINTER(VkInstanceCreateInfo), ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_void_p)]
        create.restype = ctypes.c_int
        if create(ctypes.byref(ci), None, ctypes.byref(instance)) != 0:
            return []
        try:
            count = ctypes.c_uint32()
            enum = loader.vkEnumeratePhysicalDevices
            enum.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
                             ctypes.POINTER(ctypes.c_void_p)]
            enum.restype = ctypes.c_int
            if enum(instance, ctypes.byref(count), None) != 0 or count.value == 0:
                return []
            devices = (ctypes.c_void_p * count.value)()
            if enum(instance, ctypes.byref(count), devices) != 0:
                return []
            get_props = loader.vkGetPhysicalDeviceProperties
            get_props.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            get_props.restype = None
            out = []
            for dev in devices:
                buf = ctypes.create_string_buffer(1024)
                get_props(dev, buf)
                api, driver, vendor, device_id, dev_type = struct.unpack("<IIIII", buf.raw[:20])
                name = ctypes.string_at(ctypes.addressof(buf) + 20, 256).split(b"\0")[0]
                name = name.decode("utf-8", "replace")
                kind = {0: "other", 1: "integrated", 2: "discrete", 3: "virtual", 4: "cpu"}.get(dev_type, "?")
                out.append({
                    "name": name,
                    "vendor": _VK_VENDORS.get(vendor, f"0x{vendor:04X}"),
                    "type": kind,
                    "api": f"{api >> 22}.{(api >> 12) & 0x3ff}.{api & 0xfff}",
                })
            return out
        finally:
            try:
                loader.vkDestroyInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                loader.vkDestroyInstance(instance, None)
            except Exception:
                pass
    except Exception:
        return []


def get_vulkan_info():
    """检测 Vulkan loader/ICD 是否可用（不启动渲染上下文）。"""
    global _VULKAN_QUERY_TIME, _VULKAN_INFO
    now = time.monotonic()
    if _VULKAN_INFO is not None and now - _VULKAN_QUERY_TIME < 60:
        return _VULKAN_INFO
    with _VULKAN_LOCK:
        now = time.monotonic()
        if _VULKAN_INFO is not None and now - _VULKAN_QUERY_TIME < 60:
            return _VULKAN_INFO
        info = {"available": False, "version": None, "loader": None, "devices": []}
        try:
            if sys.platform.startswith("win"):
                loader = ctypes.WinDLL("vulkan-1.dll")
            else:
                name = ctypes.util.find_library("vulkan")
                loader = ctypes.CDLL(name) if name else None
            if loader is not None:
                info["loader"] = "vulkan-1.dll" if sys.platform.startswith("win") else "libvulkan"
                try:
                    fn = loader.vkEnumerateInstanceVersion
                    fn.argtypes = [ctypes.POINTER(ctypes.c_uint32)]
                    fn.restype = ctypes.c_int
                    version = ctypes.c_uint32()
                    if fn(ctypes.byref(version)) == 0:
                        v = int(version.value)
                        info["version"] = f"{v >> 22}.{(v >> 12) & 0x3ff}.{v & 0xfff}"
                    info["available"] = True
                except Exception:
                    # loader 存在但版本入口不可用，仍视为有 Vulkan 运行时
                    info["available"] = True
                if info["available"]:
                    info["devices"] = _enumerate_vulkan_devices(loader)
        except Exception:
            pass
        _VULKAN_INFO = info
        _VULKAN_QUERY_TIME = now
        return info


def get_fps():
    """Return current FPS from StarChart, or 0."""
    sc = _star_chart()
    if sc is None:
        return 0
    try:
        return round(sc.recent_fps(), 1)
    except Exception:
        return 0


def get_object_counts():
    """Return dict of celestial object counts from StarChart."""
    sc = _star_chart()
    if sc is None:
        return {}
    try:
        return {
            "stars": len(sc._stars),
            "planets": len(sc._planets),
            "satellites": len(sc._satellites),
            "aircraft": len(sc._aircraft),
            "dsos": len(sc._dsos),
        }
    except Exception:
        return {}


def record_api_latency(latency_ms):
    """记录一次 API 调用耗时（毫秒）；``-1`` 代表该次调用失败。"""
    try:
        _NET_LATENCIES.append(float(latency_ms))
    except (TypeError, ValueError):
        pass


def get_network_stats():
    """Return dict of network latency stats, or None."""
    # 延迟由多个后台线程写入、主线程读取，先做一次快照再统计，
    # 避免遍历过程中被 append 改变长度导致统计值不一致。
    vals = list(_NET_LATENCIES)
    if not vals:
        return None
    try:
        # -1 是失败哨兵值，不能参与平均，否则失败越多"平均延迟"反而越低，
        # HUD 上会出现「网络很差但延迟显示 12ms」的自相矛盾读数。
        ok_vals = [v for v in vals if v >= 0]
        failed = len(vals) - len(ok_vals)
        avg = round(sum(ok_vals) / len(ok_vals), 0) if ok_vals else -1
        last_raw = vals[-1]
        last = round(last_raw, 0) if last_raw >= 0 else -1
        return {
            "avg_latency": avg,
            "last_latency": last,
            "total_calls": len(vals),
            "failed": failed,
        }
    except Exception:
        return None
