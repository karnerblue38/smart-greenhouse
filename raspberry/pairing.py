"""TLS управления парой и доставка по динамическому объявлению связанного сервера."""

import json
import logging
import socket
import ssl
import threading
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer

from greenhouse_net.pairing_code import answer
from greenhouse_net.tls import fingerprint, pinned_json
from raspberry.errors import PermanentDeliveryError, RetryableDeliveryError
from raspberry.identity import Binding, BindingStore, valid_uuid

logger = logging.getLogger(__name__)


class PairingHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Во входных запросах бывают реквизиты. Пишем в журнал только события службы.
        pass

    def _respond(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _change_pair(self, remove):
        code_request = self.path == "/v1/pairing/code" and not remove
        if self.path != "/v1/pairing" and not code_request:
            self._respond(404, {"error": "path"})
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                raise ValueError
            length = int(lengths[0])
            if not 0 < length <= 4096:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError
            if code_request:
                self._code_request(payload)
                return
            if not self.server.identity.owns(payload.pop("owner_secret", None)):
                self._respond(HTTPStatus.FORBIDDEN, {"error": "owner"})
                return
            if remove:
                if set(payload) != {"server_uuid"} or not valid_uuid(payload["server_uuid"]):
                    raise ValueError
                try:
                    self.server.store.unbind(payload["server_uuid"])
                except ValueError:
                    self._respond(409, {"error": "different owner server"})
                    return
            else:
                self.server.store.bind(Binding(**payload))
        except (ValueError, TypeError, RecursionError):
            self._respond(400, {"error": "invalid request"})
            return
        except OSError:
            self._respond(503, {"error": "cannot commit pairing"})
            return
        self._respond(200, {"device_uuid": self.server.identity.device_uuid})

    def _code_request(self, payload):
        identity = self.server.identity
        if not identity.pairing_key:
            self._respond(404, {"error": "code unavailable"})
            return
        if set(payload) != {"message"}:
            raise ValueError
        # Даже при отсутствии финального запроса выдача ответа уже считается попыткой.
        attempts = self.server.attempts
        now = time.monotonic()
        while attempts and now - attempts[0] >= 60:
            attempts.popleft()
        if len(attempts) >= 5:
            self._respond(429, {"error": "retry later"})
            return
        attempts.append(now)
        owner = dict(
            version=1,
            device_uuid=identity.device_uuid,
            device_id=identity.device_id,
            fingerprint=self.server.fingerprint,
            owner_secret=identity.owner_from_seed(identity.owner_seed),
        )
        self._respond(200, answer(bytes.fromhex(identity.pairing_key), payload["message"], owner))

    def do_POST(self):
        self._change_pair(False)

    def do_DELETE(self):
        self._change_pair(True)


class PairingServer(HTTPServer):
    """Один обслуживающий поток. Таймаут действует с самого начала TLS."""

    request_queue_size = 4

    def __init__(self, address, identity, directory, store):
        self.identity = identity
        self.attempts = deque()
        self.fingerprint = fingerprint(directory / "cert.pem")
        self.store = store
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(directory / "cert.pem", directory / "key.pem")
        super().__init__(address, PairingHandler)

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(4)
        try:
            secured = self.context.wrap_socket(
                client, server_side=True, do_handshake_on_connect=False
            )
        except BaseException:
            client.close()
            raise
        return secured, address

    def process_request(self, request, client_address):
        # Общий предел для handshake, заголовков и тела, в том числе при медленном вводе.
        def interrupt():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        deadline = threading.Timer(6, interrupt)
        deadline.daemon = True
        deadline.start()
        try:
            request.do_handshake()
            super().process_request(request, client_address)
        except OSError:
            self.close_request(request)
        finally:
            deadline.cancel()

    def handle_error(self, request, client_address):
        logger.warning("Не удалось обработать входящий запрос сопряжения")


@contextmanager
def serve_pairing(identity, directory, store, port, *, host="0.0.0.0"):
    with ExitStack() as stack:
        server = stack.enter_context(PairingServer((host, port), identity, directory, store))
        thread = threading.Thread(
            target=server.serve_forever, name="greenhouse-pairing", daemon=True
        )
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        yield server.server_port


class PairedTransport:
    def __init__(self, store, discovery, config):
        self.store, self.discovery = store, discovery
        self.device_id = config.device_id
        self.timeout = config.request_timeout_seconds

    def _command_request(self, binding, method, suffix, body=None):
        server = self.discovery.get(binding.server_uuid)
        if server is None or self.store.current() != binding:
            raise RetryableDeliveryError("Нет соединения с сервером команд")
        try:
            status, response = pinned_json(
                server.host,
                server.port,
                binding.server_fingerprint,
                method,
                f"/api/v1/devices/{self.device_id}/commands/{suffix}",
                body,
                headers={"X-API-Key": binding.token},
                timeout=min(4, self.timeout),
            )
        except (OSError, ValueError) as exc:
            raise RetryableDeliveryError("Нет ответа от службы команд") from exc
        if status != 200:
            raise RetryableDeliveryError(f"Служба команд вернула HTTP {status}")
        return response

    def commands(self, binding):
        return self._command_request(binding, "GET", "pending?limit=1")

    def report(self, binding, cid, result):
        ack = self._command_request(binding, "POST", f"{cid}/result", result)
        if (
            not isinstance(ack, dict)
            or ack.get("id") != cid
            or ack.get("device_id") != self.device_id
            or ack.get("status") != result["status"]
        ):
            raise RetryableDeliveryError("Ответ не соответствует результату команды")

    def send(self, payload):
        binding = self.store.current()
        if binding is None:
            raise RetryableDeliveryError("Прибор ожидает сопряжения в PyQt")
        server = self.discovery.get(binding.server_uuid)
        if server is None:
            raise RetryableDeliveryError("Сопряжённый сервер пока не найден в сети")
        try:
            status, reply = pinned_json(
                server.host,
                server.port,
                binding.server_fingerprint,
                "POST",
                f"/api/v1/devices/{self.device_id}/readings",
                payload,
                headers={"X-API-Key": binding.token},
                timeout=self.timeout,
            )
        except (OSError, ValueError) as error:
            raise RetryableDeliveryError("Не получено защищённое подтверждение сервера") from error
        if status in {401, 403, 408, 429} or 500 <= status <= 599:
            raise RetryableDeliveryError(f"Сервер временно не принимает пакет (HTTP {status})")
        if status not in {200, 201}:
            raise PermanentDeliveryError(
                f"API отклонило измерение (HTTP {status}); очередь сохранена"
            )
        if (
            not isinstance(reply, dict)
            or reply.get("sample_id") != payload["sample_id"]
            or reply.get("device_id") != self.device_id
        ):
            raise PermanentDeliveryError("Подтверждение не соответствует отправленной выборке")


@contextmanager
def paired_transport(config, identity):
    try:
        from greenhouse_net.discovery import Discovery
    except ModuleNotFoundError as error:
        from raspberry.errors import ConfigurationError

        raise ConfigurationError("Установите зависимости Raspberry Pi с zeroconf") from error
    store = BindingStore(config.binding_path)
    with serve_pairing(identity, config.identity_dir, store, config.pairing_port) as port:
        discovery = Discovery("device", identity.device_uuid, port, device_id=identity.device_id)
        try:
            discovery.start()
            yield PairedTransport(store, discovery, config)
        finally:
            discovery.close()
