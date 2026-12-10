"""Панель одной страницы истории и общих для обоих представлений фильтров."""

from pathlib import Path
from string import Template

from PyQt6.QtCore import QDate, QDateTime, QLocale, QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QLinearGradient,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QTextCharFormat,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QButtonGroup,
    QCalendarWidget,
    QComboBox,
    QDateTimeEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QListView,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from desktop.history import METRICS, HistoryChart, HistoryModel


def _label(text, style):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    widget.setWordWrap(True)
    return widget


def _draw_chevron(widget):
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(
        QPen(widget.palette().color(QPalette.ColorRole.Text), 1.6, cap=Qt.PenCapStyle.RoundCap)
    )
    painter.translate(widget.width() - 18, widget.height() / 2)
    painter.drawLine(-4, -2, 0, 2)
    painter.drawLine(0, 2, 4, -2)


class _MetricDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width() + 40, max(38, size.height() + 12))

    def paint(self, painter, option, index):
        current = index.row() == self.parent().currentIndex()
        highlighted = option.state & QStyle.StateFlag.State_Selected
        palette = option.palette
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = option.rect.adjusted(0, 1, 0, -1)
        if current or highlighted:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(palette.highlight() if current else palette.alternateBase())
            painter.drawRoundedRect(rect, 11, 11)
        color = self.active_text.color() if current else palette.text().color()
        painter.setPen(color)
        text_rect = rect.adjusted(11, 0, -32, 0)
        text = option.fontMetrics.elidedText(
            index.data(), Qt.TextElideMode.ElideRight, text_rect.width()
        )
        painter.drawText(
            text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text
        )
        if current:
            painter.translate(rect.right() - 17, rect.center().y())
            painter.setPen(QPen(color, 2, cap=Qt.PenCapStyle.RoundCap))
            painter.drawLine(-5, 0, -1, 4)
            painter.drawLine(-1, 4, 6, -4)
        painter.restore()


class _MetricBox(QComboBox):
    def __init__(self):
        super().__init__()
        view = QListView()
        self.setView(view)
        self.setItemDelegate(_MetricDelegate(self))
        view.setCursor(Qt.CursorShape.PointingHandCursor)
        popup = view.window()
        popup.setFrameShape(QFrame.Shape.NoFrame)
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, event):
        super().paintEvent(event)
        _draw_chevron(self)


class _PeriodCalendar(QCalendarWidget):
    def __init__(self, start, end):
        super().__init__()
        self.start = start
        self.end = end
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setLocale(QLocale("ru_RU"))
        self.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        self.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.setMinimumSize(300, 300)
        self.layout().setContentsMargins(10, 9, 10, 10)
        self.selectionChanged.connect(self.updateCells)
        self.grid = self.findChild(QTableView)
        self.grid.setMouseTracking(True)
        self.grid.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.grid.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        for name, arrow in (("prevmonth", "‹"), ("nextmonth", "›")):
            button = self.findChild(QToolButton, "qt_calendar_" + name)
            button.setArrowType(Qt.ArrowType.NoArrow)
            button.setText(arrow)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)

    def set_colors(self, active, active_text, muted):
        self.active = QColor(active)
        self.active_text = QColor(active_text)
        self.muted = QColor(muted)
        header = QTextCharFormat()
        header.setForeground(self.muted)
        self.setHeaderTextFormat(header)
        for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
            self.setWeekdayTextFormat(day, header)
        self.updateCells()

    def paintCell(self, painter, rect, date):
        palette = self.grid.palette()
        selected = date == self.selectedDate()
        start, end = self.start.date(), self.end.date()
        viewport = self.grid.viewport()
        hover = viewport.underMouse() and rect.contains(viewport.mapFromGlobal(QCursor.pos()))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        center = QRectF(rect).center()
        if start < end and start <= date <= end:
            band = QRectF(rect)
            band.setTop(center.y() - 15)
            band.setBottom(center.y() + 15)
            if date == start:
                band.setLeft(center.x())
            if date == end:
                band.setRight(center.x())
            painter.fillRect(band, palette.alternateBase())
        if selected:
            painter.setBrush(self.active)
        elif date in (start, end):
            painter.setBrush(palette.alternateBase())
            painter.setPen(QPen(self.active, 1.4))
        elif hover:
            tint = QColor(self.active)
            tint.setAlpha(36)
            painter.setBrush(tint)
        if selected or hover or date in (start, end):
            painter.drawEllipse(center, 15, 15)
        color = palette.text().color()
        if selected:
            color = self.active_text
        elif (
            date.month() != self.monthShown()
            or not self.minimumDate() <= date <= self.maximumDate()
        ):
            color = self.muted
        painter.setPen(color)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(date.day()))
        if date == QDate.currentDate():
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(center + QPointF(0, 11), 1.6, 1.6)
        painter.restore()


