from collections import deque
from math import isfinite
from time import monotonic

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from core.fw_version import FwVersionProbe
from ui import theme
from ui.icons import icon
from ui.telemetry_view import HeadingDial, Sparkline, TrendPlot


def _label(text, style="muted"):
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _tone(label, tone):
    if label.property("tone") != tone:
        label.setProperty("tone", tone)
        label.style().unpolish(label)
        label.style().polish(label)


def _panel(horizontal=False):
    frame = QFrame()
    frame.setObjectName("card")
    layout = QHBoxLayout(frame) if horizontal else QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    return frame, layout


def _metrics(config):
    """Four primary readings and two related values. Keep non-RPM units explicit."""
    if config.get("vehicle", {}).get("id") == "stm32f103_line_car":
        return [
            ("left_cps", "左轮计数", "cps", "转速", "right_cps"),
            ("right_cps", "右轮计数", "cps", "转速", "left_cps"),
            ("line_error", "巡线误差", "", "转向", None),
            ("line_bits", "灰度位图", "", "MSP 适配", None),
            ("left_pwm", "左轮 PWM", "%", "示波器", "right_pwm"),
            ("right_pwm", "右轮 PWM", "%", "示波器", "left_pwm"),
        ]
    heading = config.get("heading_lab") or {}
    speed = config.get("speed_lab") or {}
    power = config.get("power_monitor") or {}
    yaw = heading.get("yaw_key", "yaw")
    steering = heading.get("steering_key", "steering_output")
    velocity = heading.get("speed_key", "speed")
    actual = speed.get("actual_key", "actual_rpm")
    target = speed.get("target_key", "target_rpm")
    secondary = (actual, "实际转速", "rpm", "转速", target)
    if actual == velocity:
        secondary = (target, "目标速度", "m/s", "转速", None)
    return [
        (velocity, "车速", "m/s", "Speed Lab", target if actual == velocity else None),
        secondary,
        (yaw, "循迹位置" if yaw == "line_position" else "航向角",
         "" if yaw == "line_position" else "°", "航向", heading.get("target_yaw_key", "target_yaw")),
        (power.get("battery_key", "battery"), "电池电压", "V", "电源监控", None),
        (heading.get("yaw_rate_key", "gyro_z"), "横摆角速度", "°/s", "自定义环",
         heading.get("target_yaw_rate_key", "target_yaw_rate")),
        (steering, "舵机角度" if steering == "servo_angle" else "转向输出",
         "°" if steering == "servo_angle" else "%", "转向", None),
    ]


class Reading(QFrame):
    def __init__(self, spec, color_index, compact=False):
        super().__init__()
        key, title, unit, symbol, _ = spec
        self.setToolTip(f"{title} · {key}")
        self.color_index = color_index
        self.symbol = symbol
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setSpacing(5)
        heading = QHBoxLayout()
        self.mark = _label("")
        if compact:
            layout.setContentsMargins(0, 0, 0, 0)
        else:
            self.setObjectName("card")
            layout.setContentsMargins(16, 13, 16, 13)
            heading.addWidget(self.mark)
        self.title = title
        self.caption = _label(title, "muted" if compact else "metricTitle")
        heading.addWidget(self.caption)
        heading.addStretch()
        layout.addLayout(heading)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.val = _label("--", "reading" if compact else "metricValue")
        self.val.setAccessibleName(title)
        row.addWidget(self.val)
        self.unit = _label(unit, "metricUnit")
        row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        self.unit.setContentsMargins(0, 0, 0, 2 if compact else 5)
        self.spark = None
        self._fit_signature = None
        if compact:
            row.addStretch()
        else:
            self.spark = Sparkline(color_index)
            row.addWidget(self.spark, 1)
        layout.addLayout(row)
        self.recolor()

    def recolor(self):
        if self.spark is not None:
            self.mark.setPixmap(icon(self.symbol, theme.plot_color(self.color_index), 20).pixmap(QSize(20, 20)))
            self.spark.update()

    def display(self, value):
        text = "--" if value is None else f"{value:.2f}"
        if text == "-0.00":
            text = "0.00"
        if value is not None and len(text) > 9:
            text = f"{value:.3g}"
        self.val.setText(text)
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        if self.spark is None:
            return
        signature = (self.width(), len(self.val.text()), self.val.text().startswith("-"))
        if signature == self._fit_signature:
            return
        self._fit_signature = signature
        available = self.width() - 44 - self.unit.sizeHint().width()
        self.val.setStyleSheet("")
        natural = max(self.val.sizeHint().width(), 1)
        if natural > available:
            size = max(11, int(30 * available / natural))
            self.val.setStyleSheet(f"font-size:{size}px")
        self.spark.setVisible(available - natural >= 38)


