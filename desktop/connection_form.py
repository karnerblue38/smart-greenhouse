"""Параметры подключения монитора, доступные в диалоге устройств."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)

from desktop.models import Connection


class ConnectionForm(QWidget):
    def __init__(self, connection: Connection, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 6, 0, 6)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.url = QLineEdit(connection.server_url)
        self.device = QLineEdit(connection.device_id)
        self.key = QLineEdit(connection.api_key)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Не задан")
        self.key.setToolTip("Ключ хранится только до закрытия приложения")
        self.interval = QSpinBox()
        self.interval.setRange(2, 60)
        self.interval.setSuffix(" с")
        self.interval.setValue(connection.interval_seconds)
        for caption, field in (
            ("Адрес API", self.url),
            ("ID устройства", self.device),
            ("API-ключ", self.key),
            ("Интервал опроса", self.interval),
        ):
            field.setAccessibleName(caption)
            form.addRow(caption, field)
        self.connection_error = QLabel()
        self.connection_error.setTextFormat(Qt.TextFormat.PlainText)
        self.connection_error.setWordWrap(True)
        self.connection_error.setProperty("tone", "error")
        self.connection_error.hide()
        form.addRow(self.connection_error)
        self.apply_button = QPushButton("Применить")
        self.apply_button.setAutoDefault(False)
        form.addRow(self.apply_button)
