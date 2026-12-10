"""Входной контракт клиента, независимый от реализации серверного приложения."""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator


def loopback_url(value):
    """Секрет из файла можно передавать только на локальный порт оператора."""
    match = re.fullmatch(r"(https?)://(localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?/?", value)
    if match is None:
        return None
    scheme, host, port = match.groups()
    port = int(port) if port else (80 if scheme == "http" else 443)
    if not 0 < port <= 65535:
        return None
    host = "127.0.0.1" if host == "localhost" else host
    return f"{scheme}://{host}:{port}"


@dataclass(frozen=True)
class Connection:
    server_url: str = "http://127.0.0.1:8000"
    device_id: str = "greenhouse-01"
    api_key: str = ""
    interval_seconds: int = 2

    def __post_init__(self):
        parts = urlsplit(self.server_url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("Укажите адрес сервера с http:// или https://")
        if (
            parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Адрес сервера не должен содержать логин, пароль, параметры или #")
        try:
            _ = parts.port
        except ValueError as error:
            raise ValueError("Некорректный порт сервера") from error
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.device_id):
            raise ValueError("ID устройства: 1–64 символа, латиница, цифры, дефис или _")
        if not 2 <= self.interval_seconds <= 60:
            raise ValueError("Интервал опроса должен быть от 2 до 60 секунд")
        if any(ord(char) < 32 or ord(char) > 126 for char in self.api_key):
            raise ValueError("API-ключ должен содержать только печатные ASCII-символы")

    @property
    def device_url(self) -> str:
        return f"{self.server_url.rstrip('/')}/api/v1/devices/{self.device_id}"


class ResponseModel(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class SensorErrors(ResponseModel):
    dht11: str | None = None
    light: str | None = None


class OutputStates(ResponseModel):
    light: StrictBool | None
    servo_angle: int | None = Field(default=None, ge=0, le=180, strict=True)


class CommandReply(ResponseModel):
    id: UUID
    request_id: UUID
    device_id: str
    actuator: Literal["light", "servo"]
    enabled: StrictBool | None = None
    angle: int | None = Field(default=None, ge=0, le=180, strict=True)
    status: Literal["pending", "failed", "succeeded", "expired"]
    error: str | None = None
    completed_at: AwareDatetime | None = None


class Reading(ResponseModel):
    outputs: OutputStates | None = None
    id: int = Field(ge=1)
    sample_id: UUID
    device_id: str
    measured_at: AwareDatetime
    received_at: AwareDatetime
    temperature_c: float | None = Field(ge=-40, le=125)
    air_humidity_pct: float | None = Field(ge=0, le=100)
    light_raw: int | None = Field(ge=0, le=1023, strict=True)
    light_percent: float | None = Field(ge=0, le=100)
    illuminance_lux: float | None = Field(ge=0)
    sensor_errors: SensorErrors

    @model_validator(mode="after")
    def consistent_values(self):
        if (self.temperature_c is None) != (self.air_humidity_pct is None):
            raise ValueError("Неполная пара показаний DHT11")
        if (self.temperature_c is None) != bool(self.sensor_errors.dht11):
            raise ValueError("Несогласованные показания DHT11")
        has_light = self.light_raw is not None or self.illuminance_lux is not None
        if has_light == bool(self.sensor_errors.light):
            raise ValueError("Несогласованные показания света")
        if self.light_raw is not None and self.illuminance_lux is not None:
            raise ValueError("Неоднозначные единицы света")
        if self.light_percent is not None and self.light_raw is None:
            raise ValueError("Процент света без показания АЦП")
        return self


class DeviceState(ResponseModel):
    device_id: str
    online: StrictBool
    last_seen_at: AwareDatetime | None
    reading_stale: StrictBool
    latest_reading: Reading | None
    last_successful_dht_at: AwareDatetime | None
    last_successful_light_at: AwareDatetime | None
    dht_stale: StrictBool
    light_stale: StrictBool


class ReadingPage(ResponseModel):
    items: list[Reading]
    total: int = Field(ge=0, strict=True)
    limit: int = Field(ge=1, le=1000, strict=True)
    offset: int = Field(ge=0, strict=True)
