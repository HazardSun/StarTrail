"""应用内天体详情面板（原生 Qt，不依赖浏览器引擎）。

双击星图中的天体时由星图控件创建并显示本面板。面板本身立即出现（含加载态），
真正的维基资料通过后台线程获取，主线程只负责渲染，避免阻塞 UI。

设计要点：
- 完全替代旧的 ``webbrowser.open`` 跳转，体验统一、离线也有本地观测数据兜底；
- 背景与子控件均显式声明，避免继承异常底色造成的「黑框」；
- 图片单独下载字节，主线程转 QPixmap，失败不影响文字展示。
"""

from __future__ import annotations

import html
import os
import re
import webbrowser
from typing import Dict, Optional
from urllib.parse import quote

from PySide6.QtCore import Qt, QByteArray, QTimer
from PySide6.QtGui import QPixmap, QFont, QCursor
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QDialog,
    QWidget,
    QLabel,
    QPushButton,
    QFrame,
    QScrollArea,
    QVBoxLayout,
    QHBoxLayout,
    QSizePolicy,
)

from app.theme import Theme
from app.core.background_worker import run_in_background
from app.api.flight_links import fr24_link
from app.widgets.aircraft_identity import aircraft_model_text, request_aircraft_identity

_TYPE_CN = {
    "sun": "太阳",
    "moon": "月球",
    "planet": "行星",
    "star": "恒星",
    "dso": "深空天体",
    "satellite": "人造卫星",
    "aircraft": "航空器",
    "asteroid": "小行星",
    "comet": "彗星",
    "minor": "小天体",
}


def _clean(name: str) -> str:
    emoji = re.compile(
        "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u2B00-\u2BFF\u2190-\u21FF\u2300-\u23FF]",
        flags=re.UNICODE,
    )
    return emoji.sub("", name or "").strip()


def _display_name(body: dict) -> str:
    t = (body.get("type") or "").lower()
    raw = (body.get("name") or "").strip()
    if t == "sun":
        return "太阳"
    if t == "moon":
        return "月球"
    if t == "dso":
        oid = raw.split("(")[0].strip()
        common = ""
        m = re.search(r"[（(]([^（）()]+)[)）]", raw)
        if m:
            common = m.group(1).strip()
        return f"{oid} · {common}" if common else oid
    return _clean(raw) or _TYPE_CN.get(t, "天体")


_COMPASS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")


