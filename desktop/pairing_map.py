"""Карта локальной сети. Ход анимации не управляет результатом сопряжения."""

from math import ceil, cos, degrees, pi, sin, tau
from time import monotonic

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF, QRadialGradient
from PyQt6.QtWidgets import QSizePolicy, QWidget

from desktop.style import UI_FONTS

_MINT = "#9dfacc"
_GOLD = "#ffc480"
_WEAVE = 1.05
_FOLD = 1.65
_APPEAR = 0.94
_DESCRIPTIONS = {
    "idle": "Этот компьютер",
    "search": "Поиск теплицы в локальной сети",
    "found": "В локальной сети обнаружена Raspberry Pi",
    "owner": "Ожидание подтверждения владения Raspberry Pi",
    "linking": "Выполняется сопряжение с Raspberry Pi",
    "success": "Связь с теплицей подтверждена",
    "active": "Теплица сопряжена с этим компьютером",
    "error": "Сопряжение не завершено",
}


def _clamp(value):
    return max(0.0, min(1.0, value))


def _ease(value, start=0, end=1):
    u = _clamp((value - start) / (end - start))
    return u * u * (3 - 2 * u)


def _mix(a, b, u):
    return a + (b - a) * u


def _ink(color, alpha):
    result = QColor(color)
    result.setAlphaF(_clamp(alpha))
    return result


