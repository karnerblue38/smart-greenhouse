"""Контракт ручных выходов и вызовы RPi.GPIO без подключения к плате."""

import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import ModuleType
from unittest.mock import Mock, call, patch

import pytest

from raspberry.outputs import GPIOOutputs, SimulatedOutputs


@pytest.fixture
def gpio(monkeypatch):
    driver = Mock(BCM=11, OUT=0, LOW=0, HIGH=1)
    package = ModuleType("RPi")
    package.GPIO = driver
    monkeypatch.setitem(sys.modules, "RPi", package)
    monkeypatch.setitem(sys.modules, "RPi.GPIO", driver)
    return driver


@pytest.fixture
def outputs(gpio):
    device = GPIOOutputs()
    yield device
    device.close()


def test_startup_and_cleanup_are_local_to_outputs(outputs, gpio):
    gpio.setmode.assert_called_once_with(gpio.BCM)
    assert gpio.setup.call_args_list == [
        call(17, gpio.OUT, initial=gpio.LOW),
        call(18, gpio.OUT, initial=gpio.LOW),
    ]
    gpio.PWM.assert_called_once_with(18, 50)
    pwm = gpio.PWM.return_value
    pwm.start.assert_called_once_with(0)
    assert outputs.snapshot() == {"light": False, "servo_angle": None}
    outputs.apply("light", True)
    assert outputs.snapshot()["light"] is True
    outputs.close()
    outputs.close()
    assert gpio.output.call_args_list == [call(17, gpio.HIGH), call(17, gpio.LOW)]
    pwm.ChangeDutyCycle.assert_not_called()
    pwm.stop.assert_called_once_with()
    assert gpio.cleanup.call_args_list == [call(18), call(17)]
    with pytest.raises(RuntimeError):
        outputs.apply("light", True)


@pytest.mark.parametrize(("angle", "duty"), [(0, 2.5), (45, 5), (90, 7.5), (180, 12.5)])
def test_servo_pulses_for_one_second_then_releases(outputs, gpio, angle, duty):
    with patch.object(outputs._changed, "wait_for", return_value=False) as wait:
        outputs.apply("servo", angle)
    assert wait.call_args.kwargs["timeout"] == 1.0
    assert outputs.snapshot() == {"light": False, "servo_angle": angle}
    outputs.safe_off()
    assert outputs.snapshot() == {"light": False, "servo_angle": None}
    assert gpio.PWM.return_value.ChangeDutyCycle.call_args_list == [call(duty), call(0)]


@pytest.mark.parametrize(
    ("actuator", "value"),
    [("light", 1), ("servo", True), ("servo", 45.0), ("servo", -1), ("servo", 181), ("pump", True)],
)
def test_invalid_command_never_touches_outputs(outputs, gpio, actuator, value):
    for device in (outputs, SimulatedOutputs()):
        with pytest.raises(ValueError):
            device.apply(actuator, value)
        assert device.snapshot() == {"light": False, "servo_angle": None}
    gpio.output.assert_not_called()
    gpio.PWM.return_value.ChangeDutyCycle.assert_not_called()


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
        device.apply("servo", 90)


@pytest.mark.parametrize("action", ["safe_off", "close"])
def test_stop_interrupts_servo_and_readers_do_not_block(outputs, gpio, action):
    started = Event()
    pwm = gpio.PWM.return_value
    pwm.ChangeDutyCycle.side_effect = lambda duty: started.set() if duty else None
    outputs.apply("light", True)
    with ThreadPoolExecutor(max_workers=1) as executor:
        moving = executor.submit(outputs.apply, "servo", 90)
        assert started.wait(2)
        assert outputs.snapshot() == {"light": True, "servo_angle": None}
        with pytest.raises(RuntimeError, match="уже выполняет"):
            outputs.apply("servo", 0)
        getattr(outputs, action)()
        with pytest.raises(RuntimeError, match="прервано"):
            moving.result(timeout=2)
    assert outputs.snapshot() == {"light": False, "servo_angle": None}
    assert pwm.ChangeDutyCycle.call_args_list == [call(7.5), call(0)]


def test_partial_setup_releases_only_configured_pin(gpio):
    gpio.setup.side_effect = [None, OSError("GPIO18")]
    with pytest.raises(OSError, match="GPIO18"):
        GPIOOutputs()
    gpio.cleanup.assert_called_once_with(17)


def test_failed_light_write_remains_unknown_and_recoverable(outputs, gpio):
    gpio.output.side_effect = [OSError("GPIO17"), None, None]
    with pytest.raises(OSError, match="GPIO17"):
        outputs.apply("light", True)
    assert outputs.snapshot()["light"] is None
    outputs.safe_off()
    assert outputs.snapshot()["light"] is False


def test_pwm_error_releases_pin_without_claiming_angle(outputs, gpio):
    pwm = gpio.PWM.return_value
    pwm.ChangeDutyCycle.side_effect = [OSError("PWM"), None]
    with pytest.raises(OSError, match="PWM"):
        outputs.apply("servo", 90)
    assert pwm.ChangeDutyCycle.call_args_list == [call(7.5), call(0)]
    assert outputs.snapshot()["servo_angle"] is None


def test_failed_release_stops_pwm_and_blocks_false_success(outputs, gpio):
    pwm = gpio.PWM.return_value
    pwm.ChangeDutyCycle.side_effect = [None, OSError("PWM")]
    with patch.object(outputs._changed, "wait_for", return_value=False), pytest.raises(OSError):
        outputs.apply("servo", 90)
    pwm.stop.assert_called_once_with()
    assert outputs.snapshot()["servo_angle"] is None
    with pytest.raises(RuntimeError, match="остановлен"):
        outputs.apply("servo", 0)


def test_close_still_releases_pins_if_led_fails(outputs, gpio):
    gpio.output.side_effect = OSError("GPIO17")
    with pytest.raises(OSError, match="GPIO17"):
        outputs.close()
    assert gpio.cleanup.call_args_list == [call(18), call(17)]
    gpio.PWM.return_value.stop.assert_called_once_with()
