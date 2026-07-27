from PySide6.QtCore import QObject, Signal, Slot, QRunnable, QThreadPool, QTimer, Qt
from PySide6.QtWidgets import QApplication

# Use at most 2 background threads to avoid oversubscribing the NPU/GPU
QThreadPool.globalInstance().setMaxThreadCount(2)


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
        ok, data = payload
        try:
            if ok:
                if self._on_finished:
                    self._on_finished(data)
            else:
                if self._on_error:
                    self._on_error(data)
        except Exception:
            pass
        finally:
            # 回调执行完毕后再销毁自身（及其子对象 _TaskSignals），避免重复回收
            self.deleteLater()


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
            self._signals.finished.emit((True, result))
        except Exception as e:
            self._signals.finished.emit((False, e))


def run_in_background(target, on_finished=None, on_error=None, args=None, kwargs=None):
    """Run `target(*args, **kwargs)` in a background thread via QThreadPool.

    用户回调 ``on_finished`` / ``on_error`` 会通过常驻主线程的 ``_Relay`` 在主线程执行，
    避免在子线程中直接操作 GUI 控件。调用方写法保持不变。
    """
    signals = _TaskSignals()
    relay = _Relay(on_finished, on_error)
    # 生命周期与 relay 绑定：relay 销毁时自动清理 signals
    signals.setParent(relay)

    task = _Task(target, args or (), kwargs or {}, signals)
    signals.finished.connect(relay._dispatch, Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(task)


class DebouncedRunner:
    """Debounce repeated calls: only the last call within `delay_ms` runs."""

    def __init__(self, delay_ms=2000):
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fire)
        self._delay = delay_ms
        self._pending_fn = None

    def schedule(self, fn, args=None, kwargs=None):
        self._pending_fn = (fn, args or (), kwargs or {})
        self._timer.start(self._delay)

    def _fire(self):
        if self._pending_fn:
            fn, args, kwargs = self._pending_fn
            self._pending_fn = None
            run_in_background(fn, args=args, kwargs=kwargs)

    def cancel(self):
        self._timer.stop()
        self._pending_fn = None
