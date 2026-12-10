"""Сводка на момент выбранного замера без выгрузки полной истории в PyQt."""

from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.app.config import Settings
from server.app.main import create_app

BASE = "/api/v1/devices/greenhouse-01/readings"
END = datetime(2026, 1, 3, 10, 30, tzinfo=UTC)


@pytest.fixture
def backend(tmp_path):
    with TestClient(
        create_app(Settings(tmp_path / "db.sqlite3", api_key="test-key")),
        headers={"X-API-Key": "test-key"},
    ) as client:
        yield client


def add(client, seconds, temp, humidity, raw=None, lux=None, *, path=BASE):
    errors = {}
    if temp is None:
        errors["dht11"] = "DHT11"
    if raw is None and lux is None:
        errors["light"] = "MCP3008"
    reply = client.post(
        path,
        json={
            "sample_id": str(uuid4()),
            "measured_at": (END + timedelta(seconds=seconds)).isoformat(),
            "temperature_c": temp,
            "air_humidity_pct": humidity,
            "light_raw": raw,
            "illuminance_lux": lux,
            "sensor_errors": errors,
        },
    )
    assert reply.status_code == 201
    return reply.json()


def summary(client, sample):
    response = client.get(BASE + "/summary", params={"sample_id": sample["sample_id"]})
    assert response.status_code == 200
    return response.json()


def test_summary_uses_sample_time_per_sensor_and_device(backend):
    add(backend, -86401, -9, 93, 860)
    add(backend, -86400, 12, 80, 0)
    add(backend, -3610, 17, 67, 460)
    add(backend, -3600, None, None, lux=1543)
    add(backend, -3597, 20, 60)
    add(backend, -1, 0, 0, 0, path=BASE.replace("01", "02"))
    sample = add(backend, 0, 22, 62, 420)
    add(backend, 0, 30, 90, 999)
    add(backend, 1, 30, 90, 999)
    result = summary(backend, sample)
    assert result["temperature_c"] == dict(minimum=12, maximum=22, change_hour=2)
    assert result["air_humidity_pct"] == dict(minimum=60, maximum=80, change_hour=2)
    assert result["light"] == dict(minimum=0, maximum=460, change_hour=-40)
    assert result["light_unit"] == "raw"
    url = BASE + "/summary?sample_id=" + sample["sample_id"]
    assert backend.get(url.replace("01/readings", "02/readings")).status_code == 404
    assert backend.get(url, headers={"X-API-Key": "wrong"}).status_code == 401


def test_summary_never_substitutes_missing_values(backend):
    add(backend, -3661, 12, 33, 100)
    add(backend, -3600, None, None, lux=0)
    sample = add(backend, 0, 0, 0, lux=51)
    result = summary(backend, sample)
    assert result["temperature_c"] == dict(minimum=0, maximum=12, change_hour=None)
    assert result["light"] == dict(minimum=0, maximum=51, change_hour=51)
    assert result["light_unit"] == "lux"
    missing = summary(backend, add(backend, 1, None, None))
    assert missing["air_humidity_pct"]["change_hour"] is None
    assert missing["light"]["change_hour"] is None


def test_stats_client_qt(backend, request):
    pytest.importorskip("PyQt6")
    pytest.importorskip("pytestqt")
    qtbot = request.getfixturevalue("qtbot")
    from desktop.models import Connection, Reading
    from desktop.stats import StatsClient

    add(backend, -3600, 22, 0, 100)
    sample = Reading.model_validate(add(backend, 0, 22.8, 0, 0))
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            response = backend.get(
                self.path, headers={"X-API-Key": self.headers.get("X-API-Key", "")}
            )
            self.send_response(response.status_code)
            self.end_headers()
            self.wfile.write(response.content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    stats = StatsClient()
    url = f"http://127.0.0.1:{server.server_port}"
    connection = Connection(url, api_key="test-key")
    try:
        with qtbot.waitSignal(stats.received, timeout=3000) as result:
            stats.fetch(connection, sample)
            stats.fetch(connection, sample)
        assert requests == [BASE + "/summary?sample_id=" + str(sample.sample_id)]
        daily = result.args[0]
        assert daily.labels(0) == ("+0,8 °C за час", "Мин. 22,0   Макс. 22,8")
        assert daily.labels(1)[0] == "0 п. п. за час"
        assert daily.labels(2)[0] == "-100 отсч. за час"
        with qtbot.waitSignal(stats.received, timeout=3000) as failed:
            stats.fetch(Connection(url), sample)
        assert failed.args == [None]
    finally:
        stats.cancel()
        server.shutdown()
        worker.join()
        server.server_close()
