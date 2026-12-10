"""Ручные команды, повтор доставки и сбои на стороне Raspberry Pi без GPIO."""

import sys
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from raspberry.collector import Collector
from raspberry.commands import CommandWorker
from raspberry.config import ClientConfig
from raspberry.errors import ConfigurationError, RetryableDeliveryError
from raspberry.identity import Binding, BindingStore
from raspberry.outbox import Outbox
from raspberry.outputs import SimulatedOutputs
from raspberry.sensors import load_sensors
from raspberry.service import MonitoringClient, Uploader


@pytest.fixture
def rig(tmp_path):
    config = ClientConfig(None, tmp_path / "outbox.sqlite3", control_enabled=True)
    store = BindingStore(tmp_path / "binding.json")
    binding = Binding(str(uuid4()), "f" * 64, "a" * 64)
    store.bind(binding)
    command = dict(
        id=str(uuid4()),
        device_id=config.device_id,
        status="pending",
        actuator="servo",
        angle=90,
        expires_at=(datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
    )
    transport = SimpleNamespace(
        store=store,
        device_id=config.device_id,
        commands=Mock(return_value=[command]),
        report=Mock(),
    )
    outputs = Mock(wraps=SimulatedOutputs())
    outbox = Outbox(config.queue_path, config.device_id, 10)
    worker = CommandWorker(transport, outputs, outbox)
    return SimpleNamespace(
        config=config,
        worker=worker,
        transport=transport,
        command=command,
        outputs=outputs,
        store=store,
        binding=binding,
        stop=Event(),
        outbox=outbox,
    )


def test_lost_ack_restart_only_resends_result(rig):
    r = rig
    r.transport.report.side_effect = [RetryableDeliveryError("offline"), None]
    with pytest.raises(RetryableDeliveryError):
        r.worker.poll(r.stop)
    assert r.outputs.snapshot()["servo_angle"] == 90
    reopened = Outbox(r.config.queue_path, r.config.device_id, 10)
    CommandWorker(r.transport, r.outputs, reopened).poll(r.stop)
    r.outputs.apply.assert_called_once_with("servo", 90)
    assert r.transport.report.call_count == 2
    r.transport.report.assert_called_with(r.binding, r.command["id"], {"status": "succeeded"})


def test_interrupted_movement_is_not_repeated(rig):
    r = rig
    now = datetime.now(UTC).timestamp()
    r.outbox.reserve_command(r.command["id"], now, now + 30)
    r.worker.poll(r.stop)
    r.outputs.apply.assert_not_called()
    assert r.transport.report.call_args.args[-1]["status"] == "failed"


@pytest.mark.parametrize(
    "changes",
    [
        {"angle": True},
        {"angle": -1},
        {"angle": 181},
        {"angle": 45.5},
        {"actuator": "pump"},
        {"actuator": "light", "enabled": 1, "angle": None},
        {"enabled": True},
    ],
)
def test_invalid_output_never_touches_driver(rig, changes):
    rig.command.update(changes)
    rig.worker.poll(rig.stop)
    rig.outputs.apply.assert_not_called()
    assert rig.transport.report.call_args.args[-1]["status"] == "failed"


def test_expired_and_unbound_do_not_move(rig):
    r = rig
    r.command["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    r.worker.poll(r.stop)
    r.outputs.apply.assert_not_called()
    r.transport.report.assert_not_called()
    r.command["expires_at"] = (datetime.now(UTC) + timedelta(seconds=10)).isoformat()

    def detach(binding):
        r.store.unbind(binding.server_uuid)
        return [r.command]

    r.transport.commands.side_effect = detach
    r.worker.poll(r.stop)
    r.outputs.apply.assert_not_called()
    r.transport.report.assert_not_called()


def test_light_and_partial_telemetry_without_dht(rig, monkeypatch):
    r = rig
    r.command.update(actuator="light", enabled=True, angle=None)
    r.worker.poll(r.stop)
    spi = Mock()
    spi.xfer2.return_value = [0, 1, 2]
    monkeypatch.setitem(sys.modules, "spidev", SimpleNamespace(SpiDev=lambda: spi))
    monkeypatch.setitem(sys.modules, "adafruit_dht", None)
    collector = Collector(*load_sensors(r.config))
    client = MonitoringClient(
        collector, Uploader(r.outbox, r.transport, r.config), r.config, r.outputs
    )
    payload = client.sample()
    assert payload["light_raw"] == 258
    assert payload["temperature_c"] is None and payload["air_humidity_pct"] is None
    assert "dht11" in payload["sensor_errors"]
    assert r.outbox.pending(1)[0]["outputs"] == {"light": True, "servo_angle": None}
    r.store.unbind(r.binding.server_uuid)
    r.worker.poll(r.stop)
    assert r.outputs.snapshot()["light"] is False
    collector.close()


def test_gpio_failure_reported(rig):
    rig.outputs.apply.side_effect = OSError("GPIO")
    rig.worker.poll(rig.stop)
    result = rig.transport.report.call_args.args[-1]
    assert result["status"] == "failed" and result["error"]


@pytest.mark.parametrize("pin", [17, 18])
def test_conflicting_bcm_is_rejected(tmp_path, pin):
    with pytest.raises(ConfigurationError, match="BCM17/18"):
        ClientConfig(None, tmp_path / "outbox", dht_bcm=pin, control_enabled=True)


def test_loss_of_command_channel_turns_off_led(rig, monkeypatch):
    r = rig
    r.command.update(actuator="light", enabled=True, angle=None)
    now = 0
    monkeypatch.setattr("raspberry.commands.time", SimpleNamespace(monotonic=lambda: now))
    r.transport.commands.side_effect = [
        [r.command],
        RetryableDeliveryError(),
        RetryableDeliveryError(),
    ]
    snapshots = []

    def wait(_):
        nonlocal now
        snapshots.append(r.outputs.snapshot()["light"])
        now += 5
        if len(snapshots) == 3:
            r.stop.set()

    monkeypatch.setattr(r.stop, "wait", wait)
    r.worker.run(r.stop)
    assert snapshots == [True, True, False]
    assert r.worker.fatal_error is None
