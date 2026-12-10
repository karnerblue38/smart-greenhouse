"""Оператор создаёт пару, выбирает её для мониторинга и отзывает доступ через PyQt."""

# ruff: noqa: E402
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QMessageBox

from desktop import window as window_module
from desktop.main import initial_connection
from desktop.models import Connection
from desktop.pairing import PairingDialog
from desktop.window import MainWindow
from greenhouse_net import local

CODE = "00123456"


@pytest.fixture
def server():
    device = {"device_uuid": str(uuid4()), "device_id": "pi-02"}
    state = {
        "uuid": device["device_uuid"],
        "devices": [device],
        "requests": [],
        "pairings": [],
        "delay": False,
        "delay_put": False,
        "put_override": {},
        "release": Event(),
        "entered": Event(),
        "reject": None,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, value=None):
            body = json.dumps(value).encode() if value is not None else b""
            try:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionResetError, BrokenPipeError):
                pass

        def do_GET(self):
            self.path = urlsplit(self.path).path
            state["requests"].append((self.command, self.path, self.headers.get("X-API-Key")))
            if self.path.endswith("/discovered-devices"):
                if state["delay"]:
                    state["entered"].set()
                    state["release"].wait(timeout=3)
                self.reply(200, {"items": state["devices"]})
            elif self.path.endswith("/pairings"):
                self.reply(200, {"items": state["pairings"]})
            elif self.path.endswith("/state") and "online" in state:
                self.reply(
                    200,
                    dict(
                        device_id="pi-02",
                        online=state["online"],
                        last_seen_at=None,
                        latest_reading=None,
                        reading_stale=True,
                        last_successful_dht_at=None,
                        last_successful_light_at=None,
                        dht_stale=True,
                        light_stale=True,
                    ),
                )
            elif self.path.endswith("/state"):
                self.reply(404, {"detail": "Устройство ещё не обращалось к серверу"})
            else:
                self.reply(200, {"total": 0, "limit": 100, "offset": 0, "items": []})

        def mutate(self):
            self.path = urlsplit(self.path).path
            state["requests"].append((self.command, self.path, self.headers.get("X-API-Key")))
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path != f"/api/v1/pairings/{device['device_uuid']}":
                self.reply(404, {})
            elif value != {**device, "code": CODE} or self.headers.get("X-API-Key") != "local-key":
                self.reply(403, {})
            elif state["reject"]:
                self.reply(state["reject"], {"detail": CODE})
            elif self.command == "PUT":
                if state["delay_put"]:
                    state["entered"].set()
                    state["release"].wait(timeout=3)
                result = {**device, "status": "active", **state["put_override"]}
                if not state["put_override"]:
                    state["pairings"][:] = [result]
                self.reply(201, result)
            else:
                state["pairings"].clear()
                self.reply(204)

        do_PUT = do_DELETE = mutate

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    state["url"] = f"http://127.0.0.1:{server.server_port}"
    try:
        yield state
    finally:
        state["release"].set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def found_dialog(qtbot, server):
    dialog = PairingDialog(server["url"], "local-key")
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.stage == "found")
    return dialog


def enter_code(dialog):
    dialog.pair_button.click()
    assert dialog.stage == "owner" and not dialog.confirm_button.isEnabled()
    dialog.code_input.setText(CODE)
    assert dialog.confirm_button.isEnabled()


def startup_window(qtbot, tmp_path, monkeypatch, server, *, saved_id=None):
    monkeypatch.setattr(window_module, "operator_url", lambda: server["url"])
    monkeypatch.setattr(window_module, "operator_key", lambda: "local-key")
    settings = QSettings(str(tmp_path / "opts.ini"), QSettings.Format.IniFormat)
    if saved_id:
        settings.setValue("device_id", saved_id)
    connection = Connection(server["url"], device_id=settings.value("device_id", "greenhouse-01"))
    window = MainWindow(connection, settings=settings)
    qtbot.addWidget(window)
    window.show()
    return window


