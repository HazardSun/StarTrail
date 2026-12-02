from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QSizePolicy, QApplication, QToolTip
from PySide6.QtCore import Qt, QTimer, QEvent
from PySide6.QtGui import QFont

from app.theme import Theme
from app.api.system_monitor import (
    get_cpu_percent, get_memory_info, get_gpu_info,
    get_fps, get_object_counts, get_network_stats, get_vulkan_info,
)
from app.api.npu_enhancer import get_stats as get_enhancement_stats
from app.core.background_worker import run_in_background

_HUD_CSS = """
    QLabel {{
        background: transparent;
        color: {color};
        font-family: "Consolas", "Courier New", monospace;
        font-size: {size}px;
        padding: 0;
        margin: 0;
    }}
"""


class HudPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(1)

        self._lines = []
        for _ in range(10):
            lbl = QLabel("--")
            lbl.setFont(self._make_font(9))
            lbl.setStyleSheet(_HUD_CSS.format(color=Theme.SUCCESS, size=9))
            layout.addWidget(lbl)
            self._lines.append(lbl)

        layout.addStretch()

        # 状态必须在定时器启动之前初始化，否则首次 _refresh 可能读到未定义属性
        # GPU 信息由后台线程异步拉取（见 _refresh 节流逻辑），避免主线程阻塞
        self._gpu_info = None
        self._vk_info = {}
        self._probe_pending = False
        self._gpu_tick = 0
        self._tooltip_installed = False

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.setInterval(1000)

    def _make_font(self, size):
        f = QFont("Consolas", size)
        f.setStyleHint(QFont.StyleHint.Monospace)
        return f

    def _refresh(self):
        cpu = get_cpu_percent()
        mem_used, mem_total, mem_pct = get_memory_info()
        gpu = self._gpu_info
        fps = get_fps()
        objs = get_object_counts()
        net = get_network_stats()

        # 节流：每 5 次刷新（约 5s）在后台线程拉取一次 GPU 信息，
        # 避免主线程同步 spawn nvidia-smi 子进程（最长阻塞 3s）冻结 UI。
        self._gpu_tick += 1
        if self._gpu_tick % 5 == 1 and not self._probe_pending:
            self._probe_pending = True
            run_in_background(lambda: (get_gpu_info(), get_vulkan_info()),
                              on_finished=self._on_hardware_info,
                              on_error=lambda _: self._on_hardware_info((None, {})))

        lines = []

        cpu_color = Theme.SUCCESS if cpu < 50 else (Theme.WARNING if cpu < 80 else Theme.DANGER)
        lines.append(("CPU".ljust(10) + f"{cpu:5.1f}%", cpu_color))

        mem_color = Theme.SUCCESS if mem_pct < 60 else (Theme.WARNING if mem_pct < 85 else Theme.DANGER)
        lines.append(("MEM".ljust(10) + f"{mem_used:.1f}/{mem_total:.0f}GB", mem_color))

        if gpu:
            gpu_color = Theme.SUCCESS if gpu["util"] < 50 else (Theme.WARNING if gpu["util"] < 80 else Theme.DANGER)
            short = str(gpu.get("name", "GPU"))
            for prefix in ("AMD Radeon ", "AMD ", "Intel(R) ", "NVIDIA "):
                if short.startswith(prefix):
                    short = short[len(prefix):]
                    break
            short = short.replace(" Graphics Controller", "").replace(" Graphics", "")
            lines.append(("GPU".ljust(10) + f"{short[:14]} {gpu['util']:3d}%", gpu_color))
        else:
            lines.append(("GPU".ljust(10) + "N/A", Theme.TEXT_MUTED))

        vk = self._vk_info
        vk_txt = f"OK {vk.get('version') or ''}".strip() if vk.get("available") else "N/A"
        lines.append(("VULKAN".ljust(10) + f"{vk_txt:>5}",
                      Theme.SUCCESS if vk.get("available") else Theme.TEXT_MUTED))

        fps_color = Theme.SUCCESS if fps >= 30 else (Theme.WARNING if fps >= 15 else Theme.DANGER)
        lines.append(("FPS".ljust(10) + (f"{fps:5.1f}" if fps else "  空闲"),
                      fps_color if fps else Theme.TEXT_MUTED))

        obj_str = f"{objs.get('stars',0)}S {objs.get('planets',0)}P {objs.get('satellites',0)}Sat {objs.get('dsos',0)}D"
        lines.append(("OBJECTS".ljust(10) + obj_str, Theme.TEXT_SECONDARY))

        # avg_latency 为 -1 表示样本全部失败（没有任何成功调用），
        # 此时不能按数值着色，否则会显示成绿色的 "-1ms"。
        lat = net.get("avg_latency", -1) if net else -1
        if net and lat >= 0:
            lat_color = Theme.SUCCESS if lat < 200 else (Theme.WARNING if lat < 500 else Theme.DANGER)
            lines.append(("LATENCY".ljust(10) + f"{lat:5.0f}ms", lat_color))
        elif net:
            lines.append(("LATENCY".ljust(10) + "  timeout", Theme.DANGER))
        else:
            lines.append(("LATENCY".ljust(10) + "---", Theme.TEXT_MUTED))

        net_status = "OK" if (net and net["failed"] == 0) else ("FAIL" if net and net["failed"] > 0 else "---")
        net_color = Theme.SUCCESS if net_status == "OK" else (Theme.DANGER if net_status == "FAIL" else Theme.TEXT_MUTED)
        lines.append(("NET".ljust(10) + f"{net_status:>5}", net_color))

        stats = get_enhancement_stats()
        last_frame = f"{stats.device.value} {stats.latency_ms:.0f}ms" if stats.frames_processed else "未使用"
        lines.append(("DENOISE".ljust(10) + last_frame, Theme.TEXT_SECONDARY))

        # Last line — timestamp
        from app.core.time_utils import site_now
        ts = site_now().strftime("%H:%M:%S")
        lines.append(("TIME".ljust(10) + ts, Theme.TEXT_MUTED))

        for i, (text, color) in enumerate(lines):
            if i < len(self._lines):
                hex_color = color if isinstance(color, str) else "#E8EAF0"
                label = self._lines[i]
                caption = f"$ {text}"
                css = _HUD_CSS.format(color=hex_color, size=9)
                if label.text() != caption:
                    label.setText(caption)
                if label.styleSheet() != css:
                    label.setStyleSheet(css)
        if gpu:
            detail = f"{gpu['name']} · {gpu.get('source', '')}"
            if gpu.get("source") == "Windows GPU Engine":
                detail += " · 系统最忙的 GPU 引擎"
            if gpu.get("mem_total") is not None and gpu.get("mem_used") is not None:
                detail += f" · 显存 {gpu['mem_used']}/{gpu['mem_total']} MB"
            self._lines[2].setToolTip(detail)
        else:
            self._lines[2].setToolTip("当前无法读取 GPU 利用率")
        self._lines[3].setToolTip(
            "Vulkan 运行时检测；当前星图渲染仍使用 OpenGL（AMD/Intel 同样走驱动加速）")

    def _on_hardware_info(self, info):
        self._probe_pending = False
        self._gpu_info, self._vk_info = info

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.ToolTip and self.isVisible():
            global_pos = event.globalPos()
            local_pos = self.mapFromGlobal(global_pos)
            if self.rect().contains(local_pos):
                child = self.childAt(local_pos)
                tip = child.toolTip() if child is not None else self.toolTip()
                if tip:
                    QToolTip.showText(global_pos, tip, self)
                    return True
        return super().eventFilter(obj, event)

    def _uninstall_tooltip_filter(self):
        if self._tooltip_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._tooltip_installed = False

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()
        app = QApplication.instance()
        if app is not None and not self._tooltip_installed:
            app.installEventFilter(self)
            self._tooltip_installed = True

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()
        self._uninstall_tooltip_filter()

    def closeEvent(self, event):
        self._timer.stop()
        self._uninstall_tooltip_filter()
        super().closeEvent(event)
