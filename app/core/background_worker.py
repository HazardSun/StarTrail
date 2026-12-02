import threading
import time
import traceback

from PySide6.QtCore import QObject, Signal, Slot, QRunnable, QThread, QThreadPool, Qt
from PySide6.QtWidgets import QApplication
from app.core.shutdown import is_shutting_down

# Overlap independent I/O while keeping separate scene and selection workers.
QThreadPool.globalInstance().setMaxThreadCount(max(2, min(6, QThread.idealThreadCount() - 1)))
_SCENE_POOL = QThreadPool()
_SCENE_POOL.setMaxThreadCount(2)
# A clicked aircraft should not queue behind weather, TLE or encyclopedia downloads.
_IDENTITY_POOL = QThreadPool()
_IDENTITY_POOL.setMaxThreadCount(2)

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
        super().__init__(app if app and app.thread() == QThread.currentThread() else None)
        self._on_finished = on_finished
        self._on_error = on_error

    def cancel(self):
        self._on_finished = None
        self._on_error = None

    @Slot(object)
    def _dispatch(self, payload):
        # 注意：所有提前退出的分支都必须留在 try 内部，否则 finally 不会执行，
        # relay 会永久留在 _ALIVE 里（内存泄漏），且调用方的 "_in_flight" 之类
        # 的状态位永远得不到清理（例如 NPU 增强会永久停摆）。
        try:
            # 退出流程中不触碰可能已销毁的 Qt 对象，避免崩溃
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
        if is_shutting_down():
            return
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


def _submit(pool, target, on_finished=None, on_error=None, args=None, kwargs=None):
    if is_shutting_down():
        return

    signals = _TaskSignals()
    relay = _Relay(on_finished, on_error)
    signals.setParent(relay)
    app = QApplication.instance()
    if app is not None and relay.thread() != app.thread():
        # Jobs submitted by a pool thread still deliver their callbacks on the GUI
        # event loop. Move the relay together with its child before starting work.
        relay.moveToThread(app.thread())
    with _ALIVE_LOCK:
        _ALIVE.add(relay)

    task = _Task(target, args or (), kwargs or {}, signals)
    signals.finished.connect(relay._dispatch, Qt.ConnectionType.QueuedConnection)
    try:
        pool.start(task)
    except Exception:
        with _ALIVE_LOCK:
            _ALIVE.discard(relay)
        relay.deleteLater()
        raise


def run_in_background(target, on_finished=None, on_error=None, args=None, kwargs=None):
    """Run `target(*args, **kwargs)` in the shared network/general pool."""
    _submit(QThreadPool.globalInstance(), target, on_finished, on_error, args, kwargs)


def run_scene_background(target, on_finished=None, on_error=None, args=None, kwargs=None):
    """Run a scene computation in a dedicated pool so network tasks cannot starve it."""
    _submit(_SCENE_POOL, target, on_finished, on_error, args, kwargs)


def run_identity_background(target, on_finished=None, on_error=None, args=None):
    _submit(_IDENTITY_POOL, target, on_finished, on_error, args)


def cancel_all(timeout_ms: int = 1500):
    """清空排队任务并等待在跑的任务收尾（最多 ``timeout_ms`` 毫秒）。

    退出前调用，避免线程池里残留回调 emit 到已销毁的 Qt 对象。

    所有线程池共享同一个截止时间，排队任务的回调与界面引用一起释放。
    """
    pools = (QThreadPool.globalInstance(), _SCENE_POOL, _IDENTITY_POOL)
    for pool in pools:
        try:
            pool.clear()
        except Exception:
            pass
    deadline = time.monotonic() + max(0, timeout_ms) / 1000
    done = all(pool.waitForDone(max(0, int((deadline - time.monotonic()) * 1000)))
               for pool in pools)
    # clear() 移除的排队任务不会发 finished；已投递的回调也不应再持有视图。
    with _ALIVE_LOCK:
        relays = tuple(_ALIVE)
        _ALIVE.clear()
    for relay in relays:
        relay.cancel()
        if done:
            relay.deleteLater()
        # 超时后仍在执行的 worker 需要 relay 的子信号对象。Qt 应用或其后的
        # _dispatch 会负责释放它，此处只解除对界面的引用。
    return done
