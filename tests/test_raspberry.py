"""Изолированные проверки клиента: оборудование и сеть заменены тестовыми адаптерами."""

import io
import json
import logging
import sqlite3
from dataclasses import replace
from threading import Event, Thread
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient

from raspberry.collector import Collector
from raspberry.config import ClientConfig
from raspberry.errors import (
    ConfigurationError,
    PermanentDeliveryError,
    RetryableDeliveryError,
    SensorReadError,
)
from raspberry.main import main
from raspberry.outbox import Outbox
from raspberry.sensors import DHT11Sensor, MCP3008Sensor, load_sensors
from raspberry.service import MonitoringClient, Uploader
from raspberry.transport import HTTPTransport
from server.app.config import Settings
from server.app.main import create_app
from server.app.schemas import ReadingCreate


@pytest.fixture
def config(tmp_path):
    return ClientConfig(server_url="http://127.0.0.1:8000", queue_path=tmp_path / "outbox.sqlite3")


def collector(dht=None, light=None, calibration=None):
    return Collector(
        dht or Mock(read=Mock(return_value=(24, 60))),
        light or Mock(read=Mock(return_value=500)),
        calibration,
    )


def test_collector_matches_real_api_and_keeps_real_zero():
    reading = collector(
        dht=Mock(read=Mock(return_value=(0, 0))),
        light=Mock(read=Mock(return_value=0)),
    ).collect()
    validated = ReadingCreate.model_validate(reading)
    assert validated.temperature_c == 0
    assert validated.air_humidity_pct == 0
    assert validated.light_raw == 0
    assert validated.illuminance_lux is None
    assert validated.light_percent is None
    assert "outputs" not in reading


def test_partial_dht_failure_and_recovery_keep_light_and_new_attempts():
    dht = Mock(read=Mock(side_effect=[SensorReadError("CRC test error"), (25, 62)]))
    station = collector(dht=dht)
    failed, recovered = station.collect(), station.collect()
    ReadingCreate.model_validate(failed)
    ReadingCreate.model_validate(recovered)
    assert failed["temperature_c"] is None
    assert failed["air_humidity_pct"] is None
    assert failed["light_raw"] == 500
    assert failed["sensor_errors"] == {"dht11": "CRC test error"}
    assert recovered["temperature_c"] == 25
    assert "sensor_errors" not in recovered
    assert failed["sample_id"] != recovered["sample_id"]


def test_light_failure_omits_calibration_and_preserves_dht():
    reading = collector(
        light=Mock(read=Mock(side_effect=SensorReadError("SPI test error"))),
        calibration={"dark_raw": 100, "bright_raw": 900},
    ).collect()
    ReadingCreate.model_validate(reading)
    assert reading["temperature_c"] == 24
    assert reading["light_raw"] is None
    assert "light_calibration" not in reading
    assert reading["sensor_errors"] == {"light": "SPI test error"}


def test_both_failures_are_valid_error_record_not_zero():
    reading = collector(
        dht=Mock(read=Mock(side_effect=SensorReadError("DHT test error"))),
        light=Mock(read=Mock(side_effect=SensorReadError("SPI test error"))),
    ).collect()
    ReadingCreate.model_validate(reading)
    assert reading["temperature_c"] is None
    assert reading["air_humidity_pct"] is None
    assert reading["light_raw"] is None
    assert set(reading["sensor_errors"]) == {"dht11", "light"}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, "24", 126])
def test_invalid_driver_temperature_is_logged_without_blocking_light(value):
    reading = collector(dht=Mock(read=Mock(return_value=(value, 60)))).collect()
    ReadingCreate.model_validate(reading)
    assert reading["temperature_c"] is None
    assert reading["light_raw"] == 500


def test_programming_errors_are_not_disguised_as_sensor_failures():
    station = collector(dht=Mock(read=Mock(side_effect=AttributeError("test bug"))))
    with pytest.raises(AttributeError):
        station.collect()


def test_dht_driver_reads_pair_and_releases_gpio():
    device = Mock(read=Mock(return_value=(24, 60)))
    factory = Mock(return_value=device)
    sensor = DHT11Sensor(factory)
    assert sensor.read() == (24, 60)
    factory.assert_called_once()
    sensor.close()
    sensor.close()
    device.close.assert_called_once()