def assert_monitoring_locked(window, server):
    assert not window.centralWidget().isEnabled()
    assert not window.timer.isActive()
    assert not any("/devices/" in path for _, path, _ in server["requests"])


def test_pair_select_monitor_and_release(qtbot, tmp_path, monkeypatch, server):
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    server["delay_put"] = True
    window = startup_window(qtbot, tmp_path, monkeypatch, server)
    qtbot.waitUntil(lambda: window.pair_dialog is not None)
    dialog = window.pair_dialog
    qtbot.waitUntil(lambda: dialog.stage == "found")
    assert_monitoring_locked(window, server)
    enter_code(dialog)
    assert not any(method == "PUT" for method, *_ in server["requests"])
    dialog.confirm_button.click()
    qtbot.waitUntil(server["entered"].is_set)
    assert dialog.stage == "linking" and not dialog.code_input.text()
    assert_monitoring_locked(window, server)
    server["release"].set()
    qtbot.waitUntil(lambda: dialog.stage == "success")
    assert dialog.isVisible() and window.device.text() != "pi-02"
    assert not dialog.select_button.isVisible()
    assert_monitoring_locked(window, server)
    qtbot.waitUntil(lambda: window.pair_dialog is None, timeout=4500)
    qtbot.waitUntil(lambda: window.server_ok and window.device.text() == "pi-02")
    assert window.centralWidget().isEnabled() and window.timer.isActive()
    assert window.key.text() == ""
    assert window.pair_dialog is None
    assert ("GET", "/api/v1/devices/pi-02/state", "local-key") in server["requests"]
    window.devices_button.click()
    dialog = window.pair_dialog
    qtbot.waitUntil(lambda: dialog.stage == "active")
    dialog.delete_button.click()
    assert dialog.stage == "owner" and not dialog.confirm_button.isEnabled()
    assert not any(method == "DELETE" for method, *_ in server["requests"])
    dialog.code_input.setText(CODE)
    dialog.confirm_button.click()
    qtbot.waitUntil(
        lambda: (
            not server["pairings"]
            and window.pair_dialog is not None
            and window.pair_dialog.stage == "found"
        )
    )
    assert not window.centralWidget().isEnabled() and not window.timer.isActive()
    window.pair_dialog.reject()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert not any(
        CODE in v or "local-key" in v for v in (tmp_path / "opts.ini").read_text().splitlines()
    )


@pytest.mark.parametrize("multiple", [False, True], ids=["only-active", "saved-id"])
def test_startup_auto_selects_discovered_active_pair(
    qtbot, tmp_path, monkeypatch, server, multiple
):
    if multiple:
        server["devices"].insert(0, {"device_uuid": str(uuid4()), "device_id": "pi-01"})
    server["pairings"] = [{**device, "status": "active"} for device in server["devices"]]
    server["delay"] = True
    window = startup_window(
        qtbot, tmp_path, monkeypatch, server, saved_id="pi-02" if multiple else None
    )
    qtbot.waitUntil(server["entered"].is_set)
    assert window.pair_dialog.isVisible()
    assert_monitoring_locked(window, server)
    server["release"].set()
    qtbot.waitUntil(lambda: window.pair_dialog is None and window.server_ok, timeout=5500)
    assert window.centralWidget().isEnabled() and window.connection.device_id == "pi-02"
    assert ("GET", "/api/v1/devices/pi-02/state", "local-key") in server["requests"]
    assert not any("/devices/pi-01/" in path for _, path, _ in server["requests"])
    assert all(method == "GET" for method, *_ in server["requests"])


