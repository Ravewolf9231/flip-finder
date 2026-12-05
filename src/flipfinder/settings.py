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


def _secret(name: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(_KEYRING_SERVICE, name)
    except Exception:
        return None


def _set_secret(name: str, value: str | None) -> None:
    import keyring

    if value:
        keyring.set_password(_KEYRING_SERVICE, name, value)
    else:
        try:
            keyring.delete_password(_KEYRING_SERVICE, name)
        except Exception:
            pass


def get_ebay_seller_token() -> str | None:
    """Refresh token from connecting your eBay seller account (lets the app list for you)."""
    return os.environ.get("EBAY_SELLER_REFRESH_TOKEN") or _secret("seller_refresh_token")


def set_ebay_seller_token(token: str | None) -> None:
    _set_secret("seller_refresh_token", token)


# Claude API key for the optional AI listing review. ANTHROPIC_API_KEY or an `ant auth login`
# sign-in on this computer works too; a key saved here goes to Credential Manager.
_AI_SERVICE = "FlipFinder-Anthropic"


def get_anthropic_key() -> str | None:
    try:
        import keyring

        return keyring.get_password(_AI_SERVICE, "api_key")
    except Exception:
        return None


def set_anthropic_key(key: str | None) -> None:
    import keyring

    if key:
        keyring.set_password(_AI_SERVICE, "api_key", key)
    else:
        try:
            keyring.delete_password(_AI_SERVICE, "api_key")
        except Exception:
            pass


# Parallel (parallel.ai) API key, used to find Depop listings. PARALLEL_API_KEY works too.
_PARALLEL_SERVICE = "FlipFinder-Parallel"


def get_parallel_key() -> str | None:
    if os.environ.get("PARALLEL_API_KEY"):
        return os.environ["PARALLEL_API_KEY"]
    try:
        import keyring

        return keyring.get_password(_PARALLEL_SERVICE, "api_key")
    except Exception:
        return None


def set_parallel_key(key: str | None) -> None:
    import keyring

    if key:
        keyring.set_password(_PARALLEL_SERVICE, "api_key", key)
    else:
        try:
            keyring.delete_password(_PARALLEL_SERVICE, "api_key")
        except Exception:
            pass


# Oxylabs Web Scraper API user, used to read Depop's search pages. OXYLABS_USERNAME and
# OXYLABS_PASSWORD work too.
_OXYLABS_SERVICE = "FlipFinder-Oxylabs"


def get_oxylabs_credentials() -> tuple[str, str] | None:
    if os.environ.get("OXYLABS_USERNAME") and os.environ.get("OXYLABS_PASSWORD"):
        return os.environ["OXYLABS_USERNAME"], os.environ["OXYLABS_PASSWORD"]
    try:
        import keyring

        user = keyring.get_password(_OXYLABS_SERVICE, "username")
        pw = keyring.get_password(_OXYLABS_SERVICE, "password")
    except Exception:
        return None
    return (user, pw) if user and pw else None


def set_oxylabs_credentials(username: str | None, password: str | None) -> None:
    import keyring

    if username and password:
        keyring.set_password(_OXYLABS_SERVICE, "username", username)
        keyring.set_password(_OXYLABS_SERVICE, "password", password)
    else:
        for name in ("username", "password"):
            try:
                keyring.delete_password(_OXYLABS_SERVICE, name)
            except Exception:
                pass


def depop_client(conn):
    """The Depop search adapter to use, or None. Setting depop.source: auto (Oxylabs if set up,
    else Parallel), oxylabs, or parallel."""
    choice = get(conn, "depop.source", "auto") or "auto"
    oxy = get_oxylabs_credentials()
    key = get_parallel_key()
    if oxy and choice in ("auto", "oxylabs"):
        from .sources.oxylabs import OxylabsDepop

        return OxylabsDepop(*oxy)
    if key and choice in ("auto", "parallel"):
        from .sources.parallel import ParallelDepop

        return ParallelDepop(key, max_results=get_int(conn, "parallel.max_results", 20))
    return None


def ebay_sold_client(conn):
    """Reads eBay sold prices through Oxylabs, if you've turned that on (Settings → Depop/Oxylabs)."""
    oxy = get_oxylabs_credentials()
    if not oxy or get_int(conn, "comps.oxylabs_ebay", 0) != 1:
        return None
    from .sources.ebay_sold_page import OxylabsEbaySold

    return OxylabsEbaySold(*oxy)
