"""Локальный имитатор теплицы для демонстрационного сеанса на одном ПК."""

import argparse
import logging
import signal
from contextlib import ExitStack
from itertools import cycle
from pathlib import Path
from threading import Event

from greenhouse_net.discovery import Discovery
from raspberry.collector import Collector
from raspberry.config import ClientConfig
from raspberry.errors import ConfigurationError
from raspberry.identity import BindingStore, Identity
from raspberry.outbox import Outbox
from raspberry.outputs import SimulatedOutputs
from raspberry.pairing import PairedTransport, serve_pairing
from raspberry.service import MonitoringClient, Uploader

logger = logging.getLogger(__name__)


class SimulatedSensor:
    def __init__(self, values):
        self._values = cycle(values)

    def read(self):
        return next(self._values)

    def close(self):
        pass


def run(session: Path, stop: Event) -> int:
    identity_dir = session / "kit" / "device"
    identity = Identity.load(identity_dir)
    state = session / "sim-state"
    config = ClientConfig(
        server_url=None,
        device_id=identity.device_id,
        queue_path=state / "outbox.sqlite3",
        binding_path=state / "binding.json",
        identity_dir=identity_dir,
        max_pending=200,
        sample_interval_seconds=3,
        retry_max_seconds=3,
    )
    store = BindingStore(config.binding_path)
    queue = Outbox(config.queue_path, identity.device_id, config.max_pending)
    collector = Collector(
        SimulatedSensor([(23, 58), (24, 57), (25, 55), (26, 54), (25, 56), (24, 57)]),
        SimulatedSensor([360, 480, 640, 760, 650, 490]),
        {"dark_raw": 100, "bright_raw": 900},
    )
    loopback = "127.0.0.1"
    with ExitStack() as stack:
        stack.callback(collector.close)
        port = stack.enter_context(serve_pairing(identity, identity_dir, store, 0, host=loopback))
        discovery = Discovery(
            "device",
            identity.device_uuid,
            port,
            device_id=identity.device_id,
            interfaces=[loopback],
        )
        stack.callback(discovery.close)
        discovery.start()
        uploader = Uploader(queue, PairedTransport(store, discovery, config), config)
        logger.info("Демонстрационная теплица %s запущена", identity.device_id)
        outputs = SimulatedOutputs()
        stack.callback(outputs.close)
        MonitoringClient(collector, uploader, config, outputs).run(stop)
        return int(uploader.fatal_error is not None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session_dir", type=Path, help="Каталог сеанса с комплектом kit/device")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Пока пользователь вводит код, оставляем подсказку demo.py видимой в терминале.
    logging.getLogger("raspberry.service").setLevel(logging.ERROR)
    stop = Event()
    signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        signals.append(signal.SIGBREAK)
    with ExitStack() as stack:
        for signum in signals:
            previous = signal.signal(signum, lambda *_: stop.set())
            stack.callback(signal.signal, signum, previous)
        try:
            return run(args.session_dir.resolve(), stop)
        except (ConfigurationError, OSError) as exc:
            logger.error("Не удалось запустить демонстрационную теплицу: %s", exc)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
