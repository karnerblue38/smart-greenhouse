"""CLI мониторинга и ручного управления. Режим --check-config не открывает GPIO, SPI или сеть."""

import argparse
import logging
import os
import signal
import sqlite3
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from threading import Event

from raspberry.collector import Collector
from raspberry.config import ClientConfig
from raspberry.errors import ConfigurationError, PermanentDeliveryError, RetryableDeliveryError
from raspberry.outbox import Outbox
from raspberry.sensors import load_sensors
from raspberry.service import MonitoringClient, Uploader
from raspberry.transport import HTTPTransport

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Мониторинг и ручное управление теплицей на Raspberry Pi"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().with_name("config.toml"),
        help="Путь к TOML; по умолчанию config.toml рядом с модулем клиента",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--check-config", action="store_true", help="Проверить настройки без GPIO/сети"
    )
    modes.add_argument(
        "--once", action="store_true", help="Один цикл измерения и одна пачка отправки"
    )
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stack = ExitStack()
    collector = None
    stop = Event()
    previous_handlers = {}
    try:
        config = ClientConfig.load(arguments.config)
        identity = None
        if config.server_url is None:
            from raspberry.identity import Identity

            identity = Identity.load(config.identity_dir)
            config = replace(config, device_id=identity.device_id)
        if arguments.check_config:
            logger.info(
                "Конфигурация корректна: %s → %s",
                config.device_id,
                config.server_url or "автопоиск",
            )
            return 0
        # Ручной запуск и служба на Pi 3 используют одну фабрику GPIO Zero.
        os.environ.setdefault("GPIOZERO_PIN_FACTORY", "rpigpio")
        dht, light = load_sensors(config)
        collector = Collector(dht, light, config.light_calibration)
        queue = Outbox(config.queue_path, config.device_id, config.max_pending)
        if identity:
            from raspberry.pairing import paired_transport

            transport = stack.enter_context(paired_transport(config, identity))
        else:
            transport = HTTPTransport(config)
        uploader = Uploader(queue, transport, config)
        outputs = None
        if identity and config.control_enabled and not arguments.once:
            from gpiozero.exc import GPIOZeroError

            from raspberry.outputs import GPIOOutputs

            try:
                outputs = GPIOOutputs()
            except (ImportError, RuntimeError, GPIOZeroError) as exc:
                raise ConfigurationError("Проверьте GPIO Zero и доступ к BCM17/18") from exc
            stack.callback(outputs.close)
        client = MonitoringClient(collector, uploader, config, outputs)
        for number in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[number] = signal.signal(number, lambda *_: stop.set())
        if arguments.once:
            if stop.wait(1):
                return 0
            payload = client.sample()
            try:
                uploader.flush(stop)
            except (RetryableDeliveryError, PermanentDeliveryError) as error:
                logger.error("%s", error)
                return 1
            return int(bool(payload.get("sensor_errors")) or queue.count() > 0)
        client.run(stop)
        return 1 if uploader.fatal_error is not None else 0
    except ConfigurationError as error:
        logger.error("%s", error)
        return 2
    except (OSError, sqlite3.Error) as error:
        logger.error("Ошибка устройства или дисковой очереди: %s", error)
        return 1
    except KeyboardInterrupt:
        stop.set()
        return 0
    finally:
        stop.set()
        stack.close()
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)
        if collector is not None:
            try:
                collector.close()
            except (RuntimeError, OSError):
                logger.exception("Не удалось штатно освободить датчики")


if __name__ == "__main__":
    raise SystemExit(main())
