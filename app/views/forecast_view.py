from datetime import datetime
from html import escape
import time
import traceback

from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QFrame, QScrollArea, QSizePolicy, QTabWidget)
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontMetrics
from shiboken6 import isValid
from app.core.shutdown import safe_single_shot

from app.theme import Theme
from app.config import config
from app.widgets.glass_card import GlassCard
from app.widgets.ui_kit import MetricBar
from app.widgets.gauge import StargazingIndexGauge
from app.api.weather_api import (get_weather, get_forecast, calc_stargazing_index,
                                 check_precipitation, wind_direction, get_air_pollution,
                                 get_open_meteo_weather, cloud_cover, weather_number,
                                 current_precipitation_probability)
from app.api.astronomy_api import sky
from app.core.time_utils import site_now

SCORE_RULES = [
    ("云量", "≤30% 不扣 → 30-60% 扣≤25 → 60-90% 扣≤55 → ≥90% 扣≤70（且强制不建议观星）", "云量是决定性因素，权重最高，阴天过重直接判不可观星"),
    ("能见度", "≥10km 不扣 → 5-10km 扣 5 → 1-5km 扣 15 → <1km 扣 30", "大气通透度直接影响"),
    ("湿度", "≤80% 不扣 → >80% 扣 10", "湿度过高镜片易起雾"),
    ("月相", "新月 不扣 → 满月 扣 15", "月光越亮暗星越难见"),
    ("风速", "≤10m/s 不扣 → 10-15m/s 扣 5 → >15m/s 扣 15", "大风影响稳定性和舒适度"),
    ("光污染", "暗空区 不扣 → 乡村 扣 5 → 郊区 扣 15 → 城市 扣 25", "可在设置中修改观测环境"),
    # 新增 4 项因子（与 weather_api.calc_stargazing_index 的 breakpoints 因子名严格一致）
    ("太阳高度", "< -18° 不扣（天文夜全黑）→ -18~-12° 扣10（航海暮光）→ -12~-6° 扣25（暮光）→ ≥ -6° 扣45（且强制不建议观星）", "天空是否全黑比云量更基础，未全黑直接终止观测"),
    ("降水", "实况有雨/雪 扣45 → 降水概率≥60% 扣30 → ≥30% 扣15 → 否则不扣", "降水直接终止观测"),
    ("露点差", "气温-露点 >4℃ 不扣 → 2-4℃ 扣5 → <2℃ 扣10", "差值过小镜头易结露，设备失效"),
    ("大气透明度", "PM2.5 ≤35 不扣 → 35-75 扣5 → 75-150 扣12 → >150 扣20", "雾霾气溶胶降低通透度，星点发灰"),
]

# 扣分明细卡片统一遍历的因子列表（与算法 breakpoints 因子名完全一致）。
# 集中定义可消除 _build_score_breakdown / _update_breakdown 两处硬编码不同步的隐患（本 bug 根因）。
BREAKDOWN_FACTORS = [
    "云量", "能见度", "湿度", "月相", "风速", "光污染",
    "太阳高度", "降水", "露点差", "大气透明度",
]

# 各因子最大可能扣分，用于将 MetricBar 按比例归一化到 0-100，避免溢出。
BREAKDOWN_MAX = {
    "云量": 70, "能见度": 30, "湿度": 10, "月相": 15, "风速": 15,
    "光污染": 25, "太阳高度": 45, "降水": 45, "露点差": 10, "大气透明度": 20,
}


def _weather_key():
    """缓存键：坐标或密钥变化后，旧地点的天气/空气质量必须立即失效。"""
    return (round(float(config.latitude), 4), round(float(config.longitude), 4),
            getattr(config, "utc_offset_minutes", None),
            str(config.api_keys.get("openweather", "")), site_now().date())


def _tonight_reference(dt=None):
    """评分与月相参考时刻：白天取观测点 22:00，深夜取当前时刻。"""
    dt = dt or site_now()
    if 5 <= dt.hour < 22:
        return dt.replace(hour=22, minute=0, second=0, microsecond=0)
    return dt


