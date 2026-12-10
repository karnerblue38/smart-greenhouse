"""Форматирование величин и состояний без подмены пропусков нулём."""

from dataclasses import dataclass
from datetime import datetime

from desktop.models import DeviceState


def number(value: float | int | None, decimals=1) -> str:
    return "N/A" if value is None else f"{value:.{decimals}f}".replace(".", ",")


def local_time(value: datetime | None) -> str:
    return "нет данных" if value is None else value.astimezone().strftime("%d.%m.%Y %H:%M:%S %z")


@dataclass(frozen=True)
class SensorView:
    value: str
    unit: str
    status: str
    tone: str
    detail: str


def sensor_views(state: DeviceState | None, *, server_ok: bool) -> list[SensorView]:
    reading = state.latest_reading if state else None
    result = []
    for metric, unit, sensor in (
        ("temperature_c", "°C", "dht11"),
        ("air_humidity_pct", "%", "dht11"),
        ("light_raw", "код АЦП / 1023", "light"),
    ):
        value = getattr(reading, metric) if reading else None
        if sensor == "light" and reading and reading.illuminance_lux is not None:
            value, unit = reading.illuminance_lux, "лк"
        error = getattr(reading.sensor_errors, sensor) if reading else None
        last_at = None
        stale = True
        if state:
            last_at = (
                state.last_successful_dht_at
                if sensor == "dht11"
                else state.last_successful_light_at
            )
            stale = state.dht_stale if sensor == "dht11" else state.light_stale
        last_success = "нет данных"
        if last_at:
            moment = last_at.astimezone()
            last_success = (
                moment.strftime("%H:%M:%S")
                if moment.date() == datetime.now().astimezone().date()
                else moment.strftime("%d.%m.%Y %H:%M:%S")
            )
        detail = f"Последний успех: {last_success}"
        if error:
            status, tone = "Ошибка датчика", "error"
            detail = f"{error}\n{detail}"
        elif reading is None or value is None:
            status, tone = "Нет показаний", "muted"
        elif stale:
            status, tone = "Данные устарели", "warning"
        else:
            status, tone = "Актуальные данные", "ok"
        if tone == "ok" and server_ok and last_at:
            detail = f"Измерено в {last_success}"
        if sensor == "light" and reading and reading.light_raw is not None:
            calibration = (
                "Не откалибровано"
                if reading.light_percent is None
                else f"{number(reading.light_percent)} % по калибровке"
            )
            detail = (
                f"АЦП · {calibration}" if tone == "ok" and server_ok else f"{calibration}\n{detail}"
            )
        if not server_ok:
            status, tone = "Нет обновления с сервера", "warning"
            if reading:
                detail = f"Сохранённое показание: {local_time(reading.measured_at)}\n{detail}"
        decimals = 0 if metric == "light_raw" and unit != "лк" else 1
        if metric == "air_humidity_pct" and value is not None and float(value).is_integer():
            decimals = 0
        result.append(
            SensorView(
                number(value, decimals),
                unit,
                status,
                tone,
                detail,
            )
        )
    return result


def sample_summary(state: DeviceState | None, *, server_ok: bool) -> tuple[str, str]:
    """Единая подпись для всего замера с учётом неполных показаний."""
    if not state or not state.latest_reading:
        return "Нет показаний", "muted"
    if not server_ok:
        return "Нет связи с сервером", "warning"
    if not state.online:
        return "Нет связи с теплицей", "warning"
    errors = state.latest_reading.sensor_errors
    if errors.dht11 and errors.light:
        return "Оба датчика недоступны", "warning"
    if errors.dht11:
        return "Ошибка датчика DHT11", "warning"
    if errors.light:
        return "Ошибка датчика света", "warning"
    if state.reading_stale:
        return "Данные устарели", "warning"
    if state.dht_stale or state.light_stale:
        return "Часть данных устарела", "warning"
    return "Данные актуальны", "ok"