class _DateEdit(QDateTimeEdit):
    def paintEvent(self, event):
        super().paintEvent(event)
        _draw_chevron(self)


class HistoryPanel(QFrame):
    def __init__(self, parent=None, *, night=False):
        super().__init__(parent)
        self.setObjectName("historyPanel")
        self._night = False
        self._background = QPixmap()
        self.setAccessibleName("История измерений")
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setSpacing(9)

        self.banner = QWidget()
        heading = QHBoxLayout(self.banner)
        heading.setContentsMargins(0, 0, 0, 0)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addStretch()
        self.title = _label("", "historyTitle")
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.title.setWordWrap(False)
        self.title.setText(
            'История <i style="font-family:Times New Roman,serif;font-weight:400">измерений</i>'
        )
        titles.addWidget(self.title)
        self.history_status = _label("Ожидаем историю", "historyRange")
        titles.addWidget(self.history_status)
        titles.addStretch()
        heading.addLayout(titles, 1)
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("historyClose")
        self.close_button.setAccessibleName("Закрыть историю")
        self.close_button.setToolTip("Закрыть историю (Esc)")
        self.close_button.setAutoDefault(False)
        self.close_button.setFixedSize(36, 36)
        heading.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.banner)

        self.header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        segmented = QFrame()
        segmented.setObjectName("segmented")
        segmented.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        switches = QHBoxLayout(segmented)
        switches.setContentsMargins(3, 3, 3, 3)
        switches.setSpacing(2)
        self.views = QButtonGroup(self)
        self.graph_button = QPushButton("График")
        self.table_button = QPushButton("Таблица")
        for index, button in enumerate((self.graph_button, self.table_button)):
            button.setObjectName("segment")
            button.setCheckable(True)
            self.views.addButton(button, index)
            switches.addWidget(button)
        self.graph_button.setChecked(True)
        self.header.addWidget(segmented)
        self.header.setAlignment(segmented, Qt.AlignmentFlag.AlignLeft)
        self.header.addStretch(1)
        self.metric = _MetricBox()
        self.metric.setAccessibleName("Показатель на графике")
        self.metric.addItems([f"{m.title}, {m.unit}" for m in METRICS])
        self.header.addWidget(self.metric)
        layout.addLayout(self.header)

        self.summary = QWidget()
        self.summary.setObjectName("historyStats")
        self.summary.setToolTip("Показания на текущей странице истории")
        stats = QGridLayout(self.summary)
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setVerticalSpacing(3)
        for i in range(3):
            stats.setColumnStretch(i, 1)
        self.current_value = _label("—", "historyCurrent")
        self.minimum_value = _label("—", "historyValue")
        self.maximum_value = _label("—", "historyValue")
        for column, (caption, value) in enumerate(
            (
                ("Последнее", self.current_value),
                ("Минимум", self.minimum_value),
                ("Максимум", self.maximum_value),
            )
        ):
            value.setWordWrap(False)
            value.setAccessibleName(caption)
            stats.addWidget(_label(caption, "hint"), 0, column)
            stats.addWidget(value, 1, column, Qt.AlignmentFlag.AlignBottom)
        layout.addWidget(self.summary)

        self.stack = QStackedWidget()
        self.chart = HistoryChart()
        self.model = HistoryModel(self)
        self.table = QTableView()
        self.table.setObjectName("historyTable")
        self.table.setAccessibleName("Таблица измерений за загруженную страницу")
        self.table.setModel(self.model)
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setAlternatingRowColors(True)
        self.model.modelReset.connect(self._table_columns)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(36)
        header.setMaximumSectionSize(480)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.stack.addWidget(self.chart)
        self.stack.addWidget(self.table)
        self.stack.setMinimumHeight(140)
        layout.addWidget(self.stack, 1)

        divider = QFrame()
        divider.setObjectName("historyDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        self.footer = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.period_enabled = QPushButton("За период")
        self.period_enabled.setCheckable(True)
        self.period_enabled.setObjectName("periodToggle")
        self.period_enabled.setToolTip("Показать поля периода или сбросить фильтр")
        self.period_enabled.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.footer.addWidget(self.period_enabled)
        self.page_status = _label("Записей: 0", "hint")
        self.footer.addWidget(self.page_status, 1)
        pager = QHBoxLayout()
        self.previous = QPushButton("← Новее")
        self.next = QPushButton("Старее →")
        self.previous.setAccessibleName("Более новые измерения")
        self.next.setAccessibleName("Более старые измерения")
        pager.addWidget(self.previous)
        pager.addWidget(self.next)
        self.footer.addLayout(pager)
        layout.addLayout(self.footer)

        self.period_fields = QFrame()
        self.period_fields.setObjectName("periodFields")
        self.dates = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.period_fields)
        self.dates.setContentsMargins(12, 9, 12, 9)
        self.dates.setSpacing(12)
        now = QDateTime.fromSecsSinceEpoch(QDateTime.currentSecsSinceEpoch())
        self.start = _DateEdit(now.addDays(-1))
        self.end = _DateEdit(now)
        for edit, name in ((self.start, "С"), (self.end, "По")):
            field = QHBoxLayout()
            label = _label(name, "periodLabel")
            label.setFixedWidth(22)
            field.addWidget(label)
            edit.setDisplayFormat("dd.MM.yyyy HH:mm:ss")
            edit.setCalendarPopup(True)
            calendar = _PeriodCalendar(self.start, self.end)
            edit.setCalendarWidget(calendar)
            calendar.window().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            edit.setAccessibleName("Начало периода" if edit is self.start else "Конец периода")
            field.addWidget(edit, 1)
            self.dates.addLayout(field)
        self.filter_button = QPushButton("Применить")
        self.filter_button.setObjectName("applyDates")
        self.dates.addWidget(self.filter_button)
        self.period_fields.hide()
        layout.addWidget(self.period_fields)

        self.views.idClicked.connect(self._select_view)
        self.metric.currentIndexChanged.connect(self.chart.set_metric)
        self.chart.changed.connect(self._update_summary)
        self._update_summary()
        self.period_enabled.toggled.connect(self._toggle_period)
        self._compact = None
        self.set_compact(False)
        self.set_night(night)

    def set_night(self, night):
        if self._night == night and not self._background.isNull():
            return
        self._night = night
        filename = "eco-night.webp" if night else "eco-day.webp"
        self._background = QPixmap(str(Path(__file__).with_name("assets") / filename))
        self._apply_colors()
        self.update()

    def _apply_colors(self):
        night = self._night
        paper = "#081f26" if night else "#f6f7ef"
        ink = "#f1f8ed" if night else "#102e28"
        muted = "#adc9c8" if night else "#48635c"
        accent = "#b9f996" if night else "#127059"
        line = "#29454c" if night else "#d1ddd2"
        active = "#b9f996" if night else "#113f34"
        active_text = "#102e28" if night else "#ffffff"
        for edit in (self.start, self.end):
            edit.calendarWidget().set_colors(active, active_text, muted)
        self.setStyleSheet(
            _STYLE.substitute(
                paper=paper,
                ink=ink,
                muted=muted,
                accent=accent,
                line=line,
                soft="#113039" if night else "#e6eee4",
                alt="#0e2931" if night else "#eff3eb",
                active=active,
                activeText=active_text,
                title=24 if self._compact else 38,
                current=22 if self._compact else 38,
                value=20 if self._compact else 30,
                label=12 if self._compact else 14,
            )
        )
        palette = self.chart.palette()
        role = QPalette.ColorRole
        for key, color in (
            (role.Base, paper),
            (role.Text, ink),
            (role.Mid, line),
            (role.Accent, accent),
            (role.PlaceholderText, muted),
        ):
            palette.setColor(key, QColor(color))
        self.chart.plot_palette = palette
        self.chart.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing
        )
        w = self.width()
        h = self.banner.geometry().bottom() + 1
        band = QRectF(0, 0, w, h)
        img = self._background
        if img.isNull() or h <= 0:
            painter.fillRect(band, QColor("#0b302a"))
            return
        painter.setClipRect(band)
        scale = max(w / img.width(), h / img.height())
        crop_height = h / scale
        source = QRectF(
            0, max(0, img.height() * 0.225 - crop_height * 0.45), img.width(), crop_height
        )
        painter.drawPixmap(band, img, source)
        shade = QLinearGradient(0, 0, w, 0)
        deep = QColor("#061924" if self._night else "#082d25")
        shade.setColorAt(0, deep)
        deep.setAlpha(232)
        shade.setColorAt(0.47, deep)
        deep.setAlpha(95 if self._compact else 12)
        shade.setColorAt(0.81, deep)
        deep.setAlpha(145)
        shade.setColorAt(1, deep)
        painter.fillRect(band, shade)
        if not self._compact:
            painter.setPen(QPen(QColor(229, 255, 218, 106), 0.9))
            painter.drawEllipse(QPointF(w * 0.775, h * 0.68), h * 0.93, h * 0.93)

    def _table_columns(self):
        # Столбцы калибровки и архивных люксов нужны только при наличии таких замеров.
        for column, field in ((4, "light_percent"), (5, "illuminance_lux")):
            self.table.setColumnHidden(
                column, not any(getattr(row, field) is not None for row in self.model.rows)
            )

    def _select_view(self, index):
        self.stack.setCurrentIndex(index)
        self.metric.setVisible(index == 0)
        self._update_summary()

    def _update_summary(self):
        # График уже упорядочил записи по времени измерения, включая запоздалые.
        metric = self.chart.metric
        values = [getattr(row, metric.field) for row in self.chart.rows]
        valid = [value for value in values if value is not None]
        latest = values[-1] if values else None
        self.current_value.setText(
            "—" if latest is None else f"{metric.format_value(latest)} {metric.unit}"
        )
        self.minimum_value.setText(metric.format_value(min(valid, default=None)))
        self.maximum_value.setText(metric.format_value(max(valid, default=None)))
        self.summary.setVisible(bool(valid) and self.stack.currentIndex() == 0)

    def _toggle_period(self, enabled):
        self.period_fields.setVisible(enabled)
        self.updateGeometry()
        self.period_enabled.setText("Сбросить период  ×" if enabled else "За период")
        if not enabled:
            self.filter_button.click()

    def minimumSizeHint(self):
        hint = self.layout().minimumSize()
        return QSize(min(240, hint.width()), hint.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_compact(event.size().width() < 590)
        self.table.horizontalHeader().setMinimumSectionSize(max(40, (self.width() - 80) // 8))
        self.dates.setDirection(
            QBoxLayout.Direction.TopToBottom
            if event.size().width() < 750
            else QBoxLayout.Direction.LeftToRight
        )

    def set_compact(self, compact):
        if self._compact == compact:
            return
        self._compact = compact
        self.model.set_compact(compact)
        direction = (
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        margin = 14 if compact else 28
        self.layout().setContentsMargins(margin, 0, margin, 13 if compact else 19)
        self.layout().setSpacing(7 if compact else 16)
        self.summary.layout().setHorizontalSpacing(6 if compact else 25)
        self.banner.setMinimumHeight(84 if compact else 112)
        if not self._background.isNull():
            self._apply_colors()
        for row in (self.header, self.footer, self.dates):
            row.setDirection(direction)
        alignment = Qt.AlignmentFlag.AlignLeft if compact else Qt.AlignmentFlag.AlignCenter
        self.page_status.setAlignment(alignment)


_STYLE = Template("""
#historyPanel {background:$paper; border:0;}
#historyPanel QLabel {color:$ink; font-size:14px;}
#historyPanel #historyTitle {color:#fffcf3; font-size:${title}px; font-weight:700;}
#historyPanel #historyRange {color:#ddede0; font-size:${label}px;}
#historyPanel #historyRange[tone="error"] {color:#ffd2ac;}
#historyPanel #hint {color:$muted; font-family:Onest; font-size:${label}px;}
#historyPanel #historyDivider {background:$line;}
#historyPanel #historyCurrent {font:600 ${current}px Onest; color:$accent;}
#historyPanel #historyValue {font:500 ${value}px Onest; color:$ink;}
#historyPanel QPushButton {
    color:$ink; background:transparent; border:1px solid $line; border-radius:16px;
    padding:4px 14px; font-size:14px; min-height:24px; font-weight:500;
}
#historyPanel QPushButton:hover {background:$soft;}
#historyPanel QPushButton:disabled {color:$muted; background:transparent; border-color:$line;}
#historyPanel #historyClose {color:white; border:1px solid rgba(255,255,255,150);
    padding:0; min-width:34px; min-height:34px; font-size:23px; border-radius:18px;
    background:rgba(6,26,22,110);}
#historyPanel #historyClose:hover {background:rgba(6,26,22,210);}
#historyPanel #segmented {background:$soft; border-radius:20px;}
#historyPanel #segment {background:transparent; border:1px solid transparent; color:$muted;
    font-size:15px; padding:4px 18px; font-weight:500; border-radius:17px;}
#historyPanel #segment:hover {color:$ink; border-color:$line;}
#historyPanel #segment:checked, #historyPanel #applyDates {
    background:$active; color:$activeText; border-color:$active; font-weight:600;}
#historyPanel QComboBox, #historyPanel QDateTimeEdit {
    color:$ink; background:$paper; border:1px solid $line; border-radius:10px;
    font-family:Onest; font-size:15px; padding:5px 10px; min-height:26px;}
#historyPanel QComboBox::drop-down, #historyPanel QDateTimeEdit::drop-down {
    border:0; width:28px; background:transparent;}
#historyPanel #periodToggle:checked {background:$soft; color:$accent;}
#historyPanel #periodFields {background:$soft; border-radius:20px;}
#historyPanel #periodLabel {font:500 14px Onest; color:$muted;}
#historyPanel #applyDates {border-radius:19px; min-height:28px; padding:4px 18px;}
#historyPanel #applyDates:hover {border-color:$activeText;}
#historyPanel QDateTimeEdit {
    border-radius:19px; padding:5px 12px; selection-background-color:$active;
    selection-color:$activeText;}
#historyPanel QDateTimeEdit:hover {border-color:$accent;}
#historyPanel QCalendarWidget {
    background:$paper; border:1px solid $line; border-radius:18px;}
#historyPanel #qt_calendar_navigationbar {background:transparent;}
#historyPanel QCalendarWidget QToolButton {
    color:$ink; background:transparent; border:1px solid transparent; border-radius:15px;
    font:600 15px Onest; padding:0 6px; min-height:30px; min-width:18px;}
#historyPanel QCalendarWidget QToolButton:hover {background:$soft;}
#historyPanel QCalendarWidget QToolButton:focus {border-color:$accent;}
#historyPanel #qt_calendar_prevmonth, #historyPanel #qt_calendar_nextmonth {
    background:$soft; font:22px Onest;}
#historyPanel #qt_calendar_prevmonth:hover, #historyPanel #qt_calendar_nextmonth:hover {
    background:$active; color:$activeText;}
#historyPanel QCalendarWidget QToolButton::menu-indicator {image:none; width:0;}
#historyPanel QCalendarWidget QMenu {
    background:$paper; color:$ink; font:14px Onest; border:1px solid $line; padding:5px;}
#historyPanel QCalendarWidget QMenu::item {padding:5px 12px; border-radius:10px;}
#historyPanel QCalendarWidget QMenu::item:selected {background:$active; color:$activeText;}
#historyPanel QCalendarWidget QSpinBox {
    background:$soft; color:$ink; border:1px solid $accent; border-radius:12px;
    font:15px Onest; padding:0 6px;
    selection-background-color:$active; selection-color:$activeText;}
#historyPanel QCalendarWidget QTableView {
    background:transparent; color:$ink; alternate-background-color:$soft;
    selection-background-color:transparent; selection-color:$ink;
    border:0; outline:0; font:14px Onest;}
#historyPanel QComboBox {padding:5px 15px; border-radius:19px; combobox-popup:0;}
#historyPanel QComboBox QListView {
    background:$paper; color:$ink; alternate-background-color:$soft;
    selection-background-color:$active; selection-color:$activeText;
    border:1px solid $line; border-radius:16px; padding:5px; outline:0;
    font:15px Onest;}
#historyPanel QPushButton:focus, #historyPanel #segment:focus, #historyPanel QComboBox:focus,
#historyPanel QDateTimeEdit:focus {border-color:$accent;}
#historyPanel #historyTable {
    background:$paper; alternate-background-color:$alt; color:$ink;
    selection-background-color:$active; selection-color:$activeText;
    font:14px Onest; border:0;}
#historyPanel #historyTable::item {padding:4px 9px; border-bottom:1px solid $line;}
#historyPanel QHeaderView::section {
    background:$soft; color:$muted; font:600 13px Onest; padding:10px 9px;
    border:0; border-bottom:1px solid $line;}
""")
