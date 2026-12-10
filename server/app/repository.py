"""Операции с показаниями и очередью ручных команд."""

import hashlib
import hmac
import json
import sqlite3
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from server.app.database import Database
from server.app.schemas import (
    Command,
    CommandCreate,
    CommandPage,
    CommandResult,
    CommandStatus,
    DeviceState,
    MetricSummary,
    Reading,
    ReadingCreate,
    ReadingPage,
    ReadingSummary,
    timestamp,
    utc_now,
)


class DeviceAuthorizationError(Exception):
    pass


class NotFoundError(Exception):
    pass


class ConflictError(Exception):
    pass


def reading_from_row(row: sqlite3.Row) -> Reading:
    values = dict(row)
    outputs = values.pop("outputs_json")
    values["outputs"] = json.loads(outputs) if outputs is not None else None
    values["sensor_errors"] = json.loads(values.pop("sensor_errors_json"))
    dark = values.pop("light_dark_raw")
    bright = values.pop("light_bright_raw")
    values["light_calibration"] = (
        {"dark_raw": dark, "bright_raw": bright}
        if dark is not None and bright is not None
        else None
    )
    return Reading.model_validate(values)


def command_from_row(row: sqlite3.Row) -> Command:
    values = dict(row)
    values.pop("pairing_nonce")
    if values["enabled"] is not None:
        values["enabled"] = bool(values["enabled"])
    return Command.model_validate(values)


