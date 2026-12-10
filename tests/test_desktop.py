"""Qt + настоящий локальный HTTP, данные создаются только во временной SQLite."""

# ruff: noqa: E402
# Qt — необязательная зависимость: сервер/Pi должны проверяться и без неё.
import json
from datetime import UTC, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import socket
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from PyQt6.QtCore import QDateTime, QSettings, Qt, QTimer

from desktop.api import ApiClient
from desktop.history import HistoryModel, series_segments
from desktop.models import Connection, DeviceState, ReadingPage
from desktop.presentation import sensor_views
from desktop.window import MainWindow
from server.app.config import Settings
from server.app.main import create_app

BASE = "/api/v1/devices/greenhouse-01"


@pytest.fixture
def backend(tmp_path):
    with TestClient(create_app(Settings(tmp_path / "test.sqlite3"))) as client:
        yield client


@pytest.fixture
def http_server():
    running = []

    def start(callback):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("X-API-Key")))
                self.respond(*callback(self.path, self.headers, data))

            def do_GET(self):
                requests.append((self.path, self.headers.get("X-API-Key")))
                self.respond(*callback(self.path, self.headers))

            def respond(self, status, payload):
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Проверяемая отмена/таймаут закрывает соединение клиента.

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        running.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}", requests

    yield start
    for server, thread in running:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def forward(backend):
    def request(path, headers):
        result = backend.get(path, headers={"X-API-Key": headers.get("X-API-Key", "")})
        return result.status_code, result.content

    return request


def add(backend, **changes):
    payload = {
        "sample_id": str(uuid4()),
        "measured_at": datetime.now(UTC).isoformat(),
        "temperature_c": 0,
        "air_humidity_pct": 0,
        "light_raw": 0,
    }
    payload.update(changes)
    response = backend.post(f"{BASE}/readings", json=payload)
    assert response.status_code == 201
    return response.json()


def make_window(qtbot, tmp_path, url, *, client=None):
    settings = QSettings(str(tmp_path / "gui.ini"), QSettings.Format.IniFormat)
    window = MainWindow(Connection(url), settings=settings, client=client, auto_connect=False)
    qtbot.addWidget(window)
    window.show()
    assert window.apply_connection()
    return window


def test_empty_api_is_connected_without_invented_values(qtbot, backend, http_server, tmp_path):
    url, requests = http_server(forward(backend))
    window = make_window(qtbot, tmp_path, url)
    qtbot.waitUntil(lambda: window.server_ok and "История пуста" in window.history_status.text())
    assert window.state is None
    assert window.sample_status.text() == "Нет показаний"
    assert not window.status_box.isVisible()
    assert window.empty.isVisible() and window.devices_button.isVisible()
    assert window.atlas.isVisible() and not window.history.isVisible()
    assert [card.value.text() for card in window.cards] == ["—"] * 3
    assert window.model.rowCount() == 0
    assert not window.next.isEnabled()
    assert requests and all("/commands" not in path for path, _ in requests)
    assert backend.get(f"{BASE}/readings").json()["total"] == 0


