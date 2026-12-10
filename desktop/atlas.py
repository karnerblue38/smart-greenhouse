"""Ботанический атлас с интерактивными выносками и анимацией принятого измерения."""

from math import ceil

from PyQt6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QTextLayout,
    QTextOption,
)
from PyQt6.QtWidgets import QAbstractButton, QLabel, QPushButton, QSizePolicy, QWidget

from desktop.nature import NatureScene, sensor_orbit
from desktop.presentation import SensorView
from desktop.style import UI_FONTS

_ROLE = QPalette.ColorRole

_SERIF = ["Times New Roman", "Liberation Serif", "DejaVu Serif"]
_MONO = ["Menlo", "SF Mono", "Consolas", "DejaVu Sans Mono"]


def scene_color(widget, role):
    plate = widget
    while not isinstance(plate, AtlasPlate):
        plate = plate.parentWidget()
    if role == _ROLE.Accent:
        return QColor("#c0f2e4" if plate._night else "#d7ff9d")
    return QColor("#f1f1dc" if role == _ROLE.PlaceholderText else "#fffdf3")


class _AtlasText(QLabel):
    """Переносит даже длинный код ошибки без пробелов, сохраняя исходный текст для Qt."""

    changed = pyqtSignal()

    def __init__(self, parent, name, text="", role=_ROLE.Text):
        super().__init__(text, parent)
        self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.ink = role
        self.typeface = QFont()
        self._style_key = None
        self.set_type(12)
        self._cache = None

    def setText(self, text):
        if text != self.text():
            super().setText(text)
            self._cache = None
            self.changed.emit()

    def set_type(self, pixels, families=UI_FONTS, weight=500, italic=False, tracking=0):
        style_key = (pixels, families, weight, italic, tracking)
        if self._style_key == style_key:
            return
        self._style_key = style_key
        font = QFont()
        font.setFamilies(families)
        font.setPixelSize(int(pixels))
        font.setWeight(QFont.Weight(weight))
        font.setItalic(italic)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, tracking)
        self.typeface = font
        self._cache = None

    def natural_width(self):
        metrics = QFontMetricsF(self.typeface)
        return (
            ceil(
                max(
                    (metrics.horizontalAdvance(line) for line in self.text().splitlines()),
                    default=0,
                )
            )
            + 3
        )

    def _lines(self, width):
        width = max(1, width)
        if self._cache and self._cache[0] == width:
            return self._cache[1:]
        text = self.text()
        # QTextLayout обрабатывает перенос внутри строки, U+2028 задаёт явный перенос.
        layout = QTextLayout(text.replace("\n", "\u2028"), self.typeface)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        height = 0.0
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        self._cache = (width, layout, ceil(height) if text else 0)
        return self._cache[1:]

    def fit(self, x, y, width):
        x, y, width = round(x), round(y), max(1, round(width))
        height = self._lines(width)[1]
        self.setGeometry(x, y, width, height)
        return y + height

    def paintEvent(self, event):
        painter = QPainter(self)
        role = self.ink
        if self.property("tone") in {"warning", "error"}:
            role = _ROLE.Accent
        layout = self._lines(self.width())[0]
        painter.setPen(QColor(0, 12, 7, 145))
        layout.draw(painter, QPointF(0, 1))
        painter.setPen(
            QColor("#ffca94")
            if self.property("tone") in {"warning", "error"}
            else scene_color(self, role)
        )
        layout.draw(painter, QPointF(0, 0))


