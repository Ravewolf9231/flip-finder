"""Sell tab (drafts, listing coach, live listings), Today tab, Customize dialog, and Depop research."""

from __future__ import annotations

import html
from datetime import date
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from .. import coach, daily, selling, settings
from ..fees import FeeScheduleError
from ..imports import parse_money
from ..sources.base import SourceError
from ..tracker import add_photo
from . import theme
from .common import DataTable, ask, button_row, dollars, error, info, open_url

if TYPE_CHECKING:
    from .main import MainWindow

LEVEL_STYLE = {"fix": ("FIX", "#c8393b"), "improve": ("IMPROVE", "#c27c0e"), "good": ("GOOD", "#1e8e5a"),
               "info": ("TIP", "#5b6470")}
AREA_ORDER = ("Title", "Price", "Photos", "Description", "Shipping", "Platform", "Timing", "Attention")
MEASURE_INPUTS = (("pit_to_pit", "Pit to pit"), ("length", "Length"), ("sleeve", "Sleeve"), ("waist", "Waist"),
                  ("inseam", "Inseam"))


def _score_color(score: int) -> str:
    return "#1e8e5a" if score >= 80 else "#c27c0e" if score >= 55 else "#c8393b"


def tips_html(tips: list[coach.Tip], *, header: str = "") -> str:
    by_area: dict[str, list[coach.Tip]] = {}
    for t in tips:
        by_area.setdefault(t.area, []).append(t)
    rank = {"fix": 0, "improve": 1, "info": 2, "good": 3}
    parts = [header]
    for area in sorted(by_area, key=lambda a: AREA_ORDER.index(a) if a in AREA_ORDER else 99):
        parts.append(f"<h3 style='margin:10px 0 4px 0'>{html.escape(area)}</h3>")
        for t in sorted(by_area[area], key=lambda t: rank[t.level]):
            label, color = LEVEL_STYLE[t.level]
            parts.append(
                f"<p style='margin:3px 0'><span style='color:white;background:{color};font-size:small'>&nbsp;{label}"
                f"&nbsp;</span> {html.escape(t.text)} <span style='color:#8a8d93;font-size:small'>"
                f"· {html.escape(t.source)}</span></p>")
    return "".join(parts)


def steps_html(conn, d: selling.Draft) -> str:
    """The draft's progress through the selling steps, as a checklist."""
    from .. import guide

    rows = []
    for i, st in enumerate(guide.progress(conn, d), 1):
        mark, color = ("✓", "#1e8e5a") if st.done else (("○", "#c27c0e") if st.required else ("◌", "#8a8d93"))
        rows.append(f"<p style='margin:4px 0'><span style='color:{color};font-size:14pt'>{mark}</span> "
                    f"<b>{i}. {html.escape(st.title)}</b><br><span style='color:gray'>&nbsp;&nbsp;&nbsp;&nbsp;"
                    f"{html.escape(st.note)}</span></p>")
    ready = guide.ready_to_post(guide.progress(conn, d))
    head = ("<p style='color:#1e8e5a'><b>Ready to post.</b> Use Publish to eBay or Copy &amp; open site.</p>"
            if ready else "<p><b>Steps to sell this item.</b> Sell step by step walks you through the open ones.</p>")
    return head + "".join(rows)


def ship_steps_dialog(parent, title: str, platform_name: str) -> None:
    from .. import guide

    dlg = QDialog(parent)
    dlg.setWindowTitle("Sold! Here's how to ship it")
    dlg.resize(620, 480)
    v = QVBoxLayout(dlg)
    view = QTextBrowser()
    view.setHtml(f"<h3>{html.escape(title)} sold on {html.escape(platform_name)}</h3><ol>"
                 + "".join(f"<li style='margin-bottom:6px'>{html.escape(x)}</li>" for x in guide.WHEN_IT_SELLS[1:])
                 + "</ol>")
    v.addWidget(view)
    ok = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
    ok.accepted.connect(dlg.accept)
    v.addWidget(ok)
    dlg.exec()


class _WorkerSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Worker(QRunnable):
    """Run a slow call (AI review, eBay publish) off the UI thread."""

    def __init__(self, fn: Callable[[], object]):
        super().__init__()
        self.fn = fn
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as e:  # shown to the user
            self.signals.failed.emit(str(e) or type(e).__name__)
            return
        self.signals.done.emit(result)


# ---------------------------------------------------------------------------
# Sell
# ---------------------------------------------------------------------------

