"""SQLite connection and schema setup."""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 1


def _sql(name: str) -> str:
    return resources.files(__package__).joinpath(name).read_text(encoding="utf-8")


def connect(path: str | Path = "flipfinder.db") -> sqlite3.Connection:
    """Open the database with the settings every connection needs."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        # WAL lets the snapshot job write while the UI reads.
        conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def current_version(conn: sqlite3.Connection) -> int:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if not exists:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return row[0] or 0


def init_db(conn: sqlite3.Connection, *, seed: bool = True) -> None:
    """Create tables if needed and load starter data. Safe to call on every start."""
    version = current_version(conn)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database is schema v{version}, newer than this app (v{SCHEMA_VERSION}). Update the app."
        )
    if version < SCHEMA_VERSION:
        conn.executescript(_sql("schema.sql"))
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
    if seed:
        conn.executescript(_sql("seed.sql"))
        conn.commit()
