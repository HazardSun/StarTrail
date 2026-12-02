import numpy as np
import pytest
from unittest.mock import Mock

from app.api import npu_enhancer


def test_cpu_model_output_reaches_caller_and_preserves_alpha(monkeypatch):
    ort = pytest.importorskip("onnxruntime")
    session = ort.InferenceSession(str(npu_enhancer._MODEL_PATH), providers=["CPUExecutionProvider"])
    monkeypatch.setattr(npu_enhancer, "_sessions", {npu_enhancer._CPU_PROVIDER: session})
    image = np.random.default_rng(17).integers(0, 256, (16, 24, 4), dtype=np.uint8)
    tensor = np.ascontiguousarray(image[:, :, :3].transpose(2, 0, 1)[None], dtype=np.float32) / 255
    output, = session.run(["output"], {"input": tensor})
    expected = np.clip(output[0].transpose(1, 2, 0) * 255, 0, 255).astype(np.uint8)
    result = npu_enhancer.enhance_frame(image)
    np.testing.assert_array_equal(result[:, :, :3], expected)
    np.testing.assert_array_equal(result[:, :, 3], image[:, :, 3])


def test_small_preview_skips_directml_and_failed_large_frame_retries_on_cpu(monkeypatch):
    ort = pytest.importorskip("onnxruntime")
    cpu = ort.InferenceSession(str(npu_enhancer._MODEL_PATH), providers=["CPUExecutionProvider"])
    dml = Mock()
    dml.run.side_effect = RuntimeError("device removed")
    load = Mock(side_effect=lambda provider: cpu if provider == npu_enhancer._CPU_PROVIDER else dml)
    monkeypatch.setattr(npu_enhancer, "_sessions", {})
    monkeypatch.setattr(npu_enhancer, "_load_model", load)
    image = np.random.default_rng(18).integers(0, 256, (32, 48, 4), dtype=np.uint8)
    original = image.copy()
    expected = npu_enhancer.enhance_frame(image)
    load.assert_called_once_with(npu_enhancer._CPU_PROVIDER)
    monkeypatch.setattr(npu_enhancer, "_DML_MIN_PIXELS", image.shape[0] * image.shape[1])
    for _ in range(2):
        np.testing.assert_array_equal(npu_enhancer.enhance_frame(image), expected)
        assert npu_enhancer.get_stats().device == npu_enhancer.DeviceType.CPU
    dml.run.assert_called_once()
    np.testing.assert_array_equal(image, original)
