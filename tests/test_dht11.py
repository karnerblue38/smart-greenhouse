"""Длительности сигналов DHT11 на моделируемом контакте GPIO Zero."""

import pytest
from gpiozero import GPIODevice, GPIOPinInUse
from gpiozero.pins.mock import MockFactory, MockPin

from raspberry import dht11
from raspberry.errors import SensorReadError


def waveform(frame, *, delay=30, response=80, zero=27):
    """Уровни DATA с шагом в одну микросекунду, старший бит первым."""
    yield from [True] * delay
    yield from [False] * 80
    yield from [True] * response
    for byte in frame:
        for i in reversed(range(8)):
            yield from [False] * 50
            yield from [True] * (70 if byte & (1 << i) else zero)
    yield from [False] * 50


class SensorPin(MockPin):
    samples = iter(())
    idle = True

    def _get_state(self):
        if self.function == "input":
            return next(self.samples, self.idle)
        return super()._get_state()


@pytest.fixture
def sensor(monkeypatch):
    factory = MockFactory(pin_class=SensorPin)
    with dht11.DHT11(4, pin_factory=factory) as device:

        def start(seconds):
            assert seconds == 0.020
            assert device.pin.function == "output"
            assert not device.pin.state

        ticks = iter(range(0, 20_000_000, 1_000))
        monkeypatch.setattr(dht11, "sleep", start)
        monkeypatch.setattr(dht11, "monotonic_ns", lambda: next(ticks))
        yield device


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ([58, 0, 23, 0, 81], (23.0, 58.0)),
        ([69, 4, 17, 8, 98], (17.8, 69.4)),
        ([90, 0, 10, 0x81, 229], (-10.1, 90.0)),
        ([99, 9, 19, 0x89, 8], (-19.9, 99.9)),
    ],
)
def test_frame_and_field_order(sensor, data, expected):
    sensor.pin.samples = waveform(data)
    assert sensor.read() == expected
    assert sensor.pin.function == "input"


def test_can_start_sampling_during_low_response(sensor):
    sensor.pin.samples = waveform([58, 0, 23, 0, 81], delay=0)
    assert sensor.read() == (23, 58)


@pytest.mark.parametrize("idle", [False, True])
def test_stuck_line_times_out_and_next_read_works(sensor, idle):
    sensor.pin.idle = idle
    with pytest.raises(SensorReadError, match="полный ответ"):
        sensor.read()
    assert sensor.pin.function == "input"
    sensor.pin.idle = True
    sensor.pin.samples = waveform([62, 0, 24, 0, 86])
    assert sensor.read() == (24, 62)


@pytest.mark.parametrize(
    ("data", "options", "error"),
    [
        ([58, 0, 23, 0, 81], {"response": 20}, "стартовый"),
        ([58, 0, 23, 0, 81], {"zero": 48}, "различить"),
        ([58, 0, 23], {}, "полный ответ"),
        ([58, 0, 23, 0, 80], {}, "контрольная сумма"),
        ([0, 0, 0, 0, 0], {}, "Пустой ответ"),
        ([58, 10, 23, 0, 91], {}, "дробная часть"),
        ([100, 1, 23, 0, 124], {}, "Влажность"),
        ([58, 0, 23, 15, 96], {}, "дробная часть"),
    ],
)
def test_invalid_response_is_not_a_measurement(sensor, data, options, error):
    sensor.pin.samples = waveform(data, **options)
    with pytest.raises(SensorReadError, match=error):
        sensor.read()
    assert sensor.pin.function == "input"


def test_interrupt_releases_line_and_close_releases_reservation(sensor, monkeypatch):
    def interrupted(seconds):
        raise OSError("Старт прерван")

    monkeypatch.setattr(dht11, "sleep", interrupted)
    with pytest.raises(OSError):
        sensor.read()
    assert sensor.pin.function == "input"
    with pytest.raises(GPIOPinInUse):
        GPIODevice(4, pin_factory=sensor.pin_factory)
    sensor.close()
    with pytest.raises(SensorReadError, match="закрыт"):
        sensor.read()
    with GPIODevice(4, pin_factory=sensor.pin_factory) as next_device:
        assert not next_device.closed
