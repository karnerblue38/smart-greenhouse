"""Настройки сервера из переменных окружения."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_path: Path
    api_key: str | None = None
    online_timeout_seconds: int = 15

    @classmethod
    def from_env(cls) -> "Settings":
        project_root = Path(__file__).resolve().parents[2]
        return cls(
            database_path=Path(
                os.environ.get("GREENHOUSE_DB_PATH", project_root / "data" / "greenhouse.sqlite3")
            ).expanduser(),
            api_key=os.environ.get("GREENHOUSE_API_KEY") or None,
        )
