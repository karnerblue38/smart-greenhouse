"""Provisioning, TLS-подключение к настоящему обработчику и восстановление очереди."""

import json
import ssl
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from greenhouse_net.tls import fingerprint, pinned_json
from raspberry.config import ClientConfig
from raspberry.errors import PermanentDeliveryError, RetryableDeliveryError
from raspberry.identity import Binding, BindingStore, Identity
from raspberry.main import main
from raspberry.outbox import Outbox
from raspberry.pairing import PairedTransport, serve_pairing
from raspberry.provision import provision
from raspberry.service import Uploader


@pytest.fixture
def kit(tmp_path):
    output = tmp_path / "kit"
    provision(output, "greenhouse-01")
    device = output / "device"
    owner = json.loads((output / "owner.json").read_text())
    return device, Identity.load(device), owner


def test_provision_is_unique_and_never_overwrites(tmp_path, kit):
    directory, identity, owner = kit
    assert (directory / "key.pem").stat().st_mode & 0o077 == 0
    assert (directory.parent / "owner.json").stat().st_mode & 0o077 == 0
    assert owner["fingerprint"] == fingerprint(directory / "cert.pem")
    assert owner["device_uuid"] == identity.device_uuid and identity.owns(owner["owner_secret"])
    assert owner["owner_secret"] not in (directory / "identity.json").read_text()
    with pytest.raises(FileExistsError):
        provision(directory.parent)
    another = tmp_path / "second"
    provision(another)
    second = json.loads((another / "owner.json").read_text())
    for name in ("device_id", "device_uuid", "owner_secret", "fingerprint"):
        assert second[name] != owner[name]


def test_auto_config_does_not_need_network_or_persist_runtime_state(tmp_path, kit, monkeypatch):
    directory, _, _ = kit
    monkeypatch.delenv("GREENHOUSE_SERVER_URL", raising=False)
    monkeypatch.setattr("raspberry.main.load_sensors", Mock(side_effect=AssertionError))
    cfg = tmp_path / "pi.toml"
    cfg.write_text(f'identity_dir="{directory}"\nqueue_path="queue"\nbinding_path="binding"')
    assert main(["--config", str(cfg), "--check-config"]) == 0
    assert not (tmp_path / "queue").exists() and not (tmp_path / "binding").exists()


def test_pairing_is_pinned_owner_checked_persistent_and_recoverable(tmp_path, kit):
    directory, identity, owner = kit
    path = tmp_path / "pair.json"
    store = BindingStore(path)
    server1, server2 = str(uuid4()), str(uuid4())
    data = {
        "owner_secret": owner["owner_secret"],
        "server_uuid": server1,
        "server_fingerprint": "c" * 64,
        "token": "a" * 64,
    }
    with serve_pairing(identity, directory, store, 0, host="127.0.0.1") as port:

        def request(method, body, pin=owner["fingerprint"]):
            return pinned_json("127.0.0.1", port, pin, method, "/v1/pairing", body)

        with pytest.raises(ssl.SSLError):
            request("POST", data, "0" * 64)
        assert not path.exists()
        assert request("POST", {**data, "owner_secret": "invalid"})[0] == 403
        assert request("POST", {**data, "server_uuid": "invalid"})[0] == 400
        assert store.current() is None
        ok = (200, {"device_uuid": owner["device_uuid"]})
        assert request("POST", data) == ok
        stat = path.stat()
        assert stat.st_mode & 0o077 == 0
        assert request("POST", data) == ok
        assert stat.st_ino == path.stat().st_ino
        assert BindingStore(path).current().server_uuid == server1
        assert request("POST", {**data, "server_uuid": server2, "token": "b" * 64}) == ok
        assert BindingStore(path).current().server_uuid == server2
        off = {"owner_secret": data["owner_secret"], "server_uuid": server1}
        assert request("DELETE", off)[0] == 409
        assert request("DELETE", {**off, "server_uuid": server2, "owner_secret": None})[0] == 403
        assert store.current().server_uuid == server2
        assert request("DELETE", {**off, "server_uuid": server2}) == ok
        assert request("DELETE", {**off, "server_uuid": server2}) == ok
        assert BindingStore(path).current() is None


def test_unpaired_and_rejected_telemetry_survives_until_rediscovery_and_valid_ack(
    tmp_path, monkeypatch
):
    cfg = ClientConfig(None, tmp_path / "queue", device_id="test-pi")
    queue = Outbox(cfg.queue_path, cfg.device_id, max_pending=5)
    sample = {"sample_id": str(uuid4())}
    queue.enqueue(sample)
    store = BindingStore(tmp_path / "binding")
    discovery = Mock()
    transport = PairedTransport(store, discovery, cfg)
    uploader = Uploader(queue, transport, cfg)
    with pytest.raises(RetryableDeliveryError):
        uploader.flush()
    discovery.get.assert_not_called()
    original = Binding(str(uuid4()), "a" * 64, "b" * 64)
    store.bind(original)
    discovery.get.return_value = None
    with pytest.raises(RetryableDeliveryError):
        uploader.flush()
    discovery.get.return_value = SimpleNamespace(host="192.0.2.1", port=8100)
    send = Mock(return_value=(403, {}))
    monkeypatch.setattr("raspberry.pairing.pinned_json", send)
    with pytest.raises(RetryableDeliveryError):
        uploader.flush()
    send.return_value = (200, {"device_id": cfg.device_id, "sample_id": str(uuid4())})
    with pytest.raises(PermanentDeliveryError):
        uploader.flush()
    assert queue.count() == 1
    recovery = Binding(str(uuid4()), "c" * 64, "d" * 64)
    store.bind(recovery)
    discovery.get.return_value = SimpleNamespace(host="192.0.2.2", port=8101)
    send.return_value = (201, {"device_id": cfg.device_id, **sample})
    assert uploader.flush() == 1 and queue.count() == 0
    discovery.get.assert_called_with(recovery.server_uuid)
    send.assert_called_with(
        "192.0.2.2",
        8101,
        recovery.server_fingerprint,
        "POST",
        "/api/v1/devices/test-pi/readings",
        sample,
        headers={"X-API-Key": recovery.token},
        timeout=5.0,
    )


def test_demo_kit_needs_no_owner_file(tmp_path, monkeypatch):
    monkeypatch.setattr("raspberry.provision.secrets.randbelow", lambda _: 12345)
    kit = tmp_path / "demo"
    code = provision(kit, "demo-01", backup=False)
    assert code == "00012345"
    assert not (kit / "owner.json").exists()
    identity = Identity.load(kit / "device")
    assert identity.pairing_key and identity.owner_seed
    assert identity.pairing_key not in repr(identity)
    assert identity.owner_seed not in repr(identity)
    assert "code" not in json.loads((kit / "device" / "identity.json").read_text())


def test_original_kit_still_loads_and_authenticates_owner(kit):
    directory, _, backup = kit
    path = directory / "identity.json"
    fields = json.loads(path.read_text())
    fields.pop("pairing_key")
    fields.pop("owner_seed")
    path.write_text(json.dumps(fields))
    identity = Identity.load(directory)
    assert identity.pairing_key is None
    assert identity.owns(backup["owner_secret"])
