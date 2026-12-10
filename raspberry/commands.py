"""Последовательное исполнение команд активной пары без повтора движения."""

import logging
import time
from datetime import UTC, datetime
from uuid import UUID

from raspberry.errors import RetryableDeliveryError

logger = logging.getLogger(__name__)


def target(command):
    actuator = command["actuator"]
    if (
        actuator == "light"
        and type(command.get("enabled")) is bool
        and command.get("angle") is None
    ):
        return actuator, command["enabled"]
    angle = command.get("angle")
    if (
        actuator == "servo"
        and type(angle) is int
        and 0 <= angle <= 180
        and command.get("enabled") is None
    ):
        return actuator, angle
    raise ValueError("Неподдерживаемая команда GPIO")


class CommandWorker:
    def __init__(self, transport, outputs, outbox):
        self.transport = transport
        self.outputs = outputs
        self.outbox = outbox
        self.binding = None
        self.last_ok = None
        self.fatal_error = None

    def _apply(self, command, expires):
        cid = command["id"]
        now = datetime.now(UTC)
        if expires <= now:
            return None
        result = self.outbox.reserve_command(cid, now.timestamp(), expires.timestamp())
        if result is not None:
            return result
        try:
            actuator, value = target(command)
            if (expires - datetime.now(UTC)).total_seconds() <= (1 if actuator == "servo" else 0):
                raise ValueError("Недостаточно времени до истечения команды")
            self.outputs.apply(actuator, value)
            result = {"status": "succeeded"}
        except (KeyError, ValueError, TypeError, RuntimeError, OSError) as exc:
            logger.warning("Команда %s отклонена: %s", cid, exc)
            result = {
                "status": "failed",
                "error": "Проверьте команду, срок действия и подключение GPIO",
            }
        self.outbox.save_result(cid, result)
        return result

    def poll(self, stop):
        store = self.transport.store
        binding = store.current()
        if binding != self.binding:
            self.outputs.safe_off()
            self.binding = binding
            self.last_ok = None
        if binding is None:
            return
        commands = self.transport.commands(binding)
        if not isinstance(commands, list) or len(commands) > 1:
            raise RetryableDeliveryError("Неверный ответ очереди команд")
        self.last_ok = time.monotonic()
        if not commands:
            return
        command = commands[0]
        try:
            cid = str(UUID(command["id"]))
            expires = datetime.fromisoformat(command["expires_at"])
            if (
                cid != command["id"]
                or expires.tzinfo is None
                or command["device_id"] != self.transport.device_id
                or command["status"] != "pending"
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise RetryableDeliveryError("Неверный формат команды") from exc
        # Не допускаем замену пары между проверкой и записью выхода.
        with store.lock:
            if stop.is_set() or store.current() != binding:
                return
            result = self._apply(command, expires)
        if result and not stop.is_set() and store.current() == binding:
            self.transport.report(binding, cid, result)

    def run(self, stop):
        try:
            while not stop.is_set():
                try:
                    self.poll(stop)
                except RetryableDeliveryError as exc:
                    if self.last_ok is not None and time.monotonic() - self.last_ok >= 10:
                        self.outputs.safe_off()
                        self.last_ok = None
                        logger.warning("Связь потеряна, выходы отключены: %s", exc)
                stop.wait(1)
        except Exception as error:
            self.fatal_error = error
            logger.exception("Остановка обработчика команд")
            stop.set()
        finally:
            self.outputs.safe_off()
