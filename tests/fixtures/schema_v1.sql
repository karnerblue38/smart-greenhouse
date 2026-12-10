-- Immutable schema from server 0.1.0, used to test real data migration.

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
    temperature_c REAL NOT NULL,
    air_humidity_pct REAL NOT NULL CHECK(air_humidity_pct BETWEEN 0 AND 100),
    illuminance_lux REAL NOT NULL CHECK(illuminance_lux >= 0),
    outputs_json TEXT,
    UNIQUE(device_id, sample_id)
);
CREATE INDEX IF NOT EXISTS readings_history
    ON readings(device_id, measured_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(device_id),
    request_id TEXT NOT NULL,
    actuator TEXT NOT NULL CHECK(actuator IN ('fan', 'humidifier', 'light')),
    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
    ttl_seconds INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'succeeded', 'failed', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    completed_at TEXT,
    error TEXT,
    UNIQUE(device_id, request_id)
);
CREATE INDEX IF NOT EXISTS commands_queue ON commands(device_id, status, created_at);

PRAGMA user_version=1;
