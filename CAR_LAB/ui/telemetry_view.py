"""Read-only telemetry drawings used by the vehicle overview."""
from __future__ import annotations

from math import ceil, cos, floor, log10, radians, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from ui import theme


def _font(size, bold=False):
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(size)
    font.setBold(bold)
    return font


def _tint(color, alpha):
    c = QColor(color)
    c.setAlpha(alpha)
    return c


def _line(painter, points, color, bottom, dashed=False):
    if not points:
        return
    path = QPainterPath(points[0])
    for point in points[1:]:
        path.lineTo(point)
    if not dashed:
        area = QPainterPath(path)
        area.lineTo(points[-1].x(), bottom)
        area.lineTo(points[0].x(), bottom)
        gradient = QLinearGradient(0, min(p.y() for p in points), 0, bottom + 1)
        gradient.setColorAt(0, _tint(color, 54))
        gradient.setColorAt(1, _tint(color, 3))
        painter.fillPath(area, gradient)
    pen = QPen(QColor(color), 2.0)
    if dashed:
        pen.setStyle(Qt.PenStyle.DashLine)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(points[-1], 3, 3)


class Sparkline(QWidget):
    def __init__(self, index):
        super().__init__()
        self.index = index
        self.values = []
        self.setMinimumWidth(32)
        self.setMaximumWidth(112)
        self.setFixedHeight(42)
        self.setAccessibleName("最近 5 秒趋势")

    def paintEvent(self, event):
        color = theme.plot_color(self.index)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.values:
                p.setPen(QPen(QColor(theme.tokens(theme.current_theme)["border_strong"]), 1, Qt.PenStyle.DashLine))
                p.drawLine(2, 23, self.width() - 4, 23)
                return
            low = min(y for _, y in self.values)
            high = max(y for _, y in self.values)
            mid = (low + high) / 2
            span = max(high - low, 0.05)
            points = [QPointF(2 + x * (self.width() - 7), 21 - (y - mid) / span * 30)
                      for x, y in self.values]
            _line(p, points, color, 41)


def _scale(values):
    if not values:
        return 0, 1
    low, high = min(values), max(values)
    span = max(0.2, abs(high) * .01, high - low)
    base = 10 ** floor(log10(span / 4))
    step = next(x * base for x in (1, 2, 2.5, 5, 10, 20) if 4 * x * base >= span * 1.1)
    start = floor((low + high) / (2 * step)) - 2
    if high > (start + 4) * step:
        start = ceil(high / step) - 4
    if low < start * step:
        step *= 2
        start = floor(low / step)
    return start * step, step


