"""Контракт API. Управление только ручное, влажность — только воздуха."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Path
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    computed_field,
    model_validator,
)

DeviceId = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


ServoAngle = Annotated[int, Field(ge=0, le=180, strict=True)]


class OutputStates(APIModel):
    light: StrictBool | None
    servo_angle: ServoAngle | None


class LegacyOutputStates(APIModel):
    fan: StrictBool
    humidifier: StrictBool
    light: StrictBool


ErrorText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class SensorErrors(APIModel):
    dht11: ErrorText | None = None
    light: ErrorText | None = None


class LightCalibration(APIModel):
    dark_raw: int = Field(ge=0, le=1023, strict=True)
    bright_raw: int = Field(ge=0, le=1023, strict=True)

    def percent(self, raw: int) -> float | None:
        if self.bright_raw == self.dark_raw:
            return None
        value = (raw - self.dark_raw) / (self.bright_raw - self.dark_raw) * 100
        return max(0.0, min(100.0, value))


class ReadingCreate(APIModel):
    sample_id: UUID
    measured_at: AwareDatetime
    temperature_c: float | None = Field(default=None, ge=-40, le=125)
    air_humidity_pct: float | None = Field(default=None, ge=0, le=100)
    # Совместимость с уже записанными показаниями настоящих датчиков люксов.
    illuminance_lux: float | None = Field(default=None, ge=0)
    light_raw: int | None = Field(default=None, ge=0, le=1023, strict=True)
    light_calibration: LightCalibration | None = None
    sensor_errors: SensorErrors = Field(default_factory=SensorErrors)
    outputs: OutputStates | LegacyOutputStates | None = None

    @model_validator(mode="after")
    def validate_sensor_readings(self) -> "ReadingCreate":
        if (self.temperature_c is None) != (self.air_humidity_pct is None):
            raise ValueError("Температура и влажность DHT11 передаются вместе")
        if self.temperature_c is None and self.sensor_errors.dht11 is None:
            raise ValueError("При отсутствии показаний DHT11 укажите sensor_errors.dht11")
        if self.temperature_c is not None and self.sensor_errors.dht11 is not None:
            raise ValueError("При ошибке DHT11 текущие температура и влажность должны быть null")
        if self.light_raw is not None and self.illuminance_lux is not None:
            raise ValueError("Передавайте light_raw либо illuminance_lux, не оба значения")
        has_light = self.light_raw is not None or self.illuminance_lux is not None
        if not has_light and self.sensor_errors.light is None:
            raise ValueError("При отсутствии показаний света укажите sensor_errors.light")
        if has_light and self.sensor_errors.light is not None:
            raise ValueError("При ошибке света текущие показания должны быть null")
        if self.light_calibration is not None and self.light_raw is None:
            raise ValueError("light_calibration применяется только к light_raw MCP3008")
        return self

    @computed_field
    @property
    def light_percent(self) -> float | None:
        if self.light_raw is None or self.light_calibration is None:
            return None
        return self.light_calibration.percent(self.light_raw)


class Reading(ReadingCreate):
    id: int
    device_id: str
    received_at: AwareDatetime


class ReadingPage(APIModel):
    items: list[Reading]
    total: int
    limit: int
    offset: int


class MetricSummary(APIModel):
    minimum: float | None
    maximum: float | None
    change_hour: float | None


class ReadingSummary(APIModel):
    device_id: str
    sample_id: UUID
    temperature_c: MetricSummary
    air_humidity_pct: MetricSummary
    light: MetricSummary
    light_unit: Literal["raw", "lux"]


class Actuator(StrEnum):
    FAN = "fan"
    HUMIDIFIER = "humidifier"
    LIGHT = "light"
    SERVO = "servo"


class CommandStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    EXPIRED = "expired"


class CommandCreate(APIModel):
    request_id: UUID = Field(default_factory=uuid4)
    actuator: Actuator
    enabled: StrictBool | None = None
    angle: ServoAngle | None = None
    ttl_seconds: int = Field(default=60, ge=1, le=3600, strict=True)

    @model_validator(mode="after")
    def validate_target(self) -> "CommandCreate":
        if self.actuator == Actuator.SERVO:
            if self.angle is None or self.enabled is not None:
                raise ValueError("Для сервопривода задайте только angle от 0 до 180")
        elif self.enabled is None or self.angle is not None:
            raise ValueError("Для переключателя задайте только enabled")
        return self


class Command(CommandCreate):
    id: UUID
    device_id: str
    status: CommandStatus
    created_at: AwareDatetime
    expires_at: AwareDatetime
    completed_at: AwareDatetime | None
    error: str | None


class CommandPage(APIModel):
    items: list[Command]
    total: int
    limit: int
    offset: int


class CommandResult(APIModel):
    status: Literal["succeeded", "failed"]
    error: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_error(self) -> "CommandResult":
        if self.status == "failed" and (self.error is None or not self.error.strip()):
            raise ValueError("Для failed необходимо описание ошибки")
        if self.status == "succeeded" and self.error is not None:
            raise ValueError("Для succeeded поле error должно быть null")
        return self


class DeviceState(APIModel):
    device_id: str
    online: bool
    last_seen_at: AwareDatetime | None
    reading_stale: bool
    latest_reading: Reading | None
    last_successful_dht_at: AwareDatetime | None
    last_successful_light_at: AwareDatetime | None
    dht_stale: bool
    light_stale: bool
