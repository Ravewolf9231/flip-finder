"""Windows conveniences the setup assistant can turn on: start with Windows, and keep searching
while the app is closed. Both are per-user (no admin rights) and easy to undo:

  Start with Windows   a "FlipFinder" value under HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
                       that opens the app in the tray (FlipFinder.exe --tray)
  Background searches  a Task Scheduler task named "FlipFinder Search" that runs
                       flipfinder-cli.exe run every few hours

Elsewhere (or when running from source) these report that they aren't available.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .updater import is_frozen, program_dir

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "FlipFinder"
TASK_NAME = "FlipFinder Search"


def available() -> bool:
    return sys.platform == "win32" and is_frozen()


def app_exe() -> Path:
    return program_dir() / "FlipFinder.exe"


def cli_exe() -> Path:
    return program_dir() / "flipfinder-cli.exe"


def startup_command() -> str:
    return f'"{app_exe()}" --tray'


def starts_with_windows() -> bool:
    if not available():
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
            return bool(value)
    except OSError:
        return False


def set_start_with_windows(on: bool) -> None:
    if not available():
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def schedule_command(hours: int, cli: Path | None = None) -> list[str]:
    hours = max(1, min(23, int(hours)))
    return ["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/SC", "HOURLY", "/MO", str(hours),
            "/TR", f'"{cli or cli_exe()}" run']


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, capture_output=True, text=True, creationflags=flags)


def background_search_on() -> bool:
    if not available():
        return False
    return _run(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0


def set_background_search(on: bool, hours: int = 3) -> str | None:
    """Turn the scheduled search on or off. Returns an error message, or None."""
    if not available():
        return "Only available in the installed Windows app."
    if on:
        r = _run(schedule_command(hours))
    else:
        if not background_search_on():
            return None
        r = _run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME])
    return None if r.returncode == 0 else (r.stderr or r.stdout or "schtasks failed").strip()
