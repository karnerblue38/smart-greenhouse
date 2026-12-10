"""Сводка для выбранного замера. Не изменяет страницу и фильтр окна истории."""

from typing import Literal
from uuid import UUID

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest

from desktop.models import Connection, Reading, ResponseModel, loopback_url
from desktop.presentation import number


class MetricStats(ResponseModel):
    minimum: float | None
    maximum: float | None
    change_hour: float | None


class DailyStats(ResponseModel):
    device_id: str
    sample_id: UUID
    temperature_c: MetricStats
    air_humidity_pct: MetricStats
    light: MetricStats
    light_unit: Literal["raw", "lux"]

    def labels(self, index: int) -> tuple[str, str]:
        metric = (self.temperature_c, self.air_humidity_pct, self.light)[index]
        raw = index == 2 and self.light_unit == "raw"
        unit = ("°C", "п. п.", "отсч." if raw else "лк")[index]

        def fmt(value):
            return number(value, 0 if raw or (index == 1 and value.is_integer()) else 1)

        delta = "Нет данных за час"
        if metric.change_hour is not None:
            change = round(metric.change_hour, 0 if raw else 1) or 0.0
            delta = f"{'+' if change > 0 else ''}{fmt(change)} {unit} за час"
        limits = "Нет данных за сутки"
        if metric.minimum is not None and metric.maximum is not None:
            limits = f"Мин. {fmt(metric.minimum)}   Макс. {fmt(metric.maximum)}"
        return delta, limits


class StatsClient(QObject):
    received = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._manager = QNetworkAccessManager(self)
        self._reply = None
        self._key = None
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._expire)

    def _expire(self):
        if self._reply is not None:
            self._reply.abort()

    def cancel(self):
        self._timeout.stop()
        reply, self._reply = self._reply, None
        self._key = None
        if reply is not None:
            reply.abort()

    def fetch(self, connection: Connection, reading: Reading):
        key = (connection, reading.sample_id)
        if self._key == key:
            return
        self.cancel()
        if connection.device_id != reading.device_id:
            self.received.emit(None)
            return
        self._key = key
        proxy = QNetworkProxy.ProxyType
        self._manager.setProxy(
            QNetworkProxy(
                proxy.NoProxy if loopback_url(connection.server_url) else proxy.DefaultProxy
            )
        )
        url = QUrl(f"{connection.device_url}/readings/summary?sample_id={reading.sample_id}")
        request = QNetworkRequest(url)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if connection.api_key:
            request.setRawHeader(b"X-API-Key", connection.api_key.encode("ascii"))
        reply = self._manager.get(request)
        self._reply = reply
        reply.setReadBufferSize(16385)
        reply.readyRead.connect(lambda: reply.abort() if reply.bytesAvailable() > 16384 else None)
        reply.finished.connect(lambda: self._finish(reply, reading))
        self._timeout.start(5000)

    def _finish(self, reply, reading):
        reply.deleteLater()
        if self._reply is not reply:
            return
        self._reply = self._key = None
        self._timeout.stop()
        if (
            reply.error() == QNetworkReply.NetworkError.NoError
            and reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200
            and reply.bytesAvailable() <= 16384
        ):
            try:
                stats = DailyStats.model_validate_json(bytes(reply.readAll()))
                if (
                    stats.device_id == reading.device_id
                    and stats.sample_id == reading.sample_id
                    and (stats.light_unit == "lux") == (reading.illuminance_lux is not None)
                ):
                    self.received.emit(stats)
                    return
            except ValueError:
                pass
        self.received.emit(None)
