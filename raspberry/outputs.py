"""Ручные выходы теплицы. Угол — последняя команда, а не измеренная позиция."""

from contextlib import ExitStack
from threading import Condition, RLock

LED_BCM = 17
SERVO_BCM = 18


class SimulatedOutputs:
    """Модель выходов для демонстрации без GPIO и без задержки на движение."""

    def __init__(self):
        self._lock = RLock()
        self._closed = False
        self._light: bool | None = False
        self._angle: int | None = None

    def snapshot(self) -> dict[str, bool | int | None]:
        with self._lock:
            return {"light": self._light, "servo_angle": self._angle}

    def apply(self, actuator: str, value: bool | int) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Выходы уже закрыты")
            if actuator == "light" and type(value) is bool:
                self._set_light(value)
            elif actuator == "servo" and type(value) is int and 0 <= value <= 180:
                self._move(value)
            else:
                raise ValueError("Нужны light (bool) или servo (целый угол от 0 до 180)")

    def _set_light(self, value: bool) -> None:
        self._light = value

    def _move(self, angle: int) -> None:
        self._angle = angle

    def safe_off(self) -> None:
        with self._lock:
            if not self._closed:
                self._angle = None
                self._set_light(False)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                try:
                    self.safe_off()
                finally:
                    self._closed = True


class GPIOOutputs(SimulatedOutputs):
    """BCM17 — светодиод, BCM18 — сигнал сервопривода проверенного стенда."""

    def __init__(self):
        from gpiozero import LED, AngularServo
        from gpiozero.exc import GPIOZeroError

        super().__init__()
        self._pulse: object | None = None
        self._changed = Condition(self._lock)
        self._driver_error = GPIOZeroError
        with ExitStack() as cleanup:
            self._led = LED(LED_BCM, initial_value=False)
            cleanup.callback(self._led.close)
            self._servo = AngularServo(
                SERVO_BCM,
                initial_angle=None,
                min_angle=0,
                max_angle=180,
                min_pulse_width=0.0005,
                max_pulse_width=0.0025,
                frame_width=0.020,
            )
            cleanup.callback(self._servo.close)
            self._cleanup = cleanup.pop_all()

    def apply(self, actuator: str, value: bool | int) -> None:
        try:
            super().apply(actuator, value)
        except self._driver_error as error:
            raise RuntimeError(f"Ошибка GPIO Zero: {error}") from error

    def _set_light(self, value: bool) -> None:
        self._light = None
        if value:
            self._led.on()
        else:
            self._led.off()
        self._light = value

    def _stop_pulse(self) -> None:
        if self._pulse is None:
            return
        self._pulse = None
        self._changed.notify_all()
        try:
            self._servo.detach()
        except BaseException:
            # Если драйвер не смог снять заполнение, остановить генератор.
            servo, self._servo = self._servo, None
            servo.close()
            raise

    def _move(self, angle: int) -> None:
        if self._pulse is not None:
            raise RuntimeError("Сервопривод уже выполняет команду")
        self._angle = None
        if self._servo is None:
            raise RuntimeError("Генератор PWM остановлен после ошибки")
        self._pulse = pulse = object()
        try:
            self._servo.angle = angle
            # На время движения разрешаем чтение состояния и аварийное отключение.
            if self._changed.wait_for(lambda: self._pulse is not pulse, timeout=1.0):
                raise RuntimeError("Перемещение сервопривода прервано")
        finally:
            if self._pulse is pulse:
                self._stop_pulse()
        self._angle = angle

    def safe_off(self) -> None:
        with self._lock:
            try:
                self._stop_pulse()
            finally:
                super().safe_off()

    def close(self) -> None:
        with self._lock:
            try:
                super().close()
            finally:
                self._cleanup.close()