class TrendPlot(QWidget):
    """Timestamp-based trend with gaps, a shared axis and an optional reference."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(312, 128)
        self.setMouseTracking(True)
        self.setAccessibleName("实时曲线，横轴为距最新采样的秒数")
        self.hover_x = None
        self.series = []
        self.seconds = 10
        self.empty = ""

    def mouseMoveEvent(self, event):
        self.hover_x = event.position().x()
        self.update()

    def leaveEvent(self, event):
        self.hover_x = None
        self.update()

    def paintEvent(self, event):
        t = theme.tokens(theme.current_theme)
        box = QRectF(61, 14, self.width() - 82, self.height() - 45)
        lo, step = _scale([v for series in self.series for _, v in series])
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setFont(_font(12))
            for i in range(5):
                y = box.bottom() - box.height() * i / 4
                p.setPen(QPen(QColor(t["border"]), 1))
                p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
                if not self.empty:
                    p.setPen(QColor(t["muted"]))
                    p.drawText(QRectF(0, y - 10, 52, 20), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                               f"{lo + i * step:.4g}")
            for i in range(6):
                x = box.left() + i * box.width() / 5
                p.setPen(QPen(QColor(t["border"]), 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
                p.setPen(QColor(t["muted"]))
                p.drawText(QRectF(x - 21, box.bottom() + 7, 42, 20), Qt.AlignmentFlag.AlignCenter,
                           f"{(i - 5) * self.seconds // 5} s")
            if self.empty:
                p.setFont(_font(14))
                p.setPen(QColor(t["muted"]))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, self.empty)
                return
            for i, series in enumerate(self.series):
                points = []
                previous = None
                for x, v in series:
                    if previous is not None and x - previous > 1:
                        _line(p, points, theme.plot_color(i), box.bottom(), dashed=bool(i))
                        points = []
                    points.append(QPointF(box.right() + box.width() * x / self.seconds,
                                          box.bottom() - box.height() * (v - lo) / (step * 4)))
                    previous = x
                _line(p, points, theme.plot_color(i), box.bottom(), dashed=bool(i))
            if self.hover_x is not None and box.left() <= self.hover_x <= box.right():
                self._cursor(p, t, box, self.hover_x)

    def _cursor(self, p, t, box, cursor_x):
        seconds = (cursor_x - box.right()) * self.seconds / box.width()
        p.setPen(QPen(QColor(t["muted"]), 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(cursor_x, box.top()), QPointF(cursor_x, box.bottom()))
        x = cursor_x + 9 if cursor_x < box.center().x() else cursor_x - 118
        panel = QRectF(x, box.top() + 3, 109, 32 + 21 * len(self.series))
        p.setBrush(QColor(t["surface"]))
        p.setPen(QColor(t["border_strong"]))
        p.drawRoundedRect(panel, 6, 6)
        p.setPen(QColor(t["text"]))
        p.drawText(QPointF(x + 12, panel.top() + 19), f"{seconds:.2f} s")
        for i, series in enumerate(self.series):
            value = "--"
            if series:
                stamp, v = min(series, key=lambda point: abs(point[0] - seconds))
                if abs(stamp - seconds) <= .25:
                    value = f"{v:.5g}"
            y = panel.top() + 35 + 21 * i
            p.setPen(QPen(QColor(theme.plot_color(i)), 2, Qt.PenStyle.DashLine if i else Qt.PenStyle.SolidLine))
            p.drawLine(QPointF(x + 11, y), QPointF(x + 34, y))
            p.setPen(QColor(t["text"]))
            p.drawText(QPointF(x + 41, y + 4), value)


class HeadingDial(QWidget):
    """A relative yaw scale. Do not imply a magnetic north reference."""

    def __init__(self):
        super().__init__()
        self.angle = None
        self.setMinimumSize(182, 134)
        self.setAccessibleName("相对航向角")
        self.setToolTip("相对航向角，零度为参考方向。正角度沿顺时针显示。")

    def paintEvent(self, event):
        t = theme.tokens(theme.current_theme)
        color = theme.plot_color(0)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(self.width() / 2, self.height() / 2)
            r = min(self.width() - 58, self.height() - 38, 254) / 2
            p.setBrush(_tint(color, 9))
            p.setPen(QPen(QColor(t["border"]), 1))
            p.drawEllipse(QPointF(), r, r)
            p.drawEllipse(QPointF(), r * .74, r * .74)
            p.setFont(_font(12))
            for i in range(72):
                a = radians(i * 5)
                axis = QPointF(sin(a), -cos(a))
                major = i % 6 == 0
                p.setPen(QPen(QColor(t["muted"] if major else t["border_strong"]), 1.6 if major else 1))
                p.drawLine(axis * (r - (9 if major else 4)), axis * (r - 1))
                if i % 18 == 0:
                    pos = axis * (r + (18 if i % 36 else 10))
                    p.drawText(QRectF(pos.x() - 24, pos.y() - 10, 48, 20), Qt.AlignmentFlag.AlignCenter,
                               ("0°", "+90°", "180°", "−90°")[i // 18])
            if self.angle is not None:
                p.setPen(QPen(QColor(color), 3))
                p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), 90 * 16, -round(self.angle * 16))
                p.rotate(self.angle)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color if self.angle is not None else t["border_strong"]))
            if self.angle is None:
                p.drawEllipse(QPointF(), 4, 4)
                return
            p.drawPolygon(QPolygonF([QPointF(0, -r * .65), QPointF(r * .33, r * .40),
                                    QPointF(0, r * .21), QPointF(-r * .33, r * .40)]))
            p.setBrush(_tint("#ffffff", 65))
            p.drawPolygon(QPolygonF([QPointF(0, -r * .65), QPointF(r * .33, r * .40), QPointF(0, r * .21)]))
