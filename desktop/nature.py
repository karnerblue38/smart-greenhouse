"""Фотосцена настурции. Фон и цветок имеют независимые планы для дня и ночи."""

from math import atan2, cos, hypot, radians, sin, tau
from pathlib import Path
from random import Random

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
)

_ASSETS = Path(__file__).with_name("assets")
# Доли исходного снимка, до кадрирования в окне.
_FOCUS_TARGETS = ((0.438, 0.32), (0.366, 0.65), (0.805, 0.215))
_WIND_SPEED = 0.68
_SWAY_AMPLITUDE = 0.72


def _clamp(value, low, high):
    return max(low, min(value, high))


def _sway(seconds):
    # Установившийся отклик стебля на три порыва с разными частотами.
    # Модель x'' + 6,1 x' + 32 x = 32 F(t) не зависит от частоты перерисовки.
    t = seconds * _WIND_SPEED
    angle = 0
    for strength, freq, phase in ((0.041, 1.18, 0), (0.022, 1.89, 0.72), (0.009, 2.81, -1.9)):
        spring, damping = 32 - freq * freq, 6.1 * freq
        gain = 32 / hypot(spring, damping)
        angle += strength * gain * sin(t * freq + phase - atan2(damping, spring))
    return _SWAY_AMPLITUDE * (angle * (0.87 + 0.13 * cos(t * 0.46)) + 0.009 * sin(t * 1.89 - 0.7))


def _glow():
    result = QPixmap(36, 36)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    light = QRadialGradient(18, 18, 18)
    light.setColorAt(0, QColor("#fff7b4"))
    light.setColorAt(0.15, QColor(255, 199, 99, 187))
    light.setColorAt(0.44, QColor(233, 157, 58, 56))
    light.setColorAt(1, QColor(255, 176, 72, 0))
    painter.fillRect(result.rect(), light)
    painter.end()
    return result


