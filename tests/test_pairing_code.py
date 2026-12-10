"""Операторское API и настоящая служба сопряжения Pi на локальном интерфейсе."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from greenhouse_net.discovery import Peer
from raspberry.identity import BindingStore, Identity
from raspberry.pairing import serve_pairing
from raspberry.provision import provision
from server.app.config import Settings
from server.app.main import create_app
from server.app.pairing import PairingContext

PAIRINGS = "/api/v1/pairings"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    kit = tmp_path / "kit"
    with monkeypatch.context() as preparation:
        preparation.setattr("raspberry.provision.secrets.randbelow", lambda _: 427139)
        code = provision(kit, "greenhouse-02")
    assert code == "00427139"
    identity = Identity.load(kit / "device")
    device = {"device_uuid": identity.device_uuid, "device_id": identity.device_id}
    store = BindingStore(tmp_path / "binding.json")
    settings = Settings(tmp_path / "operator.sqlite3", api_key="operator-key")
    with serve_pairing(identity, kit / "device", store, 0, host="127.0.0.1") as port:
        peer = Peer(identity.device_uuid, identity.device_id, "127.0.0.1", port)
        # Подменяем только обнаружение. HTTPS и обработчик на Pi участвуют в каждом обмене.
        discovery = SimpleNamespace(get={peer.uuid: peer}.get, peers=lambda: [peer])
        context = PairingContext(discovery, str(uuid4()), "b" * 64)
        with TestClient(
            create_app(settings, pairing=context),
            client=("127.0.0.1", 34000),
            base_url="http://localhost",
            headers={"X-API-Key": settings.api_key},
        ) as pc:
            yield SimpleNamespace(
                pc=pc,
                path=f"{PAIRINGS}/{peer.uuid}",
                body={**device, "code": code},
                active={**device, "status": "active"},
                store=store,
                context=context,
                database=settings.database_path,
            )


def assert_code_not_stored(rig):
    # Проверяем и файл БД, и возможный журнал SQLite.
    assert rig.database.is_file()
    for file in rig.database.parent.glob(rig.database.name + "*"):
        assert rig.body["code"].encode() not in file.read_bytes()


def test_code_pair_repeat_unpair_and_reconnect(rig):
    s = rig
    response = s.pc.put(s.path, json=s.body)
    assert response.status_code == 200 and response.json() == s.active
    first = s.store.current()
    assert first.server_uuid == s.context.server_uuid
    assert first.server_fingerprint == s.context.server_fingerprint
    assert s.pc.put(s.path, json=s.body).json() == s.active
    assert s.store.current() == first
    assert s.pc.get(PAIRINGS).json() == {"items": [s.active]}

    assert_code_not_stored(s)
    assert s.pc.request("DELETE", s.path, json=s.body).status_code == 204
    assert BindingStore(s.store.path).current() is None
    assert s.pc.get(PAIRINGS).json() == {"items": []}
    assert s.pc.put(s.path, json=s.body).json() == s.active
    assert s.store.current().token != first.token
    assert_code_not_stored(s)


def test_wrong_code_preserves_both_sides_of_pair(rig):
    s = rig
    wrong = {**s.body, "code": "00427138"}
    refused = s.pc.put(s.path, json=wrong)
    assert refused.status_code == 403 and wrong["code"] not in refused.text
    assert s.store.current() is None
    assert s.pc.get(PAIRINGS).json() == {"items": []}

    assert s.pc.put(s.path, json=s.body).json() == s.active
    before = s.store.current()
    for method in ("PUT", "DELETE"):
        response = s.pc.request(method, s.path, json=wrong)
        assert response.status_code == 403 and wrong["code"] not in response.text
        assert s.store.current() == before
        assert s.pc.get(PAIRINGS).json() == {"items": [s.active]}


def test_invalid_input_never_echoes_pairing_code(rig):
    s = rig
    for method in ("PUT", "DELETE"):
        for invalid in ("1234567", "123456789", "12a45678", 12345678, "１２３４５６７８"):
            response = s.pc.request(method, s.path, json={**s.body, "code": invalid})
            assert response.status_code == 422
            assert str(invalid) not in str(response.json())
        for invalid_device in ({"device_uuid": "bad-uuid"}, {"device_id": "bad/id"}):
            response = s.pc.request(method, s.path, json={**s.body, **invalid_device})
            assert response.status_code == 422
            assert s.body["code"] not in response.text
    assert s.store.current() is None
    assert s.pc.get(PAIRINGS).json() == {"items": []}


def test_pi_limits_pairing_exchanges(rig, monkeypatch):
    s = rig
    now = 100.0
    monkeypatch.setattr("raspberry.pairing.time", SimpleNamespace(monotonic=lambda: now))
    wrong = {**s.body, "code": "00427138"}
    for _ in range(5):
        assert s.pc.put(s.path, json=wrong).status_code == 403
    now += 59
    response = s.pc.put(s.path, json=s.body)
    assert response.status_code == 429
    assert s.body["code"] not in response.text
    assert s.store.current() is None
    assert s.pc.get(PAIRINGS).json() == {"items": []}
    now += 1
    assert s.pc.put(s.path, json=s.body).json() == s.active
