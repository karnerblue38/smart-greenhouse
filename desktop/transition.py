"""Переход от фотографии настурции к её модели на вкладке управления."""

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QPainter, QPixmap, QPolygonF, QRadialGradient
from PyQt6.QtWidgets import QGraphicsEffect, QWidget


def _smooth(value: float) -> float:
    value = min(1.0, max(0.0, value))
    return value * value * (3 - 2 * value)


class _PageFrame(QGraphicsEffect):
    """Повторно используем готовый кадр Qt без вызова grab при нажатии."""

    def __init__(self, pages):
        super().__init__(pages)
        self.index = -1
        self.frame = QPixmap()
        self._button_event = QTimer(self)
        self._button_event.setSingleShot(True)

    def eventFilter(self, watched, event):
        if event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.KeyPress,
            QEvent.Type.KeyRelease,
        ):
            self._button_event.start(0)
        return False

    def valid(self):
        pages = self.parent()
        return (
            self.index == pages.currentIndex()
            and self.frame.deviceIndependentSize().toSize() == pages.size()
            and self.frame.devicePixelRatio() == pages.devicePixelRatioF()
        )

    def draw(self, painter):
        # QPushButton синхронно перерисовывает прозрачную шапку на нажатии
        # и отпускании. В пределах события фон уже есть в последнем кадре.
        if self._button_event.isActive() and self.valid():
            painter.drawPixmap(0, 0, self.frame)
            return
        frame, offset = self.sourcePixmap(
            Qt.CoordinateSystem.LogicalCoordinates, self.PixmapPadMode.NoPad
        )
        self.index = self.parent().currentIndex()
        self.frame = frame
        painter.drawPixmap(offset, frame)