class SellTab(QWidget):
    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.draft: selling.Draft | None = None
        self._loading = False
        self._last_review: coach.Review | None = None
        self.review_timer = QTimer(self, singleShot=True, interval=700)
        self.review_timer.timeout.connect(self.run_review)

        split = QSplitter(Qt.Orientation.Horizontal)
        layout = QVBoxLayout(self)
        layout.addWidget(split)

        # -- left: inventory and live listings
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.start_steps = QPushButton("Sell step by step…")
        self.start_steps.setProperty("primary", True)
        self.start_steps.setMinimumHeight(40)
        self.start_steps.setToolTip("Walks you through photos, details, measurements, price, words, where to sell, "
                                    "and posting, one screen at a time.")
        self.start_steps.clicked.connect(self.open_wizard)
        lv.addWidget(self.start_steps)
        lv.addWidget(QLabel("<b>Ready to list</b> (in hand, not listed anywhere). Double-click to sell step by step."))
        self.inventory = DataTable(["Item", "Photos", "Draft", "Days"], stretch=0)
        self.inventory.itemSelectionChanged.connect(self.pick_item)
        self.inventory.doubleClicked.connect(lambda *_: self.open_wizard())
        lv.addWidget(self.inventory, 2)
        row, _ = button_row(("Add photos…", self.add_photos), ("Set photo type…", self.set_photo_kind),
                            ("How to sell", lambda: self.app.show_guide()))
        lv.addLayout(row)
        lv.addWidget(QLabel("<b>Live listings</b>"))
        self.live = DataTable(["Item", "Where", "Price", "Days", "Views", "Likes", "Health"], stretch=0)
        self.live.itemSelectionChanged.connect(self.pick_listing)
        lv.addWidget(self.live, 2)
        row, _ = button_row(("Update stats…", self.update_stats), ("Change price…", self.change_price),
                            ("Open", self.open_listing))
        lv.addLayout(row)
        row, _ = button_row(("Sync eBay stats", self.sync_ebay), ("End listing", self.end_listing),
                            ("Record sale…", self.record_sale))
        lv.addLayout(row)
        split.addWidget(left)

        # -- middle: the draft editor
        mid = QWidget()
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(0, 0, 0, 0)
        self.editor_title = QLabel("<b>Select an item to start a listing</b>")
        mv.addWidget(self.editor_title)
        scroll = QScrollArea(widgetResizable=True)
        form_host = QWidget()
        form = QFormLayout(form_host)
        self.platform = QComboBox()
        for code, name in self._platforms():
            self.platform.addItem(name, code)
        self.platform.currentIndexChanged.connect(self.switch_platform)
        form.addRow("Sell on", self.platform)
        self.title = QLineEdit()
        self.title_count = QLabel()
        use_title = QPushButton("Use suggested")
        use_title.clicked.connect(self.use_suggested_title)
        t_row = QHBoxLayout()
        t_row.addWidget(self.title, 1)
        t_row.addWidget(self.title_count)
        t_row.addWidget(use_title)
        form.addRow("Title", t_row)
        self.suggested_title = QLabel()
        self.suggested_title.setWordWrap(True)
        self.suggested_title.setStyleSheet("color: gray")
        form.addRow("", self.suggested_title)
        self.price = QLineEdit(placeholderText="0.00")
        use_price = QPushButton("Use suggested")
        use_price.clicked.connect(self.use_suggested_price)
        p_row = QHBoxLayout()
        p_row.addWidget(self.price, 1)
        p_row.addWidget(use_price)
        form.addRow("Price ($)", p_row)
        self.bands = QLabel()
        self.bands.setStyleSheet("color: gray")
        form.addRow("", self.bands)
        self.offers = QCheckBox("Accept offers")
        self.free_ship = QCheckBox("Free shipping (I pay the label)")
        o_row = QHBoxLayout()
        o_row.addWidget(self.offers)
        o_row.addWidget(self.free_ship)
        o_row.addStretch(1)
        form.addRow("", o_row)
        self.brand, self.size, self.color, self.item_type = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        self.department = QComboBox()
        for d in ("", "Men", "Women", "Unisex", "Kids"):
            self.department.addItem(d, d or None)
        self.condition = QComboBox()
        for key, label in selling.CONDITION_LABELS.items():
            self.condition.addItem(label, key)
        grid = QGridLayout()
        for i, (label, w) in enumerate((("Brand", self.brand), ("Size", self.size), ("Color", self.color),
                                        ("Item type", self.item_type), ("Department", self.department),
                                        ("Condition", self.condition))):
            grid.addWidget(QLabel(label), i // 2, (i % 2) * 2)
            grid.addWidget(w, i // 2, (i % 2) * 2 + 1)
        form.addRow(grid)
        self.measures: dict[str, QLineEdit] = {}
        m_row = QHBoxLayout()
        for key, label in MEASURE_INPUTS:
            w = QLineEdit(placeholderText=label)
            w.setToolTip(f"{label}, e.g. 22 in")
            self.measures[key] = w
            m_row.addWidget(w)
        form.addRow("Measurements", m_row)
        self.description = QPlainTextEdit()
        self.description.setMinimumHeight(170)
        self.desc_count = QLabel()
        regen = QPushButton("Rebuild from details")
        regen.clicked.connect(self.rebuild_description)
        d_col = QVBoxLayout()
        d_col.addWidget(self.description)
        d_row = QHBoxLayout()
        d_row.addWidget(self.desc_count)
        d_row.addStretch(1)
        d_row.addWidget(regen)
        d_col.addLayout(d_row)
        form.addRow("Description", d_col)
        self.photos = QListWidget()
        self.photos.setViewMode(QListWidget.ViewMode.IconMode)
        self.photos.setIconSize(QSize(96, 96))
        self.photos.setMovement(QListWidget.Movement.Snap)
        self.photos.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.photos.setFixedHeight(140)
        self.photos.setToolTip("Drag to reorder. The first photo is the cover. Uncheck to leave a photo out.")
        self.photos.model().rowsMoved.connect(lambda *_: self.schedule_review())
        self.photos.itemChanged.connect(lambda *_: self.schedule_review())
        form.addRow("Photos", self.photos)
        self.category = QLineEdit(placeholderText="eBay category id")
        suggest_cat = QPushButton("Suggest…")
        suggest_cat.clicked.connect(self.suggest_category)
        c_row = QHBoxLayout()
        c_row.addWidget(self.category, 1)
        c_row.addWidget(suggest_cat)
        self.category_row_label = QLabel("eBay category")
        form.addRow(self.category_row_label, c_row)
        self.cat_host = c_row
        scroll.setWidget(form_host)
        mv.addWidget(scroll, 1)
        row, self.draft_buttons = button_row(
            ("Save draft", self.save), ("Copy && open site", self.copy_and_open), ("Publish to eBay", self.publish_ebay),
            ("Mark listed…", self.mark_listed), ("AI opinion", self.ai_opinion))
        self.draft_buttons["Publish to eBay"].setProperty("primary", True)
        mv.addLayout(row)
        split.addWidget(mid)

        # -- right: the coach
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.score = QLabel()
        self.score.setTextFormat(Qt.TextFormat.RichText)
        rv.addWidget(self.score)
        self.coach_tabs = QTabWidget()
        self.steps_view = QTextBrowser()
        self.coach_tabs.addTab(self.steps_view, "Steps")
        self.tips = QTextBrowser()
        self.tips.setOpenExternalLinks(True)
        self.coach_tabs.addTab(self.tips, "Tips")
        self.where = DataTable(["Platform", "You'd get", "Fees", "Label", "Sold there", "Median there",
                                "Your sales", "Your avg days", "Note"])
        self.coach_tabs.addTab(self.where, "Where to sell")
        self.ai_view = QTextBrowser()
        self.coach_tabs.addTab(self.ai_view, "AI opinion")
        rv.addWidget(self.coach_tabs, 1)
        split.addWidget(right)
        split.setSizes([470, 520, 440])

        for w in (self.title, self.price, self.brand, self.size, self.color, self.item_type, *self.measures.values()):
            w.textChanged.connect(self.schedule_review)
        self.description.textChanged.connect(self.schedule_review)
        for w in (self.offers, self.free_ship):
            w.toggled.connect(self.schedule_review)
        for w in (self.department, self.condition):
            w.currentIndexChanged.connect(self.schedule_review)
        self._set_editor_enabled(False)

    def _platforms(self) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self.app.conn.execute("SELECT code, name FROM platforms ORDER BY id")]

    # -- lists -----------------------------------------------------------------

    def refresh(self) -> None:
        conn = self.app.conn
        inv = selling.unlisted_inventory(conn)
        today = date.today().isoformat()
        from ..timeutil import days_between

        self.inventory.set_rows((r["id"], [
            r["title"], (str(r["photo_count"]), r["photo_count"]),
            "yes" if r["draft_count"] else "", (str(int(days_between(r["purchased_at"][:10], today))),
                                               int(days_between(r["purchased_at"][:10], today))),
        ]) for r in inv)
        rows = []
        for l in selling.active_listings(conn):
            s = l.stats
            health = coach.listing_health(conn, l)
            rows.append((l.id, [
                l.title, l.platform_name, (dollars(l.price_cents), l.price_cents),
                (str(l.days_listed), l.days_listed),
                ("" if not s or s.views is None else str(s.views), s.views if s else None),
                ("" if not s or s.likes is None else str(s.likes), s.likes if s else None),
                health.status,
            ]))
        self.live.set_rows(rows)

    def focus_purchase(self, purchase_id: int) -> None:
        self._select(self.inventory, purchase_id)

    def focus_listing(self, listing_id: int) -> None:
        self._select(self.live, listing_id)

    @staticmethod
    def _select(table: DataTable, row_id) -> None:
        for r in range(table.rowCount()):
            item = table.item(r, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == row_id:
                table.selectRow(r)
                table.scrollToItem(item)
                return

    # -- draft editor ------------------------------------------------------------

    def _set_editor_enabled(self, on: bool) -> None:
        for name in ("Save draft", "Copy && open site", "Publish to eBay", "Mark listed…", "AI opinion"):
            self.draft_buttons[name].setEnabled(on)

    def pick_item(self) -> None:
        pid = self.inventory.selected_id()
        if pid is None:
            return
        self.live.clearSelection()
        code = settings.get(self.app.conn, "sell.platform", "ebay")
        existing = selling.drafts_for(self.app.conn, pid)
        if existing:
            code = existing[0].platform
        self._open_draft(pid, code)

    def _open_draft(self, purchase_id: int, platform: str) -> None:
        try:
            self.draft = selling.new_draft(self.app.conn, purchase_id, platform)
        except Exception as e:
            error(self, f"Couldn't start a draft: {e}")
            return
        self._load_into_form(self.draft)
        self._set_editor_enabled(True)
        self.run_review()

    def switch_platform(self) -> None:
        if self._loading or self.draft is None:
            return
        self.save(quiet=True)
        self._open_draft(self.draft.purchase_id, self.platform.currentData())

    def _load_into_form(self, d: selling.Draft) -> None:
        self._loading = True
        try:
            title = self.app.conn.execute("SELECT title FROM purchases WHERE id = ?", (d.purchase_id,)).fetchone()[0]
            state = "saved draft" if d.id else "new draft, not saved yet"
            self.editor_title.setText(f"<b>{html.escape(title)}</b> <span style='color:gray'>({state})</span>")
            self.platform.setCurrentIndex(max(0, self.platform.findData(d.platform)))
            self.title.setText(d.title)
            self.price.setText("" if d.price_cents is None else f"{d.price_cents / 100:.2f}")
            self.offers.setChecked(d.accepts_offers)
            self.free_ship.setChecked(d.free_shipping)
            self.brand.setText(d.brand or "")
            self.size.setText(d.size or "")
            self.color.setText(d.color or "")
            self.item_type.setText(d.item_type or "")
            self.department.setCurrentIndex(max(0, self.department.findData(d.department)))
            self.condition.setCurrentIndex(max(0, self.condition.findData(d.condition or "good")))
            for key, w in self.measures.items():
                w.setText(d.measurements.get(key, ""))
            self.description.setPlainText(d.description)
            self.category.setText(d.ebay_category_id or "")
            ebay = d.platform == "ebay"
            self.category.setEnabled(ebay)
            self.draft_buttons["Publish to eBay"].setVisible(ebay)
            self._load_photos(d)
        finally:
            self._loading = False
        self._update_counts()

    def _load_photos(self, d: selling.Draft) -> None:
        self.photos.clear()
        chosen = set(d.photo_ids)
        all_photos = selling.photos(self.app.conn, d.purchase_id)
        ordered = selling.draft_photos(self.app.conn, d) + [p for p in all_photos if d.photo_ids and p.id not in chosen]
        for p in ordered:
            item = QListWidgetItem(QIcon(QPixmap(str(p.path)).scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio,
                                                                     Qt.TransformationMode.SmoothTransformation)),
                                   p.kind)
            item.setData(Qt.ItemDataRole.UserRole, p.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if (not d.photo_ids or p.id in chosen) else Qt.CheckState.Unchecked)
            item.setToolTip(p.path.name)
            self.photos.addItem(item)

    def _form_to_draft(self) -> selling.Draft | None:
        d = self.draft
        if d is None:
            return None
        d.platform = self.platform.currentData()
        d.title = self.title.text().strip()
        d.price_cents = parse_money(self.price.text()) if self.price.text().strip() else None
        d.accepts_offers = self.offers.isChecked()
        d.free_shipping = self.free_ship.isChecked()
        d.brand = self.brand.text().strip() or None
        d.size = self.size.text().strip() or None
        d.color = self.color.text().strip() or None
        d.item_type = self.item_type.text().strip().lower() or None
        d.department = self.department.currentData()
        d.condition = self.condition.currentData()
        d.measurements = {k: w.text().strip() for k, w in self.measures.items() if w.text().strip()}
        d.description = self.description.toPlainText()
        d.ebay_category_id = self.category.text().strip() or None
        d.photo_ids = [self.photos.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.photos.count())
                       if self.photos.item(i).checkState() == Qt.CheckState.Checked]
        return d

    def _update_counts(self) -> None:
        d = self.draft
        limit = d.rules.title_max if d else None
        n = len(self.title.text())
        over = limit is not None and n > limit
        self.title_count.setText(f"<span style='color:{'#c8393b' if over else 'gray'}'>{n}"
                                 + (f"/{limit}" if limit else "") + "</span>")
        dl = d.rules.description_max if d else None
        m = len(self.description.toPlainText())
        self.desc_count.setText(f"{m}" + (f"/{dl} characters" if dl else " characters"))

    def schedule_review(self, *_) -> None:
        if self._loading or self.draft is None:
            return
        self._update_counts()
        self.review_timer.start()

    def run_review(self) -> None:
        d = self._form_to_draft()
        if d is None:
            return
        try:
            r = coach.review(self.app.conn, d)
        except Exception as e:
            self.tips.setHtml(f"<p>Couldn't review the draft: {html.escape(str(e))}</p>")
            return
        self._last_review = r
        self.steps_view.setHtml(steps_html(self.app.conn, d))
        color = _score_color(r.score)
        self.score.setText(f"<span style='font-size:28pt;color:{color}'><b>{r.score}</b></span>"
                           f"<span style='color:gray'> / 100 listing score</span>")
        self.tips.setHtml(tips_html(r.tips) if settings.get_int(self.app.conn, "ui.show_tips", 1) else
                          tips_html([t for t in r.tips if t.level in ("fix", "improve")]))
        self.suggested_title.setText(f"Suggested: {r.suggested_title}" if r.suggested_title and
                                     r.suggested_title != d.title else "")
        if r.bands:
            b = r.bands
            self.bands.setText(f"Sold: quick {dollars(b.quick_cents)} · typical {dollars(b.market_cents)} · "
                               f"top {dollars(b.stretch_cents)} ({b.count} sales)"
                               + (f" · suggested list {dollars(r.suggested_price_cents)}" if r.suggested_price_cents else ""))
        else:
            self.bands.setText(f"{len(r.market.comps)} matching sale(s) on file: add comps for price guidance.")
        self.where.set_rows((o.platform, [
            o.name, (dollars(o.payout_cents) if o.payout_cents is not None else "?", o.payout_cents),
            (dollars(o.fees_cents), o.fees_cents), (dollars(o.label_cents), o.label_cents),
            (str(o.comp_count), o.comp_count), (dollars(o.comp_median_cents), o.comp_median_cents),
            (str(o.your_sales), o.your_sales),
            ("" if o.your_avg_days is None else f"{o.your_avg_days:.0f}", o.your_avg_days), o.note,
        ]) for o in r.platforms)

    def open_wizard(self) -> None:
        from .wizard import SellWizard

        pid = self.draft.purchase_id if self.draft else self.inventory.selected_id()
        if pid is None:
            rows = [r for r in selling.unlisted_inventory(self.app.conn) if r["status"] == "in_hand"]
            if not rows:
                info(self, "Nothing waiting to be listed. Add what you bought with Tracker → Add purchase (or the "
                     "Today tab), then come back here.")
                return
            pid = rows[0]["id"]
        if self.draft:
            self.save(quiet=True)
        platform = self.draft.platform if self.draft and self.draft.purchase_id == pid else None
        SellWizard(self.app, pid, platform).exec()
        self._clear_editor("<b>Select an item to edit its listing here</b>, or use Sell step by step.")
        self.refresh()

    def use_suggested_title(self) -> None:
        if self._last_review and self._last_review.suggested_title:
            self.title.setText(self._last_review.suggested_title)

    def use_suggested_price(self) -> None:
        if self._last_review and self._last_review.suggested_price_cents:
            self.price.setText(f"{self._last_review.suggested_price_cents / 100:.2f}")
        else:
            info(self, "Not enough sold comps for a suggestion yet. Add some in Import → Sold prices.")

    def rebuild_description(self) -> None:
        d = self._form_to_draft()
        if d:
            self.description.setPlainText(coach.suggest_description(d))

    def save(self, quiet: bool = False) -> int | None:
        d = self._form_to_draft()
        if d is None:
            return None
        try:
            draft_id = selling.save_draft(self.app.conn, d)
        except ValueError as e:
            error(self, str(e))
            return None
        if not quiet:
            self.app.status("Draft saved.")
            self._load_into_form(d)
            self.refresh()
        return draft_id

    # -- photos -------------------------------------------------------------------

    def _purchase_id(self) -> int | None:
        pid = self.draft.purchase_id if self.draft else self.inventory.selected_id()
        if pid is None:
            info(self, "Select an item first.")
        return pid

    def add_photos(self) -> None:
        pid = self._purchase_id()
        if pid is None:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Choose photos", "", "Images (*.jpg *.jpeg *.png *.webp)")
        for f in files:
            add_photo(self.app.conn, pid, f)
        if files and self.draft:
            if self.draft.photo_ids:
                self.draft.photo_ids += [p.id for p in selling.photos(self.app.conn, pid)
                                         if p.id not in self.draft.photo_ids]
            self._load_photos(self.draft)
            self.run_review()
        self.refresh()

    def set_photo_kind(self) -> None:
        items = self.photos.selectedItems()
        if not items:
            info(self, "Click a photo in the draft first.")
            return
        v = ask(self, "Photo type", [("kind", "This photo shows", "choice", items[0].text(),
                                      [(k, k.capitalize()) for k in selling.PHOTO_KINDS])])
        if v:
            for item in items:
                selling.set_photo_kind(self.app.conn, item.data(Qt.ItemDataRole.UserRole), v["kind"])
                item.setText(v["kind"])
            self.run_review()

    # -- listing --------------------------------------------------------------------

    def copy_and_open(self) -> None:
        draft_id = self.save(quiet=True)
        if draft_id is None:
            return
        d = selling.get_draft(self.app.conn, draft_id)
        QGuiApplication.clipboard().setText(selling.listing_text(d))
        url = d.rules.sell_url
        if url:
            open_url(url)
        info(self, "The listing text is on your clipboard. Paste it into the form"
             + (" that just opened" if url else "") + ", add the photos from the item's photo folder "
             "(Tracker → Open photo folder), post it, then press Mark listed and paste the link.")

    def mark_listed(self) -> None:
        draft_id = self.save(quiet=True)
        if draft_id is None:
            return
        v = ask(self, "Mark as listed", [("url", "Listing link", "text", None), ("date", "Date", "date", None)])
        if v is None:
            return
        try:
            selling.mark_listed(self.app.conn, draft_id, url=v["url"], listed_at=v["date"])
        except ValueError as e:
            error(self, str(e))
            return
        self._after_listed()

    def _clear_editor(self, heading: str) -> None:
        self.review_timer.stop()
        self.draft = None
        self._loading = True
        try:
            for w in (self.title, self.price, self.brand, self.size, self.color, self.item_type, self.category,
                      *self.measures.values()):
                w.clear()
            self.description.clear()
            self.photos.clear()
            self.suggested_title.clear()
            self.bands.clear()
        finally:
            self._loading = False
        self._set_editor_enabled(False)
        self.title_count.clear()
        self.desc_count.clear()
        self.editor_title.setText(heading)

    def _after_listed(self) -> None:
        self._clear_editor("<b>Listed.</b> Pick the next item.")
        self.app.refresh_all()

    def publish_ebay(self) -> None:
        draft_id = self.save(quiet=True)
        if draft_id is None:
            return
        try:
            seller = selling.ebay_seller(self.app.conn)
        except SourceError as e:
            error(self, str(e))
            return
        self.app.status("Publishing to eBay…")
        self.draft_buttons["Publish to eBay"].setEnabled(False)
        worker = Worker(lambda: self._publish_in_thread(draft_id, seller))
        worker.signals.done.connect(lambda _: (self.app.status("Listed on eBay."), self._after_listed()))
        worker.signals.failed.connect(lambda msg: (self.draft_buttons["Publish to eBay"].setEnabled(True),
                                                   error(self, f"eBay didn't publish it: {msg}")))
        QThreadPool.globalInstance().start(worker)

    def _publish_in_thread(self, draft_id: int, seller):
        from ..db import connect

        conn = connect(self.app.db_path)
        try:
            return selling.publish_ebay(conn, draft_id, seller)
        finally:
            conn.close()

    def suggest_category(self) -> None:
        if not self.title.text().strip():
            info(self, "Write a title first.")
            return
        try:
            cats = selling.ebay_seller(self.app.conn).suggest_categories(self.title.text())
        except SourceError as e:
            error(self, str(e))
            return
        if not cats:
            info(self, "eBay had no suggestions for this title.")
            return
        v = ask(self, "eBay category", [("cat", "Category", "choice", cats[0][0], [(c, f"{n} ({c})") for c, n in cats])])
        if v:
            self.category.setText(v["cat"])

    def ai_opinion(self) -> None:
        from .. import ai

        d = self._form_to_draft()
        if d is None:
            return
        if not ai.is_configured():
            info(self, "AI opinions use Claude and cost a few cents each. Set it up once: run `ant auth login` on "
                 "this computer, or paste an Anthropic API key in Settings → AI listing review.")
            return
        review = self._last_review
        paths = [p.path for p in selling.draft_photos(self.app.conn, d)]
        self.coach_tabs.setCurrentWidget(self.ai_view)
        self.ai_view.setHtml("<p>Asking Claude for an opinion… this takes 20 to 60 seconds.</p>")
        self.draft_buttons["AI opinion"].setEnabled(False)
        worker = Worker(lambda: ai.get_opinion(d, review, paths))
        worker.signals.done.connect(self._show_opinion)
        worker.signals.failed.connect(lambda msg: (self.draft_buttons["AI opinion"].setEnabled(True),
                                                   self.ai_view.setHtml(f"<p>{html.escape(msg)}</p>")))
        QThreadPool.globalInstance().start(worker)

    def _show_opinion(self, op) -> None:
        self.draft_buttons["AI opinion"].setEnabled(True)
        self._opinion = op

        def items(xs: list[str]) -> str:
            return "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in xs) + "</ul>" if xs else "<p>None.</p>"

        titles = "".join(f"<li>{html.escape(t)} <a href='title:{i}'>use</a></li>" for i, t in enumerate(op.title_options))
        self.ai_view.setOpenLinks(False)
        try:
            self.ai_view.anchorClicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        self.ai_view.anchorClicked.connect(self._use_from_opinion)
        self.ai_view.setHtml(
            f"<p><b>Attention score: {op.attention_score}/100</b></p><p>{html.escape(op.overall)}</p>"
            f"<h3>Titles</h3><ul>{titles}</ul><h3>Price</h3><p>{html.escape(op.price_opinion)}</p>"
            f"<h3>Photos</h3>{items(op.photo_feedback)}<h3>Getting attention</h3>{items(op.attention_tips)}"
            f"<h3>Buyers will ask</h3>{items(op.buyer_questions)}"
            f"<h3>Suggested description</h3><p><a href='desc:'>Use this description</a></p>"
            f"<pre style='white-space:pre-wrap'>{html.escape(op.description)}</pre>"
            f"<p style='color:gray;font-size:small'>From Claude ({html.escape(op.served_by)}). An opinion, not data: "
            "check it against your comps.</p>")

    def _use_from_opinion(self, url) -> None:
        text = url.toString()
        op = getattr(self, "_opinion", None)
        if op is None:
            return
        if text.startswith("title:"):
            self.title.setText(op.title_options[int(text.split(":", 1)[1])])
        elif text.startswith("desc:"):
            self.description.setPlainText(op.description)

    # -- live listings ---------------------------------------------------------------

    def _listing(self) -> selling.ActiveListing | None:
        lid = self.live.selected_id() if self.live.selected_ids() else None
        if lid is None:
            info(self, "Select a live listing first.")
            return None
        return next((l for l in selling.active_listings(self.app.conn) if l.id == lid), None)

    def pick_listing(self) -> None:
        if not self.live.selected_ids():
            return
        lid = self.live.selected_id()
        l = next((x for x in selling.active_listings(self.app.conn) if x.id == lid), None)
        if l is None:
            return
        self.inventory.clearSelection()
        self._clear_editor(f"<b>{html.escape(l.title)}</b> <span style='color:gray'>(live on "
                           f"{html.escape(l.platform_name)}: its health is on the right)</span>")
        h = coach.listing_health(self.app.conn, l)
        color = {"fresh": "#1e8e5a", "ok": "#1e8e5a", "slow": "#c27c0e", "stale": "#c8393b"}[h.status]
        self.score.setText(f"<span style='font-size:20pt;color:{color}'><b>{h.status.upper()}</b></span>"
                           f"<span style='color:gray'> · {l.days_listed} days on {html.escape(l.platform_name)}"
                           + (f", items like it sell in ~{h.expected_days:.0f}" if h.expected_days else "") + "</span>")
        s = l.stats
        stats = (f"<p>Latest numbers: {s.impressions or '–'} impressions, {s.views or '–'} views, {s.likes or '–'} "
                 f"likes, {s.offers or '–'} offers ({s.captured_at[:10]}).</p>" if s else "")
        self.tips.setHtml(tips_html(h.tips, header=stats))
        self.coach_tabs.setCurrentWidget(self.tips)

    def update_stats(self) -> None:
        l = self._listing()
        if l is None:
            return
        s = l.stats
        v = ask(self, f"Numbers from {l.platform_name}", [
            ("views", "Views", "int", s.views if s and s.views else 0, (0, 10_000_000)),
            ("likes", "Likes / watchers", "int", s.likes if s and s.likes else 0, (0, 1_000_000)),
            ("offers", "Offers received", "int", s.offers if s and s.offers else 0, (0, 100_000)),
            ("impressions", "Search impressions (eBay; 0 = not shown)", "int",
             s.impressions if s and s.impressions else 0, (0, 100_000_000)),
        ])
        if v:
            selling.record_stats(self.app.conn, l.id, views=v["views"], likes=v["likes"], offers=v["offers"],
                                 impressions=v["impressions"] or None)
            self.refresh()
            self.focus_listing(l.id)

    def sync_ebay(self) -> None:
        try:
            n = selling.sync_ebay_stats(self.app.conn, selling.ebay_seller(self.app.conn))
        except SourceError as e:
            error(self, str(e))
            return
        self.app.status(f"Updated eBay stats for {n} listing(s).")
        self.refresh()

    def change_price(self) -> None:
        l = self._listing()
        if l is None:
            return
        h = coach.listing_health(self.app.conn, l)
        v = ask(self, "Change price", [("price", f"New price (now {dollars(l.price_cents)})", "money",
                                        h.suggested_price_cents or l.price_cents)], required=("price",))
        if not v:
            return
        if v["price"] < l.cost_basis_cents and not self._confirm(
                f"{dollars(v['price'])} is below what you paid ({dollars(l.cost_basis_cents)}). Change it anyway?"):
            return
        if l.platform == "ebay" and l.offer_id:
            try:
                selling.ebay_seller(self.app.conn).change_price(f"FF-{l.purchase_id}", l.offer_id, v["price"])
            except SourceError as e:
                error(self, f"eBay didn't change the price: {e}")
                return
        elif l.platform != "local":
            info(self, f"Change the price on {l.platform_name} too; the app records it here.")
        selling.change_price(self.app.conn, l.id, v["price"])
        self.refresh()

    def _confirm(self, question: str) -> bool:
        from PySide6.QtWidgets import QMessageBox

        return QMessageBox.question(self, "Flip Finder", question) == QMessageBox.StandardButton.Yes

    def end_listing(self) -> None:
        l = self._listing()
        if l is None or not self._confirm(f"End the {l.platform_name} listing for {l.title}? (Use Record sale if it sold.)"):
            return
        if l.platform == "ebay" and l.offer_id:
            try:
                selling.ebay_seller(self.app.conn).end(l.offer_id)
            except SourceError as e:
                error(self, f"eBay didn't end it: {e}")
                return
        selling.end_listing(self.app.conn, l.id)
        self.app.refresh_all()

    def open_listing(self) -> None:
        l = self._listing()
        if l:
            open_url(l.url)

    def record_sale(self) -> None:
        l = self._listing()
        if l is None:
            return
        before = self.app.conn.execute("SELECT 1 FROM sales WHERE purchase_id = ?", (l.purchase_id,)).fetchone()
        self.app.tracker.sold(pid=l.purchase_id, platform=l.platform, price=l.price_cents)
        sold_now = not before and self.app.conn.execute("SELECT 1 FROM sales WHERE purchase_id = ?",
                                                        (l.purchase_id,)).fetchone()
        self.app.refresh_all()
        if sold_now:
            ship_steps_dialog(self, l.title, l.platform_name)


