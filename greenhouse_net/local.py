"""Параметры локального операторского API, общие для сервера и PyQt."""

import json
import os
from pathlib import Path


def state_dir():
    return Path(
        os.environ.get(
            "GREENHOUSE_STATE_DIR", Path(__file__).resolve().parents[1] / "data" / "pairing"
        )
    ).expanduser()


def operator_key():
    try:
        key = json.loads((state_dir() / "identity" / "server.json").read_bytes())["operator_key"]
        return key if isinstance(key, str) else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def operator_url():
    try:
        port = json.loads((state_dir() / "control.json").read_bytes())["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("порт")
    except (OSError, ValueError, KeyError, TypeError):
        port = 8000
    return f"http://127.0.0.1:{port}"
