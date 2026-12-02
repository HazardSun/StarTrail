"""User-initiated optical camera capture. Publish only the most recent frame."""

import time


def capture_camera(index, reference, state):
    cap = None
    try:
        import cv2

        from app.api.observing_image import ReferenceMatcher, registered_marks

        matcher = ReferenceMatcher(reference) if reference else None
        stop = state["stop"]
        if stop.is_set():
            return
        cap = cv2.VideoCapture(index)
        if not cap.isOpened():
            raise OSError("摄像头打开失败，请检查设备序号和权限")
        while not stop.is_set():
            started = time.monotonic()
            ok, bgr = cap.read()
            if not ok or bgr is None:
                raise OSError("摄像头读取中断")
            h, w = bgr.shape[:2]
            scale = min(1, 1280 / max(h, w))
            if scale < 1:
                bgr = cv2.resize(
                    bgr, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA
                )
            stars, targets = [], []
            text = "实时摄像头 · 导入同一星场的已解算 FITS 可启用叠加"
            if matcher:
                gray = (
                    bgr if bgr.ndim == 2
                    else cv2.cvtColor(
                        bgr,
                        cv2.COLOR_BGRA2GRAY if (bgr.ndim == 3 and bgr.shape[2] == 4)
                        else cv2.COLOR_BGR2GRAY,
                    )
                )
                solution = matcher.register(gray)
                if solution is None:
                    text = "实时摄像头 · 同一星场的有效匹配不足，等待配准"
                else:
                    stars = registered_marks(reference.stars, solution, bgr.shape)
                    targets = registered_marks(state["target"], solution, bgr.shape)
                    text = f"实时配准 · {solution[2]} 个匹配内点 · RMS {solution[3]:.2f} px"
            rgb = (
                cv2.cvtColor(bgr, cv2.COLOR_GRAY2RGB) if bgr.ndim == 2
                else cv2.cvtColor(
                    bgr,
                    cv2.COLOR_BGRA2RGB if (bgr.ndim == 3 and bgr.shape[2] == 4)
                    else cv2.COLOR_BGR2RGB,
                )
            )
            with state["lock"]:
                state["latest"] = rgb, stars, targets, text
            stop.wait(max(0, 0.12 - (time.monotonic() - started)))
    except Exception as exc:  # noqa: BLE001 - deliver capture/backend errors to Qt
        with state["lock"]:
            state["latest"] = None, [], [], str(exc)
    finally:
        if cap is not None:
            cap.release()
