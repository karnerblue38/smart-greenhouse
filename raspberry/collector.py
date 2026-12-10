"""Одна попытка измерения, включая частичные отказы датчиков."""

import math
from datetime import UTC, datetime
from uuid import uuid4

from raspberry.errors import SensorReadError
from raspberry.sensors import DHT11Sensor, MCP3008Sensor


class Collector:
    def __init__(
        self, dht: DHT11Sensor, light: MCP3008Sensor, calibration: dict[str, int] | None = None
    ):
        self.dht, self.light, self.calibration = dht, light, calibration

    def collect(self) -> dict:
        payload = {
            "sample_id": str(uuid4()),
            "measured_at": datetime.now(UTC).isoformat(),
            "temperature_c": None,
            "air_humidity_pct": None,
            "light_raw": None,
        }
        errors = {}
        try:
            temperature, humidity = self.dht.read()
            if any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                for value in (temperature, humidity)
            ):
                raise SensorReadError("DHT11 вернул некорректные числа")
            if not -40 <= temperature <= 125 or not 0 <= humidity <= 100:
                raise SensorReadError("Показания DHT11 вне допустимых границ API")
            payload.update(temperature_c=temperature, air_humidity_pct=humidity)
        except SensorReadError as error:
            errors["dht11"] = str(error).strip()[:1000] or "Ошибка DHT11"
        try:
            raw = self.light.read()
            if type(raw) is not int or not 0 <= raw <= 1023:
                raise SensorReadError("Код MCP3008 должен быть целым числом 0–1023")
            payload["light_raw"] = raw
            if self.calibration is not None:
                payload["light_calibration"] = dict(self.calibration)
        except SensorReadError as error:
            errors["light"] = str(error).strip()[:1000] or "Ошибка MCP3008"
        if errors:
            payload["sensor_errors"] = errors
        return payload

    def close(self) -> None:
        try:
            self.dht.close()
        finally:
            self.light.close()
