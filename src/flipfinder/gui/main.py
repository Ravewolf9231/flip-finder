"""Main window, system tray, notifications, and the background refresh timer."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QIcon, QKeySequence
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QPushButton, QSystemTrayIcon, QTabWidget

from .. import __version__, settings
from ..db import connect, init_db
from .common import dollars
from . import theme
from .sell_tab import CustomizeDialog, DepopResearchDialog, SellTab, TodayTab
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
                report = run_cycle(conn, build_adapters(conn), sold_source=settings.ebay_sold_client(conn))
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
        self.tabs.setDocumentMode(True)
        self.feed = FeedTab(self)
        self.hot = HotTab(self)
        self.cart_tab = CartTab(self)
        self.deals = DealsTab(self)
        self.tracker = TrackerTab(self)
        self.searches = SearchesTab(self)
        self.importer = ImportTab(self)
        self.sell = SellTab(self)
        self.today = TodayTab(self)
        self.settings_tab = SettingsTab(self)
        self.pages = {"today": self.today, "feed": self.feed, "hot": self.hot, "sell": self.sell,
                      "cart": self.cart_tab, "deals": self.deals, "tracker": self.tracker, "searches": self.searches,
                      "import": self.importer, "settings": self.settings_tab}
        self.prefs = theme.load(self.conn)
        self._laying_out = False
        self.layout_tabs()
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)
        self._build_menu()
        start = self.prefs.last_tab if self.prefs.start_tab == "last" else self.prefs.start_tab
        if start in self.pages and self.tabs.indexOf(self.pages[start]) >= 0:
            self.tabs.setCurrentWidget(self.pages[start])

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

        self.pending_update = None
        self.update_button = QPushButton("Update available")
        self.update_button.setProperty("primary", True)
        self.update_button.clicked.connect(self.offer_update)
        self.update_button.setVisible(False)
        self.menuBar().setCornerWidget(self.update_button, Qt.Corner.TopRightCorner)
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self._auto_update_check)
        self.update_timer.start(60 * 60 * 1000)   # hourly look at whether a check is due (every 12 h)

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

    # -- layout and look -------------------------------------------------------

    def layout_tabs(self) -> None:
        """Show the tabs the preferences ask for, in their order."""
        self._laying_out = True
        try:
            current = self.tabs.currentWidget()
            labels = dict(theme.TABS)
            self.tabs.clear()
            for key in self.prefs.visible_tabs():
                self.tabs.addTab(self.pages[key], labels[key])
            if current is not None and self.tabs.indexOf(current) >= 0:
                self.tabs.setCurrentWidget(current)
        finally:
            self._laying_out = False

    def apply_prefs(self, prefs: "theme.Prefs") -> None:
        self.prefs = prefs
        app = QApplication.instance()
        if app is not None:
            theme.apply(app, prefs)
        self.layout_tabs()
        if hasattr(self, "simple_action"):
            self.simple_action.setChecked(prefs.simple_mode)
            for act in self.theme_actions.actions():
                act.setChecked(act.data() == prefs.theme)

    def _tab_changed(self, _index: int) -> None:
        if self._laying_out:
            return
        widget = self.tabs.currentWidget()
        if widget is None:
            return
        widget.refresh()
        key = next((k for k, w in self.pages.items() if w is widget), None)
        if key:
            settings.put(self.conn, "ui.last_tab", key)

    def go(self, where: str, ref: int | None = None) -> None:
        """Jump to a tab (and an item in it). where: a tab key, or sell_listing."""
        if where == "sell_wizard" and ref is not None:
            from .wizard import SellWizard

            SellWizard(self, ref).exec()
            self.refresh_all()
            return
        key = "sell" if where in ("sell_listing", "sell_wizard") else where
        page = self.pages.get(key)
        if page is None:
            return
        if self.tabs.indexOf(page) < 0:  # hidden: show it for now
            self.tabs.addTab(page, dict(theme.TABS)[key])
        self.tabs.setCurrentWidget(page)
        if ref is not None:
            if where == "sell_listing":
                self.sell.focus_listing(ref)
            elif where == "sell":
                self.sell.focus_purchase(ref)
            elif where == "tracker":
                for r in range(self.tracker.table.rowCount()):
                    item = self.tracker.table.item(r, 0)
                    if item and item.data(Qt.ItemDataRole.UserRole) == ref:
                        self.tracker.table.selectRow(r)
                        break

    def _build_menu(self) -> None:
        bar = self.menuBar()
        view = bar.addMenu("&View")
        act = QAction("Customize look && layout…", self)
        act.setShortcut(QKeySequence("Ctrl+,"))
        act.triggered.connect(self.customize)
        view.addAction(act)
        self.simple_action = QAction("Simple mode", self, checkable=True)
        self.simple_action.setChecked(self.prefs.simple_mode)
        self.simple_action.toggled.connect(self._toggle_simple)
        view.addAction(self.simple_action)
        themes = view.addMenu("Theme")
        self.theme_actions = QActionGroup(self)
        for key, label in (("system", "Match Windows"), ("light", "Light"), ("dark", "Dark")):
            a = QAction(label, self, checkable=True)
            a.setData(key)
            a.setChecked(self.prefs.theme == key)
            a.triggered.connect(lambda _=False, k=key: self._set_theme(k))
            self.theme_actions.addAction(a)
            themes.addAction(a)
        view.addSeparator()
        for key, label in theme.TABS:
            a = QAction(f"Go to {label.replace('&&', '&')}", self)
            a.triggered.connect(lambda _=False, k=key: self.go(k))
            view.addAction(a)
        sell_menu = bar.addMenu("&Sell")
        for text, fn in (("Sell an item step by step…", lambda: self.sell.open_wizard()),
                         ("How to sell (guide)", self.show_guide)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            sell_menu.addAction(a)
        help_menu = bar.addMenu("&Help")
        for text, fn in (("Setup assistant…", self.setup_assistant), ("Why are there no deals?", self.why_no_deals),
                         ("How to sell (guide)", self.show_guide),
                         ("Check for updates…", self.check_updates), ("About Flip Finder", self.about)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            help_menu.addAction(a)
        tools = bar.addMenu("&Tools")
        for text, fn in (("Search for deals now", self.start_refresh), ("Find on Depop…", self.depop_research),
                         ("Sync eBay listing stats", self.sell.sync_ebay)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            tools.addAction(a)
        bar.removeAction(help_menu.menuAction())
        bar.addAction(help_menu.menuAction())

    # -- setup and updates --------------------------------------------------------

    def startup_tasks(self) -> None:
        """Run once the window is up: tidy old update files, first-run setup, and an update check."""
        from .. import quickstart, updater
        from .updates import offer_old_copy_removal

        try:
            updater.cleanup_downloads()
        except OSError:
            pass
        offer_old_copy_removal(self)
        if quickstart.needs_setup(self.conn):
            self.setup_assistant()
        QTimer.singleShot(8_000, self._auto_update_check)

    def setup_assistant(self) -> None:
        from .setup_assistant import SetupAssistant

        self.show_window()
        SetupAssistant(self).exec()

    def _auto_update_check(self) -> None:
        from .. import updater
        from .updates import check

        if updater.due_for_check(self.conn):
            check(self, manual=False)

    def fix(self, key: str) -> None:
        """Buttons on the Deals tab's "why no deals" box."""
        if key == "run":
            self.start_refresh()
        elif key == "setup":
            self.setup_assistant()
        elif key == "auto_comps":
            settings.put(self.conn, "comps.oxylabs_ebay", 1)
            self.status("Collecting eBay sold prices through Oxylabs…")
            self.start_refresh()
        else:
            self.go(key)

    def why_no_deals(self) -> None:
        from ..diagnose import deal_issues
        from .common import info

        issues = deal_issues(self.conn)
        if not issues:
            info(self, "Everything deals need is set up. If the Deals tab is still thin, add more searches or "
                       "raise their max prices.")
            return
        self.go("feed")

    def check_updates(self) -> None:
        from .updates import check

        self.status("Checking for updates…")
        check(self, manual=True)

    def set_pending_update(self, release) -> None:
        """A newer version you haven't installed: keep a button for it in the corner."""
        self.pending_update = release
        self.update_button.setVisible(release is not None)
        if release is not None:
            self.update_button.setText(f"Update to {release.version}")
            self.update_button.setToolTip("A new version is ready. Click to see what's new and install it.")

    def offer_update(self) -> None:
        from .updates import UpdateDialog

        if self.pending_update is None:
            self.check_updates()
            return
        UpdateDialog(self, self.pending_update).exec()

    def about(self) -> None:
        from .. import updater
        from .common import info

        where = "installed" if updater.is_installed() else ("unzipped copy" if updater.is_frozen() else "source")
        info(self, f"Flip Finder {__version__} ({where})\n\nData folder: {settings.data_dir()}\n"
                   f"Releases: {updater.RELEASES_PAGE}")

    def show_guide(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser, QVBoxLayout

        from ..guide import guide_html

        dlg = QDialog(self)
        dlg.setWindowTitle("How to sell")
        dlg.resize(760, 720)
        v = QVBoxLayout(dlg)
        view = QTextBrowser()
        view.setHtml(guide_html())
        v.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dlg.reject)
        start = buttons.addButton("Sell step by step", QDialogButtonBox.ButtonRole.AcceptRole)
        start.clicked.connect(lambda: (dlg.accept(), self.sell.open_wizard()))
        v.addWidget(buttons)
        dlg.exec()

    def customize(self) -> None:
        CustomizeDialog(self).exec()
        self.prefs = theme.load(self.conn)
        self.apply_prefs(self.prefs)
        self.refresh_all()

    def _toggle_simple(self, on: bool) -> None:
        if on == self.prefs.simple_mode:
            return
        self.prefs.simple_mode = on
        theme.save(self.conn, self.prefs)
        self.apply_prefs(self.prefs)

    def _set_theme(self, key: str) -> None:
        self.prefs.theme = key
        theme.save(self.conn, self.prefs)
        self.apply_prefs(self.prefs)

    def depop_research(self) -> None:
        DepopResearchDialog(self).exec()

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
        if report.comps_added:
            msg += f" Added {report.comps_added} eBay sold price(s)."
        if report.errors:
            msg += " Problems: see the Deals tab."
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


SERVER_NAME = "FlipFinder-single-instance"


def _already_running() -> bool:
    """If Flip Finder is already open, ask it to show its window and return True."""
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if sock.waitForConnected(500):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        return True
    return False


def main(db_path: str | None = None, argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Flip Finder")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("FlipFinder")
    app.setWindowIcon(QIcon(str(ICON)))
    app.setQuitOnLastWindowClosed(False)
    if _already_running():
        return 0
    server = QLocalServer()
    QLocalServer.removeServer(SERVER_NAME)   # clear a stale name left by a crash
    server.listen(SERVER_NAME)
    window = MainWindow(db_path or str(settings.default_db_path()))
    theme.apply(app, window.prefs)

    def wake() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.readyRead.connect(conn.readAll)
            conn.disconnected.connect(conn.deleteLater)
        window.show_window()

    server.newConnection.connect(wake)
    if "--tray" in argv and window.tray is not None:
        pass   # started with Windows: stay in the tray until clicked
    else:
        window.show()
    QTimer.singleShot(0, window.startup_tasks)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
