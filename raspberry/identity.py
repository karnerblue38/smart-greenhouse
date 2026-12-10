"""Индивидуальные реквизиты прибора и состояние сопряжения на диске."""

import hashlib
import hmac
import json
import os
import re
import ssl
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import RLock
from uuid import UUID

from raspberry.errors import ConfigurationError


def write_json(path: Path, data: dict | None) -> None:
    """Старый файл остаётся целым при ошибке записи или отключении питания."""
    path.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".greenhouse-")
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(name).unlink(missing_ok=True)


def valid_device_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value)


def valid_uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def valid_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)


def secret_hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Identity:
    device_uuid: str
    device_id: str
    owner_hash: str = field(repr=False)
    pairing_key: str | None = field(default=None, repr=False)
    owner_seed: str | None = field(default=None, repr=False)

    @staticmethod
    def owner_from_seed(seed):
        return hmac.digest(bytes.fromhex(seed), b"greenhouse/owner/v1", "sha256").hex()

    @classmethod
    def load(cls, directory):
        try:
            with (directory / "identity.json").open() as stream:
                identity = cls(**json.load(stream))
            if not (
                valid_uuid(identity.device_uuid)
                and valid_device_id(identity.device_id)
                and valid_sha256(identity.owner_hash)
            ):
                raise ValueError
            if identity.pairing_key is not None or identity.owner_seed is not None:
                if not (
                    valid_sha256(identity.pairing_key)
                    and valid_sha256(identity.owner_seed)
                    and identity.owns(cls.owner_from_seed(identity.owner_seed))
                ):
                    raise ValueError
            # Проверка сертификата/ключа до открытия GPIO и сети.
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(
                directory / "cert.pem", directory / "key.pem"
            )
            return identity
        except (OSError, ValueError, TypeError) as error:
            raise ConfigurationError(
                f"Некорректные реквизиты прибора в {directory}. "
                "Установите каталог device, созданный raspberry.provision."
            ) from error

    def owns(self, secret):
        return (
            isinstance(secret, str)
            and secret.isascii()
            and 32 <= len(secret) <= 256
            and hmac.compare_digest(self.owner_hash, secret_hash(secret))
        )


@dataclass(frozen=True)
class Binding:
    server_uuid: str
    server_fingerprint: str
    token: str = field(repr=False)

    def __post_init__(self):
        if not (
            valid_uuid(self.server_uuid)
            and valid_sha256(self.server_fingerprint)
            and isinstance(self.token, str)
            and re.fullmatch(r"[A-Za-z0-9_.~-]{32,256}", self.token)
        ):
            raise ValueError("Некорректные реквизиты пары")


class BindingStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = RLock()
        try:
            with path.open() as stream:
                record = json.load(stream)
            self._current = None if record is None else Binding(**record)
        except FileNotFoundError:
            self._current = None
        except (OSError, TypeError, ValueError) as error:
            raise ConfigurationError(f"Не удалось прочитать данные пары: {path}") from error

    def current(self):
        with self.lock:
            return self._current

    def bind(self, binding):
        with self.lock:
            if self._current != binding:
                write_json(self.path, asdict(binding))
                self._current = binding

    def unbind(self, server_uuid):
        with self.lock:
            if self._current is not None:
                if self._current.server_uuid != server_uuid:
                    raise ValueError("Пара уже принадлежит другому серверу")
                write_json(self.path, None)
                self._current = None