def test_startup_requires_discovery_even_for_saved_active_pair(
    qtbot, tmp_path, monkeypatch, server
):
    saved = server["devices"].pop()
    server["pairings"] = [{**saved, "status": "active"}]
    window = startup_window(qtbot, tmp_path, monkeypatch, server, saved_id=saved["device_id"])
    qtbot.waitUntil(lambda: window.pair_dialog is not None and window.pair_dialog.stage == "saved")
    assert_monitoring_locked(window, server)
    dialog = window.pair_dialog
    assert dialog.isVisible() and dialog.retry_timer.isActive()
    assert not dialog.select_button.isVisible() and not dialog.select_button.isEnabled()
    dialog.reject()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert not window.timer.isActive()


def test_startup_repeats_empty_search_until_paired_device_appears(
    qtbot, tmp_path, monkeypatch, server
):
    device = server["devices"].pop()
    window = startup_window(qtbot, tmp_path, monkeypatch, server)
    qtbot.waitUntil(lambda: window.pair_dialog is not None and window.pair_dialog.stage == "empty")
    dialog = window.pair_dialog
    assert dialog.retry_timer.isActive()
    assert_monitoring_locked(window, server)
    server["devices"].append(device)
    server["pairings"] = [{**device, "status": "active"}]
    dialog.retry_timer.start(10)
    qtbot.waitUntil(lambda: window.pair_dialog is None and window.server_ok, timeout=5500)
    assert window.connection.device_id == device["device_id"]
    assert sum(path.endswith("/discovered-devices") for _, path, _ in server["requests"]) >= 2


def test_cancel_and_back_clear_code_without_creating_pair(qtbot, server):
    dialog = found_dialog(qtbot, server)
    enter_code(dialog)
    dialog.back_button.click()
    assert dialog.stage == "found" and not dialog.code_input.text()
    dialog.pair_button.click()
    dialog.code_input.undo()
    assert not dialog.code_input.text() and not dialog.confirm_button.isEnabled()
    dialog.code_input.setText(CODE)
    dialog.reject()
    assert not dialog.code_input.text()
    assert not any(method == "PUT" for method, *_ in server["requests"])


def test_only_eight_ascii_digits_and_paste_with_space(qtbot, qapp, server):
    dialog = found_dialog(qtbot, server)
    dialog.pair_button.click()
    for bad in ("", "1234567", "123456789", "1234a5678", "１２３４５６７８", "123 45678"):
        dialog.code_input.setText(bad)
        assert not dialog.confirm_button.isEnabled()
        qtbot.keyClick(dialog.code_input, Qt.Key.Key_Return)
    assert not any(method == "PUT" for method, *_ in server["requests"])
    dialog.code_input.clear()
    qapp.clipboard().setText("0012 3456")
    dialog.code_input.paste()
    assert dialog.confirm_button.isEnabled()
    qtbot.keyClick(dialog.code_input, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dialog.stage == "success")
    assert sum(method == "PUT" for method, *_ in server["requests"]) == 1


@pytest.mark.parametrize("status, message", [(403, "Неверный код"), (429, "Слишком много")])
def test_refusal_stays_in_dialog_and_accepts_retry(qtbot, server, status, message):
    dialog = found_dialog(qtbot, server)
    server["reject"] = status
    enter_code(dialog)
    dialog.confirm_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "owner" and message in dialog.status.text())
    assert not dialog.code_input.text() and not dialog.confirm_button.isEnabled()
    assert CODE not in dialog.status.text()
    assert dialog.isVisible() and not server["pairings"]
    server["reject"] = None
    qtbot.keyClicks(dialog.code_input, CODE)
    dialog.confirm_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "success")
    assert sum(method == "PUT" for method, *_ in server["requests"]) == 2


def test_revoke_retry_back_and_recover_active_pair(qtbot, server, monkeypatch):
    server["pairings"] = [{**server["devices"][0], "status": "active"}]
    dialog = PairingDialog(server["url"], "local-key")
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.stage == "active")
    dialog.delete_button.click()
    dialog.code_input.setText(CODE)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    dialog.confirm_button.click()
    assert not dialog.code_input.text() and dialog.stage == "owner"
    assert not any(method == "DELETE" for method, *_ in server["requests"])
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    dialog.code_input.setText("12345678")
    dialog.confirm_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "owner" and "Неверный" in dialog.status.text())
    assert "Разорвать" in dialog.confirm_button.text()
    dialog.back_button.click()
    assert dialog.stage == "active"
    enter_code(dialog)
    dialog.confirm_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "success")
    assert [m for m, *_ in server["requests"] if m != "GET"] == ["DELETE", "PUT"]


