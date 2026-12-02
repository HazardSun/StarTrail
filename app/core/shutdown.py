"""全局退出标志 + 安全的延迟调用。

关闭主窗口时，仍有大量 ``QTimer.singleShot`` 延迟回调与 background_worker 的
主线程回调在事件队列里排队。若窗口/控件已被销毁后再执行这些回调，会触发
``RuntimeError: wrapped C/C++ object ... has been deleted`` 崩溃。

本模块提供：
- ``set_shutting_down()`` / ``is_shutting_down()``：主线程 closeEvent 在退出早期
  置位，所有延迟回调与后台回调据此跳过对已销毁对象的操作。
- ``safe_single_shot(ms, fn)``：``QTimer.singleShot`` 的安全封装，退出后自动跳过。
"""

from __future__ import annotations

import threading
import traceback

_SHUTTING_DOWN = threading.Event()


def set_shutting_down(value: bool = True) -> None:
    if value:
        _SHUTTING_DOWN.set()
    else:
        _SHUTTING_DOWN.clear()


def is_shutting_down() -> bool:
    return _SHUTTING_DOWN.is_set()


def wait_for_shutdown(timeout: float) -> bool:
    """Allow a pending retry to wake as soon as the application closes."""
    return _SHUTTING_DOWN.wait(timeout)


def safe_single_shot(ms: int, fn) -> None:
    """``QTimer.singleShot`` 的退出安全封装。

    - 若**当前**已处于退出流程，直接不注册定时器（省掉一次无谓排队）。
    - 若回调触发时才进入退出流程，回调直接丢弃。
    - 回调自身抛出的异常在这里兜住：定时器槽里的异常会穿透 Qt 事件循环，
      在部分平台上直接终止进程，且堆栈往往丢失上下文。
    """
    if is_shutting_down():
        return

    def _wrapped():
        if is_shutting_down():
            return
        try:
            fn()
        except RuntimeError as e:
            # 目标控件的 C++ 对象已析构（关闭竞态），属预期情况，静默跳过
            if "已被删除" in str(e) or "has been deleted" in str(e):
                return
            traceback.print_exc()
        except Exception:
            traceback.print_exc()

    try:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(ms, _wrapped)
    except Exception:
        traceback.print_exc()