class ForecastView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("view")

        view_layout = QVBoxLayout(self)
        view_layout.setContentsMargins(24, 18, 20, 12)
        view_layout.setSpacing(12)
        view_layout.addWidget(self._build_header())
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("观星预报栏目")
        self.tabs.setUsesScrollButtons(True)
        view_layout.addWidget(self.tabs)
        self.main_layout = self._add_tab("观测概况")
        self._cloud_page = self._add_tab("云图")
        self._glow_page = self._add_tab("朝霞晚霞")
        self._score_page = self._add_tab("评分明细")
        self._cloud_widget = self._glow_widget = None
        self._score_rows = None
        self._breakpoints = []

        self._build_score_card()
        self._build_hourly_card()
        self._build_conditions()
        self._build_precip_card()
        self._build_sun_moon_card()
        self._build_moon_planet()
        self._build_pro_forecast()

        self._weather_cache = None
        self._forecast_cache = None
        self._aqi_cache = None
        self._env_cache = None
        self._weather_cache_key = None
        self._forecast_cache_key = None
        self._aqi_cache_key = None
        self._weather_cache_time = 0
        self._weather_inflight = None
        self._weather_retry = False
        self._astro_inflight = None
        self._hourly_inflight = None
        self._pro_request = None
        self._window_key = None
        self._window = None
        self._display_key = None
        self._queued_refresh = None
        self._last_refresh = 0
        self._date_timer = QTimer(self)
        self._date_timer.setInterval(60000)
        self._date_timer.timeout.connect(self._check_date)
        QApplication.instance().applicationStateChanged.connect(self._on_app_state)
        self.tabs.currentChanged.connect(self._activate_tab)

    def _add_tab(self, title):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(Theme.scroll_style())
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("forecastPage")
        content.setStyleSheet(f"QWidget#forecastPage {{ background: {Theme.BG_PRIMARY}; }}")
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(4, 12, 8, 12)
        layout.setSpacing(16)
        scroll.setWidget(content)
        self.tabs.addTab(scroll, title)
        return layout

    @property
    def cloud_map(self):
        if self._cloud_widget is None:
            from app.widgets.cloud_map import CloudMapCard
            self._cloud_widget = CloudMapCard()
            self._cloud_page.addWidget(self._cloud_widget)
        return self._cloud_widget

    @property
    def glow_card(self):
        if self._glow_widget is None:
            from app.widgets.glow_card import GlowCard
            self._glow_widget = GlowCard()
            self._glow_page.addWidget(self._glow_widget)
        return self._glow_widget

    def _ensure_score_details(self):
        if self._score_rows is None:
            self._build_score_breakdown()
            self._build_score_rules()
            self._update_breakdown(self._breakpoints)

    @property
    def _breakdown_widgets(self):
        self._ensure_score_details()
        return self._score_rows

    def _activate_tab(self, index):
        if index == 3:
            self._ensure_score_details()
        elif self.isVisible() and index == 1:
            self.cloud_map.refresh()
        elif self.isVisible() and index == 2:
            self.glow_card.refresh()

    def _build_header(self):
        header = QFrame()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(4)

        title = QLabel("🔭 观星预报")
        title.setFont(Theme.h1())
        title.setStyleSheet(f"color: {Theme.TEXT_PRIMARY};")

        subtitle = QLabel("查看当前观星条件、未来夜间窗口和降水预报")
        subtitle.setFont(Theme.body())
        subtitle.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")

        self.location_detail = QLabel("")
        self.location_detail.setFont(Theme.caption())
        self.location_detail.setStyleSheet(f"color: {Theme.ACCENT};")

        header_layout.addWidget(title)
        header_layout.addWidget(subtitle)
        header_layout.addWidget(self.location_detail)
        return header

    def _build_score_card(self):
        card = GlassCard()
        card.set_title("🌟 当前观星适宜度")

        # ── 圆形仪表盘居中（已包含分数 + 等级文字）──
        gauge_row = QHBoxLayout()
        gauge_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.gauge = StargazingIndexGauge(value=None, size=140, stroke_width=12)
        gauge_row.addWidget(self.gauge)

        card.content_layout().addLayout(gauge_row)

        # ── 评级文字 + 建议行（核心原因说明）──
        self.rating_label = QLabel("")
        self.rating_label.setFont(Theme.font(15, bold=True))
        self.rating_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rating_label.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        card.content_layout().addWidget(self.rating_label)

        self.advice_label = QLabel("")
        self.advice_label.setFont(Theme.body())
        self.advice_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.advice_label.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
        card.content_layout().addWidget(self.advice_label)

        # 底部进度条参考
        self.score_bar = MetricBar(0, Theme.TEXT_MUTED, height=6)
        self.score_bar.setFixedHeight(6)
        card.content_layout().addWidget(self.score_bar)
        self.main_layout.addWidget(card)

    def _build_score_rules(self):
        card = GlassCard()
        card.set_title("📊 评分规则")
        html = "<div style='line-height:1.6'>"
        for factor, rule, note in SCORE_RULES:
            html += f"<b style='color:{Theme.TEXT_PRIMARY}'>{factor}</b><br>"
            html += f"<span style='color:{Theme.TEXT_SECONDARY};font-size:11px'>{escape(rule)}</span><br>"
            html += f"<span style='color:{Theme.TEXT_MUTED};font-size:10px'>{note}</span><br><br>"
        html += "</div>"
        label = QLabel(html)
        label.setWordWrap(True)
        label.setOpenExternalLinks(False)
        label.setStyleSheet("background:transparent;")
        card.content_layout().addWidget(label)
        self._score_page.addWidget(card)

    def _build_hourly_card(self):
        """逐小时观星窗口（E8）+ 本地光污染等级（E9）。

        数据源 Open-Meteo（免密钥），**不受 OWM Key 缺失影响**——这是本卡片
        能在"无 Key"时仍然可用的关键。太阳/月亮高度由 astronomy_api 注入。
        """
        card = GlassCard()
        card.set_title("🕐 逐小时观星窗口")
        self.hourly_label = QLabel("加载中…")
        self.hourly_label.setWordWrap(True)
        self.hourly_label.setStyleSheet("background:transparent;")
        card.content_layout().addWidget(self.hourly_label)
        self.main_layout.addWidget(card)
        self.hourly_card = card

    def _update_hourly(self):
        """后台拉取逐小时指数与光污染等级，回主线程渲染。"""
        if not isValid(self):
            return
        key = (_weather_key(), config.light_pollution)
        if self._hourly_inflight and self._hourly_inflight[0] == key:
            return
        request = (key, object())
        self._hourly_inflight = request
        self.hourly_label.setText("正在获取逐小时预报…")
        from app.core.background_worker import run_in_background
        from app.api.stargazing_forecast import (
            build_hourly_index, LightPollutionSampler, bortle_mag_penalty)
        lat, lon = config.latitude, config.longitude

        def _fetch():
            lp = LightPollutionSampler.sample(lat, lon)

            return (build_hourly_index(lat, lon,
                                       hours=36, bortle=lp["bortle"],
                                       use_ephemeris=True),
                    lp)

        def _on_done(result):
            if not isValid(self) or self._hourly_inflight is not request:
                return
            self._hourly_inflight = None
            if (_weather_key(), config.light_pollution) != key:
                if self.isVisible():
                    safe_single_shot(0, self._update_hourly)
                return
            try:
                idx, lp = result
            except Exception:
                return
            if not idx:
                self.hourly_label.setText(
                    "逐小时预报暂不可用（Open-Meteo 无响应）。")
                return
            lines = []
            if lp["bortle"] is None:
                lines.append(f"光污染按设置「{lp['label']}」评分。<br>")
            else:
                lines.append(
                    f"夜光栅格估算：<b>Bortle {lp['bortle']}</b> · {lp['label']} · "
                    f"SQM≈{lp['sqm']} mag/arcsec²<br>"
                    f"肉眼可见星等上限约 <b>{bortle_mag_penalty(lp['bortle'])}</b> 等<br>")
            # 只列夜间时段（白天没有观星意义），最多 12 行防止卡片过长
            night = [o for o in idx if o.get("is_night")]
            if not night:
                lines.append("预报时段内，太阳始终高于或等于地平线下 6°。")
            else:
                best = [o for o in night if o.get("best")]
                if best:
                    bs = best[0]
                    lines.append(
                        f"⭐ <b>最佳窗口：{bs['time']:%m-%d %H:%M}</b>"
                        f"（指数 {bs['score']}）<br>")
                lines.append("<div style='font-family:monospace;font-size:11px'>")
                for o in night[:12]:
                    if o["score"] is None:
                        lines.append(f"{o['time']:%m-%d %H:%M}  云量缺测，暂无评分<br>")
                        continue
                    bar_len = int(round(o["score"] / 6.25))  # 0-100 → 0-16
                    bar = "█" * bar_len + "░" * (16 - bar_len)
                    cloud = o.get("cloud")
                    cloud_s = f"{cloud:.0f}%" if isinstance(cloud, (int, float)) else "--"
                    tag = " ⭐" if o.get("best") else ""
                    lines.append(f"{o['time']:%m-%d %H:%M}  {bar} {o['score']:3d}"
                                 f"  云{cloud_s:>5}{tag}<br>")
                lines.append("</div>")
            self.hourly_label.setText("".join(lines))

        def _on_error(err):
            if not isValid(self) or self._hourly_inflight is not request:
                return
            self._hourly_inflight = None
            if (_weather_key(), config.light_pollution) != key:
                return
            self.hourly_label.setText(f"逐小时预报获取失败：{err}")

        run_in_background(_fetch, on_finished=_on_done, on_error=_on_error)

    def _build_precip_card(self):
        card = GlassCard()
        card.set_title("🌧 未来降水预报")

        row = QHBoxLayout()
        row.setSpacing(8)

        self._precip_source = QLabel("")
        self._precip_source.setFont(Theme.caption())
        self._precip_source.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")
        card.content_layout().addWidget(self._precip_source)
        self._precip_labels = {}
        for label, hours, icon in [("2小时", 2, "⏳"), ("8小时", 8, "🌤"), ("12小时", 12, "☁️"), ("24小时", 24, "🌦")]:
            frame = QFrame()
            frame.setObjectName("card")
            frame.setStyleSheet(Theme.card_style())
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(8, 8, 8, 8)
            fl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            title = QLabel(f"{icon} {label}")
            title.setFont(Theme.caption())
            title.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            fl.addWidget(title)

            val = QLabel("--")
            val.setWordWrap(True)
            val.setFont(Theme.font(12, bold=True))
            val.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
            val.setAlignment(Qt.AlignmentFlag.AlignCenter)
            fl.addWidget(val)

            row.addWidget(frame)
            self._precip_labels[label] = val

        card.content_layout().addLayout(row)
        self.main_layout.addWidget(card)

    def _build_sun_moon_card(self):
        card = GlassCard()
        card.set_title("☀️🌙 日月升落")

        row = QHBoxLayout()
        row.setSpacing(16)

        sun_frame = QFrame()
        sun_frame.setObjectName("card")
        sun_frame.setStyleSheet(Theme.card_style())
        sun_layout = QVBoxLayout(sun_frame)
        sun_layout.setContentsMargins(16, 12, 16, 12)
        sun_layout.setSpacing(4)
        sun_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        sun_icon = QLabel("☀️")
        sun_icon.setFont(Theme.font(24))
        sun_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sun_icon.setStyleSheet("background: transparent;")
        sun_layout.addWidget(sun_icon)

        sun_title = QLabel("太阳")
        sun_title.setFont(Theme.font(12, bold=True))
        sun_title.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        sun_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sun_layout.addWidget(sun_title)

        self.sunrise_label = QLabel("--:--")
        self.sunrise_label.setFont(Theme.body())
        self.sunrise_label.setStyleSheet(f"color: {Theme.STAR_GOLD}; background: transparent;")
        self.sunrise_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sun_layout.addWidget(self.sunrise_label)

        self.sunrise_title = QLabel("日出")
        self.sunrise_title.setFont(Theme.caption())
        self.sunrise_title.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.sunrise_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sun_layout.addWidget(self.sunrise_title)

        self.sunset_label = QLabel("--:--")
        self.sunset_label.setFont(Theme.body())
        self.sunset_label.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        self.sunset_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sun_layout.addWidget(self.sunset_label)

        self.sunset_title = QLabel("日落")
        self.sunset_title.setFont(Theme.caption())
        self.sunset_title.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.sunset_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sun_layout.addWidget(self.sunset_title)

        row.addWidget(sun_frame)

        moon_frame = QFrame()
        moon_frame.setObjectName("card")
        moon_frame.setStyleSheet(Theme.card_style())
        moon_layout = QVBoxLayout(moon_frame)
        moon_layout.setContentsMargins(16, 12, 16, 12)
        moon_layout.setSpacing(4)
        moon_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        moon_icon = QLabel("🌙")
        moon_icon.setFont(Theme.font(24))
        moon_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_icon.setStyleSheet("background: transparent;")
        moon_layout.addWidget(moon_icon)

        moon_title = QLabel("月亮")
        moon_title.setFont(Theme.font(12, bold=True))
        moon_title.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        moon_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_layout.addWidget(moon_title)

        self.moonrise_label = QLabel("--:--")
        self.moonrise_label.setFont(Theme.body())
        self.moonrise_label.setStyleSheet(f"color: {Theme.STAR_GOLD}; background: transparent;")
        self.moonrise_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_layout.addWidget(self.moonrise_label)

        self.moonrise_title = QLabel("月出")
        self.moonrise_title.setFont(Theme.caption())
        self.moonrise_title.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.moonrise_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_layout.addWidget(self.moonrise_title)

        self.moonset_label = QLabel("--:--")
        self.moonset_label.setFont(Theme.body())
        self.moonset_label.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        self.moonset_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_layout.addWidget(self.moonset_label)

        self.moonset_title = QLabel("月落")
        self.moonset_title.setFont(Theme.caption())
        self.moonset_title.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.moonset_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_layout.addWidget(self.moonset_title)

        row.addWidget(moon_frame)
        card.content_layout().addLayout(row)

        self.main_layout.addWidget(card)

    def _build_score_breakdown(self):
        card = GlassCard()
        card.set_title("📉 今日扣分明细")

        self._score_rows = {}
        # 使用统一因子列表遍历，新增 4 项与算法自动同步，不再硬编码 6 项。
        for factor in BREAKDOWN_FACTORS:
            row = QHBoxLayout()
            row.setSpacing(8)

            name = QLabel(factor)
            name.setFont(Theme.font(12, bold=True))
            name.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
            # 因子名最长 5 字（"大气透明度"），56px 会被截断 → 放宽到 80px 容纳。
            name.setFixedWidth(80)
            row.addWidget(name)

            val = QLabel("--")
            val.setFont(Theme.body())
            val.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
            # 值文本最长实测 "10-15m/s"=136px（YaHei 13），放宽到 150px 容纳；
            # 同时启用省略号，万一字体回退导致更宽也不会撑破布局。
            val.setFixedWidth(150)
            val.setWordWrap(False)
            row.addWidget(val)

            bar = MetricBar(0, Theme.ACCENT, height=8)
            row.addWidget(bar, 1)

            deduct = QLabel("-0")
            deduct.setFont(Theme.font(12, bold=True))
            deduct.setStyleSheet(f"color: {Theme.SUCCESS}; background: transparent;")
            deduct.setFixedWidth(40)
            deduct.setAlignment(Qt.AlignmentFlag.AlignRight)
            row.addWidget(deduct)

            self._score_rows[factor] = {
                "val": val, "bar": bar, "deduct": deduct
            }

            card.content_layout().addLayout(row)

        self._score_page.addWidget(card)

    def _update_breakdown(self, breakpoints):
        self._breakpoints = breakpoints
        if self._score_rows is None:
            return
        # 使用统一因子列表遍历，新增 4 项自动同步。
        for factor in BREAKDOWN_FACTORS:
            w = self._score_rows.get(factor)
            if not w:
                continue

            try:
                found = [b for b in breakpoints
                         if isinstance(b, (list, tuple)) and len(b) >= 3 and b[0] == factor]
            except TypeError:
                found = []
            if found:
                _, raw, pts_str = found[0][:3]
                # 防御性：封顶项第 3 元素可能是文案（如 "不建议"）或直接是 int，
                # 统一走 float() 转换，避免 .lstrip / int() 在非字符串上抛异常炸掉整个 UI。
                try:
                    pts = int(float(pts_str))
                except (TypeError, ValueError):
                    pts = 0
                # QLabel 无 setTextElideMode，手动用字体度量在固定宽度内省略，
                # 防止极端字体下值文本超出列宽撑破布局。
                val_w = w["val"]
                fm = QFontMetrics(val_w.font())
                elided = fm.elidedText(str(raw), Qt.TextElideMode.ElideRight,
                                       max(val_w.width(), 150))
                val_w.setText(elided)
                w["deduct"].setText(f"-{pts}")
                if pts == 0:
                    w["deduct"].setStyleSheet(f"color: {Theme.SUCCESS}; font-size: 12px; font-weight: bold; background: transparent;")
                    w["bar"].setValue(0)
                    w["bar"].setColor(Theme.SUCCESS)
                elif pts <= 10:
                    w["deduct"].setStyleSheet(f"color: {Theme.WARNING}; font-size: 12px; font-weight: bold; background: transparent;")
                    w["bar"].setValue(self._bar_value(factor, pts))
                    w["bar"].setColor(Theme.WARNING)
                else:
                    w["deduct"].setStyleSheet(f"color: {Theme.DANGER}; font-size: 12px; font-weight: bold; background: transparent;")
                    w["bar"].setValue(self._bar_value(factor, pts))
                    w["bar"].setColor(Theme.DANGER)
            else:
                w["val"].setText("--")
                w["deduct"].setText("-0")
                # 补回漏掉的 background: transparent;（避免继承 Qt 调色板 Base 色显示黑框）。
                w["deduct"].setStyleSheet(f"color: {Theme.SUCCESS}; font-size: 12px; font-weight: bold; background: transparent;")
                w["bar"].setValue(0)
                w["bar"].setColor(Theme.SUCCESS)

    @staticmethod
    def _bar_value(factor, pts):
        """按各因子最大可能扣分归一化到 0-100，并夹紧避免 overflow。"""
        max_pts = BREAKDOWN_MAX.get(factor, 45)
        return max(0, min(100, int(pts / max_pts * 100)))

    def _build_conditions(self):
        card = GlassCard()
        card.set_title("🌤 当前天气详情")

        self._weather_icon = QLabel()
        self._weather_icon.setFont(Theme.font(32))
        self._weather_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._weather_icon.setStyleSheet("background: transparent;")
        card.content_layout().addWidget(self._weather_icon)

        self.weather_source = QLabel("")
        self.weather_source.setFont(Theme.caption())
        self.weather_source.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")
        card.content_layout().addWidget(self.weather_source)
        self.condition_labels = {}
        for label in ["天气状况", "温度", "体感温度", "气压", "湿度", "云量", "能见度", "风向", "风速", "PM2.5"]:
            val_label = QLabel("--")
            val_label.setFont(Theme.body())
            val_label.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
            card.add_row(label, val_label)
            self.condition_labels[label] = val_label

        self.main_layout.addWidget(card)

    def _build_moon_planet(self):
        row = QHBoxLayout()
        row.setSpacing(16)

        moon_card = GlassCard()
        moon_card.set_title("🌙 月相")
        self.moon_icon = QLabel("--")
        self.moon_icon.setFont(Theme.font(36))
        self.moon_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.moon_icon.setStyleSheet("background: transparent;")
        moon_card.content_layout().addWidget(self.moon_icon)
        self.moon_name = QLabel("--")
        self.moon_name.setFont(Theme.h2())
        self.moon_name.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        self.moon_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_card.content_layout().addWidget(self.moon_name)
        self.moon_illum = QLabel("--")
        self.moon_illum.setFont(Theme.body())
        self.moon_illum.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
        self.moon_illum.setAlignment(Qt.AlignmentFlag.AlignCenter)
        moon_card.content_layout().addWidget(self.moon_illum)
        row.addWidget(moon_card)

        planet_card = GlassCard()
        planet_card.set_title("🪐 今晚行星")
        self.planet_list = QWidget()
        self.planet_list_layout = QVBoxLayout(self.planet_list)
        self.planet_list_layout.setContentsMargins(0, 0, 0, 0)
        self.planet_list_layout.setSpacing(4)
        self.planet_list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        planet_card.content_layout().addWidget(self.planet_list, 1)
        row.addWidget(planet_card)

        self.main_layout.addLayout(row)

    def _build_pro_forecast(self):
        self.pro_section = QFrame()
        pro_layout = QVBoxLayout(self.pro_section)
        pro_layout.setContentsMargins(0, 0, 0, 0)
        pro_layout.setSpacing(12)

        pro_header = QLabel("🔬 专业预报参数")
        pro_header.setFont(Theme.h3())
        pro_header.setStyleSheet(f"color: {Theme.STAR_GOLD};")
        pro_layout.addWidget(pro_header)

        self.pro_info = QLabel("切换至专业模式查看详细技术参数")
        self.pro_info.setFont(Theme.body())
        self.pro_info.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        self.pro_info.setWordWrap(True)
        pro_layout.addWidget(self.pro_info)

        self.main_layout.addWidget(self.pro_section)
        if not config.is_pro:
            self.pro_section.hide()

    def _check_date(self, foreground=False):
        # Use wall time so a sleeping PC does not leave a pre-sleep observation
        # on screen. Slow refresh follows the chart's 10-minute normal cadence.
        age = time.time() - self._last_refresh
        interval = 300 if config.pro_settings.get("auto_refresh") else 600
        if self._weather_retry:
            interval = 0 if foreground else 60
        if self._display_key != (_weather_key(), config.light_pollution) or not 0 <= age < interval:
            self.on_show()
        else:
            self._activate_tab(self.tabs.currentIndex())

    def _on_app_state(self, state):
        if state == Qt.ApplicationState.ApplicationActive and self.isVisible() and self._display_key:
            self._check_date(foreground=True)

    def showEvent(self, event):
        super().showEvent(event)
        self._date_timer.start()

    def hideEvent(self, event):
        self._date_timer.stop()
        if self._queued_refresh is not None:
            self._queued_refresh = None
            self._last_refresh = float("-inf")
        super().hideEvent(event)

    def on_show(self):
        key = _weather_key()
        self.location_detail.setText(f"📍 {config.city_name}  ({config.latitude:.4f}°, {config.longitude:.4f}°)")
        stamp = time.time()
        interval = 300 if config.pro_settings.get("auto_refresh") else 600
        if (self._display_key == (key, config.light_pollution) and not self._weather_retry
                and 0 <= stamp - self._last_refresh < interval):
            self._activate_tab(self.tabs.currentIndex())
            if config.is_pro:
                self._update_pro_data()
            return
        if self._display_key is not None and self._display_key[0] != key:
            self._apply_weather({"error": "loading"})
            self._apply_forecast(None)
            self.hourly_label.setText("正在获取逐小时预报…")
            self._cached_moon_phase = {}
            self.moon_icon.clear()
            self.moon_name.clear()
            self.moon_illum.clear()
            self.pro_info.clear()
            for label in (self.sunrise_label, self.sunset_label, self.moonrise_label, self.moonset_label):
                label.setText("--:--")
            while self.planet_list_layout.count():
                self.planet_list_layout.takeAt(0).widget().deleteLater()
        self._display_key = (key, config.light_pollution)
        self._last_refresh = stamp
        token = self._queued_refresh = object()

        def start():
            if isValid(self) and self._queued_refresh is token:
                self._queued_refresh = None
                self._refresh_data()

        safe_single_shot(0, start)

    def on_mode_changed(self, mode):
        self.pro_section.setVisible(mode == "professional")
        if mode == "professional" and self.isVisible() and self._display_key is not None:
            self._update_pro_data()

    def _refresh_data(self):
        if not isValid(self):
            return
        self._update_astronomy()
        self._update_weather()
        self._update_hourly()
        self._activate_tab(self.tabs.currentIndex())
        if config.is_pro:
            self._update_pro_data()

    def _update_weather(self):
        if not isValid(self):
            return
        key = _weather_key()
        now = time.time()
        if (self._weather_cache and self._weather_cache_key == key
                and self._env_cache is not None
                and not self._weather_retry and 0 <= now - self._weather_cache_time < 120):
            aqi = self._aqi_cache if self._aqi_cache_key == key else None
            forecast = self._forecast_cache if self._forecast_cache_key == key else None
            self._apply_weather(self._weather_cache, aqi=aqi, env=self._env_cache)
            self._apply_forecast(forecast)
            return
        if (self._weather_inflight and self._weather_inflight[0] == key
                and 0 <= now - self._weather_inflight[1] < 600):
            return

        from app.core.background_worker import run_in_background

        request = (key, now)
        self._weather_inflight = request
        lat, lon = config.latitude, config.longitude
        api_key = config.api_keys.get("openweather", "")

        def _fetch():
            # 所有网络与 Skyfield 计算都在 worker 中完成。缓存命中时也绝不
            # 在 GUI 线程补 AQI/星历，否则一次失败的 AQI 会让页面冻结 20s。
            if api_key:
                weather = get_weather(lat=lat, lon=lon, api_key=api_key)
                forecast = get_forecast(lat=lat, lon=lon, api_key=api_key)
                aqi = get_air_pollution(lat=lat, lon=lon, api_key=api_key)
                missing_weather = not isinstance(weather, dict) or not weather or "error" in weather
                missing_forecast = not isinstance(forecast, dict) or not isinstance(forecast.get("list"), list) or not forecast["list"]
                if missing_weather or missing_forecast:
                    model_weather, model_forecast = get_open_meteo_weather(lat, lon)
                    if missing_weather:
                        weather = model_weather
                    if missing_forecast:
                        forecast = model_forecast
            else:
                weather, forecast = get_open_meteo_weather(lat, lon)
                aqi = None
            ref_dt = site_now()
            stamp = weather_number(weather.get("dt")) if isinstance(weather, dict) else None
            if stamp is not None:
                try:
                    ref_dt = datetime.fromtimestamp(stamp, tz=ref_dt.tzinfo)
                except (ValueError, OSError, OverflowError):
                    pass
            env = {"sun_alt": None, "moon_alt": None, "moon_phase": None, "time": ref_dt}
            if not isinstance(weather, dict) or "error" in weather:
                return weather, forecast, aqi, env
            try:
                env["sun_alt"] = (sky.get_sun_position(ref_dt) or {}).get("altitude")
                moon = sky.get_moon_position(ref_dt) or {}
                env["moon_alt"] = moon.get("altitude")
                env["moon_phase"] = moon.get("phase") or sky.get_moon_phase(ref_dt)
            except Exception:
                pass
            return weather, forecast, aqi, env

        def _on_done(result):
            if not isValid(self) or self._weather_inflight is not request:
                return
            self._weather_inflight = None
            if _weather_key() != key or not 0 <= time.time() - now < 600:
                if self.isVisible():
                    safe_single_shot(0, self._update_weather)
                else:
                    self._last_refresh = float("-inf")
                return
            try:
                weather, forecast, aqi, env = result
                self._weather_cache = weather if isinstance(weather, dict) and "error" not in weather else None
                self._weather_cache_key = key
                self._weather_cache_time = time.time()
                self._env_cache = env
                self._forecast_cache = forecast if isinstance(forecast, dict) and "error" not in forecast else None
                self._forecast_cache_key = key
                self._aqi_cache = aqi if isinstance(aqi, dict) and "error" not in aqi else None
                self._aqi_cache_key = key
                self._weather_retry = (self._weather_cache is None or self._forecast_cache is None)
                self._apply_weather(weather, aqi=aqi, env=env)
                self._apply_forecast(forecast)
                if config.is_pro:
                    self._update_pro_data()
            except Exception:
                traceback.print_exc()

        def _on_error(_err):
            if not isValid(self) or self._weather_inflight is not request:
                return
            self._weather_inflight = None
            if _weather_key() != key:
                if self.isVisible():
                    safe_single_shot(0, self._update_weather)
                else:
                    self._last_refresh = float("-inf")
                return
            self._weather_retry = True
            self._apply_weather(None)
            self._apply_forecast(None)

        run_in_background(_fetch, on_finished=_on_done, on_error=_on_error)

    def _apply_weather(self, weather, aqi=None, env=None):
        env = env if isinstance(env, dict) else {}
        moon_phase = env.get("moon_phase")
        if not moon_phase:
            moon_phase = getattr(self, '_cached_moon_phase', {}) or {}

        if isinstance(weather, dict) and "error" not in weather:
            # OpenWeatherMap 在部分站点会把 clouds / main / wind 显式返回 null；
            # 此时 dict.get(key, {}) 拿到的是 None 而非默认 {}，紧接着的
            # .get("all", 0) 会抛 AttributeError，让整个预报页停在"加载中"。
            def _obj(key):
                v = weather.get(key)
                return v if isinstance(v, dict) else {}

            main = _obj("main")
            clouds = cloud_cover(weather)
            vis = weather_number(weather.get("visibility"))
            wind = _obj("wind")
            descriptions = weather.get("weather")
            w0 = descriptions[0] if isinstance(descriptions, list) and descriptions and isinstance(descriptions[0], dict) else {}
            desc = w0.get("description")
            desc = desc if isinstance(desc, str) and desc else "--"
            category = w0.get("main")
            night = str(w0.get("icon", "")).endswith("n")
            icons = {"Thunderstorm": "⛈", "Drizzle": "🌦", "Rain": "🌧", "Snow": "🌨",
                     "Mist": "🌫", "Smoke": "🌫", "Haze": "🌫", "Dust": "🌫", "Fog": "🌫",
                     "Clear": "🌙" if night else "☀️",
                     "Clouds": "☁️" if night or (clouds is not None and clouds > 80) else "⛅"}
            self._weather_icon.setText(f"{icons.get(str(category), '')}  {desc}".strip())
            self.condition_labels["天气状况"].setText(desc)
            for label, raw, unit in (
                ("温度", main.get("temp"), "°C"), ("体感温度", main.get("feels_like"), "°C"),
                ("气压", main.get("pressure"), " hPa"), ("湿度", main.get("humidity"), "%"),
                ("云量", clouds, "%"), ("风速", wind.get("speed"), " m/s"),
            ):
                val = weather_number(raw)
                self.condition_labels[label].setText(f"{val:g}{unit}" if val is not None else "--")
            self.condition_labels["能见度"].setText(f"{vis / 1000:.1f} km" if vis is not None else "--")
            direction = weather_number(wind.get("deg"))
            self.condition_labels["风向"].setText(wind_direction(direction) if direction is not None else "--")
            gust = weather_number(wind.get("gust"))
            if gust is not None and gust > 0:
                speed = self.condition_labels["风速"]
                speed.setText(f"{speed.text()}  (阵风 {gust:g} m/s)")

            source = weather.get("source", "OpenWeather 当前天气")
            stamp = weather_number(weather.get("dt"))
            if stamp is not None:
                try:
                    updated = datetime.fromtimestamp(stamp, tz=site_now().tzinfo)
                    source += f" · 观测点时间 {updated:%m-%d %H:%M}"
                except (ValueError, OSError, OverflowError):
                    pass
            self.weather_source.setText(source)

            # 太阳/月亮高度来自 worker 的 env 快照；缓存命中时也不在 GUI
            # 线程重新加载星历或补网络请求。
            sun_alt = env.get("sun_alt")
            moon_alt = env.get("moon_alt")
            pm25 = aqi.get("pm2_5") if (isinstance(aqi, dict) and "error" not in aqi) else None
            pm25 = weather_number(pm25)
            self.condition_labels["PM2.5"].setText(f"{pm25:g} µg/m³" if pm25 is not None else "--")
            # 只用覆盖实况时刻的预报段；夜间风险另见逐小时与降水卡。
            fc = (self._forecast_cache
                  if self._forecast_cache_key == _weather_key() else None)
            reference = env.get("time") or site_now()
            pop = current_precipitation_probability(fc, reference.timestamp())
            score, desc, color, bp = calc_stargazing_index(
                weather, moon_phase, sun_altitude=sun_alt,
                moon_altitude=moon_alt, aqi_pm25=pm25, pop=pop)
            self.gauge.setVisible(clouds is not None)
            self.score_bar.setVisible(clouds is not None)
            self.gauge.setValue(score)
            self.score_bar.setValue(score)
            self.score_bar.setColor(color)
            daylight = sun_alt is not None and sun_alt >= -6
            if clouds is not None and daylight:
                desc = "太阳尚高，当前不适合观星"
            self.rating_label.setText(desc.replace("今晚", "当前"))
            self.rating_label.setStyleSheet(f"color: {color}; background: transparent; font-size: 15px; font-weight: bold;")
            # 从扣分明细生成一句话原因
            # 安全过滤：封顶项扣分文本为 "不建议" 等非数字，不能 int()
            main_deducts = []
            for f, _, p in bp:
                ptxt = str(p).lstrip("-")
                if ptxt.isdigit():
                    pv = int(p)
                    if pv > 0:
                        main_deducts.append((f, pv))
            if clouds is None:
                self.advice_label.clear()
            elif daylight:
                self.advice_label.setText("夜间观测时段见逐小时预报。")
            elif main_deducts:
                reasons = ", ".join(f"{f} -{p}" for f, p in sorted(main_deducts, key=lambda x: -x[1])[:3])
                self.advice_label.setText(f"主要扣分项：{reasons}")
            else:
                self.advice_label.setText("已获取的条件均无扣分。")
            self._update_breakdown(bp)
        else:
            if weather is None:
                err = "network"
            elif isinstance(weather, dict):
                err = weather.get("error", "")
            else:
                err = "no_key"
            code = weather.get("code", "?") if isinstance(weather, dict) else "?"
            msgs = {
                "no_key": "请在设置中填写 OpenWeather API 密钥",
                "invalid_key": "API 密钥无效，请在设置中检查并重新填写",
                "timeout": "天气服务连接超时",
                "http_error": f"天气服务返回错误 (HTTP {code})",
                "network": "网络连接失败，请检查网络设置",
                "loading": "正在获取观测点天气…",
                "parse_error": "天气数据不完整，暂无评分",
            }
            msg = msgs.get(err, "网络连接失败，请检查网络设置")
            self.gauge.hide()
            self.score_bar.hide()
            self.weather_source.clear()
            self.gauge.setValue(0)
            self.score_bar.setValue(0)
            self.score_bar.setColor(Theme.TEXT_MUTED)
            self.rating_label.setText(msg)
            self.rating_label.setStyleSheet(f"color: {Theme.DANGER}; background: transparent; font-size: 15px; font-weight: bold;")
            self.advice_label.setText("")
            # 失败时清掉上一轮天气详情，避免旧温度/云量看起来仍是实况。
            try:
                for label in self.condition_labels.values():
                    label.setText("--")
                self._weather_icon.setText("数据不可用")
            except Exception:
                pass
            self._update_breakdown([])

    def _apply_forecast(self, forecast):
        if isinstance(forecast, dict) and "error" not in forecast:
            self._precip_source.setText(forecast.get("source", "OpenWeather 3 小时预报"))
            self._update_precip(forecast)
        else:
            self._precip_source.clear()
            for lbl in ["2小时", "8小时", "12小时", "24小时"]:
                self._precip_labels[lbl].setText("--")

    def _update_precip(self, forecast):
        periods = [("2小时", 2), ("8小时", 8), ("12小时", 12), ("24小时", 24)]
        for label, hours in periods:
            result = check_precipitation(forecast, hours)
            if result["has_precip"]:
                text = result["desc"]
                color = Theme.DANGER if (result["prob"] or 0) >= 50 else Theme.WARNING
            else:
                text = result["desc"]
                color = Theme.TEXT_MUTED if result["prob"] is None or result.get("partial") else Theme.SUCCESS
            self._precip_labels[label].setText(text)
            self._precip_labels[label].setStyleSheet(f"color: {color}; font-size: 12px; font-weight: bold; background: transparent;")

    def _update_moon_widgets(self):
        moon = getattr(self, '_cached_moon_phase', {})
        if not moon:
            return
        self.moon_icon.setText(moon.get("icon", ""))
        self.moon_name.setText(moon.get("name", ""))
        self.moon_illum.setText(f"照明度: {moon.get('illumination', 0)}")

    def _update_astronomy(self):
        key = _weather_key()
        if self._astro_inflight and self._astro_inflight[0] == key:
            return
        request = (key, object())
        self._astro_inflight = request
        now = site_now()
        reference = _tonight_reference(now)

        from app.core.background_worker import run_in_background

        def _compute():
            sun_times = sky.get_sun_times(now)
            moon_times = sky.get_moon_times(now)
            phase = (moon_times or {}).get("moon_phase") or sky.get_moon_phase(now)
            return sun_times, moon_times, sky.get_planet_positions(reference), phase

        def _on_done(result):
            if not isValid(self) or self._astro_inflight is not request:
                return
            self._astro_inflight = None
            if _weather_key() != key:
                if self.isVisible():
                    safe_single_shot(0, self._update_astronomy)
                return
            try:
                sun_times, moon_times, planets, phase = result
                self._cached_moon_phase = phase or {}
                self._update_moon_widgets()
                if config.is_pro:
                    self._update_pro_data()
                if sun_times:
                    self.sunrise_label.setText(sun_times.get("sunrise", "--:--"))
                    self.sunset_label.setText(sun_times.get("sunset", "--:--"))
                if moon_times:
                    mr = moon_times.get("moonrise", "--:--")
                    ms = moon_times.get("moonset", "--:--")
                    mrd = moon_times.get("moonrise_date", "")
                    msd = moon_times.get("moonset_date", "")
                    self.moonrise_label.setText(f"{mrd} {mr}".strip() if mr != "--:--" else mr)
                    self.moonset_label.setText(f"{msd} {ms}".strip() if ms != "--:--" else ms)
                while self.planet_list_layout.count():
                    w = self.planet_list_layout.takeAt(0).widget()
                    if w:
                        w.deleteLater()
                # 只展示地平线以上的行星；-3° 的目标不属于当前可观测列表。
                visible_planets = [p for p in (planets or [])
                                   if p.get("altitude", -90) > 0
                                   and not p.get("synthetic")]
                if visible_planets:
                    for p in visible_planets:
                        p_label = QLabel(
                            f"● {p['name']}  "
                            f"{reference:%H:%M} 高度: {p['altitude']:.0f}°  "
                            f"星等约: {p.get('magnitude', 0):.1f}"
                        )
                        p_label.setFont(Theme.body())
                        p_label.setStyleSheet(f"color: {p.get('color', Theme.TEXT_SECONDARY)}; background: transparent;")
                        self.planet_list_layout.addWidget(p_label)
                else:
                    no_p = QLabel(f"{reference:%H:%M} 暂无地平线以上的行星")
                    no_p.setFont(Theme.body())
                    no_p.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
                    self.planet_list_layout.addWidget(no_p)
            except Exception:
                traceback.print_exc()

        def _on_error(_err):
            if self._astro_inflight is request:
                self._astro_inflight = None

        run_in_background(_compute, on_finished=_on_done, on_error=_on_error)

    def _update_pro_data(self):
        if not isValid(self):
            return
        key = (_weather_key(), self._last_refresh)
        if self._window_key == key:
            self._show_pro_window(self._window)
            return
        if self._pro_request == key:
            return
        self._pro_request = key
        from app.core.background_worker import run_in_background

        def done(window):
            if not isValid(self) or self._pro_request != key:
                return
            self._pro_request = None
            if (_weather_key(), self._last_refresh) != key:
                if self.isVisible():
                    safe_single_shot(0, self._update_pro_data)
                return
            self._window_key, self._window = key, window
            self._show_pro_window(window)

        def failed(_err):
            if isValid(self) and self._pro_request == key:
                self._pro_request = None
                self._show_pro_window(None)

        run_in_background(sky.get_best_window, on_finished=done, on_error=failed)

    def _show_pro_window(self, window):
        key = _weather_key()
        data = [f"观测坐标: {abs(config.latitude):.4f}°{'N' if config.latitude >= 0 else 'S'}, "
                f"{abs(config.longitude):.4f}°{'E' if config.longitude >= 0 else 'W'}"]
        data.append(f"城市: {config.city_name}")
        data.append(f"预报自动刷新间隔 {5 if config.pro_settings.get('auto_refresh') else 10} 分钟")

        moon = getattr(self, '_cached_moon_phase', None)
        if moon:
            data.append(f"月相参数: {moon['phase']:.3f} (0=新月, 0.5=满月)")

        jd = sky.get_jd()
        mjd = sky.get_mjd()
        data.append(f"JD: {jd}  |  MJD: {mjd}")

        if window:
            spans = "；".join(f"{a:%m-%d %H:%M} 至 {b:%m-%d %H:%M}"
                             for a, b in window.get("intervals", []))
            data.append(f"天文黑夜：{spans or window['quality']}")
            if spans:
                data.append(f"合计 {window['duration_hours']} 小时 · {window['quality']}")
        if self._weather_cache_key == key and self._weather_cache:
            data.append(f"气压: {self.condition_labels['气压'].text()}")
        else:
            data.append("天气数据: 不可用")
        self.pro_info.setText("\n".join(data))
