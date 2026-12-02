import math
import sys
from time import monotonic
from dataclasses import replace

from shiboken6 import isValid
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QFrame, QScrollArea, QPushButton, QComboBox,
                               QLineEdit, QCheckBox, QDoubleSpinBox)
from PySide6.QtCore import Qt, QTimer, Signal, QSignalBlocker
from app.core.shutdown import safe_single_shot

from app import __version__
from app.theme import Theme
from app.config import config
from app.api.location_api import (LocationFix, get_city_names, get_coords, ip_estimate,
                                  saved_location_detail)
from app.api.windows_location import WindowsLocationRequest
from app.widgets.ui_kit import SegmentedControl
from app.api.weather_api import test_key as test_weather_key
from app.api.nasa_api import test_key as test_nasa_key
from app.api.device_pointing import SerialPointingSource


_LIGHT_DESCS = {
    "暗空区": "Bortle 1-2  ·  无光污染",
    "乡村": "Bortle 3-4  ·  轻微光污染",
    "郊区": "Bortle 5-6  ·  中等光污染",
    "城市": "Bortle 7-9  ·  严重光污染",
}


class SettingsView(QWidget):
    mode_changed = Signal(str)
    pointing_changed = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setObjectName("view")
        self._nasa_test_seq = 0
        self._weather_test_seq = 0
        self._active_pointing_port = None

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(Theme.scroll_style())
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setStyleSheet("background: transparent;")

        content = QFrame()
        content.setObjectName("settingsContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content.setStyleSheet(f"QFrame#settingsContent {{ background: {Theme.BG_SECONDARY}; }}")
        self.main_layout = QVBoxLayout(content)
        self.main_layout.setContentsMargins(28, 24, 28, 24)
        self.main_layout.setSpacing(20)

        scroll.setWidget(content)

        view_layout = QVBoxLayout(self)
        view_layout.setContentsMargins(0, 0, 0, 0)
        view_layout.addWidget(scroll)

        self._build_header()
        self._build_mode_card()
        self._build_location_card()
        # 伪 AR/串口指向放在位置之后，避免被 API/渲染/Vulkan 卡片挤到页面最底部。
        self._build_pointing_card()
        self._build_api_card()
        self._build_render_card()
        self._build_pro_card()
        self._build_about_card()

        self.main_layout.addStretch()

    def _build_header(self):
        header = QFrame()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(4)

        title = QLabel("⚙️ 设置")
        title.setFont(Theme.h1())
        title.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")

        subtitle = QLabel("自定义观星体验 · 所有设置自动保存")
        subtitle.setFont(Theme.body())
        subtitle.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")

        header_layout.addWidget(title)
        header_layout.addWidget(subtitle)
        self.main_layout.addWidget(header)

    def _build_mode_card(self):
        card = self._make_card("🧑‍🚀 使用模式")

        modes = [
            ("beginner", "🌟 新手模式", "简洁界面 · 一键观星\n自动获取今日最佳观星时间"),
            ("professional", "🔭 专业模式", "RA/Dec 网格 · DSO 列表\nISS 追踪 · 原始数据展示"),
        ]
        self._mode_seg = SegmentedControl(modes)
        self._mode_seg.set_current(config.mode)
        self._mode_seg.currentChanged.connect(self._on_mode_selected)
        card.content_layout().addWidget(self._mode_seg)

        self.mode_hint = QLabel()
        self.mode_hint.setFont(Theme.caption())
        self.mode_hint.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        card.content_layout().addWidget(self.mode_hint)
        self._update_mode_hint(config.mode)

        self.main_layout.addWidget(card)

    def _build_location_card(self):
        card = self._make_card("📍 观测地点")

        row = QHBoxLayout()
        row.setSpacing(8)

        self.city_combo = QComboBox()
        self.city_combo.setStyleSheet(Theme.combo_style())
        cities = get_city_names()
        self.city_combo.addItems(cities)
        if config.city_name not in cities:
            self.city_combo.addItem(config.city_name)
        self.city_combo.setCurrentText(config.city_name)
        self.city_combo.currentTextChanged.connect(self._on_city_changed)
        row.addWidget(self.city_combo, 1)

        self._location_generation = 0
        self._ip_candidate = None
        self._windows_request = WindowsLocationRequest(self)
        self.device_locate_btn = QPushButton("设备定位")
        self.ip_locate_btn = QPushButton("IP 粗略估算")
        for btn in (self.device_locate_btn, self.ip_locate_btn):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(f"""
                QPushButton {{ background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                    border: 1px solid {Theme.ACCENT_DIM}; border-radius: 6px; padding: 7px 10px; }}
                QPushButton:hover {{ background: {Theme.ACCENT_DEEP}; color: white; }}
                QPushButton:disabled {{ color: {Theme.TEXT_MUTED}; }}
            """)
            row.addWidget(btn)
        self.device_locate_btn.setEnabled(sys.platform == "win32")
        self.device_locate_btn.setToolTip("Windows 系统定位，可使用卫星、Wi-Fi 或蜂窝网络")
        self.ip_locate_btn.setToolTip("通过 ipwho.is 按网络出口地址估算，VPN 或代理会影响结果")
        self.device_locate_btn.clicked.connect(self._locate_device)
        self.ip_locate_btn.clicked.connect(self._locate_ip)
        self._windows_request.finished.connect(self._apply_automatic_location)
        self._windows_request.failed.connect(self._location_failed)

        lbl = QLabel("城市")
        lbl.setFont(Theme.caption())
        lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        lbl.setFixedWidth(60)
        row.insertWidget(0, lbl)

        card.content_layout().addLayout(row)

        self.coord_label = QLabel(self._coord_text(config.latitude, config.longitude))
        self.coord_label.setFont(Theme.caption())
        self.coord_label.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        card.content_layout().addWidget(self.coord_label)

        # 手动坐标：README 明确承诺可手填经纬度，旧 UI 只有 40 个内置城市，
        # 无法观测未收录地点。这里提供受限浮点输入 + 显式应用按钮。
        coord_row = QHBoxLayout()
        coord_row.setSpacing(6)
        coord_row.addWidget(self._coord_label("纬度"))
        self.lat_spin = QDoubleSpinBox()
        self.lat_spin.setRange(-90.0, 90.0)
        self.lat_spin.setDecimals(6)
        self.lat_spin.setSingleStep(0.01)
        self.lat_spin.setValue(float(config.latitude))
        self.lat_spin.setSuffix("°")
        self.lat_spin.setStyleSheet(self._coord_spin_style())
        coord_row.addWidget(self.lat_spin, 1)
        coord_row.addWidget(self._coord_label("经度"))
        self.lon_spin = QDoubleSpinBox()
        self.lon_spin.setRange(-180.0, 180.0)
        self.lon_spin.setDecimals(6)
        self.lon_spin.setSingleStep(0.01)
        self.lon_spin.setValue(float(config.longitude))
        self.lon_spin.setSuffix("°")
        self.lon_spin.setStyleSheet(self._coord_spin_style())
        coord_row.addWidget(self.lon_spin, 1)
        self.lat_spin.valueChanged.connect(self._coordinates_edited)
        self.lon_spin.valueChanged.connect(self._coordinates_edited)
        apply_btn = QPushButton("应用坐标")
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                border: 1px solid {Theme.ACCENT_DIM}; border-radius: 6px;
                padding: 6px 12px; font-size: 12px;
            }}
            QPushButton:hover {{ background: {Theme.ACCENT}; color: white; }}
        """)
        apply_btn.clicked.connect(self._apply_manual_coords)
        coord_row.addWidget(apply_btn)
        card.content_layout().addLayout(coord_row)

        tz_row = QHBoxLayout()
        tz_row.setSpacing(6)
        tz_row.addWidget(self._coord_label("时区"))
        self.tz_combo = QComboBox()
        self.tz_combo.setStyleSheet(Theme.combo_style())
        self.tz_combo.addItem("跟随系统", None)
        for minutes in range(-840, 841, 15):
            sign = "+" if minutes >= 0 else "-"
            hh, mm = divmod(abs(minutes), 60)
            self.tz_combo.addItem(f"UTC{sign}{hh:02d}:{mm:02d}", minutes)
        self._sync_timezone()
        self.tz_combo.currentIndexChanged.connect(self._on_tz_changed)
        tz_row.addWidget(self.tz_combo, 1)
        tz_hint = QLabel("异地观测点请设置当地 UTC 偏移")
        tz_hint.setFont(Theme.caption())
        tz_hint.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        tz_row.addWidget(tz_hint)
        card.content_layout().addLayout(tz_row)

        self.locate_status = QLabel(saved_location_detail().get("description", ""))
        self.locate_status.setTextFormat(Qt.TextFormat.PlainText)
        self.locate_status.setWordWrap(True)
        self.locate_status.setFont(Theme.caption())
        self.locate_status.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        status_row = QHBoxLayout()
        status_row.addWidget(self.locate_status, 1)
        self.accept_ip_btn = QPushButton("采用 IP 估算地点")
        self.accept_ip_btn.clicked.connect(self._accept_ip_estimate)
        self.accept_ip_btn.hide()
        status_row.addWidget(self.accept_ip_btn)
        card.content_layout().addLayout(status_row)

        card.content_layout().addSpacing(8)

        light_row = QHBoxLayout()
        light_row.setSpacing(8)

        light_lbl = QLabel("光污染")
        light_lbl.setFont(Theme.caption())
        light_lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        light_lbl.setFixedWidth(60)
        light_row.addWidget(light_lbl)

        self.light_combo = QComboBox()
        self.light_combo.setStyleSheet(Theme.combo_style())
        light_levels = ["暗空区", "乡村", "郊区", "城市"]
        self.light_combo.addItems(light_levels)
        if config.light_pollution in light_levels:
            self.light_combo.setCurrentText(config.light_pollution)
        self.light_combo.currentTextChanged.connect(self._on_light_changed)
        light_row.addWidget(self.light_combo, 1)

        light_desc = QLabel(_LIGHT_DESCS.get(config.light_pollution, ""))
        light_desc.setFont(Theme.caption())
        light_desc.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        light_row.addWidget(light_desc)
        self._light_desc = light_desc

        # E9：按当前坐标采样光污染等级（有 VIIRS 栅格走栅格，否则按坐标估算）
        self.light_probe_btn = QPushButton("按坐标探测")
        self.light_probe_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                border: 1px solid {Theme.ACCENT_DIM}; border-radius: 6px;
                padding: 6px 12px; font-size: 12px;
            }}
            QPushButton:hover {{ background: {Theme.ACCENT}; color: white; }}
        """)
        self.light_probe_btn.setToolTip("按观测点坐标估算 Bortle 等级并写回配置")
        self.light_probe_btn.clicked.connect(self._on_probe_light)
        light_row.addWidget(self.light_probe_btn)

        card.content_layout().addLayout(light_row)

        self.main_layout.addWidget(card)

    def _coord_label(self, text):
        lbl = QLabel(text)
        lbl.setFont(Theme.caption())
        lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        return lbl

    @staticmethod
    def _coord_text(lat, lon):
        ns = "N" if float(lat) >= 0 else "S"
        ew = "E" if float(lon) >= 0 else "W"
        return f"纬度: {abs(float(lat)):.6f}°{ns}  |  经度: {abs(float(lon)):.6f}°{ew}"

    def _on_tz_changed(self, _index=None):
        self._cancel_location()
        previous = config.utc_offset_minutes
        config.utc_offset_minutes = self.tz_combo.currentData()
        try:
            config.save()
        except OSError:
            config.utc_offset_minutes = previous
            self._sync_timezone()
            self._location_failed("时区保存失败，请检查配置目录是否可写")
            return
        self.locate_status.setText(
            "时区已更新；太阳/月亮/逐小时时间将按观测点当地时间计算。")
        self.locate_status.setStyleSheet(
            f"color: {Theme.SUCCESS}; background: transparent;")

    @staticmethod
    def _coord_spin_style():
        return f"""
            QDoubleSpinBox {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 6px;
                padding: 4px 6px; font-size: 12px;
            }}
            QDoubleSpinBox:focus {{ border: 1px solid {Theme.ACCENT}; }}
        """

    def _apply_manual_coords(self):
        lat = float(self.lat_spin.value())
        lon = float(self.lon_spin.value())
        self._cancel_location()
        city = config.city_name
        builtin_lat, builtin_lon = get_coords(city)
        if abs(lat - builtin_lat) > 0.05 or abs(lon - builtin_lon) > 0.05:
            city = "自定义位置"
        if self._save_location(LocationFix(city, lat, lon, "手动坐标", config.utc_offset_minutes)):
            self.locate_status.setText(f"已应用自定义坐标（{lat:.6f}°, {lon:.6f}°）")

    def _on_probe_light(self):
        """按当前坐标采样光污染，写回 config.light_pollution（E9）。"""
        from app.api.stargazing_forecast import LightPollutionSampler
        bortle = config.light_pollution
        try:
            r = LightPollutionSampler.sample(config.latitude, config.longitude)
            if r["bortle"] is None:
                self._light_desc.setText(f"此地缺少夜光栅格，当前按「{config.light_pollution}」评分。")
                return
            bortle = r["bortle"]
            # Bortle → 配置里的四档文字（保持与原配置项兼容）
            if bortle <= 2:
                level = "暗空区"
            elif bortle <= 4:
                level = "乡村"
            elif bortle <= 6:
                level = "郊区"
            else:
                level = "城市"
            config.light_pollution = level
            config.save()
            self.light_combo.setCurrentText(level)
            approx = "（按坐标估算，非实测）" if r.get("approximate") else ""
            self._light_desc.setText(
                f"Bortle {bortle} · SQM≈{r.get('sqm')} mag/arcsec²{approx}")
        except Exception as e:
            self._light_desc.setText(f"探测失败: {e}")

    def _sync_timezone(self):
        offset = config.utc_offset_minutes
        with QSignalBlocker(self.tz_combo):
            idx = self.tz_combo.findData(offset)
            if idx < 0 and offset is not None:
                hh, mm = divmod(abs(offset), 60)
                self.tz_combo.addItem(f"UTC{'+' if offset >= 0 else '-'}{hh:02d}:{mm:02d}", offset)
                idx = self.tz_combo.count() - 1
            self.tz_combo.setCurrentIndex(max(0, idx))

    def _location_busy(self, busy):
        self.device_locate_btn.setEnabled(not busy and sys.platform == "win32")
        self.ip_locate_btn.setEnabled(not busy)

    def _coordinates_edited(self):
        if not self.ip_locate_btn.isEnabled() or self._ip_candidate is not None:
            self._cancel_location()
            self.locate_status.setText("已保留输入，请点击「应用坐标」保存。")

    def _cancel_location(self):
        self._ip_candidate = None
        self.accept_ip_btn.hide()
        self._location_generation += 1
        self._windows_request.cancel()
        self._location_busy(False)

    def _locate_device(self):
        if not self.device_locate_btn.isEnabled():
            return
        self._cancel_location()
        self._location_busy(True)
        self.locate_status.setText("正在请求 Windows 定位权限并等待设备位置…")
        self.locate_status.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self._windows_request.start()

    def _locate_ip(self):
        from app.core.background_worker import run_in_background

        if not self.ip_locate_btn.isEnabled():
            return
        self._cancel_location()
        generation = self._location_generation
        site = (config.city_name, config.latitude, config.longitude)
        self._location_busy(True)
        self.locate_status.setText("正在通过 ipwho.is 估算网络出口位置…")
        self.locate_status.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")

        def current(callback, value):
            if isValid(self) and generation == self._location_generation:
                callback(value)

        run_in_background(ip_estimate, args=site,
                          on_finished=lambda fix: current(self._preview_ip_estimate, fix),
                          on_error=lambda exc: current(self._location_failed, str(exc)))

    def _preview_ip_estimate(self, fix):
        self._location_busy(False)
        self._ip_candidate = fix
        self.locate_status.setText(
            f"网络出口估算地点为「{fix.city}」 ({fix.latitude:.4f}°, {fix.longitude:.4f}°)。"
            "如正在使用 VPN 或代理，请核对后再采用。")
        self.accept_ip_btn.show()

    def _accept_ip_estimate(self):
        fix = self._ip_candidate
        if fix is not None:
            self._cancel_location()
            if fix.utc_offset_minutes is None:
                fix = replace(fix, utc_offset_minutes=config.utc_offset_minutes)
            self._apply_automatic_location(fix)

    def _location_failed(self, reason):
        self._location_busy(False)
        self.locate_status.setText(f"{reason}。已保留当前观测地点。")
        self.locate_status.setStyleSheet(f"color: {Theme.WARNING}; background: transparent;")

    def _apply_automatic_location(self, fix):
        self._location_busy(False)
        if self._save_location(fix):
            self.locate_status.setText(f"已应用「{fix.city}」 · {fix.description()}")

    def _save_location(self, fix):
        previous = (config.city_name, config.latitude, config.longitude, config.utc_offset_minutes)
        previous_info = config.pro_settings.get("observation_location")
        config.city_name, config.latitude, config.longitude = fix.city, fix.latitude, fix.longitude
        config.utc_offset_minutes = fix.utc_offset_minutes
        config.pro_settings["observation_location"] = {
            "city": fix.city, "latitude": fix.latitude, "longitude": fix.longitude,
            "description": fix.description(), "address": fix.address,
        }
        try:
            config.save()
        except OSError:
            config.city_name, config.latitude, config.longitude, config.utc_offset_minutes = previous
            if previous_info is None:
                config.pro_settings.pop("observation_location", None)
            else:
                config.pro_settings["observation_location"] = previous_info
            self._sync_site_widgets()
            self._location_failed("地点保存失败，请检查配置目录是否可写")
            return False
        self._sync_site_widgets()
        self.locate_status.setStyleSheet(f"color: {Theme.SUCCESS}; background: transparent;")
        return True

    def _sync_site_widgets(self):
        with QSignalBlocker(self.city_combo):
            # Only the active custom entry has a matching saved coordinate pair.
            builtins = get_city_names()
            for idx in reversed(range(self.city_combo.count())):
                city = self.city_combo.itemText(idx)
                if city not in builtins and city != config.city_name:
                    self.city_combo.removeItem(idx)
            if self.city_combo.findText(config.city_name) < 0:
                self.city_combo.addItem(config.city_name)
            self.city_combo.setCurrentText(config.city_name)
        self.lat_spin.setValue(config.latitude)
        self.lon_spin.setValue(config.longitude)
        self.coord_label.setText(self._coord_text(config.latitude, config.longitude))
        self._sync_timezone()

    def _build_api_card(self):
        card = self._make_card("🔑 API 密钥")

        self.nasa_input = QLineEdit()
        self.nasa_input.setStyleSheet(Theme.line_edit_style())
        self.nasa_input.setPlaceholderText("NASA API 密钥（可选，留空使用 DEMO_KEY）")
        self.nasa_input.setText(config.api_keys.get("nasa", ""))
        self.nasa_input.textChanged.connect(lambda v: self._on_key_changed("nasa", v))
        self._add_api_row(card, "NASA", self.nasa_input, self._test_nasa, "nasa_status")

        nasa_hint = QLabel("💡 https://api.nasa.gov 免费注册 · DEMO_KEY 每日限额 30 次")
        nasa_hint.setFont(Theme.caption())
        nasa_hint.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        nasa_hint.setWordWrap(True)
        card.content_layout().addWidget(nasa_hint)

        card.content_layout().addSpacing(8)

        self.weather_input = QLineEdit()
        self.weather_input.setStyleSheet(Theme.line_edit_style())
        self.weather_input.setPlaceholderText("OpenWeatherMap API 密钥（可选，留空使用 Open-Meteo）")
        self.weather_input.setText(config.api_keys.get("openweather", ""))
        self.weather_input.textChanged.connect(lambda v: self._on_key_changed("openweather", v))
        self._add_api_row(card, "天气", self.weather_input, self._test_weather, "weather_status")

        weather_hint = QLabel("留空可查看 Open-Meteo 模型天气和降水。填入密钥后使用 OpenWeatherMap 天气、降水和空气污染数据。")
        weather_hint.setFont(Theme.caption())
        weather_hint.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        weather_hint.setWordWrap(True)
        card.content_layout().addWidget(weather_hint)

        self.main_layout.addWidget(card)

    def _add_api_row(self, card, label, input_widget, test_fn, status_attr):
        row = QHBoxLayout()
        row.setSpacing(8)

        lbl = QLabel(label)
        lbl.setFont(Theme.caption())
        lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        lbl.setFixedWidth(60)
        row.addWidget(lbl)

        row.addWidget(input_widget, 1)

        test_btn = QPushButton("测试")
        test_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.BG_CARD};
                color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER};
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 11px;
            }}
            QPushButton:hover {{
                border: 1px solid {Theme.ACCENT};
                color: {Theme.ACCENT};
            }}
        """)
        test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_btn.clicked.connect(lambda: test_fn(test_btn))
        row.addWidget(test_btn)

        status_label = QLabel("")
        status_label.setFont(Theme.caption())
        status_label.setFixedWidth(120)
        row.addWidget(status_label)
        setattr(self, status_attr, status_label)

        card.content_layout().addLayout(row)

    def _test_nasa(self, btn):
        key = self.nasa_input.text().strip()
        btn.setEnabled(False)
        btn.setText("测试中...")
        self.nasa_status.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.nasa_status.setText("")

        safe_single_shot(50, lambda: self._do_test_nasa(btn))

    def _do_test_nasa(self, btn):
        from app.core.background_worker import run_in_background
        self._nasa_test_seq += 1
        seq = self._nasa_test_seq
        key = self.nasa_input.text().strip()

        def _compute():
            return test_nasa_key(key)

        def _restore_btn():
            if isValid(btn):
                btn.setEnabled(True)
                btn.setText("测试")

        def _on_done(res):
            if not isValid(self) or seq != self._nasa_test_seq:
                _restore_btn()
                return
            if self.nasa_input.text().strip() == key and isValid(self.nasa_status):
                ok, msg = res
                if ok:
                    self.nasa_status.setText("✓ 连接成功")
                    self.nasa_status.setStyleSheet(f"color: {Theme.SUCCESS}; background: transparent;")
                else:
                    self.nasa_status.setText(f"✗ {msg[:14]}")
                    self.nasa_status.setStyleSheet(f"color: {Theme.DANGER}; background: transparent;")
            _restore_btn()

        def _on_err(_e):
            if not isValid(self) or seq != self._nasa_test_seq:
                _restore_btn()
                return
            if self.nasa_input.text().strip() == key and isValid(self.nasa_status):
                self.nasa_status.setText("✗ 测试失败")
                self.nasa_status.setStyleSheet(f"color: {Theme.DANGER}; background: transparent;")
            _restore_btn()

        run_in_background(_compute, on_finished=_on_done, on_error=_on_err)

    def _test_weather(self, btn):
        key = self.weather_input.text().strip()
        if not key:
            self.weather_status.setText("请先输入密钥")
            self.weather_status.setStyleSheet(f"color: {Theme.WARNING}; background: transparent;")
            return
        btn.setEnabled(False)
        btn.setText("测试中...")
        self.weather_status.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.weather_status.setText("")

        safe_single_shot(50, lambda: self._do_test_weather(btn))

    def _do_test_weather(self, btn):
        from app.core.background_worker import run_in_background
        self._weather_test_seq += 1
        seq = self._weather_test_seq
        key = self.weather_input.text().strip()

        def _compute():
            return test_weather_key(key)

        def _restore_btn():
            if isValid(btn):
                btn.setEnabled(True)
                btn.setText("测试")

        def _on_done(res):
            if not isValid(self) or seq != self._weather_test_seq:
                _restore_btn()
                return
            if self.weather_input.text().strip() == key and isValid(self.weather_status):
                ok, msg = res
                if ok:
                    self.weather_status.setText("✓ 连接成功")
                    self.weather_status.setStyleSheet(f"color: {Theme.SUCCESS}; background: transparent;")
                else:
                    self.weather_status.setText(f"✗ {msg[:12]}")
                    self.weather_status.setStyleSheet(f"color: {Theme.DANGER}; background: transparent;")
            _restore_btn()

        def _on_err(_e):
            if not isValid(self) or seq != self._weather_test_seq:
                _restore_btn()
                return
            if self.weather_input.text().strip() == key and isValid(self.weather_status):
                self.weather_status.setText("✗ 测试失败")
                self.weather_status.setStyleSheet(f"color: {Theme.DANGER}; background: transparent;")
            _restore_btn()

        run_in_background(_compute, on_finished=_on_done, on_error=_on_err)

    def _build_render_card(self):
        card = self._make_card("🖥 渲染")

        self.gl_renderer_check = QCheckBox("启用 OpenGL 渲染（重启生效）")
        self.gl_renderer_check.setFont(Theme.body())
        self.gl_renderer_check.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        self.gl_renderer_check.setChecked(bool(config.pro_settings.get("gl_renderer", True)))
        self.gl_renderer_check.toggled.connect(self._on_gl_renderer_changed)
        card.content_layout().addWidget(self.gl_renderer_check)

        hint = QLabel(
            "球幕和实时天顶图可使用显卡加速。球幕在时间模拟期间也支持加速。"
            "关闭此选项、开启红光夜视或显卡不可用时，使用软件绘制。"
        )
        hint.setFont(Theme.caption())
        hint.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        hint.setWordWrap(True)
        card.content_layout().addWidget(hint)

        from importlib.util import find_spec
        gl_ok = find_spec("OpenGL") is not None
        self.gl_status = QLabel(
            "✅ 本机已安装 PyOpenGL" if gl_ok
            else "⚠️ 未检测到 PyOpenGL，启动时将自动使用 2D 渲染器"
        )
        self.gl_status.setFont(Theme.caption())
        self.gl_status.setStyleSheet(
            f"color: {Theme.SUCCESS if gl_ok else Theme.WARNING}; background: transparent;")
        self.gl_status.setWordWrap(True)
        card.content_layout().addWidget(self.gl_status)

        self.vulkan_status = QLabel("正在检测 Vulkan 运行时…")
        self.vulkan_status.setFont(Theme.caption())
        self.vulkan_status.setWordWrap(True)
        card.content_layout().addWidget(self.vulkan_status)
        self._vulkan_requested = False

        self._gl_save_hint = QLabel("")
        self._gl_save_hint.setFont(Theme.caption())
        self._gl_save_hint.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        card.content_layout().addWidget(self._gl_save_hint)

        self.main_layout.addWidget(card)

    def _show_vulkan_info(self, vk):
        if not isValid(self):
            return
        if vk.get("available"):
            names = " / ".join(d.get("name", "") for d in vk.get("devices", []))
            text = f"Vulkan 运行时 {vk.get('version') or '版本未知'}"
            if names:
                text += f" · {names}"
        else:
            text = "未检测到 Vulkan 运行时，星图仍可使用 OpenGL 或二维渲染。"
        self.vulkan_status.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
        self.vulkan_status.setText(text)

    def _on_gl_renderer_changed(self, enabled):
        config.pro_settings["gl_renderer"] = bool(enabled)
        config.save()
        self._gl_save_hint.setText("已保存，重启星迹后生效")

    def _build_pointing_card(self):
        card = self._make_card("🎯 串口设备指向")

        self.pointing_enable = QCheckBox("启用串口设备指向")
        self.pointing_enable.setFont(Theme.body())
        self.pointing_enable.setStyleSheet(
            f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        card.content_layout().addWidget(self.pointing_enable)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self._coord_label("串口"))
        self.pointing_port = QComboBox()
        self.pointing_port.setEditable(True)
        self.pointing_port.setStyleSheet(Theme.combo_style())
        row.addWidget(self.pointing_port, 1)
        refresh_btn = QPushButton("↻")
        refresh_btn.setFixedSize(26, 26)
        refresh_btn.setToolTip("重新扫描串口")
        refresh_btn.setStyleSheet(f"""
            QPushButton {{ background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 4px; font-weight: bold; }}
            QPushButton:hover {{ background: {Theme.ACCENT_DIM}; color: {Theme.TEXT_PRIMARY}; }}
        """)
        refresh_btn.clicked.connect(self._refresh_pointing_ports)
        row.addWidget(refresh_btn)
        row.addWidget(self._coord_label("波特率"))
        self.pointing_baud = QComboBox()
        for baud in (9600, 57600, 115200, 230400):
            self.pointing_baud.addItem(str(baud), baud)
        self.pointing_baud.setCurrentIndex(2)
        try:
            saved_baud = int(config.pro_settings.get("pointing_baud", 115200))
            idx = self.pointing_baud.findData(saved_baud)
            if idx >= 0:
                self.pointing_baud.setCurrentIndex(idx)
        except (TypeError, ValueError):
            pass
        self.pointing_baud.setStyleSheet(Theme.combo_style())
        row.addWidget(self.pointing_baud)
        card.content_layout().addLayout(row)

        self.pointing_status = QLabel("未连接")
        self.pointing_status.setFont(Theme.caption())
        self.pointing_status.setStyleSheet(
            f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.pointing_status.setWordWrap(True)
        card.content_layout().addWidget(self.pointing_status)

        calibration = QHBoxLayout()
        self.ref_alt, self.ref_az = QDoubleSpinBox(), QDoubleSpinBox()
        for label, spin, hi, lo in (("参考高度", self.ref_alt, 90, -90), ("真方位", self.ref_az, 360, 0)):
            spin.setRange(lo, hi)
            spin.setDecimals(2)
            spin.setSuffix("°")
            calibration.addWidget(QLabel(label))
            calibration.addWidget(spin)
        align = QPushButton("单点校零")
        align.setToolTip("将指针瞄准已知参考物，输入此时的高度和真方位；校正当前端口的固定偏差。")
        align.clicked.connect(self._align_pointing)
        calibration.addWidget(align)
        reset = QPushButton("清除校零")
        reset.clicked.connect(lambda: self._align_pointing(reset=True))
        calibration.addWidget(reset)
        card.content_layout().addLayout(calibration)
        self._raw_pointing = None
        self._port_open = False
        self._point_watch = QTimer(self)
        self._point_watch.setInterval(700)
        self._point_watch.timeout.connect(self._watch_pointing)

        hint = QLabel(
            "串口每行输出 alt,az（如 45.2,180.0），也支持 alt=45.2 az=180.0 "
            "或 JSON {\"alt\":45.2,\"az\":180.0}。连接后星图会跟随设备指向；"
            "也可在「实时星空 → AR 球幕」用鼠标拖动或方向键环顾。")
        hint.setFont(Theme.caption())
        hint.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        hint.setWordWrap(True)
        card.content_layout().addWidget(hint)

        self._pointing_source = SerialPointingSource(self)
        self._pointing_source.pointing.connect(self._on_device_pointing)
        self._pointing_source.status.connect(self._on_pointing_status)
        self._pointing_source.disconnected.connect(self._on_pointing_disconnected)
        self.pointing_enable.toggled.connect(self._on_pointing_toggled)
        self.pointing_port.activated.connect(self._on_pointing_port_changed)
        self.pointing_port.lineEdit().editingFinished.connect(self._on_pointing_port_changed)
        self.pointing_baud.currentIndexChanged.connect(self._on_pointing_port_changed)
        self._ports_loading = False
        saved_port = str(config.pro_settings.get("pointing_port", "") or "")
        if saved_port:
            self.pointing_port.addItem(saved_port)
        self.pointing_port.lineEdit().setPlaceholderText("选择或输入 COM 端口")
        self._refresh_pointing_ports()

        if not self._pointing_source.is_available():
            self.pointing_enable.setEnabled(False)
            self.pointing_status.setText("未安装 pyserial，串口设备指向不可用")
            self._on_pointing_disconnected()
        elif bool(config.pro_settings.get("pointing_enabled", False)):
            # 用户上次启用过则自动重连；设备不在时状态栏会提示失败。
            self.pointing_enable.setChecked(True)

        self.main_layout.addWidget(card)

    def _refresh_pointing_ports(self):
        if self._ports_loading or not self._pointing_source.is_available():
            return
        from app.core.background_worker import run_in_background
        self._ports_loading = True
        run_in_background(SerialPointingSource.available_ports, on_finished=self._apply_ports,
                          on_error=lambda _: self._apply_ports([]))

    def _apply_ports(self, ports):
        if not isValid(self):
            return
        self._ports_loading = False
        current = self.pointing_port.currentText().strip()
        saved = str(config.pro_settings.get("pointing_port", "") or "")
        self.pointing_port.blockSignals(True)
        self.pointing_port.clear()
        for device, desc in ports:
            self.pointing_port.addItem(device, device)
            self.pointing_port.setItemData(
                self.pointing_port.count() - 1, f"{device} {desc}",
                Qt.ItemDataRole.ToolTipRole)
        selected = current or saved or self.pointing_port.currentText() or "COM3"
        if self.pointing_port.findText(selected) < 0:
            self.pointing_port.addItem(selected)
        self.pointing_port.setCurrentText(selected)
        self.pointing_port.blockSignals(False)
        if not ports and self.pointing_status.text() == "未连接":
            self.pointing_status.setText("未发现串口设备；可手动输入 COM 端口")

    def _on_pointing_status(self, text):
        raw = str(text)
        self._port_open = raw.startswith("已连接")
        if self._port_open:
            if not self._active_pointing_port:
                rest = raw[len("已连接"):].strip()
                token = rest.split()[0] if rest else ""
                self._active_pointing_port = token or self.pointing_port.currentText().strip()
            self._point_watch.start()
            self._port_opened_at = monotonic()
            raw += " · 等待首个有效读数"
        self.pointing_status.setText(raw)
        color = Theme.SUCCESS if raw.startswith("已连接") else Theme.TEXT_MUTED
        if "失败" in raw or "未" in raw or "断开" in raw:
            color = Theme.WARNING
        self.pointing_status.setStyleSheet(
            f"color: {color}; background: transparent;")

    def _on_pointing_toggled(self, enabled):
        self._raw_pointing = None
        self._port_open = False
        if not enabled:
            self._active_pointing_port = None
            self._point_watch.stop()
            self._pointing_source.stop()
            self.pointing_status.setText("已断开")
            config.pro_settings["pointing_enabled"] = False
            config.save()
            return
        port = self.pointing_port.currentText().strip()
        if not port:
            self.pointing_status.setText("请选择或输入 COM 端口")
            self._on_pointing_disconnected()
            return
        baud = int(self.pointing_baud.currentData() or 115200)
        config.pro_settings["pointing_port"] = port
        config.pro_settings["pointing_baud"] = baud
        config.pro_settings["pointing_enabled"] = True
        config.save()
        self._active_pointing_port = port
        if not self._pointing_source.start(port, baud):
            self._on_pointing_disconnected()

    def _on_pointing_disconnected(self):
        self._point_watch.stop()
        self._raw_pointing = None
        self._port_open = False
        self._active_pointing_port = None
        self.pointing_enable.blockSignals(True)
        self.pointing_enable.setChecked(False)
        self.pointing_enable.blockSignals(False)
        if config.pro_settings.get("pointing_enabled"):
            config.pro_settings["pointing_enabled"] = False
            config.save()

    def _on_pointing_port_changed(self, _value=None):
        changed = (self.pointing_port.currentText().strip() != config.pro_settings.get("pointing_port")
                   or self.pointing_baud.currentData() != config.pro_settings.get("pointing_baud"))
        if self.pointing_enable.isChecked() and changed:
            self._on_pointing_toggled(True)

    def _on_device_pointing(self, alt, az):
        self._raw_pointing = (monotonic(), float(alt), float(az))
        self._publish_calibrated()

    def _watch_pointing(self):
        if self._port_open:
            last = self._raw_pointing[0] if self._raw_pointing else self._port_opened_at
            if monotonic() - last >= 3:
                self.pointing_status.setText("读数已过期（超过 3 秒），等待新的有效指向" if self._raw_pointing
                                             else "串口已打开，超过 3 秒未收到有效 Alt/Az 行")

    def _align_pointing(self, checked=False, reset=False):
        port = self._active_pointing_port or self.pointing_port.currentText().strip()
        if not reset and (not self._raw_pointing or monotonic() - self._raw_pointing[0] >= 3):
            self.pointing_status.setText("校零需要最近 3 秒内的有效读数")
            return
        mapping = config.pro_settings.get("pointing_offsets")
        if not isinstance(mapping, dict):
            mapping = {}
        if reset:
            mapping.pop(port, None)
        else:
            _, alt, az = self._raw_pointing
            mapping[port] = [self.ref_alt.value() - alt, (self.ref_az.value() - az + 180) % 360 - 180]
        config.pro_settings["pointing_offsets"] = mapping
        config.save()
        if self._raw_pointing and monotonic() - self._raw_pointing[0] < 3:
            self._publish_calibrated()
        elif reset:
            self.pointing_status.setText("已清除该端口的校零偏差")

    def _publish_calibrated(self):
        _, alt, az = self._raw_pointing
        port = self._active_pointing_port or self.pointing_port.currentText().strip()
        mapping = config.pro_settings.get("pointing_offsets", {})
        offsets = mapping.get(port) if isinstance(mapping, dict) else None
        valid_offsets = (
            isinstance(offsets, list)
            and len(offsets) == 2
            and all(type(x) in (int, float) and math.isfinite(x) and abs(x) <= 360 for x in offsets)
        )
        if valid_offsets:
            alt += offsets[0]
            az += offsets[1]
        alt, az = max(-90, min(90, alt)), az % 360
        self.pointing_status.setText(f"{port} · 有效指向 {alt:.2f}°，真方位 {az:.2f}°" if valid_offsets else
                                    f"{port} · 有效读数 {alt:.2f}°，设备方位 {az:.2f}°")
        self.pointing_changed.emit(alt, az)

    def stop_pointing(self):
        try:
            self._pointing_source.stop()
        except Exception:
            pass

    def _build_pro_card(self):
        self.pro_card = self._make_card("🔬 专业模式设置")

        self.show_grid = QCheckBox("显示 RA/Dec 坐标网格")
        self.show_grid.setFont(Theme.body())
        self.show_grid.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        self.show_grid.setChecked(config.pro_settings.get("show_ra_dec_grid", True))
        self.show_grid.toggled.connect(lambda v: self._on_pro_setting("show_ra_dec_grid", v))
        self.pro_card.content_layout().addWidget(self.show_grid)

        self.show_dso = QCheckBox("显示深空天体 (DSO) 标记")
        self.show_dso.setFont(Theme.body())
        self.show_dso.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        self.show_dso.setChecked(config.pro_settings.get("show_dso", True))
        self.show_dso.toggled.connect(lambda v: self._on_pro_setting("show_dso", v))
        self.pro_card.content_layout().addWidget(self.show_dso)

        self.auto_refresh = QCheckBox("更频繁地刷新星图和预报")
        self.auto_refresh.setToolTip("常规间隔为 10 分钟。启用后星图每分钟刷新，观星预报每 5 分钟刷新。")
        self.auto_refresh.setFont(Theme.body())
        self.auto_refresh.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        self.auto_refresh.setChecked(config.pro_settings.get("auto_refresh", False))
        self.auto_refresh.toggled.connect(lambda v: self._on_pro_setting("auto_refresh", v))
        self.pro_card.content_layout().addWidget(self.auto_refresh)

        self.main_layout.addWidget(self.pro_card)
        self.pro_card.setVisible(config.is_pro)

    def _build_about_card(self):
        card = self._make_card("ℹ️ 关于星迹")

        about = (
            f"星迹 StarTrail v{__version__}\n\n"
            "本地运行的开源天文观测规划与实拍辅助桌面软件（PySide6 + Skyfield），全中文界面，不依赖后端服务，离线亦可完成核心观测计算。\n\n"
            "功能模块:\n"
            "  • 实时星空 — AR 球幕与多投影平面星图、时间模拟、观测设备星等过滤、相机/目镜 FOV 构图、双击打开内置天体详情面板\n"
            "  • 观测工作台 — 离线搜星、镜像/量角寻星图、多站多晚可观测窗口与不重叠排程、应用内提醒、带附件的现场观测记录与备份\n"
            "  • 观星预报 — 观测适宜度评分、逐小时观星窗口、朝霞与晚霞观赏潜力、5×5 周边云量网格与 NASA Worldview 影像入口\n"
            "  • 天文日历 — 月相日历、当月行星可见概况与近期天象日程（含本地日月食与可观测半球标注）\n"
            "  • 专题观测 — 月面地貌与天平动、行星与木卫事件、USNO 双星、变星比较星图与估光、小天体星历与卫星可见过境\n"
            "  • 器材与实拍 — 串口指向校准、ASCOM Alpaca 赤道仪控制与 GoTo、WCS FITS 构图、摄像头星场配准及 DirectML/CPU 预览降噪\n"
            "  • 全局辅助 — 新手/专业模式切换、全窗红光夜视、可调侧边栏宽度与视图状态记忆\n\n"
            "核心技术与数据来源:\n"
            "  • 历算与渲染 — Skyfield + JPL DE421、PySide6 + OpenGL 混合渲染 / 2D 自动降级、ONNX Runtime (DirectML / CPU)\n"
            "  • 本地离线目录 — HYG v4.1（10 万+ 恒星）、OpenNGC（1.2 万+ 深空天体）、USNO WDS、JPL Horizons 缓存、月面天平动内核\n"
            "  • 联网增强接口 — Open-Meteo、OpenWeatherMap（可选）、OpenSky ADS-B / ADSBDB / HexDB、NASA API / Worldview、Wikipedia、Windows 位置服务与 ipwho.is\n\n"
            "操作提示:\n"
            "  • 左侧栏上方可切换「🌙 新手 / ☀️ 专业」模式，底部可切换「红光夜视」，拖动侧栏右缘可调整宽度\n"
            "  • 球幕支持左键拖动、方向键转向、滚轮缩放与 R 键复位；双击天体打开详情（Esc 关闭），双击空白刷新\n"
            "  • 本软件默认即可使用基础星图、工作台与离线专题；天气、卫星、航空器与在线百科在联网时自动增强\n\n"
            "开源项目: https://github.com/HazardSun/StarTrail（MIT License）"
        )
        about_label = QLabel(about)
        about_label.setFont(Theme.body())
        about_label.setStyleSheet(f"color: {Theme.TEXT_MUTED}; line-height: 1.6; background: transparent;")
        about_label.setWordWrap(True)
        about_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.content_layout().addWidget(about_label)

        self.main_layout.addWidget(card)

    def _make_card(self, title):
        from app.widgets.glass_card import GlassCard
        card = GlassCard()
        card.set_title(title)
        return card

    def _on_city_changed(self, city):
        if city not in get_city_names():
            return
        self._cancel_location()
        lat, lon = get_coords(city)
        if self._save_location(LocationFix(city, lat, lon, "内置城市坐标", 480)):
            self.locate_status.setText("已应用内置城市坐标")

    def _on_light_changed(self, level):
        config.light_pollution = level
        config.save()
        self._light_desc.setText(_LIGHT_DESCS.get(level, ""))

    def _on_key_changed(self, key, value):
        # textChanged 每敲一个字符就触发，直接 save() 会造成每键一次磁盘写入。
        # 这里只更新内存值，落盘统一由 600ms 防抖定时器完成。
        config.api_keys[key] = value.strip()
        if not hasattr(self, "_key_save_timer"):
            self._key_save_timer = QTimer(self)
            self._key_save_timer.setSingleShot(True)
            self._key_save_timer.timeout.connect(config.save)
        self._key_save_timer.start(600)

    def _on_pro_setting(self, key, value):
        config.pro_settings[key] = value
        config.save()

    def hideEvent(self, event):
        if not self.ip_locate_btn.isEnabled() or self._ip_candidate is not None:
            self._cancel_location()
            self.locate_status.setText("已取消定位，保留当前观测地点。")
        # 离开设置页时立即把待写入的 API 密钥落盘，避免防抖窗口内切页丢失
        timer = getattr(self, "_key_save_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            config.save()
        super().hideEvent(event)

    def on_show(self):
        if not self._vulkan_requested:
            from app.api.system_monitor import get_vulkan_info
            from app.core.background_worker import run_in_background
            self._vulkan_requested = True
            run_in_background(get_vulkan_info, on_finished=self._show_vulkan_info,
                              on_error=lambda _: self._show_vulkan_info({}))
        self.pro_card.setVisible(config.is_pro)
        # 星空页的「3D」按钮会直接改配置并重建 GL；设置页可能早已构造，
        # 每次显示时同步一次，避免复选框仍显示旧的“关闭”状态。
        if hasattr(self, "gl_renderer_check"):
            self.gl_renderer_check.blockSignals(True)
            self.gl_renderer_check.setChecked(
                bool(config.pro_settings.get("gl_renderer", True)))
            self.gl_renderer_check.blockSignals(False)
        if hasattr(self, "tz_combo"):
            self._sync_timezone()

    def on_mode_changed(self, mode):
        self.pro_card.setVisible(mode == "professional")
        self._update_mode_display(mode)

    def _on_mode_selected(self, mode):
        if mode == config.mode:
            return
        config.mode = mode
        config.save()
        self._update_mode_hint(mode)
        self.mode_changed.emit(mode)

    def _update_mode_display(self, mode):
        self._mode_seg.set_current(mode)
        self._update_mode_hint(mode)

    def _update_mode_hint(self, mode):
        self.mode_hint.setText(
            f"当前: {'🔭 专业模式' if mode == 'professional' else '🌟 新手模式'}"
        )
