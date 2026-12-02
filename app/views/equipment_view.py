"""Connected telescope, solved FITS reference and registered camera preview."""

import threading
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.api.alpaca_mount import AlpacaMount
from app.config import config


class ImageCanvas(QLabel):
    picked = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.source = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(240)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)

    def show_frame(self, pixmap):
        self.source = pixmap
        self.setPixmap(
            pixmap.scaled(
                max(1, self.width()),
                max(1, self.height()),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.source is not None:
            self.show_frame(self.source)

    def mousePressEvent(self, event):
        shown = self.pixmap()
        if event.button() == Qt.MouseButton.LeftButton and shown and not shown.isNull():
            size = shown.deviceIndependentSize()
            fx = (event.position().x() - (self.width() - size.width()) / 2) / size.width()
            fy = (event.position().y() - (self.height() - size.height()) / 2) / size.height()
            if 0 <= fx < 1 and 0 <= fy < 1:
                self.picked.emit(fx, fy)
        super().mousePressEvent(event)


class EquipmentView(QWidget):
    pointing_changed = Signal(float, float)
    _result = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("view")
        self.mount = self.image = self._latest_pixmap = None
        self._reading = self._moving = self._submitting = False
        self._owns_motion = False
        self._closed = False
        self._motion_token = threading.Event()
        self._owned_token = None
        self._open_token = None
        self._camera = None
        self._capture_thread = None
        self._preview_frame = None
        self._enhanced_pixels = None
        self._preview_revision = 0
        self._denoise_busy = False
        self._observed = 0
        self._ephemeris_key = None
        self._result.connect(self._dispatch, Qt.ConnectionType.QueuedConnection)
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        content = QVBoxLayout(body)
        content.addWidget(QLabel("<h2>器材与实拍</h2>"))
        target_box = QGroupBox("构图目标 · ICRS 赤经 / 赤纬")
        row = QHBoxLayout(target_box)
        self.target_name = QLineEdit("目标")
        row.addWidget(self.target_name)
        self.ra = self._angle(row, "赤经", 0, 359.999999)
        self.dec = self._angle(row, "赤纬", -90, 90)
        content.addWidget(target_box)

        mount_box = QGroupBox("ASCOM Alpaca 望远镜")
        m = QVBoxLayout(mount_box)
        row = QHBoxLayout()
        self.endpoint = QLineEdit(
            str(config.pro_settings.get("alpaca_endpoint", "http://127.0.0.1:11111"))
        )
        row.addWidget(self.endpoint)
        row.addWidget(QLabel("设备编号"))
        self.device = QSpinBox()
        self.device.setRange(0, 65535)
        saved = config.pro_settings.get("alpaca_device", 0)
        self.device.setValue(saved if type(saved) is int else 0)
        row.addWidget(self.device)
        self.link = self._button(row, "连接望远镜", self._toggle_mount)
        m.addLayout(row)
        row = QHBoxLayout()
        self.follow = QCheckBox("星图跟随望远镜")
        row.addWidget(self.follow)
        self.go = self._button(row, "GoTo 构图目标…", self._goto)
        self.abort = self._button(row, "中止运动", self._abort)
        self.go.setEnabled(False)
        self.abort.setEnabled(False)
        m.addLayout(row)
        self.mount_status = QLabel("尚未连接")
        self.mount_status.setTextFormat(Qt.TextFormat.PlainText)
        self.mount_status.setWordWrap(True)
        m.addWidget(self.mount_status)
        self.motion_status = QLabel("")
        self.motion_status.setTextFormat(Qt.TextFormat.PlainText)
        self.motion_status.setWordWrap(True)
        m.addWidget(self.motion_status)
        content.addWidget(mount_box)

        img_box = QGroupBox("实拍星图")
        img = QVBoxLayout(img_box)
        row = QHBoxLayout()
        self._button(row, "打开已解算 FITS", self._open_fits)
        self.from_center = self._button(row, "使用图像中心作目标", self._use_center)
        self.from_center.setEnabled(False)
        row.addStretch()
        img.addLayout(row)
        row = QHBoxLayout()
        self.camera_index = QSpinBox()
        self.camera_index.setRange(0, 64)
        row.addWidget(QLabel("摄像头序号"))
        row.addWidget(self.camera_index)
        self.capture = self._button(row, "开启摄像头", self._toggle_camera)
        self.denoise = QCheckBox("预览降噪")
        self.denoise.setToolTip("对显示和导出的预览图降噪。WCS 选点与摄像头配准使用原图。")
        self.denoise.toggled.connect(self._toggle_denoise)
        row.addWidget(self.denoise)
        img.addLayout(row)
        help_label = QLabel(
            "载入带天球 WCS 的二维 FITS，可点击图像选择构图目标。摄像头拍到相同星场并匹配成功时，会叠加星名和目标。"
        )
        help_label.setWordWrap(True)
        img.addWidget(help_label)
        self.photo_status = QLabel("可导入参考图，也可直接打开摄像头预览。")
        self.photo_status.setTextFormat(Qt.TextFormat.PlainText)
        self.photo_status.setWordWrap(True)
        img.addWidget(self.photo_status)
        self.canvas = ImageCanvas()
        self.canvas.picked.connect(self._picked)
        img.addWidget(self.canvas)
        row = QHBoxLayout()
        self.save_image = self._button(row, "保存当前画面 PNG", self._save_png)
        self.save_image.setEnabled(False)
        row.addStretch()
        img.addLayout(row)
        content.addWidget(img_box)
        content.addStretch()

        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._tick)
        for spin in (self.ra, self.dec):
            spin.valueChanged.connect(self._manual_target_changed)
        self.target_name.editingFinished.connect(self._target_changed)
        self._target_marks = []
        from PySide6.QtWidgets import QApplication

        QApplication.instance().aboutToQuit.connect(self.shutdown)

    @staticmethod
    def _button(row, label, callback):
        b = QPushButton(label)
        row.addWidget(b)
        b.clicked.connect(callback)
        return b

    @staticmethod
    def _angle(row, label, lo, hi):
        row.addWidget(QLabel(label))
        spin = QDoubleSpinBox()
        spin.setDecimals(6)
        spin.setRange(lo, hi)
        spin.setSuffix("°")
        row.addWidget(spin)
        return spin

    def set_target(self, name, ra_deg, dec_deg, ephemeris_key=None):
        self._ephemeris_key = ephemeris_key
        for widget in (self.ra, self.dec):
            widget.blockSignals(True)
        self.target_name.setText(str(name))
        self.ra.setValue(float(ra_deg) % 360)
        self.dec.setValue(float(dec_deg))
        for widget in (self.ra, self.dec):
            widget.blockSignals(False)
        self._target_changed()

    def _manual_target_changed(self):
        self._ephemeris_key = None
        self._target_changed()

    def _target_changed(self):
        if self.image is None:
            return
        target = (self.target_name.text() or "目标", self.ra.value(), self.dec.value())
        self._target_marks = self.image.marks([target])
        if self._camera is not None:
            self._camera["target"] = self._target_marks
        else:
            self._show_reference()

    def _job(self, action, done, failed):
        def run():
            try:
                payload = done, action()
            except Exception as exc:  # noqa: BLE001 - marshal worker errors to the GUI
                payload = failed, str(exc)
            try:
                self._result.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=run, daemon=True).start()

    @Slot(object)
    def _dispatch(self, payload):
        if self._closed:
            return
        callback, value = payload
        callback(value)

    def _toggle_mount(self):
        if self.mount is not None:
            if self._moving or self._submitting:
                self.motion_status.setText("请等待运动完成或中止")
                return
            mount = self.mount
            self.link.setEnabled(False)
            self.go.setEnabled(False)
            self.abort.setEnabled(False)
            self._job(
                lambda: mount.call("PUT", "connected", Connected="false"),
                lambda _: self._unlinked("已断开连接"),
                self._disconnect_error,
            )
            return
        try:
            mount = AlpacaMount(self.endpoint.text(), self.device.value())
        except ValueError as exc:
            self.mount_status.setText(str(exc))
            return
        self.mount = mount
        self.link.setEnabled(False)
        self.endpoint.setEnabled(False)
        self.device.setEnabled(False)
        self._reading = True
        self.mount_status.setText("正在连接驱动…")

        def ready(value):
            if self.mount is mount:
                self._timer.start()
                self.link.setEnabled(True)
                self.link.setText("断开连接")
                self._pointed(value)
                config.pro_settings.update(
                    alpaca_endpoint=self.endpoint.text(), alpaca_device=self.device.value()
                )
                try:
                    config.save()
                except OSError:
                    pass

        self._job(mount.connect, ready, self._unlinked)

    def _disconnect_error(self, reason):
        self._unlinked("驱动无响应，已本地断开 · " + reason)

    def _unlinked(self, reason):
        self.mount = None
        if self._camera is None:
            self._timer.stop()
        self._reading = self._moving = self._submitting = False
        self.endpoint.setEnabled(True)
        self.device.setEnabled(True)
        self.go.setEnabled(False)
        self.abort.setEnabled(False)
        self.link.setEnabled(True)
        self.link.setText("连接望远镜")
        self.mount_status.setText(reason)

    def _pointed(self, result):
        alt, az, slewing = result
        self._reading = False
        self._observed = monotonic()
        self._moving = slewing
        if not self._submitting and not slewing:
            self._owns_motion = False
        self.go.setEnabled(not slewing and not self._submitting and self.link.isEnabled())
        self.abort.setEnabled(True)
        self.mount_status.setText(
            f"高度 {alt:.3f}°，真方位 {az:.3f}° · " + ("正在运动" if slewing else "静止")
        )
        if self.follow.isChecked():
            self.pointing_changed.emit(alt, az)

    def _goto(self):
        mount = self.mount
        if not mount or not self.go.isEnabled():
            return
        ra, dec = self.ra.value(), self.dec.value()
        key = self._ephemeris_key
        pointing_note = ("移动天体将按驱动地点和发送时刻重算。\n" if key else "")
        desc = (
            f"即将移动望远镜到「{self.target_name.text()}」\n"
            f"构图赤经 {ra:.6f}°　赤纬 {dec:.6f}°\n{pointing_note}"
            f"驱动 {self.endpoint.text()} / {self.device.value()}\n请确认现场空间、线缆和驱动限位。"
        )
        if (
            QMessageBox.question(
                self,
                "确认望远镜 GoTo",
                desc,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        token = self._motion_token = threading.Event()
        self._owned_token = token
        self._submitting = True
        self._owns_motion = True
        self.go.setEnabled(False)
        self.abort.setEnabled(True)
        self.motion_status.setText("正在核对驱动状态与目标高度…")

        def finish(message):
            if token is self._motion_token:
                self._submitting = False
                self.motion_status.setText(message)
                self._observed = 0

        self._job(
            lambda: mount.slew(ra, dec, token, ephemeris_key=key),
            lambda _: finish("驱动已接受 GoTo，请查看运动状态。"),
            finish,
        )

    def _abort(self):
        if self.mount:
            mount = self.mount
            self._motion_token.set()
            self._motion_token = threading.Event()
            self._submitting = True
            self.go.setEnabled(False)
            self.motion_status.setText("正在向驱动发送中止…")

            def done(message):
                if self.mount is mount:
                    self._submitting = False
                    self.motion_status.setText(message)
                    self._observed = 0

            self._job(mount.abort, lambda _: done("驱动已接受中止指令。"), done)

    def _tick(self):
        if (
            self.mount
            and self.link.isEnabled()
            and not self._reading
            and monotonic() - self._observed > 2
        ):
            self._reading = True
            mount, motion_epoch = self.mount, self._motion_token

            def ready(data):
                if self.mount is mount:
                    self._reading = False
                    if motion_epoch is self._motion_token:
                        self._pointed(data)

            def error(msg):
                if self.mount is mount:
                    self._reading = False
                    self._observed = monotonic()
                    self.go.setEnabled(False)
                    self.mount_status.setText("读数不可用 · " + msg)

            self._job(mount.read, ready, error)
        self._refresh_camera_frame()

    def _refresh_camera_frame(self):
        state = self._camera
        if state is not None:
            with state["lock"]:
                frame = state.get("latest")
                if frame is not None:
                    # The capture thread keeps replacing this single slot. Take the
                    # newest packet once the display worker can accept it.
                    if frame[0] is not None and self.denoise.isChecked() and self._denoise_busy:
                        return
                    state.pop("latest")
            if frame is None and monotonic() - state["last_frame"] >= 3:
                self._discard_preview()
                self.canvas.source = None
                self.canvas.clear()
                self._latest_pixmap = None
                self.save_image.setEnabled(False)
                self.photo_status.setText("等待摄像头的新画面，实时叠加已暂停")
            if frame is not None:
                state["last_frame"] = monotonic()
                pixels, stars, targets, text = frame
                if pixels is None:
                    self._stop_camera()
                    self.photo_status.setText(text)
                else:
                    self._preview(pixels, stars, targets, text)

    def _open_fits(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择已解算的星场", "", "FITS (*.fits *.fit *.fts *.fz *.gz);;所有文件 (*)"
        )
        if not path:
            return
        from app.api.observing_image import open_solved_image

        self._stop_camera()
        self._discard_preview()
        self._open_token = token = object()
        self.photo_status.setText("正在读取 WCS 与本地星表…")

        def ready(image):
            if token is self._open_token:
                self.image = image
                self.from_center.setEnabled(True)
                self._target_changed()

        def error(reason):
            if token is self._open_token:
                if self.image is not None:
                    self._show_reference()
                self.photo_status.setText("导入失败 · " + reason)

        self._job(lambda: open_solved_image(path), ready, error)

    def _picked(self, fx, fy):
        if self.image is not None and self._camera is None:
            try:
                pointing = self.image.sky_at(fx, fy)
            except ValueError as exc:
                self.photo_status.setText(str(exc))
                return
            self.set_target("实拍选点", *pointing)

    def _use_center(self):
        if self.image:
            self.set_target(self.image.filename, *self.image.center)

    def _show_reference(self):
        image = self.image
        self._preview(image.pixels, image.stars, self._target_marks)
        ra, dec = image.center
        self.photo_status.setText(
            f"{image.filename} · WCS 中心 {ra:.5f}°, {dec:.5f}° · "
            f"{image.shape[1]}×{image.shape[0]} · {len(image.stars)} 个星标 · "
            + ("目标在画面内" if self._target_marks else "目标在画面外")
        )

    def _discard_preview(self):
        self._preview_revision += 1
        self._preview_frame = self._enhanced_pixels = None

    def _toggle_denoise(self, enabled):
        self._preview_revision += 1
        self._enhanced_pixels = None
        if self._preview_frame is not None:
            if enabled:
                self._start_denoise()
            else:
                self._draw(*self._preview_frame)

    def _preview(self, pixels, stars, targets, status=None):
        if self._preview_frame is None or pixels is not self._preview_frame[0]:
            self._discard_preview()
        self._preview_frame = pixels, stars, targets, status
        if self._enhanced_pixels is not None:
            self._draw(self._enhanced_pixels, stars, targets, status)
        elif self.denoise.isChecked() and self.isVisible() and not self._closed:
            # Show the first raw frame while the model loads. For a stream, keep
            # the previous displayed frame until its successor finishes.
            if self._latest_pixmap is None or self._camera is None:
                self._draw(pixels, stars, targets, status)
            self._start_denoise()
        else:
            self._draw(pixels, stars, targets, status)

    def _start_denoise(self):
        if (self._denoise_busy or self._closed or not self.isVisible()
                or not self.denoise.isChecked() or self._preview_frame is None):
            return
        from app.core.background_worker import run_scene_background

        pixels = self._preview_frame[0]
        revision = self._preview_revision
        self._denoise_busy = True

        def enhance():
            import numpy as np
            from app.api.npu_enhancer import enhance_frame

            rgb = np.repeat(pixels[:, :, None], 3, axis=2) if pixels.ndim == 2 else pixels
            return enhance_frame(rgb)

        def finish(result):
            self._denoise_busy = False
            if self._closed or not self.isVisible() or not self.denoise.isChecked():
                return
            if revision != self._preview_revision:
                self._start_denoise()
                return
            if result is None or result.shape != (*pixels.shape[:2], 3):
                self.denoise.setChecked(False)
                self.photo_status.setText("预览降噪失败，已恢复原图。")
                return
            self._enhanced_pixels = result
            self._draw(result, *self._preview_frame[1:])
            self._refresh_camera_frame()

        run_scene_background(enhance, on_finished=finish, on_error=lambda _: finish(None))

    def _draw(self, pixels, stars, targets, status=None):
        import numpy as np

        pixels = np.ascontiguousarray(pixels)
        fmt = QImage.Format.Format_RGB888 if pixels.ndim == 3 else QImage.Format.Format_Grayscale8
        q = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0], fmt).copy()
        pixmap = QPixmap.fromImage(q)
        painter = QPainter(pixmap)
        for marks, color in ((stars, "#80e4ff"), (targets, "#ffb650")):
            painter.setPen(QPen(QColor(color), 1))
            for name, x, y in marks:
                x, y = round(x), round(y)
                painter.drawEllipse(x - 5, y - 5, 10, 10)
                painter.drawText(x + 6, y - 4, str(name))
        painter.end()
        self._latest_pixmap = pixmap
        self.canvas.show_frame(pixmap)
        self.save_image.setEnabled(True)
        if status is not None:
            self.photo_status.setText(status)

    def _save_png(self):
        pixmap = self._latest_pixmap
        if pixmap is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "保存显示的实拍画面", "观测画面.png", "PNG (*.png)"
        )
        if path and not pixmap.save(path, "PNG"):
            self.photo_status.setText("保存失败，请检查目标文件夹")

    def _toggle_camera(self):
        if self._camera is not None:
            self._stop_camera()
            return
        if self._capture_thread is not None and self._capture_thread.is_alive():
            self.photo_status.setText("正在等待驱动释放上一次摄像头连接，请稍后重试。")
            return
        from app.api.live_sky_camera import capture_camera

        self._open_token = None
        state = {
            "stop": threading.Event(),
            "lock": threading.Lock(),
            "target": self._target_marks,
            "last_frame": monotonic(),
        }
        self._camera = state
        self._discard_preview()
        self._timer.start()
        self.capture.setText("关闭摄像头")
        self.camera_index.setEnabled(False)
        self._latest_pixmap = None
        self.save_image.setEnabled(False)
        self.canvas.source = None
        self.canvas.clear()
        self.photo_status.setText("正在打开摄像头…")
        self._capture_thread = threading.Thread(
            target=capture_camera, args=(self.camera_index.value(), self.image, state), daemon=True
        )
        self._capture_thread.start()

    def _stop_camera(self, render_reference=True):
        state = self._camera
        if state is None:
            return
        state["stop"].set()
        self._camera = None
        self._discard_preview()
        if self.mount is None:
            self._timer.stop()
        self.capture.setText("开启摄像头")
        self.camera_index.setEnabled(True)
        if render_reference and self.image:
            self._show_reference()
        else:
            self.canvas.source = None
            self.canvas.clear()
            self._latest_pixmap = None
            self.save_image.setEnabled(False)
            self.photo_status.setText("摄像头已关闭")

    def hideEvent(self, event):
        self._stop_camera()
        self._discard_preview()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.image is not None and self._camera is None and not self._closed:
            self._show_reference()

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self._stop_camera(render_reference=False)
        thread = getattr(self, "_capture_thread", None)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._discard_preview()
        self._timer.stop()
        self._motion_token.set()
        if self.mount and self._owns_motion:
            # Finish an application-initiated stop even if Qt's event loop has exited.
            mount = self.mount
            token = self._owned_token

            def finish_abort():
                try:
                    mount.abort(submitted=token)
                except (OSError, RuntimeError, ValueError):
                    pass

            threading.Thread(target=finish_abort, daemon=False).start()
