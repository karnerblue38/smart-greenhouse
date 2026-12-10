"""Ручное управление выходами Raspberry Pi с трёхмерной моделью настурции."""

from math import atan2, cos, pi, sin, sqrt, tau
from random import Random
from time import monotonic

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QTime, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from desktop.style import UI_FONTS

_NAMES = {"light": "Светодиод", "servo": "Сервопривод"}
_RESULTS = {
    "succeeded": "Выполнено",
    "failed": "Ошибка",
    "expired": "Срок команды истёк",
    "unknown": "Результат неизвестен",
}
_MONO = ["Menlo", "Consolas", "DejaVu Sans Mono"]
_INKS = (
    "#5eb298",
    "#85dab6",
    "#d6ffbc",
    "#499985",
    "#ce563d",
    "#e87c50",
    "#ffb787",
    "#ffe4ba",
    "#ae4731",
    "#ed7639",
    "#ffb651",
    "#fff5b7",
    "#64baa4",
    "#a8ffe0",
    "#cffdea",
)


def _color(rgb, alpha):
    color = QColor(rgb)
    color.setAlphaF(min(1.0, max(0.0, alpha)))
    return color


def _font(size, *, mono=False, medium=False):
    font = QFont()
    font.setFamilies(_MONO if mono else UI_FONTS)
    font.setPixelSize(round(size))
    font.setWeight(QFont.Weight.DemiBold if medium else QFont.Weight.Normal)
    return font


def _stem(t):
    return 0.062 * sin(t * 5.2) - 0.055 + 0.07 * t, -0.97 + 1.36 * t, 0.07 * sin(t * 4.4 - 0.8)


def _petal(inner, index, radius, across):
    """Положение волокна на изогнутой поверхности лепестка до поворота растения."""
    angle = tau * index / 5 + (0.48 if inner else 0.32)
    length = (0.46 if inner else 1.04) * (1 + 0.09 * sin(1.7 + index * 4.5))
    opening = sin(pi * radius * 0.83) ** 0.8
    distance = (0.033 + radius * length) * (1 - 0.078 * radius**2 * across**2)
    offset = across * (0.21 if inner else 0.56) * opening
    fold = 0.058 * sin(across * 6.3 + radius * 3.1 + index * 1.6) * radius**2
    fold += 0.028 * sin(across * 12 + index) * radius**4
    twist = angle + 0.23 * sin(index * 2.1 + 0.4) * radius + 0.11 * across * radius**2
    x = distance * cos(twist) - offset * sin(twist)
    y = distance * sin(twist) + offset * cos(twist)
    cup = (
        -0.12
        + (0.41 + 0.17 * cos(2.7 * index + 0.3)) * radius**2
        + 0.32 * across**2 * opening
        + 0.18 * sin(radius * pi)
        + fold
        + (0.12 if inner else 0)
    )
    return 0.96 * x + 0.018, 0.37 + 0.73 * y + 0.62 * cup, -0.04 - 0.66 * y + 0.78 * cup


_CLOUD_STEP = 4