def _soft_copy(image):
    """План вне фокуса готовится один раз, без фильтра на каждом кадре."""
    return image.scaledToWidth(
        max(1, image.width() // 14), Qt.TransformationMode.SmoothTransformation
    )


def sensor_orbit(width, height, card_top):
    """Общая геометрия шкалы и кнопок в координатах окна, независимо от камеры."""
    if width < 610:
        # Над кнопками оставляем место для панели выбранного датчика.
        angles = (210, 135, 330)
        radius = min(width * 0.254, (card_top - 260) / 2, (card_top - 348) / 1.5)
        x = width * 0.53
        y = _clamp(height * 0.54, 318 + radius / 2, card_top - radius - 10)
    else:
        angles = (228, 132, 330)
        radius = min(width * 0.254, height * 0.312, (card_top - 96) / 2)
        # Левая пара остаётся правее подзаголовка и раскрытой панели.
        left = max(width * 0.38, width * 0.04 + 238) + 26
        x = max(width * 0.54, left - radius * cos(radians(angles[0])))
        y = _clamp(height * 0.474, 82 + radius, card_top - radius - 12)
    center = QPointF(x, y)
    points = tuple(center + QPointF(cos(radians(a)), sin(radians(a))) * radius for a in angles)
    return center, radius, points


class NatureScene:
    def __init__(self):
        self._night = False
        self._branches = [QPixmap(str(_ASSETS / f"eco-{name}.webp")) for name in ("day", "night")]
        sheet = QPixmap(str(_ASSETS / "eco-flowers.webp"))
        half = sheet.width() // 2
        self._flowers = [sheet.copy(x, 0, half, sheet.height()) for x in (0, half)]
        self.images = self._branches + self._flowers
        self._soft = [_soft_copy(image) for image in self._branches]
        self._glow = _glow()
        rand = Random(3247).random
        self._dust = [(rand(), rand(), rand(), rand() * tau) for _ in range(170)]

    def set_night(self, night: bool):
        self._night = bool(night)

    def paint(
        self,
        painter: QPainter,
        rect: QRectF,
        seconds: float,
        focus: int,
        zoom: float,
        progress: float,
        orbit,
        camera: float = 0.0,
    ) -> None:
        """Камера меняет фотосцену, шкала остаётся на месте."""
        rect = QRectF(rect)
        w, h = rect.width(), rect.height()
        if rect.isEmpty():
            return
        mobile = w < 610
        top = 104 if mobile else 0
        ph = max(1, h - top - (62 if mobile else 0))
        bw = max(w, ph * 1672 / 941)
        bh = bw * 941 / 1672
        u, v = _FOCUS_TARGETS[focus] if 0 <= focus < len(_FOCUS_TARGETS) else (0.54, 0.42)
        # Центрируем капли на листе или молодые побеги в свободной части кадра.
        # Смещение интерполируем от общего плана до конечного кадра с учётом обрезки.
        if focus in (1, 2):
            if mobile:
                scale = 1.24 if focus == 1 else 1.48
                dest_x, dest_y = 0.53, 0.54
            elif focus == 1:
                scale, dest_x, dest_y = 1.52, 0.56, 0.49
            else:
                scale, dest_x, dest_y = 2.12, 0.64, 0.40
            end_x = _clamp(dest_x * w - u * bw * scale, w - bw * scale, 0)
            # На узком экране ростки должны оказаться ниже сводки датчика.
            headroom = 95 if mobile and focus == 2 else 0
            end_y = _clamp(dest_y * ph - v * bh * scale, ph - bh * scale, headroom)
            dx = (end_x + 0.54 * (bw * scale - w)) * zoom
            dy = (end_y + 0.42 * (bh * scale - ph)) * zoom
            scale = 1 + (scale - 1) * zoom + 0.24 * camera
            extra_x, extra_y = bw * scale - w, bh * scale - ph
        else:
            scale = 1 + 0.25 * zoom + 0.24 * camera
            extra_x, extra_y = bw * scale - w, bh * scale - ph
            dx = _clamp((0.54 - u) * bw * 0.84 * zoom, -0.46 * extra_x, 0.54 * extra_x)
            dy = _clamp((0.42 - v) * bh * 0.64 * zoom, -0.58 * extra_y, 0.42 * extra_y)
        dx -= 0.039 * w * camera
        dy += 0.022 * h * camera
        frame = QRectF(dx - 0.54 * extra_x, top + dy - 0.42 * extra_y, bw * scale, bh * scale)
        side = 0.308 * frame.width()
        head = QRectF(
            frame.x() + frame.width() * 0.39, frame.y() + frame.height() * 0.124, side, side
        )
        pivot = head.topLeft() + QPointF(side * 0.46, side * 0.98)
        tilt = QTransform()
        tilt.translate(pivot.x(), pivot.y())
        tilt.rotateRadians(_sway(seconds))
        tilt.translate(-pivot.x(), -pivot.y())
        painter.save()
        painter.translate(rect.topLeft())
        area = QRectF(0, 0, w, h)
        painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
        painter.setRenderHints(
            QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing
        )
        alpha = painter.opacity()
        shade = QColor("#05121f" if self._night else "#081e1a")
        painter.fillRect(area, shade)
        backdrop = int(self._night)
        focus_amount = zoom * (1 - camera)
        self._layer(
            painter, frame, backdrop, alpha * (1 - camera), focus_amount if focus == 0 else 0
        )
        if mobile and focus == 2 and zoom:
            painter.setOpacity(alpha * zoom)
            edge = QLinearGradient(0, frame.top(), 0, frame.top() + 56)
            edge.setColorAt(0, shade)
            edge.setColorAt(1, QColor(0, 0, 0, 0))
            painter.fillRect(QRectF(0, frame.top(), w, 56), edge)
        painter.save()
        painter.setTransform(tilt, True)
        self._layer(painter, head, backdrop + 2, alpha * (1 - focus_amount if focus == 2 else 1), 0)
        painter.restore()
        painter.setOpacity(alpha * (1 - camera))
        self._shade(painter, area, shade, mobile)
        if focus >= 0 and focus_amount > 0:
            radius = min(w, h)
            target = frame.topLeft() + QPointF(u * frame.width(), v * frame.height())
            lens = QRadialGradient(tilt.map(target) if focus == 0 else target, radius * 0.55)
            lens.setColorAt(0.27, QColor(0, 0, 0, 0))
            lens.setColorAt(1, QColor(4, 18, 20, round(104 * focus_amount)))
            painter.fillRect(area, lens)
        self._particles(painter, w, h, seconds)
        center, radius, _ = orbit
        self._orbit(painter, center, radius, progress)
        painter.restore()

    def _layer(self, painter, area, index, opacity, blur):
        if opacity <= 0:
            return
        if blur < 1:
            pixmap = self.images[index]
            painter.setOpacity(opacity)
            painter.drawPixmap(area, pixmap, QRectF(pixmap.rect()))
        if blur > 0:
            soft = self._soft[index]
            painter.setOpacity(opacity * blur)
            painter.drawPixmap(area, soft, QRectF(soft.rect()))

    @staticmethod
    def _shade(painter, area, shade, mobile):
        floor = QLinearGradient(0, 0, 0, area.height())
        stops = (
            ((0, 255), (0.17, 255), (0.32, 128), (0.51, 0), (0.68, 32), (0.89, 255))
            if mobile
            else ((0, 169), (0.23, 0), (0.51, 0), (0.89, 221), (1, 255))
        )
        for pos, alpha in stops:
            shade.setAlpha(alpha)
            floor.setColorAt(pos, shade)
        painter.fillRect(area, floor)
        edge = QLinearGradient(0, 0, area.width(), 0)
        for pos, alpha in ((0, 130), (0.38, 0), (0.8, 0), (1, 40)):
            shade.setAlpha(alpha)
            edge.setColorAt(pos, shade)
        painter.fillRect(area, edge)

    def _particles(self, painter, w, h, t):
        opacity = painter.opacity()
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#b6f4f3" if self._night else "#dbffb3"))
        for u, v, depth, phase in self._dust:
            x = w * u + sin(t * 0.26 + phase) * 12 * depth
            y = h * ((v - t * 0.007 * (1 + depth)) % 1)
            radius = 0.26 + depth * 1.2
            painter.setOpacity(opacity * (0.05 + 0.16 * depth) * (0.65 + 0.35 * sin(t + phase)))
            painter.drawEllipse(QPointF(x, y), radius, radius)
        if self._night:
            source = QRectF(self._glow.rect())
            for j in range(18):
                phase = j * 16.98
                x = w * (0.04 + j * 47 % 97 / 106) + sin(t * 0.45 + phase) * 19
                y = h * (0.2 + j * 13 % 57 / 100) + sin(t * 0.65 + phase) * 13
                r = 7 + sin(phase) * 3
                strength = 0.5 + 0.5 * cos(t * 1.6 + phase)
                painter.setOpacity(opacity * (0.08 + 0.78 * strength**2))
                painter.drawPixmap(QRectF(x - r, y - r, r * 2, r * 2), self._glow, source)
        painter.restore()

    def _orbit(self, painter, center, radius, progress):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(238, 248, 221, 126), 0.8))
        painter.drawEllipse(center, radius, radius)
        for j in range(60):
            angle = tau * j / 60
            unit = QPointF(cos(angle), sin(angle))
            painter.drawLine(center + unit * radius, center + unit * (radius + (2 if j % 5 else 8)))
        if 0 < progress < 1:
            ink = QColor("#b6f4f3" if self._night else "#dbffb3")
            ink.setAlphaF(1 - progress)
            painter.setPen(QPen(ink, 2))
            painter.drawArc(
                QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius),
                90 * 16,
                -round(360 * 16 * progress),
            )
