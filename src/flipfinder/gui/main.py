"""Main window, system tray, notifications, and the background refresh timer."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QSystemTrayIcon, QTabWidget

from .. import settings
from ..db import connect, init_db
from .common import dollars
from .tabs import CartTab, DealsTab, FeedTab, HotTab, ImportTab, SearchesTab, SettingsTab, TrackerTab

ICON = Path(__file__).with_name("icon.png")


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class RefreshWorker(QRunnable):
    """One refresh cycle on a background thread, with its own database connection."""

    def __init__(self, db_path: str):
        super().__init__()
        self.db_path = db_path
        self.signals = _Signals()

    def run(self) -> None:
        from ..alerts import build_adapters, run_cycle

        try:
            conn = connect(self.db_path)
            try:
                report = run_cycle(conn, build_adapters(conn))
            finally:
                conn.close()
        except Exception as e:  # report anything; never crash the app from the background
            self.signals.failed.emit(f"{type(e).__name__}: {e}")
            return
        self.signals.done.emit(report)


class MainWindow(QMainWindow):
    def __init__(self, db_path: str):
        super().__init__()
        self.db_path = db_path
        self.conn = connect(db_path)
        init_db(self.conn)
        self.cart: list[int] = json.loads(settings.get(self.conn, "cart.items", "[]"))
        self.refreshing = False
        self._quitting = False

        self.setWindowTitle("Flip Finder")
        self.setWindowIcon(QIcon(str(ICON)))
        self.resize(1400, 860)

        self.tabs = QTabWidget()
        self.feed = FeedTab(self)
        self.hot = HotTab(self)
        self.cart_tab = CartTab(self)
        self.deals = DealsTab(self)
        self.tracker = TrackerTab(self)
        self.searches = SearchesTab(self)
        self.importer = ImportTab(self)
        self.settings_tab = SettingsTab(self)
        for widget, label in ((self.feed, "Deals"), (self.hot, "Hot && cheap"), (self.cart_tab, "Cart"),
                              (self.deals, "Promotions"), (self.tracker, "Tracker"), (self.searches, "Searches"),
                              (self.importer, "Import"), (self.settings_tab, "Settings")):
            self.tabs.addTab(widget, label)
        self.tabs.currentChanged.connect(lambda _: self.tabs.currentWidget().refresh())
        self.setCentralWidget(self.tabs)

        self.tray: QSystemTrayIcon | None = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(QIcon(str(ICON)), self)
            self.tray.setToolTip("Flip Finder")
            menu = QMenu()
            for text, fn in (("Open Flip Finder", self.show_window), ("Search now", self.start_refresh),
                             ("Quit", self.quit)):
                act = QAction(text, menu)
                act.triggered.connect(fn)
                menu.addAction(act)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(
                lambda reason: self.show_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
            self.tray.messageClicked.connect(self.show_window)
            self.tray.show()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.start_refresh)
        self.schedule_refresh()
        self.refresh_all()
        if settings.get_ebay_credentials() and self.conn.execute(
                "SELECT 1 FROM saved_searches WHERE active = 1 LIMIT 1").fetchone():
            QTimer.singleShot(5_000, self.start_refresh)

    # -- helpers used by tabs --------------------------------------------------

    def status(self, text: str) -> None:
        self.statusBar().showMessage(text, 8_000)

    def save_cart(self) -> None:
        settings.put(self.conn, "cart.items", json.dumps(self.cart))

    def refresh_all(self) -> None:
        for i in range(self.tabs.count()):
            self.tabs.widget(i).refresh()

    def schedule_refresh(self) -> None:
        self.timer.start(settings.get_int(self.conn, "refresh.hours", 3) * 3_600_000)

    # -- refresh cycle ---------------------------------------------------------

    def start_refresh(self) -> None:
        if self.refreshing:
            self.status("A search is already running.")
            return
        if not settings.get_ebay_credentials():
            self.status("Add your eBay keys in Settings to search automatically. Imported listings still work.")
        self.refreshing = True
        self.status("Searching…")
        worker = RefreshWorker(self.db_path)
        worker.signals.done.connect(self._refresh_done)
        worker.signals.failed.connect(self._refresh_failed)
        QThreadPool.globalInstance().start(worker)

    def _refresh_done(self, report) -> None:
        self.refreshing = False
        msg = (f"Searched {report.searches_run}: {report.listings_seen} listings, {report.gone} probably sold, "
               f"{len(report.alerts)} new deal(s).")
        if report.errors:
            msg += " Problems: " + " | ".join(report.errors[:3])
        self.status(msg)
        self.refresh_all()
        if report.alerts and self.tray:
            if len(report.alerts) == 1:
                a = report.alerts[0]
                self.tray.showMessage(f"Deal: {a.search_name}",
                                      f"{a.title}\n{dollars(a.price_cents)}, profit about {dollars(a.profit_cents)}, "
                                      f"score {a.flip_score}", QIcon(str(ICON)), 15_000)
            else:
                best = max(report.alerts, key=lambda a: a.flip_score)
                self.tray.showMessage(f"{len(report.alerts)} new deals",
                                      f"Best: {best.title} ({dollars(best.price_cents)}, score {best.flip_score})",
                                      QIcon(str(ICON)), 15_000)

    def _refresh_failed(self, message: str) -> None:
        self.refreshing = False
        self.status(f"Search failed: {message}")

    # -- window and tray -------------------------------------------------------

    def show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit(self) -> None:
        self._quitting = True
        self.close()
        QApplication.quit()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if not self._quitting and self.tray and settings.get_int(self.conn, "ui.close_to_tray", 1) == 1:
            event.ignore()
            self.hide()
            if settings.get(self.conn, "ui.tray_hint_shown") != "1":
                self.tray.showMessage("Flip Finder is still running",
                                      "Searches and alerts continue in the background. Right-click the tray icon to quit.",
                                      QIcon(str(ICON)), 8_000)
                settings.put(self.conn, "ui.tray_hint_shown", "1")
            return
        if self.tray:
            self.tray.hide()
        QThreadPool.globalInstance().waitForDone(10_000)
        self.conn.close()
        event.accept()
        QApplication.quit()


def main(db_path: str | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Flip Finder")
    app.setOrganizationName("FlipFinder")
    app.setWindowIcon(QIcon(str(ICON)))
    app.setQuitOnLastWindowClosed(False)
    window = MainWindow(db_path or str(settings.default_db_path()))
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
