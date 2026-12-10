"""Сбор показаний не блокируется сетевыми повторами."""

import logging
from threading import Event, Thread

from raspberry.collector import Collector
from raspberry.commands import CommandWorker
from raspberry.config import ClientConfig
from raspberry.errors import PermanentDeliveryError, RetryableDeliveryError
from raspberry.outbox import Outbox
from raspberry.transport import HTTPTransport

logger = logging.getLogger(__name__)


class Uploader:
    def __init__(self, outbox: Outbox, transport: HTTPTransport, config: ClientConfig):
        self.outbox, self.transport, self.config = outbox, transport, config
        self.ready = Event()
        self.fatal_error: Exception | None = None

    def flush(self, stop: Event | None = None) -> int:
        sent = 0
        for payload in self.outbox.pending(self.config.batch_size):
            if stop is not None and stop.is_set():
                break
            self.transport.send(payload)
            self.outbox.acknowledge(payload["sample_id"])
            logger.debug("Пакет %s подтверждён сервером", payload["sample_id"])
            sent += 1
        return sent

    def run(self, stop: Event) -> None:
        delay = self.config.retry_initial_seconds
        try:
            while not stop.is_set():
                try:
                    sent = self.flush(stop)
                except RetryableDeliveryError as error:
                    logger.warning("%s; повтор через %.1f с", error, delay)
                    if stop.wait(delay):
                        break
                    delay = min(delay * 2, self.config.retry_max_seconds)
                    continue
                delay = self.config.retry_initial_seconds
                if sent < self.config.batch_size:
                    self.ready.wait(timeout=1)
                    self.ready.clear()
        except PermanentDeliveryError as error:
            self.fatal_error = error
            logger.error("%s", error)
            stop.set()
        except Exception as error:
            # Программная/дисковая ошибка останавливает клиент, а не теряется в потоке.
            self.fatal_error = error
            logger.exception("Отправитель остановлен из-за непредвиденной ошибки")
            stop.set()


class MonitoringClient:
    def __init__(
        self, collector: Collector, uploader: Uploader, config: ClientConfig, outputs=None
    ):
        self.collector, self.uploader, self.config = collector, uploader, config
        self.outputs = outputs
        self.commands = (
            CommandWorker(uploader.transport, outputs, uploader.outbox) if outputs else None
        )

    def sample(self) -> dict:
        payload = self.collector.collect()
        if self.outputs is not None:
            payload["outputs"] = self.outputs.snapshot()
        dropped = self.uploader.outbox.enqueue(payload)
        if dropped:
            logger.warning(
                "Очередь заполнена: удалено старых неподтверждённых пакетов: %s", dropped
            )
        if payload.get("sensor_errors"):
            logger.warning("Ошибки датчиков: %s", payload["sensor_errors"])
        else:
            logger.debug(
                "Измерение: %.1f °C, %.1f %%, АЦП %s",
                payload["temperature_c"],
                payload["air_humidity_pct"],
                payload["light_raw"],
            )
        self.uploader.ready.set()
        return payload

    def run(self, stop: Event) -> None:
        thread = Thread(
            target=self.uploader.run, args=(stop,), name="greenhouse-uploader", daemon=True
        )
        thread.start()
        worker = None
        try:
            if self.commands:
                worker = Thread(
                    target=self.commands.run, args=(stop,), name="greenhouse-commands", daemon=True
                )
                worker.start()
            # Пауза после инициализации/включения датчиков перед первым чтением.
            if stop.wait(1):
                return
            while not stop.is_set():
                self.sample()
                # Интервал после конца чтения исключает быстрый повтор DHT после ошибки.
                if stop.wait(self.config.sample_interval_seconds):
                    break
        finally:
            stop.set()
            self.uploader.ready.set()
            if worker:
                worker.join()
                if self.commands.fatal_error:
                    self.uploader.fatal_error = self.commands.fatal_error
            thread.join(timeout=self.config.request_timeout_seconds * 2 + 2)
            if thread.is_alive():
                logger.warning("Отправка ещё завершается; пакет остаётся в дисковой очереди")
