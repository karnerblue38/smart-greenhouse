"""SQLite: отдельное соединение на операцию и транзакции для изменений."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(device_id),
    sample_id TEXT NOT NULL,
    measured_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    temperature_c REAL,
    air_humidity_pct REAL CHECK(air_humidity_pct BETWEEN 0 AND 100),
    illuminance_lux REAL CHECK(illuminance_lux >= 0),
    light_raw INTEGER CHECK(light_raw BETWEEN 0 AND 1023),
    light_dark_raw INTEGER CHECK(light_dark_raw BETWEEN 0 AND 1023),
    light_bright_raw INTEGER CHECK(light_bright_raw BETWEEN 0 AND 1023),
    sensor_errors_json TEXT NOT NULL DEFAULT '{}',
    outputs_json TEXT,
    UNIQUE(device_id, sample_id)
);
CREATE INDEX IF NOT EXISTS readings_history
    ON readings(device_id, measured_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS readings_dht_success
    ON readings(device_id, measured_at DESC, id DESC)
    WHERE temperature_c IS NOT NULL AND air_humidity_pct IS NOT NULL;
CREATE INDEX IF NOT EXISTS readings_light_success
    ON readings(device_id, measured_at DESC, id DESC)
    WHERE light_raw IS NOT NULL OR illuminance_lux IS NOT NULL;
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(device_id),
    request_id TEXT NOT NULL,
    actuator TEXT NOT NULL CHECK(actuator IN ('fan', 'humidifier', 'light', 'servo')),
    enabled INTEGER CHECK(enabled IN (0, 1)),
    angle INTEGER CHECK(angle IS NULL OR (typeof(angle)='integer' AND angle BETWEEN 0 AND 180)),
    pairing_nonce TEXT,
    ttl_seconds INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'succeeded', 'failed', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    completed_at TEXT,
    error TEXT,
    CHECK((actuator='servo' AND angle IS NOT NULL AND enabled IS NULL)
       OR (actuator!='servo' AND angle IS NULL AND enabled IS NOT NULL)),
    UNIQUE(device_id, request_id)
);
CREATE TABLE IF NOT EXISTS pairings (
    device_uuid TEXT PRIMARY KEY NOT NULL,
    device_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    owner_hash TEXT NOT NULL,
    nonce TEXT NOT NULL,
    token_hash TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending', 'active', 'revoking', 'revoked')),
    CHECK((status = 'active') = (token_hash IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS commands_queue ON commands(device_id, status, created_at);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
        # Включая DDL: миграция и версия фиксируются одной транзакцией.
        with self.connect(write=True) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4):
                raise RuntimeError(f"Неизвестная версия схемы базы данных: {version}")
            if version == 1:
                connection.execute("ALTER TABLE readings RENAME TO readings_v1")
                connection.execute("DROP INDEX IF EXISTS readings_history")
            if version in (1, 2, 3):
                # У прежней таблицы обязательный enabled и CHECK без servo.
                connection.execute("ALTER TABLE commands RENAME TO commands_old")
                connection.execute("DROP INDEX IF EXISTS commands_queue")
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            if version == 1:
                connection.execute(
                    """INSERT INTO readings(
                        id, device_id, sample_id, measured_at, received_at,
                        temperature_c, air_humidity_pct, illuminance_lux, outputs_json
                    ) SELECT id, device_id, sample_id, measured_at, received_at,
                        temperature_c, air_humidity_pct, illuminance_lux, outputs_json
                      FROM readings_v1"""
                )
                connection.execute("DROP TABLE readings_v1")
            if version in (1, 2, 3):
                connection.execute(
                    """INSERT INTO commands(
                        id, device_id, request_id, actuator, enabled, ttl_seconds,
                        status, created_at, expires_at, completed_at, error
                    ) SELECT id, device_id, request_id, actuator, enabled, ttl_seconds,
                        status, created_at, expires_at, completed_at, error
                      FROM commands_old ORDER BY rowid"""
                )
                connection.execute("DROP TABLE commands_old")
            connection.execute("PRAGMA user_version=4")

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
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