class OverviewPage(QWidget):
    navigate = Signal(str)

    STALE_SECONDS = 1.0

    def __init__(self, bus, config, transport=None):
        super().__init__()
        self.bus = bus
        self.transport = transport
        self.specs = _metrics(config)
        self.keys = {k for key, *_, target in self.specs for k in (key, target) if k}
        self.power = config.get("power_monitor") or {}
        self.history = deque(maxlen=6000)
        self.sample_times = deque(maxlen=51)
        self.latest = {}
        self.connected = False
        self.last_rx = None
        self._dirty = True
        self.cards = {}
        root = QVBoxLayout(self)
        primary = QHBoxLayout()
        primary.setSpacing(14)
        for spec, color_index in zip(self.specs[:4], (0, 4, 1, 3)):
            card = Reading(spec, color_index)
            self.cards[spec[0]] = card
            primary.addWidget(card, 1)
        root.addLayout(primary)
        plots = QHBoxLayout()
        plots.setSpacing(14)
        plots.addWidget(self._build_chart(), 7)
        plots.addWidget(self._build_detail(), 3)
        root.addLayout(plots, 1)
        root.addWidget(self._build_session())
        self._probe = FwVersionProbe(bus, transport, self)
        self._probe.version.connect(self._version)
        bus.telemetry.connect(self._tel)
        bus.connection.connect(self._connection)
        bus.event.connect(self._event)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self._connection(bool(getattr(transport, "connected", False)), "")
        self.recolor()

    def _build_chart(self):
        box, layout = _panel()
        top = QHBoxLayout()
        top.addWidget(_label("实时趋势", "sectionTitle"))
        top.addStretch()
        self.channel = QComboBox()
        self.channel.setAccessibleName("趋势通道")
        for key, title, unit, *_ in self.specs:
            self.channel.addItem(f"{title} ({unit})" if unit else title, key)
        self.channel.setCurrentIndex(0 if self.specs[0][4] else 1)
        self.period = QComboBox()
        self.period.setAccessibleName("趋势时间窗")
        for seconds in (5, 10, 30):
            self.period.addItem(f"近 {seconds} 秒", seconds)
        self.period.setCurrentIndex(1)
        top.addWidget(self.channel)
        top.addWidget(self.period)
        layout.addLayout(top)
        legend = QHBoxLayout()
        self.primary_label = _label("")
        self.reference_label = _label("")
        legend.addWidget(self.primary_label)
        legend.addSpacing(12)
        legend.addWidget(self.reference_label)
        legend.addStretch()
        self.range_label = _label("")
        legend.addWidget(self.range_label)
        layout.addLayout(legend)
        self.plot = TrendPlot()
        layout.addWidget(self.plot, 1)
        self.channel.currentIndexChanged.connect(self.refresh)
        self.period.currentIndexChanged.connect(self.refresh)
        return box

    def _build_detail(self):
        box, layout = _panel()
        box.setMinimumWidth(246)
        self.bits = []
        self.dial = None
        if self.specs[3][0] == "line_bits":
            layout.addWidget(_label("灰度传感器", "sectionTitle"))
            grid = QGridLayout()
            for i in range(8):
                bit = _label(f"{i}   --", "reading")
                bit.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.bits.append(bit)
                grid.addWidget(bit, i // 4, i % 4)
            layout.addLayout(grid, 1)
        elif self.specs[2][0] == "line_position":
            layout.addWidget(_label("循迹反馈", "sectionTitle"))
            self.line_position = _label("--", "metricValue")
            self.line_position.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.line_position, 1)
        else:
            layout.addWidget(_label("航向姿态", "sectionTitle"))
            self.dial = HeadingDial()
            layout.addWidget(self.dial, 1)
        bottom = QHBoxLayout()
        for spec in self.specs[4:]:
            card = Reading(spec, 0, compact=True)
            self.cards[spec[0]] = card
            bottom.addWidget(card, 1)
        layout.addLayout(bottom)
        return box

    def _build_session(self):
        box, row = _panel(horizontal=True)
        fields = []
        for name in ("遥测状态", "采样频率", "时间来源", "缺帧率", "固件版本"):
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(_label(name))
            value = _label("--", "reading")
            value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            col.addWidget(value)
            fields.append(value)
            row.addLayout(col, 2 if name == "固件版本" else 1)
        self.stream, self.rate, self.clock_source, self.loss, self.firmware = fields
        for dest in ("系统诊断", "示波器"):
            button = QPushButton(dest)
            button.clicked.connect(lambda _=False, name=dest: self.navigate.emit(name))
            if dest == "示波器":
                button.setObjectName("primary")
            row.addWidget(button)
        return box

    def _connection(self, ok, _text):
        self.connected = ok
        self.history.clear()
        self.sample_times.clear()
        self.latest.clear()
        self.last_rx = None
        self.firmware.setText("未上报" if ok else "--")
        self.firmware.setToolTip("")
        self.refresh()

    def _event(self, typ, obj):
        if typ == "HELLO" and obj.get("firmware"):
            self._version(str(obj["firmware"]))

    def _version(self, version):
        if self.connected:
            self.firmware.setText(version[:24])
            self.firmware.setToolTip(version)

    def _tel(self, data):
        if not self.connected:
            return
        stamp = self.bus.sample_time()
        now = monotonic()
        if self.history and self.last_rx is not None and (
            stamp < self.history[-1][0] or now - self.last_rx > self.STALE_SECONDS
        ):
            self.history.clear()
            self.sample_times.clear()
            self.latest.clear()
        values = {}
        for key in self.keys:
            if key not in data:
                continue
            value = data[key]
            if type(value) in (float, int) and -1e38 <= value <= 1e38 and isfinite(value):
                values[key] = float(value)
                self.latest[key] = (now, float(value))
            else:
                self.latest.pop(key, None)
        self.last_rx = now
        self.history.append((stamp, values))
        self.sample_times.append(stamp)
        self._dirty = True

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _tick(self):
        if self._dirty or self.latest or (self.last_rx is not None and self.stream.text() == "接收中"):
            self.refresh()

    def refresh(self):
        now = monotonic()
        self._dirty = False
        live = self.last_rx is not None and now - self.last_rx <= self.STALE_SECONDS
        for key, (arrival, _) in list(self.latest.items()):
            if now - arrival > self.STALE_SECONDS:
                del self.latest[key]
        current = {k: v for k, (_, v) in self.latest.items()}
        self._session(live)
        for key, card in self.cards.items():
            value = current.get(key)
            card.display(value)
            if card.spark is not None:
                card.spark.values = []
                if value is not None:
                    start = self.history[-1][0] - 5
                    card.spark.values = [((t - start) / 5, d[key]) for t, d in self.history if t >= start and key in d]
                card.spark.update()
        self._detail(current)
        self._trend(live)

    def _session(self, live):
        state = "等待遥测" if self.connected else "未连接"
        if self.last_rx is not None:
            state = "接收中" if live else "遥测中断"
        self.stream.setText(state)
        _tone(self.stream, "ok" if live else ("warn" if self.connected else ""))
        times = self.sample_times
        elapsed = times[-1] - times[0] if len(times) > 1 else 0
        self.rate.setText(f"{(len(times)-1)/elapsed:.1f} Hz" if live and elapsed > 0 else "--")
        clock = getattr(getattr(self.transport, "protocol", None), "clock", None)
        self.clock_source.setText(clock.source if clock and self.last_rx is not None else "--")
        self.loss.setText(f"{clock.loss_ratio:.1%}" if clock and self.last_rx is not None and clock.numbered else "--")

    def _detail(self, current):
        value = current.get(self.specs[2][0])
        if self.dial is not None:
            self.dial.angle = (value + 180) % 360 - 180 if value is not None else None
            self.dial.update()
        elif self.bits:
            bits = current.get("line_bits")
            for i, label in enumerate(self.bits):
                level = (int(bits) >> i) & 1 if bits is not None else None
                label.setText(f"{i}   {level if level is not None else '--'}")
                _tone(label, "ok" if level else "")
        else:
            self.line_position.setText(f"{value:.2f}" if value is not None else "--")
        battery = self.power.get("battery_key", "battery")
        if battery in self.cards:
            voltage = current.get(battery)
            tone = ""
            if voltage is not None:
                for level, name in (("critical_voltage", "bad"), ("warning_voltage", "warn")):
                    threshold = self.power.get(level)
                    if isinstance(threshold, (int, float)) and voltage <= threshold:
                        tone = name
                        break
            card = self.cards[battery]
            card.caption.setText({"bad": "电池电压过低", "warn": "电池电压偏低"}.get(tone, card.title))
            _tone(card.val, tone)

    def _trend(self, live):
        key, title, _, _, target = self.specs[self.channel.currentIndex()]
        seconds = self.period.currentData()
        self.plot.seconds = seconds
        end = self.history[-1][0] if self.history else 0
        self.plot.series = [[(t - end, d[k]) for t, d in self.history if t >= end - seconds and k in d]
                            for k in (key, target) if k]
        self.primary_label.setText(f"━━  {title}")
        reference = next((spec[1] for spec in self.specs if spec[0] == target), "目标值")
        self.reference_label.setText(f"┅┅  {reference}" if target else "")
        values = [v for _, v in self.plot.series[0]]
        self.range_label.setText(f"最小 {min(values):.2f}   最大 {max(values):.2f}" if values else "")
        if not self.connected:
            message = "选择车型和连接方式，点击顶部「连接」"
        elif self.last_rx is None:
            message = "已连接，等待首帧遥测"
        elif not live:
            message = "遥测中断，请检查连接"
        elif not any(self.plot.series):
            message = "当前时间窗内没有此通道的数据"
        else:
            message = ""
        self.plot.empty = message
        self.plot.update()

    def recolor(self):
        for card in self.cards.values():
            card.recolor()
        for i, label in enumerate((self.primary_label, self.reference_label)):
            label.setStyleSheet(f"color: {theme.plot_color(i)}; font-weight:600")
        self.plot.update()
        if self.dial:
            self.dial.update()
