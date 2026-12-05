"""Update available? Update now, Later, or Skip this version."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QTextBrowser, QVBoxLayout,
)

from .. import __version__, settings, updater
from .common import error, info, open_url

if TYPE_CHECKING:
    from .main import MainWindow


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int)


class _Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()

    def run(self) -> None:
        try:
            result = self.fn(lambda done, total: self.signals.progress.emit(done, total))
        except Exception as e:  # shown to the user
            self.signals.failed.emit(str(e) or type(e).__name__)
            return
        self.signals.done.emit(result)


def _notes_html(notes: str) -> str:
    lines = [ln.strip() for ln in notes.splitlines() if ln.strip()]
    items = [ln.lstrip("-* ").strip() for ln in lines if ln.startswith(("-", "*"))]
    if items:
        return "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in items[:30]) + "</ul>"
    return "".join(f"<p>{html.escape(x)}</p>" for x in lines[:30]) or "<p>Fixes and improvements.</p>"


class UpdateDialog(QDialog):
    def __init__(self, app: "MainWindow", release: updater.Release):
        super().__init__(app)
        self.app = app
        self.release = release
        self.setWindowTitle("Update available")
        self.resize(560, 460)
        v = QVBoxLayout(self)
        size = f" ({release.size / 1_000_000:.0f} MB)" if release.size else ""
        head = QLabel(f"<span style='font-size:14pt'><b>Flip Finder {html.escape(release.version)} is "
                      f"available</b></span><br>You have {html.escape(__version__)}. The update downloads{size}, "
                      "installs, and reopens the app in about a minute. Your items, settings, and keys are kept.")
        head.setWordWrap(True)
        head.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(head)
        v.addWidget(QLabel("<b>What's new</b>"))
        notes = QTextBrowser()
        notes.setOpenExternalLinks(True)
        notes.setHtml(_notes_html(release.notes))
        v.addWidget(notes, 1)
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        v.addWidget(self.bar)
        self.auto = QCheckBox("Check for updates automatically")
        self.auto.setChecked(updater.auto_check_on(app.conn))
        self.auto.toggled.connect(lambda on: settings.put(app.conn, "update.auto_check", int(on)))
        v.addWidget(self.auto)
        row = QHBoxLayout()
        self.skip_btn = QPushButton("Skip this version")
        self.skip_btn.setToolTip("Don't remind me about this version. Help → Check for updates still offers it.")
        self.skip_btn.clicked.connect(self.skip)
        self.later_btn = QPushButton("Later")
        self.later_btn.setToolTip("Ask again next time. The Update button in the top-right corner works any time.")
        self.later_btn.clicked.connect(self.reject)
        self.now_btn = QPushButton("Update now")
        self.now_btn.setProperty("primary", True)
        self.now_btn.setDefault(True)
        self.now_btn.clicked.connect(self.update_now)
        row.addWidget(self.skip_btn)
        row.addStretch(1)
        row.addWidget(self.later_btn)
        row.addWidget(self.now_btn)
        v.addLayout(row)

    def skip(self) -> None:
        updater.skip(self.app.conn, self.release.version)
        self.app.set_pending_update(None)
        self.reject()

    def update_now(self) -> None:
        if not updater.is_frozen():
            info(self, "You're running Flip Finder from its source code, so update with `git pull` instead. "
                       f"Installers are at {updater.RELEASES_PAGE}.")
            return
        for b in (self.now_btn, self.later_btn, self.skip_btn):
            b.setEnabled(False)
        self.now_btn.setText("Downloading…")
        self.bar.setVisible(True)
        self.bar.setRange(0, 0)
        job = _Job(lambda progress: updater.download(self.release, progress))
        job.signals.progress.connect(self._progress)
        job.signals.done.connect(self._downloaded)
        job.signals.failed.connect(self._failed)
        QThreadPool.globalInstance().start(job)

    def _progress(self, done: int, total: int) -> None:
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(done * 1000 / total))

    def _failed(self, msg: str) -> None:
        for b in (self.now_btn, self.later_btn, self.skip_btn):
            b.setEnabled(True)
        self.now_btn.setText("Update now")
        self.bar.setVisible(False)
        error(self, f"{msg}\n\nYou can try again from Help → Check for updates, or download it from "
                    f"{updater.RELEASES_PAGE}.")

    def _downloaded(self, path) -> None:
        self.now_btn.setText("Installing…")
        try:
            updater.install(self.app.conn, path)
        except OSError as e:
            self._failed(f"Couldn't start the installer: {e}")
            return
        self.accept()
        self.app.quit()   # the installer replaces the files once the app has closed, then reopens it


def check(app: "MainWindow", *, manual: bool) -> None:
    """Look for an update in the background; offer it if there is one."""
    def run(_progress):
        return updater.latest_release()

    job = _Job(run)

    def done(release) -> None:
        updater.mark_checked(app.conn)
        newer = release is not None and updater.is_newer(release.version)
        app.set_pending_update(release if newer else None)
        if updater.should_offer(app.conn, release, manual=manual):
            UpdateDialog(app, release).exec()
        elif manual:
            info(app, f"You're up to date (Flip Finder {__version__})." if not newer else
                 f"Version {release.version} is available.")

    def failed(msg: str) -> None:
        if manual:
            error(app, msg)

    job.signals.done.connect(done)
    job.signals.failed.connect(failed)
    QThreadPool.globalInstance().start(job)


def offer_old_copy_removal(app: "MainWindow") -> None:
    """After moving from an unzipped copy to the installed app, offer to delete the old folder."""
    import shutil

    old = updater.old_copy_to_remove(app.conn)
    if old is None:
        return
    answer = QMessageBox.question(
        app, "Remove the old copy?",
        f"Flip Finder is now installed, so the old unzipped copy in\n{old}\nisn't needed. Delete that folder? "
        "Your data isn't in it.")
    if answer == QMessageBox.StandardButton.Yes:
        try:
            shutil.rmtree(old)
        except OSError as e:
            error(app, f"Couldn't delete everything in {old}: {e}\nYou can delete the folder yourself.")
    settings.put(app.conn, "update.old_copy", "")


def open_releases() -> None:
    open_url(updater.RELEASES_PAGE)