@pytest.mark.parametrize(
    "override",
    [{"status": "pending"}, {"device_id": "pi-other"}, {"device_uuid": str(uuid4())}],
    ids=["pending", "wrong-id", "wrong-uuid"],
)
def test_only_matching_active_reply_allows_monitoring(qtbot, server, override):
    server["put_override"] = override
    dialog = found_dialog(qtbot, server)
    selected = []
    dialog.device_selected.connect(selected.append)
    enter_code(dialog)
    dialog.confirm_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "error")
    assert not selected and dialog.isVisible()
    assert not (dialog.select_button.isVisible() and dialog.select_button.isEnabled())


def test_pair_selected_device_from_multiple_results(qtbot, server):
    server["devices"].insert(0, {"device_uuid": str(uuid4()), "device_id": "pi-01"})
    dialog = found_dialog(qtbot, server)
    assert dialog.list.isVisible() and dialog.list.count() == 2
    (target,) = dialog.list.findItems("pi-02", Qt.MatchFlag.MatchContains)
    qtbot.mouseClick(
        dialog.list.viewport(),
        Qt.MouseButton.LeftButton,
        pos=dialog.list.visualItemRect(target).center(),
    )
    assert dialog.list.currentItem() is target
    enter_code(dialog)
    with qtbot.waitSignal(dialog.device_selected, timeout=4500) as selected:
        dialog.confirm_button.click()
        qtbot.waitUntil(lambda: dialog.stage == "success")
        assert not dialog.select_button.isVisible()
    assert [request for request in server["requests"] if request[0] == "PUT"] == [
        ("PUT", f"/api/v1/pairings/{server['uuid']}", "local-key")
    ]
    assert selected.args == ["pi-02"]


def test_discovery_can_retry_after_empty_result(qtbot, server):
    device = server["devices"].pop()
    dialog = PairingDialog(server["url"], "local-key")
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.stage == "empty")
    assert dialog.refresh_button.isEnabled() and not dialog.list.count()
    server["devices"].append(device)
    dialog.refresh_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "found")
    assert dialog.pair_button.isVisible() and dialog.pair_button.isEnabled()


def test_close_or_timeout_during_discovery(qtbot, monkeypatch, server):
    server["delay"] = True
    monkeypatch.setattr(PairingDialog, "timeout_ms", 100)
    dialog = PairingDialog(server["url"], "local-key")
    dialog.show()
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: "время ожидания" in dialog.status.text())
    assert dialog.refresh_button.isEnabled()
    dialog.refresh_button.click()
    assert dialog.reply is not None
    dialog.reject()
    assert dialog.reply is None and not dialog.timer.isActive()


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1:8000",
        "http://localhost.example:8000",
        "http://127.0.0.1@other/",
        "http://[::1]:8000/#x",
    ],
)
def test_secret_can_only_be_sent_to_local_operator(qapp, url):
    with pytest.raises(ValueError, match="локальный"):
        PairingDialog(url, "local-key")


