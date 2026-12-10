"""Окно мониторинга. Все виджеты и HTTP-запросы живут в GUI-потоке Qt."""

from datetime import UTC, datetime
from math import ceil

from PyQt6.QtCore import QDateTime, QSettings, Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QKeySequence
from PyQt6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from desktop.api import ApiClient
from desktop.atlas import AtlasPlate
from desktop.connection_form import ConnectionForm
from desktop.control import ControlPanel
from desktop.history_panel import HistoryPanel
from desktop.icons import BrandMark, SampleIndicator, chip_icon, theme_icon
from desktop.models import Connection, DeviceState, ReadingPage, loopback_url
from desktop.pairing import PairingDialog
from desktop.presentation import local_time, sample_summary, sensor_views
from desktop.stats import StatsClient
from desktop.style import install_window_theme
from desktop.transition import SceneTransition
from greenhouse_net.local import operator_key, operator_url


def label(text="", name=None):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    return widget


def repolish(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.updateGeometry()
    widget.update()


def tone(widget, value):
    if widget.property("tone") != value:
        widget.setProperty("tone", value)
        repolish(widget)


class MainWindow(QMainWindow):
    PAGE_SIZE = 100

    def __init__(self, connection=None, *, settings=None, client=None, auto_connect=True):
        super().__init__()
        self.setWindowTitle("Атлас микроклимата — Умная теплица")
        self.resize(1120, 760)
        self.setMinimumSize(320, 360)
        self.settings = settings if settings is not None else QSettings("Greenhouse", "Monitor")
        self._night = self.settings.value("atlas_theme", "day") == "night"
        self._theme = install_window_theme(self, night=self._night)
        self.client = client if client is not None else ApiClient(self)
        self.connection = connection or Connection()
        self.state: DeviceState | None = None
        self.server_ok = False
        self.offset = 0
        self.total = 0
        self.period: dict[str, str] = {}
        self.last_sample = None
        self._awaiting_snapshot = True
        self._connected_at = datetime.now(UTC)
        self.history_busy = False
        self._history_failed = False
        self._manual_key = self.connection.api_key
        self._selected_pair = False
        self._output_sample = None
        self._poll_count = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.pair_dialog = None
        self._require_device = auto_connect
        self._locked = auto_connect
        self._closing = False
        self.form = ConnectionForm(self.connection, self)
        self.form.hide()
        self.url = self.form.url
        self.device = self.form.device
        self.key = self.form.key
        self.interval = self.form.interval
        self.apply_button = self.form.apply_button
        self.apply_button.clicked.connect(self._apply_form)
        self._build_ui()
        # На версиях Qt с настройкой движения реагируем и на её смену во время импульса.
        accessibility = getattr(QGuiApplication.styleHints(), "accessibility", lambda: None)()
        if hasattr(accessibility, "motionPreferenceChanged"):
            accessibility.motionPreferenceChanged.connect(self._motion_changed)
        self.control.command_requested.connect(self._request_output)
        self.client.command_finished.connect(self._output_finished)
        self.client.state_received.connect(self._state_received)
        self.client.history_received.connect(self._history_received)
        self.client.failed.connect(self._failed)
        self.client.busy_changed.connect(self._busy_changed)
        self._render_state()
        if auto_connect:
            self.centralWidget().setEnabled(False)
            self.refresh_action.setEnabled(False)

    def showEvent(self, event):
        super().showEvent(event)
        if self._locked and self.pair_dialog is None:
            QTimer.singleShot(0, self._start_pairing)

    def _start_pairing(self):
        if self._locked and not self._closing and self.isVisible():
            self.open_pairing()

    def _lock_workspace(self, *, offline=False):
        self._locked = True
        self.centralWidget().setEnabled(False)
        self.refresh_action.setEnabled(False)
        self.timer.stop()
        self.atlas.clear_focus()
        self.client.cancel_all()
        self.control.reset()
        self.history_dialog.close()
        if self.pair_dialog is None:
            self.open_pairing()
        dialog = self.pair_dialog
        dialog.required = True
        dialog.close_button.setToolTip("Выйти из приложения")
        dialog.preferred_device = self.connection.device_id
        if offline:
            dialog.offline_device = self.connection.device_id

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        shell = QVBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self.toolbar = toolbar = QFrame(central)
        toolbar.setObjectName("toolbar")
        self.header = header = QGridLayout(toolbar)
        header.setContentsMargins(24, 9, 24, 9)
        header.setSpacing(9)
        brand = QHBoxLayout()
        brand.addWidget(BrandMark())
        self.brand_title = label("Умная теплица", "brand")
        brand.addWidget(self.brand_title)
        brand.addStretch()
        header.addLayout(brand, 0, 0)
        header.setColumnStretch(0, 1)
        self._stacked = None
        self.navigation = QHBoxLayout()
        self.tabs = QButtonGroup(self)
        self.monitor_button = QPushButton("Мониторинг")
        self.control_button = QPushButton("Управление")
        for index, button in enumerate((self.monitor_button, self.control_button)):
            button.setCheckable(True)
            button.setObjectName("navigation")
            self.tabs.addButton(button, index)
            self.navigation.addWidget(button)
        self.monitor_button.setChecked(True)
        self.actions = actions = QHBoxLayout()
        actions.addStretch()
        self.theme_button = QPushButton()
        self.theme_button.setObjectName("themeButton")
        self.theme_button.setCheckable(True)
        self.theme_button.setAccessibleName("Ночной режим")
        self.theme_button.setChecked(self._night)
        self.theme_button.toggled.connect(self._change_theme)
        actions.addWidget(self.theme_button)
        self.devices_button = QPushButton("Устройства")
        self.devices_button.setObjectName("devicesButton")
        self.devices_button.clicked.connect(self.open_pairing)
        actions.addWidget(self.devices_button)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pages = QStackedWidget()
        shell.addWidget(self.pages, 1)
        self.pages.addWidget(scroll)
        self.control = ControlPanel()
        control_scroll = QScrollArea()
        control_scroll.setFrameShape(QFrame.Shape.NoFrame)
        control_scroll.setWidgetResizable(True)
        control_scroll.setWidget(self.control)
        self.pages.addWidget(control_scroll)
        for page in (scroll, control_scroll):
            page.verticalScrollBar().valueChanged.connect(self._scroll_header)
        self.pages.currentChanged.connect(self._scroll_header)
        self.control.set_night(self._night)
        self.tabs.idClicked.connect(self._switch_page)
        body = QWidget()
        body.setObjectName("monitorBody")
        scroll.setWidget(body)
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        self.atlas = AtlasPlate()
        self.atlas.set_night(self._night)
        self.cards = self.atlas.cards
        self.device_caption = self.atlas.device_caption
        self.body_layout.addWidget(self.atlas, 1)
        self.actions.insertWidget(1, self.atlas.pause)
        for button in (self.atlas.pause, self.theme_button):
            button.setFixedSize(38, 38)
        self.devices_button.setIcon(chip_icon())
        self.devices_button.setAccessibleName("Устройства")
        self.devices_button.setToolTip("Устройства")
        self.stats = StatsClient(self)
        self.stats.received.connect(self._stats_received)
        self.atlas.focus_changed.connect(self._focus_changed)
        self.atlas.history_requested.connect(self._open_day)
        self.transition = SceneTransition(central, self.pages, self.atlas, self.control, self.tabs)
        self.transition.finished.connect(self._update_motion)
        self.control.preview_changed.connect(lambda: self.transition.refresh_preview(1))
        self.atlas.pause.toggled.connect(self._update_motion)
        self.toolbar.raise_()
        self._update_motion()

        self.connection_error = label("", "errorBanner")
        self.connection_error.setWordWrap(True)
        self.connection_error.hide()
        self.body_layout.addWidget(self.connection_error)

        strip = QFrame()
        strip.setObjectName("sampleStrip")
        self.strip_layout = QHBoxLayout(strip)
        self.strip_layout.setContentsMargins(24, 6, 24, 6)
        self.empty = QWidget()
        empty = QVBoxLayout(self.empty)
        empty.setContentsMargins(0, 0, 0, 0)
        empty.setSpacing(2)
        self.empty_title = label("", "sampleStamp")
        self.empty_title.setWordWrap(True)
        self.empty_detail = label("", "hint")
        self.empty_detail.setWordWrap(True)
        empty.addWidget(self.empty_title)
        empty.addWidget(self.empty_detail)
        self.strip_layout.addWidget(self.empty, 1)
        self.status_box = QWidget()
        summary = QHBoxLayout(self.status_box)
        summary.setContentsMargins(0, 0, 0, 0)
        summary.setSpacing(12)
        self.sample_indicator = SampleIndicator()
        self.sample_indicator.setObjectName("sampleIndicator")
        self.atlas.sample_progress.connect(self.sample_indicator.set_progress)
        summary.addWidget(self.sample_indicator)
        captions = QVBoxLayout()
        captions.setSpacing(2)
        self.sample_stamp = label("", "measurementTime")
        self.sample_status = label("", "sampleStatus")
        for caption in (self.sample_stamp, self.sample_status):
            caption.setWordWrap(True)
            captions.addWidget(caption)
        summary.addLayout(captions, 1)
        self.strip_layout.addWidget(self.status_box, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.history_button = QPushButton("История")
        self.history_button.setObjectName("primary")
        self.history_button.clicked.connect(self.open_history)
        buttons.addWidget(self.history_button)
        self.strip_layout.addLayout(buttons)
        self.body_layout.addWidget(strip)

        self.history_dialog = QDialog(self)
        self.history_dialog.setWindowTitle("История измерений")
        self.history_dialog.resize(940, 640)
        self.history_dialog.setMinimumSize(320, 480)
        layout = QVBoxLayout(self.history_dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        history_scroll = QScrollArea()
        history_scroll.setWidgetResizable(True)
        history_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.history = HistoryPanel(night=self._night)
        history_scroll.setWidget(self.history)
        layout.addWidget(history_scroll)
        self.history.close_button.clicked.connect(self.history_dialog.close)
        # Оба представления используют одну страницу, один период и одну модель измерений.
        self.model, self.chart, self.table = (
            self.history.model,
            self.history.chart,
            self.history.table,
        )
        self.start, self.end = self.history.start, self.history.end
        self.period_enabled, self.filter_button = (
            self.history.period_enabled,
            self.history.filter_button,
        )
        self.previous, self.next = self.history.previous, self.history.next
        self.page_status, self.history_status = (
            self.history.page_status,
            self.history.history_status,
        )
        self.metric = self.history.metric
        self.atlas.set_metric(self.metric.currentIndex())
        self.atlas.metric_selected.connect(self.metric.setCurrentIndex)
        self.metric.currentIndexChanged.connect(self.atlas.set_metric)
        self.filter_button.clicked.connect(self.apply_period)
        self.previous.clicked.connect(lambda: self.change_page(-1))
        self.next.clicked.connect(lambda: self.change_page(1))
        self.refresh_action = QAction("Обновить показания", self)
        self.refresh_action.setShortcut(QKeySequence("F5"))
        self.refresh_action.triggered.connect(self.refresh)
        self.addAction(self.refresh_action)
        central.addAction(self.refresh_action)
        central.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.theme_button.setIcon(theme_icon(self._night, QColor("#fffdf3")))
        self._update_header()
        self._update_pager()

    def _switch_page(self, index):
        if self._locked:
            return
        if index == self.pages.currentIndex():
            return
        self.history_dialog.close()
        self.atlas.clear_focus()
        animated = (
            self.isVisible()
            and not self.isMinimized()
            and self._motion_allowed()
            and not self.atlas.pause.isChecked()
            and self.pair_dialog is None
        )
        self.transition.switch(index, animated)
        self.toolbar.raise_()
        self._update_motion()

    def _focus_changed(self, index):
        reading = self.state.latest_reading if self.state else None
        if index < 0 or not reading or not self.server_ok:
            self.stats.cancel()
            if index >= 0:
                self.atlas.set_stats("Сводка недоступна", "")
            return
        self.stats.fetch(self.connection, reading)

    def _stats_received(self, stats):
        index = self.atlas.focus_index
        if index < 0:
            return
        if stats is None:
            self.atlas.set_stats("Сводка недоступна", "")
        elif stats.sample_id == self.last_sample and stats.device_id == self.connection.device_id:
            self.atlas.set_stats(*stats.labels(index))

    def _open_day(self):
        reading = self.state.latest_reading if self.state else None
        if self._locked or not reading:
            return
        end = QDateTime.fromSecsSinceEpoch(ceil(reading.measured_at.timestamp()))
        index = self.atlas.focus_index
        if index >= 0:
            self.metric.setCurrentIndex(
                4 if index == 2 and reading.illuminance_lux is not None else index
            )
        self.period_enabled.setChecked(True)
        self.start.setDateTime(end.addSecs(-86400))
        self.end.setDateTime(end)
        self.apply_period()
        self.history.graph_button.click()
        self.open_history()

    def open_history(self):
        if self._locked:
            return
        self.history_dialog.show()
        self.history_dialog.raise_()
        self.history_dialog.activateWindow()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "strip_layout"):
            self.transition.cancel()
            self._update_header()

    def _scroll_header(self):
        scrolled = self.pages.currentWidget().verticalScrollBar().value() > 0
        if self.toolbar.property("scrolled") != scrolled:
            self.toolbar.setProperty("scrolled", scrolled)
            repolish(self.toolbar)

    def _update_header(self):
        stacked = self.width() < 610
        self.toolbar.setGeometry(0, 0, self.width(), 105 if stacked else 70)
        narrow = 610 <= self.width() < 805 or self.width() < 450
        self.devices_button.setText("" if narrow else " Устройства")
        self.devices_button.setFixedSize(38 if narrow else 142, 38)
        self.header.setSpacing(5 if stacked else 8)
        compact = self.width() < 600
        self.brand_title.setVisible(self.width() >= 370 and not 610 <= self.width() < 730)
        if self._stacked != stacked:
            if self._stacked is not None:
                self.header.removeItem(self.navigation)
                self.header.removeItem(self.actions)
            self._stacked = stacked
            self.header.setColumnStretch(2, 0 if stacked else 1)
            if stacked:
                self.header.addLayout(self.actions, 0, 1)
                self.header.addLayout(self.navigation, 1, 0, 1, 2)
            else:
                self.header.addLayout(self.navigation, 0, 1)
                self.header.addLayout(self.actions, 0, 2)
        margin = round(self.width() * 0.04)
        self.header.setContentsMargins(margin, 7, margin, 7)
        self.strip_layout.setContentsMargins(margin, 9, margin, 9)
        icon_size = 32 if compact else 38
        self.sample_indicator.setFixedSize(icon_size, icon_size)
        self.status_box.layout().setSpacing(7 if compact else 12)
        caption = "Дневной режим" if self._night else "Ночной режим"
        self.strip_layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if self.width() < 425
            else QBoxLayout.Direction.LeftToRight
        )
        self.theme_button.setToolTip(caption)
        self.theme_button.setAccessibleName(caption)

    def _change_theme(self, night):
        self.transition.cancel()
        self._night = night
        self._theme.set_night(night)
        self.history.set_night(night)
        self.atlas.set_night(night)
        self.control.set_night(night)
        self.theme_button.setIcon(theme_icon(night, QColor("#fffdf3")))
        self._update_header()
        self.transition.refresh_preview()
        self.settings.setValue("atlas_theme", "night" if night else "day")

    def _motion_allowed(self):
        accessibility = getattr(QGuiApplication.styleHints(), "accessibility", lambda: None)()
        if hasattr(accessibility, "motionPreference"):
            return accessibility.motionPreference() != Qt.MotionPreference.ReducedMotion
        return bool(self.style().styleHint(QStyle.StyleHint.SH_Widget_Animate, None, self))

    def _motion_changed(self, preference):
        self._update_motion()

    def _update_motion(self):
        enabled = self._motion_allowed() and not self.isMinimized()
        if self.pair_dialog is not None:
            self.pair_dialog.map.set_motion_allowed(enabled)
            enabled = False
        self.atlas.set_motion_allowed(enabled)
        active = enabled and not self.atlas.pause.isChecked()
        self.transition.set_motion_allowed(active)
        self.control.set_motion_allowed(active and not self.transition.isVisible())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == event.Type.WindowStateChange and hasattr(self, "atlas"):
            self._update_motion()

    def _apply_form(self):
        dialog = self.pair_dialog
        if self._require_device and dialog is not None:
            # Изменение параметров запускает проверку пары, а не вход по введённому ID.
            try:
                url = loopback_url(self.url.text().strip())
                if not url or url != loopback_url(operator_url()):
                    raise ValueError("Для поиска укажите локальный адрес сервера сопряжения.")
                candidate = Connection(
                    url,
                    self.device.text().strip(),
                    self.key.text() or operator_key(),
                    self.interval.value(),
                )
            except (ValueError, OSError) as error:
                self.form.connection_error.setText(
                    str(error) if isinstance(error, ValueError) else "Проверьте настройки сервера."
                )
                self.form.connection_error.show()
                return
            self.form.connection_error.hide()
            dialog.restart_search(candidate.server_url, candidate.api_key, candidate.device_id)
            return
        if self.apply_connection() and self.pair_dialog is not None:
            self.pair_dialog.accept()

    def open_pairing(self):
        if self.pair_dialog is not None:
            self.pair_dialog.raise_()
            return
        local_key = ""
        try:
            url = loopback_url(operator_url())
            if url is None:
                raise ValueError("Нужен локальный сервер оператора.")
            local_key = self._manual_key if loopback_url(self.connection.server_url) == url else ""
            key = Connection(url, api_key=local_key or operator_key()).api_key
        except (ValueError, OSError):
            url, key = None, ""
        self.history_dialog.close()
        dialog = PairingDialog(
            url,
            key,
            self,
            connection_form=self.form,
            preferred_device=self.connection.device_id if self._locked else None,
        )
        dialog.manual_key = local_key
        if url is None:
            self.form.connection_error.setText("Проверьте настройки локального сервера сопряжения.")
            self.form.connection_error.show()
        self.pair_dialog = dialog
        self._update_motion()

        def sync_operator():
            # Сервер мог запуститься позже окна или сменить порт после перезапуска.
            if dialog.manual_key:
                return
            current = loopback_url(operator_url())
            if current:
                dialog.base_url = current
                key = operator_key()
                dialog.api_key = key if key.isascii() and key.isprintable() else ""

        def selected(device_id):
            self.url.setText(dialog.base_url)
            self.key.setText(dialog.manual_key)
            self.device.setText(device_id)
            if self.apply_connection(paired=True):
                self._locked = False
                self.centralWidget().setEnabled(True)
                self.refresh_action.setEnabled(True)
                self.monitor_button.setChecked(True)
                self._switch_page(0)

        def released(device_id):
            if device_id == self.connection.device_id and self._selected_pair:
                self._selected_pair = False
                self._lock_workspace()

        def closed():
            self.pair_dialog = None
            self._update_motion()
            dialog.deleteLater()
            if self._locked and not self._closing:
                self.close()

        dialog.search_started.connect(sync_operator)
        dialog.device_released.connect(released)
        dialog.device_selected.connect(selected)
        dialog.finished.connect(closed)
        dialog.show()

    def apply_connection(self, *, paired=False):
        if self._locked and not paired:
            return False
        try:
            url = self.url.text().strip().rstrip("/")
            key = self.key.text()
            local_url = loopback_url(url)
            if local_url:
                url = local_url
                if not key and url == loopback_url(operator_url()):
                    key = operator_key()
            connection = Connection(
                url,
                self.device.text().strip(),
                key,
                self.interval.value(),
            )
        except (OSError, ValueError) as error:
            message = (
                "Не удалось прочитать настройки локального сервера."
                if isinstance(error, OSError)
                else str(error)
            )
            self.form.connection_error.setText(message)
            self.form.connection_error.show()
            if self.pair_dialog is None:
                self.connection_error.setText(message)
                self.connection_error.show()
                self._show_workspace()
            return False
        self.form.connection_error.hide()
        self.connection_error.hide()
        self._manual_key = self.key.text()
        self._selected_pair = paired
        self._history_failed = False
        self.timer.stop()
        self.transition.cancel()
        self.atlas.clear_focus()
        self.stats.cancel()
        self.atlas.stop_animation()
        if (connection.server_url, connection.device_id) != (
            self.connection.server_url,
            self.connection.device_id,
        ):
            self.history_dialog.close()
        self.control.reset()
        self._output_sample = None
        self.client.configure(connection)
        self.connection = connection
        for name, value in (
            ("server_url", connection.server_url),
            ("device_id", connection.device_id),
            ("interval_seconds", connection.interval_seconds),
        ):
            self.settings.setValue(name, value)
        self.state = None
        self.server_ok = False
        self.last_sample = None
        self._awaiting_snapshot = True
        self._connected_at = datetime.now(UTC)
        self.offset = self.total = self._poll_count = 0
        self.model.replace([])
        self.chart.set_rows([])
        self._render_state()
        self.history_status.setText("Загрузка истории…")
        self.timer.start(connection.interval_seconds * 1000)
        self.refresh()
        return True

    def poll(self):
        self.client.fetch_state()
        self._poll_count += 1
        # История на первой странице обновляется примерно раз в 10 секунд,
        # в том числе при доставке старых показаний из очереди Pi.
        if self.offset == 0 and self._poll_count * self.connection.interval_seconds >= 10:
            self._poll_count = 0
            self.load_history()

    def refresh(self):
        self.client.fetch_state()
        self.load_history()

    def load_history(self):
        self.client.fetch_history(offset=self.offset, limit=self.PAGE_SIZE, **self.period)

    def apply_period(self):
        period = {}
        if self.period_enabled.isChecked():
            if self.start.dateTime() > self.end.dateTime():
                self.history_status.setText("Начало периода должно быть не позже окончания")
                tone(self.history_status, "error")
                return
            period = {
                "start": datetime.fromtimestamp(
                    self.start.dateTime().toSecsSinceEpoch(), UTC
                ).isoformat(),
                "end": datetime.fromtimestamp(
                    self.end.dateTime().toSecsSinceEpoch(), UTC
                ).isoformat(),
            }
        self.period = period
        self.offset = 0
        self._clear_history()
        self.load_history()

    def change_page(self, direction):
        self.offset = max(0, self.offset + direction * self.PAGE_SIZE)
        self._clear_history()
        self.load_history()

    def _clear_history(self):
        self.model.replace([])
        self.chart.set_rows([])
        self.history_status.setText("Загрузка истории…")
        self._update_pager()

    def _state_received(self, state):
        if (
            self._require_device
            and self._selected_pair
            and not self._locked
            and (
                (state is not None and not state.online)
                or (state is None and self.state is not None)
            )
        ):
            self._lock_workspace(offline=True)
            return
        old = self.state.latest_reading if self.state else None
        if (
            old
            and state
            and state.latest_reading
            and old.sample_id != state.latest_reading.sample_id
        ):
            for card in self.cards:
                card.remember_value()
        self.state = state
        self.server_ok = True
        self.connection_error.hide()
        self._render_state()
        reading = state.latest_reading if state else None
        first_snapshot = self._awaiting_snapshot
        self._awaiting_snapshot = False
        if reading and reading.sample_id != self.last_sample:
            self.last_sample = reading.sample_id
            if self.atlas.focus_index >= 0:
                self._focus_changed(self.atlas.focus_index)
            # При открытии сохранённая выборка задаёт исходный кадр.
            arrived_live = not first_snapshot or reading.received_at >= self._connected_at
            if (
                arrived_live
                and self.isVisible()
                and not self.isMinimized()
                and self._motion_allowed()
            ):
                self.atlas.play_sample()
            if self.offset == 0:
                self.load_history()

    def _can_control(self):
        state = self.state
        reading = state.latest_reading if state else None
        now = datetime.now(UTC)
        return bool(
            self._selected_pair
            and not self._locked
            and self.server_ok
            and state
            and state.online
            and reading
            # Ошибка датчика не делает свежий отчёт о выходах устаревшим.
            and -5 <= (now - reading.measured_at).total_seconds() <= 15
            and -5 <= (now - reading.received_at).total_seconds() <= 15
            and reading.outputs
            and "servo_angle" in reading.outputs.model_fields_set
        )

    def _request_output(self, actuator, value):
        if self._can_control() and self.client.submit_command(actuator, value):
            self.control.set_pending(actuator, value)

    def _output_finished(self, actuator, value, status, error):
        self.control.finish_command(actuator, value, status, error)
        self.client.fetch_state()

    def _render_state(self):
        available = self._can_control()
        self.control.set_available(available)
        if available:
            sample = self.state.latest_reading
            if sample.sample_id != self._output_sample:
                self._output_sample = sample.sample_id
                # При повторной доставке отчёт мог быть снят до исполнения команды.
                confirmed = self.client.last_light_completed_at
                self.control.set_outputs(
                    sample.outputs.light,
                    sample.outputs.servo_angle,
                    update_light=confirmed is None or sample.measured_at > confirmed,
                )

        for card, view in zip(
            self.cards, sensor_views(self.state, server_ok=self.server_ok), strict=True
        ):
            card.show_view(view)
        summary, level = sample_summary(self.state, server_ok=self.server_ok)
        self.sample_status.setText(summary)
        tone(self.sample_status, level)
        tone(self.sample_indicator, level)
        reading = self.state.latest_reading if self.state else None
        now = datetime.now().astimezone()
        moment = reading.measured_at.astimezone() if reading else now
        self.device_caption.setText(f"{self.connection.device_id}  ·  {moment:%d.%m.%Y}")
        if reading:
            day = "" if moment.date() == now.date() else f" {moment:%d.%m.%Y}"
            self.sample_stamp.setText(f"Последний замер{day} в {moment:%H:%M:%S}")
            server = "доступен" if self.server_ok else "нет ответа"
            pi = "подключена" if self.state.online else "отключена"
            if not self.server_ok:
                pi = "состояние неизвестно"
            details = (
                f"Сервер — {server}\nRaspberry Pi — {pi}\n"
                f"Последняя связь с теплицей — {local_time(self.state.last_seen_at)}\n"
                f"Измерено — {local_time(reading.measured_at)}\n"
                f"Получено сервером — {local_time(reading.received_at)}"
            )
            self.status_box.setToolTip(details)
            self.status_box.setAccessibleDescription(details)
        self._show_workspace()
        self.transition.refresh_preview(0)

    def _show_workspace(self):
        reading = self.state.latest_reading if self.state else None
        has_history = bool(
            reading or self.total or self.period or self.offset or self._history_failed
        )
        self.atlas.set_has_reading(reading is not None)
        self.sample_stamp.setVisible(reading is not None)
        self.status_box.setVisible(reading is not None)
        self.history_button.setEnabled(has_history)
        if not has_history:
            self.history_dialog.close()
        self.empty.setVisible(reading is None)
        waiting = self._selected_pair or self.state is not None
        if not self.server_ok:
            failed = not self.connection_error.isHidden()
            self.empty_title.setText(
                "Нет данных от сервера" if failed else "Подключаемся к серверу…"
            )
            self.empty_detail.setText(
                "Проверьте адрес и ключ в параметрах подключения."
                if failed
                else "Ожидаем ответ API."
            )
        elif waiting:
            self.empty_title.setText("Ожидаем первое измерение")
            self.empty_detail.setText("Здесь появятся температура, влажность воздуха и освещение.")
        else:
            self.empty_title.setText("Подключите теплицу")
            self.empty_detail.setText("Подключите Raspberry Pi к сети и откройте «Устройства».")

    def _history_received(self, page: ReadingPage):
        self._history_failed = False
        self.offset, self.total = page.offset, page.total
        self.model.replace(page.items)
        self.chart.set_rows(page.items)
        if page.items:
            oldest = min(row.measured_at for row in page.items).astimezone()
            newest = max(row.measured_at for row in page.items).astimezone()
            if oldest.date() == newest.date() and oldest.utcoffset() == newest.utcoffset():
                period = f"{oldest:%d.%m.%Y} · {oldest:%H:%M:%S}–{newest:%H:%M:%S}"
            else:
                period = f"{local_time(oldest)} — {local_time(newest)}"
            self.history_status.setText(period)
            self.history_status.setToolTip(f"{local_time(oldest)} — {local_time(newest)}")
        else:
            self.history_status.setToolTip("")
            self.history_status.setText(
                "Нет записей за выбранный период"
                if self.period
                else "История пуста. Ожидаем показания от Raspberry Pi."
            )
        tone(self.history_status, "muted")
        self._update_pager()
        self._show_workspace()

    def _failed(self, endpoint, message):
        if endpoint.startswith("command:"):
            return
        if endpoint == "state":
            self.server_ok = False
            if self._require_device and self._selected_pair and not self._locked:
                self._lock_workspace(offline=True)
                return
            self.connection_error.setText(message + ". Повторим запрос автоматически.")
            self.connection_error.show()
            self._render_state()
        else:
            self._history_failed = True
            self.history_status.setToolTip("")
            cached = " Показана ранее загруженная страница." if self.model.rows else ""
            self.history_status.setText(message + "." + cached)
            tone(self.history_status, "error")
            self._show_workspace()

    def _busy_changed(self, endpoint, busy):
        if endpoint == "state" and not busy and self.server_ok:
            self.connection_error.hide()
        if endpoint == "history":
            self.history_busy = busy
            self._update_pager()

    def _update_pager(self):
        first = self.offset + 1 if self.model.rows else 0
        last = self.offset + len(self.model.rows)
        self.page_status.setText(
            f"Записи {first}–{last} из {self.total}" if self.total else "Записей нет"
        )
        self.previous.setEnabled(self.offset > 0 and not self.history_busy)
        self.next.setEnabled(self.offset + self.PAGE_SIZE < self.total and not self.history_busy)

    def closeEvent(self, event):
        self._closing = True
        if self.pair_dialog is not None:
            self.pair_dialog.reject()
        self.timer.stop()
        self.transition.cancel()
        self.atlas.clear_focus()
        self.stats.cancel()
        self.atlas.stop_animation()
        self.history_dialog.close()
        self.client.close()
        self.settings.sync()
        super().closeEvent(event)
