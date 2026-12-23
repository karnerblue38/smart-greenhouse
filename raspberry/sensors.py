"""Датчики на GPIO Zero. На ПК и при проверке конфигурации GPIO не открываются."""

import logging
import warnings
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
        from gpiozero.exc import GPIOZeroError

        try:
            if self._device is None:
                self._device = self._factory()
            # Оба значения берём из одного проверенного кадра.
            return self._device.read()
        except ImportError as error:
            raise ConfigurationError("Проверьте установку фабрики GPIO Zero") from error
        except NotImplementedError as error:
            raise ConfigurationError("GPIO backend не поддерживает чтение DHT11") from error
        except SensorReadError:
            raise
        except (GPIOZeroError, RuntimeError, OSError) as error:
            raise SensorReadError(f"DHT11: {error}") from error

    def close(self) -> None:
        if self._device is not None:
            device, self._device = self._device, None
            device.close()


class MCP3008Sensor:
    def __init__(self, factory: Callable[[], Any]):
        self._factory = factory
        self._adc = None

    def read(self) -> int:
        from gpiozero.exc import GPIOZeroError

        try:
            if self._adc is None:
                self._adc = self._factory()
            raw = self._adc.raw_value
            if type(raw) is not int or not 0 <= raw <= 1023:
                raise SensorReadError("Некорректный код MCP3008")
            return raw
        except (GPIOZeroError, RuntimeError, OSError) as error:
            try:
                self.close()
            except (GPIOZeroError, RuntimeError, OSError):
                logger.exception("Ошибка закрытия SPI после сбоя")
            raise SensorReadError(f"MCP3008/SPI: {error}") from error

    def close(self) -> None:
        if self._adc is not None:
            adc, self._adc = self._adc, None
            adc.close()


def load_sensors(config: ClientConfig) -> tuple[DHT11Sensor, MCP3008Sensor]:
    try:
        from gpiozero.exc import SPISoftwareFallback

        from raspberry.adc import CheckedMCP3008
        from raspberry.dht11 import DHT11
    except ImportError as error:
        raise ConfigurationError("Установите GPIO Zero из raspberry/requirements.txt") from error

    def open_adc():
        try:
            with warnings.catch_warnings():
                # При отсутствии SPI0 не переключаем его контакты на программный SPI.
                warnings.simplefilter("error", SPISoftwareFallback)
                return CheckedMCP3008(
                    channel=config.spi_channel,
                    port=config.spi_bus,
                    device=config.spi_device,
                    speed=config.spi_speed_hz,
                )
        except SPISoftwareFallback as error:
            raise SensorReadError("Проверьте SPI0 и доступ к группе spi") from error
        except ImportError as error:
            raise ConfigurationError("Проверьте установку фабрики GPIO Zero") from error

    return DHT11Sensor(lambda: DHT11(config.dht_bcm)), MCP3008Sensor(open_adc)
