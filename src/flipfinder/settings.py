"""Key/value settings stored in the database, plus where app files live."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path


def get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def get_int(conn: sqlite3.Connection, key: str, default: int) -> int:
    value = get(conn, key)
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def put(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    conn.commit()


def data_dir() -> Path:
    """%APPDATA%\\FlipFinder on Windows, ~/.local/share/flipfinder elsewhere."""
    override = os.environ.get("FLIPFINDER_HOME")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home())) / "FlipFinder"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "flipfinder"
    base.mkdir(parents=True, exist_ok=True)
    return base


def default_db_path() -> Path:
    return data_dir() / "flipfinder.db"


def photo_dir() -> Path:
    path = data_dir() / "photos"
    path.mkdir(parents=True, exist_ok=True)
    return path


# eBay keys are secrets: they go in Windows Credential Manager (via keyring), never in the database.
_KEYRING_SERVICE = "FlipFinder-eBay"


def get_ebay_credentials() -> tuple[str, str] | None:
    cid, secret = os.environ.get("EBAY_CLIENT_ID"), os.environ.get("EBAY_CLIENT_SECRET")
    if cid and secret:
        return cid, secret
    try:
        import keyring

        cid = keyring.get_password(_KEYRING_SERVICE, "client_id")
        secret = keyring.get_password(_KEYRING_SERVICE, "client_secret")
    except Exception:
        return None
    return (cid, secret) if cid and secret else None


def set_ebay_credentials(client_id: str, client_secret: str) -> None:
    import keyring

    keyring.set_password(_KEYRING_SERVICE, "client_id", client_id)
    keyring.set_password(_KEYRING_SERVICE, "client_secret", client_secret)
