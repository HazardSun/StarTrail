import collections
import subprocess
import time
import weakref

try:
    import psutil
except ImportError:
    psutil = None

_GPU_QUERY_TIME = 0
_GPU_INFO = None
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
    if psutil is None:
        return 0.0
    try:
        return round(psutil.cpu_percent(interval=0), 1)
    except Exception:
        return 0.0


def get_memory_info():
    """Return (used_gb, total_gb, percent)."""
    if psutil is None:
        return 0.0, 0.0, 0
    try:
        mem = psutil.virtual_memory()
        used = mem.used / (1024 ** 3)
        total = mem.total / (1024 ** 3)
        return round(used, 1), round(total, 1), mem.percent
    except Exception:
        return 0.0, 0.0, 0


def get_gpu_info():
    """Return GPU name and usage, or None."""
    global _GPU_QUERY_TIME, _GPU_INFO
    now = time.time()
    # 成功结果缓存 10s；失败结果同样缓存 60s，避免无 N 卡机器上 HUD 每秒同步
    # spawn nvidia-smi 子进程（最多阻塞 3s）冻结主线程（P0）。
    cache_ttl = 10 if _GPU_INFO is not None else 60
    if (now - _GPU_QUERY_TIME) < cache_ttl:
        return _GPU_INFO
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            timeout=3, stderr=subprocess.DEVNULL, encoding="utf-8"
        ).strip()
        if out:
            parts = out.split(",")
            if len(parts) >= 4:
                name = parts[0].strip()
                util = int(parts[1].strip())
                mem_used = int(parts[2].strip())
                mem_total = int(parts[3].strip())
                _GPU_INFO = {"name": name, "util": util, "mem_used": mem_used, "mem_total": mem_total}
                _GPU_QUERY_TIME = now
                return _GPU_INFO
    except Exception:
        pass
    # 无 GPU 或查询失败：缓存 60s，避免反复 spawn 子进程阻塞主线程
    _GPU_INFO = None
    _GPU_QUERY_TIME = now
    return None


def get_fps():
    """Return current FPS from StarChart, or 0."""
    sc = _star_chart()
    if sc is None:
        return 0
    try:
        elapsed = sc._last_paint_ms
        if elapsed > 0:
            return round(1000.0 / elapsed, 1)
        return 0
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
