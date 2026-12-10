"""Асинхронный Qt HTTP-клиент с отменой и общим сроком каждого запроса."""

import json
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlencode
from uuid import UUID, uuid4

from pydantic import ValidationError
from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest

from desktop.models import CommandReply, Connection, DeviceState, ReadingPage, loopback_url


@dataclass
class Pending:
    reply: QNetworkReply
    timer: QTimer
    connection: Connection
    query: dict[str, str]
    body: bytearray = field(default_factory=bytearray)
    failure: str | None = None


@dataclass
class CommandTask:
    payload: dict
    timer: QTimer
    deadline: float
    command_id: UUID | None = None
    retries: int = 0

    def stop(self):
        self.timer.stop()
        self.timer.deleteLater()


class ApiClient(QObject):
    command_finished = pyqtSignal(str, object, str, str)
    state_received = pyqtSignal(object)  # DeviceState либо None для неизвестного устройства.
    history_received = pyqtSignal(object)  # ReadingPage
    failed = pyqtSignal(str, str)  # state, history или command:<канал>.
    busy_changed = pyqtSignal(str, bool)

    def __init__(self, parent=None, *, timeout_ms=5000, max_response_bytes=2 * 1024 * 1024):
        super().__init__(parent)
        self.manager = QNetworkAccessManager(self)
        self.connection = Connection()
        self.timeout_ms = timeout_ms
        self.max_response_bytes = max_response_bytes
        self._pending: dict[str, Pending] = {}
        self._closed = False
        self._commands: dict[str, CommandTask] = {}
        self.last_light_completed_at = None
        self.failed.connect(self._command_error)

    def configure(self, connection: Connection):
        self.cancel_all()
        self.last_light_completed_at = None
        proxy = (
            QNetworkProxy.ProxyType.NoProxy
            if loopback_url(connection.server_url)
            else QNetworkProxy.ProxyType.DefaultProxy
        )
        self.manager.setProxy(QNetworkProxy(proxy))
        self.connection = connection

    def fetch_state(self):
        # Медленный запрос не размножается при очередном тике таймера.
        if "state" not in self._pending:
            self._get("state", {})

    def fetch_history(self, *, offset=0, limit=100, start=None, end=None):
        query = {"limit": str(limit), "offset": str(offset)}
        if start is not None:
            query["start"] = start
        if end is not None:
            query["end"] = end
        current = self._pending.get("history")
        if current is not None and current.query == query:
            return
        self._cancel("history")
        self._get("history", query)

    def submit_command(self, actuator, value):
        endpoint = f"command:{actuator}"
        if self._closed or endpoint in self._commands:
            return False
        if actuator == "light" and type(value) is bool:
            fields = {"enabled": value}
        elif actuator == "servo" and type(value) is int and 0 <= value <= 180:
            fields = {"angle": value}
        else:
            return False
        payload = {
            "request_id": str(uuid4()),
            "actuator": actuator,
            "ttl_seconds": 15,
            **fields,
        }
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._send_command(endpoint))
        self._commands[endpoint] = CommandTask(payload, timer, monotonic() + 21)
        self._send_command(endpoint)
        return True

    def _send_command(self, endpoint):
        task = self._commands.get(endpoint)
        if task is None or endpoint in self._pending:
            return
        if monotonic() >= task.deadline:
            self._end_command(endpoint, "unknown", "Нет подтверждения от теплицы")
        elif task.command_id is None:
            self._request(endpoint, {}, "commands", task.payload)
        else:
            self._request(endpoint, {}, f"commands/{task.command_id}")

    def _command_error(self, endpoint, message):
        task = self._commands.get(endpoint)
        if task is None:
            return
        # При потере ответа на POST повторяем тот же request_id только один раз.
        if task.retries < 1 and monotonic() < task.deadline:
            task.retries += 1
            task.timer.start(500)
        else:
            self._end_command(endpoint, "unknown", message)

    def _command_reply(self, endpoint, payload):
        reply = CommandReply.model_validate(payload)
        task = self._commands[endpoint]
        cmd = task.payload
        if (
            reply.device_id != self.connection.device_id
            or str(reply.request_id) != cmd["request_id"]
            or reply.actuator != cmd["actuator"]
            or reply.enabled != cmd.get("enabled")
            or reply.angle != cmd.get("angle")
            or (task.command_id and task.command_id != reply.id)
        ):
            raise ValueError("Ответ на другую команду")
        task.command_id = reply.id
        task.retries = 0
        if reply.status == "pending":
            task.timer.start(450)
        else:
            if reply.actuator == "light" and reply.status == "succeeded":
                self.last_light_completed_at = reply.completed_at
            self._end_command(endpoint, reply.status, reply.error or "")

    def _end_command(self, endpoint, status, error):
        task = self._commands.pop(endpoint)
        task.stop()
        cmd = task.payload
        self.command_finished.emit(
            cmd["actuator"], cmd.get("enabled", cmd.get("angle")), status, error
        )

    def cancel_all(self):
        for task in self._commands.values():
            task.stop()
        self._commands.clear()
        for endpoint in list(self._pending):
            self._cancel(endpoint)

    def close(self):
        self._closed = True
        self.cancel_all()

    def _cancel(self, endpoint):
        pending = self._pending.pop(endpoint, None)
        if pending is not None:
            pending.timer.stop()
            pending.reply.abort()
            self.busy_changed.emit(endpoint, False)

    def _get(self, endpoint, query):
        if self._closed:
            return
        path = "state" if endpoint == "state" else "readings"
        self._request(endpoint, query, path)

    def _request(self, endpoint, query, path, body=None):
        url = QUrl(f"{self.connection.device_url}/{path}")
        # QUrlQuery не экранирует '+', а ASGI разбирает его как пробел.
        # urlencode сохраняет часовой пояс ISO 8601 через %2B.
        if query:
            url.setQuery(urlencode(query))
        request = QNetworkRequest(url)
        request.setRawHeader(b"Accept", b"application/json")
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if self.connection.api_key:
            request.setRawHeader(b"X-API-Key", self.connection.api_key.encode("ascii"))
        if body is None:
            reply = self.manager.get(request)
        else:
            request.setRawHeader(b"Content-Type", b"application/json")
            reply = self.manager.post(request, json.dumps(body).encode())
        timer = QTimer(self)
        timer.setSingleShot(True)
        pending = Pending(reply, timer, self.connection, query)
        self._pending[endpoint] = pending
        reply.readyRead.connect(lambda: self._read(endpoint, pending))
        reply.finished.connect(lambda: self._finish(endpoint, pending))
        timer.timeout.connect(
            lambda: self._abort(endpoint, pending, "Сервер не ответил за отведённое время")
        )
        timer.start(self.timeout_ms)
        self.busy_changed.emit(endpoint, True)

    def _abort(self, endpoint, pending, reason):
        if self._pending.get(endpoint) is pending:
            pending.failure = reason
            pending.reply.abort()

    def _read(self, endpoint, pending):
        if self._pending.get(endpoint) is not pending:
            return
        pending.body.extend(bytes(pending.reply.readAll()))
        if len(pending.body) > self.max_response_bytes:
            self._abort(endpoint, pending, "Ответ сервера превышает допустимый размер")

    def _finish(self, endpoint, pending):
        pending.timer.stop()
        pending.timer.deleteLater()
        reply = pending.reply
        reply.deleteLater()
        if self._pending.get(endpoint) is not pending:
            return  # Отменённый ответ не меняет новое подключение/страницу.
        pending.body.extend(bytes(reply.readAll()))
        self._pending.pop(endpoint)
        self.busy_changed.emit(endpoint, False)
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if pending.failure:
            self.failed.emit(endpoint, pending.failure)
            return
        if len(pending.body) > self.max_response_bytes:
            self.failed.emit(endpoint, "Ответ сервера превышает допустимый размер")
            return
        if status is None:
            self.failed.emit(endpoint, "Нет связи с сервером. Проверьте адрес и запуск API")
            return
        if endpoint in self._commands and 400 <= status < 500:
            self._end_command(endpoint, "failed", f"Команда отклонена сервером (HTTP {status})")
            return
        if status == 401:
            self.failed.emit(endpoint, "HTTP 401: укажите правильный API-ключ")
            return
        try:
            payload = json.loads(pending.body)
            if (
                endpoint == "state"
                and status == 404
                and payload == {"detail": "Устройство ещё не обращалось к серверу"}
            ):
                self.state_received.emit(None)
                return
            if status != 200 and not (endpoint in self._commands and status == 201):
                self.failed.emit(endpoint, f"Сервер вернул HTTP {status}")
                return
            if reply.error() != QNetworkReply.NetworkError.NoError:
                raise ValueError("Ответ не завершён")
            if endpoint in self._commands:
                self._command_reply(endpoint, payload)
            elif endpoint == "state":
                state = DeviceState.model_validate(payload)
                if state.device_id != pending.connection.device_id or (
                    state.latest_reading is not None
                    and state.latest_reading.device_id != pending.connection.device_id
                ):
                    raise ValueError("Чужое устройство")
                self.state_received.emit(state)
            else:
                page = ReadingPage.model_validate(payload)
                if (
                    page.offset != int(pending.query["offset"])
                    or page.limit != int(pending.query["limit"])
                    or len(page.items) > page.limit
                    or page.total < len(page.items)
                    or any(row.device_id != pending.connection.device_id for row in page.items)
                ):
                    raise ValueError("Несогласованная страница")
                self.history_received.emit(page)
        except (ValueError, ValidationError, TypeError):
            self.failed.emit(endpoint, f"Некорректный ответ API (HTTP {status})")