def test_sample_status_and_local_timestamp(qtbot, backend, tmp_path, monkeypatch):
    add(backend)
    state = DeviceState.model_validate(backend.get(f"{BASE}/state").json())
    settings = QSettings(str(tmp_path / "status.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "load_history", lambda: None)
    window.show()
    window._state_received(state)
    assert window.status_box.isVisible()
    assert window.sample_status.text() == "Данные актуальны"
    moment = state.latest_reading.measured_at.astimezone()
    assert window.sample_stamp.text() == f"Последний замер в {moment:%H:%M:%S}"

    yesterday = (moment - timedelta(days=1)).replace(tzinfo=None, hour=12, minute=34, second=56)
    old = state.latest_reading.model_copy(update={"measured_at": yesterday.astimezone(UTC)})
    stale = state.model_copy(update={"latest_reading": old, "reading_stale": True})
    window._state_received(stale)
    assert window.sample_status.text() == "Данные устарели"
    assert window.sample_stamp.text() == f"Последний замер {yesterday:%d.%m.%Y} в 12:34:56"
    details = window.status_box.toolTip()
    assert "Сервер" in details and "Raspberry Pi" in details
    assert "12:34:56" in details and state.last_seen_at.astimezone().strftime("%H:%M:%S") in details

    window._state_received(stale.model_copy(update={"online": False}))
    assert window.sample_status.text() == "Нет связи с теплицей"
    assert window.status_box.isVisible()


def test_atlas_pulses_only_for_new_live_samples(qtbot, backend, tmp_path, monkeypatch):
    def latest():
        return DeviceState.model_validate(backend.get(f"{BASE}/state").json())

    add(backend)
    saved = latest()
    settings = QSettings(str(tmp_path / "atlas.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window.show()
    pulses = []
    monkeypatch.setattr(window, "load_history", lambda: None)
    monkeypatch.setattr(window.atlas, "play_sample", lambda: pulses.append(window.last_sample))
    monkeypatch.setattr(window, "_motion_allowed", lambda: True)

    window._state_received(saved)
    assert window.cards[0].value.text() == "0,0" and not pulses
    add(backend)  # Те же значения датчиков, но другой sample_id.
    fresh = latest()
    window._state_received(fresh)
    assert pulses == [fresh.latest_reading.sample_id]

    window._failed("state", "Нет связи")
    window._state_received(fresh)
    window.theme_button.click()
    window.cards[1].click()
    window.history.table_button.click()
    window.history.graph_button.click()
    window._history_received(ReadingPage.model_validate(backend.get(f"{BASE}/readings").json()))
    assert window.metric.currentIndex() == 1
    assert pulses == [fresh.latest_reading.sample_id]

    monkeypatch.setattr(window, "_motion_allowed", lambda: False)
    add(backend, temperature_c=18)
    reduced = latest()
    window._state_received(reduced)
    assert window.cards[0].value.text() == "18,0"
    monkeypatch.setattr(window, "_motion_allowed", lambda: True)
    window._state_received(reduced)
    assert pulses == [fresh.latest_reading.sample_id]


def test_atlas_theme_persists_and_light_variants_select_light(qtbot, tmp_path):
    settings = QSettings(str(tmp_path / "atlas.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    assert not window.theme_button.isChecked()
    window.theme_button.click()
    window.close()

    reopened = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(reopened)
    assert reopened.theme_button.isChecked()
    reopened.metric.setCurrentIndex(4)
    assert reopened.cards[2].isChecked()
    reopened.theme_button.click()
    assert settings.value("atlas_theme") == "day"


def test_partial_sensor_failure_and_real_zero(qtbot, backend, http_server, tmp_path):
    add(backend)
    latest = add(
        backend,
        temperature_c=None,
        air_humidity_pct=None,
        sensor_errors={"dht11": "Ошибка контрольной суммы"},
    )
    url, _ = http_server(forward(backend))
    window = make_window(qtbot, tmp_path, url)
    qtbot.waitUntil(lambda: window.state is not None and window.model.rowCount() == 2)
    assert window.state.latest_reading.sample_id == UUID(latest["sample_id"])
    assert window.sample_status.text() == "Ошибка датчика DHT11"
    assert window.cards[0].value.text() == "—"
    assert "Ошибка датчика" == window.cards[0].status.text()
    assert "контрольной суммы" in window.cards[0].detail.text()
    assert "Последний успех:" in window.cards[0].detail.text()
    assert window.cards[2].value.text() == "0"
    assert "Не откалибровано" in window.cards[2].detail.text()
    assert window.model.data(window.model.index(0, 3)) == "0"
    assert window.model.data(window.model.index(0, 4)) == "N/A"


def test_calibrated_zero_percent_and_stale_status(backend):
    add(
        backend,
        measured_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        light_calibration={"dark_raw": 0, "bright_raw": 900},
    )
    state = DeviceState.model_validate(backend.get(f"{BASE}/state").json())
    fresh_connection = sensor_views(state, server_ok=True)
    assert fresh_connection[0].value == "0,0"
    assert fresh_connection[0].status == "Данные устарели"
    assert "0,0 %" in fresh_connection[2].detail
    assert state.online  # Доставка старого измерения не делает его свежим.
    cached = sensor_views(state, server_ok=False)
    assert all(view.status == "Нет обновления с сервера" for view in cached)
    assert "Сохранённое показание:" in cached[0].detail


def test_history_pagination_and_inclusive_local_period(qtbot, backend, http_server, tmp_path):
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=10)
    for i in range(103):
        add(backend, measured_at=(start + timedelta(seconds=i * 2)).isoformat())
    url, requests = http_server(forward(backend))
    window = make_window(qtbot, tmp_path, url)
    qtbot.waitUntil(lambda: window.model.rowCount() == 100 and not window.history_busy)
    window.history_button.click()
    assert window.total == 103
    qtbot.mouseClick(window.next, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.model.rowCount() == 3 and not window.history_busy)
    assert window.offset == 100
    assert window.previous.isEnabled() and not window.next.isEnabled()
    window.period_enabled.setChecked(True)
    window.start.setDateTime(QDateTime.fromSecsSinceEpoch(int(start.timestamp())))
    window.end.setDateTime(QDateTime.fromSecsSinceEpoch(int(start.timestamp()) + 4))
    qtbot.mouseClick(window.filter_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.total == 3 and window.offset == 0 and not window.history_busy)
    assert window.model.rowCount() == 3
    sent = parse_qs(urlsplit(requests[-1][0]).query)
    assert datetime.fromisoformat(sent["start"][0]) == start
    assert datetime.fromisoformat(sent["end"][0]) == start + timedelta(seconds=4)
    window.start.setDateTime(QDateTime(start + timedelta(days=1)))
    qtbot.mouseClick(window.filter_button, Qt.MouseButton.LeftButton)
    assert "Начало периода" in window.history_status.text()
    assert window.model.rowCount() == 3


def test_switch_history_preserves_page_metric_and_period(qtbot, backend, http_server, tmp_path):
    add(backend)
    url, requests = http_server(forward(backend))
    window = make_window(qtbot, tmp_path, url)
    qtbot.waitUntil(lambda: window.model.rowCount() == 1 and not window.client._pending)
    window.timer.stop()
    window.resize(360, 640)
    window.cards[1].click()
    assert not window.history.isVisible()
    window.history_button.click()
    assert window.history.isVisible() and window.metric.currentIndex() == 1
    window.period_enabled.setChecked(True)
    window.start.setDateTime(QDateTime.currentDateTime().addDays(-2))
    window.end.setDateTime(QDateTime.currentDateTime().addSecs(60))
    window.filter_button.click()
    qtbot.waitUntil(lambda: not window.history_busy and window.model.rowCount() == 1)
    window.metric.setCurrentIndex(1)
    period, selected_rows, calls = window.period.copy(), window.model.rows, len(requests)
    assert window.chart.isVisible() and not window.table.isVisible()
    window.history.table_button.click()
    assert (
        window.table.isVisible() and not window.chart.isVisible() and not window.metric.isVisible()
    )
    window.history.graph_button.click()
    assert (
        window.chart.isVisible() and window.metric.isVisible() and window.metric.currentIndex() == 1
    )
    assert window.model.rows is selected_rows and window.period == period
    assert len(requests) == calls
    window.history.close_button.click()
    assert not window.history.isVisible()


def test_positive_timezone_survives_query_encoding(qtbot, backend, http_server):
    moment = datetime.now(UTC).replace(microsecond=0)
    add(backend, measured_at=moment.isoformat())
    url, requests = http_server(forward(backend))
    client = ApiClient()
    client.configure(Connection(url))
    local = moment.astimezone(timezone(timedelta(hours=5))).isoformat()
    try:
        with qtbot.waitSignal(client.history_received, timeout=2000) as signal:
            client.fetch_history(start=local, end=local)
        assert signal.args[0].total == 1
        assert "%2B05%3A00" in requests[0][0]
    finally:
        client.close()


def test_graph_gaps_and_legacy_lux_keep_units(backend, qapp):
    now = datetime.now(UTC)
    add(backend, measured_at=now.isoformat())
    add(
        backend,
        measured_at=(now + timedelta(seconds=2)).isoformat(),
        light_raw=None,
        sensor_errors={"light": "Ошибка SPI"},
    )
    add(backend, measured_at=(now + timedelta(seconds=4)).isoformat(), light_raw=100)
    add(
        backend,
        measured_at=(now + timedelta(seconds=6)).isoformat(),
        light_raw=None,
        illuminance_lux=25,
    )
    page = ReadingPage.model_validate(backend.get(f"{BASE}/readings").json())
    segments = series_segments(page.items, "light_raw")
    assert [[v for _, v in segment] for segment in segments] == [[0], [100]]
    model = HistoryModel()
    model.replace(page.items)
    assert model.data(model.index(0, 3)) == "N/A"
    assert model.data(model.index(0, 5)) == "25,0"


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (401, {}, "401"),
        (503, {}, "503"),
        (302, {}, "302"),
        (200, b"not JSON", "Некорректный"),
        (200, {}, "Некорректный"),
        (404, {"detail": "Not Found"}, "404"),
    ],
)
def test_http_and_protocol_errors_are_visible(qtbot, http_server, status, body, expected):
    url, requests = http_server(lambda *_: (status, body))
    client = ApiClient()
    client.configure(Connection(url, api_key="test-key"))
    try:
        with qtbot.waitSignal(client.failed, timeout=2000) as signal:
            client.fetch_state()
        assert signal.args[0] == "state"
        assert expected in signal.args[1]
        assert "test-key" not in signal.args[1]
        assert requests[0][1] == "test-key"
    finally:
        client.close()


def test_network_timeout_keeps_event_loop_responsive_and_no_overlapping_poll(qtbot, http_server):
    entered, release = Event(), Event()

    def blocked(*_):
        entered.set()
        release.wait(timeout=2)
        return 200, {}

    url, requests = http_server(blocked)
    client = ApiClient(timeout_ms=150)
    client.configure(Connection(url))
    ticks = []
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: ticks.append(1))
    heartbeat.start(10)
    try:
        with qtbot.waitSignal(client.failed, timeout=2000) as signal:
            client.fetch_state()
            qtbot.waitUntil(entered.is_set)
            client.fetch_state()
            client.fetch_state()
        assert "время" in signal.args[1]
        assert len(ticks) >= 2
        assert len(requests) == 1
        assert not client._pending
    finally:
        release.set()
        heartbeat.stop()
        client.close()


def test_response_size_is_bounded(qtbot, http_server):
    url, _ = http_server(lambda *_: (200, b"x" * 1024))
    client = ApiClient(max_response_bytes=32)
    client.configure(Connection(url))
    try:
        with qtbot.waitSignal(client.failed, timeout=2000) as signal:
            client.fetch_state()
        assert "размер" in signal.args[1]
    finally:
        client.close()


def test_unavailable_server_returns_network_error(qtbot):
    with socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    client = ApiClient()
    client.configure(Connection(f"http://127.0.0.1:{port}"))
    try:
        with qtbot.waitSignal(client.failed, timeout=2000) as signal:
            client.fetch_state()
        assert "Нет связи с сервером" in signal.args[1]
    finally:
        client.close()


def test_old_connection_reply_cannot_replace_new_device(qtbot, backend, http_server):
    add(backend)
    entered, release, completed = Event(), Event(), Event()

    def delayed(path, headers):
        if "greenhouse-01" in path:
            entered.set()
            release.wait(timeout=2)
            result = forward(backend)(path, headers)
            completed.set()
            return result
        return forward(backend)(path, headers)

    url, _ = http_server(delayed)
    client = ApiClient()
    states, errors = [], []
    client.state_received.connect(states.append)
    client.failed.connect(lambda *args: errors.append(args))
    try:
        client.configure(Connection(url))
        client.fetch_state()
        qtbot.waitUntil(entered.is_set)
        client.configure(Connection(url, device_id="another-pi"))
        with qtbot.waitSignal(client.state_received, timeout=2000):
            client.fetch_state()
        release.set()
        qtbot.waitUntil(completed.is_set)
        assert states == [None]
        assert not errors
    finally:
        release.set()
        client.close()


def test_new_history_page_cancels_old_request(qtbot, http_server):
    entered, release = Event(), Event()

    def delayed(path, _):
        query = parse_qs(urlsplit(path).query)
        offset = int(query["offset"][0])
        if offset == 0:
            entered.set()
            release.wait(timeout=2)
        return 200, {"items": [], "total": 200, "offset": offset, "limit": 100}

    url, _ = http_server(delayed)
    client = ApiClient()
    client.configure(Connection(url))
    try:
        client.fetch_history()
        qtbot.waitUntil(entered.is_set)
        with qtbot.waitSignal(client.history_received, timeout=2000) as signal:
            client.fetch_history(offset=100)
        assert signal.args[0].offset == 100
    finally:
        release.set()
        client.close()


def test_gui_marks_cached_data_on_failure_and_recovers(qtbot, backend, http_server, tmp_path):
    add(backend)
    mode = {"fail": False}

    def response(path, headers):
        return (503, {}) if mode["fail"] else forward(backend)(path, headers)

    url, _ = http_server(response)
    window = make_window(qtbot, tmp_path, url)
    qtbot.waitUntil(
        lambda: window.server_ok and window.model.rowCount() == 1 and not window.client._pending
    )
    window.timer.stop()
    mode["fail"] = True
    window.refresh()
    qtbot.waitUntil(lambda: not window.server_ok and "503" in window.history_status.text())
    assert window.cards[0].value.text() == "0,0"
    assert window.cards[0].status.text() == "Нет обновления с сервера"
    assert window.sample_status.text() == "Нет связи с сервером"
    assert "ранее загруженная" in window.history_status.text()
    mode["fail"] = False
    window.timer.start(30)  # Восстановление именно периодическим опросом.
    qtbot.waitUntil(lambda: window.server_ok and not window.history_busy)
    assert not window.connection_error.isVisible()
    assert window.cards[0].status.text() == "Актуальные данные"
    assert window.sample_status.text() == "Данные актуальны"


def test_close_aborts_requests_and_key_is_not_persisted(qtbot, http_server, tmp_path):
    entered, release = Event(), Event()

    def blocked(*_):
        entered.set()
        release.wait(timeout=2)
        return 200, {}

    url, _ = http_server(blocked)
    window = make_window(qtbot, tmp_path, url)
    window.key.setText("secret-not-for-settings")
    window.apply_connection()
    try:
        qtbot.waitUntil(entered.is_set)
        window.close()
        assert not window.timer.isActive()
        assert not window.client._pending
        assert "secret-not-for-settings" not in (tmp_path / "gui.ini").read_text()
    finally:
        release.set()


@pytest.mark.parametrize(
    "changes",
    [
        {"server_url": "localhost:8000"},
        {"server_url": "http://user:pass@localhost:8000"},
        {"server_url": "http://localhost:90000"},
        {"device_id": "../other"},
        {"interval_seconds": 1},
        {"api_key": "key\r\nheader: injected"},
    ],
)
def test_invalid_connection_rejected(changes):
    with pytest.raises(ValueError):
        Connection(**changes)


def test_animated_pages_pause_and_reset_local_controls(qtbot, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "motion.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(MainWindow, "_motion_allowed", lambda self: True)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window.show()
    atlas, control = window.atlas, window.control
    assert all(not layer.isNull() for layer in atlas._images)
    assert atlas._wind.isActive() and not control.timer.isActive()
    atlas.pause.click()
    assert not atlas._wind.isActive()
    window.control_button.click()
    assert not control.timer.isActive()
    atlas.pause.click()
    assert control.timer.isActive()
    atlas.pause.click()
    control.set_available(True)
    control.set_outputs(True, 30)
    control.set_pending("servo", 120)
    assert control.entries and not control.servo_send.isEnabled()
    window.monitor_button.click()
    assert not control.timer.isActive() and not atlas._wind.isActive()
    atlas.pause.click()
    assert atlas._wind.isActive()
    window.theme_button.click()
    assert all(not layer.isNull() for layer in atlas._images)
    monkeypatch.setattr(window, "refresh", lambda: None)
    window.device.setText("another-pi")
    assert window.apply_connection()
    assert not control.entries and not control.light_switch.isEnabled()
    assert control.light_switch.text() == "Нет данных"
    assert "нет данных" in control.servo_status.text()
    window.close()
    assert not atlas._wind.isActive()


def test_sample_indicator_and_f5(qtbot, backend, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QPushButton

    monkeypatch.setattr(MainWindow, "_motion_allowed", lambda self: True)
    settings = QSettings(str(tmp_path / "indicator.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    requests = []
    monkeypatch.setattr(window.client, "fetch_state", lambda: requests.append("state"))
    monkeypatch.setattr(window, "load_history", lambda: requests.append("history"))
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    assert not any(b.text() == "Обновить" for b in window.findChildren(QPushButton))
    window._state_received(None)
    add(backend)
    state = DeviceState.model_validate(backend.get(f"{BASE}/state").json())
    indicator = window.sample_indicator
    window._state_received(state)
    qtbot.waitUntil(lambda: 0 < indicator._progress < 1)
    assert indicator._progress == window.atlas._sweep
    qtbot.waitUntil(lambda: indicator._progress == 1)
    requests.clear()
    qtbot.keyClick(window, Qt.Key.Key_F5)
    assert requests == ["state", "history"]
    window._state_received(state)
    assert indicator._progress == 1
    add(backend)
    window._state_received(DeviceState.model_validate(backend.get(f"{BASE}/state").json()))
    qtbot.waitUntil(lambda: 0 < indicator._progress < 1)
    window.atlas.pause.click()
    assert indicator._progress == 1


def test_command_retry_reuses_request_and_waits_for_result(qtbot, http_server):
    posts = []
    cid = str(uuid4())

    def reply(path, headers, body=None):
        if body is not None:
            posts.append(body)
            if len(posts) == 1:
                return 503, {}
            return 200, dict(**body, id=cid, device_id="greenhouse-01", status="pending")
        return 200, dict(**posts[0], id=cid, device_id="greenhouse-01", status="succeeded")

    url, requests = http_server(reply)
    client = ApiClient()
    client.configure(Connection(url, api_key="test-operator"))
    try:
        with qtbot.waitSignal(client.command_finished, timeout=4000) as finished:
            assert client.submit_command("servo", 0)
            assert not client.submit_command("servo", 12)
        assert finished.args == ["servo", 0, "succeeded", ""]
        assert len(posts) == 2 and posts[0] == posts[1] and posts[0]["angle"] == 0
        assert requests == [(BASE + "/commands", "test-operator")] * 2 + [
            (BASE + "/commands/" + cid, "test-operator")
        ]
    finally:
        client.close()


def test_command_reply_from_another_device_is_not_confirmation(qtbot, http_server):
    def reply(path, headers, body):
        return 201, dict(**body, id=str(uuid4()), device_id="other", status="succeeded")

    url, _ = http_server(reply)
    client = ApiClient()
    client.configure(Connection(url))
    try:
        with qtbot.waitSignal(client.command_finished, timeout=3000) as finished:
            assert client.submit_command("light", False)
        assert finished.args[:3] == ["light", False, "unknown"]
    finally:
        client.close()


def test_control_requires_fresh_outputs_even_when_dht_is_missing(
    qtbot, backend, tmp_path, monkeypatch
):
    add(
        backend,
        temperature_c=None,
        air_humidity_pct=None,
        sensor_errors={"dht11": "DHT11 недоступен"},
        outputs={"light": False, "servo_angle": None},
    )
    state = DeviceState.model_validate(backend.get(f"{BASE}/state").json())
    assert state.reading_stale
    settings = QSettings(str(tmp_path / "partial.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "load_history", lambda: None)
    window.show()
    window._selected_pair = True
    window._state_received(state)
    assert window.sample_status.text() == "Ошибка датчика DHT11"
    assert window.control.light_switch.isEnabled() and window.control.servo_send.isEnabled()
    old = datetime.now(UTC) - timedelta(minutes=2)
    for change in ({"measured_at": old}, {"received_at": old}, {"outputs": None}):
        reading = state.latest_reading.model_copy(update=change)
        window._state_received(state.model_copy(update={"latest_reading": reading}))
        assert (
            not window.control.light_switch.isEnabled()
            and not window.control.servo_send.isEnabled()
        )
    window._state_received(state.model_copy(update={"online": False}))
    assert not window._can_control()


def test_old_sample_cannot_undo_light_ack(qtbot, backend, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "light.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window._selected_pair = True
    monkeypatch.setattr(window, "load_history", lambda: None)
    monkeypatch.setattr(window.client, "fetch_state", lambda: None)
    confirmed = datetime.now(UTC) - timedelta(seconds=2)

    def sample(delta):
        add(
            backend,
            measured_at=(confirmed + timedelta(seconds=delta)).isoformat(),
            outputs={"light": True, "servo_angle": 90},
        )
        window._state_received(DeviceState.model_validate(backend.get(f"{BASE}/state").json()))

    sample(-2)
    switch = window.control.light_switch
    assert switch.isChecked()
    window.control.set_pending("light", False)
    window.client.last_light_completed_at = confirmed
    window._output_finished("light", False, "succeeded", "")
    assert switch.text() == "Выключен"
    sample(-1)
    assert not switch.isChecked() and switch.text() == "Выключен"
    sample(1)
    assert switch.isChecked()


def test_atlas_focus_and_day_history(qtbot, backend, http_server, tmp_path):
    now = datetime.now(UTC)
    add(backend, measured_at=(now - timedelta(hours=1)).isoformat(), air_humidity_pct=54)
    add(backend, measured_at=now.isoformat(), air_humidity_pct=62)
    url, requests = http_server(forward(backend))
    window = make_window(qtbot, tmp_path, url)
    qtbot.waitUntil(lambda: window.last_sample is not None)
    assert not any("/summary?" in path for path, _ in requests)
    atlas = window.atlas
    atlas.markers[1].click()
    box = atlas.focus_box
    qtbot.waitUntil(lambda: "Мин. 54" in box.limits.text())
    assert box.delta.text() == "+8 п. п. за час"
    assert box.isVisible() and not window.history_dialog.isVisible()
    box.more.click()
    assert window.history_dialog.isVisible()
    assert window.chart.metric.field == "air_humidity_pct"
    assert window.start.dateTime().secsTo(window.end.dateTime()) == 86400
    qtbot.waitUntil(lambda: window.model.rowCount() == 2)
    window.history_dialog.close()
    box.dismiss.click()
    assert atlas.focus_index == -1 and box.isHidden()


def test_atlas_transition_can_reverse_and_stop(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(MainWindow, "_motion_allowed", lambda self: True)
    settings = QSettings(str(tmp_path / "move.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window.show()
    window.control_button.click()
    transition = window.transition
    qtbot.waitUntil(lambda: transition._animation.currentTime() > 80)
    window.monitor_button.click()
    assert window.pages.currentIndex() == 0 and transition.active
    assert not window.atlas._wind.isActive()
    qtbot.waitUntil(lambda: not transition.active)
    assert window.atlas._wind.isActive()
    window.control_button.click()
    assert transition.active
    window.atlas.pause.click()
    assert not transition.active and not window.control.timer.isActive()
    window.monitor_button.click()
    assert not transition.active and not window.atlas._wind.isActive()
    window.close()


def test_transition_reuses_projection(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(MainWindow, "_motion_allowed", lambda self: True)
    settings = QSettings(str(tmp_path / "transition.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window.show()
    window.control_button.click()
    transition = window.transition
    animation = transition._animation
    animation.pause()
    qtbot.waitUntil(lambda: bool(transition._cloud))
    count = sum(len(group) for _, group in transition._cloud)
    assert 0 < count < len(window.control._plant.vertices)

    projection = window.control._cloud_points
    for part in (0.28, 0.55, 0.85):
        animation.setCurrentTime(round(part * animation.duration()))
        assert not transition.grab().isNull()
        assert window.control._cloud_points is projection
    transition.cancel()
    assert not transition._cloud and transition._surface is None
    window.close()


def test_ready_transition_needs_no_page_redraw(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(MainWindow, "_motion_allowed", lambda self: True)
    settings = QSettings(str(tmp_path / "cached.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window.show()
    transition = window.transition
    qtbot.waitUntil(lambda: transition._preview is not None and transition._cache.index == 0)
    window.control.set_available(True)
    window.control.set_outputs(True, 45)
    assert transition._preview is None
    qtbot.waitUntil(lambda: transition._preview is not None)
    for button in (window.control_button, window.monitor_button):
        current = window.pages.currentIndex()
        qtbot.waitUntil(
            lambda current=current: (
                transition._preview is not None and transition._cache.index == current
            )
        )
        source = transition._cache.frame.cacheKey()
        target = transition._preview[1][0].cacheKey()
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        assert transition._frames[current][0].cacheKey() == source
        assert transition._frames[1 - current][0].cacheKey() == target
        assert 0 < transition._animation.currentValue() < 1
        transition.cancel()
    window.atlas.pause.click()
    assert not transition._warm.isActive() and not transition._cache.isEnabled()
    window.close()


@pytest.mark.parametrize(
    "width,height", [(320, 600), (480, 750), (610, 620), (800, 640), (1120, 760), (1600, 900)]
)
def test_stationary_markers_on_dial(qtbot, tmp_path, width, height):
    from math import hypot

    from PyQt6.QtGui import QFontInfo

    settings = QSettings(str(tmp_path / "dial.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    window.resize(width, height)
    window.show()
    atlas = window.atlas
    qtbot.waitUntil(lambda: atlas.isVisible() and not atlas._timer.isActive())
    assert QFontInfo(atlas.heading.typeface).family() == "Onest"
    assert QFontInfo(window.monitor_button.font()).family() == "Onest"
    assert atlas.subtitle.typeface.italic() and atlas.subtitle.typeface.family() != "Onest"
    positions = [marker.pos() for marker in atlas.markers]
    center, radius, _ = atlas.orbit
    for marker in atlas.markers:
        rect = marker.geometry()
        dx = rect.x() + rect.width() / 2 - center.x()
        dy = rect.y() + rect.height() / 2 - center.y()
        assert abs(hypot(dx, dy) - radius) < 0.72
        assert atlas.rect().contains(rect) and rect.bottom() < atlas.card_top
    for i, marker in enumerate(atlas.markers):
        atlas._elapsed_ms += 1400
        marker.click()
        atlas._zoom_frame(1.0)
        atlas._set_sweep(0.45)
        atlas.grab()
        assert atlas.focus_index == i
        assert [m.pos() for m in atlas.markers] == positions
        assert all(not m.geometry().intersects(atlas.focus_box.geometry()) for m in atlas.markers)
        atlas.clear_focus()
        window.theme_button.click()
    window.close()
