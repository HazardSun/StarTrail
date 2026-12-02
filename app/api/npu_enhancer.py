"""Run the bundled RGB denoiser on DirectML or CPU, with a NumPy fallback."""
from __future__ import annotations

import time
import threading
import logging
from pathlib import Path
from enum import Enum
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    import numpy as np

_CPU_PROVIDER = "CPUExecutionProvider"
_DML_PROVIDER = "DmlExecutionProvider"
# On the Radeon 780M transfers cost more than inference saves on small previews.
_DML_MIN_PIXELS = 1024 * 768
_sessions = {}
_MODEL_PATH = Path(__file__).parent.parent.parent / "data" / "models" / "denoiser.onnx"
_model_lock = threading.Lock()
_dml_run_lock = threading.Lock()


class DeviceType(Enum):
    # DirectML 只是执行后端；它可能跑在 GPU 或 NPU 上，不能直接宣称“NPU”。
    NPU = "DirectML"
    CPU = "CPU"
    NONE = "N/A"


@dataclass
class EnhancementStats:
    device: DeviceType = DeviceType.NONE
    latency_ms: float = 0.0
    running: bool = False
    frames_processed: int = 0


_stats = EnhancementStats()
_lock = threading.Lock()


def detect_device() -> DeviceType:
    try:
        import onnxruntime
        providers = onnxruntime.get_available_providers()
        if "DmlExecutionProvider" in providers:
            return DeviceType.NPU
        return DeviceType.CPU
    except Exception:
        return DeviceType.NONE


def _load_model(provider):
    if not _MODEL_PATH.is_file():
        return None
    try:
        import onnxruntime
        if provider not in onnxruntime.get_available_providers():
            return None
        opts = onnxruntime.SessionOptions()
        if provider == _DML_PROVIDER:
            opts.enable_mem_pattern = False
            opts.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
        session = onnxruntime.InferenceSession(str(_MODEL_PATH), opts, providers=[provider])
        if session.get_providers()[0] == provider:
            session.disable_fallback()
            return session
    except ImportError:
        pass
    except Exception:
        logging.getLogger(__name__).warning("增强模型无法使用 %s", provider, exc_info=True)
    return None


def _ensure_model(provider):
    with _model_lock:
        if provider not in _sessions:
            _sessions[provider] = _load_model(provider)
        return _sessions[provider]


def _bilateral_filter_np(img: np.ndarray, d: int = 3, sigma_color: float = 30.0) -> np.ndarray:
    """Filter the interior in strips to bound scratch memory on full-size frames."""
    import numpy as np
    h, w = img.shape[:2]
    half = d // 2
    out = np.clip(img, 0, 255).astype(np.uint8) if img.dtype != np.uint8 else img.copy()
    if half == 0 or min(h, w) < d:
        return out
    for y in range(half, h - half, 64):
        end = min(y + 64, h - half)
        strip = img[y-half:end+half].astype(np.float32)
        center = strip[half:half+end-y, half:w-half]
        weighted = np.zeros_like(center)
        total = np.zeros(center.shape[:2], dtype=np.float32)
        for dy in range(d):
            for dx in range(d):
                near = strip[dy:dy+end-y, dx:dx+w-2*half]
                diff = near - center
                distance = np.einsum("ijk,ijk->ij", diff, diff)
                spatial = np.exp(-((dy-half)**2 + (dx-half)**2) / 2.)
                weight = np.exp(distance * (-.5 / sigma_color**2)) * np.float32(spatial)
                weighted += near * weight[:, :, None]
                total += weight
        out[y:end, half:w-half] = np.clip(weighted / total[:, :, None], 0, 255)
    return out