# ---------------------------------------------------------------------------
# Today
# ---------------------------------------------------------------------------

class TodayTab(QWidget):
    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        layout = QVBoxLayout(self)
        self.greeting = QLabel()
        self.greeting.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.greeting)
        cards = QHBoxLayout()
        self.cards: dict[str, tuple[QLabel, QLabel]] = {}
        for key, label in (("profit", "Profit this month"), ("listed", "Listed now"), ("tolist", "Waiting to list"),
                           ("cash", "Cash in inventory"), ("deals", "New deals (24h)")):
            frame = QFrame()
            frame.setProperty("card", True)
            v = QVBoxLayout(frame)
            big, small = QLabel(), QLabel(label)
            big.setStyleSheet("font-size: 20pt; font-weight: bold")
            small.setStyleSheet("color: gray")
            v.addWidget(big)
            v.addWidget(small)
            self.cards[key] = (big, small)
            cards.addWidget(frame)
        layout.addLayout(cards)
        goal_row = QHBoxLayout()
        goal_row.addWidget(QLabel("Listed this week"))
        self.goal = QProgressBar()
        goal_row.addWidget(self.goal, 1)
        edit_goal = QPushButton("Change goal…")
        edit_goal.clicked.connect(self.change_goal)
        goal_row.addWidget(edit_goal)
        layout.addLayout(goal_row)
        layout.addWidget(QLabel("<b>To do</b> (double-click to go there)"))
        self.todo = DataTable(["!", "To do", "Why", "Where"], stretch=2)
        self.todo.doubleClicked.connect(self.go)
        layout.addWidget(self.todo, 1)
        self.tip = QLabel()
        self.tip.setWordWrap(True)
        layout.addWidget(self.tip)
        row, buttons = button_row(("Add purchase…", lambda: self.app.tracker.add()),
                                  ("Search for deals now", lambda: self.app.start_refresh()),
                                  ("Sell step by step", lambda: self.app.sell.open_wizard()),
                                  ("How to sell", lambda: self.app.show_guide()),
                                  ("Refresh", self.refresh))
        buttons["Sell step by step"].setProperty("primary", True)
        layout.addLayout(row)
        self._todos: dict[int, daily.Todo] = {}

    def refresh(self) -> None:
        conn = self.app.conn
        hour = __import__("datetime").datetime.now().hour
        hello = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
        s = daily.snapshot(conn)
        items = daily.todos(conn)
        urgent = sum(1 for t in items if t.priority == 1)
        self.greeting.setText(f"<span style='font-size:16pt'><b>{hello}.</b></span> "
                              f"<span style='color:gray'>{date.today():%A, %B %d}. "
                              + (f"{urgent} thing(s) to do first." if urgent else "Nothing urgent.") + "</span>")
        self.cards["profit"][0].setText(dollars(s.profit_this_month_cents))
        self.cards["profit"][1].setText(f"Profit this month · {s.sales_this_month} sale(s)")
        self.cards["listed"][0].setText(str(s.listed_count))
        self.cards["listed"][1].setText(f"Listed now · {dollars(s.listed_value_cents)} asking")
        self.cards["tolist"][0].setText(str(s.unlisted_count))
        self.cards["cash"][0].setText(dollars(s.cash_tied_up_cents))
        self.cards["deals"][0].setText(str(s.new_deals_today))
        self.cards["deals"][1].setText("New deals (24h)" + (f" · best: score {s.best_deal_score}" if s.best_deal_score
                                                              else ""))
        self.goal.setRange(0, max(1, s.weekly_goal))
        self.goal.setValue(min(s.listed_this_week, s.weekly_goal))
        self.goal.setFormat(f"{s.listed_this_week} of {s.weekly_goal}")
        where = {"sell": "Sell", "sell_listing": "Sell", "sell_wizard": "Sell step by step", "tracker": "Tracker",
                 "settings": "Settings", "import": "Import", "deals": "Deals"}
        self._todos = {i: t for i, t in enumerate(items)}
        mark = {1: "●●●", 2: "●●", 3: "●", 4: "", 5: ""}
        self.todo.set_rows((i, [(mark.get(t.priority, ""), t.priority), t.title, t.detail, where.get(t.tab, t.tab)])
                           for i, t in self._todos.items())
        self.todo.sortItems(0, Qt.SortOrder.AscendingOrder)  # most urgent first
        self.tip.setText(f"<b>Tip of the day:</b> {html.escape(daily.tip_of_the_day())}"
                         if settings.get_int(conn, "ui.show_tips", 1) else "")

    def go(self, *_) -> None:
        i = self.todo.selected_id()
        t = self._todos.get(i) if i is not None else None
        if t:
            self.app.go(t.tab, t.ref)

    def change_goal(self) -> None:
        v = ask(self, "Weekly goal", [("n", "Items to list each week", "int",
                                       settings.get_int(self.app.conn, "goal.weekly_listings", 10), (1, 500))])
        if v:
            settings.put(self.app.conn, "goal.weekly_listings", v["n"])
            self.refresh()


