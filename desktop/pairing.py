"""Сопряжение с Raspberry Pi по восьмизначному коду."""

import json
import os
import re
from uuid import UUID

from PyQt6.QtCore import QPoint, QRegularExpression, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QRegularExpressionValidator
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from desktop.models import loopback_url
from desktop.pairing_map import PairingMap

_STYLE = """
#pairOverlay { background: transparent; }
#pairPanel { background: #101e1a; border: 1px solid #40564c; border-radius: 15px; }
#pairPanel QScrollArea, #pairBody { background: #101e1a; border-radius: 14px; }
#pairPanel QLabel { color: #eff6ec; background: transparent; }
#pairPanel #pairTitle { font-size: 19px; font-weight: 600; }
#pairPanel #pairHeading { font-size: 26px; font-weight: 600; }
#pairPanel #pairStatus { color: #c0d1c8; font-size: 16px; }
#pairFooter { border-top: 1px solid #30473e; }
#pairPanel QPushButton, #pairPanel QToolButton {
    background: transparent; color: #c6dacf; border: 1px solid transparent;
    border-radius: 7px; padding: 8px 12px; min-height: 24px; font-size: 15px; font-weight: 600;
}
#pairPanel QToolButton, #pairPanel #pairClose { font-size: 23px; padding: 4px; min-width: 30px; }
#pairPanel QPushButton:hover, #pairPanel QToolButton:hover { background: #243c32; }
#pairPanel #pairPrimary, #pairPanel #primary { background: #a8f6ce; color: #10231c; }
#pairPanel #pairPrimary:hover, #pairPanel #primary:hover { background: #c4ffdc; }
#pairPanel QPushButton:disabled, #pairPanel #pairPrimary:disabled,
#pairPanel QToolButton:disabled {color:#81978a; background:transparent; }
#pairPanel #pairPrimary:disabled { background:#29463a; color:#b0c6ba; }
#pairPanel QPushButton:focus, #pairPanel QToolButton:focus,
#pairPanel #pairPrimary:focus { border-color: #ffc480; }
#pairPanel QListWidget { background:#0a1914; border:1px solid #385047; color:#e8f1e9; }
#pairPanel QListWidget::item { border-bottom:1px solid #30473e; padding:6px 9px; }
#pairPanel QListWidget::item:selected { background:#224539; color:#bfffdc; }
#pairPanel QLineEdit, #pairPanel QSpinBox {
    background:#192e26; color:#f1fff5; border:1px solid #517361;
}
#pairPanel #pairCode {
    background:#0a1914; color:#d8ffea; border:1px solid #517361; border-radius:9px;
    padding:8px; selection-background-color:#a8f6ce; selection-color:#10231c;
}
#pairPanel #pairCode:focus { border-color:#a8f6ce; }
#pairPanel QLabel[tone="error"] { color:#ffc480; }
"""


def _display_id(value):
    # Разрешаем перенос длинного идентификатора только в тексте подсказок.
    return "\u200b".join(value[i : i + 12] for i in range(0, len(value), 12))


