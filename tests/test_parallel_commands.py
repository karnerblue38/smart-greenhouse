"""Два независимых канала ручного управления с разными сроками ответа."""

# ruff: noqa: E402
from datetime import UTC, datetime
from uuid import uuid4

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from desktop.api import ApiClient
from desktop.models import Connection


@pytest.fixture
def commands(qtbot, monkeypatch):
    client = ApiClient()
    requests = []
    results = []
    monkeypatch.setattr(
        client,
        "_request",
        lambda endpoint, query, path, body=None: requests.append((endpoint, path, body)),
    )
    client.command_finished.connect(lambda *args: results.append(args))
    yield client, requests, results
    client.close()


def test_independent_retries_and_confirmation_times(commands, qtbot):
    client, requests, results = commands
    assert client.submit_command("light", False)
    assert client.submit_command("servo", 92)
    assert not client.submit_command("light", True)
    assert not client.submit_command("servo", 0)
    (led, _, light), (motor, _, servo) = requests
    assert led != motor
    device_id = client.connection.device_id
    client.failed.emit(motor, "Таймаут")
    cid = str(uuid4())
    ack = dict(light, device_id=device_id, id=cid)
    client._command_reply(led, dict(ack, status="pending"))
    qtbot.waitUntil(lambda: len(requests) == 4)
    assert (led, f"commands/{cid}", None) in requests[2:]
    assert (motor, "commands", servo) in requests[2:]
    assert not results
    completed = datetime.now(UTC)
    client._command_reply(led, dict(ack, status="succeeded", completed_at=completed.isoformat()))
    assert client.last_light_completed_at == completed
    assert results == [("light", False, "succeeded", "")]
    assert client.submit_command("light", True)
    assert not client.submit_command("servo", 20)
    client.failed.emit(motor, "Таймаут")
    assert results[-1] == ("servo", 92, "unknown", "Таймаут")
    assert client.last_light_completed_at == completed
    assert not client.submit_command("light", False)
    client.configure(Connection())
    assert client.last_light_completed_at is None


def test_switching_devices_cancels_both_poll_timers(commands, qtbot):
    client, requests, results = commands
    assert client.submit_command("servo", 35)
    assert client.submit_command("light", True)
    for endpoint, _, body in requests:
        client._command_reply(
            endpoint,
            dict(body, device_id=client.connection.device_id, id=str(uuid4()), status="pending"),
        )
    client.configure(Connection(device_id="another-pi"))
    qtbot.wait(600)
    assert len(requests) == 2 and not results
    assert client.submit_command("light", False)
    assert client.submit_command("servo", 0)
