"""SQLite schema, seeding and connection helpers (stdlib only)."""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timezone

from .domain import MACHINE_DEFS, USER_DEFS, format_utc, parse_ts

DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "power_monitor.db")


def db_path() -> str:
    return os.environ.get("POWER_DB", DEFAULT_DB)


def connect(path: str | None = None) -> sqlite3.Connection:
    p = path or db_path()
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(p, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
    machine_id TEXT PRIMARY KEY,
    cell TEXT NOT NULL,
    machine_type TEXT NOT NULL,
    rated_max_kw REAL NOT NULL,
    off_kw REAL NOT NULL,
    idle_max_kw REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meter_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meter_id TEXT NOT NULL,
    machine_id TEXT NOT NULL REFERENCES machines(machine_id),
    valid_from_utc TEXT NOT NULL,
    valid_to_utc TEXT,
    ct_ratio REAL NOT NULL DEFAULT 1.0 CHECK (ct_ratio > 0),
    note TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    packet_id TEXT NOT NULL UNIQUE,
    meter_id TEXT NOT NULL,
    ts_utc TEXT NOT NULL,
    ts_raw TEXT,
    kw REAL,
    kwh_total REAL,
    is_fault INTEGER NOT NULL DEFAULT 0,
    fault_reason TEXT,
    ts_repaired INTEGER NOT NULL DEFAULT 0,
    received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_raw_meter_ts ON raw_telemetry(meter_id, ts_utc);
CREATE INDEX IF NOT EXISTS ix_raw_ts ON raw_telemetry(ts_utc);

-- Strict append-only enforcement at the database layer.
CREATE TRIGGER IF NOT EXISTS raw_telemetry_no_update
BEFORE UPDATE ON raw_telemetry
BEGIN
    SELECT RAISE(ABORT, 'raw_telemetry is append-only (UPDATE forbidden)');
END;
CREATE TRIGGER IF NOT EXISTS raw_telemetry_no_delete
BEFORE DELETE ON raw_telemetry
BEGIN
    SELECT RAISE(ABORT, 'raw_telemetry is append-only (DELETE forbidden)');
END;

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    pin_salt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_key TEXT NOT NULL UNIQUE,
    alert_type TEXT NOT NULL,
    machine_id TEXT,
    meter_id TEXT,
    severity TEXT NOT NULL DEFAULT 'warning',
    started_at_utc TEXT NOT NULL,
    ended_at_utc TEXT,
    message TEXT NOT NULL,
    details_json TEXT,
    created_at TEXT NOT NULL,
    ack_by TEXT,
    ack_at TEXT,
    rca_note TEXT,
    status TEXT NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_id TEXT NOT NULL REFERENCES machines(machine_id),
    shift_date TEXT NOT NULL,
    shift_code TEXT NOT NULL CHECK (shift_code IN ('A','B','C')),
    delta_kwh REAL NOT NULL DEFAULT 0,
    delta_cost REAL NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS corrections_no_update
BEFORE UPDATE ON corrections
BEGIN
    SELECT RAISE(ABORT, 'corrections ledger is append-only (UPDATE forbidden)');
END;
CREATE TRIGGER IF NOT EXISTS corrections_no_delete
BEFORE DELETE ON corrections
BEGIN
    SELECT RAISE(ABORT, 'corrections ledger is append-only (DELETE forbidden)');
END;

CREATE TABLE IF NOT EXISTS ingest_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    packet_count INTEGER NOT NULL,
    accepted INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    conflicts INTEGER NOT NULL,
    faults INTEGER NOT NULL,
    invalid INTEGER NOT NULL,
    details_json TEXT
);
"""


def hash_pin(pin: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt), 100_000)
    return digest.hex(), salt


def verify_pin(pin: str, pin_hash: str, salt: str) -> bool:
    digest, _ = hash_pin(pin, salt)
    return secrets.compare_digest(digest, pin_hash)


def init_db(conn: sqlite3.Connection, path_for_seed: str | None = None) -> None:
    conn.executescript(SCHEMA)
    now = format_utc(datetime.now(timezone.utc))

    if conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO machines(machine_id, cell, machine_type, rated_max_kw, off_kw, idle_max_kw)"
            " VALUES (?,?,?,?,?,?)",
            MACHINE_DEFS,
        )

    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        for user_id, name, role, pin in USER_DEFS:
            pin_hash, salt = hash_pin(pin)
            conn.execute(
                "INSERT INTO users(user_id, name, role, pin_hash, pin_salt) VALUES (?,?,?,?,?)",
                (user_id, name, role, pin_hash, salt),
            )

    if conn.execute("SELECT COUNT(*) FROM meter_assignments").fetchone()[0] == 0:
        start = "2020-01-01T00:00:00Z"
        swap_utc = format_utc(parse_ts("2026-11-10T10:00:00+05:30")[0])
        rows = []
        for machine_id, _cell, _type, _rmax, _off, _idle in MACHINE_DEFS:
            num = int(machine_id[1:])
            meter_a = f"EM-{num:02d}A"
            if machine_id == "M05":
                rows.append((meter_a, machine_id, start, swap_utc, 1.0,
                             "EM-05A on M05 until swap at 10:00 IST", "seed", now))
                rows.append(("EM-05B", machine_id, swap_utc, None, 1.0,
                             "EM-05B replaces EM-05A on M05 at 10:00 IST (CT ratio default 1.0)",
                             "seed", now))
            else:
                rows.append((meter_a, machine_id, start, None, 1.0,
                             "Default meter assignment", "seed", now))
        conn.executemany(
            "INSERT INTO meter_assignments"
            " (meter_id, machine_id, valid_from_utc, valid_to_utc, ct_ratio, note, created_by, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
