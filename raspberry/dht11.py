"""Одна попытка чтения DHT11 через GPIO Zero. Линия DATA с внешней подтяжкой."""

from time import monotonic_ns, sleep

from gpiozero import GPIODevice, Pin

from raspberry.errors import SensorReadError


def _wait_for(pin: Pin, level: bool, start: int) -> int:
    """Отметка смены уровня. Даже при обрыве линии ожидание ограничено."""
    deadline = start + 150_000  # нс, с запасом относительно импульса ответа 80 мкс
    while True:
        state = pin.state
        now = monotonic_ns()
        if now > deadline:
            raise SensorReadError("Не получен полный ответ DHT11")
        if state == level:
            return now


def _capture(pin: Pin) -> list[int]:
    # При переключении в режим входа датчик уже может тянуть DATA к земле.
    low = _wait_for(pin, False, monotonic_ns())
    high = _wait_for(pin, True, low)
    low = _wait_for(pin, False, high)
    if not 50_000 <= low - high <= 115_000:
        raise SensorReadError("Неверный стартовый импульс DHT11")

    # Сначала записываем длительности. Разбор байтов отложен до конца передачи.
    pulses = []
    for _ in range(40):
        high = _wait_for(pin, True, low)
        low = _wait_for(pin, False, high)
        pulses.append(low - high)
    _wait_for(pin, True, low)  # после последнего бита датчик отпускает DATA
    return pulses


def _decode(pulses: list[int]) -> tuple[float, float]:
    if len(pulses) != 40:
        raise SensorReadError("Ожидалось 40 бит DHT11")
    frame = bytearray(5)
    for i, width in enumerate(pulses):
        # Высокий уровень около 26-28 мкс означает 0, около 70 мкс означает 1.
        if 10_000 <= width <= 43_000:
            bit = 0
        elif 53_000 <= width <= 95_000:
            bit = 1
        else:
            raise SensorReadError("Не удалось различить биты DHT11")
        frame[i // 8] = (frame[i // 8] << 1) | bit

    rh, rh_dec, temp, temp_dec, checksum = frame
    if not any(frame) or sum(frame[:4]) % 256 != checksum:
        raise SensorReadError("Пустой ответ или неверная контрольная сумма DHT11")
    # У классического DHT11 десятые доли нулевые. У ряда модулей старший
    # бит четвёртого байта задаёт знак температуры.
    tenths = temp_dec & 0x7F
    if rh_dec > 9 or tenths > 9:
        raise SensorReadError("Некорректная дробная часть DHT11")
    temperature = temp + tenths / 10
    if temp_dec & 0x80:
        temperature = -temperature
    humidity = rh + rh_dec / 10
    if humidity > 100:
        raise SensorReadError("Влажность DHT11 превышает 100 %")
    return temperature, humidity


class DHT11(GPIODevice):
    """Интервал между попытками задаёт MonitoringClient."""

    def read(self) -> tuple[float, float]:
        pin = self.pin
        if pin is None:
            raise SensorReadError("DHT11 уже закрыт")
        try:
            pin.output_with_state(False)
            sleep(0.020)
        finally:
            pin.function = "input"
        return _decode(_capture(pin))
