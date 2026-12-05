"""In-app updates from the project's GitHub releases.

Every build that passes its tests on the main branch is published as a release with:
  FlipFinder-Setup-<version>.exe   the installer (per-user, no admin rights)
  SHA256SUMS.txt                   checksums, checked before the installer runs

The app asks GitHub for the latest release (at startup, at most every 12 hours, and from
Help → Check for updates). If it's newer, you choose: Update now, Later, or Skip this version.
Update now downloads the installer into the app's updates folder, checks its checksum, runs it
quietly, and closes; the installer replaces the program files (removing the old ones), then
reopens the app. The next start deletes the downloaded installer, so nothing is left behind.
Your data (database, photos, keys) lives elsewhere and is never touched by an update.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import __version__, settings

REPO = "Ravewolf9231/flip-finder"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
CHECK_EVERY = timedelta(hours=12)
INSTALLER = re.compile(r"^FlipFinder-Setup-(\d+(?:\.\d+)*)\.exe$", re.I)

JsonGet = Callable[[str], Any]
Download = Callable[[str, Path, Callable[[int, int], None]], None]


class UpdateError(Exception):
    """Shown to the user as-is."""


def parse_version(text: str) -> tuple[int, ...]:
    m = re.search(r"(\d+(?:\.\d+)*)", text or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)


def is_newer(candidate: str, current: str = __version__) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    published_at: str
    installer_url: str
    installer_name: str
    size: int
    checksums_url: str | None
    page_url: str


def _get_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"FlipFinder/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        if e.code == 403:
            raise UpdateError("GitHub is limiting update checks right now. Try again in an hour.") from e
        raise UpdateError(f"GitHub answered {e.code}.") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise UpdateError("Couldn't reach GitHub to check for updates. Check your internet connection.") from e


def latest_release(get_json: JsonGet = _get_json) -> Release | None:
    """The newest published release that has an installer, or None."""
    data = get_json(LATEST)
    if not data or data.get("draft") or data.get("prerelease"):
        return None
    assets = data.get("assets") or []
    setup = next((a for a in assets if INSTALLER.match(a.get("name") or "")), None)
    if setup is None:
        return None
    sums = next((a for a in assets if (a.get("name") or "").upper() == "SHA256SUMS.TXT"), None)
    return Release(
        version=INSTALLER.match(setup["name"]).group(1), notes=(data.get("body") or "").strip(),
        published_at=data.get("published_at") or "", installer_url=setup["browser_download_url"],
        installer_name=setup["name"], size=int(setup.get("size") or 0),
        checksums_url=sums["browser_download_url"] if sums else None,
        page_url=data.get("html_url") or RELEASES_PAGE)


# -- when to ask -----------------------------------------------------------------------

def auto_check_on(conn: sqlite3.Connection) -> bool:
    return settings.get_int(conn, "update.auto_check", 1) == 1


def due_for_check(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    if not auto_check_on(conn):
        return False
    last = settings.get(conn, "update.last_check")
    now = now or datetime.now(timezone.utc)
    if not last:
        return True
    try:
        return now - datetime.fromisoformat(last) >= CHECK_EVERY
    except ValueError:
        return True


def mark_checked(conn: sqlite3.Connection, now: datetime | None = None) -> None:
    settings.put(conn, "update.last_check", (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"))


def should_offer(conn: sqlite3.Connection, release: Release | None, *, manual: bool,
                 current: str = __version__) -> bool:
    """Automatic checks don't nag about a version you skipped; asking yourself always offers it."""
    if release is None or not is_newer(release.version, current):
        return False
    return manual or settings.get(conn, "update.skipped") != release.version


def skip(conn: sqlite3.Connection, version: str) -> None:
    settings.put(conn, "update.skipped", version)


# -- where the program runs from -------------------------------------------------------

def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def program_dir() -> Path:
    return Path(sys.executable).resolve().parent if is_frozen() else Path(__file__).resolve().parents[2]


def is_installed(folder: Path | None = None) -> bool:
    """Installed by the setup program (it leaves an uninstaller next to the app)."""
    folder = folder or program_dir()
    return any(folder.glob("unins*.exe"))


def updates_dir() -> Path:
    path = settings.data_dir() / "updates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cleanup_downloads(folder: Path | None = None) -> int:
    """Delete installers left from earlier updates. Files still in use are left for next time."""
    removed = 0
    for f in (folder or updates_dir()).iterdir():
        try:
            if f.is_file():
                f.unlink()
                removed += 1
        except OSError:
            pass
    return removed


# -- download and install ----------------------------------------------------------------

def _download(url: str, dest: Path, progress: Callable[[int, int], None]) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": f"FlipFinder/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while chunk := resp.read(256 * 1024):
                out.write(chunk)
                done += len(chunk)
                progress(done, total)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UpdateError(f"The download didn't finish ({e}). Try again.") from e


def _expected_hash(checksums: str, name: str) -> str | None:
    for line in checksums.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    return None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def download(release: Release, progress: Callable[[int, int], None] = lambda done, total: None, *,
             folder: Path | None = None, fetch: Download = _download) -> Path:
    """Download the installer and check it against the release's SHA256SUMS.txt."""
    folder = folder or updates_dir()
    if not release.checksums_url:
        raise UpdateError("This release has no checksum file, so the app won't install it. Download it from "
                          f"{release.page_url} instead.")
    sums = folder / f"SHA256SUMS-{release.version}.txt"
    fetch(release.checksums_url, sums, lambda d, t: None)
    expected = _expected_hash(sums.read_text(encoding="utf-8", errors="replace"), release.installer_name)
    sums.unlink(missing_ok=True)
    if not expected:
        raise UpdateError("The release's checksum file doesn't list the installer. Not installing it.")
    part = folder / (release.installer_name + ".part")
    fetch(release.installer_url, part, progress)
    if sha256(part) != expected:
        part.unlink(missing_ok=True)
        raise UpdateError("The download was damaged (checksum didn't match). Try again.")
    final = folder / release.installer_name
    final.unlink(missing_ok=True)
    part.rename(final)
    return final


INSTALL_ARGS = ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/RELAUNCH=1"]


def install(conn: sqlite3.Connection, installer: Path, *, popen=subprocess.Popen) -> None:
    """Start the installer and return; the caller then quits so the files can be replaced.
    The installer shows a small progress window and reopens the app when it's done."""
    if not is_installed():
        # running from an unzipped copy: remember it, so the installed app can offer to remove it
        settings.put(conn, "update.old_copy", str(program_dir()))
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    popen([str(installer), *INSTALL_ARGS], creationflags=flags, close_fds=True)


def old_copy_to_remove(conn: sqlite3.Connection) -> Path | None:
    """An unzipped copy of the app that an update replaced with an installed one, if it's still there."""
    text = settings.get(conn, "update.old_copy")
    if not text:
        return None
    old = Path(text)
    here = program_dir()
    if not old.exists() or old.resolve() == here.resolve() or not is_installed(here):
        if not old.exists():
            settings.put(conn, "update.old_copy", "")
        return None
    looks_like_app = (old / "FlipFinder.exe").exists() and (old / "_internal").is_dir()
    return old if looks_like_app else None
