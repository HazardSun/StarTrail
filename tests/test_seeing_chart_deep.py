import pytest
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication

from app.widgets import seeing_chart


@pytest.fixture
def render(monkeypatch):
    app = QApplication.instance() or QApplication([])
    texts, lines, dots = [], [], []

    class Recorder(QPainter):
        def drawText(self, rect, flags, text):
            texts.append((text, rect))
            return super().drawText(rect, flags, text)

        def drawLine(self, start, end):
            if self.pen().color() == QColor(seeing_chart.Theme.ACCENT):
                lines.append((start, end))
            return super().drawLine(start, end)

        def drawEllipse(self, point, rx, ry):
            dots.append((point, self.brush().color()))
            return super().drawEllipse(point, rx, ry)

    monkeypatch.setattr(seeing_chart, "QPainter", Recorder)

    def paint(values, width=340):
        texts.clear()
        lines.clear()
        dots.clear()
        chart = seeing_chart.SeeingChart()
        chart.resize(width, 112)
        rows = [{"hour": f"{(22+i)%24:02}:00", "seeing": value,
                 "color": "success" if i == 0 else "warning"} for i, value in enumerate(values)]
        chart.set_data(rows)
        canvas = chart.grab().toImage()
        assert app is not None and not canvas.isNull()
        return chart, canvas, texts, lines, dots

    return paint


def test_arcsecond_axis_and_gap_at_midnight(render):
    chart, image, texts, lines, dots = render([0.7, 1.0, None, 1.6])
    assert "00:00 缺测" in chart.toolTip()
    assert "角秒（越小越好）" in [label for label, _ in texts]
    assert [label for label, _ in texts if ":" in label] == ["22:00", "23:00", "00:00", "01:00"]
    axes = {label: rect.center().y() for label, rect in texts if label in ("0", "1", "2")}
    assert axes["0"] < axes["1"] < axes["2"]
    p0, p1, p3 = (point for point, _ in dots)
    assert p0.y() < p1.y() < p3.y()
    assert lines == [(p0, p1)]
    for point, color in dots:
        sample = (point * image.devicePixelRatio()).toPoint()
        assert image.pixelColor(sample) == color


def test_narrow_chart_keeps_only_nonoverlapping_complete_time_labels(render):
    chart, _, texts, lines, dots = render([1.0] * 12, width=120)
    labels = [(text, rect) for text, rect in texts if ":" in text]
    assert 1 < len(labels) < len(dots) == 12
    assert labels[0][0] == "22:00" and labels[-1][0] == "09:00"
    assert labels[0][1].left() >= 0 and labels[-1][1].right() <= chart.width()
    assert all(a.right() < b.left() for (_, a), (_, b) in zip(labels, labels[1:]))
    assert len(lines) == 11


@pytest.mark.parametrize("values,hour", [([None, 1.25, None], "23:00"), ([1.25], "22:00")])
def test_one_valid_sample_keeps_its_own_time_and_value(render, values, hour):
    chart, _, texts, lines, dots = render(values, width=84)
    assert len(dots) == 1 and not lines
    assert [label for label, _ in texts if ":" in label] == [hour]
    assert f"{hour} 1.25 角秒" in chart.accessibleDescription()


def test_all_missing_or_invalid_samples_show_empty_state(render):
    _, _, texts, lines, dots = render([None, float("nan"), float("inf"), -1, True])
    assert [label for label, _ in texts] == ["暂无视宁度数据"]
    assert not dots and not lines