# ---------------------------------------------------------------------------
# Customize look and layout
# ---------------------------------------------------------------------------

class CustomizeDialog(QDialog):
    """Theme, accent, text size, density, tabs. Changes preview live; Cancel puts things back."""

    def __init__(self, app: "MainWindow"):
        super().__init__(app)
        self.app = app
        self.setWindowTitle("Customize Flip Finder")
        self.setMinimumWidth(520)
        self.original = theme.load(app.conn)
        self.prefs = theme.load(app.conn)
        form = QFormLayout(self)

        self.theme_box = QComboBox()
        for key, label in (("system", "Match Windows"), ("light", "Light"), ("dark", "Dark")):
            self.theme_box.addItem(label, key)
        self.theme_box.setCurrentIndex(self.theme_box.findData(self.prefs.theme))
        self.theme_box.currentIndexChanged.connect(self._changed)
        form.addRow("Theme", self.theme_box)

        swatches = QHBoxLayout()
        for name, color in theme.ACCENTS.items():
            b = QPushButton()
            b.setFixedSize(26, 26)
            b.setToolTip(name)
            b.setStyleSheet(f"background:{color}; border-radius:13px; border:1px solid #00000033")
            b.clicked.connect(lambda _=False, c=color: self._set_accent(c))
            swatches.addWidget(b)
        custom = QPushButton("Custom…")
        custom.clicked.connect(self._pick_accent)
        swatches.addWidget(custom)
        swatches.addStretch(1)
        form.addRow("Accent color", swatches)

        self.font = QSpinBox(minimum=8, maximum=20, suffix=" pt")
        self.font.setValue(self.prefs.font_pt)
        self.font.valueChanged.connect(self._changed)
        form.addRow("Text size", self.font)

        self.density = QComboBox()
        for key in ("compact", "comfortable", "spacious"):
            self.density.addItem(key.capitalize(), key)
        self.density.setCurrentIndex(self.density.findData(self.prefs.density))
        self.density.currentIndexChanged.connect(self._changed)
        form.addRow("Spacing", self.density)

        self.simple = QCheckBox("Simple mode: just Today, Deals, Sell, Tracker, and Settings")
        self.simple.setChecked(self.prefs.simple_mode)
        self.simple.toggled.connect(self._changed)
        form.addRow(self.simple)
        self.show_tips = QCheckBox("Show explanations and tips (off = only things to fix)")
        self.show_tips.setChecked(self.prefs.show_tips)
        form.addRow(self.show_tips)

        self.tabs = QListWidget()
        self.tabs.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        labels = dict(theme.TABS)
        order = self.prefs.tab_order + [k for k, _ in theme.TABS if k not in self.prefs.tab_order]
        for key in order:
            if key not in labels:
                continue
            item = QListWidgetItem(labels[key].replace("&&", "&"))
            item.setData(Qt.ItemDataRole.UserRole, key)
            flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
            item.setFlags(flags)
            item.setCheckState(Qt.CheckState.Unchecked if key in self.prefs.hidden else Qt.CheckState.Checked)
            if key in theme.REQUIRED_TABS:
                item.setFlags(flags & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setToolTip("Always shown")
            self.tabs.addItem(item)
        self.tabs.setFixedHeight(220)
        self.tabs.itemChanged.connect(self._changed)
        self.tabs.model().rowsMoved.connect(self._changed)
        col = QVBoxLayout()
        col.addWidget(self.tabs)
        hint = QLabel("Drag to reorder. Uncheck to hide.")
        hint.setStyleSheet("color: gray")
        col.addWidget(hint)
        form.addRow("Tabs", col)

        self.start = QComboBox()
        self.start.addItem("The tab I used last", "last")
        for key, label in theme.TABS:
            self.start.addItem(label.replace("&&", "&"), key)
        self.start.setCurrentIndex(max(0, self.start.findData(self.prefs.start_tab)))
        form.addRow("Open on", self.start)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
                                   | QDialogButtonBox.StandardButton.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(self._defaults)
        form.addRow(buttons)

    def _collect(self) -> theme.Prefs:
        p = self.prefs
        p.theme = self.theme_box.currentData()
        p.font_pt = self.font.value()
        p.density = self.density.currentData()
        p.simple_mode = self.simple.isChecked()
        p.show_tips = self.show_tips.isChecked()
        p.start_tab = self.start.currentData()
        keys = [self.tabs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.tabs.count())]
        p.tab_order = keys
        p.hidden = [self.tabs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.tabs.count())
                    if self.tabs.item(i).checkState() == Qt.CheckState.Unchecked]
        return p

    def _changed(self, *_) -> None:
        self.app.apply_prefs(self._collect())

    def _set_accent(self, color: str) -> None:
        self.prefs.accent = color
        self._changed()

    def _pick_accent(self) -> None:
        c = QColorDialog.getColor(QColor(self.prefs.accent), self, "Accent color")
        if c.isValid():
            self._set_accent(c.name())

    def _defaults(self) -> None:
        self.prefs = theme.Prefs()
        self.app.apply_prefs(self.prefs)
        self.done(QDialog.DialogCode.Accepted)

    def accept(self) -> None:
        theme.save(self.app.conn, self._collect())
        super().accept()

    def reject(self) -> None:
        self.app.apply_prefs(self.original)
        super().reject()