class _Plant:
    """Сетка строится один раз. Кадр меняет наклон волокон и проекцию на экран."""

    def __init__(self):
        self.vertices = []
        self.strands = []
        self.sheets = []
        self.random = Random(89473).random
        self._make_stem()
        self.stem_anchor = self.strands[0][1][23]
        self._leaf(-1, 0.43, 0.36, 0.13)
        self._leaf(1, 0.24, 0.32, -0.06)
        for inner in (False, True):
            for index in range(5):
                self._flower_part(inner, index)
        for _ in range(46):
            a = self.random() * tau
            radius = 0.025 + 0.105 * self.random()
            height = 0.07 + 0.14 * self.random()
            line = []
            for step in range(6):
                t = step / 5
                line.append(
                    self._vertex(
                        (
                            0.018 + cos(a) * radius * (0.46 + 0.76 * t),
                            0.37 + sin(a) * radius * 0.62 + 0.075 * t,
                            0.03 + sin(a) * radius * 0.55 + height * t,
                        ),
                        11 if step == 5 else 10,
                        0.1 + 0.1 * t,
                        a,
                    )
                )
            self.strands.append((10, line))

        # Координаты исходного облака не меняются при развороте перехода.
        self.bloom = []
        for x, y, *_ in self.vertices[::_CLOUD_STEP]:
            theta = atan2(0.36 - y, x) + 0.30 * (self.random() - 0.5)
            radius = (0.85 + 0.145 * cos(5 * theta + 0.5)) * sqrt(self.random())
            self.bloom.append((radius * cos(theta), radius * sin(theta)))

    def _vertex(self, position, ink, flex=0, phase=0):
        self.vertices.append((*position, ink, flex, phase))
        return len(self.vertices) - 1

    def _make_stem(self):
        for strand in range(12):
            phase = strand * tau / 12 + self.random() * 0.16
            line = []
            ink = 2 if strand % 6 == 0 else strand % 2
            for step in range(34):
                t = step / 33
                x, y, z = _stem(t)
                radius = (1 - t * 0.58) * (0.022 + 0.012 * self.random())
                angle = phase + t * 7
                line.append(
                    self._vertex(
                        (x + cos(angle) * radius, y, z + sin(angle) * radius), ink, t * 0.15, phase
                    )
                )
            self.strands.append((ink, line))
        x, y, z = _stem(0.015)
        for strand in range(17):
            phase = strand * tau / 17 + self.random() * 0.44
            radius = 0.16 + 0.18 * self.random()
            line = []
            ink = 1 if strand % 5 == 0 else 3
            for step in range(16):
                t = step / 15
                angle = phase + 0.28 * sin(t * 4 + strand)
                line.append(
                    self._vertex(
                        (
                            x + t * radius * cos(angle),
                            y + 0.036 * sin(t * 5) - 0.034 * t,
                            z + t * radius * sin(angle),
                        ),
                        ink,
                    )
                )
            self.strands.append((ink, line))

    def _leaf(self, side, height, scale, depth):
        x, y, z = _stem(height)
        cx, cy = x + side * 0.44, y + 0.14
        line = []
        for step in range(13):
            t = step / 12
            line.append(
                self._vertex(
                    (x + (cx - x) * t, y + (cy - y) * t + 0.036 * sin(t * pi), z + (depth - z) * t),
                    1,
                    0.10,
                    step * 0.11,
                )
            )
        self.strands.append((1, line))
        rim = []
        for strand in range(35):
            a = strand * tau / 35
            vein = strand % 5 == 0
            line = []
            for step in range(12):
                t = step / 11
                radius = (
                    scale * (1 + 0.07 * cos(7 * a)) * (t if vein else t + self.random() * 0.025)
                )
                u, v = radius * cos(a), radius * sin(a)
                line.append(
                    self._vertex(
                        (
                            cx + u,
                            cy + side * u * 0.17 + v * 0.60 - radius**2 * 0.8,
                            depth + v * 0.7,
                        ),
                        13 if vein else 12,
                        0.16 + 0.3 * t,
                        1 + a,
                    )
                )
            rim.append(line[-1])
            if vein or strand % 2 == 0:
                self.strands.append((13 if vein else 12, line))
        self.strands.append((13, [*rim, rim[0]]))

    def _flower_part(self, inner, index):
        lines = []
        for strand in range(22):
            across = 2 * strand / 21 - 1
            phase = index * 1.3 + across * 0.85
            bright = strand % 7 == 0 or strand == 21
            cold = 7 if bright else (4, 5, 6)[strand % 3]
            warm = 9 if inner else 8
            join = (0.89 if inner else 0.36) + 0.18 * cos(3 * across + index)
            line = []
            for step in range(22):
                t = (step + self.random() * 0.42) / 22
                pos = _petal(inner, index, t, across + (self.random() - 0.5) * 0.021)
                ink = (10 if t < 0.24 else warm) if t < join else cold
                line.append(
                    self._vertex(
                        pos, ink, (0.16 + t * t * 0.85) * (0.65 if inner else 1), phase + t * 1.5
                    )
                )
            lines.append(line)
            split = min(21, max(1, round(join * 22)))
            if bright or strand % 3 != 2:
                self.strands.append((warm, line[: split + 1]))
            if split < 21 and (bright or strand % 3 != 2):
                self.strands.append((cold, line[split:]))
        rim = []
        for edge in range(45):
            across = edge / 22 - 1
            pos = _petal(inner, index, 1, across)
            ink = 10 if inner else 7
            rim.append(self._vertex(pos, ink, 0.88, index * 1.3 + across * 0.85 + 1.5))
            if edge % 3 == 0:
                x, y, z = pos
                self._vertex(
                    (
                        x + (self.random() - 0.5) * 0.047,
                        y + (self.random() - 0.5) * 0.04,
                        z + 0.013,
                    ),
                    ink,
                    1.3,
                    index + across,
                )
        self.strands.append((10 if inner else 7, rim))
        self.sheets.append((inner, lines[0] + rim + lines[-1][::-1]))