def test_dht_runtime_error_does_not_read_old_humidity():
    device = Mock(read=Mock(side_effect=RuntimeError("checksum test failure")))
    with pytest.raises(SensorReadError, match="checksum"):
        DHT11Sensor(lambda: device).read()
    device.read.assert_called_once()


def test_unsupported_gpio_backend_is_configuration_error_not_endless_sensor_retry():
    sensor = DHT11Sensor(Mock(side_effect=NotImplementedError("test unsupported backend")))
    with pytest.raises(ConfigurationError, match="GPIO backend"):
        sensor.read()


@pytest.mark.parametrize(
    "channel,reply,expected",
    [
        (0, [0, 0, 0], 0),
        (0, [0, 3, 255], 1023),
        (7, [0, 2, 0], 512),
    ],
)
def test_mcp3008_spi_commands_and_extreme_codes(channel, reply, expected, tmp_path, monkeypatch):
    from gpiozero import Device
    from gpiozero.pins.mock import MockFactory

    factory = MockFactory()
    monkeypatch.setattr(Device, "pin_factory", factory)
    spi = Mock(bits_per_word=8, transfer=Mock(return_value=reply))
    monkeypatch.setattr(factory, "spi", Mock(return_value=spi))
    config = ClientConfig(
        None, tmp_path / "queue", spi_channel=channel, spi_device=1, spi_speed_hz=123000
    )
    _, sensor = load_sensors(config)
    assert sensor.read() == expected
    factory.spi.assert_called_once_with(shared=True, port=0, device=1)
    spi.transfer.assert_called_once_with([1, (8 + channel) << 4, 0])
    assert spi.clock_mode == 0
    assert spi.rate == config.spi_speed_hz
    sensor.close()
    spi.close.assert_called_once()


def test_spi_failure_closes_and_reopens_on_next_attempt():
    class FaultyADC:
        closed = False

        @property
        def raw_value(self):
            raise OSError("test SPI disconnect")

        def close(self):
            self.closed = True

    first = FaultyADC()
    second = Mock(raw_value=256)
    sensor = MCP3008Sensor(Mock(side_effect=[first, second]))
    with pytest.raises(SensorReadError):
        sensor.read()
    assert first.closed
    assert sensor.read() == 256
    sensor.close()
    second.close.assert_called_once()


def test_spi_open_failure_releases_partial_resource(monkeypatch, tmp_path):
    from gpiozero.exc import SPIFixedRate

    class FixedSPI:
        @property
        def rate(self):
            return 500000

        @rate.setter
        def rate(self, value):
            raise SPIFixedRate("rate not supported")

        close = Mock()

    from gpiozero import Device
    from gpiozero.pins.mock import MockFactory

    spi = FixedSPI()
    factory = MockFactory()
    monkeypatch.setattr(Device, "pin_factory", factory)
    monkeypatch.setattr(factory, "spi", Mock(return_value=spi))
    _, sensor = load_sensors(ClientConfig(None, tmp_path / "queue"))
    with pytest.raises(SensorReadError):
        sensor.read()
    spi.close.assert_called_once()


@pytest.mark.parametrize("reply", [[], [1], [1, 2], [0, 3, 256], [0, False, 4]])
def test_invalid_spi_frames_are_not_light_measurements(reply, monkeypatch, tmp_path):
    from gpiozero import Device
    from gpiozero.pins.mock import MockFactory

    spi = Mock(bits_per_word=8, transfer=Mock(return_value=reply))
    factory = MockFactory()
    monkeypatch.setattr(Device, "pin_factory", factory)
    monkeypatch.setattr(factory, "spi", Mock(return_value=spi))
    _, sensor = load_sensors(ClientConfig(None, tmp_path / "queue"))
    with pytest.raises(SensorReadError, match="ответ SPI"):
        sensor.read()
    spi.close.assert_called_once()