class _Channel(QAbstractButton):
    def __init__(self, plate, code, name, unit):
        super().__init__(plate)
        self.plate = plate
        self.setObjectName("atlasTrack")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setAccessibleName(name)
        self.channel = _AtlasText(self, "atlasChannel", code, _ROLE.PlaceholderText)
        self.name = _AtlasText(self, "atlasName", name)
        self.value = _AtlasText(self, "atlasValue", "—")
        self.unit = _AtlasText(self, "atlasUnit", unit, _ROLE.PlaceholderText)
        self.status = _AtlasText(self, "atlasStatus", role=_ROLE.PlaceholderText)
        self.detail = _AtlasText(self, "atlasDetail", role=_ROLE.PlaceholderText)

        self.previous = _AtlasText(self, "atlasPrevious", role=_ROLE.PlaceholderText)
        for item in (self.channel, self.detail, self.previous):
            item.hide()
        self.previous.set_type(14, _MONO, 400)
        self._old_unit = ""

    def remember_value(self):
        self._old_unit = self.unit.text()
        value = self.value.text()
        self.previous.setText(f"Было {value} {self._old_unit}" if value != "—" else "")

    def show_view(self, view: SensorView):
        if view.value == "N/A":
            self.previous.setText("")
        self.value.setText("—" if view.value == "N/A" else view.value)
        self.unit.setText("/ 1023" if view.unit == "код АЦП / 1023" else view.unit)
        self.status.setText(view.status)
        self.status.setProperty("tone", view.tone)
        self.detail.setText(view.detail.removeprefix("Измерено в "))
        self.setAccessibleDescription(
            f"{self.value.text()} {self.unit.text()}. {view.status}. {view.detail}"
        )
        self.setToolTip(f"{view.status}\n{view.detail}")
        self.plate.queue_layout()

    def set_active(self, active):
        self.setChecked(active)
        self.value.ink = _ROLE.Accent if active and self.plate.focus_index >= 0 else _ROLE.Text
        self.channel.ink = _ROLE.Accent if active else _ROLE.PlaceholderText
        self.plate.queue_layout()
        self.value.update()
        self.channel.update()
        self.update()

    def arrange(self, x, y, width, index):
        compact = self.plate.width() < 610
        titles = (
            ("Температура", "Влажность", "Свет")
            if compact
            else ("Температура", "Влажность воздуха", "Освещённость")
        )
        self.name.setText(titles[index])
        self.name.set_type(
            min(19, max(12, round(width * 0.129 if compact else width * 0.065))), weight=500
        )
        while self.name.natural_width() > width - (0 if compact else (46 if width >= 214 else 24)):
            size = self.name.typeface.pixelSize()
            if size <= 11:
                break
            self.name.set_type(size - 1)
        inset = 22 if not compact and width >= 214 else 0
        cy = self.name.fit(inset, 12, width - inset if compact else width - inset - 21) + 5
        size = min(68, max(28, round(width * 0.21 if not compact else width * 0.32)))
        self.unit.set_type(max(12, round(size * 0.43)), weight=400)
        for px in range(size, 13, -1):
            self.value.set_type(px, weight=500, tracking=-px * 0.045)
            if self.value.natural_width() + self.unit.natural_width() + 3 <= width:
                break
        value_width = min(width, self.value.natural_width())
        end = self.value.fit(0, cy, value_width)
        u = self.unit.natural_width()
        if value_width + u + 3 <= width:
            offset = (
                QFontMetricsF(self.value.typeface).ascent()
                - QFontMetricsF(self.unit.typeface).ascent()
            )
            end = max(end, self.unit.fit(value_width + 3, cy + offset, u))
        else:
            end = self.unit.fit(0, end, width)
        show = self.plate.has_reading and self.status.property("tone") != "ok"
        self.status.setVisible(show)
        if show:
            self.status.set_type(12 if compact else 14, weight=500)
            end = self.status.fit(0, end + 1, width)
        self.setGeometry(x, y, width, end + 4)
        return end + 4

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.plate.focus_index == self.plate.cards.index(self) or self.underMouse()
        ink = scene_color(self, _ROLE.Accent if active else _ROLE.Text)
        if not active:
            ink.setAlpha(154)
        p.setPen(QPen(ink, 1))
        p.drawLine(0, 1, self.width(), 1)
        if self.plate.width() >= 610:
            if self.name.x():
                p.save()
                p.translate(8, 12 + self.name.height() / 2)
                if self is self.plate.cards[0]:
                    p.drawRoundedRect(QRectF(-2, -7, 4, 10), 2, 2)
                    p.drawEllipse(QPointF(0, 4), 3, 3)
                elif self is self.plate.cards[1]:
                    drop = QPainterPath(QPointF(0, -7))
                    drop.cubicTo(0, -4, -5, 0, -5, 2)
                    drop.cubicTo(-5, 9, 5, 9, 5, 2)
                    drop.cubicTo(5, 0, 0, -4, 0, -7)
                    p.drawPath(drop)
                else:
                    p.drawEllipse(QPointF(0, 0), 3, 3)
                    for _ in range(8):
                        p.drawLine(0, 5, 0, 7)
                        p.rotate(45)
                p.restore()
            x = self.width() - 14
            p.drawLine(x, 26, x + 9, 17)
            p.drawLine(x + 1, 17, x + 9, 17)
            p.drawLine(x + 9, 25, x + 9, 17)
        if self.hasFocus():
            p.setPen(QPen(ink, 1, Qt.PenStyle.DotLine))
            p.drawRect(self.rect().adjusted(1, 1, -2, -2))


