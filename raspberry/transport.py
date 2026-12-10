"""HTTP POST с проверкой подтверждения и без автоматических перенаправлений."""

import json
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from raspberry.config import ClientConfig
from raspberry.errors import PermanentDeliveryError, RetryableDeliveryError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Не менять POST на GET и не пересылать ключ API другому адресату.
        return None


class HTTPTransport:
    def __init__(self, config: ClientConfig):
        self.endpoint = (
            f"{config.server_url.rstrip('/')}/api/v1/devices/{config.device_id}/readings"
        )
        self.device_id = config.device_id
        self.timeout = config.request_timeout_seconds
        self._api_key = config.api_key
        self._opener = build_opener(NoRedirect())

    def send(self, payload: dict) -> None:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key is not None:
            headers["X-API-Key"] = self._api_key
        request = Request(
            self.endpoint,
            data=json.dumps(payload, allow_nan=False, separators=(",", ":")).encode(),
            headers=headers,
            method="POST",
        )
        try:
            deadline = time.monotonic() + self.timeout
            with self._opener.open(request, timeout=self.timeout) as response:
                if response.status not in (200, 201):
                    raise PermanentDeliveryError("API не вернул ожидаемый статус 200/201")
                chunks = bytearray()
                while True:
                    if time.monotonic() >= deadline:
                        raise RetryableDeliveryError("Истекло время получения подтверждения API")
                    chunk = response.read1(min(4096, 65537 - len(chunks)))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > 65536:
                        raise PermanentDeliveryError("Слишком большое подтверждение API")
            try:
                acknowledgment = json.loads(chunks)
            except (ValueError, UnicodeError) as error:
                raise PermanentDeliveryError("API не вернул JSON подтверждение") from error
            if (
                not isinstance(acknowledgment, dict)
                or acknowledgment.get("sample_id") != payload["sample_id"]
                or acknowledgment.get("device_id") != self.device_id
            ):
                raise PermanentDeliveryError(
                    "Подтверждение API относится к другому пакету/устройству"
                )
        except HTTPError as error:
            code = error.code
            error.close()
            if code == 408 or code == 429 or 500 <= code <= 599:
                raise RetryableDeliveryError(f"API временно недоступно: HTTP {code}") from error
            raise PermanentDeliveryError(
                f"API отклонило пакет: HTTP {code}. "
                "Проверьте адрес, ключ и контракт; пакет сохранён"
            ) from error
        except (URLError, OSError, HTTPException) as error:
            raise RetryableDeliveryError("Не удалось получить подтверждение от API") from error