def test_missing_spi_never_reconfigures_gpio_for_software_transfer(monkeypatch, tmp_path):
    import warnings

    from gpiozero import Device
    from gpiozero.exc import SPISoftwareFallback
    from gpiozero.pins.mock import MockFactory

    def fail(**kwargs):
        warnings.warn("missing device", SPISoftwareFallback, stacklevel=2)
        pytest.fail("unexpected software SPI")

    factory = MockFactory()
    monkeypatch.setattr(Device, "pin_factory", factory)
    monkeypatch.setattr(factory, "spi", fail)
    _, sensor = load_sensors(ClientConfig(None, tmp_path / "queue"))
    with pytest.raises(SensorReadError, match="SPI0"):
        sensor.read()


def test_cleanup_attempts_both_sensors_even_when_one_fails():
    dht, light = Mock(close=Mock(side_effect=OSError("test close failure"))), Mock()
    with pytest.raises(OSError):
        collector(dht=dht, light=light).close()
    light.close.assert_called_once()


def test_queue_survives_restart_without_changing_sample_or_calibration(config):
    sample = collector(calibration={"dark_raw": 100, "bright_raw": 900}).collect()
    first = Outbox(config.queue_path, config.device_id, config.max_pending)
    assert first.enqueue(sample) == 0
    restarted = Outbox(config.queue_path, config.device_id, config.max_pending)
    assert restarted.pending(10) == [sample]
    assert restarted.enqueue(sample) == 0
    assert restarted.count() == 1
    with pytest.raises(ValueError):
        restarted.enqueue({**sample, "light_raw": 501})


def test_bounded_queue_keeps_newest_and_late_ack_cannot_delete_new_sample(config):
    queue = Outbox(config.queue_path, config.device_id, 2)
    first, second, third = [collector().collect() for _ in range(3)]
    assert queue.enqueue(first) == 0
    assert queue.enqueue(second) == 0
    assert queue.enqueue(third) == 1
    queue.acknowledge(first["sample_id"])
    assert queue.pending(10) == [second, third]


def test_queue_rejects_another_device_and_existing_server_database(config):
    queue = Outbox(config.queue_path, config.device_id, 10)
    sample = collector().collect()
    queue.enqueue(sample)
    with pytest.raises(ConfigurationError, match="device_id"):
        Outbox(config.queue_path, "another-device", 10)
    with sqlite3.connect(config.queue_path.parent / "server.sqlite3") as connection:
        connection.execute("CREATE TABLE readings(id INTEGER)")
        connection.execute("PRAGMA user_version=2")
    with pytest.raises(ConfigurationError, match="SQLite"):
        Outbox(config.queue_path.parent / "server.sqlite3", config.device_id, 10)
    assert queue.pending(10) == [sample]


class FakeResponse(io.BytesIO):
    def __init__(self, content, status=201):
        super().__init__(content)
        self.status = status


def test_http_request_has_api_key_and_validated_ack(config):
    config = replace(config, api_key="test-key")
    sample = collector().collect()
    transport = HTTPTransport(config)
    response = FakeResponse(
        json.dumps(
            {
                "sample_id": sample["sample_id"],
                "device_id": config.device_id,
            }
        ).encode()
    )
    transport._opener = Mock(open=Mock(return_value=response))
    transport.send(sample)
    call = transport._opener.open.call_args
    request = call.args[0]
    assert request.method == "POST"
    assert request.get_header("X-api-key") == "test-key"
    assert json.loads(request.data) == sample
    assert call.kwargs["timeout"] == 5


@pytest.mark.parametrize(
    "code,retryable",
    [
        (408, True),
        (429, True),
        (500, True),
        (503, True),
        (401, False),
        (403, False),
        (404, False),
        (409, False),
        (422, False),
        (302, False),
    ],
)
def test_http_errors_are_classified_without_discarding_packets(config, code, retryable):
    error = HTTPError("http://test", code, "test HTTP error", {}, io.BytesIO())
    transport = HTTPTransport(config)
    transport._opener = Mock(open=Mock(side_effect=error))
    expected = RetryableDeliveryError if retryable else PermanentDeliveryError
    with pytest.raises(expected, match=str(code)):
        transport.send(collector().collect())


@pytest.mark.parametrize("content", [b"not json", b"{}", b"[]", b"x" * 65537])
def test_invalid_success_response_does_not_acknowledge_unconfirmed_sample(config, content):
    queue = Outbox(config.queue_path, config.device_id, 10)
    sample = collector().collect()
    queue.enqueue(sample)
    transport = HTTPTransport(config)
    transport._opener = Mock(open=Mock(return_value=FakeResponse(content)))
    with pytest.raises(PermanentDeliveryError):
        Uploader(queue, transport, config).flush()
    assert queue.pending(10) == [sample]