class PairingDialog(QDialog):
    device_selected = pyqtSignal(str)
    device_released = pyqtSignal(str)
    search_started = pyqtSignal()
    timeout_ms = 15000
    max_bytes = 256 * 1024

    def __init__(
        self, base_url, api_key, parent=None, *, connection_form=None, preferred_device=None
    ):
        super().__init__(parent)
        self.base_url = loopback_url(base_url or "")
        if self.base_url is None and connection_form is None:
            raise ValueError("Для сопряжения нужен локальный сервер оператора.")
        self.api_key = api_key
        self.preferred_device = preferred_device
        self.manual_key = ""
        self.offline_device = None
        self.required = preferred_device is not None
        self.retry_timer = QTimer(self)
        self.retry_timer.setSingleShot(True)
        self.retry_timer.setInterval(3000)
        self.retry_timer.timeout.connect(self.refresh)
        self.advance_timer = QTimer(self)
        self.advance_timer.setSingleShot(True)
        self.advance_timer.timeout.connect(self._select)
        self.manager = QNetworkAccessManager(self)
        self.manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self.reply = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timeout)
        self.finished.connect(self._cancel)
        self.setWindowTitle("Сопряжение устройств")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setObjectName("pairOverlay")
        self.setStyleSheet(_STYLE)
        self.stage = "idle"
        self._revoke = False
        self._target = None
        self.connection_form = connection_form
        self._background = None
        if parent:
            # Уменьшаем снимок один раз. На фоне карты остаётся мягкий силуэт атласа.
            self._background = parent.grab().scaledToWidth(
                max(1, parent.width() // 7), Qt.TransformationMode.SmoothTransformation
            )

        overlay = QVBoxLayout(self)
        overlay.setSizeConstraint(QVBoxLayout.SizeConstraint.SetNoConstraint)
        overlay.setContentsMargins(8, 8, 8, 8)
        self.panel = QFrame()
        self.panel.setObjectName("pairPanel")
        self.panel.setMaximumWidth(606)
        overlay.addWidget(self.panel)
        overlay.setAlignment(self.panel, Qt.AlignmentFlag.AlignCenter)
        frame = QVBoxLayout(self.panel)
        frame.setContentsMargins(1, 1, 1, 1)
        frame.setSpacing(0)
        header = QHBoxLayout()
        header.setContentsMargins(18, 9, 12, 9)
        self.title = QLabel("Сопряжение устройств")
        self.title.setObjectName("pairTitle")
        self.title.setWordWrap(True)
        header.addWidget(self.title, 1)
        self.settings_toggle = QToolButton()
        self.settings_toggle.setText("⚙")
        self.settings_toggle.setCheckable(True)
        self.settings_toggle.setToolTip("Параметры подключения")
        self.settings_toggle.setAccessibleName("Параметры подключения")
        self.settings_toggle.setVisible(connection_form is not None)
        header.addWidget(self.settings_toggle)
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("pairClose")
        self.close_button.setAccessibleName("Закрыть")
        self.close_button.clicked.connect(self.reject)
        header.addWidget(self.close_button)
        frame.addLayout(header)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        frame.addWidget(self.scroll, 1)
        body = QWidget()
        body.setObjectName("pairBody")
        self.scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.content = QWidget()
        layout.addWidget(self.content)
        column = QVBoxLayout(self.content)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.map = PairingMap()
        column.addWidget(self.map)
        info = QVBoxLayout()
        info.setContentsMargins(16, 14, 16, 14)
        info.setSpacing(10)
        info.addStretch()
        self.heading = QLabel()
        self.heading.setObjectName("pairHeading")
        self.status = QLabel()
        self.status.setObjectName("pairStatus")
        for label in (self.heading, self.status):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setMinimumWidth(1)
            info.addWidget(label)
        self.list = QListWidget()
        self.list.setObjectName("deviceList")
        self.list.setAccessibleName("Обнаруженные и сопряжённые устройства")
        self.list.setFixedHeight(110)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._selection_changed)
        info.addWidget(self.list)
        self.code_input = QLineEdit()
        self.code_input.setObjectName("pairCode")
        self.code_input.setAccessibleName("Код сопряжения, 8 цифр")
        self.code_input.setPlaceholderText("0000 0000")
        self.code_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code_input.setMaximumWidth(310)
        self.code_input.setMinimumWidth(1)
        self.code_input.setInputMethodHints(
            Qt.InputMethodHint.ImhDigitsOnly | Qt.InputMethodHint.ImhSensitiveData
        )
        font = self.code_input.font()
        font.setPixelSize(26)
        font.setWeight(QFont.Weight.DemiBold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 4)
        self.code_input.setFont(font)
        self.code_input.setValidator(
            QRegularExpressionValidator(QRegularExpression("[0-9]{4} ?[0-9]{4}"), self.code_input)
        )
        self.code_input.textChanged.connect(self._code_changed)
        self.code_input.returnPressed.connect(self._confirm)
        info.addWidget(self.code_input, alignment=Qt.AlignmentFlag.AlignHCenter)
        info.addStretch()
        column.addLayout(info, 1)

        self.management = QHBoxLayout()
        self.management.setContentsMargins(10, 0, 10, 4)
        self.delete_button = QPushButton("Разорвать пару…")
        self.delete_button.clicked.connect(lambda: self._begin(revoke=True))
        self.management.addWidget(self.delete_button)
        column.addLayout(self.management)
        self.footer = QFrame()
        self.footer.setObjectName("pairFooter")
        self.action_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.footer)
        self.action_layout.setContentsMargins(14, 12, 14, 12)
        self.refresh_button = QPushButton("Искать снова")
        self.refresh_button.clicked.connect(lambda: self.refresh())
        self.back_button = QPushButton("Назад")
        self.back_button.clicked.connect(self._selection_changed)
        self.cancel_button = QPushButton("Отмена")
        self.cancel_button.clicked.connect(self.reject)
        self.pair_button = QPushButton("Связать")
        self.pair_button.clicked.connect(self._begin)
        self.confirm_button = QPushButton("Создать пару")
        self.confirm_button.clicked.connect(self._confirm)
        self.select_button = QPushButton("К мониторингу")
        self.select_button.clicked.connect(self._select)
        self.action_layout.addWidget(self.refresh_button)
        self.action_layout.addWidget(self.back_button)
        self.action_layout.addStretch()
        for button in (
            self.cancel_button,
            self.pair_button,
            self.confirm_button,
            self.select_button,
        ):
            self.action_layout.addWidget(button)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_button.setObjectName("pairPrimary")
        self.select_button.setObjectName("pairPrimary")
        column.addWidget(self.footer)
        if connection_form is not None:
            self._form_parent = connection_form.parentWidget()
            layout.addWidget(connection_form)
            connection_form.hide()
            self.settings_toggle.toggled.connect(self._toggle_settings)
            self.finished.connect(self._return_form)
        if parent:
            self.resize(parent.size())
        else:
            self.resize(660, 640)
        if self.required:
            self.close_button.setToolTip("Выйти из приложения")
        if self.base_url:
            self.refresh()
        else:
            self._error("Не удалось прочитать параметры локального сервера сопряжения.")
        if connection_form is not None:
            self.settings_toggle.setChecked(
                not self.base_url or not connection_form.connection_error.isHidden()
            )

    def paintEvent(self, event):
        painter = QPainter(self)
        if self._background is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(self.rect(), self._background)
        painter.fillRect(self.rect(), QColor(3, 12, 9, 172))

    def showEvent(self, event):
        super().showEvent(event)
        if self.parentWidget():
            self.move(self.parentWidget().mapToGlobal(QPoint(0, 0)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "confirm_button"):
            self._fit_panel()

    def _fit_panel(self):
        width = min(606, self.width() - 16)
        settings = self.settings_toggle.isChecked()
        compact = width < 510
        self.action_layout.setDirection(
            QBoxLayout.Direction.BottomToTop if compact else QBoxLayout.Direction.LeftToRight
        )
        self.management.setDirection(
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        self.map.setFixedHeight(176 if compact or self.stage == "owner" else 234)
        extra = 0
        if self.stage in {"found", "active", "saved"}:
            extra += 116 if self.list.count() > 1 else 0
            extra += 54 if not self.delete_button.isHidden() else 0
        desired = 504 + extra + (68 if compact else 0)
        if settings:
            desired = 500
        self.panel.setFixedSize(width, min(self.height() - 16, desired))

    def restart_search(self, url, key, device_id):
        self._cancel()
        self.base_url = url
        self.api_key = key
        self.manual_key = self.connection_form.key.text()
        self.preferred_device = device_id
        self.settings_toggle.setChecked(False)
        if self.reply is None:
            self.refresh()

    def _toggle_settings(self, expanded):
        if expanded:
            self.retry_timer.stop()
            self.advance_timer.stop()
        elif self.stage in {"empty", "error", "saved", "active"}:
            self.refresh()
        self.title.setText("Параметры подключения" if expanded else "Сопряжение устройств")
        self.content.setVisible(not expanded)
        self.connection_form.setVisible(expanded)
        self._fit_panel()

    def _return_form(self):
        self.connection_form.hide()
        self.connection_form.setParent(self._form_parent)

    def _current(self):
        row = self.list.currentItem()
        return row.data(Qt.ItemDataRole.UserRole) if row else {}

    def _selection_changed(self):
        item = self._current()
        if not item or self.reply is not None:
            return
        device = _display_id(item["device_id"])
        if item.get("status") == "active" and not item["discovered"]:
            self._stage(
                "saved",
                "Ищем сохранённую теплицу",
                f"«{device}» пока нет в сети. Проверьте питание и кабель.",
            )
        elif item.get("status") == "active":
            self._stage("active", "Теплица подключена", f"«{device}». Пара уже создана.")
        elif item.get("status") == "revoking":
            self._stage(
                "saved",
                "Ожидаем отвязки",
                f"Для «{device}» запрошен разрыв пары. Повторите поиск, чтобы проверить результат.",
            )
        elif item.get("status") == "pending":
            self._stage(
                "found" if item["discovered"] else "saved",
                "Пара пока не подтверждена",
                f"Проверьте подключение «{device}» и повторите попытку.",
            )
        elif item["discovered"]:
            self._stage("found", "Теплица найдена", f"Связать «{device}» с этим компьютером?")
        else:
            self._stage(
                "saved",
                "Устройство недоступно",
                f"Проверьте питание и подключение «{device}» к сети.",
            )

    def _stage(self, stage, title, note):
        self.advance_timer.stop()
        self.retry_timer.stop()
        previous_stage = self.stage
        self.stage = stage
        item = self._current()
        self.code_input.setText("")
        if stage not in {"owner", "linking", "releasing", "success"}:
            self._target = None
        self.heading.setText(title)
        self.status.setText(note)
        self.heading.setStyleSheet("color:#a8f6ce" if stage == "success" else "")
        choosing = stage in {"found", "active", "saved"}
        self.settings_toggle.setEnabled(stage not in {"owner", "linking", "releasing", "success"})
        self.list.setVisible(choosing and self.list.count() > 1)
        self.list.setEnabled(choosing)
        self.code_input.setVisible(stage == "owner")
        self.back_button.setVisible(stage == "owner")
        self.confirm_button.setVisible(stage == "owner")
        self.confirm_button.setEnabled(False)
        self.refresh_button.setVisible(choosing or stage in {"error", "empty"})
        self.refresh_button.setEnabled(bool(self.base_url) and self.reply is None)
        self.cancel_button.setVisible(stage in {"search", "linking", "releasing", "error", "empty"})
        self.cancel_button.setText(
            "Выйти" if self.required else ("Отмена" if stage == "search" else "Закрыть")
        )
        self.select_button.setVisible(stage == "active")
        self.select_button.setEnabled(stage == "active")
        self.pair_button.setVisible(stage in {"active", "found"} and item.get("discovered", False))
        self.pair_button.setEnabled(not self.pair_button.isHidden())
        self.pair_button.setText("Сопрячь заново…" if stage == "active" else "Связать")
        self.pair_button.setObjectName("pairPrimary" if stage == "found" else "pairAgain")
        self.pair_button.style().unpolish(self.pair_button)
        self.pair_button.style().polish(self.pair_button)
        revocable = choosing and item.get("status") in {"active", "pending", "revoking"}
        self.delete_button.setVisible(revocable)
        self.delete_button.setEnabled(revocable)
        visual = {"empty": "idle", "saved": "idle", "releasing": "idle"}.get(stage, stage)
        self.map.setToolTip(item.get("device_id", ""))
        self.map.set_stage(visual, item.get("device_id", ""))
        if not self.settings_toggle.isChecked():
            if stage == "owner":
                self.code_input.setFocus()
            elif stage == "active":
                self.select_button.setFocus()
            elif stage == "found" and self.list.count() == 1:
                self.pair_button.setFocus()
        self._fit_panel()
        if stage == "success":
            self.advance_timer.start(self.map.success_delay_ms())
        elif self.preferred_device is not None and not self.settings_toggle.isChecked():
            if stage in {"empty", "saved"} or (
                stage == "error" and self.base_url and previous_stage == "search"
            ):
                self.retry_timer.start()

    def _error(self, message):
        self._stage("error", "Ошибка подключения", message)

    def _cancel(self):
        self.code_input.setText("")
        self.advance_timer.stop()
        self.retry_timer.stop()
        self.timer.stop()
        reply, self.reply = self.reply, None
        if reply is not None:
            reply.abort()

    def _timeout(self):
        self._cancel()
        self._error("Истекло время ожидания. Обновите список, чтобы проверить результат.")

    def _request(self, method, path, on_success, body=None):
        request = QNetworkRequest(QUrl(f"{self.base_url}/api/v1/{path}"))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setRawHeader(b"Accept", b"application/json")
        if self.api_key:
            request.setRawHeader(b"X-API-Key", self.api_key.encode("ascii"))
        if body is None:
            reply = self.manager.get(request)
        else:
            request.setRawHeader(b"Content-Type", b"application/json")
            reply = self.manager.sendCustomRequest(request, method, json.dumps(body).encode())
        self.reply = reply
        reply.setReadBufferSize(self.max_bytes + 1)

        def overflow():
            if self.reply is reply and reply.bytesAvailable() > self.max_bytes:
                self._cancel()
                self._error("Слишком большой ответ API.")

        def finished():
            reply.deleteLater()
            if self.reply is not reply:
                return
            self.reply = None
            self.timer.stop()
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if status not in (200, 201, 204) or reply.error() != QNetworkReply.NetworkError.NoError:
                if method in {b"PUT", b"DELETE"} and status in {403, 429}:
                    message = (
                        "Неверный код. Проверьте 8 цифр и повторите попытку."
                        if status == 403
                        else "Слишком много попыток. Повторите через минуту."
                    )
                    self._show_code(message)
                    return
                errors = {
                    401: "Проверьте ключ оператора в настройках подключения.",
                    403: "Доступ отклонён. Проверьте права оператора.",
                    404: "Устройство или служба сопряжения недоступны. Проверьте запуск сервера.",
                    409: "Устройство или состояние пары изменилось. Обновите список.",
                    422: "Сервер отклонил данные сопряжения.",
                    503: "Устройство недоступно. Проверьте питание и кабель.",
                }
                self._error(
                    errors.get(
                        status,
                        f"Ошибка запроса (HTTP {status})."
                        if status
                        else "Локальный сервер недоступен.",
                    )
                )
                return
            try:
                raw = bytes(reply.readAll())
                on_success(json.loads(raw) if raw else None)
            except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
                self._error("Некорректный ответ API сопряжения. Обновите список.")

        reply.readyRead.connect(overflow)
        reply.finished.connect(finished)
        self.timer.start(self.timeout_ms)

    def refresh(self, message=""):
        if self.reply is not None or not self.base_url:
            return
        self.search_started.emit()
        self._stage(
            "search", "Ищем теплицу", "Подключите Raspberry Pi к той же сети, что и компьютер."
        )
        previous = self.list.currentItem()
        selected = previous.data(Qt.ItemDataRole.UserRole)["device_uuid"] if previous else None
        self.list.clear()

        def discovered(response):
            devices = self._rows(response, discovered=True)

            def paired(response):
                for uuid, item in self._rows(response, discovered=False).items():
                    if uuid in devices and devices[uuid]["device_id"] != item["device_id"]:
                        raise ValueError
                    devices[uuid] = {**item, "discovered": uuid in devices}
                labels = {
                    "active": "Сопряжено",
                    "pending": "Ожидает подтверждения",
                    "revoking": "Ожидает отвязки",
                    "revoked": "Пара отозвана",
                }
                available = [
                    row
                    for row in devices.values()
                    if row["discovered"] and row["status"] == "active"
                ]
                preferred = next(
                    (row for row in available if row["device_id"] == self.preferred_device), None
                )
                if preferred is None and len(available) == 1 and self.offline_device is None:
                    preferred = available[0]
                auto = self.preferred_device is not None and preferred is not None
                wanted = preferred["device_uuid"] if auto else selected
                if wanted not in devices:
                    wanted = next((uid for uid, row in devices.items() if row["discovered"]), None)
                selected_index = 0
                for index, row in enumerate(
                    sorted(devices.values(), key=lambda row: row["device_id"])
                ):
                    status = labels.get(row.get("status"), "Обнаружено в сети")
                    item = QListWidgetItem(
                        f"{row['device_id']}\n{status} · {row['device_uuid'][:8]}"
                    )
                    item.setToolTip(f"{row['device_id']}\n{row['device_uuid']}\n{status}")
                    item.setData(Qt.ItemDataRole.UserRole, row)
                    self.list.addItem(item)
                    if row["device_uuid"] == wanted:
                        selected_index = index
                if devices:
                    self.list.setCurrentRow(selected_index)
                    if auto and not self.settings_toggle.isChecked() and self.stage == "active":
                        self.status.setText("Открываем мониторинг…")
                        self.advance_timer.start(900)
                else:
                    self._stage(
                        "empty",
                        "Устройства не найдены",
                        "Проверьте питание и подключение Raspberry Pi к сети.",
                    )
                if message:
                    self.status.setText(message)

            self._request(b"GET", "pairings", paired)

        self._request(b"GET", "discovered-devices", discovered)

    @staticmethod
    def _rows(response, *, discovered):
        result = {}
        if not isinstance(response["items"], list):
            raise ValueError
        for row in response["items"]:
            uuid = str(UUID(row["device_uuid"]))
            if uuid in result or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", row["device_id"]):
                raise ValueError
            result[uuid] = dict(
                device_uuid=uuid,
                device_id=row["device_id"],
                discovered=discovered,
                status=None if discovered else row["status"],
            )
        return result

    def _select(self):
        if not self.isVisible() or self.settings_toggle.isChecked():
            return
        if self.stage == "success":
            device = self._target["device_id"]
        elif self.stage == "active" and self._current().get("discovered"):
            device = self._current()["device_id"]
        else:
            return
        if self.stage == "active" and device == self.offline_device:
            # Запись mDNS может оставаться в кэше после отключения питания.
            self._stage("search", "Проверяем связь", "Ждём ответа теплицы.")

            def checked(response):
                if response["device_id"] != device or response["online"] is not True:
                    self._stage(
                        "saved",
                        "Нет связи с теплицей",
                        "Проверьте питание и сетевой кабель. Поиск продолжится автоматически.",
                    )
                    return
                self.device_selected.emit(device)
                self.accept()

            self._request(b"GET", f"devices/{device}/state", checked)
            return
        self.device_selected.emit(device)
        self.accept()

    def _begin(self, *, revoke=False):
        self._target = self._current()
        self._revoke = revoke
        self._show_code()

    def _show_code(self, error=""):
        device = _display_id(self._target["device_id"])
        prompt = (
            "Введите 8 цифр из терминала, где запущен demo.py."
            if os.environ.get("GREENHOUSE_DEMO") == "1"
            else f"Введите 8 цифр с карточки теплицы «{device}»."
        )
        self.confirm_button.setText("Разорвать пару" if self._revoke else "Создать пару")
        self._stage(
            "owner",
            "Разрыв пары" if self._revoke else "Код сопряжения",
            error or prompt,
        )

    def _code_changed(self):
        self.confirm_button.setEnabled(
            self.stage == "owner" and self.code_input.hasAcceptableInput()
        )

    def _confirm(self):
        if (
            self.stage != "owner"
            or self.reply is not None
            or not self.code_input.hasAcceptableInput()
        ):
            return
        uuid, device_id = self._target["device_uuid"], self._target["device_id"]
        body = {
            "device_uuid": uuid,
            "device_id": device_id,
            "code": self.code_input.text().replace(" ", ""),
        }
        if self._revoke:
            self._release(body)
            return
        self._stage("linking", "Создаём пару", "Ждём подтверждения от Raspberry Pi.")

        def complete(response):
            if (response["device_uuid"], response["device_id"], response["status"]) != (
                uuid,
                device_id,
                "active",
            ):
                raise ValueError
            self._stage(
                "success",
                "Пара создана",
                f"«{_display_id(device_id)}» подключена. Открываем мониторинг…",
            )

        self._request(b"PUT", f"pairings/{uuid}", complete, body)

    def _release(self, body):
        device_id = body["device_id"]
        answer = QMessageBox.question(
            self,
            "Разорвать пару",
            f"Отозвать доступ устройства {device_id} к этому серверу?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or not self.isVisible():
            self.code_input.setText("")
            self.code_input.setFocus()
            return
        self._stage("releasing", "Разрываем пару", "Ждём подтверждения от Raspberry Pi.")

        def released(_):
            self.device_released.emit(device_id)
            self.refresh(f"Пара с {_display_id(device_id)} удалена.")

        self._request(
            b"DELETE",
            f"pairings/{body['device_uuid']}",
            released,
            body,
        )
