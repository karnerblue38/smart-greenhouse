"""Проверка настоящих классов GPIO Zero на моделях контактов."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import PropertyMock, patch

import pytest
from gpiozero import LED, AngularServo, Device
from gpiozero.exc import PinInvalidState
from gpiozero.pins.mock import MockFactory, MockPWMPin

from raspberry.outputs import GPIOOutputs, SimulatedOutputs

pytestmark = pytest.mark.filterwarnings("ignore::gpiozero.exc.PWMSoftwareFallback")


@pytest.fixture
def gpio(monkeypatch):
    factory = MockFactory(pin_class=MockPWMPin)
    monkeypatch.setattr(Device, "pin_factory", factory)
    yield factory
    factory.close()


@pytest.fixture
def outputs(gpio):
    device = GPIOOutputs()
    yield device
    device.close()


def test_startup_and_cleanup_are_local_to_outputs(outputs, gpio):
    assert not gpio.pin(17).state
    assert gpio.pin(18).frequency is None
    assert outputs.snapshot() == {"light": False, "servo_angle": None}
    outputs.apply("light", True)
    assert gpio.pin(17).state
    assert outputs.snapshot()["light"] is True
    outputs.close()
    outputs.close()
    assert not gpio.pin(17).state
    assert outputs._led.closed and outputs._servo.closed
    assert len(gpio.pin(18).states) == 1
    with pytest.raises(RuntimeError):
        outputs.apply("light", True)


@pytest.mark.parametrize(("angle", "duty"), [(0, 2.5), (45, 5), (90, 7.5), (180, 12.5)])
def test_servo_pulses_for_one_second_then_releases(outputs, gpio, angle, duty):
    pin = gpio.pin(18)

    def verify_pulse(predicate, timeout):
        assert timeout == 1.0 and not predicate()
        assert pin.frequency == 50
        assert pin.state == pytest.approx(duty / 100)
        return False

    with patch.object(outputs._changed, "wait_for", side_effect=verify_pulse):
        outputs.apply("servo", angle)
    assert pin.frequency is None
    assert outputs.snapshot() == {"light": False, "servo_angle": angle}
    outputs.safe_off()
    assert outputs.snapshot() == {"light": False, "servo_angle": None}


@pytest.mark.parametrize(
    ("actuator", "value"),
    [("light", 1), ("servo", True), ("servo", 45.0), ("servo", -1), ("servo", 181), ("pump", True)],
)
def test_invalid_command_never_touches_outputs(outputs, gpio, actuator, value):
    for device in (outputs, SimulatedOutputs()):
        with pytest.raises(ValueError):
            device.apply(actuator, value)
        assert device.snapshot() == {"light": False, "servo_angle": None}
    assert len(gpio.pin(17).states) == len(gpio.pin(18).states) == 1


def test_simulation_is_independent_of_hardware():
    device = SimulatedOutputs()
    device.apply("light", True)
    device.apply("servo", 0)
    before = device.snapshot()
    device.safe_off()
    assert before == {"light": True, "servo_angle": 0}
    assert device.snapshot() == {"light": False, "servo_angle": None}
    device.close()
    with pytest.raises(RuntimeError):
        device.apply("light", True)


@pytest.mark.parametrize("action", ["safe_off", "close"])
def test_stop_interrupts_servo_and_readers_do_not_block(outputs, gpio, action):
    started = Event()
    wait = outputs._changed.wait_for

    def signal_and_wait(*args, **kwargs):
        started.set()
        return wait(*args, **kwargs)

    outputs.apply("light", True)
    with patch.object(outputs._changed, "wait_for", signal_and_wait), ThreadPoolExecutor(1) as pool:
        moving = pool.submit(outputs.apply, "servo", 90)
        assert started.wait(2)
        assert gpio.pin(18).frequency == 50
        assert outputs.snapshot() == {"light": True, "servo_angle": None}
        with pytest.raises(RuntimeError, match="уже выполняет"):
            outputs.apply("servo", 0)
        getattr(outputs, action)()
        with pytest.raises(RuntimeError, match="прервано"):
            moving.result(timeout=2)
    assert outputs.snapshot() == {"light": False, "servo_angle": None}
    assert gpio.pin(18).frequency is None


def test_partial_setup_releases_only_configured_pin(gpio):
    with patch("gpiozero.AngularServo", side_effect=OSError("GPIO18")), pytest.raises(OSError):
        GPIOOutputs()
    with LED(17) as led:
        assert not led.is_lit


def test_failed_light_write_remains_unknown_and_recoverable(outputs):
    with patch.object(outputs._led, "on", side_effect=PinInvalidState("GPIO17")):
        with pytest.raises(RuntimeError, match="GPIO17"):
            outputs.apply("light", True)
    assert outputs.snapshot()["light"] is None
    outputs.safe_off()
    assert outputs.snapshot()["light"] is False


def test_pwm_error_releases_pin_without_claiming_angle(outputs, gpio):
    with patch.object(AngularServo, "angle", new_callable=PropertyMock, side_effect=OSError("PWM")):
        with pytest.raises(OSError, match="PWM"):
            outputs.apply("servo", 90)
    assert gpio.pin(18).frequency is None
    assert outputs.snapshot()["servo_angle"] is None


def test_failed_release_stops_pwm_and_blocks_false_success(outputs):
    servo = outputs._servo
    with (
        patch.object(outputs._changed, "wait_for", return_value=False),
        patch.object(servo, "detach", side_effect=OSError("PWM")),
        pytest.raises(OSError),
    ):
        outputs.apply("servo", 90)
    assert servo.closed
    assert outputs.snapshot()["servo_angle"] is None
    with pytest.raises(RuntimeError, match="остановлен"):
        outputs.apply("servo", 0)


def test_close_still_releases_pins_if_led_fails(outputs):
    with patch.object(outputs._led, "off", side_effect=OSError("GPIO17")), pytest.raises(OSError):
        outputs.close()
    assert outputs._servo.closed and outputs._led.closed