class SceneTransition(QWidget):
    """Снимки интерфейса скрывают смену страниц, пока сцена меняется вживую."""

    finished = pyqtSignal()

    def __init__(self, parent, pages, atlas, control, tabs):
        super().__init__(parent)
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.pages = pages
        self.atlas = atlas
        self.control = control
        self._cache = _PageFrame(pages)
        pages.setGraphicsEffect(self._cache)
        for button in tabs.buttons():
            button.installEventFilter(self._cache)
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.timeout.connect(self._prepare)
        self._preview = None
        self._warm = QTimer(self)
        self._warm.setSingleShot(True)
        self._warm.timeout.connect(self._prepare_hidden)
        self._cloud = []
        self._frames = {}
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(850)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.valueChanged.connect(lambda _: self.update())
        self._animation.finished.connect(self.cancel)
        pages.installEventFilter(self)

    @property
    def active(self) -> bool:
        return bool(self._frames)

    def eventFilter(self, watched, event):
        if watched is self.pages:
            if event.type() in (
                QEvent.Type.Resize,
                QEvent.Type.Show,
                QEvent.Type.DevicePixelRatioChange,
            ):
                self.cancel()
                self.refresh_preview()
            elif event.type() == QEvent.Type.Hide:
                self.cancel()
                self._warm.stop()
                self._preview = None
        return super().eventFilter(watched, event)

    def set_motion_allowed(self, enabled):
        if not enabled:
            self.cancel()
            self._warm.stop()
            self._preview = None
            self._cache.frame = QPixmap()
        if self._cache.isEnabled() != enabled:
            self._cache.setEnabled(enabled)
            if enabled:
                self.refresh_preview()

    def refresh_preview(self, index=None):
        """Обновить скрытую страницу один раз после изменения её содержимого."""
        if index is not None and index == self.pages.currentIndex():
            return
        self._preview = None
        if self.pages.isVisible() and not self.active and self._cache.isEnabled():
            self._warm.start(90)

    def _prepare_hidden(self):
        if self.active or not self.pages.isVisible() or self.window().isMinimized():
            return
        index = 1 - self.pages.currentIndex()
        page = self.pages.widget(index)
        page.resize(self.pages.size())
        self._preview = (index, self._capture(index))

    def _capture(self, index, frame=None):
        widget = self.control if index else self.atlas
        if frame is None:
            page = self.pages.widget(index)
            frame = page.grab()
        origin = widget.mapTo(self.pages, QPoint())
        return frame, QRectF(QRect(origin, widget.size()))

    def _prepare(self):
        if not self.active or len(self._frames) == 2:
            return
        target = 1 - self._source
        self._frames[target] = self._capture(target)
        self._cloud = self.control.transition_cloud()

    def switch(self, index: int, animated: bool):
        current = self.pages.currentIndex()
        if not animated or not self.pages.isVisible():
            self.pages.setCurrentIndex(index)
            self.refresh_preview()
            if self.active:
                self.cancel()
            else:
                self.finished.emit()
            return
        if current == index:
            if not self.active:
                self.finished.emit()
            return

        direction = QAbstractAnimation.Direction
        self._animation.setDirection(direction.Forward if index else direction.Backward)
        if self.active:
            # Реверс сохраняет время кадра, геометрию и оба исходных снимка.
            self.pages.setCurrentIndex(index)
            return

        self.setGeometry(QRect(self.pages.mapTo(self.parentWidget(), QPoint()), self.pages.size()))
        self.atlas.set_transitioning(True)
        self._seconds = self.atlas.seconds
        self._source = current
        cached = self._cache.frame if self._cache.valid() else None
        self._warm.stop()
        self._frames[current] = self._capture(current, cached)
        self.pages.setCurrentIndex(index)
        if self._preview is not None and self._preview[0] == index:
            self._frames[index] = self._preview[1]
            self._cloud = self.control.transition_cloud()
        self._preview = None
        self._surface = QPixmap(self.size())
        self.show()
        self.raise_()
        self._animation.start()
        # Не дублируем на экране исходную позу до первого тика Qt.
        self._animation.setCurrentTime(16 if index else self._animation.duration() - 16)

    def cancel(self):
        if not self.active:
            return
        self._pending.stop()
        self._animation.stop()
        self.hide()
        self._frames.clear()
        self._cloud = []
        self._surface = None
        self.atlas.set_transitioning(False)
        self.refresh_preview()
        self.finished.emit()

    def paintEvent(self, event):
        if not self.active:
            return
        p = self._animation.currentValue()
        painter = QPainter(self)
        if len(self._frames) == 1:
            if not self._pending.isActive():
                self._pending.start(1)
            # Первый кадр уже меняется до подготовки второй страницы.
            frame = self._frames[self._source][0]
            painter.drawPixmap(0, 0, frame)
            fade = abs(p - self._source)
            painter.fillRect(self.rect(), QColor(5, 25, 24, round(100 * min(1, fade * 4))))
            return
        photo, atlas_rect = self._frames[0]
        controls, control_rect = self._frames[1]
        if p <= 0 or p >= 1:
            painter.drawPixmap(0, 0, photo if p <= 0 else controls)
            return

        # Промежуточную сцену считаем в логических пикселях. Текст и кнопки
        # на крайних кадрах остаются в исходном разрешении дисплея.
        scene = QPainter(self._surface)
        night = self.control._night
        darken = _smooth((p - 0.24) / 0.36)
        if darken < 1:
            scene.fillRect(self.rect(), QColor("#05121f" if night else "#081e1a"))
            self.atlas.scene.paint(
                scene,
                atlas_rect,
                self._seconds,
                -1,
                0,
                1,
                self.atlas.orbit,
                camera=_smooth(p / 0.6),
            )
        if darken > 0:
            gradient = QRadialGradient(
                self.width() * 0.5, self.height() * 0.36, self.width() * 0.59
            )
            gradient.setColorAt(0, QColor("#153541" if night else "#194839"))
            gradient.setColorAt(1, QColor("#05151e" if night else "#061a18"))
            scene.setOpacity(darken)
            scene.fillRect(self.rect(), gradient)
        if p > 0.2:
            scene.translate(control_rect.topLeft())
            scene.setRenderHint(QPainter.RenderHint.Antialiasing)
            scene.setOpacity(0.9 * _smooth((p - 0.20) / 0.28))
            amount = _smooth((p - 0.28) / 0.45)
            for pen, dots in self._cloud:
                scene.setPen(pen)
                scene.drawPoints(
                    QPolygonF([QPointF(x + amount * dx, y + amount * dy) for x, y, dx, dy in dots])
                )
        scene.end()
        painter.drawPixmap(0, 0, self._surface)
        if p < 0.26:
            painter.setOpacity(1 - _smooth(p / 0.26))
            painter.drawPixmap(0, 0, photo)
        elif p > 0.58:
            painter.setOpacity(_smooth((p - 0.58) / 0.42))
            painter.drawPixmap(0, 0, controls)
