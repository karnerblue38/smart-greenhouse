"""Интеграционные проверки API с настоящей временной базой SQLite."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import server.app.repository as repository_module
from server.app.config import Settings
from server.app.main import create_app

BASE = "/api/v1/devices/greenhouse-01"
OTHER = "/api/v1/devices/greenhouse-02"


@pytest.fixture
def settings(tmp_path):
    return Settings(database_path=tmp_path / "greenhouse.sqlite3")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def sample(**changes):
    payload = {
        "sample_id": str(uuid4()),
        "measured_at": datetime.now(UTC).isoformat(),
        "temperature_c": 25.4,
        "air_humidity_pct": 61.2,
        "illuminance_lux": 430,
        "outputs": {"fan": False, "humidifier": False, "light": True},
    }
    payload.update(changes)
    return payload


def manual_command(**changes):
    payload = {
        "request_id": str(uuid4()),
        "actuator": "fan",
        "enabled": True,
        "ttl_seconds": 60,
    }
    payload.update(changes)
    return payload


def test_health_and_openapi(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    assert client.get(f"{BASE}/state").status_code == 404


def test_reading_retry_does_not_duplicate_history(client):
    payload = sample()
    original = client.post(f"{BASE}/readings", json=payload)
    assert original.status_code == 201
    repeated = client.post(f"{BASE}/readings", json=payload)
    assert repeated.status_code == 200
    assert original.json() == repeated.json()
    conflicting = client.post(f"{BASE}/readings", json={**payload, "temperature_c": 30})
    assert conflicting.status_code == 409
    assert client.get(f"{BASE}/readings").json()["total"] == 1


def test_history_uses_measurement_time_and_normalizes_timezone(client):
    now = datetime.now(UTC).replace(microsecond=0)
    newest = sample(measured_at=now.astimezone(timezone(timedelta(hours=5))).isoformat())
    older = sample(measured_at=(now - timedelta(minutes=2)).isoformat())
    oldest = sample(measured_at=(now - timedelta(minutes=4)).isoformat())
    for payload in (newest, oldest, older):
        assert client.post(f"{BASE}/readings", json=payload).status_code == 201

    state = client.get(f"{BASE}/state").json()
    assert state["latest_reading"]["sample_id"] == newest["sample_id"]
    assert state["online"] is True
    assert state["reading_stale"] is False

    page = client.get(f"{BASE}/readings", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 3
    assert page["items"][0]["sample_id"] == older["sample_id"]
    filtered = client.get(
        f"{BASE}/readings",
        params={
            "start": (now - timedelta(minutes=3)).isoformat(),
            "end": (now - timedelta(minutes=1)).isoformat(),
        },
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["sample_id"] == older["sample_id"]


def test_connected_pi_with_old_buffered_reading_has_stale_sensor_data(client):
    client.post(
        f"{BASE}/readings",
        json=sample(measured_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat()),
    )
    state = client.get(f"{BASE}/state").json()
    assert state["online"] is True
    assert state["reading_stale"] is True


@pytest.mark.parametrize(
    "changes",
    [
        {"air_humidity_pct": 101},
        {"illuminance_lux": -1},
        {"temperature_c": "NaN"},
        {"soil_humidity_pct": 30},
        {"measured_at": "2026-01-01T10:00:00"},
    ],
)
def test_invalid_readings_are_rejected_without_writing(client, changes):
    assert client.post(f"{BASE}/readings", json=sample(**changes)).status_code == 422
    assert client.get(f"{BASE}/readings").json()["total"] == 0


def test_non_finite_json_returns_validation_error_instead_of_server_error(client):
    payload = sample(temperature_c="NON_FINITE")
    import json

    body = json.dumps(payload).replace('"NON_FINITE"', "NaN")
    response = client.post(
        f"{BASE}/readings", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422


def test_invalid_history_filters(client):
    assert client.get(f"{BASE}/readings", params={"limit": 1001}).status_code == 422
    assert client.get(f"{BASE}/readings", params={"offset": -1}).status_code == 422
    assert (
        client.get(
            f"{BASE}/readings",
            params={
                "start": "2026-02-01T00:00:00Z",
                "end": "2026-01-01T00:00:00Z",
            },
        ).status_code
        == 422
    )


def test_only_manual_commands_and_explicit_confirmation(client):
    client.post(f"{BASE}/readings", json=sample(temperature_c=60, air_humidity_pct=10))
    assert client.get(f"{BASE}/commands/pending").json() == []

    created = client.post(f"{BASE}/commands", json=manual_command())
    assert created.status_code == 201
    command = created.json()
    assert command["status"] == "pending"
    for _ in range(2):
        pending = client.get(f"{BASE}/commands/pending").json()
        assert [item["id"] for item in pending] == [command["id"]]
    # Отправка команды не выдаётся за изменение состояния выхода Raspberry Pi.
    assert client.get(f"{BASE}/state").json()["latest_reading"]["outputs"]["fan"] is False

    endpoint = f"{BASE}/commands/{command['id']}/result"
    completed = client.post(endpoint, json={"status": "succeeded"})
    assert completed.status_code == 200
    assert completed.json()["status"] == "succeeded"
    assert completed.json()["completed_at"] is not None
    assert client.get(f"{BASE}/commands/pending").json() == []
    assert client.post(endpoint, json={"status": "succeeded"}).json() == completed.json()
    assert (
        client.post(endpoint, json={"status": "failed", "error": "GPIO error"}).status_code == 409
    )


def test_command_retry_preserves_id_and_expiration(client):
    payload = manual_command()
    first = client.post(f"{BASE}/commands", json=payload)
    repeated = client.post(f"{BASE}/commands", json=payload)
    assert first.status_code == 201
    assert repeated.status_code == 200
    assert first.json() == repeated.json()
    assert client.post(f"{BASE}/commands", json={**payload, "enabled": False}).status_code == 409
    assert client.get(f"{BASE}/commands").json()["total"] == 1


def test_failure_result_is_saved_and_filterable(client):
    command = client.post(f"{BASE}/commands", json=manual_command()).json()
    endpoint = f"{BASE}/commands/{command['id']}/result"
    assert client.post(endpoint, json={"status": "failed"}).status_code == 422
    result = {"status": "failed", "error": "Не удалось переключить GPIO"}
    assert client.post(endpoint, json=result).json()["error"] == result["error"]
    history = client.get(f"{BASE}/commands", params={"status": "failed"}).json()
    assert history["total"] == 1
    assert history["items"][0]["id"] == command["id"]


def test_command_expiration_and_offline_state(client, monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr(repository_module, "utc_now", lambda: now)
    command = client.post(f"{BASE}/commands", json=manual_command(ttl_seconds=1)).json()
    assert client.get(f"{BASE}/state").json()["online"] is False
    assert len(client.get(f"{BASE}/commands/pending").json()) == 1

    monkeypatch.setattr(repository_module, "utc_now", lambda: now + timedelta(seconds=2))
    assert client.get(f"{BASE}/commands/pending").json() == []
    expired = client.get(f"{BASE}/commands/{command['id']}").json()
    assert expired["status"] == "expired"
    assert (
        client.post(
            f"{BASE}/commands/{command['id']}/result", json={"status": "succeeded"}
        ).status_code
        == 409
    )

    monkeypatch.setattr(repository_module, "utc_now", lambda: now + timedelta(seconds=20))
    assert client.get(f"{BASE}/state").json()["online"] is False


def test_command_queue_is_ordered_and_isolated_between_devices(client):
    first = client.post(f"{BASE}/commands", json=manual_command(enabled=True)).json()
    second = client.post(f"{BASE}/commands", json=manual_command(enabled=False)).json()
    pending = client.get(f"{BASE}/commands/pending").json()
    assert [item["id"] for item in pending] == [first["id"], second["id"]]
    assert client.get(f"{OTHER}/commands/pending").json() == []
    assert client.get(f"{OTHER}/commands/{first['id']}").status_code == 404
    assert (
        client.post(
            f"{OTHER}/commands/{first['id']}/result", json={"status": "succeeded"}
        ).status_code
        == 404
    )
    client.post(f"{BASE}/readings", json=sample())
    assert client.get(f"{OTHER}/readings").json()["total"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"enabled": "true"},
        {"actuator": "pump"},
        {"ttl_seconds": 0},
        {"mode": "auto"},
    ],
)
def test_unsupported_manual_commands_are_rejected(client, changes):
    assert client.post(f"{BASE}/commands", json=manual_command(**changes)).status_code == 422


def test_concurrent_retries_create_one_command(client):
    payload = manual_command()
    with ThreadPoolExecutor(max_workers=4) as executor:
        responses = list(
            executor.map(lambda _: client.post(f"{BASE}/commands", json=payload), range(8))
        )
    assert sorted(response.status_code for response in responses) == [200] * 7 + [201]
    assert len({response.json()["id"] for response in responses}) == 1
    assert client.get(f"{BASE}/commands").json()["total"] == 1


def test_readings_and_completed_commands_survive_restart(settings):
    payload = sample()
    with TestClient(create_app(settings)) as first:
        first.post(f"{BASE}/readings", json=payload)
        command = first.post(f"{BASE}/commands", json=manual_command()).json()
        first.post(f"{BASE}/commands/{command['id']}/result", json={"status": "succeeded"})
    with TestClient(create_app(settings)) as restarted:
        assert (
            restarted.get(f"{BASE}/readings").json()["items"][0]["sample_id"]
            == payload["sample_id"]
        )
        assert restarted.get(f"{BASE}/commands/{command['id']}").json()["status"] == "succeeded"


def test_optional_api_key_protects_reads_commands_and_pi_polling(tmp_path):
    settings = Settings(database_path=tmp_path / "protected.sqlite3", api_key="test-key")
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").status_code == 200
        assert client.get(f"{BASE}/readings").status_code == 401
        assert client.get(f"{BASE}/commands/pending").status_code == 401
        assert client.post(f"{BASE}/commands", json=manual_command()).status_code == 401
        response = client.get(f"{BASE}/readings", headers={"X-API-Key": "test-key"})
        assert response.status_code == 200


@pytest.mark.parametrize("angle", [0, 90, 180])
def test_servo_preserves_exact_angle_and_idempotency(client, angle):
    path = f"{BASE}/commands"
    command = {"request_id": str(uuid4()), "actuator": "servo", "angle": angle}
    created = client.post(path, json=command)
    assert created.status_code == 201
    assert created.json()["enabled"] is None
    assert created.json()["angle"] == angle
    assert client.post(path, json={**command, "enabled": None}).json() == created.json()
    assert client.post(path, json={**command, "angle": 45}).status_code == 409
    assert client.get(f"{path}/pending").json() == [created.json()]


@pytest.mark.parametrize(
    "body",
    [
        {"actuator": "servo"},
        {"actuator": "servo", "angle": None},
        {"actuator": "servo", "angle": 0, "enabled": False},
        {"actuator": "servo", "angle": -1},
        {"actuator": "servo", "angle": 181},
        {"actuator": "servo", "angle": True},
        {"actuator": "servo", "angle": "90"},
        {"actuator": "servo", "angle": 90.5},
        {"actuator": "light", "enabled": None},
        {"actuator": "light", "enabled": 1},
        {"actuator": "light", "enabled": False, "angle": 0},
    ],
)
def test_strict_command_target(client, body):
    assert client.post(f"{BASE}/commands", json=body).status_code == 422


@pytest.mark.parametrize(
    "outputs",
    [
        {"light": False, "servo_angle": 0},
        {"light": True, "servo_angle": 180},
        {"light": True, "servo_angle": None},
        {"light": None, "servo_angle": None},
        {"fan": True, "humidifier": False, "light": True},
    ],
)
def test_reading_preserves_current_and_legacy_outputs(client, outputs):
    measurement = sample(outputs=outputs)
    path = f"{BASE}/readings"
    assert client.post(path, json=measurement).json()["outputs"] == outputs
    assert client.post(path, json=measurement).status_code == 200
    assert client.get(path).json()["items"][0]["outputs"] == outputs
    assert client.get(f"{BASE}/state").json()["latest_reading"]["outputs"] == outputs
    assert client.post(path, json={**measurement, "outputs": None}).status_code == 409


@pytest.mark.parametrize(
    "outputs",
    [
        {"light": 0, "servo_angle": 0},
        {"light": False, "servo_angle": True},
        {"light": False, "servo_angle": 181},
        {"light": True, "servo_angle": -1},
        {"light": True, "servo_angle": "45"},
    ],
)
def test_reject_invalid_output_states(client, outputs):
    assert client.post(f"{BASE}/readings", json=sample(outputs=outputs)).status_code == 422