class Repository:
    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _ensure_device(connection: sqlite3.Connection, device_id: str) -> None:
        connection.execute("INSERT OR IGNORE INTO devices(device_id) VALUES (?)", (device_id,))

    @classmethod
    def _touch_device(cls, connection: sqlite3.Connection, device_id: str, now: str) -> None:
        cls._ensure_device(connection, device_id)
        connection.execute("UPDATE devices SET last_seen_at=? WHERE device_id=?", (now, device_id))

    @staticmethod
    def _expire(connection: sqlite3.Connection, device_id: str, now: str) -> None:
        connection.execute(
            """UPDATE commands SET status='expired', completed_at=min(expires_at, ?)
               WHERE device_id=? AND status='pending' AND (
                   expires_at<=? OR pairing_nonce IS NOT (
                       SELECT nonce FROM pairings WHERE device_id=? AND status='active'
                   )
               )""",
            (now, device_id, now, device_id),
        )

    @staticmethod
    def _authorize_device(
        connection: sqlite3.Connection, device_id: str, token: str | None
    ) -> str | None:
        # Вызывать внутри транзакции операции. None допустим только в standalone
        # для ID, никогда не зарегистрированного в режиме сопряжения.
        pairing = connection.execute(
            "SELECT status, token_hash, nonce FROM pairings WHERE device_id=?", (device_id,)
        ).fetchone()
        if token is None and pairing is None:
            return None
        if (
            not token
            or pairing is None
            or pairing["status"] != "active"
            or not hmac.compare_digest(
                pairing["token_hash"], hashlib.sha256(token.encode()).hexdigest()
            )
        ):
            raise DeviceAuthorizationError()
        return pairing["nonce"]

    def add_reading(
        self, device_id: str, payload: ReadingCreate, *, paired_token: str | None = None
    ) -> tuple[Reading, bool]:
        now = timestamp(utc_now())
        outputs = (
            json.dumps(payload.outputs.model_dump(), sort_keys=True)
            if payload.outputs is not None
            else None
        )
        measured_at = timestamp(payload.measured_at)
        calibration = payload.light_calibration
        dark = calibration.dark_raw if calibration is not None else None
        bright = calibration.bright_raw if calibration is not None else None
        errors = json.dumps(payload.sensor_errors.model_dump(), sort_keys=True)
        with self.database.connect(write=True) as connection:
            self._authorize_device(connection, device_id, paired_token)
            self._touch_device(connection, device_id, now)
            existing = connection.execute(
                "SELECT * FROM readings WHERE device_id=? AND sample_id=?",
                (device_id, str(payload.sample_id)),
            ).fetchone()
            if existing is not None:
                previous = reading_from_row(existing)
                if (
                    existing["measured_at"] != measured_at
                    or existing["temperature_c"] != payload.temperature_c
                    or existing["air_humidity_pct"] != payload.air_humidity_pct
                    or existing["illuminance_lux"] != payload.illuminance_lux
                    or existing["outputs_json"] != outputs
                    or existing["light_raw"] != payload.light_raw
                    or existing["light_dark_raw"] != dark
                    or existing["light_bright_raw"] != bright
                    or previous.sensor_errors != payload.sensor_errors
                ):
                    raise ConflictError("sample_id уже использован для другого измерения")
                return previous, False
            cursor = connection.execute(
                """INSERT INTO readings(
                    device_id, sample_id, measured_at, received_at,
                    temperature_c, air_humidity_pct, illuminance_lux, outputs_json,
                    light_raw, light_dark_raw, light_bright_raw, sensor_errors_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    device_id,
                    str(payload.sample_id),
                    measured_at,
                    now,
                    payload.temperature_c,
                    payload.air_humidity_pct,
                    payload.illuminance_lux,
                    outputs,
                    payload.light_raw,
                    dark,
                    bright,
                    errors,
                ),
            )
            row = connection.execute(
                "SELECT * FROM readings WHERE id=?", (cursor.lastrowid,)
            ).fetchone()
            return reading_from_row(row), True

    def readings(
        self,
        device_id: str,
        *,
        start: datetime | None,
        end: datetime | None,
        limit: int,
        offset: int,
    ) -> ReadingPage:
        conditions = ["device_id=?"]
        parameters: list = [device_id]
        if start is not None:
            conditions.append("measured_at>=?")
            parameters.append(timestamp(start))
        if end is not None:
            conditions.append("measured_at<=?")
            parameters.append(timestamp(end))
        where = " AND ".join(conditions)
        with self.database.connect() as connection:
            # Одна read-транзакция сохраняет согласованность total и items.
            connection.execute("BEGIN")
            total = connection.execute(
                f"SELECT COUNT(*) FROM readings WHERE {where}", parameters
            ).fetchone()[0]
            rows = connection.execute(
                f"""SELECT * FROM readings WHERE {where}
                    ORDER BY measured_at DESC, id DESC LIMIT ? OFFSET ?""",
                [*parameters, limit, offset],
            ).fetchall()
        return ReadingPage(
            items=[reading_from_row(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    def reading_summary(self, device_id: str, sample_id: UUID) -> ReadingSummary:
        """Привязка к sample_id сохраняет согласованность при поступлении новых данных."""
        with self.database.connect() as connection:
            connection.execute("BEGIN")
            sample = connection.execute(
                "SELECT * FROM readings WHERE device_id=? AND sample_id=?",
                (device_id, str(sample_id)),
            ).fetchone()
            if sample is None:
                raise NotFoundError("Замер не найден")
            end = datetime.fromisoformat(sample["measured_at"])
            hour = end - timedelta(hours=1)
            lux = sample["illuminance_lux"] is not None
            # Имена столбцов задаются внутри сервера, коды АЦП и люксы не смешиваются.
            light = "illuminance_lux" if lux else "light_raw"
            limits = connection.execute(
                f"""SELECT MIN(temperature_c), MAX(temperature_c),
                           MIN(air_humidity_pct), MAX(air_humidity_pct),
                           MIN({light}), MAX({light})
                    FROM readings WHERE device_id=? AND measured_at BETWEEN ? AND ?
                    AND (measured_at < ? OR id <= ?)""",
                (
                    device_id,
                    timestamp(end - timedelta(days=1)),
                    sample["measured_at"],
                    sample["measured_at"],
                    sample["id"],
                ),
            ).fetchone()

            def metric(column: str, index: int) -> MetricSummary:
                delta = None
                if sample[column] is not None:
                    # Ищем ближайший успешный замер в небольшом диапазоне по индексу.
                    previous = connection.execute(
                        f"""SELECT {column} FROM readings WHERE device_id=?
                            AND measured_at BETWEEN ? AND ? AND {column} IS NOT NULL
                            ORDER BY ABS(julianday(measured_at)-julianday(?)), id DESC LIMIT 1""",
                        (
                            device_id,
                            timestamp(hour - timedelta(minutes=1)),
                            timestamp(hour + timedelta(minutes=1)),
                            timestamp(hour),
                        ),
                    ).fetchone()
                    if previous is not None:
                        delta = sample[column] - previous[0]
                return MetricSummary(
                    minimum=limits[index], maximum=limits[index + 1], change_hour=delta
                )

            return ReadingSummary(
                device_id=device_id,
                sample_id=sample_id,
                temperature_c=metric("temperature_c", 0),
                air_humidity_pct=metric("air_humidity_pct", 2),
                light=metric(light, 4),
                light_unit="lux" if lux else "raw",
            )

    def state(self, device_id: str, timeout_seconds: int) -> DeviceState:
        with self.database.connect() as connection:
            connection.execute("BEGIN")
            device = connection.execute(
                "SELECT * FROM devices WHERE device_id=?", (device_id,)
            ).fetchone()
            if device is None:
                raise NotFoundError("Устройство ещё не обращалось к серверу")
            row = connection.execute(
                """SELECT * FROM readings WHERE device_id=?
                   ORDER BY measured_at DESC, id DESC LIMIT 1""",
                (device_id,),
            ).fetchone()
            last_dht = connection.execute(
                """SELECT measured_at FROM readings WHERE device_id=?
                   AND temperature_c IS NOT NULL AND air_humidity_pct IS NOT NULL
                   ORDER BY measured_at DESC, id DESC LIMIT 1""",
                (device_id,),
            ).fetchone()
            last_light = connection.execute(
                """SELECT measured_at FROM readings WHERE device_id=?
                   AND (light_raw IS NOT NULL OR illuminance_lux IS NOT NULL)
                   ORDER BY measured_at DESC, id DESC LIMIT 1""",
                (device_id,),
            ).fetchone()
        last_seen = (
            datetime.fromisoformat(device["last_seen_at"]) if device["last_seen_at"] else None
        )
        reading = reading_from_row(row) if row is not None else None
        cutoff = utc_now() - timedelta(seconds=timeout_seconds)
        dht_at = datetime.fromisoformat(last_dht["measured_at"]) if last_dht else None
        light_at = datetime.fromisoformat(last_light["measured_at"]) if last_light else None
        dht_stale = dht_at is None or dht_at < cutoff
        light_stale = light_at is None or light_at < cutoff
        return DeviceState(
            device_id=device_id,
            online=last_seen is not None and last_seen >= cutoff,
            last_seen_at=last_seen,
            reading_stale=dht_stale or light_stale,
            latest_reading=reading,
            last_successful_dht_at=dht_at,
            last_successful_light_at=light_at,
            dht_stale=dht_stale,
            light_stale=light_stale,
        )

    def create_command(
        self, device_id: str, payload: CommandCreate, *, paired: bool = False
    ) -> tuple[Command, bool]:
        now = utc_now()
        with self.database.connect(write=True) as connection:
            if paired:
                binding = connection.execute(
                    "SELECT nonce FROM pairings WHERE device_id=? AND status='active'", (device_id,)
                ).fetchone()
                if binding is None:
                    raise ConflictError("Нет активного сопряжения с устройством")
                nonce = binding["nonce"]
            else:
                nonce = self._authorize_device(connection, device_id, None)
            self._ensure_device(connection, device_id)
            self._expire(connection, device_id, timestamp(now))
            existing = connection.execute(
                "SELECT * FROM commands WHERE device_id=? AND request_id=?",
                (device_id, str(payload.request_id)),
            ).fetchone()
            if existing is not None:
                if (
                    existing["actuator"] != payload.actuator
                    or existing["enabled"] != payload.enabled
                    or existing["angle"] != payload.angle
                    or existing["pairing_nonce"] != nonce
                    or existing["ttl_seconds"] != payload.ttl_seconds
                ):
                    raise ConflictError("request_id уже использован для другой команды")
                return command_from_row(existing), False
            command_id = str(uuid4())
            connection.execute(
                """INSERT INTO commands(
                    id, device_id, request_id, actuator, enabled, angle, pairing_nonce, ttl_seconds,
                    status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (
                    command_id,
                    device_id,
                    str(payload.request_id),
                    payload.actuator,
                    payload.enabled,
                    payload.angle,
                    nonce,
                    payload.ttl_seconds,
                    timestamp(now),
                    timestamp(now + timedelta(seconds=payload.ttl_seconds)),
                ),
            )
            row = connection.execute("SELECT * FROM commands WHERE id=?", (command_id,)).fetchone()
            return command_from_row(row), True

    def pending_commands(
        self, device_id: str, limit: int, *, paired_token: str | None = None
    ) -> list[Command]:
        with self.database.connect(write=True) as connection:
            nonce = self._authorize_device(connection, device_id, paired_token)
            now = timestamp(utc_now())
            self._touch_device(connection, device_id, now)
            self._expire(connection, device_id, now)
            rows = connection.execute(
                """SELECT * FROM commands
                   WHERE device_id=? AND status='pending' AND pairing_nonce IS ?
                   ORDER BY created_at ASC, rowid ASC LIMIT ?""",
                (device_id, nonce, limit),
            ).fetchall()
            return [command_from_row(row) for row in rows]

    def commands(
        self,
        device_id: str,
        *,
        status: CommandStatus | None,
        limit: int,
        offset: int,
    ) -> CommandPage:
        with self.database.connect(write=True) as connection:
            self._expire(connection, device_id, timestamp(utc_now()))
            conditions = ["device_id=?"]
            parameters: list = [device_id]
            if status is not None:
                conditions.append("status=?")
                parameters.append(status)
            where = " AND ".join(conditions)
            total = connection.execute(
                f"SELECT COUNT(*) FROM commands WHERE {where}", parameters
            ).fetchone()[0]
            rows = connection.execute(
                f"""SELECT * FROM commands WHERE {where}
                    ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?""",
                [*parameters, limit, offset],
            ).fetchall()
            return CommandPage(
                items=[command_from_row(row) for row in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    def command(self, device_id: str, command_id: str) -> Command:
        with self.database.connect(write=True) as connection:
            self._expire(connection, device_id, timestamp(utc_now()))
            row = connection.execute(
                "SELECT * FROM commands WHERE device_id=? AND id=?", (device_id, command_id)
            ).fetchone()
            if row is None:
                raise NotFoundError("Команда не найдена")
            return command_from_row(row)

    def complete_command(
        self,
        device_id: str,
        command_id: str,
        result: CommandResult,
        *,
        paired_token: str | None = None,
    ) -> Command:
        with self.database.connect(write=True) as connection:
            nonce = self._authorize_device(connection, device_id, paired_token)
            now = timestamp(utc_now())
            self._expire(connection, device_id, now)
            row = connection.execute(
                "SELECT * FROM commands WHERE device_id=? AND id=? AND pairing_nonce IS ?",
                (device_id, command_id, nonce),
            ).fetchone()
            if row is None:
                raise NotFoundError("Команда не найдена")
            if row["status"] == "expired":
                raise ConflictError("Срок действия команды истёк")
            if row["status"] != "pending":
                if row["status"] != result.status or row["error"] != result.error:
                    raise ConflictError("Команда уже завершена с другим результатом")
                self._touch_device(connection, device_id, now)
                return command_from_row(row)
            connection.execute(
                "UPDATE commands SET status=?, completed_at=?, error=? WHERE id=?",
                (result.status, now, result.error, command_id),
            )
            self._touch_device(connection, device_id, now)
            updated = connection.execute(
                "SELECT * FROM commands WHERE id=?", (command_id,)
            ).fetchone()
            return command_from_row(updated)