def _stroke(painter, points, color, width, alpha=1):
    if alpha <= 0:
        return
    pen = QPen(_ink(color, alpha), width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(QPolygonF(points))


def _circle(painter, x, y, radius, color, alpha=1, stroke=0):
    if radius <= 0 or alpha <= 0:
        return
    ink = _ink(color, alpha)
    painter.setPen(QPen(ink, stroke) if stroke else Qt.PenStyle.NoPen)
    painter.setBrush(Qt.BrushStyle.NoBrush if stroke else ink)
    painter.drawEllipse(QPointF(x, y), radius, radius)


def _glow(painter, x, y, radius, color, alpha):
    if alpha <= 0 or radius <= 0:
        return
    gradient = QRadialGradient(x, y, radius)
    gradient.setColorAt(0, _ink(color, alpha))
    gradient.setColorAt(0.36, _ink(color, alpha / 3))
    gradient.setColorAt(1, _ink(color, 0))
    painter.fillRect(QRectF(x - radius, y - radius, radius * 2, radius * 2), gradient)


class PairingMap(QWidget):
    """Две точки, пульс поиска и переход переплетённых линий в знак подтверждения."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pairingMap")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(175)
        self.setMaximumHeight(240)
        self.stage = "idle"
        self.device_id = ""
        self.setAccessibleName(_DESCRIPTIONS[self.stage])
        self._motion = True
        self._elapsed = 0.0
        self._last_frame = 0.0
        self._search_age = 0.0
        self._weave_age = 0.0
        self._backdrop = QPixmap()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)

    def sizeHint(self):
        return QSize(540, 220)

    def set_stage(self, stage: str, device_id: str = ""):
        if stage not in _DESCRIPTIONS:
            raise ValueError(f"Неизвестный этап сопряжения: {stage}")
        self.device_id = device_id
        self.setAccessibleName(_DESCRIPTIONS[stage])
        self.setAccessibleDescription(device_id)
        if stage != self.stage:
            # При мгновенном ответе API продолжаем ту же волну с текущей фазы.
            self._weave_age = self._elapsed if self.stage == "linking" else 0.0
            self._search_age = self._elapsed if self.stage == "search" else 0.0
            new_discovery = stage == "found" and self.stage in {"search", "idle"}
            self.stage = stage
            self._elapsed = _APPEAR if stage == "found" and not new_discovery else 0.0
            self._last_frame = monotonic()
        self._sync_timer()
        self.update()

    def set_motion_allowed(self, enabled: bool):
        self._motion = bool(enabled)
        self._sync_timer()
        self.update()

    def success_delay_ms(self):
        """Оставляем галочку на экране ещё на полсекунды после сворачивания линий."""
        return ceil(1000 * max(0, self._duration() - self._elapsed)) + 550

    def _duration(self):
        if self.stage in {"search", "linking"}:
            return float("inf")
        if self.stage == "found":
            return _APPEAR
        if self.stage == "success":
            return max(0, _WEAVE - self._weave_age) + _FOLD
        return 0.0

    def _sync_timer(self):
        duration = self._duration()
        if not self._motion:
            if self.stage in {"found", "success"}:
                self._elapsed = duration
            elif self.stage == "linking":
                self._elapsed = _WEAVE
        if not self._motion or not self.isVisible() or self._elapsed >= duration:
            self.timer.stop()
        elif not self.timer.isActive():
            self._last_frame = monotonic()
            self.timer.start()

    def _tick(self):
        now = monotonic()
        self._elapsed += min(0.09, now - self._last_frame)
        self._last_frame = now
        if self._elapsed >= self._duration():
            self.timer.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _make_backdrop(self, dpr):
        w, h = self.width(), self.height()
        self._backdrop = QPixmap(ceil(w * dpr), ceil(h * dpr))
        self._backdrop.setDevicePixelRatio(dpr)
        self._backdrop.fill(QColor("#091a15"))
        p = QPainter(self._backdrop)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(w / 2, h * 0.435)
        p.save()
        p.scale(w * 0.54, h * 0.61)
        glow = QRadialGradient(0, 0, 1)
        glow.setColorAt(0, QColor("#16382d"))
        glow.setColorAt(1, QColor("#091a15"))
        p.fillRect(QRectF(-1, -1, 2, 2), glow)
        p.restore()
        dot = _ink("#a6e5c2", 0.18)
        for i in range(-ceil(w / 40), ceil(w / 40) + 1):
            for j in range(-ceil(h / 40), ceil(h / 30) + 1):
                x, y = i * 20, j * 20
                p.fillRect(QRectF(x - 0.65, y - 0.65, 1.3, 1.3), dot)
                if i % 4 == 0 and j % 4 == 0:
                    p.fillRect(QRectF(x - 3, y - 0.5, 6, 1), dot)
                    p.fillRect(QRectF(x - 0.5, y - 3, 1, 6), dot)
        for side in (-1, 1):
            p.save()
            p.translate(side * w * 0.58, side * 125)
            p.rotate(degrees(-0.42))
            for i in range(17):
                contour = []
                for k in range(191):
                    a = tau * k / 190
                    radius = (32 + i * 7) * (
                        1 + 0.14 * cos(3 * a + 0.36) + 0.06 * sin(5 * a + i * 0.07)
                    )
                    contour.append(QPointF(cos(a) * radius * 1.36, sin(a) * radius))
                _stroke(p, contour, "#86d3ad", 0.85, 0.12 - i * 0.004)
            p.restore()
        p.end()

    def _node(self, painter, x, color, alpha, fade, title, subtitle):
        if alpha <= 0:
            return
        scale = alpha * (1 - 0.68 * fade)
        _glow(painter, x, 0, 54 * scale, color, 0.22 * scale)
        _circle(painter, x, 0, 21 * scale, color, 0.30 * scale, 1)
        _circle(painter, x, 0, 14 * scale, color, 0.77 * scale, 1.2)
        _circle(painter, x, 0, 8 * scale, color, alpha)
        _circle(painter, -1.7 * scale + x, -2 * scale, 3.4 * scale, "#fffef1", 0.65 * alpha)
        opacity = alpha * (1 - _ease(fade * 2.8))
        if opacity <= 0:
            return
        narrow = self.width() < 430
        available = max(1, int(min(self.width() * 0.45, self.width() - abs(x) * 2 - 12)))
        for text, baseline, mono in ((title, 49, False), (subtitle, 69, True)):
            font = QFont()
            if mono:
                font.setFamilies(["Menlo", "Consolas", "DejaVu Sans Mono"])
                font.setPixelSize(11 if narrow else 13)
            else:
                font.setFamilies(UI_FONTS)
                font.setPixelSize(15 if narrow else 18)
                font.setWeight(QFont.Weight.Medium)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            display = metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, available)
            painter.setPen(_ink(color if mono else "#f3f7ec", opacity * (0.85 if mono else 1)))
            painter.drawText(QPointF(x - metrics.horizontalAdvance(display) / 2, baseline), display)

    def _radar(self, painter, x, opacity, age):
        scan = min(92, self.height() * 0.42, self.width() * 0.31)
        for i in range(1, 4):
            _circle(painter, x, 0, i * scan / 3, _MINT, 0.14 * opacity, 0.8)
        for i in range(72):
            angle = i * tau / 72
            direction = QPointF(cos(angle), sin(angle))
            start = QPointF(x, 0) + direction * scan
            _stroke(
                painter,
                [start, start + direction * (3 if i % 6 else 7)],
                _MINT,
                0.9,
                0.35 * opacity,
            )
        for i in range(3):
            u = (age * 0.56 + i / 3) % 1
            _circle(
                painter, x, 0, u * scan * 1.95, _MINT, 0.62 * sin(pi * u) * (1 - u) * opacity, 1.4
            )

    @staticmethod
    def _dotted(painter, start, end, alpha):
        if alpha <= 0 or end <= start:
            return
        pen = QPen(_ink(_MINT, 0.6 * alpha), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setDashPattern([2 / 1.4, 7 / 1.4])
        painter.setPen(pen)
        painter.drawLine(QPointF(start, 0), QPointF(end, 0))

    def _weave(self, painter, span, radius, age, fold, settle, finish):
        if finish >= 1:
            return
        opening = _ease(age, 0.04, 0.97)
        phase = tau * 2 * age / 3.5 + fold * 3.3
        amp = min(42, self.width() * 0.063)
        samples = 128
        curve = []
        for i in range(samples + 1):
            u = i / samples
            x = _mix(span * (2 * u - 1), -radius * cos(pi * u), settle)
            curve.append((x, sin(pi * u), u * 3.6 * pi - phase))
        for sign, ink in ((1, _MINT), (-1, _GOLD)):
            for j in range(-5, 6):
                opacity = 1 if j == 0 else 0.26 * (1 - settle) * (1 - abs(j) / 8)
                if opacity <= 0:
                    continue
                points = []
                for x, envelope, angle in curve:
                    displacement = opening * (amp * sin(angle + j * 0.095) + j * 1.8)
                    y = sign * envelope * _mix(displacement, radius, settle)
                    points.append(QPointF(x, y))
                _stroke(
                    painter,
                    points,
                    ink,
                    1.9 + 1.4 * settle if j == 0 else 0.85,
                    opacity * (1 - finish),
                )
                if j == 0 and settle < 1:
                    for k in range(3):
                        f = (phase / tau * 0.54 + k / 3) % 1
                        point = points[round((f if sign > 0 else 1 - f) * samples)]
                        alpha = sin(pi * f) * opening * (1 - settle)
                        _glow(painter, point.x(), point.y(), 13, ink, 0.58 * alpha)
                        _circle(painter, point.x(), point.y(), 2.5, ink, alpha)

    @staticmethod
    def _confirmation(painter, radius, fold):
        lock = _ease(fold, 0.48, 0.72)
        check = _ease(fold, 0.62, 0.9)
        wave = _ease(fold, 0.56, 1)
        _glow(painter, 0, 0, radius * 2.3, _MINT, 0.2 * lock)
        _circle(painter, 0, 0, radius + wave * 40, _MINT, 0.48 * sin(pi * wave) * (1 - wave), 1.3)
        _circle(painter, 0, 0, radius, _MINT, 0.09 * lock)
        _circle(painter, 0, 0, radius, _MINT, lock, 3.2)
        if check > 0:
            a, b, c = (
                QPointF(-0.44 * radius, 0),
                QPointF(-0.1 * radius, 0.33 * radius),
                QPointF(0.45 * radius, -0.3 * radius),
            )
            if check < 0.36:
                points = [a, a + (b - a) * (check / 0.36)]
            else:
                points = [a, b, b + (c - b) * ((check - 0.36) / 0.64)]
            _stroke(painter, points, _MINT, 5.2)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if not w or not h:
            return
        dpr = self.devicePixelRatioF()
        if self._backdrop.devicePixelRatio() != dpr or self._backdrop.size() != QSize(
            ceil(w * dpr), ceil(h * dpr)
        ):
            self._make_backdrop(dpr)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.drawPixmap(0, 0, self._backdrop)
        painter.translate(w / 2, h * 0.435)
        span = min(w * 0.263, 170)
        radius = min(57, w * 0.145)
        if self.stage == "active":
            self._confirmation(painter, radius, 1)
            return

        found = 1.0
        settle = finish = fold = 0.0
        pc = -span
        if self.stage == "idle" or (self.stage == "error" and not self.device_id):
            found = 0.0
            pc = 0.0
        elif self.stage in {"search", "found"}:
            searching = self.stage == "search"
            progress = 0 if searching else _clamp(self._elapsed / _APPEAR)
            pc = -span * _ease(progress, 0, 0.66)
            found = _ease(progress, 0.19, 0.68)
            field = 1 - _ease(progress, 0.34, 0.97)
            if field > 0:
                self._radar(painter, pc, field, self._search_age + self._elapsed)
            line = _ease(progress, 0.47, 0.89)
            self._dotted(painter, pc + 22, _mix(pc + 22, span - 22, line), line)
            echo = _ease(progress, 0.24, 0.84)
            _circle(painter, span, 0, echo * 62, _GOLD, sin(pi * echo) * 0.55, 1.3)
        elif self.stage == "owner":
            self._dotted(painter, pc + 22, span - 22, 1)
        elif self.stage in {"linking", "success"}:
            age = self._elapsed
            if self.stage == "success":
                remaining = max(0, _WEAVE - self._weave_age)
                age = self._weave_age + min(self._elapsed, remaining)
                fold = _clamp((self._elapsed - remaining) / _FOLD)
                settle = _ease(fold, 0.05, 0.57)
                finish = _ease(fold, 0.54, 0.84)
            self._weave(painter, span, radius, age, fold, settle, finish)

        self._node(
            painter,
            _mix(pc, -radius, settle),
            _MINT,
            1 - finish,
            settle,
            "Этот ПК",
            "Локальная сеть",
        )
        self._node(
            painter,
            _mix(span, radius, settle),
            _GOLD,
            found * (1 - finish),
            settle,
            "Raspberry Pi",
            self.device_id or "Теплица",
        )
        if fold > 0:
            self._confirmation(painter, radius, fold)
