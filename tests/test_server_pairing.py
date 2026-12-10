"""Доверие к владельцу, границы операторского API и переходы при сбоях сети."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from greenhouse_net import tls
from server.app.config import Settings
from server.app.main import create_app, create_device_app
from server.app.pairing import PairingContext


class DiscoveryStub:
    def __init__(self):
        self.items = {}

    def add(self, owner):
        self.items[owner["device_uuid"]] = SimpleNamespace(
            uuid=owner["device_uuid"], device_id=owner["device_id"], host="127.0.0.1", port=9443
        )

    def peers(self):
        return list(self.items.values())

    def get(self, uid):
        return self.items.get(uid)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    s = SimpleNamespace(
        settings=Settings(tmp_path / "test.sqlite3", api_key="operator-key"),
        owner=dict(
            version=1,
            device_uuid=str(uuid4()),
            device_id="greenhouse-01",
            fingerprint="a" * 64,
            owner_secret="secretXYZ" * 6,
        ),
        discovery=DiscoveryStub(),
        replies=[],
        requests=[],
    )
    s.context = PairingContext(s.discovery, str(uuid4()), "b" * 64)
    s.discovery.add(s.owner)

    def exchange(host, port, fingerprint, method, path, body, **kwargs):
        assert (host, port, fingerprint) == ("127.0.0.1", 9443, s.owner["fingerprint"])
        assert path == "/v1/pairing"
        assert kwargs["timeout"] > 0
        s.requests.append((method, dict(body)))
        if s.replies:
            result = s.replies.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return 200, {"device_uuid": s.owner["device_uuid"]}

    monkeypatch.setattr(tls, "pinned_json", exchange)

    def local():
        return TestClient(
            create_app(s.settings, pairing=s.context),
            client=("127.0.0.1", 34000),
            base_url="http://localhost",
            headers={"X-API-Key": s.settings.api_key},
        )

    s.local = local
    s.path = "/api/v1/pairings/" + s.owner["device_uuid"]
    s.readings = "/api/v1/devices/" + s.owner["device_id"] + "/readings"
    s.measurement = dict(
        sample_id=str(uuid4()),
        measured_at=datetime.now(UTC).isoformat(),
        temperature_c=20,
        air_humidity_pct=50,
        light_raw=2,
    )
    with local() as s.pc, TestClient(create_device_app(s.settings)) as s.pi:
        yield s


def test_pair_and_upload_with_device_scoped_token(rig):
    s = rig
    discovered = s.pc.get("/api/v1/discovered-devices").json()
    assert discovered["items"] == [
        {"device_id": "greenhouse-01", "device_uuid": s.owner["device_uuid"]}
    ]
    assert s.pc.put(s.path, json=s.owner).json()["status"] == "active"
    method, binding = s.requests[-1]
    assert method == "POST"
    assert binding["owner_secret"] == s.owner["owner_secret"]
    assert binding["server_uuid"] == s.context.server_uuid
    assert binding["server_fingerprint"] == s.context.server_fingerprint
    key = {"X-API-Key": binding["token"]}
    assert s.pi.post(s.readings, json=s.measurement, headers=key).status_code == 201
    assert s.pi.post(s.readings, json=s.measurement, headers=key).status_code == 200
    assert s.pc.get(s.readings).json()["total"] == 1
    assert (
        s.pi.post(
            s.readings.replace("greenhouse-01", "another"), json=s.measurement, headers=key
        ).status_code
        == 401
    )
    assert (
        s.pi.post(s.readings, json=s.measurement, headers={"X-API-Key": "operator-key"}).status_code
        == 401
    )
    assert s.pi.post(s.readings, json=s.measurement).status_code == 401
    assert s.pc.post(s.readings, json=s.measurement).status_code == 401
    assert s.pi.get("/api/v1/pairings", headers=key).status_code == 404
    assert s.pi.put(s.path, json=s.owner).status_code == 404
    assert s.pi.get("/docs").status_code == 404
    assert s.pi.get(s.readings, headers=key).status_code == 405
    assert "owner_secret" not in s.pc.get("/api/v1/pairings").text
    db_bytes = s.settings.database_path.read_bytes()
    assert binding["token"].encode() not in db_bytes
    assert s.owner["owner_secret"].encode() not in db_bytes


def test_operator_requires_local_host_peer_and_key(rig):
    s = rig
    for headers in (
        {"Host": "example.org"},
        {"Origin": "https://example.org"},
        {"X-API-Key": "bad"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert s.pc.put(s.path, json=s.owner, headers=headers).status_code in (401, 403)
    with TestClient(
        create_app(s.settings, pairing=s.context),
        client=("192.0.2.1", 34567),
        base_url="http://127.0.0.1",
    ) as remote:
        assert (
            remote.put(s.path, json=s.owner, headers={"X-API-Key": "operator-key"}).status_code
            == 403
        )
    assert not s.requests


def test_timeout_pending_recovers_same_token_even_after_server_restart(rig):
    s = rig
    s.replies.append(OSError("connection lost after write"))
    assert s.pc.put(s.path, json=s.owner).status_code == 503
    token = s.requests[-1][1]["token"]
    assert s.pc.get("/api/v1/pairings").json()["items"][0]["status"] == "pending"
    assert (
        s.pi.post(s.readings, json=s.measurement, headers={"X-API-Key": token}).status_code == 401
    )
    with s.local() as restarted:
        assert restarted.put(s.path, json=s.owner).status_code == 200
        assert s.requests[-1][1]["token"] == token
        assert restarted.put(s.path, json=s.owner).status_code == 200
        assert s.requests[-1][1]["token"] == token
    assert (
        s.pi.post(s.readings, json=s.measurement, headers={"X-API-Key": token}).status_code == 201
    )


def test_revocation_and_retry_preserve_history_and_rotate_access(rig):
    s = rig
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    token = s.requests[-1][1]["token"]
    assert (
        s.pi.post(s.readings, json=s.measurement, headers={"X-API-Key": token}).status_code == 201
    )
    s.discovery.items.clear()
    assert s.pc.request("DELETE", s.path, json=s.owner).status_code == 503
    assert s.pc.get("/api/v1/pairings").json()["items"][0]["status"] == "revoking"
    assert (
        s.pi.post(s.readings, json=s.measurement, headers={"X-API-Key": token}).status_code == 401
    )
    s.discovery.add(s.owner)
    with s.local() as restarted:
        assert restarted.request("DELETE", s.path, json=s.owner).status_code == 204
        assert s.requests[-1][0] == "DELETE"
        assert restarted.request("DELETE", s.path, json=s.owner).status_code == 204
        assert restarted.get("/api/v1/pairings").json()["items"] == []
        assert restarted.get(s.readings).json()["total"] == 1
        assert restarted.put(s.path, json=s.owner).status_code == 200
        assert s.requests[-1][1]["token"] != token


def test_reject_wrong_owner_mismatched_target_and_untrusted_path(rig):
    s = rig
    unknown = str(uuid4())
    assert (
        s.pc.put(s.path.replace(s.owner["device_uuid"], unknown), json=s.owner).status_code == 409
    )
    assert s.pc.put(s.path, json={**s.owner, "device_id": "wrong"}).status_code == 409
    assert s.pc.put(s.path, json={**s.owner, "url": "https://example.org"}).status_code == 422
    assert s.pc.get("/api/v1/pairings").json()["items"] == []
    s.replies.append((403, {"detail": s.owner["owner_secret"]}))
    response = s.pc.put(s.path, json=s.owner)
    assert response.status_code == 403 and s.owner["owner_secret"] not in response.text
    assert s.pc.get("/api/v1/pairings").json()["items"] == []
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    spoof = {**s.owner, "device_uuid": unknown}
    s.discovery.add(spoof)
    assert s.pc.put(s.path.replace(s.owner["device_uuid"], unknown), json=spoof).status_code == 409
    assert (
        s.pc.request("DELETE", s.path, json={**s.owner, "owner_secret": "q" * 40}).status_code
        == 403
    )


def test_manual_v2_upgrade_preserves_measurements(rig):
    s = rig
    settings = Settings(s.settings.database_path)
    with TestClient(create_app(settings)) as old:
        assert old.post(s.readings, json=s.measurement).status_code == 201
    with sqlite3.connect(settings.database_path) as db:
        db.execute("DROP TABLE pairings")
        db.execute("PRAGMA user_version=2")
    with s.local() as restarted:
        assert restarted.get(s.readings).json()["total"] == 1
        assert restarted.put(s.path, json=s.owner).status_code == 200
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4


def test_old_server_revokes_locally_after_ownership_transfer(rig):
    s = rig
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    token = s.requests[-1][1]["token"]
    s.replies.append((409, {"error": "different owner server"}))
    assert s.pc.request("DELETE", s.path, json=s.owner).status_code == 204
    assert s.pc.get("/api/v1/pairings").json()["items"] == []
    assert (
        s.pi.post(s.readings, json=s.measurement, headers={"X-API-Key": token}).status_code == 401
    )
    assert s.requests[-1] == (
        "DELETE",
        {"owner_secret": s.owner["owner_secret"], "server_uuid": s.context.server_uuid},
    )


def test_wrong_fingerprint_does_not_claim_id_or_forget_existing_pair(rig):
    s = rig
    s.replies.append(tls.CertificateMismatchError("mismatch"))
    assert s.pc.put(s.path, json=s.owner).status_code == 403
    assert s.pc.get("/api/v1/pairings").json()["items"] == []
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    s.replies.append(tls.CertificateMismatchError("mismatch"))
    assert s.pc.put(s.path, json=s.owner).status_code == 403
    assert s.pc.get("/api/v1/pairings").json()["items"][0]["status"] == "active"


def test_relaunching_legacy_app_cannot_impersonate_active_or_revoked_device(rig):
    s = rig
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    with TestClient(create_app(Settings(s.settings.database_path))) as legacy:
        assert legacy.post(s.readings, json=s.measurement).status_code == 401
        assert legacy.get(s.readings).json()["total"] == 0
        assert s.pc.request("DELETE", s.path, json=s.owner).status_code == 204
        assert legacy.post(s.readings, json=s.measurement).status_code == 401
        assert legacy.get(s.readings).json()["total"] == 0
        unrelated = s.readings.replace("greenhouse-01", "manual-pi")
        assert legacy.post(unrelated, json=s.measurement).status_code == 201


def test_paired_queue_only_exposes_device_operations(rig):
    s = rig
    path = "/api/v1/devices/greenhouse-01/commands"
    pending = f"{path}/pending"
    light = {"actuator": "light", "enabled": False, "angle": None}
    servo = {"actuator": "servo", "angle": 123}
    assert s.pc.post(path, json=servo).status_code == 409
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    key = {"X-API-Key": s.requests[-1][1]["token"]}
    for actuator in ("fan", "humidifier", "pump"):
        assert s.pc.post(path, json={**light, "actuator": actuator}).status_code == 422
    first = s.pc.post(path, json=light).json()
    second = s.pc.post(path, json=servo).json()
    assert first["enabled"] is False and first["angle"] is None
    assert second["angle"] == 123 and second["enabled"] is None
    assert "pairing_nonce" not in first
    result = f"{path}/{first['id']}/result"
    success = {"status": "succeeded"}
    for headers in ({}, {"X-API-Key": s.settings.api_key}, {"X-API-Key": "wrong"}):
        assert s.pi.get(pending, headers=headers).status_code == 401
        assert s.pi.post(result, json=success, headers=headers).status_code == 401
    other = path.replace("greenhouse-01", "greenhouse-02")
    assert s.pi.get(f"{other}/pending", headers=key).status_code == 401
    assert s.pi.post(result.replace(path, other), json=success, headers=key).status_code == 401
    assert s.pi.post(path, json=servo, headers=key).status_code == 404
    assert s.pi.get(path, headers=key).status_code == 404
    assert s.pi.get(f"{path}/{first['id']}", headers=key).status_code == 404
    assert s.pc.post(result, json=success).status_code == 401
    with TestClient(create_app(Settings(s.settings.database_path))) as standalone:
        assert standalone.post(path, json=servo).status_code == 401
        assert standalone.get(pending).status_code == 401
        assert standalone.post(result, json=success).status_code == 401
    assert s.pi.get(f"{pending}?limit=1", headers=key).json() == [first]
    assert s.pi.get(pending, headers=key).json() == [first, second]
    done = s.pi.post(result, json=success, headers=key).json()
    assert done["status"] == "succeeded"
    assert s.pi.post(result, json=success, headers=key).json() == done
    assert s.pi.get(pending, headers=key).json() == [second]
    outputs = {"light": False, "servo_angle": None}
    assert (
        s.pi.post(s.readings, json={**s.measurement, "outputs": outputs}, headers=key).status_code
        == 201
    )
    assert s.pc.get(s.readings).json()["items"][0]["outputs"] == outputs


def test_queue_does_not_cross_pair_generations_or_standalone(rig):
    s = rig
    path = "/api/v1/devices/greenhouse-01/commands"
    pending = f"{path}/pending"
    with TestClient(create_app(Settings(s.settings.database_path))) as standalone:
        legacy = standalone.post(path, json={"actuator": "light", "enabled": True}).json()
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    old_key = {"X-API-Key": s.requests[-1][1]["token"]}
    assert s.pi.get(pending, headers=old_key).json() == []
    payload = {"actuator": "servo", "angle": 88, "request_id": str(uuid4())}
    command = s.pc.post(path, json=payload).json()
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    assert s.pi.get(pending, headers=old_key).json() == [command]
    assert s.pc.request("DELETE", s.path, json=s.owner).status_code == 204
    assert s.pc.post(path, json=payload).status_code == 409
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    new_key = {"X-API-Key": s.requests[-1][1]["token"]}
    assert s.pi.get(pending, headers=old_key).status_code == 401
    assert s.pi.get(pending, headers=new_key).json() == []
    assert s.pc.post(path, json=payload).status_code == 409
    for item in (legacy, command):
        endpoint = f"{path}/{item['id']}"
        assert s.pc.get(endpoint).json()["status"] == "expired"
        assert (
            s.pi.post(
                f"{endpoint}/result", json={"status": "succeeded"}, headers=new_key
            ).status_code
            == 404
        )
    fresh = s.pc.post(path, json={**payload, "request_id": str(uuid4())}).json()
    assert s.pi.get(pending, headers=new_key).json() == [fresh]
    assert s.pc.get(path).json()["total"] == 3


def test_v3_upgrade_keeps_binding_and_history_but_isolates_old_queue(rig):
    s = rig
    assert s.pc.put(s.path, json=s.owner).status_code == 200
    key = {"X-API-Key": s.requests[-1][1]["token"]}
    old_outputs = {"light": True, "fan": False, "humidifier": True}
    measurement = {**s.measurement, "outputs": old_outputs}
    assert s.pi.post(s.readings, json=measurement, headers=key).status_code == 201
    # В v3 таблицы pairings и readings уже имели текущую структуру.
    # Схема commands не менялась с v1 до v3 включительно.
    old_schema = (Path(__file__).parent / "fixtures/schema_v1.sql").read_text()
    now = datetime.now(UTC)
    with sqlite3.connect(s.settings.database_path) as db:
        db.execute("DROP TABLE commands")
        db.executescript(old_schema)
        db.execute("PRAGMA user_version=3")
        for status in ("pending", "succeeded"):
            db.execute(
                """INSERT INTO commands VALUES (?, ?, ?, 'light', 1, 60, ?, ?, ?, ?, NULL)""",
                (
                    str(uuid4()),
                    s.owner["device_id"],
                    str(uuid4()),
                    status,
                    now.isoformat(),
                    (now + timedelta(seconds=60)).isoformat(),
                    now.isoformat() if status == "succeeded" else None,
                ),
            )
    path = "/api/v1/devices/greenhouse-01/commands"
    with s.local() as pc:
        assert s.pi.get(f"{path}/pending", headers=key).json() == []
        assert s.pi.post(s.readings, json=measurement, headers=key).status_code == 200
        assert pc.get(s.readings).json()["items"][0]["outputs"] == old_outputs
        assert [item["status"] for item in pc.get(path).json()["items"]] == ["succeeded", "expired"]
        fresh = pc.post(path, json={"actuator": "servo", "angle": 180}).json()
        assert s.pi.get(f"{path}/pending", headers=key).json() == [fresh]
    with sqlite3.connect(s.settings.database_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE commands SET enabled=0 WHERE actuator='servo'")