# ---------------------------------------------------------------------------
# Depop research through Parallel
# ---------------------------------------------------------------------------

class DepopResearchDialog(QDialog):
    """Search Depop (through Oxylabs or Parallel), then choose which results to bring in."""

    def __init__(self, app: "MainWindow"):
        super().__init__(app)
        self.app = app
        self.setWindowTitle("Find on Depop")
        self.resize(900, 560)
        v = QVBoxLayout(self)
        row = QHBoxLayout()
        self.query = QLineEdit(placeholderText="e.g. carhartt detroit jacket")
        self.max_price = QLineEdit(placeholderText="max $ (optional)")
        self.max_price.setFixedWidth(130)
        self.go = go = QPushButton("Search")
        go.setProperty("primary", True)
        go.clicked.connect(self.search)
        self.query.returnPressed.connect(self.search)
        row.addWidget(self.query, 1)
        row.addWidget(self.max_price)
        row.addWidget(go)
        v.addLayout(row)
        client = settings.depop_client(app.conn)
        via = {"OxylabsDepop": "Oxylabs", "ParallelDepop": "Parallel"}.get(type(client).__name__, "")
        note = QLabel((f"Searching through {via}. " if via else "Set up Oxylabs or Parallel in Settings → Depop "
                       "first. ") + "Each search is one paid request and returns about a page of results. Prices "
                      "marked * were read from page text; open the link to confirm. Double-click to open on Depop.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        v.addWidget(note)
        self.table = DataTable(["Title", "Price", "Link"], stretch=0)
        self.table.doubleClicked.connect(lambda *_: open_url(self._url()))
        v.addWidget(self.table, 1)
        row, _ = button_row(("Add selected to Deals", self.add_selected), ("Open link", lambda: open_url(self._url())),
                            ("Close", self.reject))
        v.addLayout(row)
        self.results: dict[str, object] = {}

    def _client(self):
        client = settings.depop_client(self.app.conn)
        if client is None:
            raise SourceError("Add an Oxylabs login or a Parallel API key in Settings → Depop first.")
        return client

    def _url(self) -> str | None:
        i = self.table.selected_id()
        r = self.results.get(i)
        return getattr(r, "url", None)

    def search(self) -> None:
        from ..sources.base import SearchFilters

        q = self.query.text().strip()
        if not q or not self.go.isEnabled():
            return
        cap = parse_money(self.max_price.text()) if self.max_price.text().strip() else None
        try:
            client = self._client()
        except SourceError as e:
            error(self, str(e))
            return
        self.go.setEnabled(False)
        self.go.setText("Searching…")
        worker = Worker(lambda: client.search(q, SearchFilters(max_price_cents=cap, limit=60)))
        worker.signals.done.connect(self.show_results)
        worker.signals.failed.connect(self._failed)
        QThreadPool.globalInstance().start(worker)

    def _failed(self, msg: str) -> None:
        self.go.setEnabled(True)
        self.go.setText("Search")
        error(self, msg)

    def show_results(self, found) -> None:
        self.go.setEnabled(True)
        self.go.setText("Search")
        self.results = {f.external_id: f for f in found}
        star = lambda f: "*" if (f.raw or {}).get("price_from_excerpt") or (f.raw or {}).get("price_from_page") else ""
        self.table.set_rows((f.external_id, [
            f.title, (dollars(f.price_cents) + star(f), f.price_cents), f.url or ""]) for f in found)
        if not found:
            info(self, "No Depop listings came back for that search.")

    def add_selected(self) -> None:
        from ..ingest import ingest_listings

        chosen = [self.results[i] for i in self.table.selected_ids() if i in self.results]
        if not chosen:
            info(self, "Select one or more results first.")
            return
        ingest_listings(self.app.conn, "depop", chosen)
        try:
            from ..evaluate import Evaluator

            Evaluator(self.app.conn).evaluate_all()
        except (ValueError, FeeScheduleError):
            pass
        self.app.status(f"Added {len(chosen)} Depop listing(s) to Deals.")
        self.app.refresh_all()