def test_changed_operator_port_wins_over_saved_origin_and_manual_connection_never_gets_auto_key(
    qtbot,
    tmp_path,
    monkeypatch,
    server,
):
    old = "http://127.0.0.1:30123"
    current = server["url"]
    for module in (local, window_module):
        monkeypatch.setattr(module, "operator_url", lambda: current)
        monkeypatch.setattr(module, "operator_key", lambda: "generated-local-token")
    settings = QSettings(str(tmp_path / "saved.ini"), QSettings.Format.IniFormat)
    settings.setValue("server_url", old)
    args = SimpleNamespace(server_url=None, device_id=None, interval=None)
    monkeypatch.delenv("GREENHOUSE_SERVER_URL", raising=False)
    monkeypatch.delenv("GREENHOUSE_API_KEY", raising=False)
    initial = initial_connection(args, settings)
    assert initial.server_url == current and initial.api_key == ""
    args.server_url = old
    assert initial_connection(args, settings).server_url == old
    window = MainWindow(initial, settings=settings, auto_connect=False)
    qtbot.addWidget(window)
    assert window.apply_connection()
    qtbot.waitUntil(lambda: window.server_ok)
    assert window.key.text() == ""
    assert all(header == "generated-local-token" for _, _, header in server["requests"])
    # Another operator service at a different port, or the user's manual URL,
    # cannot receive the generated token when the UI switches to it.
    monkeypatch.setattr(window_module, "operator_url", lambda: old)
    server["requests"].clear()
    window.apply_connection()
    qtbot.waitUntil(lambda: window.server_ok)
    assert all(header is None for _, _, header in server["requests"])
    settings.sync()
    assert "generated-local-token" not in (tmp_path / "saved.ini").read_text()


def test_manual_settings_survive_reopening_and_validation(qtbot, tmp_path, monkeypatch, server):
    monkeypatch.setattr(window_module, "operator_url", lambda: server["url"])
    window = MainWindow(
        Connection(server["url"]),
        settings=QSettings(str(tmp_path / "demo.ini"), QSettings.Format.IniFormat),
        auto_connect=False,
    )
    qtbot.addWidget(window)
    window.show()
    assert not window.url.isVisible()
    for attempt in range(2):
        window.devices_button.click()
        dialog = window.pair_dialog
        dialog.settings_toggle.click()
        assert window.url.isVisible()
        if attempt == 0:
            window.device.setText("bad/device")
            window.apply_button.click()
            assert dialog.isVisible() and window.form.connection_error.isVisible()
            window.device.setText("pi-manual")
            window.apply_button.click()
            assert window.connection.device_id == "pi-manual"
        else:
            assert window.device.text() == "pi-manual"
            dialog.reject()
        assert window.pair_dialog is None and not window.url.isVisible()


def test_manual_id_cannot_skip_startup(qtbot, tmp_path, monkeypatch, server):
    window = startup_window(qtbot, tmp_path, monkeypatch, server)
    qtbot.waitUntil(lambda: window.pair_dialog is not None and window.pair_dialog.stage == "found")
    dialog = window.pair_dialog
    dialog.settings_toggle.click()
    window.device.setText("pi-02")
    window.apply_button.click()
    qtbot.waitUntil(lambda: dialog.stage == "found" and not dialog.settings_toggle.isChecked())
    window.control_button.click()
    window.open_history()
    assert not window.history_dialog.isVisible() and window.pages.currentIndex() == 0
    assert_monitoring_locked(window, server)
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not window.isVisible())


def test_disconnect_requires_live_response_before_reopening(qtbot, tmp_path, monkeypatch, server):
    server["pairings"] = [{**server["devices"][0], "status": "active"}]
    server["online"] = True
    window = startup_window(qtbot, tmp_path, monkeypatch, server)
    qtbot.waitUntil(lambda: window.state is not None and window.state.online)
    window.control_button.click()
    assert window.pages.currentIndex() == 1
    server["online"] = False
    window.poll()
    qtbot.waitUntil(lambda: window.pair_dialog is not None and window.pair_dialog.stage == "saved")
    assert not window.centralWidget().isEnabled()
    assert not window.timer.isActive()
    server["online"] = True
    window.pair_dialog.retry_timer.start(10)
    qtbot.waitUntil(
        lambda: window.pair_dialog is None and window.state is not None and window.state.online
    )
    assert window.centralWidget().isEnabled() and window.pages.currentIndex() == 0
