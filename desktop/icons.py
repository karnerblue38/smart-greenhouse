"""Знак приложения и пиктограмма переключения темы атласа."""

from math import pi, sin

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import QWidget


class BrandMark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(26, 26)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(3, 3)
        p.scale(20 / 24, 20 / 24)
        pen = QPen(QColor("#dcffac"), 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        sprout = QPainterPath()
        sprout.moveTo(12, 21)
        sprout.cubicTo(12, 16, 11, 12, 8, 10)
        sprout.moveTo(12, 16)
        sprout.cubicTo(12, 11, 15, 8, 17, 7)
        sprout.moveTo(11, 14)
        sprout.cubicTo(5, 15, 3, 10, 3, 7)
        sprout.cubicTo(8, 7, 12, 9, 11, 14)
        sprout.moveTo(13, 12)
        sprout.cubicTo(12, 6, 16, 3, 21, 3)
        sprout.cubicTo(21, 9, 18, 12, 13, 12)
        p.drawLine(7, 21, 17, 21)
        p.drawPath(sprout)
        p.end()


def theme_icon(night, color):
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(color, 1.25, cap=Qt.PenCapStyle.RoundCap))
    if night:
        p.drawEllipse(QRectF(4.5, 4.5, 7, 7))
        p.translate(8, 8)
        for _ in range(8):
            p.drawLine(0, -6, 0, -7)
            p.rotate(45)
    else:
        moon = QPainterPath()
        moon.moveTo(8, 2)
        moon.cubicTo(0, 3, 1, 13, 8, 14)
        moon.cubicTo(11, 14.5, 14, 12, 14, 9)
        moon.cubicTo(8, 11, 5, 6, 8, 2)
        p.drawPath(moon)
    p.end()
    return QIcon(pixmap)


class SampleIndicator(QWidget):
    """Пульс для свежих данных и восклицательный знак для предупреждений."""

    def __init__(self):
        super().__init__()
        self._progress = 1.0
        self.setFixedSize(38, 38)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_progress(self, progress):
        self._progress = progress
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setWindow(0, 0, 38, 38)
        color = self.palette().color(QPalette.ColorRole.WindowText)
        fill = self.palette().color(QPalette.ColorRole.WindowText)
        active = self.property("tone") == "ok" and 0 < self._progress < 1
        strength = sin(pi * self._progress) ** 2 if active else 0
        fill.setAlpha(26 + round(36 * strength))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawEllipse(QRectF(0, 0, 38, 38))
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(color, 2, cap=Qt.PenCapStyle.RoundCap, join=Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        if self.property("tone") == "ok":
            if active:
                ring = self.palette().color(QPalette.ColorRole.WindowText)
                ring.setAlpha(round(145 * strength))
                p.setPen(QPen(ring, 1.4))
                inset = 6 - 5 * self._progress
                p.drawEllipse(QRectF(0, 0, 38, 38).adjusted(inset, inset, -inset, -inset))
                p.setPen(pen)
                p.translate(19, 19)
                p.scale(1 + 0.12 * strength, 1 + 0.12 * strength)
                p.translate(-19, -19)
            pulse = QPainterPath()
            pulse.moveTo(8, 20)
            for x, y in ((13, 20), (16, 12), (21, 26), (24, 18), (26, 20), (30, 20)):
                pulse.lineTo(x, y)
            p.drawPath(pulse)
        else:
            p.drawLine(19, 11, 19, 20)
            p.setPen(QPen(color, 3, cap=Qt.PenCapStyle.RoundCap))
            p.drawPoint(19, 26)
        p.end()


def chip_icon():
    image = QPixmap(36, 36)
    image.setDevicePixelRatio(2)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#fffdf3"), 1.1))
    p.translate(9, 9)
    p.drawRoundedRect(QRectF(-5.5, -5.5, 11, 11), 2, 2)
    p.drawRect(QRectF(-2.5, -2.5, 5, 5))
    for _ in range(4):
        for x in (-3, 0, 3):
            p.drawLine(x, 6, x, 8)
        p.rotate(90)
    p.end()
    return QIcon(image)