_STYLE = """
#controlPanel #channel { border: none; border-top: 1px solid #82a28e; background: transparent; }
#controlPanel #channel QLabel { background: transparent; color:#c6dbce; font-size: 15px; }
#controlPanel #channel #channelName { color:#f0f5e9; font-size:19px; font-weight:600; }
#controlPanel #channel #pin { font-size:13px; color:#a6c7b8; }
#controlPanel #channel QPushButton, #controlPanel #channel QSpinBox {
    border:1px solid #7b9c8d; border-radius:19px; background:#172e25; color:#e7f8e5;
    font-size:14px; font-weight:500; min-height:28px; padding:4px 6px;
}
#controlPanel #channel QSpinBox {
    font-size:23px; padding:4px 1px; border:1px solid transparent;
    background:transparent; font-weight:400;
}
#controlPanel #channel QPushButton[action="true"] {
    background:#dcff9f; color:#173323; border-color:#dcff9f;
}
#controlPanel #channel QPushButton:hover { color:#172e25; background:#edffd1; }
#controlPanel #channel QPushButton:pressed { color:#172e25; background:#add387; }
#controlPanel #channel QPushButton:focus, #controlPanel #channel QSpinBox:focus {
    border:2px solid #ffb884;
}
#controlPanel #channel QPushButton:disabled, #controlPanel #channel QSpinBox:disabled {
    background:#213b30; color:#a6bfb2; border-color:#466456;
}
#controlPanel #channel QSlider { background:transparent; min-height:26px; }
#controlPanel #channel QSlider::groove:horizontal { height:4px; background:#567669; }
#controlPanel #channel QSlider::sub-page:horizontal { background:#dcff9f; }
#controlPanel #channel QSlider::handle:horizontal {
    background:#dcff9f; border:2px solid #223e2f; width:16px; margin:-8px 0; border-radius:10px;
}
#controlPanel #channel QSlider::handle:horizontal:focus { border-color:#ffb884; }
#controlPanel #channel QSlider::handle:horizontal:disabled,
#controlPanel #channel QSlider::sub-page:horizontal:disabled { background:#829d8d; }
"""


