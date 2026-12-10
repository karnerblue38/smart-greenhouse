"""Ограниченная дисковая очередь: пакеты сохраняют исходные UUID и JSON."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from raspberry.errors import ConfigurationError

APPLICATION_ID = 0x47504931


class Outbox:
    def __init__(self, path: Path, device_id: str, max_pending: int):
        self.path, self.max_pending = path, max_pending
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(write=True) as connection:
            application_id = connection.execute("PRAGMA application_id").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if (
                application_id not in (0, APPLICATION_ID)
                or (application_id == 0 and tables)
                or version not in (0, 1)
            ):
                raise ConfigurationError("queue_path указывает на чужую или несовместимую SQLite")
            connection.execute("CREATE TABLE IF NOT EXISTS metadata (device_id TEXT NOT NULL)")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS outbox (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    sample_id TEXT NOT NULL UNIQUE,
                    payload TEXT NOT NULL)"""
            )
            row = connection.execute("SELECT device_id FROM metadata").fetchone()
            if row is not None and row[0] != device_id:
                raise ConfigurationError(
                    "Очередь принадлежит другому device_id; задайте другой файл"
                )
            if row is None:
                connection.execute("INSERT INTO metadata VALUES (?)", (device_id,))
            connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            connection.execute("PRAGMA user_version=1")
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def enqueue(self, payload: dict) -> int:
        encoded = json.dumps(payload, allow_nan=False, sort_keys=True, separators=(",", ":"))
        with self._connect(write=True) as connection:
            row = connection.execute(
                "SELECT payload FROM outbox WHERE sample_id=?", (payload["sample_id"],)
            ).fetchone()
            if row is not None:
                if row[0] != encoded:
                    raise ValueError("В очередь повторно передан sample_id с другим содержимым")
                return 0
            connection.execute(
                "INSERT INTO outbox(sample_id, payload) VALUES (?, ?)",
                (payload["sample_id"], encoded),
            )
            count = connection.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
            dropped = max(0, count - self.max_pending)
            if dropped:
                connection.execute(
                    "DELETE FROM outbox WHERE sequence IN "
                    "(SELECT sequence FROM outbox ORDER BY sequence LIMIT ?)",
                    (dropped,),
                )
            return dropped

    def pending(self, limit: int) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM outbox ORDER BY sequence LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def acknowledge(self, sample_id: str) -> None:
        with self._connect(write=True) as connection:
            connection.execute("DELETE FROM outbox WHERE sample_id=?", (sample_id,))

    def count(self) -> int:
        with self._connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def reserve_command(self, cid, now, expires):
        """До GPIO сохраняем консервативный результат на случай сбоя питания."""
        interrupted = {
            "status": "failed",
            "error": "Выполнение прервано, состояние не подтверждено",
        }
        with self._connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS command_results (
                id TEXT PRIMARY KEY, expires REAL NOT NULL, result TEXT NOT NULL)""")
            db.execute("DELETE FROM command_results WHERE expires <= ?", (now,))
            row = db.execute("SELECT result FROM command_results WHERE id=?", (cid,)).fetchone()
            if row:
                return json.loads(row[0])
            db.execute(
                "INSERT INTO command_results VALUES (?,?,?)",
                (cid, expires, json.dumps(interrupted)),
            )
        return None

    def save_result(self, cid, result):
        with self._connect(write=True) as db:
            db.execute("UPDATE command_results SET result=? WHERE id=?", (json.dumps(result), cid))
