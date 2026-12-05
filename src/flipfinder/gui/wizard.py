"""Sell step by step: one item from photos to posted, one screen at a time."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QThreadPool, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QRadioButton, QStackedWidget,
    QTextBrowser, QVBoxLayout, QWidget,
)

from .. import coach, guide, selling
from ..imports import parse_money
from ..settings import photo_dir
from ..sources.base import SourceError
from ..tracker import add_photo
from .common import dollars, error, info, open_url

if TYPE_CHECKING:
    from .main import MainWindow

PAGES = [k for k, _ in guide.STEP_TITLES] + ["done"]


def _para(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    return label


class SellWizard(QDialog):
    def __init__(self, app: "MainWindow", purchase_id: int, platform: str | None = None):
        super().__init__(app)
        self.app = app
        self.conn = app.conn
        title = self.conn.execute("SELECT title FROM purchases WHERE id = ?", (purchase_id,)).fetchone()[0]
        self.setWindowTitle(f"Sell step by step: {title}")
        self.resize(1000, 700)
        existing = selling.drafts_for(self.conn, purchase_id)
        platform = platform or (existing[0].platform if existing else None) or \
            (self.conn.execute("SELECT value FROM settings WHERE key = 'sell.platform'").fetchone() or ["ebay"])[0]
        self.draft = selling.new_draft(self.conn, purchase_id, platform)
        self.review: coach.Review | None = None
        self.listed = False
        self._loaded: int | None = None   # the page whose inputs are on screen

        outer = QHBoxLayout(self)
        self.steps = QListWidget()
        self.steps.setFixedWidth(230)
        self.steps.currentRowChanged.connect(self._jump)
        outer.addWidget(self.steps)
        right = QVBoxLayout()
        outer.addLayout(right, 1)
        head = QHBoxLayout()
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.RichText)
        self.score = QLabel()
        self.score.setTextFormat(Qt.TextFormat.RichText)
        head.addWidget(self.heading, 1)
        head.addWidget(self.score)
        right.addLayout(head)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.check = QLabel()
        self.check.setWordWrap(True)
        self.check.setTextFormat(Qt.TextFormat.RichText)
        right.addWidget(self.check)
        nav = QHBoxLayout()
        self.back = QPushButton("Back")
        self.back.clicked.connect(lambda: self.go(self.stack.currentIndex() - 1))
        self.next = QPushButton("Next")
        self.next.setProperty("primary", True)
        self.next.clicked.connect(lambda: self.go(self.stack.currentIndex() + 1))
        later = QPushButton("Save and finish later")
        later.clicked.connect(self._save_and_close)
        nav.addWidget(later)
        nav.addStretch(1)
        nav.addWidget(self.back)
        nav.addWidget(self.next)
        right.addLayout(nav)

        for build in (self._photos_page, self._details_page, self._measure_page, self._price_page, self._words_page,
                      self._where_page, self._post_page, self._done_page):
            self.stack.addWidget(build())
        self._refresh_steps()
        self.go(self._first_unfinished())

    # -- navigation ------------------------------------------------------------

    def _first_unfinished(self) -> int:
        for i, s in enumerate(guide.progress(self.conn, self.draft)):
            if not s.done and s.required:
                return i
        return PAGES.index("post")

    def _jump(self, row: int) -> None:
        if row >= 0 and row != self.stack.currentIndex():
            self.go(row)

    def go(self, index: int) -> None:
        index = max(0, min(index, len(PAGES) - 1))
        if self._loaded is not None:
            self._collect()
        self._save()
        self.stack.setCurrentIndex(index)
        loader = getattr(self, f"_load_{PAGES[index]}", None)
        if loader:
            loader()
        self._loaded = index
        self.steps.blockSignals(True)
        self.steps.setCurrentRow(index)
        self.steps.blockSignals(False)
        self.back.setEnabled(index > 0)
        last = PAGES[index] in ("post", "done")
        self.next.setVisible(not last)
        if index < len(guide.STEP_TITLES):
            self.heading.setText(f"<span style='color:gray'>Step {index + 1} of {len(guide.STEP_TITLES)}</span><br>"
                                 f"<span style='font-size:16pt'><b>{guide.STEP_TITLES[index][1]}</b></span>")
        else:
            self.heading.setText("<span style='font-size:16pt'><b>You're listed</b></span>")
        self._update_status()

    def _refresh_steps(self) -> None:
        current = max(0, self.stack.currentIndex())
        self.steps.blockSignals(True)
        self.steps.clear()
        for s in guide.progress(self.conn, self.draft):
            mark = "✓" if s.done else ("○" if s.required else "◌")
            item = QListWidgetItem(f"{mark}  {s.title}\n     {s.note}")
            item.setToolTip(s.note)
            self.steps.addItem(item)
        self.steps.addItem(QListWidgetItem("★  After posting"))
        self.steps.setCurrentRow(current)
        self.steps.blockSignals(False)

    def _update_status(self) -> None:
        try:
            self.review = coach.review(self.conn, self.draft)
        except Exception:
            self.review = None
        if self.review:
            r = self.review.score
            color = "#1e8e5a" if r >= 80 else "#c27c0e" if r >= 55 else "#c8393b"
            self.score.setText(f"<span style='font-size:22pt;color:{color}'><b>{r}</b></span>"
                               "<span style='color:gray'>/100</span>")
        key = PAGES[self.stack.currentIndex()]
        area = {"photos": "Photos", "details": "Description", "price": "Price", "words": "Title",
                "where": "Platform"}.get(key)
        notes = []
        if self.review and area:
            areas = {area} | ({"Description"} if key == "words" else set())
            notes = [t for t in self.review.tips if t.area in areas and t.level in ("fix", "improve")]
        if notes:
            self.check.setText("<b>To improve on this step:</b><br>" + "<br>".join(
                f"• {html.escape(t.text)}" for t in notes[:4]))
        else:
            self.check.setText("<span style='color:#1e8e5a'>This step looks good.</span>" if area else "")
        self._refresh_steps()

    def _collect(self) -> None:
        """Copy the current page's inputs into the draft."""
        if self._loaded is None:
            return
        key = PAGES[self._loaded]
        d = self.draft
        if key == "photos":
            d.photo_ids = [self.photo_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.photo_list.count())
                           if self.photo_list.item(i).checkState() == Qt.CheckState.Checked]
        elif key == "details":
            d.brand = self.brand.text().strip() or None
            d.size = self.size.text().strip() or None
            d.color = self.color.text().strip() or None
            d.item_type = self.item_type.currentData()
            d.department = self.department.currentData()
            d.condition = self.condition.currentData()
        elif key == "measure":
            d.measurements = {k: w.text().strip() for k, w in self.measure_inputs.items() if w.text().strip()} | {
                k: v for k, v in d.measurements.items() if k not in self.measure_inputs}
        elif key == "price":
            if self.custom_price.text().strip():
                d.price_cents = parse_money(self.custom_price.text())
            d.accepts_offers = self.offers.isChecked()
            d.free_shipping = self.free_ship.isChecked()
        elif key == "words":
            d.title = self.title.text().strip()
            d.description = self.description.toPlainText()

    def _save(self) -> None:
        try:
            selling.save_draft(self.conn, self.draft)
        except ValueError as e:
            error(self, str(e))

    def _save_and_close(self) -> None:
        self._collect()
        self._save()
        self.accept()

    def done(self, result: int) -> None:  # noqa: D401 (Qt API)
        super().done(result)
        self.app.refresh_all()

    # -- 1 photos -----------------------------------------------------------------

    def _photos_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        shots = "".join(f"<li><b>{html.escape(label)}</b>: {html.escape(why)}</li>" for _, label, why in guide.SHOT_LIST)
        v.addWidget(_para("Take these shots in daylight near a window, on a plain background. Drag photos to put "
                          f"your best one first; it's the cover.<ol>{shots}</ol>"))
        self.photo_list = QListWidget()
        self.photo_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.photo_list.setIconSize(QSize(110, 110))
        self.photo_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.photo_list.setMinimumHeight(170)
        v.addWidget(self.photo_list, 1)
        row = QHBoxLayout()
        add = QPushButton("Add photos…")
        add.setProperty("primary", True)
        add.clicked.connect(self._add_photos)
        self.kind = QComboBox()
        for k in selling.PHOTO_KINDS:
            self.kind.addItem({"item": "Whole item", "tag": "Tag", "flaw": "Flaw", "measurement": "Measurement",
                               "detail": "Close-up"}[k], k)
        mark = QPushButton("Mark selected as")
        mark.clicked.connect(self._mark_kind)
        folder = QPushButton("Open photo folder")
        folder.clicked.connect(self._open_folder)
        for x in (add, mark, self.kind, folder):
            row.addWidget(x)
        row.addStretch(1)
        v.addLayout(row)
        self.shot_status = QLabel()
        self.shot_status.setWordWrap(True)
        v.addWidget(self.shot_status)
        return w

    def _load_photos(self) -> None:
        d = self.draft
        self.photo_list.clear()
        chosen = set(d.photo_ids)
        everything = selling.photos(self.conn, d.purchase_id)
        ordered = selling.draft_photos(self.conn, d) + [p for p in everything if d.photo_ids and p.id not in chosen]
        for p in ordered:
            item = QListWidgetItem(QIcon(QPixmap(str(p.path)).scaled(110, 110, Qt.AspectRatioMode.KeepAspectRatio,
                                                                     Qt.TransformationMode.SmoothTransformation)),
                                   self.kind.itemText(self.kind.findData(p.kind)))
            item.setData(Qt.ItemDataRole.UserRole, p.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if not d.photo_ids or p.id in chosen else Qt.CheckState.Unchecked)
            self.photo_list.addItem(item)
        kinds = [p.kind for p in ordered]
        have = {"item": kinds.count("item"), "tag": kinds.count("tag"), "detail": kinds.count("detail"),
                "flaw": kinds.count("flaw"), "measurement": kinds.count("measurement")}
        seen: dict[str, int] = {}
        marks = []
        for kind, label, _ in guide.SHOT_LIST:
            seen[kind] = seen.get(kind, 0) + 1
            ok = have.get(kind, 0) >= seen[kind]
            marks.append(f"{'✓' if ok else '○'} {label}")
        self.shot_status.setText("   ".join(marks) + ("" if ordered else "\nNo photos yet: press Add photos."))

    def _add_photos(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Choose photos", "", "Images (*.jpg *.jpeg *.png *.webp)")
        for f in files:
            pid = add_photo(self.conn, self.draft.purchase_id, f)
            if self.draft.photo_ids:
                self.draft.photo_ids.append(pid)
        if files:
            self._save()
            self._load_photos()
            self._update_status()

    def _mark_kind(self) -> None:
        items = self.photo_list.selectedItems()
        if not items:
            info(self, "Click a photo first (Ctrl+click for several).")
            return
        for item in items:
            selling.set_photo_kind(self.conn, item.data(Qt.ItemDataRole.UserRole), self.kind.currentData())
        self._collect()
        self._load_photos()
        self._update_status()

    def _open_folder(self) -> None:
        folder = photo_dir() / str(self.draft.purchase_id)
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # -- 2 details ---------------------------------------------------------------

    def _details_page(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.addRow(_para("Buyers filter searches by these, so fill in every one. Look at the tags for brand, size, "
                          "and material."))
        self.brand, self.size, self.color = QLineEdit(), QLineEdit(), QLineEdit()
        self.size.setPlaceholderText("As on the tag: M, 32x30, 10.5 ...")
        self.color.setPlaceholderText("Main color, e.g. Brown")
        self.item_type = QComboBox()
        self.item_type.addItem("", None)
        from ..matching import ITEM_TYPES

        for t in ITEM_TYPES:
            self.item_type.addItem({"tshirt": "T-shirt"}.get(t, t.capitalize()), t)
        self.department = QComboBox()
        for dep in ("", "Men", "Women", "Unisex", "Kids"):
            self.department.addItem(dep, dep or None)
        self.condition = QComboBox()
        for key, label in selling.CONDITION_LABELS.items():
            self.condition.addItem(label, key)
        for label, widget in (("Brand", self.brand), ("Size", self.size), ("Color", self.color),
                              ("What is it", self.item_type), ("For", self.department), ("Condition", self.condition)):
            form.addRow(label, widget)
        form.addRow(_para("<span style='color:gray'>Condition: be honest. 'Like new' means no visible wear; "
                          "'Good' is normal light wear; 'Fair' has a flaw you'll show in the photos.</span>"))
        return w

    def _load_details(self) -> None:
        d = self.draft
        self.brand.setText(d.brand or "")
        self.size.setText(d.size or "")
        self.color.setText(d.color or "")
        self.item_type.setCurrentIndex(max(0, self.item_type.findData(d.item_type)))
        self.department.setCurrentIndex(max(0, self.department.findData(d.department)))
        self.condition.setCurrentIndex(max(0, self.condition.findData(d.condition or "good")))

    # -- 3 measure -----------------------------------------------------------------

    def _measure_page(self) -> QWidget:
        w = QWidget()
        self.measure_box = QVBoxLayout(w)
        self.measure_inputs: dict[str, QLineEdit] = {}
        return w

    def _load_measure(self) -> None:
        box = self.measure_box
        while box.count():
            item = box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sub.widget().deleteLater()
        box.addWidget(_para("Lay the item flat and smooth it out. Measure in inches. Buyers trust measurements more "
                            "than the size on the tag, and they cut down on returns. Leave blank what doesn't apply."))
        form = QFormLayout()
        self.measure_inputs = {}
        for key, how in guide.MEASURE_GUIDE[guide.measure_kind(self.draft.item_type)]:
            edit = QLineEdit(self.draft.measurements.get(key, ""))
            edit.setPlaceholderText("e.g. 22 in")
            self.measure_inputs[key] = edit
            col = QVBoxLayout()
            col.addWidget(edit)
            hint = QLabel(how)
            hint.setStyleSheet("color: gray")
            hint.setWordWrap(True)
            col.addWidget(hint)
            form.addRow(key.replace("_", " ").capitalize(), col)
        box.addLayout(form)
        box.addStretch(1)

    # -- 4 price -------------------------------------------------------------------

    def _price_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.price_intro = _para("")
        v.addWidget(self.price_intro)
        self.price_group = QButtonGroup(w)
        self.price_options: dict[str, QRadioButton] = {}
        for key in ("quick", "market", "stretch"):
            rb = QRadioButton()
            self.price_group.addButton(rb)
            self.price_options[key] = rb
            rb.toggled.connect(lambda on, k=key: on and self._pick_band(k))
            v.addWidget(rb)
        row = QHBoxLayout()
        row.addWidget(QLabel("Your price ($)"))
        self.custom_price = QLineEdit()
        self.custom_price.setFixedWidth(120)
        self.custom_price.editingFinished.connect(self._price_changed)
        row.addWidget(self.custom_price)
        row.addStretch(1)
        v.addLayout(row)
        self.offers = QCheckBox("Accept offers (buyers can send a lower offer you can accept, decline, or counter)")
        self.free_ship = QCheckBox("Free shipping (you pay the label; raise the price to cover it)")
        self.offers.toggled.connect(lambda _: self._price_changed())
        self.free_ship.toggled.connect(lambda _: self._price_changed())
        v.addWidget(self.offers)
        v.addWidget(self.free_ship)
        self.payout = _para("")
        v.addWidget(self.payout)
        v.addStretch(1)
        return w

    def _load_price(self) -> None:
        d = self.draft
        r = self.review or coach.review(self.conn, d)
        b = r.bands
        if b:
            self.price_intro.setText(f"These come from {b.count} matching sale(s) in your sold comps. Pick one, or "
                                     "type your own. With offers on, the app adds about 12% so you have room to "
                                     "negotiate.")
            labels = {"quick": ("Sell fast", b.quick_cents, "lower than 3 of 4 sales"),
                      "market": ("Typical", b.market_cents, "what it usually sells for"),
                      "stretch": ("Top end", b.stretch_cents, "needs great condition and photos, or patience")}
            for key, (name, cents, why) in labels.items():
                listed = coach.suggested_list_price(
                    coach.PriceBands(cents, cents, cents, b.count), d.accepts_offers, d.platform)
                rb = self.price_options[key]
                rb.setText(f"{name}: list at {dollars(listed)}  ({why}; sold around {dollars(cents)})")
                rb.setProperty("cents", listed)
                rb.setVisible(True)
        else:
            self.price_intro.setText(
                f"Only {len(r.market.comps)} matching sale(s) on file, so the app can't suggest a price yet. Look up "
                "what it sold for (Deals tab → eBay sold search, or the sold filter on any platform), add a few in "
                "Import → Sold prices, or type a price below.")
            for rb in self.price_options.values():
                rb.setVisible(False)
        self.price_group.setExclusive(False)
        for rb in self.price_options.values():
            rb.setChecked(False)
        self.price_group.setExclusive(True)
        self.custom_price.setText("" if d.price_cents is None else f"{d.price_cents / 100:.2f}")
        self.offers.blockSignals(True)
        self.free_ship.blockSignals(True)
        self.offers.setChecked(d.accepts_offers)
        self.free_ship.setChecked(d.free_shipping)
        self.offers.blockSignals(False)
        self.free_ship.blockSignals(False)
        self._show_payout()

    def _pick_band(self, key: str) -> None:
        cents = self.price_options[key].property("cents")
        if cents:
            self.custom_price.setText(f"{cents / 100:.2f}")
            self._price_changed()

    def _price_changed(self) -> None:
        if self._loaded != PAGES.index("price"):
            return
        self._collect()
        self._show_payout()
        self._update_status()

    def _show_payout(self) -> None:
        d = self.draft
        if d.price_cents is None:
            self.payout.setText("")
            return
        market = coach.market_for(self.conn, d)
        here = next((o for o in coach.compare_platforms(self.conn, d, d.price_cents, market)
                     if o.platform == d.platform), None)
        cost = self.conn.execute("SELECT cost_basis_cents FROM v_flip_pnl WHERE purchase_id = ?",
                                 (d.purchase_id,)).fetchone()[0]
        if here and here.payout_cents is not None:
            profit = here.payout_cents - cost
            self.payout.setText(f"At {dollars(d.price_cents)} on {guide.PLATFORM_NAMES.get(d.platform)}, you'd get "
                                f"about <b>{dollars(here.payout_cents)}</b> after fees and the label: "
                                f"<b>{dollars(profit)}</b> profit on the {dollars(cost)} you paid.")
        else:
            self.payout.setText(f"Add {guide.PLATFORM_NAMES.get(d.platform)}'s fees in Settings to see your payout.")

    # -- 5 words -------------------------------------------------------------------

    def _words_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(_para("Buyers search by title words. Start with the brand, then the model and item, key "
                          "features, color, and size. The app filled these in; change anything that isn't right."))
        row = QHBoxLayout()
        self.title = QLineEdit()
        self.title.textChanged.connect(self._count_title)
        self.title_count = QLabel()
        use = QPushButton("Use suggested")
        use.clicked.connect(self._use_title)
        row.addWidget(self.title, 1)
        row.addWidget(self.title_count)
        row.addWidget(use)
        v.addLayout(row)
        self.keywords = _para("")
        v.addWidget(self.keywords)
        self.description = QPlainTextEdit()
        v.addWidget(self.description, 1)
        row = QHBoxLayout()
        rebuild = QPushButton("Rewrite from the details")
        rebuild.clicked.connect(self._rebuild)
        row.addWidget(_para("Replace anything in [brackets]. Say plainly if there are no flaws."), 1)
        row.addWidget(rebuild)
        v.addLayout(row)
        return w

    def _load_words(self) -> None:
        d = self.draft
        if d.platform == "depop":
            self.title.setPlaceholderText("Depop has no title: the first line of the description shows in search")
        self.title.setText(d.title)
        self.description.setPlainText(d.description)
        r = self.review or coach.review(self.conn, d)
        if r.keywords:
            self.keywords.setText("Words in sold titles for this item: " + ", ".join(
                f"<b>{html.escape(k)}</b> ({s:.0%})" for k, s in r.keywords[:6])
                + ". Add the ones that are true of yours.")
        else:
            self.keywords.setText("")
        self._count_title()

    def _count_title(self) -> None:
        limit = self.draft.rules.title_max
        n = len(self.title.text())
        color = "#c8393b" if limit and n > limit else "gray"
        self.title_count.setText(f"<span style='color:{color}'>{n}{f'/{limit}' if limit else ''}</span>")

    def _use_title(self) -> None:
        self._collect()
        r = coach.review(self.conn, self.draft)
        if r.suggested_title:
            self.title.setText(r.suggested_title)

    def _rebuild(self) -> None:
        self._collect()
        self.description.setPlainText(coach.suggest_description(self.draft))

    # -- 6 where -------------------------------------------------------------------

    def _where_page(self) -> QWidget:
        w = QWidget()
        self.where_box = QVBoxLayout(w)
        self.where_group = QButtonGroup(w)
        return w

    def _load_where(self) -> None:
        box = self.where_box
        while box.count():
            item = box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for b in self.where_group.buttons():
            self.where_group.removeButton(b)
        d = self.draft
        box.addWidget(_para("What you'd get paid on each platform at your price, after its fees and the shipping "
                            "label, plus where similar items sold. You can list on more than one later."))
        price = d.price_cents or 0
        market = coach.market_for(self.conn, d)
        options = coach.compare_platforms(self.conn, d, price, market) if price else []
        known = [o for o in options if o.payout_cents is not None and o.platform != "local"]
        best = max(known, key=lambda o: o.payout_cents or 0).platform if known else None
        for o in options:
            parts = [f"<b>{html.escape(o.name)}</b>"]
            if o.payout_cents is not None:
                parts.append(f"you get about {dollars(o.payout_cents)}")
            else:
                parts.append("fees not set up")
            if o.comp_count:
                parts.append(f"{o.comp_count} similar sold there")
            if o.your_sales:
                parts.append(f"your sales there: {o.your_sales}"
                             + (f", ~{o.your_avg_days:.0f} days" if o.your_avg_days is not None else ""))
            if o.platform == best:
                parts.append("<span style='color:#1e8e5a'><b>pays most</b></span>")
            if o.note:
                parts.append(f"<span style='color:gray'>{html.escape(o.note)}</span>")
            rb = QRadioButton()
            label = _para(" · ".join(parts))
            row = QHBoxLayout()
            row.addWidget(rb)
            row.addWidget(label, 1)
            holder = QWidget()
            holder.setLayout(row)
            rb.setChecked(o.platform == d.platform)
            rb.toggled.connect(lambda on, code=o.platform: on and self._switch_platform(code))
            self.where_group.addButton(rb)
            box.addWidget(holder)
        if not options:
            box.addWidget(_para("Set a price first (step 4) to compare platforms."))
        box.addStretch(1)

    def _switch_platform(self, code: str) -> None:
        if code == self.draft.platform:
            return
        self._save()
        keep = self.draft
        other = selling.new_draft(self.conn, keep.purchase_id, code)
        if other.id is None:  # carry over everything you've done; only the platform rules differ
            other.title, other.description, other.price_cents = keep.title, keep.description, keep.price_cents
            other.brand, other.size, other.color = keep.brand, keep.size, keep.color
            other.department, other.condition, other.item_type = keep.department, keep.condition, keep.item_type
            other.measurements, other.photo_ids, other.accepts_offers = keep.measurements, keep.photo_ids, keep.accepts_offers
            if other.rules.title_max and len(other.title) > other.rules.title_max:
                other.title = other.title[:other.rules.title_max].rsplit(" ", 1)[0]
        self.draft = other
        self._save()
        self._update_status()

    # -- 7 post ---------------------------------------------------------------------

    def _post_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.ready = _para("")
        v.addWidget(self.ready)
        self.post_steps = QTextBrowser()
        self.post_steps.setOpenExternalLinks(True)
        v.addWidget(self.post_steps, 1)
        row = QHBoxLayout()
        self.publish = QPushButton("Publish to eBay")
        self.publish.setProperty("primary", True)
        self.publish.clicked.connect(self._publish_ebay)
        copy = QPushButton("Copy listing && open site")
        copy.clicked.connect(self._copy_and_open)
        folder = QPushButton("Open photo folder")
        folder.clicked.connect(self._open_folder)
        for b in (self.publish, copy, folder):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Link to your listing"))
        self.link = QLineEdit()
        self.link.setPlaceholderText("Paste the listing's web address (optional for local sales)")
        row.addWidget(self.link, 1)
        posted = QPushButton("I posted it")
        posted.clicked.connect(self._posted)
        row.addWidget(posted)
        v.addLayout(row)
        return w

    def _load_post(self) -> None:
        d = self.draft
        steps = guide.progress(self.conn, d)
        missing = [s for s in steps if s.required and not s.done and s.key != "post"]
        if missing:
            self.ready.setText("<span style='color:#c27c0e'><b>Almost.</b></span> You can post now, but these "
                               "steps aren't finished: " + ", ".join(html.escape(s.title.lower()) for s in missing)
                               + ". Use Back to finish them, or carry on.")
        else:
            self.ready.setText("<span style='color:#1e8e5a'><b>Ready to post.</b></span> Follow these steps:")
        folder = str(photo_dir() / str(d.purchase_id))
        items = "".join(f"<li style='margin-bottom:6px'>{html.escape(s)}</li>"
                        for s in guide.posting_steps(d.platform, folder))
        self.post_steps.setHtml(f"<h3>Posting on {html.escape(guide.PLATFORM_NAMES.get(d.platform, d.platform))}</h3>"
                                f"<ol>{items}</ol>")
        self.publish.setVisible(d.platform == "ebay")

    def _copy_and_open(self) -> None:
        self._save()
        QGuiApplication.clipboard().setText(selling.listing_text(self.draft))
        if self.draft.rules.sell_url:
            open_url(self.draft.rules.sell_url)
        self.app.status("Listing text copied. Paste it into the sell form.")

    def _publish_ebay(self) -> None:
        from .sell_tab import Worker

        self._save()
        try:
            seller = selling.ebay_seller(self.conn)
        except SourceError as e:
            error(self, f"{e} Or post it by hand with Copy listing & open site.")
            return
        if not self.draft.ebay_category_id:
            try:
                cats = seller.suggest_categories(self.draft.title)
            except SourceError as e:
                error(self, str(e))
                return
            if not cats:
                error(self, "eBay had no category for this title. Set one on the Sell tab.")
                return
            self.draft.ebay_category_id = cats[0][0]
            self._save()
            self.app.status(f"Category: {cats[0][1]}")
        self.publish.setEnabled(False)
        self.publish.setText("Publishing…")
        db_path, draft_id = self.app.db_path, self.draft.id

        def run():
            from ..db import connect

            conn = connect(db_path)
            try:
                return selling.publish_ebay(conn, draft_id, seller)
            finally:
                conn.close()

        worker = Worker(run)
        worker.signals.done.connect(lambda _: self._finished_listing())
        worker.signals.failed.connect(self._publish_failed)
        QThreadPool.globalInstance().start(worker)

    def _publish_failed(self, msg: str) -> None:
        self.publish.setEnabled(True)
        self.publish.setText("Publish to eBay")
        error(self, f"eBay didn't publish it: {msg}")

    def _posted(self) -> None:
        self._save()
        link = self.link.text().strip() or None
        if link is None and self.draft.platform != "local":
            from PySide6.QtWidgets import QMessageBox

            if QMessageBox.question(self, "Flip Finder", "Mark it listed without a link? The link lets you open it "
                                    "from the app later.") != QMessageBox.StandardButton.Yes:
                return
        try:
            selling.mark_listed(self.conn, self.draft.id, url=link)
        except ValueError as e:
            error(self, str(e))
            return
        self._finished_listing()

    def _finished_listing(self) -> None:
        self.listed = True
        self.draft = selling.get_draft(self.conn, self.draft.id)
        self.go(PAGES.index("done"))

    # -- done -------------------------------------------------------------------------

    def _done_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        view = QTextBrowser()

        def ol(xs) -> str:
            return "<ol>" + "".join(f"<li style='margin-bottom:6px'>{html.escape(x)}</li>" for x in xs) + "</ol>"

        view.setHtml("<h3>Next: get it seen</h3>" + ol(guide.AFTER_POSTING) +
                     "<h3>When it sells</h3>" + ol(guide.WHEN_IT_SELLS) +
                     "<p style='color:gray'>The Today tab reminds you of each of these when they're due.</p>")
        v.addWidget(view, 1)
        row = QHBoxLayout()
        another = QPushButton("Sell another item")
        another.setProperty("primary", True)
        another.clicked.connect(self._another)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addStretch(1)
        row.addWidget(another)
        row.addWidget(close)
        v.addLayout(row)
        return w

    def _another(self) -> None:
        self.accept()
        nxt = selling.unlisted_inventory(self.conn)
        nxt = [r for r in nxt if r["status"] == "in_hand"]
        if nxt:
            SellWizard(self.app, nxt[0]["id"]).exec()
        else:
            info(self.app, "Everything you have is listed. Nice work.")
