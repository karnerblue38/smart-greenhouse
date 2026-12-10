"""Таблица и график одной загруженной страницы истории."""

from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from math import ceil, floor, isfinite, log10, ulp

from PyQt6.QtCore import QAbstractTableModel, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import QWidget

from desktop.models import Reading
from desktop.presentation import local_time, number


@dataclass(frozen=True)
class Metric:
    field: str
    title: str
    unit: str

    def format_value(self, value):
        if value is None:
            return "—"
        if self.field == "light_raw" or (
            self.field == "air_humidity_pct" and float(value).is_integer()
        ):
            return number(value, 0)
        return number(value)


METRICS = (
    Metric("temperature_c", "Температура", "°C"),
    Metric("air_humidity_pct", "Влажность воздуха", "%"),
    Metric("light_raw", "Освещение", "АЦП"),
    Metric("light_percent", "Освещение, относительное", "%"),
    Metric("illuminance_lux", "Освещённость, архив", "лк"),
)


class HistoryModel(QAbstractTableModel):
    HEADERS = (
        "Время измерения",
        "Темп., °C",
        "Влажн., %",
        "Свет, АЦП",
        "Свет, %",
        "Свет, лк",
        "Ошибки",
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[Reading] = []
        self.compact = False
        self.single_day = True

    def set_compact(self, compact):
        if compact != self.compact:
            self.compact = compact
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.HEADERS) - 1)
            if self.rows:
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(len(self.rows) - 1, 0),
                    [Qt.ItemDataRole.DisplayRole],
                )

    def replace(self, rows):
        self.beginResetModel()
        self.rows = list(rows)
        self.single_day = len({row.measured_at.astimezone().date() for row in self.rows}) <= 1
        self.endResetModel()

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.rows)

    def columnCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            if role == Qt.ItemDataRole.TextAlignmentRole and 1 <= section <= 5:
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            if role in {Qt.ItemDataRole.AccessibleTextRole, Qt.ItemDataRole.ToolTipRole}:
                return self.HEADERS[section]
            if role == Qt.ItemDataRole.DisplayRole:
                if self.compact:
                    return ("Время", "°C", "%", "АЦП", "Свет, %", "лк", "Ошибки")[section]
                return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.ToolTipRole:
            return (
                f"Измерено: {local_time(row.measured_at)}\n"
                f"Получено сервером: {local_time(row.received_at)}\n"
                f"ID выборки: {row.sample_id}\n{self._errors(row)}"
            )
        if role == Qt.ItemDataRole.TextAlignmentRole and 1 <= index.column() <= 5:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.DisplayRole:
            timestamp_format = "%d.%m.%Y %H:%M:%S"
            if self.compact and self.single_day:
                timestamp_format = "%H:%M:%S"
            return (
                row.measured_at.astimezone().strftime(timestamp_format),
                number(row.temperature_c),
                number(row.air_humidity_pct),
                number(row.light_raw, 0),
                number(row.light_percent),
                number(row.illuminance_lux),
                self._errors(row) or "—",
            )[index.column()]
        return None

    @staticmethod
    def _errors(row):
        return "; ".join(
            f"{name}: {error}"
            for name, error in (
                ("DHT11", row.sensor_errors.dht11),
                ("Свет", row.sensor_errors.light),
            )
            if error
        )


def series_segments(rows: list[Reading], field: str) -> list[list[tuple[float, float]]]:
    """Разрываем линию на пропущенных измерениях; сохраняем настоящие нули."""
    segments: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for row in sorted(rows, key=lambda row: (row.measured_at, row.id)):
        value = getattr(row, field)
        if value is None:
            if current:
                segments.append(current)
                current = []
        else:
            current.append((row.measured_at.timestamp(), value))
    if current:
        segments.append(current)
    return segments


def _axis_ticks(values, field):
    """Равномерная шкала с читаемым шагом для фактического диапазона страницы."""
    low, high = min(values), max(values)
    step_target = max((high - low) / 4, ulp(high), 1 if field == "light_raw" else 0.1)
    power = 10.0 ** floor(log10(step_target))
    step = next(n for n in (1, 2, 5, 10) if n * power >= step_target) * power
    start, stop = floor(low / step), ceil(high / step)
    if start == stop:
        start -= 1
        stop += 1
    if field != "temperature_c":
        start = max(start, 0)
    ticks = [index * step for index in range(start, stop + 1)]
    if not isfinite(ticks[-1]):
        ticks[-1] = high
    if field in {"light_raw", "light_percent", "air_humidity_pct"}:
        ceiling = 1023 if field == "light_raw" else 100
        ticks[-1] = min(ticks[-1], ceiling)
        ticks = sorted(set(min(tick, ceiling) for tick in ticks))
    return ticks


