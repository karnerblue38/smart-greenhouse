"""HTTPS с проверкой SHA-256 сертификата и начальным обменом SPAKE2."""

import hashlib
import hmac
import json
import re
import socket
import ssl
import subprocess
import time
from functools import lru_cache
from http.client import HTTPException, HTTPSConnection
from pathlib import Path


class CertificateMismatchError(ssl.SSLError):
    """TLS-узел предъявил другой сертификат; данные ещё не отправлены."""


def fingerprint(cert_path: Path) -> str:
    der = ssl.PEM_cert_to_DER_cert(Path(cert_path).read_text(encoding="ascii"))
    return hashlib.sha256(der).hexdigest()


def generate_certificate(cert_path: Path, key_path: Path) -> str:
    """Вызывается при подготовке прибора/ПК в новом приватном каталоге."""
    cert_path, key_path = Path(cert_path), Path(key_path)
    if cert_path.exists() or key_path.exists():
        raise FileExistsError("Сертификат или ключ уже существует")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-sha256",
            "-subj",
            "/CN=Greenhouse",
            "-days",
            "3650",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    key_path.chmod(0o600)
    return fingerprint(cert_path)


@lru_cache(maxsize=1)
def _client_context():
    # Обычные запросы проверяют точный отпечаток, полученный при сопряжении.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def pinned_json(
    host, port, fingerprint, method, path, body, *, headers=None, timeout=5, max_bytes=65536
):
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise ValueError("Некорректный отпечаток сертификата")
    return _exchange(host, port, fingerprint, method, path, body, headers, timeout, max_bytes)


def pairing_hello(host, port, message):
    # До проверки сертификата разрешено отправлять только публичный элемент SPAKE2.
    if not isinstance(message, str) or not re.fullmatch("41[0-9a-f]{64}", message):
        raise ValueError("Некорректное начало обмена")
    return _exchange(
        host, port, None, "POST", "/v1/pairing/code", {"message": message}, None, 5, 2048
    )


def _exchange(host, port, fingerprint, method, path, body, headers, timeout, max_bytes):
    data = (
        None
        if method == "GET"
        else json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
    )
    connection = HTTPSConnection(host, port, context=_client_context(), timeout=timeout)
    connection.auto_open = False
    deadline = time.monotonic() + timeout
    try:
        connection.connect()
        sock = connection.sock
        digest = hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest()
        if fingerprint is not None and not hmac.compare_digest(digest, fingerprint):
            raise CertificateMismatchError(
                "Отпечаток сертификата не соответствует сохранённой паре"
            )
        remaining = max(0.001, deadline - time.monotonic())
        sock.settimeout(remaining)
        connection.request(
            method,
            path,
            data,
            {"Content-Type": "application/json", "Accept": "application/json", **(headers or {})},
        )
        with connection.getresponse() as response:
            result = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Время запроса истекло")
                # HTTPResponse управляет сокетом после Connection: close.
                if sock.fileno() != -1:
                    sock.settimeout(remaining)
                chunk = response.read1(min(16384, max_bytes + 1 - len(result)))
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > max_bytes:
                    raise ValueError("Слишком большой ответ")
            if response.length not in (0, None):
                raise OSError("Ответ оборвался")
            return response.status, json.loads(result)
    except (HTTPException, socket.gaierror) as exc:
        raise OSError("Ошибка соединения HTTPS") from exc
    finally:
        connection.close()