def test_dns_failure_is_retryable(config):
    transport = HTTPTransport(config)
    transport._opener = Mock(open=Mock(side_effect=URLError("test DNS failure")))
    with pytest.raises(RetryableDeliveryError):
        transport.send(collector().collect())


def test_backoff_is_bounded_and_retry_keeps_same_payload(config):
    config = replace(config, batch_size=1, retry_initial_seconds=1, retry_max_seconds=3)
    queue = Outbox(config.queue_path, config.device_id, 10)
    sample = collector().collect()
    queue.enqueue(sample)

    class Stop(Event):
        def __init__(self):
            super().__init__()
            self.delays = []

        def wait(self, timeout=None):
            self.delays.append(timeout)
            return self.is_set()

    stop = Stop()
    attempted = []

    def send(payload):
        attempted.append(payload)
        if len(attempted) < 4:
            raise RetryableDeliveryError("test network failure")
        stop.set()

    uploader = Uploader(queue, Mock(send=send), config)
    uploader.run(stop)
    assert stop.delays == [1, 2, 3]
    assert attempted == [sample] * 4
    assert queue.count() == 0


def test_collection_continues_while_http_is_blocked(config):
    config = replace(config, batch_size=1)
    queue = Outbox(config.queue_path, config.device_id, 10)
    entered, release, stop = Event(), Event(), Event()

    def send(payload):
        entered.set()
        if not release.wait(2):
            raise AssertionError("test did not release sender")

    uploader = Uploader(queue, Mock(send=send), config)
    client = MonitoringClient(collector(), uploader, config)
    client.sample()
    thread = Thread(target=uploader.run, args=(stop,))
    thread.start()
    try:
        assert entered.wait(1)
        client.sample()
        client.sample()
        assert queue.count() == 3
    finally:
        stop.set()
        release.set()
        uploader.ready.set()
        thread.join(2)
    assert not thread.is_alive()


def test_permanent_delivery_error_stops_client_but_preserves_outbox(config):
    queue = Outbox(config.queue_path, config.device_id, 10)
    sample = collector().collect()
    queue.enqueue(sample)
    uploader = Uploader(
        queue, Mock(send=Mock(side_effect=PermanentDeliveryError("test 401"))), config
    )
    stop = Event()
    uploader.run(stop)
    assert stop.is_set()
    assert uploader.fatal_error is not None
    assert queue.pending(10) == [sample]


def test_lost_http_response_and_process_restart_produce_one_server_reading(config, tmp_path):
    settings = Settings(database_path=tmp_path / "server.sqlite3")
    original = collector(calibration={"dark_raw": 100, "bright_raw": 900}).collect()
    queue = Outbox(config.queue_path, config.device_id, 10)
    queue.enqueue(original)
    with TestClient(create_app(settings)) as api:
        responses = []

        class Transport:
            lose_response = True

            def send(self, payload):
                response = api.post(f"/api/v1/devices/{config.device_id}/readings", json=payload)
                responses.append(response.status_code)
                assert response.status_code in (200, 201)
                if self.lose_response:
                    self.lose_response = False
                    raise RetryableDeliveryError("test response lost after server committed")

        transport = Transport()
        with pytest.raises(RetryableDeliveryError):
            Uploader(queue, transport, config).flush()
        restarted = Outbox(config.queue_path, config.device_id, 10)
        assert restarted.pending(10) == [original]
        assert Uploader(restarted, transport, config).flush() == 1
        history = api.get(f"/api/v1/devices/{config.device_id}/readings").json()
        assert responses == [201, 200]
        assert history["total"] == 1
        assert history["items"][0]["light_percent"] == 50
        assert restarted.count() == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"sample_interval_seconds": 1},
        {"sample_interval_seconds": float("nan")},
        {"dht_bcm": 11},
        {"spi_bus": 1},
        {"spi_channel": 8},
        {"max_pending": 0},
        {"server_url": "http://0.0.0.0:8000"},
        {"server_url": "http://user:password@host"},
        {"device_id": "../other"},
        {"api_key": "test\nkey"},
        {"light_calibration": {"dark_raw": -1, "bright_raw": 100}},
    ],
)
def test_invalid_configuration_is_rejected_before_hardware(config, changes):
    with pytest.raises(ConfigurationError):
        replace(config, **changes)


