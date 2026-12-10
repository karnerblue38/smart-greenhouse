"""Конфигурация TOML; ключ API берётся только из окружения."""

import math
import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

from raspberry.errors import ConfigurationError


@dataclass(frozen=True)
class ClientConfig:
    server_url: str | None
    queue_path: Path
    device_id: str = "greenhouse-01"
    sample_interval_seconds: float = 2.0
    request_timeout_seconds: float = 5.0
    retry_initial_seconds: float = 1.0
    retry_max_seconds: float = 60.0
    max_pending: int = 10000
    batch_size: int = 50
    control_enabled: bool = False
    dht_bcm: int = 4
    spi_bus: int = 0
    spi_device: int = 0
    spi_channel: int = 0
    spi_speed_hz: int = 100000
    light_calibration: dict[str, int] | None = None
    api_key: str | None = field(default=None, repr=False)

    identity_dir: Path = Path("identity")
    binding_path: Path = Path("binding.json")
    pairing_port: int = 8444

    def __post_init__(self) -> None:
        if self.api_key is not None and (
            not isinstance(self.api_key, str)
            or any(not 32 <= ord(character) <= 126 for character in self.api_key)
        ):
            raise ConfigurationError("GREENHOUSE_API_KEY должен содержать печатные ASCII символы")
        if self.server_url is not None:
            if not isinstance(self.server_url, str):
                raise ConfigurationError("server_url должен быть строкой HTTP/HTTPS")
            try:
                url = urlsplit(self.server_url)
                valid = (
                    url.scheme in {"http", "https"}
                    and url.hostname
                    and url.hostname != "0.0.0.0"
                    and url.port != 0
                    and not (url.username or url.password or url.query or url.fragment)
                    and url.path in {"", "/"}
                )
            except ValueError as error:
                raise ConfigurationError("Некорректный адрес сервера") from error
            if not valid:
                raise ConfigurationError(
                    "server_url: нужен адрес сервера без пути, ключей и 0.0.0.0"
                )
        if not isinstance(self.device_id, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,64}", self.device_id
        ):
            raise ConfigurationError("device_id: допустимы 1–64 латинские буквы, цифры, _ и -")
        for name, minimum, maximum in (
            ("sample_interval_seconds", 2, 3600),
            ("request_timeout_seconds", 0.1, 60),
            ("retry_initial_seconds", 0.1, 3600),
            ("retry_max_seconds", 0.1, 3600),
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not minimum <= value <= maximum
            ):
                raise ConfigurationError(f"{name}: нужен диапазон {minimum}–{maximum}")
        if self.retry_initial_seconds > self.retry_max_seconds:
            raise ConfigurationError("retry_initial_seconds не должен превышать retry_max_seconds")
        for name, minimum, maximum in (
            ("pairing_port", 1, 65535),
            ("max_pending", 1, 100000),
            ("batch_size", 1, 100),
            ("dht_bcm", 2, 27),
            ("spi_bus", 0, 0),
            ("spi_device", 0, 1),
            ("spi_channel", 0, 7),
            ("spi_speed_hz", 10000, 1000000),
        ):
            value = getattr(self, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ConfigurationError(f"{name}: нужно целое число {minimum}–{maximum}")
        if self.dht_bcm in {7, 8, 9, 10, 11}:
            raise ConfigurationError("DHT11 конфликтует с контактами SPI0")
        if type(self.control_enabled) is not bool:
            raise ConfigurationError("control_enabled должен быть true или false")
        if self.control_enabled and self.dht_bcm in {17, 18}:
            raise ConfigurationError("DHT11 конфликтует с выходами BCM17/18")
        calibration = self.light_calibration
        if calibration is not None and (
            not isinstance(calibration, dict)
            or set(calibration) != {"dark_raw", "bright_raw"}
            or any(
                type(value) is not int or not 0 <= value <= 1023 for value in calibration.values()
            )
        ):
            raise ConfigurationError("light_calibration: нужны dark_raw и bright_raw, целые 0–1023")
        if not isinstance(self.queue_path, Path):
            raise ConfigurationError("queue_path должен быть путём к SQLite")

    @classmethod
    def load(cls, path: Path) -> "ClientConfig":
        try:
            with path.open("rb") as stream:
                values = tomllib.load(stream)
        except FileNotFoundError as error:
            template = Path(__file__).resolve().with_name("config.example.toml")
            raise ConfigurationError(
                f"Не найден файл конфигурации {path.resolve()}. "
                f"Создайте его из шаблона {template} "
                "и подготовьте identity_dir или задайте server_url для ручного режима."
            ) from error
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise ConfigurationError(
                f"Не удалось прочитать конфигурацию {path}: {error}"
            ) from error
        allowed = {item.name for item in fields(cls)} - {"api_key"}
        unknown = set(values) - allowed
        if unknown:
            raise ConfigurationError(f"Неизвестные параметры: {', '.join(sorted(unknown))}")
        if "GREENHOUSE_SERVER_URL" in os.environ:
            values["server_url"] = os.environ["GREENHOUSE_SERVER_URL"]
        values.setdefault("server_url", None)
        for key, default in (
            ("queue_path", "../data/pi-outbox.sqlite3"),
            ("identity_dir", "identity"),
            ("binding_path", "../data/pi-binding.json"),
        ):
            value = values.get(key, default)
            if not isinstance(value, str) or not value.strip():
                raise ConfigurationError(f"{key} должен быть непустой строкой")
            values[key] = (path.resolve().parent / Path(value).expanduser()).resolve()
        if values["binding_path"] == values["queue_path"]:
            raise ConfigurationError("Очередь и данные пары требуют разных файлов")
        return cls(**values, api_key=os.environ.get("GREENHOUSE_API_KEY") or None)