def _compass(deg) -> str:
    """把航向角转成八方位中文（用于「航向 275°（西）」这类可读展示）。"""
    try:
        d = float(deg) % 360
    except (TypeError, ValueError):
        return ""
    return _COMPASS[int((d + 22.5) // 45) % 8]


def _num(value):
    """尽力转 float；失败返回 None（ADS-B 字段偶有 None/空串）。"""
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def aircraft_detail_rows(body: dict) -> list:
    """从航空器 hit 字典提取「字段名, 值」明细行（GUI-free，便于单测）。

    航空器没有维基词条（呼号不是百科条目），面板的主要内容就来自这里的
    实时 ADS-B 数据；只要有任何一个字段可用，面板就不会是空的。
    """
    rows = []
    b = body or {}

    def put(label, value):
        if value not in (None, "", "----", "未知"):
            rows.append((label, str(value)))

    code = b.get("aircraft_type")
    model = aircraft_model_text(b)
    put("机型", "暂无机型名称" if code and model.upper() == code.upper() else model)
    put("机型代码", code)
    put("登记来源", b.get("identity_source"))
    put("注册号", b.get("registration"))
    put("呼号 / 航班", (b.get("callsign") or "").strip())
    put("航空公司", b.get("operator") or b.get("registered_owner") or b.get("airline"))
    icao = str(b.get("icao") or "").strip()
    put("ICAO24 地址", icao.upper() if icao else "")
    put("出厂年份", b.get("year"))
    put("注册国", b.get("country"))

    ft = _num(b.get("altitude_ft"))
    mt = _num(b.get("altitude_m"))
    if ft is not None and mt is not None:
        put("飞行高度", f"{ft:,.0f} ft（{mt:,.0f} m）")
    elif ft is not None:
        put("飞行高度", f"{ft:,.0f} ft")
    elif mt is not None:
        put("飞行高度", f"{mt:,.0f} m")

    spd = _num(b.get("velocity_kmh"))
    if spd:
        put("地速", f"{spd:,.0f} km/h")

    hdg = _num(b.get("heading"))
    if hdg is not None:
        c = _compass(hdg)
        put("航向", f"{hdg:.0f}°（{c}）" if c else f"{hdg:.0f}°")

    vr = _num(b.get("vert_rate_fpm"))
    if vr is not None:
        if vr > 100:
            put("升降率", f"↑ {vr:,.0f} ft/min（爬升）")
        elif vr < -100:
            put("升降率", f"↓ {abs(vr):,.0f} ft/min（下降）")
        else:
            put("升降率", "平飞")

    lat, lon = _num(b.get("lat")), _num(b.get("lon"))
    if lat is not None and lon is not None:
        put("当前位置", f"{lat:.3f}°, {lon:.3f}°")

    return rows


def body_stat_items(body: dict) -> list:
    """把天体 hit 字典转成统计卡 ``[(标签, 值), ...]``（GUI-free，便于单测）。

    覆盖高度/方位/赤经赤纬/星等/NORAD/距离；恒星与 DSO 的 ra 单位是度，
    其余天体（行星/日月/卫星/小天体）是小时，需按类型换算。
    """
    items = []
    b = body or {}
    t = (b.get("type") or "").lower()
    if t == "moon":
        phase = b.get("name") or ""
        m = re.search(r"[（(]([^（）()]+)[)）]", phase)
        if m:
            items.append(("月相", m.group(1)))
    if b.get("altitude") is not None:
        try:
            items.append(("高度", f"{float(b['altitude']):.1f}°"))
        except (TypeError, ValueError):
            pass
    if b.get("azimuth") is not None:
        try:
            items.append(("方位", f"{float(b['azimuth']):.1f}°"))
        except (TypeError, ValueError):
            pass
    # 赤经/赤纬：恒星与 DSO 的 ra 是度，其余天体是小时。
    ra, dec = b.get("ra"), b.get("dec")
    try:
        if ra is not None and dec is not None:
            ra_h = float(ra) / 15.0 if t in ("star", "dso") else float(ra)
            items.append(("赤经/赤纬", f"{ra_h:.2f}h / {float(dec):+.1f}°"))
    except (TypeError, ValueError):
        pass
    # 星等：2D 星图行星用 magnitude、GL/恒星用 mag，两者都兼容
    mag = b.get("mag")
    if mag is None:
        mag = b.get("magnitude")
    if mag is not None:
        try:
            items.append(("星等", "未知" if b.get("type") == "dso" and float(mag) >= 99
                          else f"{float(mag):.1f}"))
        except (TypeError, ValueError):
            pass
    if b.get("norad"):
        items.append(("NORAD", str(b["norad"])))
    # 距离：卫星用 distance_km、行星/小行星用 distance_au，恒星/DSO 用 dist_ly
    dist_au = b.get("distance_au")
    dist_km = b.get("distance_km")
    if dist_au is not None:
        try:
            items.append(("距离", f"{float(dist_au):.2f} AU"))
        except (TypeError, ValueError):
            pass
    elif dist_km is not None:
        try:
            km = float(dist_km)
            items.append(("距离", f"{km:,.0f} km"))
        except (TypeError, ValueError):
            pass
    else:
        dist_ly = b.get("dist_ly")
        try:
            ly = float(dist_ly) if dist_ly is not None else 0.0
        except (TypeError, ValueError):
            ly = 0.0
        if ly > 0:
            items.append(("距离", f"{ly / 1000:.1f} kly" if ly >= 10000 else f"{ly:.1f} ly"))
    return items


class BodyDetailPanel(QDialog):
    def __init__(self, body: dict, parent=None):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint
                         | Qt.WindowType.WindowSystemMenuHint | Qt.WindowType.WindowCloseButtonHint)
        self._body = dict(body or {})
        icao = str(self._body.get("icao") or "").strip()
        needs_identity = (self._is_aircraft() and re.fullmatch(r"[0-9a-fA-F]{6}", icao)
                          and not (self._body.get("aircraft_model") and self._body.get("aircraft_type")))
        if needs_identity:
            self._body["identity_status"] = "loading"
        self._wiki_key = None
        self._page_url: str = ""
        self.setWindowTitle(_display_name(self._body))
        self.setMinimumWidth(380)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setStyleSheet(self._dialog_style())
        self._build_ui()
        self.show()
        # 超时兜底保险：无论后台回调因何种原因（冻结环境线程信号丢失、
        # 网络永久挂起等）未触发，最多 9s 后一定渲染出本地数据 + 提示，
        # 绝不让面板永远停在「正在获取资料…」空白态。
        self._failsafe = QTimer(self)
        self._failsafe.setSingleShot(True)
        self._failsafe.timeout.connect(self._on_timeout_fallback)
        self._refresh_wiki()
        if needs_identity:
            request_aircraft_identity(icao, self._on_aircraft_identity)
        self._diag("INIT type=%s name=%s" % (self._body.get("type"), self._body.get("name")))

    # ------------------------------------------------------------------ #
    # 诊断（仅 STARTRAIL_DIAG=1 时写文件，便于排查冻结环境回调问题）
    # ------------------------------------------------------------------ #
    def _diag(self, msg: str) -> None:
        if not os.environ.get("STARTRAIL_DIAG"):
            return
        try:
            d = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            p = os.path.join(d, "StarTrail", "panel_diag.log")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # 样式
    # ------------------------------------------------------------------ #
    def _dialog_style(self) -> str:
        return f"""
        BodyDetailPanel {{
            background: {Theme.BG_GRADIENT};
            border: 1px solid {Theme.GLASS_BORDER};
            border-radius: 16px;
        }}
        QLabel {{ background: transparent; }}
        """

    # ------------------------------------------------------------------ #
    # UI
    # ------------------------------------------------------------------ #
    def _build_ui(self):
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(18, 16, 18, 16)
        self._root.setSpacing(12)

        # 标题栏
        header = QHBoxLayout()
        self._title = QLabel(_display_name(self._body))
        self._title.setFont(QFont("Microsoft YaHei", 16, QFont.Weight.Bold))
        self._title.setStyleSheet(f"color: {Theme.TEXT_HEADING};")
        self._title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        t = (self._body.get("type") or "").lower()
        pill = QLabel(_TYPE_CN.get(t, "天体"))
        pill.setFont(QFont("Microsoft YaHei", 11))
        pill.setStyleSheet(
            f"color: {Theme.ACCENT}; background: {Theme.ACCENT_DIM};"
            f"border: 1px solid {Theme.ACCENT_DIM}; border-radius: 8px;"
            f"padding: 2px 8px;"
        )
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)

        header.addWidget(self._title)
        header.addSpacing(8)
        header.addWidget(pill)
        self._root.addLayout(header)

        # 本地观测数据
        stats = self._build_stats()
        if stats:
            self._root.addWidget(stats)
            self._root.addWidget(self._divider())

        # 滚动内容（图片 + 解说）
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            f"QScrollArea {{ background: transparent; border: none; }}"
            f"QScrollBar {{ background: transparent; width: 8px; }}"
        )
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(12)

        # 航空器：维基只能给出「机型」资料，真正独有的实时信息在 ADS-B 数据里，
        # 放在最前面，确保即便无网络/无机型词条，面板也始终有实质内容。
        self._ac_block = self._build_aircraft_block()
        if self._ac_block is not None:
            cv.addWidget(self._ac_block)

        # 小行星 / 彗星：维基只能给科普词条，真正有用的轨道根数与当前位置在本地数据里，
        # 放在最前面，确保即便无网络/无维基词条，面板也始终有实质内容。
        self._minor_block = self._build_minor_block()
        if self._minor_block is not None:
            cv.addWidget(self._minor_block)

        self._image = QLabel("🖼  正在加载图片…")
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image.setStyleSheet(
            f"color: {Theme.TEXT_MUTED}; background: {Theme.BG_SECONDARY};"
            f"border-radius: 12px; padding: 24px;"
        )
        self._image.setMinimumHeight(140)
        cv.addWidget(self._image)

        self._extract = QLabel("正在获取资料…")
        self._extract.setWordWrap(True)
        self._extract.setFont(QFont("Microsoft YaHei", 13))
        self._extract.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; line-height: 1.6;")
        self._extract.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        cv.addWidget(self._extract)

        cv.addStretch(1)
        scroll.setWidget(content)
        self._root.addWidget(scroll, 1)

        # 底部：外部链接。航空器额外提供 Flightradar24 实时追踪（主按钮），
        # 维基机型词条降为次按钮——对飞机来说「这架飞机现在飞哪」比机型百科更有用。
        self._open_btn = QPushButton("在浏览器打开完整词条  ›")
        self._open_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._open_btn.setMinimumHeight(38)
        self._open_btn.clicked.connect(self._open_page)
        self._open_btn.setEnabled(False)

        self._fr24 = None
        if self._is_aircraft():
            self._fr24_btn = QPushButton()
            self._fr24_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            self._fr24_btn.setMinimumHeight(38)
            self._fr24_btn.setStyleSheet(self._btn_style(primary=True))
            self._fr24_btn.clicked.connect(self._open_fr24)
            self._root.addWidget(self._fr24_btn)
            self._update_flight_link()
            self._open_btn.setText("查看机型百科  ›")
        else:
            self._open_btn.setStyleSheet(self._btn_style(primary=True))
        self._root.addWidget(self._open_btn)

        # 初始高度随屏幕调整（无头/无屏环境下 primaryScreen 可能为 None，需兜底）
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.primaryScreen()
        sh = screen.availableGeometry().height() if screen else 900
        self.resize(440, min(660, int(sh * 0.8)))

    def _is_aircraft(self) -> bool:
        return (self._body.get("type") or "").lower() == "aircraft"

    def _update_flight_link(self):
        self._fr24 = fr24_link(self._body)
        self._fr24_btn.setVisible(bool(self._fr24))
        if self._fr24:
            self._fr24_btn.setText(self._fr24[0])
        self._open_btn.setStyleSheet(self._btn_style(primary=not self._fr24))

    def _on_aircraft_identity(self, result):
        if not isValid(self) or not self.isVisible():
            return
        self._body.update({k: v for k, v in result.items() if v})
        old = self._ac_block
        self._ac_block = self._build_aircraft_block()
        layout = old.parentWidget().layout()
        layout.replaceWidget(old, self._ac_block)
        old.hide()
        old.deleteLater()
        self._ac_block.show()
        self._update_flight_link()
        self._refresh_wiki()

    def _refresh_wiki(self):
        if self._is_aircraft():
            from app.api.wiki_api import get_body_wiki_query
            term = self._search_term()
            for widget in (self._open_btn, self._image, self._extract):
                widget.setVisible(bool(term))
            if not term:
                return
            # 登记补全前后，指向同一机型系列的百科请求只需发送一次。
            key = tuple(get_body_wiki_query(self._body)) or (term,)
        else:
            key = (self.windowTitle(),)
        if key == self._wiki_key:
            return
        self._wiki_key = key
        self._page_url = ""
        self._open_btn.setEnabled(False)
        self._image.setText("正在加载图片…")
        self._extract.setText("正在获取资料…")
        self._failsafe.start(9000)
        body = self._body.copy()

        def finished(result):
            if self._wiki_key == key:
                self._on_loaded(result)

        run_in_background(lambda: self._load(body), on_finished=finished, on_error=finished)

    def _btn_style(self, primary: bool) -> str:
        if primary:
            return (
                f"QPushButton {{ color: {Theme.TEXT_ON_ACCENT}; background: {Theme.ACCENT};"
                f"border: none; border-radius: 10px; font-size: 13px; font-weight: 600; }}"
                f"QPushButton:hover {{ background: {Theme.ACCENT_DEEP}; }}"
                f"QPushButton:disabled {{ background: {Theme.BG_SECONDARY};"
                f"color: {Theme.TEXT_MUTED}; }}"
            )
        return (
            f"QPushButton {{ color: {Theme.TEXT_SECONDARY}; background: transparent;"
            f"border: 1px solid {Theme.DIVIDER}; border-radius: 10px;"
            f"font-size: 13px; font-weight: 500; }}"
            f"QPushButton:hover {{ color: {Theme.TEXT_PRIMARY};"
            f"border-color: {Theme.ACCENT}; }}"
            f"QPushButton:disabled {{ color: {Theme.TEXT_MUTED};"
            f"border-color: {Theme.DIVIDER}; }}"
        )

    def _open_fr24(self):
        if self._fr24:
            webbrowser.open(self._fr24[1])

    def _divider(self) -> QFrame:
        f = QFrame()
        f.setFrameShape(QFrame.Shape.HLine)
        f.setStyleSheet(f"color: {Theme.DIVIDER}; background: {Theme.DIVIDER}; max-height: 1px;")
        return f

    def _build_aircraft_block(self) -> Optional[QWidget]:
        """航空器实时飞行数据卡片；非航空器或无可用字段时返回 None。"""
        if not self._is_aircraft():
            return None
        rows = aircraft_detail_rows(self._body)
        if not rows:
            return None

        card = QWidget()
        card.setStyleSheet(
            f"background: {Theme.BG_SECONDARY}; border-radius: 12px;"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        cap = QLabel("✈  实时飞行数据")
        cap.setFont(QFont("Microsoft YaHei", 11, QFont.Weight.DemiBold))
        cap.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        lay.addWidget(cap)

        for label, value in rows:
            row = QHBoxLayout()
            row.setSpacing(10)
            lab = QLabel(label)
            lab.setFont(QFont("Microsoft YaHei", 11))
            lab.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
            lab.setMinimumWidth(84)
            val = QLabel(value)
            val.setTextFormat(Qt.TextFormat.PlainText)
            val.setFont(QFont("Microsoft YaHei", 12))
            val.setWordWrap(True)
            val.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
            val.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            val.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            row.addWidget(lab)
            row.addWidget(val, 1)
            lay.addLayout(row)
        return card

    def _build_minor_block(self) -> Optional[QWidget]:
        """小行星 / 彗星 本地轨道数据卡片；非小天体或无可用字段时返回 None。

        即使维基无词条/无网络，也始终展示轨道根数与当前位置，避免面板只剩
        「暂无在线资料」而显得空白（与航空器实时数据块同理）。
        """
        t = (self._body.get("type") or "").lower()
        if t not in ("asteroid", "comet", "minor"):
            return None

        def fnum(key, default=None):
            v = self._body.get(key)
            if v is None:
                return default
            try:
                return float(v)
            except (TypeError, ValueError):
                return default

        rows = []
        rows.append(("类型", "彗星" if t == "comet" else "小行星"))

        a = fnum("a")
        e = fnum("e")
        if a is not None and e is not None:
            q = a * (1 - e)          # 近日点距离 (AU)
            Q = a * (1 + e)          # 远日点距离 (AU)
            if q < 1.3:
                rows.append(("分类", "近地小行星 (NEA)" if t != "comet" else "近地彗星"))
            elif e >= 0.9:
                rows.append(("分类", "高偏心率轨道"))
            elif t == "comet":
                rows.append(("分类", "外太阳系彗星"))
            else:
                rows.append(("分类", "主小行星带"))
            rows.append(("半长轴 a", f"{a:.2f} AU"))
            rows.append(("偏心率 e", f"{e:.3f}"))
            if a > 0:
                period = a ** 1.5    # 开普勒第三定律：轨道周期 (年)
                rows.append(("轨道周期", f"{period:.2f} 年"))
            rows.append(("近日点 q", f"{q:.2f} AU"))
            rows.append(("远日点 Q", f"{Q:.2f} AU"))

        inc = fnum("i")
        if inc is not None:
            rows.append(("轨道倾角", f"{inc:.1f}°"))

        ra = fnum("ra")
        if ra is not None:
            rows.append(("赤经 RA", f"{ra:.2f} h"))
        dec = fnum("dec")
        if dec is not None:
            rows.append(("赤纬 Dec", f"{dec:+.1f}°"))

        if not rows:
            return None

        card = QWidget()
        card.setStyleSheet(
            f"background: {Theme.BG_SECONDARY}; border-radius: 12px;"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        cap = QLabel("🪨  轨道与观测数据")
        cap.setFont(QFont("Microsoft YaHei", 11, QFont.Weight.DemiBold))
        cap.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        lay.addWidget(cap)

        for label, value in rows:
            row = QHBoxLayout()
            row.setSpacing(10)
            lab = QLabel(label)
            lab.setFont(QFont("Microsoft YaHei", 11))
            lab.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
            lab.setMinimumWidth(84)
            val = QLabel(value)
            val.setFont(QFont("Microsoft YaHei", 12))
            val.setWordWrap(True)
            val.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
            val.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            val.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            row.addWidget(lab)
            row.addWidget(val, 1)
            lay.addLayout(row)
        return card

    def _build_stats(self) -> Optional[QWidget]:
        items = body_stat_items(self._body)
        if not items:
            return None
        row = QHBoxLayout()
        row.setSpacing(8)
        # 4 个统计卡片横向等分：8 位 NORAD/“1,234 km” 等长值再也不会溢出盖到右邻卡片。
        n = len(items)
        for i, (label, value) in enumerate(items):
            cell = QVBoxLayout()
            cell.setSpacing(2)
            lab = QLabel(label)
            lab.setFont(QFont("Microsoft YaHei", 10))
            lab.setStyleSheet(
                f"color: {Theme.TEXT_MUTED}; background: transparent;"
            )
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            val = QLabel(value)
            # 数值字号 13 → 12：长编号/带单位距离不再顶到卡片边缘。
            val.setFont(QFont("Microsoft YaHei", 12, QFont.Weight.DemiBold))
            val.setStyleSheet(
                f"color: {Theme.TEXT_PRIMARY}; background: transparent;"
            )
            val.setAlignment(Qt.AlignmentFlag.AlignCenter)
            val.setWordWrap(False)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
            val.setToolTip(value)  # 鼠标悬停可看被省略的完整值
            cell.addWidget(lab)
            cell.addWidget(val)
            box = QWidget()
            box.setLayout(cell)
            box.setStyleSheet(
                f"background: {Theme.BG_SECONDARY}; border-radius: 10px; padding: 6px 8px;"
            )
            # 关键：所有卡片设等分 stretch + Expanding 策略，才能等宽、不会因内容溢出
            box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row.addWidget(box, stretch=1)
        row.addStretch(0)
        wrap = QWidget()
        wrap.setLayout(row)
        wrap.setStyleSheet("background: transparent;")
        return wrap

    # ------------------------------------------------------------------ #
    # 数据获取（子线程）
    # ------------------------------------------------------------------ #
    def _load(self, body: dict) -> Dict:
        try:
            from app.api import wiki_api
        except Exception as e:
            self._diag("LOAD_IMPORT_EXC %r" % (e,))
            return {"ok": False, "reason": "error", "detail": str(e)}
        try:
            res = wiki_api.fetch_wiki_summary(body)
        except Exception as e:  # 极端情况下（如冻结环境缺模块）兜底，避免回调静默丢弃
            self._diag("LOAD_EXC %r" % (e,))
            return {"ok": False, "reason": "error", "detail": str(e)}
        if res.get("ok") and res.get("image_url"):
            try:
                res["image_bytes"] = wiki_api.fetch_image_bytes(res["image_url"])
            except Exception:
                res.pop("image_bytes", None)
        return res

    # ------------------------------------------------------------------ #
    # 渲染（主线程）
    # ------------------------------------------------------------------ #
    def _on_loaded(self, res: Dict):
        # The background lookup can finish after the dialog or its parent is closed.
        if not isValid(self):
            return
        self._failsafe.stop()
        self._diag(
            "ON_LOADED ok=%s reason=%s"
            % (
                isinstance(res, dict) and res.get("ok"),
                (res.get("reason") if isinstance(res, dict) else type(res).__name__),
            )
        )
        self._render(res)

    def _on_timeout_fallback(self):
        """后台回调在超时窗口内未触发的兜底：渲染本地数据 + 提示，避免永久空白。"""
        self._diag("TIMEOUT_FALLBACK")
        self._render({"ok": False, "reason": "timeout", "detail": "资料获取超时"})

    def _render(self, res: Dict):
        if not self.isVisible():
            return
        is_aircraft = self._is_aircraft()
        if not isinstance(res, dict) or not res.get("ok"):
            reason = res.get("reason") if isinstance(res, dict) else "error"
            if is_aircraft and getattr(self, "_ac_block", None) is not None:
                # 航空器主内容是上方的实时飞行数据，维基只是「机型」补充资料，
                # 拿不到时不应显示成「没有内容」。
                if reason == "unsupported":
                    tail = "暂无该机型的百科简介。"
                elif reason in ("network", "timeout"):
                    tail = "机型百科资料获取超时或网络不可达。"
                else:
                    tail = "维基百科暂无该机型的对应词条。"
                msg = "上方为该航班的实时 ADS-B 飞行数据。\n\n" + tail
                if self._fr24:
                    msg += "\n\n点击下方按钮可在 Flightradar24 查看该机的实时航迹、起降机场与历史航班。"
                self._extract.setTextFormat(Qt.TextFormat.PlainText)
                self._extract.setText(msg)
                self._extract.setStyleSheet(
                    f"color: {Theme.TEXT_SECONDARY}; line-height: 1.6;"
                )
                self._image.setText("（暂无机型图片）")
                self._page_url = ""
                self._open_btn.setText("在维基百科搜索机型  ›")
                self._open_btn.setEnabled(True)
                return
            if reason == "unsupported":
                msg = "该类型暂无在线资料，以下为本地观测数据。"
            elif reason in ("network", "timeout"):
                msg = (
                    "未能获取在线资料：网络超时或无法连接维基百科。\n\n"
                    "可能是网络受限、未开启代理，或资料服务响应过慢。"
                    "下方已保留本地观测数据，你也可以在浏览器中搜索更多内容。"
                )
            else:
                msg = (
                    "未能获取该天体的在线资料。\n\n"
                    "可能是网络不通，或维基百科暂无对应词条。下方仍保留本地观测数据，"
                    "你也可以在浏览器中搜索更多内容。"
                )
            self._extract.setText(msg)
            self._extract.setStyleSheet(
                f"color: {Theme.TEXT_SECONDARY}; line-height: 1.6;"
            )
            self._image.setText("（暂无图片）")
            # 即使无在线词条，也允许跳转到维基搜索
            self._page_url = ""
            self._open_btn.setText("在维基百科搜索  ›")
            self._open_btn.setEnabled(True)
            return

        # 成功
        extract = res.get("extract", "") or ""
        desc = res.get("description")
        if desc:
            # 一旦混入 <b> 标签，QLabel 会按富文本渲染，此时 "\n" 不再换行，
            # 必须把正文转义后用 <br> 拼接，否则整段挤成一行。
            body_html = html.escape(extract).replace("\n", "<br>")
            self._extract.setTextFormat(Qt.TextFormat.RichText)
            self._extract.setText(f"<b>{html.escape(str(desc))}</b><br><br>{body_html}")
        else:
            self._extract.setTextFormat(Qt.TextFormat.PlainText)
            self._extract.setText(extract)
        self._page_url = res.get("page_url", "")

        img_bytes = res.get("image_bytes")
        if img_bytes:
            pix = QPixmap()
            if pix.loadFromData(QByteArray(img_bytes)):
                # 只按宽度缩放时，竖构图（如彗星长曝光）会拉出上千像素高度把面板撑爆，
                # 这里再按最大高度二次约束。
                scaled = pix.scaledToWidth(400, Qt.TransformationMode.SmoothTransformation)
                if scaled.height() > 320:
                    scaled = pix.scaled(
                        400,
                        320,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                self._image.setPixmap(scaled)
                self._image.setStyleSheet("background: transparent; border-radius: 12px;")
                self._image.setMinimumHeight(0)
            else:
                self._image.setText("（图片解析失败）")
        else:
            self._image.setText("（暂无图片）")

        if self._page_url:
            self._open_btn.setText("在维基百科阅读完整条目  ›")
            self._open_btn.setEnabled(True)
        else:
            self._open_btn.setText("在维基百科搜索  ›")
            self._open_btn.setEnabled(True)

    # ------------------------------------------------------------------ #
    def _search_term(self) -> str:
        """无词条时用于维基搜索的关键词。

        航空器要搜「机型」而不是呼号——CCA1234 这种呼号搜出来必然是空的。
        """
        if self._is_aircraft():
            for key in ("aircraft_model", "model", "aircraft_type"):
                v = (self._body.get(key) or "").strip()
                if v and v.upper() not in {"未知", "UNKNOWN", "N/A", "----", "ZZZZ"}:
                    return v
            return ""
        return self._title.text()

    def _open_page(self):
        url = self._page_url
        if not url:
            term = self._search_term()
            if not term:
                return
            url = (
                "https://www.wikipedia.org/w/index.php?search="
                + quote(term)
                + "&title=Special:Search"
            )
        if url:
            webbrowser.open(url)

