"""Запуск демонстрационной теплицы на одном компьютере."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from greenhouse_net.local import operator_key, operator_url
from raspberry.provision import provision

ROOT = Path(__file__).resolve().parent


def check_services(services):
    for name, process in services.items():
        code = process.poll()
        if code is not None:
            raise RuntimeError(f"{name} завершился с кодом {code}.")


def wait_for_device(services, session, device_id, stop):
    """Дождаться своего объявления mDNS перед открытием окна выбора устройств."""
    client = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 30
    while not stop.is_set():
        check_services(services)
        if (session / "server" / "control.json").is_file():
            url = operator_url()
            request = Request(
                f"{url}/api/v1/discovered-devices", headers={"X-API-Key": operator_key()}
            )
            try:
                with client.open(request, timeout=1) as response:
                    devices = json.load(response)["items"]
                if any(device["device_id"] == device_id for device in devices):
                    return url
            except OSError:
                pass  # Порт публикуется до завершения инициализации FastAPI.
        if time.monotonic() >= deadline:
            raise RuntimeError("За 30 секунд сервер не обнаружил имитатор по mDNS на loopback.")
        stop.wait(0.2)
    return None


def run(session, stop):
    kit = session / "kit"
    device_id = f"demo-{uuid4().hex[:8]}"
    code = provision(kit, device_id, backup=False)
    os.environ["GREENHOUSE_STATE_DIR"] = str(session / "server")
    os.environ["GREENHOUSE_DB_PATH"] = str(session / "history.sqlite3")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "GREENHOUSE_DEMO": "1"}
    services = {}

    def start(module, *args, cwd=ROOT):
        process = subprocess.Popen(
            [sys.executable, "-m", module, *args],
            cwd=cwd,
            env=env,
            start_new_session=(os.name == "posix"),
        )
        services[module] = process
        return process

    try:
        start("server.paired", "--control-port", "0", "--lan-host", "127.0.0.1", "--lan-port", "0")
        start("raspberry.simulator", str(session))
        url = wait_for_device(services, session, device_id, stop)
        if url is None:
            return 0
        print(
            f"\nВ окне сопряжения выберите {device_id} и нажмите «Связать».\n"
            f"Код сопряжения: {code}\n"
            "Введите код и нажмите «Создать пару». Мониторинг откроется автоматически.\n"
            "Чтобы завершить демонстрацию, закройте окно или нажмите Ctrl+C.\n",
            flush=True,
        )
        background = services.copy()
        window = start(
            "desktop",
            "--server-url",
            url,
            "--device-id",
            device_id,
            "--settings-file",
            str(session / "monitor.ini"),
            cwd=kit,
        )
        # Закрытие окна пользователем — штатный конец сеанса.
        while not stop.wait(0.2):
            if window.poll() is not None:
                return window.returncode
            check_services(background)
        return 0
    finally:
        for process in reversed(services.values()):
            if process.poll() is None:
                process.terminate()
        for process in services.values():
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: stop.set())
    try:
        with TemporaryDirectory(prefix="greenhouse-demo-") as directory:
            return run(Path(directory).resolve(), stop)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Не удалось запустить демонстрацию: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
