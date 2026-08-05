import threading
import traceback

from PySide6.QtCore import QObject, Signal, Slot, QRunnable, QThreadPool, Qt
from PySide6.QtWidgets import QApplication

# Use at most 2 background threads to avoid oversubscribing the NPU/GPU
QThreadPool.globalInstance().setMaxThreadCount(2)

# 强引用所有活跃的 _Relay，防止其在 run_in_background 返回后被 Python GC 回收
# （否则 C++ 对象被销毁、QueuedConnection 信号丢失，后台任务回调永不触发）。
# _ALIVE 同时被后台 run() 线程（discard）和主线程 relay 构造期（add）操作，
# 必须用锁保护，否则偶发 RuntimeError。
_ALIVE = set()
_ALIVE_LOCK = threading.Lock()


class _Relay(QObject):
    """主线程桥接对象。

    后台 worker 在子线程 emit ``finished`` 信号（payload 为 ``(ok, data)``），
    本对象通过 QueuedConnection 在主线程执行 ``_dispatch`` 槽，再调用用户传入的
    ``on_finished`` / ``on_error`` 回调，从而保证 GUI 操作一定发生在主线程，
    避免在工作线程里直接操作控件导致的偶发崩溃 / 画面撕裂。
    """

    def __init__(self, on_finished, on_error):
        app = QApplication.instance()
        super().__init__(app if app else None)
        self._on_finished = on_finished
        self._on_error = on_error

    @Slot(object)
    def _dispatch(self, payload):
        # 注意：所有提前退出的分支都必须留在 try 内部，否则 finally 不会执行，
        # relay 会永久留在 _ALIVE 里（内存泄漏），且调用方的 "_in_flight" 之类
        # 的状态位永远得不到清理（例如 NPU 增强会永久停摆）。
        try:
            # 退出流程中不触碰可能已销毁的 Qt 对象，避免崩溃
            from app.core.shutdown import is_shutting_down
            if is_shutting_down():
                return
            try:
                ok, data = payload
            except (TypeError, ValueError):
                traceback.print_exc()
                return
            if ok:
                if self._on_finished:
                    self._on_finished(data)
            else:
                if self._on_error:
                    self._on_error(data)
        except Exception:
            # 回调内异常不应被静默吞掉，打印到 stderr 便于排查
            traceback.print_exc()
        finally:
            # 回调执行完毕后再销毁自身（及其子对象 _TaskSignals），避免重复回收
            with _ALIVE_LOCK:
                _ALIVE.discard(self)
            try:
                self.deleteLater()
            except RuntimeError:
                # 底层 C++ 对象已被销毁（退出竞态），忽略
                pass


class _TaskSignals(QObject):
    finished = Signal(object)


class _Task(QRunnable):
    def __init__(self, target, args, kwargs, signals):
        super().__init__()
        self._target = target
        self._args = args
        self._kwargs = kwargs
        self._signals = signals

    def run(self):
        try:
            result = self._target(*self._args, **self._kwargs)
            try:
                self._signals.finished.emit((True, result))
            except Exception:
                pass
        except Exception as e:
            try:
                self._signals.finished.emit((False, e))
            except Exception:
                pass


def run_in_background(target, on_finished=None, on_error=None, args=None, kwargs=None):
    """Run `target(*args, **kwargs)` in a background thread via QThreadPool.

    用户回调 ``on_finished`` / ``on_error`` 会通过常驻主线程的 ``_Relay`` 在主线程执行，
    避免在子线程中直接操作 GUI 控件。调用方写法保持不变。
    """
    # 退出流程中不再派发新任务：此时事件循环即将停止，QueuedConnection 的
    # 回调不会再被投递，relay 会永久滞留在 _ALIVE 中造成泄漏。
    try:
        from app.core.shutdown import is_shutting_down
        if is_shutting_down():
            return
    except Exception:
        pass

    signals = _TaskSignals()
    relay = _Relay(on_finished, on_error)
    # 生命周期与 relay 绑定：relay 销毁时自动清理 signals
    signals.setParent(relay)
    # 强引用，防止 run_in_background 返回后 relay 被 GC 回收导致信号丢失
    with _ALIVE_LOCK:
        _ALIVE.add(relay)

    task = _Task(target, args or (), kwargs or {}, signals)
    signals.finished.connect(relay._dispatch, Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(task)


def cancel_all(timeout_ms: int = 1500):
    """清空排队任务并等待在跑的任务收尾（最多 ``timeout_ms`` 毫秒）。

    退出前调用，避免线程池里残留回调 emit 到已销毁的 Qt 对象。

    等待被切成若干小片，一旦线程池提前跑完就立即返回，避免关闭窗口时固定卡住
    整整数秒（此前是一次性 ``waitForDone(3000)``，即便任务早就结束也照等）。
    ``_dispatch`` 已有 ``is_shutting_down`` 守卫，因此这里不需要等到绝对干净。
    """
    pool = QThreadPool.globalInstance()
    try:
        pool.clear()
    except Exception:
        pass
    slice_ms = 100
    waited = 0
    while waited < timeout_ms:
        if pool.waitForDone(slice_ms):
            return True
        waited += slice_ms
    # 超时后同步清理强引用集合，避免残留 relay 拖着回调对象不放
    with _ALIVE_LOCK:
        _ALIVE.clear()
    return False
