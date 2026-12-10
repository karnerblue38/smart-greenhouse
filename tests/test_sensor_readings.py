"""MCP3008: единицы измерения, калибровка, ошибки и миграция старой истории."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import server.app.database as database_module
from server.app.config import Settings
from server.app.database import Database
from server.app.main import create_app

BASE = "/api/v1/devices/greenhouse-01"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(database_path=tmp_path / "sensors.sqlite3"))) as client:
        yield client


def sample(**changes):
    payload = {
        "sample_id": str(uuid4()),
        "measured_at": datetime.now(UTC).isoformat(),
        "temperature_c": 24,
        "air_humidity_pct": 60,
        "light_raw": 500,
    }
    payload.update(changes)
    return payload


def test_uncalibrated_adc_is_not_lux_or_percent(client):
    response = client.post(f"{BASE}/readings", json=sample())
    assert response.status_code == 201
    reading = response.json()
    assert reading["light_raw"] == 500
    assert reading["illuminance_lux"] is None
    assert reading["light_percent"] is None
    assert reading["light_calibration"] is None
    assert reading["outputs"] is None
    assert client.get(f"{BASE}/readings").json()["items"][0] == reading


@pytest.mark.parametrize(
    "raw,dark,bright,expected",
    [
        (500, 100, 900, 50),
        (0, 100, 900, 0),
        (1023, 100, 900, 100),
        (100, 900, 100, 100),
        (900, 900, 100, 0),
        (500, 500, 500, None),
    ],
)
def test_calibrated_percent_supports_clamping_and_reversed_divider(
    client, raw, dark, bright, expected
):
    response = client.post(
        f"{BASE}/readings",
        json=sample(light_raw=raw, light_calibration={"dark_raw": dark, "bright_raw": bright}),
    )
    assert response.status_code == 201
    assert response.json()["light_percent"] == expected
    assert response.json()["illuminance_lux"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"light_raw": -1},
        {"light_raw": 1024},
        {"light_raw": 1.5},
        {"light_raw": "500"},
        {"light_raw": True},
        {"light_percent": 50},
        {"illuminance_lux": 500},
        {"light_calibration": {"dark_raw": -1, "bright_raw": 900}},
        {"temperature_c": None, "sensor_errors": {"dht11": "Ошибка чтения"}},
        {"sensor_errors": {"dht11": "Ошибка чтения"}},
        {"sensor_errors": {"light": "Ошибка SPI"}},
        {"light_raw": None, "sensor_errors": {"light": "   "}},
    ],
)
def test_inconsistent_sensor_data_is_rejected(client, changes):
    assert client.post(f"{BASE}/readings", json=sample(**changes)).status_code == 422
    assert client.get(f"{BASE}/readings").json()["total"] == 0


def test_missing_adc_does_not_prevent_dht_logging(client):
    payload = sample(light_raw=None, sensor_errors={"light": "MCP3008 не настроен"})
    response = client.post(f"{BASE}/readings", json=payload)
    assert response.status_code == 201
    assert response.json()["temperature_c"] == 24
    assert response.json()["light_raw"] is None
    state = client.get(f"{BASE}/state").json()
    assert state["online"] is True
    assert state["dht_stale"] is False
    assert state["light_stale"] is True
    assert state["last_successful_light_at"] is None


def test_failed_dht_does_not_refresh_last_success_or_replace_values_with_zero(client):
    old = sample(measured_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    assert client.post(f"{BASE}/readings", json=old).status_code == 201
    failed = sample(
        temperature_c=None,
        air_humidity_pct=None,
        light_raw=0,
        sensor_errors={"dht11": "Ошибка контрольной суммы"},
    )
    response = client.post(f"{BASE}/readings", json=failed)
    assert response.status_code == 201
    state = client.get(f"{BASE}/state").json()
    assert state["online"] is True
    assert state["dht_stale"] is True
    assert state["light_stale"] is False
    assert state["reading_stale"] is True
    assert datetime.fromisoformat(state["last_successful_dht_at"]) == datetime.fromisoformat(
        old["measured_at"]
    )
    assert state["latest_reading"]["temperature_c"] is None
    assert state["latest_reading"]["air_humidity_pct"] is None
    assert state["latest_reading"]["light_raw"] == 0  # Настоящий ноль АЦП допустим.
    history = client.get(f"{BASE}/readings").json()["items"]
    assert history[0]["sensor_errors"]["dht11"] == "Ошибка контрольной суммы"
    assert history[1]["temperature_c"] == 24
    assert client.post(f"{BASE}/readings", json=sample()).status_code == 201
    assert client.get(f"{BASE}/state").json()["reading_stale"] is False


def test_both_sensor_failures_are_logged_and_retries_are_idempotent(client):
    payload = sample(
        temperature_c=None,
        air_humidity_pct=None,
        light_raw=None,
        sensor_errors={"dht11": "Нет ответа", "light": "Ошибка SPI"},
    )
    created = client.post(f"{BASE}/readings", json=payload)
    assert created.status_code == 201
    repeated = client.post(f"{BASE}/readings", json=payload)
    assert repeated.status_code == 200
    assert repeated.json() == created.json()
    changed = {**payload, "sensor_errors": {"dht11": "Другая ошибка", "light": "Ошибка SPI"}}
    assert client.post(f"{BASE}/readings", json=changed).status_code == 409
    state = client.get(f"{BASE}/state").json()
    assert state["online"] is True
    assert state["last_successful_dht_at"] is None
    assert state["last_successful_light_at"] is None


def test_calibration_is_saved_per_sample_and_cannot_change_on_retry(client):
    first = sample(light_calibration={"dark_raw": 100, "bright_raw": 900})
    created = client.post(f"{BASE}/readings", json=first)
    assert created.status_code == 201
    assert client.post(f"{BASE}/readings", json=first).status_code == 200
    new_calibration = {"dark_raw": 0, "bright_raw": 500}
    assert (
        client.post(
            f"{BASE}/readings",
            json={
                **first,
                "light_calibration": new_calibration,
            },
        ).status_code
        == 409
    )
    assert (
        client.post(f"{BASE}/readings", json=sample(light_calibration=new_calibration)).status_code
        == 201
    )
    history = client.get(f"{BASE}/readings").json()["items"]
    assert {item["light_percent"] for item in history} == {50, 100}


def legacy_database(path):
    schema = (Path(__file__).parent / "fixtures/schema_v1.sql").read_text()
    payload = sample()
    payload.pop("light_raw")
    payload["illuminance_lux"] = 430
    now = datetime.now(UTC)
    command_id = str(uuid4())
    with sqlite3.connect(path) as connection:
        connection.executescript(schema)
        connection.execute("INSERT INTO devices VALUES (?, ?)", ("greenhouse-01", now.isoformat()))
        connection.execute(
            """INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                42,
                "greenhouse-01",
                payload["sample_id"],
                datetime.fromisoformat(payload["measured_at"]).isoformat(timespec="microseconds"),
                now.isoformat(),
                24,
                60,
                430,
                None,
            ),
        )
        connection.execute(
            """INSERT INTO commands VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                command_id,
                "greenhouse-01",
                str(uuid4()),
                "fan",
                1,
                60,
                "pending",
                now.isoformat(),
                (now + timedelta(seconds=60)).isoformat(),
                None,
                None,
            ),
        )
    return payload, command_id


def test_v1_migration_preserves_history_commands_ids_and_retries(tmp_path):
    path = tmp_path / "v1.sqlite3"
    old_payload, command_id = legacy_database(path)
    settings = Settings(database_path=path)
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            history = client.get(f"{BASE}/readings").json()
            assert history["total"] == 1
            old_reading = history["items"][0]
            assert old_reading["id"] == 42
            assert old_reading["illuminance_lux"] == 430
            assert old_reading["light_raw"] is None
            assert old_reading["light_percent"] is None
            assert client.post(f"{BASE}/readings", json=old_payload).status_code == 200
            command = client.get(f"{BASE}/commands/{command_id}").json()
            assert command["status"] == "pending"
            assert command["enabled"] is True
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_failed_migration_rolls_back_schema_and_data(tmp_path, monkeypatch):
    path = tmp_path / "rollback.sqlite3"
    legacy_database(path)
    monkeypatch.setattr(database_module, "SCHEMA", "THIS IS INVALID SQL;")
    with pytest.raises(sqlite3.OperationalError):
        Database(path).initialize()
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert connection.execute("SELECT id FROM readings").fetchone()[0] == 42
        assert connection.execute("SELECT COUNT(*) FROM commands").fetchone()[0] == 1
        assert (
            connection.execute("SELECT name FROM sqlite_master WHERE name='readings_v1'").fetchone()
            is None
        )


def test_openapi_marks_percentage_as_read_only(client):
    schema = client.get("/openapi.json").json()["components"]["schemas"]
    output_schema = schema.get("Reading-Output", schema.get("Reading"))
    assert output_schema["properties"]["light_percent"]["readOnly"] is True