class _LightSwitch(QAbstractButton):
    """Положение бегунка отражает последний отчёт, пока команда в пути."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def nextCheckState(self):
        # Только отчёт или подтверждение от Pi меняют проверенное состояние.
        pass

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pending = "light" in self.panel._pending
        known = self.panel._available and self.panel._light is not None
        on = known and self.isChecked()
        accent = self.panel.accent
        ink = "#ffce94" if pending else accent if on else "#e2eee5"
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#ffb884"), 2))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
        track = QRectF(5, 6, 62, 32)
        border = ink if pending or on or self.underMouse() else "#94b8a7"
        painter.setPen(QPen(QColor(border), 1.5))
        painter.setBrush(QColor(accent if on and not pending else "#28493c"))
        painter.drawRoundedRect(track, 16, 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#143025" if on and not pending else ink))
        x = 36 if not known else 51 if on else 21
        radius = 10 if self.isDown() else 11.5
        painter.drawEllipse(QPointF(x, 22), radius, radius)
        painter.setFont(_font(17, medium=True))
        painter.setPen(QColor(ink))
        painter.drawText(
            self.rect().adjusted(80, 0, -3, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )


class _Channel(QFrame):
    def __init__(self, panel, actuator, pin):
        super().__init__(panel)
        self.setObjectName("channel")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 17, 0, 6)
        column.setSpacing(9)
        row = QHBoxLayout()
        title = QLabel(_NAMES[actuator])
        title.setObjectName("channelName")
        row.addWidget(title, 1)
        gpio = QLabel(f"BCM {pin}")
        gpio.setFont(_font(13, mono=True))
        gpio.setObjectName("pin")
        row.addWidget(gpio)
        column.addLayout(row)
        self.status = QLabel()
        self.status.setFont(_font(13, mono=True))
        self.status.setStyleSheet("font-size:13px;")
        column.addWidget(self.status)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(6)
        column.addLayout(self.actions)

    def button(self, text, *, primary=False):
        button = QPushButton(text)
        button.setProperty("action", primary)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAutoDefault(False)
        self.actions.addWidget(button, 1)
        return button


class _JournalButton(QAbstractButton):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setText("Журнал")
        self.setAccessibleName("Журнал команд")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.summary = QLabel(self)
        self.summary.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.summary.setStyleSheet("""
            QLabel { color:#bed2c5; background:transparent; font-size:15px; }
            QLabel[result="warning"] { color:#ffc18e; }
            QLabel[result="success"] { color:#bcf9c7; }
        """)
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.heading_font = _font(15, medium=True)

    def set_result(self, level):
        self.summary.setProperty("result", level)
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)

    def arrange(self, x, y, width, latest):
        self.setAccessibleDescription(latest)
        self.summary.setText(latest)
        self.summary.setVisible(not self.isChecked())
        if self.isChecked():
            self.setGeometry(x, y, width, 38)
            return
        room = width - 134
        if room >= 120 and self.summary.fontMetrics().horizontalAdvance(latest) <= room:
            self.summary.setGeometry(0, 0, room, 38)
        else:
            height = max(23, self.summary.heightForWidth(width))
            self.summary.setGeometry(0, 42, width, height)
        self.setGeometry(x, y, width, self.summary.geometry().bottom() + 7)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self.heading_font)
        painter.setPen(
            QPen(
                _color(self.panel.accent, 1 if self.hasFocus() or self.underMouse() else 0.48),
                2 if self.hasFocus() else 1,
            )
        )
        box = QRectF(self.width() - 118, 1, 116, 36)
        painter.drawRoundedRect(box, 18, 18)
        painter.setPen(QColor("#e7eddf"))
        painter.drawText(box.adjusted(0, 0, -19, 0), Qt.AlignmentFlag.AlignCenter, self.text())
        painter.setFont(_font(19))
        painter.setPen(QColor(self.panel.accent))
        painter.drawText(self.width() - 31, 25, "−" if self.isChecked() else "+")


def _pollen_sprite(ink, soft):
    tile = QPixmap(40, 40)
    tile.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tile)
    gradient = QRadialGradient(20, 20, 20)
    gradient.setColorAt(0, QColor(ink))
    gradient.setColorAt(0.15 if soft else 0.105, _color(ink, 0.83 if soft else 0.97))
    gradient.setColorAt(0.44 if soft else 0.23, _color(ink, 0.33))
    gradient.setColorAt(0.68, _color(ink, 0.07))
    gradient.setColorAt(1, _color(ink, 0))
    painter.fillRect(tile.rect(), gradient)
    painter.end()
    return tile


class ControlPanel(QWidget):
    """Оператор задаёт цель, а состояние выхода меняет только отчёт от Raspberry Pi."""

    preview_changed = pyqtSignal()
    command_requested = pyqtSignal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("controlPanel")
        self.setAccessibleName("Ручное управление")
        self.setStyleSheet(_STYLE)
        self._available = False
        self._pending = {}
        self._light = None
        self._reported_angle = None
        self._angle_edited = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._night = False
        self._motion = True
        self._elapsed = 0.0
        self._drift = 0.0
        self._last_frame = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self._plant = _Plant()
        self._cloud_points = []
        self.entries = []
        self.title = QLabel("Управление", self)
        self.connection = QLabel(self)
        self.connection.setStyleSheet("color:#d7ff9d; background:transparent; font-size:12px;")
        self.connection.setFont(_font(12, mono=True))
        light = _Channel(self, "light", 17)
        self.light_status = light.status
        self.light_switch = _LightSwitch(self)
        light.actions.addWidget(self.light_switch)
        self.light_switch.clicked.connect(
            lambda: self.command_requested.emit("light", not self._light)
        )

        servo = _Channel(self, "servo", 18)
        self.channels = (light, servo)
        self.servo_status = servo.status
        self.servo_status.setToolTip(
            "Последний угол, заданный Raspberry Pi. Датчика положения у привода нет."
        )
        self.servo_slider = QSlider(Qt.Orientation.Horizontal)
        self.servo_angle = QSpinBox()
        self.servo_angle.setSuffix("°")
        self.servo_angle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.servo_angle.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.servo_angle.setFixedWidth(70)
        for editor in (self.servo_slider, self.servo_angle):
            editor.setRange(0, 180)
            editor.setValue(90)
            editor.setAccessibleName("Угол сервопривода от 0 до 180 градусов")
        self.servo_slider.valueChanged.connect(self.servo_angle.setValue)
        self.servo_angle.valueChanged.connect(self.servo_slider.setValue)
        self.servo_angle.valueChanged.connect(self._edit_angle)
        servo.layout().insertWidget(2, self.servo_slider)
        servo.actions.addWidget(self.servo_angle)
        self.servo_send = servo.button("Задать угол", primary=True)
        self.servo_send.clicked.connect(
            lambda: self.command_requested.emit("servo", self.servo_angle.value())
        )
        self.journal_button = _JournalButton(self)
        self.journal_button.toggled.connect(self._arrange)
        self.journal = QLabel(self)
        self.journal.setTextFormat(Qt.TextFormat.PlainText)
        self.journal.setWordWrap(True)
        self.journal.setStyleSheet("color:#c1d3c9;background:transparent;font-size:15px;")
        self.journal.setAccessibleName("Последние команды сеанса")
        self._pollen_inks = ("#ade9cc", "#d9e6f4", "#ffc68b")
        self._sprites = [
            (_pollen_sprite(c, False), _pollen_sprite(c, True)) for c in self._pollen_inks
        ]
        random = Random(7582).random
        self._pollen = []
        for _ in range(660):
            depth, shade = random(), random()
            self._pollen.append(
                (
                    random(),
                    random(),
                    depth,
                    random() * tau,
                    0.65 + random() * 0.72,
                    2 if shade < 0.075 else int(shade < 0.52),
                    0.28 + random() * 0.62,
                    0.77 + 0.55 * random(),
                )
            )
        self.reset()

    @property
    def accent(self):
        return "#bcf9c7" if self._night else "#dcff9f"

    def set_night(self, night):
        self._night = bool(night)
        self.connection.setStyleSheet(f"color:{self.accent};background:transparent;font-size:12px;")
        self.update()
        self.setStyleSheet(_STYLE.replace("#dcff9f", self.accent))
        self.journal_button.update()

    def set_motion_allowed(self, allowed):
        self._motion = bool(allowed)
        if not self._motion:
            self._pulse = 0.0
        self._sync_timer()
        self.update()

    def _sync_timer(self):
        if self._motion and self.isVisible() and not self.window().isMinimized():
            if not self.timer.isActive():
                self._last_frame = monotonic()
                self.timer.start()
        else:
            self.timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _tick(self):
        now = monotonic()
        dt = min(0.10, now - self._last_frame)
        self._last_frame = now
        self._elapsed += dt
        self._pulse = max(0.0, self._pulse - dt * 0.85)
        self._drift += dt * 0.002
        self.update(self._field.toAlignedRect())

    def _edit_angle(self):
        self._angle_edited = True
        self.update()

    def _sync_light(self):
        switch = self.light_switch
        known = self._available and self._light is not None
        state = "включён" if self._light else "выключен"
        switch.setChecked(known and self._light)
        switch.setEnabled(known and "light" not in self._pending)
        if not known:
            caption = "Нет данных"
            detail = "Ожидаем отчёт Raspberry Pi"
        elif "light" in self._pending:
            caption = "Включаем…" if self._pending["light"] else "Выключаем…"
            detail = f"Последний отчёт · {state}"
        else:
            caption = state.capitalize()
            detail = "Подтверждено Raspberry Pi"
        switch.setText(caption)
        switch.setAccessibleName(f"Светодиод · {caption}")
        switch.setToolTip(
            ("Выключить" if self._light else "Включить") + " светодиод"
            if switch.isEnabled()
            else detail
        )
        self.light_status.setText(detail)
        switch.update()

    def set_outputs(self, light: bool | None, servo_angle: int | None, *, update_light=True):
        if (update_light and light != self._light) or servo_angle != self._reported_angle:
            self.preview_changed.emit()
        if update_light:
            self._light = light
            self._sync_light()
        self._reported_angle = servo_angle
        angle = "нет данных" if servo_angle is None else f"{servo_angle}°"
        self.servo_status.setText(f"Задано на Pi · {angle}")
        if servo_angle is not None and not self._angle_edited and "servo" not in self._pending:
            self.servo_angle.setValue(servo_angle)
            self._angle_edited = False
        self.update()

    def set_available(self, enabled: bool):
        if self._available != enabled:
            self._available = enabled
            self._sync_controls()

    def _sync_controls(self):
        self.preview_changed.emit()
        self._sync_light()
        self.channels[1].setEnabled(self._available and "servo" not in self._pending)
        if self._pending and self._available:
            self.connection.setText("Ждём подтверждения")
        elif self._available:
            self.connection.setText("Цифровая модель · На связи")
        else:
            self.connection.setText("Управление недоступно")
        self._arrange()

    def _record(self, actuator, value, result):
        stamp = QTime.currentTime().toString("HH:mm:ss")
        target = ("вкл." if value else "выкл.") if actuator == "light" else f"{value}°"
        self.entries.insert(0, f"{stamp} · {_NAMES[actuator]} · {target} · {result}")
        del self.entries[8:]

    def set_pending(self, actuator, value):
        self._pending[actuator] = value
        self.journal_button.set_result("")
        self._record(actuator, value, "Отправка команды")
        self._sync_controls()

    def finish_command(self, actuator, value, status, error):
        if self._pending.get(actuator) != value:
            return
        del self._pending[actuator]
        if actuator == "light":
            if status == "succeeded":
                self._light = value
            elif status == "unknown":
                self._light = None
        if status == "succeeded" and self._motion and self.isVisible():
            self._pulse = 1.0
        result = _RESULTS.get(status, _RESULTS["unknown"])
        if error and status != "succeeded":
            # Добавляем места переноса для длинных идентификаторов в ответе API.
            words = (
                "\u200b".join(word[i : i + 18] for i in range(0, len(word), 18))
                for word in error.split()
            )
            result += " · " + " ".join(words)
        self.journal_button.set_result("success" if status == "succeeded" else "warning")
        self._record(actuator, value, result)
        self._sync_controls()

    def reset(self):
        self._pending.clear()
        self._available = False
        self.entries.clear()
        self.journal_button.set_result("")
        self.journal_button.setChecked(False)
        self._elapsed = self._drift = self._pulse = 0.0
        self.servo_angle.setValue(90)
        self._angle_edited = False
        self.set_outputs(None, None)
        self._sync_controls()

    def minimumSizeHint(self):
        return QSize(240, self.minimumHeight())

    def sizeHint(self):
        return QSize(920, self.minimumHeight())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    @staticmethod
    def _model_area(width, height):
        # Высота шапки совпадает с режимом мониторинга.
        top = 70 if width >= 610 else 105
        if width >= 790:
            return QRectF(0, top, width, max(365, height - top - 66))
        return QRectF(0, top + 79, width, min(320, max(222, width * 0.54)))

    def _arrange(self):
        width = max(240, self.width())
        margin = round(max(14, width * 0.04))
        size = round(min(48, max(25, width * 0.037)))
        self.title.setStyleSheet(
            f"font-size:{size}px;font-weight:500;color:#f9f9ec;background:transparent;"
        )
        top = (70 if width >= 610 else 105) + round(min(42, max(14, width * 0.034)))
        self.connection.adjustSize()
        self.connection.move(margin + 13, top)
        self._connection_dot = QPointF(margin + 4, self.connection.geometry().center().y() + 0.5)
        self.title.adjustSize()
        self.title.move(margin, top + self.connection.height() + 8)
        self.wide = width >= 790
        available = width - 2 * margin
        journal_w = available
        latest = self.entries[0] if self.entries else "Ручной режим"
        self.journal_button.arrange(margin, 0, journal_w, latest)
        opened = self.journal_button.isChecked()
        self.journal.setVisible(opened)
        self.journal.setText("\n".join(self.entries) or "Здесь появятся команды текущего сеанса.")
        extra = self.journal.heightForWidth(journal_w) + 12 if opened else 0
        footer = 24 + self.journal_button.height() + extra
        # Занимаем избыток высоты, но не включаем его в minimumHeight.
        self._field = self._model_area(width, self.height() - footer + 66)
        bottom = round(self._field.bottom())
        if self.wide:
            card_width = max(212, round(width * 0.24))
            for i, channel in enumerate(self.channels):
                x = margin if i == 0 else width - margin - card_width
                y = self._field.top() + self._field.height() * (0.41 if i == 0 else 0.46)
                channel.setGeometry(x, round(y), card_width, channel.sizeHint().height())
            minimum = 435
        else:
            if available >= 450:
                card_width = (available - 20) // 2
                for i, channel in enumerate(self.channels):
                    x = margin + i * (card_width + 20)
                    channel.setGeometry(x, bottom, card_width, channel.sizeHint().height())
                bottom += max(channel.height() for channel in self.channels) + 16
            else:
                for channel in self.channels:
                    channel.setGeometry(margin, bottom, available, channel.sizeHint().height())
                    bottom += channel.height() + 14
            minimum = bottom
            bottom = max(bottom, self.height() - footer)
        self._separator = bottom
        self._margin = margin
        self.journal_button.move(margin, bottom + 10)
        if opened:
            self.journal.setGeometry(
                margin, self.journal_button.geometry().bottom() + 7, journal_w, extra - 12
            )
        self.setMinimumHeight(minimum + footer)
        self.updateGeometry()
        self.update()

    def _draw_pollen(self, painter, seconds, scale):
        field = self._field
        width, height = field.width(), field.height()
        avoid = [QRectF(width / 2 - 80, height - 30, 160, 28)]
        if self.wide:
            avoid.extend(QRectF(b.geometry()).translated(0, -field.top()) for b in self.channels)
        travel = self._drift
        light = 1.18 if self._light else 1
        count = min(len(self._pollen), max(155, round(width * height / 570)))
        for x, y, z, phase, speed, color, gain, size in self._pollen[:count]:
            depth = z * z
            sweep = phase + seconds * (0.24 + 0.15 * z)
            px = (x + travel * (0.6 + depth)) % 1 * width + sin(sweep) * (0.014 * width + 5) * z
            py = (y - seconds * 0.008 * speed * (0.55 + depth)) % 1 * height + cos(
                sweep * 0.76
            ) * 4 * z
            dx, dy = (px - width / 2) / scale, (py - height * 0.41) / scale
            fade = max(0.06, min(1, (dx * dx + dy * dy * 0.60 - 0.42) * 0.95))
            fade *= max(0, min(1, px / 16, (width - px) / 16, py / 26, (height - py) / 24))
            for r in avoid:
                distance = max(r.left() - px, px - r.right(), r.top() - py, py - r.bottom())
                fade *= max(0, min(1, (distance - 4) / 25))
            if fade < 0.025:
                continue
            alpha = (
                fade * (0.79 + 0.21 * sin(phase * 3 + seconds * (0.58 + z * 0.44))) * light * gain
            )
            if z < 0.51:
                d = (0.74 + z * 1.46) * size
                painter.fillRect(
                    QRectF(px - d / 2, py - d / 2, d, d), _color(self._pollen_inks[color], alpha)
                )
            else:
                soft = z > 0.955
                d = (21 if soft else 6 + depth * 8) * size
                painter.setOpacity(min(1, alpha * (0.68 if soft else 0.97)))
                painter.drawPixmap(
                    QRectF(px - d / 2, py - d / 2, d, d),
                    self._sprites[color][soft],
                    QRectF(0, 0, 40, 40),
                )
                painter.setOpacity(1)

    def transition_cloud(self):
        """Берём проекцию со снимка страницы. В полёте у частиц нет рёбер."""
        groups = [[] for _ in _INKS]
        width, height = self.width(), self.height()
        radius = min(width * 0.31, max(width * 0.17, height * 0.25))
        for index, point in enumerate(self._cloud_points):
            u, v = self._plant.bloom[index]
            x, y = width * 0.51 + radius * u, height * 0.42 + radius * v
            ink = self._plant.vertices[index * _CLOUD_STEP][3]
            groups[ink].append((x, y, point.x() - x, point.y() - y))
        return [(QPen(QColor(ink), 1.65), dots) for ink, dots in zip(_INKS, groups, strict=True)]

    def _draw_plant(self, painter, area, width, height):
        plant = self._plant
        t = self._elapsed
        yaw = (
            0.18
            + t * 0.13
            + ((self._reported_angle if self._reported_angle is not None else 90) - 90) * 0.003
        )
        tilt = 0.105 + 0.04 * sin(t * 0.47)
        cs, sn, ct, st = cos(yaw), sin(yaw), cos(tilt), sin(tilt)
        light = self._light
        phase = t * 1.17
        breath = 0.012 * sin(phase)
        # Одна проекция координат на кадр для граней, нитей, точек и подсветки.
        coords = []
        left = top = 10
        right = bottom = -10
        for x, y, z, ink, flex, offset in plant.vertices:
            wave = flex * sin(phase + offset)
            x += 0.018 * wave
            z += 0.023 * wave
            y += breath * flex + 0.007 * wave
            vz = z * cs - x * sn
            depth = y * st + vz * ct
            k = 1 / (1 - 0.091 * depth)
            px = (x * cs + z * sn) * k
            py = (vz * st - y * ct) * k
            if px < left:
                left = px
            if px > right:
                right = px
            if py < top:
                top = py
            if py > bottom:
                bottom = py
            coords.append((px, py, ink))

        if width >= 790:
            # Не перекрывать подписи каналов, даже когда цветок поворачивается боком.
            occupied = width * 0.04 + max(212, width * 0.24) + 12
            limit = min(width * 0.412, width - occupied * 2)
        else:
            limit = width * 0.84
        scale = min(limit / (right - left), area.height() * 0.835 / (bottom - top))
        cx = area.center().x() - scale * (left + right) * 0.5
        cy = area.center().y() - scale * (top + bottom) * 0.5
        projected = []
        dots = [[] for _ in _INKS]
        pulse = self._pulse
        flash = []
        wave_height = top + pulse * (bottom - top)
        for px, py, ink in coords:
            x, y = cx + scale * px, cy + scale * py
            point = QPointF(x, y)
            projected.append(point)
            dots[ink].append(point)
            if pulse and abs(py - wave_height) < 0.09:
                flash.append(point)
        self._cloud_points = projected[::_CLOUD_STEP]
        painter.setPen(Qt.PenStyle.NoPen)
        for inner, indices in plant.sheets:
            painter.setBrush(_color("#ffbd64" if inner else "#fc6940", (0.063 if inner else 0.092)))
            painter.drawPolygon(QPolygonF([projected[i] for i in indices]))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pens = [
            QPen(_color(ink, 0.45 if light else 0.34), max(0.51, scale * 0.0036)) for ink in _INKS
        ]
        for ink, indices in plant.strands:
            painter.setPen(pens[ink])
            painter.drawPolyline(QPolygonF([projected[i] for i in indices]))
        for i, group in enumerate(dots):
            size = 1.8 if i == 11 else max(0.86, scale * 0.0065)
            painter.setPen(QPen(_color(_INKS[i], 0.87 if light else 0.66), size))
            painter.drawPoints(QPolygonF(group))
        if flash:
            painter.setPen(QPen(_color("#f7ffcc", 0.9), max(1.5, scale * 0.014)))
            painter.drawPoints(QPolygonF(flash))
        center = projected[-6]
        if light or pulse:
            r = scale * (0.4 + 0.2 * pulse)
            glow = QRadialGradient(center, r)
            glow.setColorAt(0, _color("#ffcc77", (0.23 if light else 0) + pulse * 0.18))
            glow.setColorAt(1, _color("#ff961e", 0))
            painter.fillRect(QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r), glow)

        return center, projected[plant.stem_anchor]

    def _draw_connections(self, painter, anchors):
        """Выноски от сердцевины и стебля к верхним границам каналов."""
        painter.save()
        for index, (channel, point) in enumerate(zip(self.channels, anchors, strict=True)):
            box = QRectF(channel.geometry())
            side = -1 if index == 0 else 1
            y = box.top() + 0.5
            if self.wide:
                x = box.right() if index == 0 else box.left()
                run = min(abs(y - point.y()), abs(x - point.x()) * 0.60)
                bend = point.x() + 0.34 * (x - point.x())
                path = [
                    point,
                    QPointF(bend, point.y()),
                    QPointF(bend + side * run, y),
                    QPointF(x, y),
                ]
            else:
                # При вертикальной компоновке ведём линии по внешним полям.
                x = box.left() if index == 0 else box.right()
                rail = x + side * self._margin * 0.5
                run = min(abs(rail - point.x()) * 0.35, self._field.height() * 0.18)
                path = [
                    point,
                    QPointF(rail - side * run, point.y()),
                    QPointF(rail, point.y() + run),
                    QPointF(rail, y),
                    QPointF(x, y),
                ]
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_color(self.accent, 0.64), 1))
            painter.drawPolyline(QPolygonF(path))
            painter.setBrush(QColor("#0c2825"))
            painter.drawEllipse(point, 5, 5)
            painter.setBrush(QColor(self.accent))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(point, 2, 2)
        painter.restore()

    def _draw_angle(self, painter):
        angle = self.servo_angle.value()
        if "servo" not in self._pending and (
            not self._angle_edited or angle == self._reported_angle
        ):
            return
        radius = min(
            self._field.height() * 0.36,
            self._field.width() * 0.20 if self.wide else self._field.width() * 0.43,
        )
        center = self._field.center() + QPointF(0, self._field.height() * 0.08)
        arc = QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius)
        painter.setPen(QPen(_color("#dfebff", 0.46), 1.4))
        painter.drawArc(arc, 180 * 16, -180 * 16)
        painter.setPen(QPen(QColor(self.accent), 1.6))
        painter.drawArc(arc, 180 * 16, -angle * 16)
        a = pi * angle / 180
        painter.setBrush(QColor(self.accent))
        painter.drawEllipse(center - QPointF(radius * cos(a), radius * sin(a)), 3.5, 3.5)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        gradient = QRadialGradient(
            self.width() * 0.5, self._field.center().y() * 0.82, self.width() * 0.59
        )
        gradient.setColorAt(0, QColor("#153541" if self._night else "#194839"))
        gradient.setColorAt(1, QColor("#05151e" if self._night else "#061a18"))
        painter.fillRect(self.rect(), gradient)
        painter.setPen(QPen(_color("#edf6e7", 0.29), 1))
        painter.drawLine(
            self._margin, self._separator, self.width() - self._margin, self._separator
        )
        dot = self.accent if self._available else "#9dafaa"
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffc185" if self._pending else dot))
        painter.drawEllipse(self._connection_dot, 3.3, 3.3)
        if self.wide and not self._field.intersects(QRectF(event.rect())):
            return
        painter.save()
        painter.translate(self._field.topLeft())
        self._draw_pollen(painter, self._elapsed, self._field.height() * 0.4)
        painter.restore()
        painter.save()
        anchors = self._draw_plant(painter, self._field, self.width(), self.height())
        painter.restore()
        self._draw_connections(painter, anchors)
        self._draw_angle(painter)
