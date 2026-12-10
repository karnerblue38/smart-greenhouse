"""Локальный API для PyQt и отдельный HTTPS-приёмник для сопряжённых Pi."""

import argparse
import asyncio
import json
import logging
import os
import secrets
import signal
import socket
import tempfile
from contextlib import ExitStack, closing, nullcontext
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import uvicorn

from greenhouse_net.discovery import Discovery
from greenhouse_net.local import state_dir
from greenhouse_net.tls import fingerprint, generate_certificate
from server.app.config import Settings
from server.app.main import create_app, create_device_app
from server.app.pairing import PairingContext


def _identity(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = root / "identity"
    if not identity.is_dir():
        with tempfile.TemporaryDirectory(dir=root) as work:
            fresh = Path(work) / "identity"
            fresh.mkdir(mode=0o700)
            generate_certificate(fresh / "cert.pem", fresh / "key.pem")
            (fresh / "server.json").write_text(
                json.dumps({"server_uuid": str(uuid4()), "operator_key": secrets.token_urlsafe(32)})
            )
            (fresh / "server.json").chmod(0o600)
            try:
                fresh.rename(identity)
            except OSError:
                if not identity.is_dir():
                    raise
    fields = json.loads((identity / "server.json").read_text())
    uid = str(UUID(fields["server_uuid"]))
    key = fields["operator_key"]
    if not isinstance(key, str) or len(key) < 32:
        raise ValueError("Повреждён ключ оператора")
    return uid, key, identity / "cert.pem", identity / "key.pem"


class _ListenerServer(uvicorn.Server):
    # Один процесс обслуживает два порта. Остановкой обоих управляет main.
    def capture_signals(self):
        return nullcontext()


async def _run(args, stack):
    endpoints = []
    for host, port in (("127.0.0.1", args.control_port), (args.lan_host, args.lan_port)):
        sock = stack.enter_context(closing(socket.socket()))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(64)
        endpoints.append(sock)
    control_port, lan_port = [sock.getsockname()[1] for sock in endpoints]
    root = state_dir()
    uid, operator, cert, key = _identity(root)
    discovery = Discovery(
        "server",
        uid,
        lan_port,
        interfaces=None if args.lan_host == "0.0.0.0" else [args.lan_host],
    )
    pairing = PairingContext(
        discovery=discovery, server_uuid=uid, server_fingerprint=fingerprint(cert)
    )
    settings = replace(Settings.from_env(), api_key=operator)
    local = _ListenerServer(
        uvicorn.Config(
            create_app(settings, pairing=pairing), access_log=False, proxy_headers=False, ws="none"
        )
    )
    lan = _ListenerServer(
        uvicorn.Config(
            create_device_app(settings),
            ssl_keyfile=str(key),
            ssl_certfile=str(cert),
            access_log=False,
            proxy_headers=False,
            ws="none",
            limit_concurrency=32,
        )
    )
    servers = [local, lan]

    def stop(*_):
        for server in servers:
            server.should_exit = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        stack.callback(signal.signal, sig, signal.signal(sig, stop))

    with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
        json.dump({"port": control_port}, out)
    os.replace(out.name, root / "control.json")
    discovery.start()
    stack.callback(discovery.close)
    logging.getLogger("uvicorn.error").info(
        "PyQt: http://127.0.0.1:%s · Raspberry Pi: HTTPS/%s", control_port, lan_port
    )
    tasks = [
        asyncio.create_task(s.serve([sock])) for s, sock in zip(servers, endpoints, strict=True)
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        stop()
        await asyncio.gather(*tasks, return_exceptions=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--control-port",
        type=int,
        default=8000,
        help="Порт оператора (0 — выбрать свободный)",
    )
    parser.add_argument(
        "--lan-port",
        type=int,
        default=8443,
        help="Порт приборов (0 — выбрать свободный)",
    )
    parser.add_argument("--lan-host", default="0.0.0.0", help="IPv4 интерфейса для приборов")
    args = parser.parse_args(argv)
    if not all(0 <= port <= 65535 for port in (args.control_port, args.lan_port)):
        parser.error("Нужны порты 0–65535")
    try:
        with ExitStack() as stack:
            asyncio.run(_run(args, stack))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Не удалось запустить сервер: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
