"""Запуск: python -m desktop или greenhouse-desktop."""

import argparse
import os
import sys
from pathlib import Path


def initial_connection(args, settings):
    from desktop.models import Connection, loopback_url
    from greenhouse_net.local import operator_key, operator_url

    explicit = args.server_url or os.environ.get("GREENHOUSE_SERVER_URL")
    paired_url = operator_url() if operator_key() else None
    url = explicit or paired_url or settings.value("server_url") or operator_url()
    # Автоматический ключ загружается при подключении к операторскому порту.
    # Поле формы для ручного ключа остаётся пустым.
    legacy_key = (
        ""
        if paired_url and loopback_url(url) == paired_url
        else os.environ.get("GREENHOUSE_API_KEY", "")
    )
    return Connection(
        server_url=url,
        device_id=args.device_id
        or os.environ.get("GREENHOUSE_DEVICE_ID")
        or settings.value("device_id", "greenhouse-01"),
        api_key=legacy_key,
        interval_seconds=args.interval
        if args.interval is not None
        else int(settings.value("interval_seconds", 2)),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Мониторинг умной теплицы через HTTP API")
    parser.add_argument("--server-url", help="Адрес API, например http://127.0.0.1:8000")
    parser.add_argument("--device-id", help="ID Raspberry Pi, по умолчанию greenhouse-01")
    parser.add_argument("--interval", type=int, help="Интервал опроса в секундах, 2–60")
    parser.add_argument(
        "--settings-file", type=Path, help="Сохранять настройки окна в этом INI-файле"
    )
    args = parser.parse_args(argv)
    try:
        from PyQt6.QtCore import QSettings
        from PyQt6.QtWidgets import QApplication
    except ModuleNotFoundError as error:
        if error.name and error.name.startswith("PyQt6"):
            print(
                'Установите зависимости интерфейса: python -m pip install -e ".[desktop]"',
                file=sys.stderr,
            )
            return 2
        raise
    from desktop.window import MainWindow

    app = QApplication([sys.argv[0]])
    app.setApplicationName("Умная теплица")
    app.setOrganizationName("Greenhouse")
    app.setStyle("Fusion")
    if args.settings_file is None:
        settings = QSettings("Greenhouse", "Monitor")
    else:
        path = args.settings_file.expanduser().resolve()
        settings = QSettings(str(path), QSettings.Format.IniFormat)
        if path.is_dir() or not settings.isWritable():
            parser.error(f"Не удаётся записать настройки в {path}")
    try:
        connection = initial_connection(args, settings)
    except (ValueError, TypeError) as error:
        parser.error(str(error))
    window = MainWindow(connection, settings=settings)
    window.show()
    return app.exec()
