import math

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QFrame, QSpinBox, QSlider, QPushButton,
                               QDoubleSpinBox, QComboBox, QSizePolicy)
from PySide6.QtCore import Qt, Signal, QTimer

from app.config import config
from app.theme import Theme


class CameraPanel(QFrame):
    params_changed = Signal(dict)

    FULL_FRAME = (36.0, 24.0)
    APS_C = (23.5, 15.6)
    M4_3 = (17.3, 13.0)
    ONE_INCH = (13.2, 8.8)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setStyleSheet(Theme.card_style())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        title_row = QHBoxLayout()
        title = QLabel("🔭 器材视场模拟")
        title.setFont(Theme.font(13, bold=True))
        title.setStyleSheet(f"color: {Theme.STAR_GOLD};")
        title_row.addWidget(title)
        title_row.addStretch()

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("📷 相机传感器", "sensor")
        self.mode_combo.addItem("🔭 望远镜目镜", "eyepiece")
        self.mode_combo.setStyleSheet(self._combo_style())
        title_row.addWidget(self.mode_combo)
        layout.addLayout(title_row)

        layout.addWidget(self._build_sensor_box())
        layout.addWidget(self._build_eyepiece_box())

        info_row = QHBoxLayout()
        info_row.setSpacing(12)

        self.fov_label = QLabel("FOV: --×--")
        self.fov_label.setFont(Theme.font(11, bold=True))
        self.fov_label.setToolTip(
            "矩形边界按传感器与焦距投影到天球，旋转角以当地高度方向为参考。")
        self.fov_label.setStyleSheet(f"color: {Theme.TEXT_PRIMARY};")
        # 允许被压缩：否则长 FOV 文本会把整个星空页最小宽度顶到 1100+
        self.fov_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_row.addWidget(self.fov_label, 1)

        self.res_label = QLabel("--\"/pixel")
        self.res_label.setFont(Theme.caption())
        self.res_label.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        self.res_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_row.addWidget(self.res_label, 1)
        info_row.addStretch()

        self.toggle_btn = QPushButton("显示参考框")
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(True)
        self.toggle_btn.setFixedHeight(24)
        self.toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 4px;
                padding: 2px 10px; font-size: 10px;
            }}
            QPushButton:checked {{
                background: {Theme.rgba(Theme.DANGER, 0.19)}; color: {Theme.DANGER};
                border: 1px solid {Theme.DANGER};
            }}
            QPushButton:hover {{ border: 1px solid {Theme.ACCENT}; }}
        """)
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        info_row.addWidget(self.toggle_btn)
        layout.addLayout(info_row)

        self._load_saved()
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._apply_mode()
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(config.save)
        self.sensor_w.valueChanged.connect(self._emit_params)
        self.sensor_h.valueChanged.connect(self._emit_params)
        self.pixels_w.valueChanged.connect(self._emit_params)
        self.pixels_h.valueChanged.connect(self._emit_params)
        self.focal.valueChanged.connect(self._emit_params)
        self.rotation.valueChanged.connect(self._on_rotation)
        self.aperture.valueChanged.connect(self._emit_params)
        self.scope_focal.valueChanged.connect(self._emit_params)
        self.ep_focal.valueChanged.connect(self._emit_params)
        self.ep_afov.valueChanged.connect(self._emit_params)
        self.barlow_combo.currentIndexChanged.connect(self._emit_params)
        self.toggle_btn.toggled.connect(self._emit_params)
        self._emit_params()

    # ── UI 构建 ──────────────────────────────────────────────────────────
    def _build_sensor_box(self):
        self.sensor_box = QWidget()
        lay = QVBoxLayout(self.sensor_box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        presets = QHBoxLayout()
        presets.setSpacing(4)
        for label, sw, sh in [("全画幅", 36, 24), ("APS-C", 23.5, 15.6),
                              ("M4/3", 17.3, 13), ("1英寸", 13.2, 8.8)]:
            btn = QPushButton(label)
            btn.setFixedHeight(24)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                    border: 1px solid {Theme.DIVIDER}; border-radius: 4px;
                    padding: 2px 8px; font-size: 10px;
                }}
                QPushButton:hover {{ border: 1px solid {Theme.STAR_GOLD}; color: {Theme.STAR_GOLD}; }}
            """)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked, w=sw, h=sh: self._set_sensor(w, h))
            presets.addWidget(btn)
        lay.addLayout(presets)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(self._label("传感器宽"))
        self.sensor_w = QDoubleSpinBox()
        self.sensor_w.setRange(1, 100)
        self.sensor_w.setValue(36.0)
        self.sensor_w.setSuffix(" mm")
        self.sensor_w.setStyleSheet(self._spin_style())
        row1.addWidget(self.sensor_w)
        row1.addWidget(self._label("高"))
        self.sensor_h = QDoubleSpinBox()
        self.sensor_h.setRange(1, 100)
        self.sensor_h.setValue(24.0)
        self.sensor_h.setSuffix(" mm")
        self.sensor_h.setStyleSheet(self._spin_style())
        row1.addWidget(self.sensor_h)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(self._label("焦距"))
        self.focal = QSpinBox()
        self.focal.setRange(8, 2000)
        self.focal.setValue(50)
        self.focal.setSuffix(" mm")
        self.focal.setStyleSheet(self._spin_style())
        row2.addWidget(self.focal)

        row2.addWidget(self._label("旋转"))
        self.rotation = QSlider(Qt.Orientation.Horizontal)
        self.rotation.setRange(0, 360)
        self.rotation.setValue(0)
        self.rotation.setFixedWidth(90)
        self.rotation.setStyleSheet(f"""
            QSlider::groove:horizontal {{
                background: {Theme.DIVIDER}; height: 4px; border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                background: {Theme.ACCENT}; width: 14px; height: 14px;
                margin: -5px 0; border-radius: 7px;
            }}
        """)
        row2.addWidget(self.rotation)
        self.rot_val = QLabel("0°")
        self.rot_val.setFont(Theme.caption())
        self.rot_val.setStyleSheet(f"color: {Theme.ACCENT};")
        self.rot_val.setFixedWidth(28)
        row2.addWidget(self.rot_val)
        lay.addLayout(row2)
        pixels = QHBoxLayout()
        self.pixels_w, self.pixels_h = QSpinBox(), QSpinBox()
        for title, spin in (("像素宽", self.pixels_w), ("像素高", self.pixels_h)):
            pixels.addWidget(self._label(title))
            spin.setRange(0, 200000)
            spin.setSpecialValueText("未填写")
            spin.setStyleSheet(self._spin_style())
            pixels.addWidget(spin)
        lay.addLayout(pixels)
        return self.sensor_box

    def _build_eyepiece_box(self):
        self.ep_box = QWidget()
        lay = QVBoxLayout(self.ep_box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(self._label("口径"))
        self.aperture = QSpinBox()
        self.aperture.setRange(30, 600)
        self.aperture.setValue(200)
        self.aperture.setSuffix(" mm")
        self.aperture.setStyleSheet(self._spin_style())
        row1.addWidget(self.aperture)
        row1.addWidget(self._label("望远镜焦距"))
        self.scope_focal = QSpinBox()
        self.scope_focal.setRange(200, 5000)
        self.scope_focal.setValue(1200)
        self.scope_focal.setSuffix(" mm")
        self.scope_focal.setStyleSheet(self._spin_style())
        row1.addWidget(self.scope_focal)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(self._label("目镜焦距"))
        self.ep_focal = QDoubleSpinBox()
        self.ep_focal.setRange(1.5, 60.0)
        self.ep_focal.setDecimals(1)
        self.ep_focal.setValue(25.0)
        self.ep_focal.setSuffix(" mm")
        self.ep_focal.setStyleSheet(self._spin_style())
        row2.addWidget(self.ep_focal)
        row2.addWidget(self._label("目镜视场"))
        self.ep_afov = QDoubleSpinBox()
        self.ep_afov.setRange(30.0, 120.0)
        self.ep_afov.setDecimals(0)
        self.ep_afov.setValue(68.0)
        self.ep_afov.setSuffix("°")
        self.ep_afov.setStyleSheet(self._spin_style())
        row2.addWidget(self.ep_afov)
        row2.addWidget(self._label("增倍"))
        self.barlow_combo = QComboBox()
        for label, mult in (("1×", 1), ("2×", 2), ("3×", 3)):
            self.barlow_combo.addItem(label, mult)
        self.barlow_combo.setStyleSheet(self._combo_style())
        row2.addWidget(self.barlow_combo)
        lay.addLayout(row2)
        return self.ep_box

    def _label(self, text):
        lbl = QLabel(text)
        lbl.setFont(Theme.caption())
        lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        return lbl

    def _spin_style(self):
        return f"""
            QDoubleSpinBox, QSpinBox {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 4px;
                padding: 3px 6px; font-size: 11px;
            }}
            QDoubleSpinBox:focus, QSpinBox:focus {{ border: 1px solid {Theme.ACCENT}; }}
        """

    def _combo_style(self):
        return f"""
            QComboBox {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 4px;
                padding: 2px 8px; font-size: 10px;
            }}
            QComboBox:hover {{ border: 1px solid {Theme.ACCENT}; }}
        """

    # ── 状态 ────────────────────────────────────────────────────────────
    def mode(self) -> str:
        return self.mode_combo.currentData() or "sensor"

    @staticmethod
    def _cfg_num(ps, key, default, lo, hi):
        """配置里的数值可能被手改成字符串/None，先归一化再夹到控件范围。"""
        try:
            v = float(ps.get(key, default))
        except (TypeError, ValueError):
            return default
        if v != v or v in (float("inf"), float("-inf")):
            return default
        return max(lo, min(hi, v))

    def _load_saved(self):
        ps = config.pro_settings
        if ps.get("fov_mode") == "eyepiece":
            self.mode_combo.setCurrentIndex(1)
        self.aperture.setValue(int(self._cfg_num(ps, "scope_aperture_mm", 200, 30, 600)))
        self.scope_focal.setValue(int(self._cfg_num(ps, "scope_focal_mm", 1200, 200, 5000)))
        self.ep_focal.setValue(self._cfg_num(ps, "ep_focal_mm", 25.0, 1.5, 60.0))
        self.ep_afov.setValue(self._cfg_num(ps, "ep_afov_deg", 68.0, 30.0, 120.0))
        mult = int(self._cfg_num(ps, "ep_barlow", 1, 1, 3))
        idx = self.barlow_combo.findData(mult)
        if idx >= 0:
            self.barlow_combo.setCurrentIndex(idx)
        self.pixels_w.setValue(int(self._cfg_num(ps, "camera_pixels_w", 0, 0, 200000)))
        self.pixels_h.setValue(int(self._cfg_num(ps, "camera_pixels_h", 0, 0, 200000)))
        self.sensor_w.setValue(self._cfg_num(ps, "sensor_width_mm", 36.0, 1, 100))
        self.sensor_h.setValue(self._cfg_num(ps, "sensor_height_mm", 24.0, 1, 100))
        self.focal.setValue(int(self._cfg_num(ps, "camera_focal_mm", 50, 8, 2000)))
        self.rotation.setValue(int(self._cfg_num(ps, "fov_rotation_deg", 0, 0, 360)))
        self.rot_val.setText(f"{self.rotation.value()}°")
        self.toggle_btn.setChecked(bool(ps.get("fov_show", True)))

    def _save_to_config(self):
        ps = config.pro_settings
        ps["fov_mode"] = self.mode()
        ps["scope_aperture_mm"] = self.aperture.value()
        ps["scope_focal_mm"] = self.scope_focal.value()
        ps["ep_focal_mm"] = round(self.ep_focal.value(), 1)
        ps["ep_afov_deg"] = round(self.ep_afov.value(), 1)
        ps["ep_barlow"] = int(self.barlow_combo.currentData() or 1)
        ps["camera_pixels_w"] = self.pixels_w.value()
        ps["camera_pixels_h"] = self.pixels_h.value()
        ps["sensor_width_mm"] = round(self.sensor_w.value(), 1)
        ps["sensor_height_mm"] = round(self.sensor_h.value(), 1)
        ps["camera_focal_mm"] = round(self.focal.value(), 1)
        ps["fov_rotation_deg"] = int(self.rotation.value())
        ps["fov_show"] = bool(self.toggle_btn.isChecked())
        timer = getattr(self, "_save_timer", None)
        if timer is not None:
            timer.start()

    def _on_mode_changed(self, _index=None):
        self._apply_mode()
        self._emit_params()

    def _apply_mode(self):
        is_sensor = self.mode() == "sensor"
        self.sensor_box.setVisible(is_sensor)
        self.ep_box.setVisible(not is_sensor)

    def _set_sensor(self, w, h):
        self.sensor_w.setValue(w)
        self.sensor_h.setValue(h)

    def _on_rotation(self, val):
        self.rot_val.setText(f"{val}°")
        self._emit_params()

    def _build_params(self):
        show = self.toggle_btn.isChecked()
        if self.mode() == "eyepiece":
            aperture = self.aperture.value()
            barlow = float(self.barlow_combo.currentData() or 1)
            magnitude = self.scope_focal.value() * barlow / max(1.5, self.ep_focal.value())
            tfov = self.ep_afov.value() / max(1.0, magnitude)
            exit_pupil = aperture / max(1.0, magnitude)
            return {
                "fov_h_deg": tfov,
                "fov_v_deg": tfov,
                "rotation": 0,
                "show": show,
                "circular": True,
                "mode": "eyepiece",
                "magnification": magnitude,
                "exit_pupil_mm": exit_pupil,
            }
        sw = self.sensor_w.value()
        sh = self.sensor_h.value()
        fl = self.focal.value()
        fov_h = 2 * math.degrees(math.atan(sw / (2 * fl)))
        fov_v = 2 * math.degrees(math.atan(sh / (2 * fl)))
        return {
            "fov_h_deg": fov_h,
            "fov_v_deg": fov_v,
            "rotation": self.rotation.value(),
            "show": show,
            "circular": False,
            "mode": "sensor",
        }

    def current_params(self):
        return self._build_params()

    def _emit_params(self):
        params = self._build_params()
        if params["mode"] == "eyepiece":
            tfov = params["fov_h_deg"]
            self.fov_label.setText(
                f"目镜: {params['magnification']:.0f}× · FOV {tfov:.2f}°")
            self.res_label.setText(f"出瞳 {params['exit_pupil_mm']:.1f}mm · 视场 {tfov*60:.0f}′")
        else:
            fov_h, fov_v = params["fov_h_deg"], params["fov_v_deg"]
            pw, ph = self.pixels_w.value(), self.pixels_h.value()
            factor = math.degrees(1) * 3600 / self.focal.value()
            self.fov_label.setText(
                f"FOV: {fov_h:.2f}°×{fov_v:.2f}°  ({fov_h*60:.0f}′×{fov_v*60:.0f}′)")
            self.res_label.setText(
                f"中心 {factor*self.sensor_w.value()/pw:.2f} × {factor*self.sensor_h.value()/ph:.2f}″/px"
                if pw and ph else "填入实际像素宽高以计算采样率")
        self._save_to_config()
        self.params_changed.emit(params)