def _sharpen_np(img: np.ndarray, strength: float = 0.3) -> np.ndarray:
    """CPU box-blur unsharp mask fallback."""
    import numpy as np
    k = 3
    pad = k // 2
    padded = np.pad(img.astype(np.float32), ((pad, pad), (pad, pad), (0, 0)), mode='edge')
    h, w = img.shape[:2]
    blurred = np.zeros_like(img, dtype=np.float32)
    for i in range(k):
        for j in range(k):
            blurred += padded[i:i+h, j:j+w]
    blurred /= (k * k)
    sharpened = img.astype(np.float32) + strength * (img.astype(np.float32) - blurred)
    return np.clip(sharpened, 0, 255).astype(np.uint8)


def _run_onnx_inference(rgb: np.ndarray, session, provider) -> np.ndarray:
    """Use the session's execution provider with host-side NumPy inputs and outputs."""
    import numpy as np
    tensor = np.array(rgb.transpose(2, 0, 1)[None], dtype=np.float32, copy=True, order="C")
    tensor /= 255.0
    if provider == _DML_PROVIDER:
        with _dml_run_lock:
            output, = session.run(["output"], {"input": tensor})
    else:
        output, = session.run(["output"], {"input": tensor})
    return np.clip(output[0].transpose(1, 2, 0) * 255.0, 0, 255).astype(np.uint8)


def enhance_frame(frame: np.ndarray, scale: float = 1.0) -> np.ndarray:
    """Enhance an RGB(A) image and preserve its alpha channel."""
    global _stats
    t0 = time.perf_counter()

    if frame is None or not hasattr(frame, "shape") or frame.size == 0:
        return frame

    # 只处理 HxWxC 的彩色帧：灰度 (2D) / 体数据 (4D) 直接原样返回，
    # 否则 frame.shape[2] 会抛 IndexError 并把异常抛回渲染循环。
    if frame.ndim != 3 or frame.shape[2] not in (3, 4):
        return frame

    import numpy as np
    rgb = frame[:, :, :3]
    alpha = frame[:, :, 3:4] if frame.shape[2] == 4 else None

    enhanced = None
    device = DeviceType.CPU
    large = frame.shape[0] * frame.shape[1] >= _DML_MIN_PIXELS
    for provider in ((_DML_PROVIDER, _CPU_PROVIDER) if large else (_CPU_PROVIDER,)):
        session = _ensure_model(provider)
        if session is None:
            continue
        try:
            enhanced = _run_onnx_inference(rgb, session, provider)
            if provider == _DML_PROVIDER:
                device = DeviceType.NPU
            break
        except Exception:
            logging.getLogger(__name__).warning("%s 增强推理失败", provider, exc_info=True)
            if provider == _DML_PROVIDER:
                with _model_lock:
                    _sessions[provider] = None
    if enhanced is not None:
        rgb = enhanced
    else:
        rgb = _bilateral_filter_np(rgb, d=3, sigma_color=25.0)
        rgb = _sharpen_np(rgb, strength=0.25)

    # Upscale（rgb 双线性、alpha 最近邻，二者共用同一组索引以保证尺寸严格一致）
    if scale > 1.0:
        try:
            h, w = rgb.shape[:2]
            nh, nw = max(1, int(h * scale)), max(1, int(w * scale))
            y = np.linspace(0, h - 1, nh)
            x = np.linspace(0, w - 1, nw)
            y0 = y.astype(np.int32)
            x0 = x.astype(np.int32)
            y1 = np.minimum(y0 + 1, h - 1)
            x1 = np.minimum(x0 + 1, w - 1)
            ya = y - y0
            xa = x - x0
            rgb = (
                rgb[y0][:, x0] * (1 - ya)[:, None, None] * (1 - xa)[None, :, None] +
                rgb[y0][:, x1] * (1 - ya)[:, None, None] * xa[None, :, None] +
                rgb[y1][:, x0] * ya[:, None, None] * (1 - xa)[None, :, None] +
                rgb[y1][:, x1] * ya[:, None, None] * xa[None, :, None]
            ).astype(np.uint8)
            if alpha is not None:
                # Round to the closest source pixel at the same coordinates as RGB.
                alpha = alpha[(y + .5).astype(np.intp)][:, (x + .5).astype(np.intp)]
        except Exception:
            # 放大失败时回退为不放大，但必须保证 rgb / alpha 尺寸仍然一致
            if alpha is not None and alpha.shape[:2] != rgb.shape[:2]:
                alpha = None

    if alpha is not None and alpha.shape[:2] == rgb.shape[:2]:
        result = np.concatenate([rgb, alpha], axis=2)
    else:
        result = rgb

    elapsed = (time.perf_counter() - t0) * 1000
    with _lock:
        _stats.latency_ms = round(elapsed, 1)
        _stats.frames_processed += 1
        _stats.running = True
        _stats.device = device

    return result