class HistoryChart(QWidget):
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(112)
        self.rows: list[Reading] = []
        self.metric = METRICS[0]
        self.setMouseTracking(True)
        self._cursor = None
        self.plot_palette = self.palette()
        self.setAccessibleName("График показаний за загруженную страницу истории")

    def set_rows(self, rows):
        self.rows = sorted(rows, key=lambda row: (row.measured_at, row.id))
        self._refresh()

    def set_metric(self, index):
        if 0 <= index < len(METRICS):
            self.metric = METRICS[index]
            self._refresh()

    def _refresh(self):
        if self.rows:
            latest = self.rows[-1]
            value = getattr(latest, self.metric.field)
            reading = (
                "нет данных"
                if value is None
                else f"{self.metric.format_value(value)} {self.metric.unit}"
            )
            self.setAccessibleDescription(
                f"{self.metric.title}, {local_time(latest.measured_at)} — {reading}. "
                "Все значения доступны в таблице."
            )
        else:
            self.setAccessibleDescription("Нет измерений.")
        self.changed.emit()
        self.update()

    def mouseMoveEvent(self, event):
        self._cursor = event.position()
        self.update()

    def leaveEvent(self, event):
        self._cursor = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.plot_palette
        role = QPalette.ColorRole
        painter.setPen(palette.color(role.PlaceholderText))
        font = self.font()
        font.setPixelSize(12 if self.width() < 510 else 13)
        font.setWeight(QFont.Weight.Medium)
        painter.setFont(font)
        segments = series_segments(self.rows, self.metric.field)
        if not segments:
            message = "Пока нет измерений"
            if self.rows:
                message = (
                    "Нет калиброванных показаний света на этой странице"
                    if self.metric.field == "light_percent"
                    else "Нет значений выбранного показателя на этой странице"
                )
            painter.drawText(
                self.rect().adjusted(8, 0, -8, 0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                message,
            )
            return

        ticks = _axis_ticks([v for segment in segments for _, v in segment], self.metric.field)
        labels = [f"{v:g}".replace(".", ",") for v in ticks]
        fm = painter.fontMetrics()
        first, last = self.rows[0].measured_at, self.rows[-1].measured_at
        xmin, xmax = first.timestamp(), last.timestamp()
        same_day = first.astimezone().date() == last.astimezone().date()
        span = xmax - xmin
        if span < 3600:
            fmt, resolution = "%H:%M:%S", 1
        elif same_day:
            fmt, resolution = "%H:%M", 60
        elif span < 172800:
            fmt, resolution = "%d.%m %H:%M", 60
        else:
            fmt, resolution = "%d.%m.%y", 86400
        time_halfwidth = fm.horizontalAdvance(first.astimezone().strftime(fmt)) / 2 + 5
        left = max(time_halfwidth, max(fm.horizontalAdvance(label) for label in labels) + 10)
        is_dht = self.metric.field in {"temperature_c", "air_humidity_pct"}
        errors = self.rows[-1].sensor_errors
        failed = errors.dht11 if is_dht else errors.light
        line_height = fm.height() + 4
        top = max(12, line_height / 2)
        plot_height = self.height() - top - line_height - 10
        if failed:
            plot_height -= line_height
            sensor = "DHT11" if is_dht else "датчика света"
            painter.drawText(
                QRectF(0, self.height() - line_height, self.width(), line_height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"{last.astimezone():%H:%M:%S} · Нет данных {sensor}",
            )
        plot = QRectF(left, top, max(1, self.width() - left - time_halfwidth), plot_height)
        ymin, ymax = ticks[0], ticks[-1]

        def point(x, y):
            fraction = (x - xmin) / (xmax - xmin) if xmax != xmin else 0.5
            return QPointF(
                plot.left() + fraction * plot.width(),
                plot.bottom() - (y - ymin) / (ymax - ymin) * plot.height(),
            )

        # После ограничения шкалы (например, до 1023) верхний интервал бывает
        # слишком узким для двух подписей. Сохраняем обе границы шкалы.
        previous_y = plot.bottom() + line_height
        for value, label in zip(ticks, labels, strict=True):
            y = point(xmin, value).y()
            if value != ymax and min(previous_y - y, y - plot.top()) < line_height:
                continue
            previous_y = y
            grid = QPen(palette.color(role.Mid), 1)
            if value != ymin:
                grid.setDashPattern([3, 5])
            painter.setPen(grid)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(palette.color(role.PlaceholderText))
            painter.drawText(
                QRectF(0, y - line_height / 2, left - 8, line_height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        tick_count = min(
            5, int(plot.width() / (2 * time_halfwidth)) + 1, int(span / resolution) + 1
        )
        for i in range(tick_count):
            timestamp = xmin + span * i / max(1, tick_count - 1)
            x = point(timestamp, ymin).x()
            painter.drawText(
                QRectF(x - time_halfwidth, plot.bottom() + 9, 2 * time_halfwidth, line_height),
                Qt.AlignmentFlag.AlignCenter,
                datetime.fromtimestamp(timestamp).strftime(fmt),
            )

        accent = palette.color(role.Accent)
        gradient = QLinearGradient(plot.topLeft(), plot.bottomLeft())
        tint = QColor(accent)
        tint.setAlpha(60)
        gradient.setColorAt(0, tint)
        tint.setAlpha(3)
        gradient.setColorAt(1, tint)
        line = QPen(
            accent, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
        )
        for segment in segments:
            start = point(*segment[0])
            if len(segment) == 1:
                painter.setPen(QPen(accent, 5, cap=Qt.PenCapStyle.RoundCap))
                painter.drawPoint(start)
                continue
            path = QPainterPath(start)
            for (_, prev_y), (x, y) in pairwise(segment):
                if is_dht:
                    path.lineTo(point(x, prev_y))
                path.lineTo(point(x, y))
            # Каждый непрерывный участок замыкается отдельно до нижней границы.
            area = QPainterPath(path)
            area.lineTo(path.currentPosition().x(), plot.bottom())
            area.lineTo(start.x(), plot.bottom())
            area.closeSubpath()
            painter.fillPath(area, gradient)
            painter.strokePath(path, line)

        if getattr(self.rows[-1], self.metric.field) is not None:
            latest = point(*segments[-1][-1])
            tint.setAlpha(48)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawEllipse(latest, 10, 10)
            painter.setBrush(accent)
            painter.setPen(QPen(palette.color(role.Base), 2))
            painter.drawEllipse(latest, 5, 5)
        if self._cursor is not None and plot.adjusted(-8, -8, 8, 8).contains(self._cursor):
            # Привязываем подсказку к исходному замеру, включая запись об ошибке.
            cursor_time = xmin + (self._cursor.x() - plot.left()) / plot.width() * span
            row = min(
                reversed(self.rows),
                key=lambda item: abs(item.measured_at.timestamp() - cursor_time),
            )
            value = getattr(row, self.metric.field)
            pos = point(row.measured_at.timestamp(), value if value is not None else ymin)
            self._draw_hover(painter, plot, pos, row.measured_at, value, same_day)

    def _draw_hover(self, painter, plot, pos, measured_at, value, same_day):
        palette = self.plot_palette
        role = QPalette.ColorRole
        ink = palette.color(role.Text)
        paper = palette.color(role.Base)
        guide = QColor(ink)
        guide.setAlpha(140)
        painter.setPen(QPen(guide, 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(pos.x(), plot.top()), QPointF(pos.x(), plot.bottom()))
        if value is not None:
            painter.setBrush(paper)
            painter.setPen(QPen(palette.color(role.Accent), 2))
            painter.drawEllipse(pos, 5, 5)

        moment = measured_at.astimezone().strftime("%H:%M:%S" if same_day else "%d.%m.%y %H:%M:%S")
        reading = (
            "Нет данных"
            if value is None
            else f"{self.metric.format_value(value)} {self.metric.unit}"
        )
        fm = painter.fontMetrics()
        caption = f"{moment}   ·   {reading}"
        width = min(self.width() - 4, fm.horizontalAdvance(caption) + 24)
        height = fm.height() + 13
        x = min(max(2, pos.x() - width / 2), self.width() - width - 2)
        y = pos.y() - height - 13
        if y < 2:
            y = pos.y() + 13
        bubble = QRectF(x, min(y, self.height() - height - 2), width, height)
        painter.setBrush(ink)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(bubble, 8, 8)
        painter.setPen(paper)
        painter.drawText(
            bubble,
            Qt.AlignmentFlag.AlignCenter,
            fm.elidedText(caption, Qt.TextElideMode.ElideMiddle, int(width) - 16),
        )
