"""Аппаратные адаптеры. Фабрики драйверов подменяются в тестах."""

import logging
from collections.abc import Callable
from typing import Any

from raspberry.config import ClientConfig
from raspberry.errors import ConfigurationError, SensorReadError

logger = logging.getLogger(__name__)


class DHT11Sensor:
    def __init__(self, factory: Callable[[], Any]):
        self._factory = factory
        self._device = None

    def read(self) -> tuple[float, float]:
        try:
            if self._device is None:
                self._device = self._factory()
            # Свойства библиотеки относятся к одной выборке с её внутренним кэшем.
            temperature = self._device.temperature
            humidity = self._device.humidity
            if temperature is None or humidity is None:
                raise SensorReadError("DHT11 не вернул текущие температуру и влажность")
            return temperature, humidity
        except NotImplementedError as error:
            raise ConfigurationError(
                "GPIO backend не поддерживает чтение DHT11; проверьте Blinka и libgpiod"
            ) from error
        except (RuntimeError, OSError) as error:
            raise SensorReadError(f"DHT11: {error}") from error

    def close(self) -> None:
        if self._device is not None:
            device, self._device = self._device, None
            device.exit()


class MCP3008Sensor:
    def __init__(
        self, factory: Callable[[], Any], *, bus: int, device: int, channel: int, speed: int
    ):
        self._factory = factory
        self._bus, self._device, self._channel, self._speed = bus, device, channel, speed
        self._spi = None

    def read(self) -> int:
        try:
            if self._spi is None:
                spi = self._factory()
                try:
                    spi.open(self._bus, self._device)
                    spi.mode = 0
                    spi.max_speed_hz = self._speed
                except BaseException:
                    spi.close()
                    raise
                self._spi = spi
            data = self._spi.xfer2([1, (8 + self._channel) << 4, 0])
            if len(data) != 3 or any(
                type(value) is not int or not 0 <= value <= 255 for value in data
            ):
                raise SensorReadError("MCP3008: некорректный ответ SPI")
            return ((data[1] & 3) << 8) | data[2]
        except OSError as error:
            try:
                self.close()
            except OSError:
                logger.exception("Ошибка закрытия SPI после сбоя")
            raise SensorReadError(f"MCP3008/SPI: {error}") from error

    def close(self) -> None:
        if self._spi is not None:
            spi, self._spi = self._spi, None
            spi.close()


def load_sensors(config: ClientConfig) -> tuple[DHT11Sensor, MCP3008Sensor]:
    try:
        import spidev
    except ImportError as error:
        raise ConfigurationError("Установите spidev в окружении Raspberry Pi") from error

    def dht_factory():
        try:
            import adafruit_dht
            import board
        except (ImportError, NotImplementedError) as error:
            raise SensorReadError(
                "DHT11 недоступен. Проверьте adafruit-circuitpython-dht и Blinka"
            ) from error
        pin = getattr(board, f"D{config.dht_bcm}", None)
        if pin is None:
            raise SensorReadError(f"Blinka не предоставляет BCM GPIO{config.dht_bcm}")
        return adafruit_dht.DHT11(pin, use_pulseio=False)

    return (
        DHT11Sensor(dht_factory),
        MCP3008Sensor(
            spidev.SpiDev,
            bus=config.spi_bus,
            device=config.spi_device,
            channel=config.spi_channel,
            speed=config.spi_speed_hz,
        ),
    )