class AsyncEnhancer:
    """异步增强：提交帧 → 后台线程推理 → 主线程回调。

    使用 ``background_worker.run_in_background`` 而非裸 threading.Thread，
    保证 callback 一定在主线程触发，规避工作线程直接调 setPixmap 等
    Qt 接口导致的偶发崩溃（曾在 onnxruntime 推理慢路径上触发）。
    """

    def __init__(self):
        self._in_flight = False

    def submit(self, frame: np.ndarray, scale: float, callback: Callable):
        from app.core.shutdown import is_shutting_down

        if self._in_flight or frame is None or is_shutting_down():
            return
        self._in_flight = True
        try:
            # 拷贝再传：调用方可能在回调前复用 frame 缓冲区
            snapshot = frame.copy()
        except Exception:
            self._in_flight = False
            raise
        try:
            from app.core.background_worker import run_in_background
        except Exception:
            # 测试/脱离 Qt 时退化为同步
            self._in_flight = False
            callback(enhance_frame(snapshot, scale))
            return

        def _on_done(result):
            self._in_flight = False
            try:
                callback(result)
            except Exception:
                pass

        def _on_err(_):
            self._in_flight = False

        if is_shutting_down():
            self._in_flight = False
            return
        try:
            run_in_background(
                enhance_frame,
                args=(snapshot, scale),
                on_finished=_on_done,
                on_error=_on_err,
            )
        except Exception:
            self._in_flight = False
            raise


def get_stats() -> EnhancementStats:
    with _lock:
        return EnhancementStats(
            device=_stats.device,
            latency_ms=_stats.latency_ms,
            running=_stats.running,
            frames_processed=_stats.frames_processed,
        )


def check_backend(require_directml=False):
    """Exercise the installed model and native provider from the frozen executable."""
    import platform
    import sys
    import numpy as np
    import onnxruntime as ort

    if (sys.platform == "win32" and platform.machine() == "AMD64"
            and sys.implementation.name == "cpython" and (3, 11) <= sys.version_info[:2] < (3, 15)):
        import ctypes
        capi = Path(ort.__file__).parent / "capi"
        ctypes.WinDLL(str(capi / "DirectML.dll"))
        if _DML_PROVIDER not in ort.get_available_providers():
            raise RuntimeError("Windows x64 安装包缺少 DirectML 执行后端")

    rng = np.random.default_rng(51)
    frame = rng.integers(0, 256, (768, 1024, 3), dtype=np.uint8)
    cpu = _ensure_model(_CPU_PROVIDER)
    if cpu is None:
        raise RuntimeError("无法载入 CPU 降噪模型")
    reference = _run_onnx_inference(frame, cpu, _CPU_PROVIDER)
    if reference.shape != frame.shape or np.array_equal(reference, frame):
        raise RuntimeError("CPU 降噪模型返回无效图像")
    if require_directml:
        result = enhance_frame(frame)
        if get_stats().device != DeviceType.NPU:
            raise RuntimeError("降噪模型未在 DirectML 上运行")
        if result.shape != reference.shape or np.abs(result.astype(np.int16) - reference).max() > 1:
            raise RuntimeError("DirectML 降噪结果与 CPU 参考值不符")


def reset_stats():
    with _lock:
        _stats.latency_ms = 0.0
        _stats.frames_processed = 0
        _stats.running = False