def test_config_load_resolves_paths_and_environment_without_exposing_key(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('server_url="http://old-host:8000"\nqueue_path="queue.sqlite3"\n')
    monkeypatch.setenv("GREENHOUSE_SERVER_URL", "http://new-host:8000")
    monkeypatch.setenv("GREENHOUSE_API_KEY", "test-private-key")
    config = ClientConfig.load(path)
    assert config.server_url == "http://new-host:8000"
    assert config.queue_path == tmp_path / "queue.sqlite3"
    assert config.api_key == "test-private-key"
    assert "test-private-key" not in repr(config)


def test_check_config_cli_does_not_open_gpio_network_or_queue(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    queue = tmp_path / "queue.sqlite3"
    path.write_text(f'server_url="http://127.0.0.1:8000"\nqueue_path="{queue}"\n')
    monkeypatch.setattr("raspberry.main.load_sensors", Mock(side_effect=AssertionError("no GPIO")))
    assert main(["--config", str(path), "--check-config"]) == 0
    assert not queue.exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_default_config_is_package_relative_and_explicit_path_stays_cwd_relative(
    tmp_path, monkeypatch, caplog, explicit
):
    package = tmp_path / "raspberry"
    current = tmp_path / "other-directory"
    package.mkdir()
    current.mkdir()
    (package / "config.toml").write_text('server_url="http://package-host:8000"\n')
    (current / "config.toml").write_text('server_url="http://cwd-host:8000"\n')
    monkeypatch.setattr("raspberry.main.__file__", str(package / "main.py"))
    monkeypatch.setattr("raspberry.main.load_sensors", Mock(side_effect=AssertionError("no GPIO")))
    monkeypatch.delenv("GREENHOUSE_SERVER_URL", raising=False)
    monkeypatch.chdir(current)
    caplog.set_level(logging.INFO)
    arguments = ["--check-config"]
    if explicit:
        arguments += ["--config", "config.toml"]
    assert main(arguments) == 0
    expected = "http://cwd-host:8000" if explicit else "http://package-host:8000"
    assert expected in caplog.text


def test_missing_config_cli_explains_template_and_server_address(tmp_path, monkeypatch, caplog):
    missing = tmp_path / "missing.toml"
    monkeypatch.setattr("raspberry.main.load_sensors", Mock(side_effect=AssertionError("no GPIO")))
    assert main(["--config", str(missing), "--check-config"]) == 2
    assert str(missing) in caplog.text
    assert "config.example.toml" in caplog.text
    assert "server_url" in caplog.text
    assert not missing.exists()


def test_once_cli_collects_and_sends_to_real_api_contract_without_hardware(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    queue_path = tmp_path / "queue.sqlite3"
    path.write_text(f'server_url="http://127.0.0.1:8000"\nqueue_path="{queue_path}"\n')
    dht = Mock(read=Mock(return_value=(24, 60)))
    light = Mock(read=Mock(return_value=500))
    monkeypatch.delenv("GREENHOUSE_API_KEY", raising=False)
    monkeypatch.setattr("raspberry.main.load_sensors", lambda _: (dht, light))

    class NoWait(Event):
        def wait(self, timeout=None):
            return self.is_set()

    monkeypatch.setattr("raspberry.main.Event", NoWait)
    with TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3"))) as api:

        class Transport:
            def send(self, payload):
                response = api.post("/api/v1/devices/greenhouse-01/readings", json=payload)
                assert response.status_code == 201

        monkeypatch.setattr("raspberry.main.HTTPTransport", lambda _: Transport())
        assert main(["--config", str(path), "--once"]) == 0
        assert api.get("/api/v1/devices/greenhouse-01/readings").json()["total"] == 1
    assert Outbox(queue_path, "greenhouse-01", 10).count() == 0
    dht.close.assert_called_once()
    light.close.assert_called_once()
