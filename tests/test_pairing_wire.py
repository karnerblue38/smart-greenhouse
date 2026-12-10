"""Проверка двух служб mDNS и HTTPS без датчиков, только на loopback."""

import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import pytest

from greenhouse_net.discovery import Discovery
from greenhouse_net.local import operator_key
from raspberry.commands import CommandWorker
from raspberry.config import ClientConfig
from raspberry.identity import BindingStore, Identity
from raspberry.outbox import Outbox
from raspberry.outputs import SimulatedOutputs
from raspberry.pairing import PairedTransport, serve_pairing
from raspberry.provision import provision
from raspberry.service import Uploader


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(predicate, seconds=15):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if result := predicate():
            return result
        time.sleep(0.1)
    pytest.fail("Истекло время ожидания обнаружения тестового прибора/сервера")


@contextmanager
def run_pc(port, lan_port):
    client = build_opener(ProxyHandler({}))

    def api(path, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(
            f"http://127.0.0.1:{port}/api/v1/{path}",
            data=data,
            method=method,
            headers={"X-API-Key": operator_key(), "Content-Type": "application/json"},
        )
        with client.open(request, timeout=7) as reply:
            return json.loads(reply.read()) if reply.status != 204 else None

    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "server.paired",
            "--control-port",
            str(port),
            "--lan-host",
            "127.0.0.1",
            "--lan-port",
            str(lan_port),
        ],
        cwd=Path(__file__).resolve().parents[1],
    ) as proc:
        try:

            def ready():
                if proc.poll() is not None:
                    pytest.fail("Сервер остановлен при запуске")
                try:
                    api("pairings")
                except OSError:
                    return False
                return True

            wait_for(ready)
            yield api
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.skipif(
    os.environ.get("GREENHOUSE_TEST_MDNS") != "1",
    reason="Реальный IPv4 multicast; включается GREENHOUSE_TEST_MDNS=1",
)
def test_pair_restart_server_at_new_endpoint_send_buffer_and_unpair(tmp_path, monkeypatch):
    monkeypatch.setenv("GREENHOUSE_STATE_DIR", str(tmp_path / "pc"))
    monkeypatch.setenv("GREENHOUSE_DB_PATH", str(tmp_path / "test.sqlite3"))
    kit = tmp_path / "kit"
    code = provision(kit)
    identity = Identity.load(kit / "device")
    uid, did = identity.device_uuid, identity.device_id
    pairing = {"device_uuid": uid, "device_id": did, "code": code}
    target = f"pairings/{uid}"
    qpath = tmp_path / "outbox.sqlite3"
    config = ClientConfig(
        server_url=None,
        device_id=did,
        queue_path=qpath,
        identity_dir=kit / "device",
        binding_path=tmp_path / "bound.json",
    )
    store = BindingStore(config.binding_path)
    queue = Outbox(qpath, did, 20)
    sample = {
        "sample_id": str(uuid4()),
        "measured_at": datetime.now(UTC).isoformat(),
        "temperature_c": 0.0,
        "air_humidity_pct": 45,
        "light_raw": 0,
    }
    queue.enqueue(sample)
    with serve_pairing(identity, kit / "device", store, 0, host="127.0.0.1") as port:
        device = Discovery("device", uid, port, device_id=did, interfaces=["127.0.0.1"])
        device.start()
        try:
            with run_pc(free_port(), free_port()) as api:
                wait_for(
                    lambda: any(i["device_uuid"] == uid for i in api("discovered-devices")["items"])
                )
                assert api(target, "PUT", pairing)["status"] == "active"
                first = store.current()
                assert first is not None
            # Оба устройства восстановили идентичность с диска, новый порт известен только DNS-SD.
            lan = free_port()
            with run_pc(free_port(), lan) as api:
                wait_for(lambda: (peer := device.get(first.server_uuid)) and peer.port == lan)
                wait_for(
                    lambda: any(i["device_uuid"] == uid for i in api("discovered-devices")["items"])
                )
                transport = PairedTransport(BindingStore(config.binding_path), device, config)
                assert Uploader(queue, transport, config).flush() == 1
                assert queue.count() == 0
                transport.send(sample)
                history = api(f"devices/{did}/readings")
                assert history["total"] == 1
                assert history["items"][0]["light_raw"] == 0
                outputs = SimulatedOutputs()
                worker = CommandWorker(transport, outputs, queue)
                commands = f"devices/{did}/commands"
                for body in (
                    {"actuator": "light", "enabled": True},
                    {"actuator": "servo", "angle": 95},
                ):
                    created = api(commands, "POST", body)
                    assert created["status"] == "pending"
                    worker.poll(Event())
                    assert api(f"{commands}/{created['id']}")["status"] == "succeeded"
                assert outputs.snapshot() == {"light": True, "servo_angle": 95}
                api(target, "DELETE", pairing)
                assert store.current() is None
                assert api(f"devices/{did}/readings")["total"] == 1
        finally:
            device.close()