class _Marker(QAbstractButton):
    def __init__(self, parent, index):
        super().__init__(parent)
        self.index = index
        self.setFixedSize(46, 46)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(parent.cards[index].accessibleName() + " · подробнее")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(23, 23)
        selected = self.parentWidget().focus_index == self.index
        bright = selected or self.hasFocus() or self.underMouse()
        accent = scene_color(self, _ROLE.Accent)
        p.setPen(QPen(accent if bright else QColor(255, 255, 255, 150), 1))
        p.drawEllipse(QPointF(), 21, 21)
        p.setBrush(accent if bright else QColor(4, 31, 29, 153))
        p.setPen(QPen(accent if bright else QColor("#f5f5e5"), 1))
        p.drawEllipse(QPointF(), 16, 16)
        p.setPen(QPen(QColor("#142a25") if bright else QColor("#fffff0"), 1.65))
        if selected:
            p.rotate(45)
        p.drawLine(-6, 0, 6, 0)
        p.drawLine(0, -6, 0, 6)


class _Focus(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.title = _AtlasText(self, "sensorTitle")
        self.reading = _AtlasText(self, "current")
        self.delta = _AtlasText(self, "hourChange", role=_ROLE.Accent)
        self.limits = _AtlasText(self, "limits")
        self.dismiss = QPushButton("×", self)
        self.dismiss.setAccessibleName("Снять фокус")
        self.dismiss.clicked.connect(parent.clear_focus)
        self.more = QPushButton("За сутки  ↗", self)
        self.more.clicked.connect(parent.history_requested)
        for btn in (self.more, self.dismiss):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton {background:transparent;border:0;color:#dcffc0;"
                "font-size:15px;padding:0} QPushButton:hover,QPushButton:focus"
                "{background:#335147;border-radius:8px}"
            )
        self.hide()

    def arrange(self, x, y, width, compact):
        plate = self.parentWidget()
        i = plate.focus_index
        card = plate.cards[i]
        self.title.setText(
            ("Температура", "Влажность", "Освещение")[i] + " · " + ("DHT11" if i < 2 else "MCP3008")
        )
        self.title.set_type(13 if compact else 14, _MONO, 400)
        self.reading.setText(card.value.text() + " " + card.unit.text())
        self.limits.set_type(13 if compact else 15)
        self.delta.set_type(13 if compact else 14)
        self.title.fit(15, 15, width - 53)
        self.dismiss.setGeometry(width - 42, 6, 34, 34)
        self.reading.set_type(26 if compact else 39, tracking=-1)
        avail = width - 30
        while self.reading.natural_width() > avail and self.reading.typeface.pixelSize() > 15:
            self.reading.set_type(self.reading.typeface.pixelSize() - 1)
        end = self.reading.fit(15, 39, avail)
        end = self.delta.fit(15, end + 4, avail)
        end = self.limits.fit(15, end + 6, avail)
        self.more.setEnabled(plate.has_reading)
        self.more.setGeometry(9, end + 3, 103, 31)
        self.setGeometry(x, y, width, end + 42)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(7, 28, 46, 243) if self.parentWidget()._night else QColor(9, 42, 35, 239))
        p.setPen(QPen(QColor(231, 248, 235, 88), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 17, 17)


class AtlasPlate(QWidget):
    metric_selected = pyqtSignal(int)
    focus_changed = pyqtSignal(int)
    history_requested = pyqtSignal()
    sample_progress = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("atlasPlate")
        self.setAccessibleName("Атлас микроклимата")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.has_reading = False
        self._night = False
        self._index = 0
        self.scene = NatureScene()
        self._images = self.scene.images
        self.focus_index = -1
        self._anchor = -1
        self.zoom = 0.0
        self.focus_anim = QVariantAnimation(self)
        self.focus_anim.setDuration(520)
        self.focus_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.focus_anim.valueChanged.connect(self._zoom_frame)
        self._motion_allowed = True
        self._transitioning = False
        self._elapsed = QElapsedTimer()
        self._elapsed_ms = 0
        self._wind = QTimer(self)
        self._wind.setInterval(33)
        self._wind.timeout.connect(self.update)
        self.pause = QPushButton(self)
        self.pause.setObjectName("pauseMotion")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(self._sync_motion)
        self.set_night(False)
        self._sync_motion()
        self._sweep = 1.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(950)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.valueChanged.connect(self._set_sweep)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._arrange)
        self._arranging = False
        self.heading = _AtlasText(self, "atlasHeading", "Атлас")
        self.subtitle = _AtlasText(self, "atlasSubtitle", "микроклимата")
        self.device_caption = _AtlasText(self, "atlasDevice", role=_ROLE.PlaceholderText)
        self.species = _AtlasText(self, "atlasSpecies", "Tropaeolum majus")
        self.legend = _AtlasText(self, "atlasLegend", "Настурция большая", _ROLE.PlaceholderText)
        self.device_caption.changed.connect(self.queue_layout)
        self.cards = [
            _Channel(self, "DHT11 · T", "Температура воздуха", "°C"),
            _Channel(self, "DHT11 · RH", "Влажность воздуха", "%"),
            _Channel(self, "MCP3008", "Освещение", "/ 1023"),
        ]
        for index, card in enumerate(self.cards):
            card.clicked.connect(lambda checked=False, i=index: self._choose(i))
        self.markers = [_Marker(self, i) for i in range(3)]
        for i, m in enumerate(self.markers):
            m.clicked.connect(lambda checked=False, index=i: self._choose(index))
        self.focus_box = _Focus(self)
        self.set_metric(0)
        self._arrange()

    def queue_layout(self):
        if not self._timer.isActive():
            self._timer.start(0)

    def _zoom_frame(self, value):
        if value < 0.0:
            self._anchor = self.focus_index
        self.zoom = abs(value)
        self.update()

    def _choose(self, index):
        if self.focus_index == index:
            self.clear_focus()
            return
        self.focus_index = index
        self.set_metric(index)
        self.metric_selected.emit(4 if index == 2 and self.cards[2].unit.text() == "лк" else index)
        self.set_stats("Загрузка…", "")
        self._focus_changed()

    def clear_focus(self):
        if self.focus_index >= 0:
            self.focus_index = -1
            self._focus_changed()

    def set_stats(self, delta, limits):
        self.focus_box.delta.setText(delta)
        self.focus_box.limits.setText(limits)
        self.queue_layout()

    def _focus_changed(self):
        opened = self.focus_index >= 0
        self.focus_box.setVisible(opened)
        for i, c in enumerate(self.cards):
            c.value.ink = _ROLE.Accent if i == self.focus_index else _ROLE.Text
            c.value.update()
        self.focus_anim.stop()
        if self._wind.isActive():
            # Смена объекта проходит через общий план, без скачка камеры.
            changing = opened and self._anchor != self.focus_index and self.zoom > 0
            if opened and not changing:
                self._anchor = self.focus_index
            self.focus_anim.setStartValue(self.zoom)
            self.focus_anim.setEndValue(-1.0 if changing else float(opened))
            self.focus_anim.start()
        else:
            self._anchor = self.focus_index
            self.zoom = float(opened)
        self._arrange()
        self.focus_changed.emit(self.focus_index)

    def set_metric(self, index):
        if index < 0:
            return
        self._index = min(index, 2)
        for i, card in enumerate(self.cards):
            card.set_active(i == self._index)
        self.update()

    def set_has_reading(self, enabled):
        if self.has_reading != enabled:
            self.has_reading = enabled
            if not enabled:
                self.stop_animation()
                for card in self.cards:
                    card.value.setText("—")
            self._arrange()

    def set_night(self, night):
        if self._images and self._night == night:
            return
        self._night = night
        self.scene.set_night(night)
        self._images = self.scene.images
        self.update()

    def set_transitioning(self, active):
        self._transitioning = active
        self._sync_motion()

    def set_motion_allowed(self, allowed):
        self._motion_allowed = allowed
        self.pause.setEnabled(allowed)
        self._sync_motion()

    def _sync_motion(self):
        paused = self.pause.isChecked()
        self.pause.setText("▶" if paused else "Ⅱ")
        action = "Продолжить анимацию" if paused else "Приостановить анимацию"
        self.pause.setAccessibleName(action)
        self.pause.setToolTip(action if self._motion_allowed else "Уменьшение движения")
        if paused or not self._motion_allowed:
            self.focus_anim.stop()
            self._anchor = self.focus_index
            self.zoom = float(self.focus_index >= 0)
            self.update()
        if self.isVisible() and self._motion_allowed and not paused and not self._transitioning:
            if not self._wind.isActive():
                self._elapsed.start()
                self._wind.start()
        elif self._wind.isActive():
            self._elapsed_ms += self._elapsed.elapsed()
            self._wind.stop()
            self.stop_animation()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_motion()

    def hideEvent(self, event):
        self._sync_motion()
        super().hideEvent(event)

    def _set_sweep(self, value):
        self._sweep = value
        self.sample_progress.emit(value)
        self.update()

    def play_sample(self):
        if self.has_reading and self._wind.isActive():
            self._animation.stop()
            self._animation.start()

    def stop_animation(self):
        self._animation.stop()
        self._set_sweep(1.0)

    def minimumSizeHint(self):
        return QSize(180, self.minimumHeight())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self):
        if self._arranging:
            return
        self._arranging = True
        try:
            self._position_contents()
        finally:
            self._arranging = False

    def _position_contents(self):
        w = self.width()
        small = w < 610
        pad = round(w * 0.04)
        gap = round(w * (0.023 if small else 0.046))
        width = (w - 2 * pad - gap * 2) // 3
        height = max(
            card.arrange(pad + i * (width + gap), 0, width, i) for i, card in enumerate(self.cards)
        )
        self.setMinimumHeight((490 if small else 400) + height)
        h = max(self.height(), self.minimumHeight())
        self.card_top = h - height - (10 if small else 17)
        self.orbit = sensor_orbit(w, h, self.card_top)
        for marker, point in zip(self.markers, self.orbit[2], strict=True):
            marker.move(
                round(point.x() - marker.width() / 2), round(point.y() - marker.height() / 2)
            )
        for card in self.cards:
            card.move(card.x(), self.card_top)
        top = 118 if small else max(90, round(h * 0.19))
        size = min(100, max(44, round(w * 0.077)))
        self.heading.set_type(size, weight=700, tracking=-size * 0.055)
        self.subtitle.set_type(round(size * 0.73), _SERIF, 400, True, -size * 0.035)
        self.species.set_type(17, _SERIF, 400, True)
        self.device_caption.set_type(12 if small else 13, _MONO, 400)
        self.device_caption.ink = _ROLE.Accent
        self.legend.hide()
        for item in (self.heading, self.subtitle, self.device_caption):
            item.setVisible(self.focus_index < 0)
        self.species.setVisible(not small and self.focus_index < 0)
        bottom = self.device_caption.fit(pad, top, w - 2 * pad)
        bottom = self.heading.fit(pad, bottom + 6, w - 2 * pad)
        bottom = self.subtitle.fit(pad, bottom - size * 0.14, w - 2 * pad)
        self.species.fit(pad, bottom + 12, w - 2 * pad)
        if self.focus_index >= 0:
            self.focus_box.arrange(
                pad, top, w - 2 * pad if small else max(238, round(w * 0.31)), small
            )
        self.update()

    @property
    def seconds(self):
        return (self._elapsed_ms + (self._elapsed.elapsed() if self._wind.isActive() else 0)) / 1000

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.scene.paint(
            painter,
            QRectF(self.rect()),
            self.seconds,
            self._anchor,
            self.zoom,
            self._sweep,
            self.orbit,
        )
        painter.end()
