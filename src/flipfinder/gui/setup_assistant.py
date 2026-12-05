"""First-run setup: everything the app needs, in a few screens. Every step can be skipped and
changed later in Settings. Opens by itself the first time, and from Help → Setup assistant."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget, QWizard, QWizardPage,
)

from .. import quickstart, settings, updater, winsetup
from ..imports import parse_money
from .common import error, open_url

if TYPE_CHECKING:
    from .main import MainWindow

EBAY_KEYS_URL = "https://developer.ebay.com/my/keys"
OXYLABS_URL = "https://dashboard.oxylabs.io/"
PARALLEL_URL = "https://platform.parallel.ai/"
ANTHROPIC_URL = "https://platform.claude.com/"


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setOpenExternalLinks(True)
    return label


def _link_button(text: str, url: str) -> QPushButton:
    b = QPushButton(text)
    b.clicked.connect(lambda: open_url(url))
    return b


class _Welcome(QWizardPage):
    def __init__(self):
        super().__init__()
        self.setTitle("Welcome to Flip Finder")
        v = QVBoxLayout(self)
        v.addWidget(_note(
            "This sets up the whole app in about two minutes:"
            "<ol><li><b>You</b>: where you sell, your ZIP, shipping, and goals</li>"
            "<li><b>Deal searches</b>: pick from popular resale categories or type your own</li>"
            "<li><b>Accounts</b> (optional): eBay, Depop, and AI review</li>"
            "<li><b>Background</b>: start with Windows, search while closed, and updates</li></ol>"
            "Everything can be skipped and changed later in Settings. Press <b>Next</b> to start."))
        v.addStretch(1)


class _You(QWizardPage):
    def __init__(self, conn):
        super().__init__()
        self.conn = conn
        self.setTitle("About how you sell")
        self.setSubTitle("Used for profit math, shipping, and your weekly goal.")
        p = quickstart.load_profile(conn)
        form = QFormLayout(self)
        self.platform = QComboBox()
        for code, name in conn.execute("SELECT code, name FROM platforms WHERE code != 'local' ORDER BY id"):
            self.platform.addItem(name, code)
        self.platform.setCurrentIndex(max(0, self.platform.findData(p.platform)))
        self.zip = QLineEdit(p.zip_code, placeholderText="e.g. 43215")
        self.zip.setMaxLength(10)
        self.ship = QComboBox()
        self.ship.addItem("The buyer pays shipping", True)
        self.ship.addItem("I offer free shipping", False)
        self.ship.setCurrentIndex(0 if p.buyer_pays_shipping else 1)
        self.tax = QDoubleSpinBox(minimum=0, maximum=20, decimals=2, suffix=" %", value=p.purchase_tax_pct)
        self.goal = QSpinBox(minimum=1, maximum=500, suffix=" items a week", value=p.weekly_goal)
        form.addRow("I mostly sell on", self.platform)
        form.addRow("My ZIP code (ships from)", self.zip)
        form.addRow("Shipping", self.ship)
        form.addRow("Sales tax I pay when buying", self.tax)
        form.addRow("Listing goal", self.goal)
        form.addRow(_note("<span style='color:gray'>Buying for resale with a resale certificate? Set the tax to "
                          "0.</span>"))

    def validatePage(self) -> bool:  # noqa: N802 (Qt API)
        p = quickstart.load_profile(self.conn)
        p.platform = self.platform.currentData()
        p.zip_code = self.zip.text()
        p.buyer_pays_shipping = bool(self.ship.currentData())
        p.purchase_tax_pct = self.tax.value()
        p.weekly_goal = self.goal.value()
        try:
            quickstart.save_profile(self.conn, p)
        except ValueError as e:
            error(self, str(e))
            return False
        return True


class _Searches(QWizardPage):
    def __init__(self, conn):
        super().__init__()
        self.conn = conn
        self.setTitle("What should it look for?")
        self.setSubTitle("Each search runs every few hours and alerts you to underpriced listings. The cap is the "
                         "most you'd pay. Edit or delete them any time in the Searches tab.")
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        grid = QGridLayout(holder)
        have = quickstart.existing_queries(conn)
        fresh = not have
        self.boxes: list[tuple[QCheckBox, quickstart.Starter]] = []
        groups: dict[str, list[quickstart.Starter]] = {}
        for s in quickstart.STARTERS:
            groups.setdefault(s.group, []).append(s)
        col = 0
        for row_i, (group, items) in enumerate(groups.items()):
            box = QGroupBox(group)
            v = QVBoxLayout(box)
            for s in items:
                cb = QCheckBox(f"{s.name}  (up to ${s.max_price_cents // 100})")
                if s.query.lower() in have:
                    cb.setChecked(True)
                    cb.setEnabled(False)
                    cb.setText(cb.text() + " ✓ already saved")
                else:
                    cb.setChecked(fresh and s.query in quickstart.DEFAULT_PICKS)
                v.addWidget(cb)
                self.boxes.append((cb, s))
            grid.addWidget(box, row_i // 2, col)
            col = 1 - col
        scroll.setWidget(holder)
        outer.addWidget(scroll, 1)
        outer.addWidget(QLabel("Your own searches (one per line or separated by commas):"))
        self.custom = QPlainTextEdit(placeholderText="e.g. vintage starter jacket, filson tin cloth")
        self.custom.setFixedHeight(60)
        outer.addWidget(self.custom)
        row = QHBoxLayout()
        self.custom_max = QLineEdit(placeholderText="cap for your own, e.g. 40")
        self.custom_max.setFixedWidth(170)
        self.min_profit = QSpinBox(minimum=0, maximum=500, prefix="$", value=15)
        self.min_score = QSpinBox(minimum=0, maximum=100, value=60)
        row.addWidget(self.custom_max)
        row.addWidget(QLabel("Alert me when profit is at least"))
        row.addWidget(self.min_profit)
        row.addWidget(QLabel("and score at least"))
        row.addWidget(self.min_score)
        row.addStretch(1)
        outer.addLayout(row)
        self.added = 0

    def validatePage(self) -> bool:  # noqa: N802 (Qt API)
        picks = [s for cb, s in self.boxes if cb.isChecked() and cb.isEnabled()]
        cap = None
        if self.custom_max.text().strip():
            cap = parse_money(self.custom_max.text())
            if not cap or cap <= 0:
                error(self, "The cap should be a dollar amount, like 40.")
                return False
        self.added += quickstart.add_searches(
            self.conn, picks, quickstart.parse_custom(self.custom.toPlainText()),
            min_profit_cents=self.min_profit.value() * 100, min_score=self.min_score.value(), custom_max_cents=cap)
        for cb, s in self.boxes:
            if cb.isChecked():
                cb.setEnabled(False)
        self.custom.clear()
        return True


class _Accounts(QWizardPage):
    def __init__(self, conn):
        super().__init__()
        self.conn = conn
        self.setTitle("Connect your accounts (optional)")
        self.setSubTitle("Leave anything blank to skip it. Keys are saved in Windows Credential Manager, not in "
                         "the app's files.")
        v = QVBoxLayout(self)

        box = QGroupBox("eBay: needed to search eBay for deals (free)")
        form = QFormLayout(box)
        self.ebay_id = QLineEdit(placeholderText="App ID (Client ID)")
        self.ebay_secret = QLineEdit(placeholderText="Cert ID (Client Secret)", echoMode=QLineEdit.EchoMode.Password)
        if settings.get_ebay_credentials():
            self.ebay_id.setPlaceholderText("Saved (type to replace)")
            self.ebay_secret.setPlaceholderText("Saved (type to replace)")
        form.addRow("App ID", self.ebay_id)
        form.addRow("Cert ID", self.ebay_secret)
        form.addRow(_note("Sign in at developer.ebay.com, create a <b>Production</b> keyset, and copy the App ID "
                          "and Cert ID."), _link_button("Get eBay keys", EBAY_KEYS_URL))
        v.addWidget(box)

        box = QGroupBox("Depop: Oxylabs or Parallel (paid; Depop blocks apps otherwise)")
        form = QFormLayout(box)
        self.oxy_user = QLineEdit(placeholderText="Oxylabs Web Scraper API username")
        self.oxy_pass = QLineEdit(placeholderText="Oxylabs password", echoMode=QLineEdit.EchoMode.Password)
        self.parallel = QLineEdit(placeholderText="or a Parallel API key", echoMode=QLineEdit.EchoMode.Password)
        oxy = settings.get_oxylabs_credentials()
        if oxy:
            self.oxy_user.setText(oxy[0])
            self.oxy_pass.setPlaceholderText("Saved (type to replace)")
        if settings.get_parallel_key():
            self.parallel.setPlaceholderText("Saved (type to replace)")
        row = QHBoxLayout()
        row.addWidget(self.oxy_user)
        row.addWidget(self.oxy_pass)
        form.addRow("Oxylabs", row)
        form.addRow("Parallel", self.parallel)
        links = QHBoxLayout()
        links.addWidget(_link_button("Oxylabs dashboard", OXYLABS_URL))
        links.addWidget(_link_button("Parallel keys", PARALLEL_URL))
        links.addStretch(1)
        form.addRow(links)
        v.addWidget(box)

        box = QGroupBox("AI listing review: Claude (paid per review, a few cents)")
        form = QFormLayout(box)
        self.ai = QLineEdit(placeholderText="Anthropic API key, or leave blank if you ran `ant auth login`",
                            echoMode=QLineEdit.EchoMode.Password)
        if settings.get_anthropic_key():
            self.ai.setPlaceholderText("Saved (type to replace)")
        form.addRow("API key", self.ai)
        form.addRow(_link_button("Get an API key", ANTHROPIC_URL))
        v.addWidget(box)
        v.addStretch(1)
        self.saved: list[str] = []

    def validatePage(self) -> bool:  # noqa: N802 (Qt API)
        try:
            cid, secret = self.ebay_id.text().strip(), self.ebay_secret.text().strip()
            if bool(cid) != bool(secret):
                error(self, "eBay needs both the App ID and the Cert ID (or leave both blank).")
                return False
            if cid:
                settings.set_ebay_credentials(cid, secret)
                self.saved.append("eBay keys")
            user, pw = self.oxy_user.text().strip(), self.oxy_pass.text()
            if user and pw:
                settings.set_oxylabs_credentials(user, pw)
                self.saved.append("Oxylabs login")
            if self.parallel.text().strip():
                settings.set_parallel_key(self.parallel.text().strip())
                self.saved.append("Parallel key")
            if self.ai.text().strip():
                settings.set_anthropic_key(self.ai.text().strip())
                self.saved.append("Anthropic key")
        except Exception as e:  # credential store unavailable
            error(self, f"Couldn't save to Windows Credential Manager: {e}")
            return False
        for w in (self.ebay_id, self.ebay_secret, self.oxy_pass, self.parallel, self.ai):
            w.clear()
        return True


class _Background(QWizardPage):
    def __init__(self, conn):
        super().__init__()
        self.conn = conn
        self.setTitle("Running in the background")
        v = QVBoxLayout(self)
        ok = winsetup.available()
        self.startup = QCheckBox("Start Flip Finder when Windows starts (opens quietly in the tray)")
        self.startup.setChecked(winsetup.starts_with_windows() if ok else False)
        self.startup.setEnabled(ok)
        self.tray = QCheckBox("Closing the window keeps it running in the tray, so searches and alerts continue")
        self.tray.setChecked(settings.get_int(conn, "ui.close_to_tray", 1) == 1)
        row = QHBoxLayout()
        row.addWidget(QLabel("Search for deals every"))
        self.hours = QSpinBox(minimum=1, maximum=24, suffix=" hours", value=settings.get_int(conn, "refresh.hours", 3))
        row.addWidget(self.hours)
        row.addStretch(1)
        self.background = QCheckBox("Also search when Flip Finder is fully closed (Windows Task Scheduler)")
        self.background.setChecked(winsetup.background_search_on() if ok else False)
        self.background.setEnabled(ok)
        self.updates = QCheckBox("Check for updates automatically (you always choose whether to install)")
        self.updates.setChecked(updater.auto_check_on(conn))
        for w in (self.startup, self.tray):
            v.addWidget(w)
        v.addLayout(row)
        v.addWidget(self.background)
        v.addWidget(self.updates)
        if not ok:
            v.addWidget(_note("<span style='color:gray'>Start-with-Windows and closed-app searches are available "
                              "in the installed Windows app.</span>"))
        v.addStretch(1)
        self.problems: list[str] = []

    def validatePage(self) -> bool:  # noqa: N802 (Qt API)
        settings.put(self.conn, "ui.close_to_tray", int(self.tray.isChecked()))
        settings.put(self.conn, "refresh.hours", self.hours.value())
        settings.put(self.conn, "update.auto_check", int(self.updates.isChecked()))
        self.problems = []
        if winsetup.available():
            try:
                winsetup.set_start_with_windows(self.startup.isChecked())
            except OSError as e:
                self.problems.append(f"Start with Windows: {e}")
            problem = winsetup.set_background_search(self.background.isChecked(), self.hours.value())
            if problem:
                self.problems.append(f"Closed-app searches: {problem}")
        return True


class _Done(QWizardPage):
    def __init__(self, wizard: "SetupAssistant"):
        super().__init__()
        self.wiz = wizard
        self.setTitle("You're set up")
        v = QVBoxLayout(self)
        self.summary = _note("")
        v.addWidget(self.summary)
        self.search_now = QCheckBox("Run the first deal search now")
        v.addWidget(self.search_now)
        self.sell_now = QCheckBox("Then show me how to list my first item, step by step")
        v.addWidget(self.sell_now)
        v.addStretch(1)

    def initializePage(self) -> None:  # noqa: N802 (Qt API)
        w = self.wiz
        conn = w.conn
        searches = conn.execute("SELECT COUNT(*) FROM saved_searches WHERE active = 1").fetchone()[0]
        ebay = bool(settings.get_ebay_credentials())
        depop = settings.depop_client(conn) is not None
        lines = [f"✓ Profit math set for {conn.execute('SELECT name FROM platforms WHERE code = ?', (settings.get(conn, 'sell.platform', 'ebay'),)).fetchone()[0]}",
                 f"✓ {searches} deal search(es) saved" + (f" ({w.searches.added} new)" if w.searches.added else ""),
                 ("✓" if ebay else "–") + " eBay " + ("connected" if ebay else "not connected: searches need it "
                                                       "(Settings → eBay developer keys)"),
                 ("✓" if depop else "–") + " Depop " + ("connected" if depop else "not connected (optional)"),
                 ("✓" if w.accounts.saved and "Anthropic key" in w.accounts.saved else "–") + " AI review key"]
        lines += [f"⚠ {p}" for p in w.background.problems]
        self.summary.setText("<p>" + "<br>".join(lines) + "</p><p>Change any of this in <b>Settings</b>, or run "
                             "this again from <b>Help → Setup assistant</b>. Every tab has its own tips; the "
                             "<b>Today</b> tab tells you what to do each day.</p>")
        self.search_now.setChecked(ebay and searches > 0)
        self.search_now.setEnabled(ebay and searches > 0)
        has_items = conn.execute("SELECT 1 FROM purchases WHERE status = 'in_hand' LIMIT 1").fetchone()
        self.sell_now.setVisible(bool(has_items))


class SetupAssistant(QWizard):
    def __init__(self, app: "MainWindow"):
        super().__init__(app)
        self.app = app
        self.conn = app.conn
        self.setWindowTitle("Set up Flip Finder")
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.resize(820, 640)
        self.setOption(QWizard.WizardOption.NoBackButtonOnLastPage, True)
        self.setButtonText(QWizard.WizardButton.FinishButton, "Start using Flip Finder")
        self.setButtonText(QWizard.WizardButton.CancelButton, "Skip setup")
        self.welcome = _Welcome()
        self.you = _You(self.conn)
        self.searches = _Searches(self.conn)
        self.accounts = _Accounts(self.conn)
        self.background = _Background(self.conn)
        self.done_page = _Done(self)
        for page in (self.welcome, self.you, self.searches, self.accounts, self.background, self.done_page):
            self.addPage(page)

    def accept(self) -> None:
        quickstart.mark_done(self.conn)
        search, sell = self.done_page.search_now.isChecked(), self.done_page.sell_now.isChecked() and \
            self.done_page.sell_now.isVisible()
        super().accept()
        self.app.schedule_refresh()
        self.app.refresh_all()
        if search:
            self.app.start_refresh()
        if sell:
            self.app.sell.open_wizard()

    def reject(self) -> None:
        quickstart.mark_done(self.conn)   # don't pop up again; Help → Setup assistant reopens it
        super().reject()
        self.app.refresh_all()
