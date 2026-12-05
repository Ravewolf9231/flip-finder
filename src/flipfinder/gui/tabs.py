"""The app's tabs. Each tab reads and writes through the main window's database connection."""

from __future__ import annotations

import html
import json
from datetime import date
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTextBrowser, QTimeEdit, QVBoxLayout, QWidget,
)

from .. import settings
from ..deals import (DealRule, VALID_PARAMS, load_rules, offers_for_listing, optimize_cart, save_rule,
                     ships_once_by_platform)
from ..evaluate import Evaluator
from ..fees import FeeScheduleError
from ..hot import hot_and_cheap
from ..imports import add_comp, import_comps_csv, import_listings_csv, quick_add_listing
from ..links import ebay_sold_search_url, google_lens_url
from ..sources.base import SourceError
from ..timeutil import iso, now
from ..tracker import add_photo, export_csv, list_item, model_accuracy, monthly_totals, record_purchase, record_sale
from .common import DataTable, ask, button_row, dollars, error, info, open_url, percent

if TYPE_CHECKING:
    from .main import MainWindow


def platforms(conn) -> list[tuple[str, str]]:
    return [(r[0], r[1]) for r in conn.execute("SELECT code, name FROM platforms ORDER BY id")]


def busy(fn):
    """Show a wait cursor while fn runs."""
    def wrapper(*a, **kw):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return fn(*a, **kw)
        finally:
            QApplication.restoreOverrideCursor()
    return wrapper


# ---------------------------------------------------------------------------
# Deal feed
# ---------------------------------------------------------------------------

class FeedTab(QWidget):
    COLS = ["Score", "Profit", "ROI", "Price", "Ship", "Est. sale", "Comps", "Sells in", "Flags", "Title",
            "Source", "Seller", "Also on"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.search = QLineEdit(placeholderText="Filter titles…")
        self.search.textChanged.connect(self.refresh)
        self.min_score = QSpinBox(prefix="Min score ", maximum=100)
        self.min_score.valueChanged.connect(self.refresh)
        self.source = QComboBox()
        self.source.currentIndexChanged.connect(self.refresh)
        self.hide_dups = QCheckBox("Hide duplicates")
        self.hide_dups.setChecked(True)
        self.hide_dups.toggled.connect(self.refresh)
        top, _ = button_row(self.search, self.min_score, self.source, self.hide_dups,
                            ("Search now", app.start_refresh), ("Rescore", self.rescore))

        self.table = DataTable(self.COLS, stretch=9)
        self.table.itemSelectionChanged.connect(self.show_details)
        self.table.doubleClicked.connect(lambda _: self.open_listing())
        self.details = QTextBrowser(openExternalLinks=True)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.details)
        split.setSizes([500, 180])

        actions, _ = button_row(
            ("Open listing", self.open_listing), ("Google Lens", self.lens), ("eBay sold search", self.sold_search),
            ("Add to cart", self.add_to_cart), ("I bought it…", self.bought), ("Add sold comp…", self.add_comp),
            ("Ignore", self.ignore),
        )
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        from PySide6.QtWidgets import QFrame

        self.help_box = QFrame()
        self.help_box.setObjectName("dealHelp")
        self.help_box.setStyleSheet("#dealHelp { border: 1px solid #d9a441; border-radius: 6px; }")
        box_layout = QVBoxLayout(self.help_box)
        self.help_title = QLabel()
        self.help_title.setStyleSheet("font-size: 12pt; font-weight: bold; border: none;")
        box_layout.addWidget(self.help_title)
        self.help_layout = QVBoxLayout()
        box_layout.addLayout(self.help_layout)
        layout.addWidget(self.help_box)
        layout.addWidget(split)
        layout.addLayout(actions)

    def show_issues(self, listing_count: int) -> None:
        """Explain what's missing, with buttons that fix it. Hidden once deals with profit show up."""
        from ..diagnose import deal_issues

        issues = deal_issues(self.app.conn)
        blockers = [i for i in issues if i.level == "blocker"]
        show = issues if (blockers or listing_count == 0) else [i for i in issues if "problem" in i.title]
        self.help_box.setVisible(bool(show))
        if getattr(self, "_shown_issues", None) == show:
            return
        self._shown_issues = show

        def clear(layout) -> None:
            while layout.count():
                item = layout.takeAt(0)
                if item.widget():
                    item.widget().hide()
                    item.widget().setParent(None)
                    item.widget().deleteLater()
                elif item.layout():
                    clear(item.layout())

        clear(self.help_layout)
        if not show:
            return
        self.help_title.setText("Why there are no deals yet" if blockers or listing_count == 0 else
                                "The last search had problems")
        for n, issue in enumerate(show[:4], 1):
            color = "#c8393b" if issue.level == "blocker" else "#c27c0e"
            label = QLabel(f"<span style='color:{color}'><b>{n}. {html.escape(issue.title)}</b></span><br>"
                           f"<span style='font-weight:normal'>{html.escape(issue.detail)}</span>")
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setStyleSheet("border: none;")
            row = QHBoxLayout()
            row.addWidget(label, 1)
            for text, key in issue.actions:
                b = QPushButton(text)
                if key == issue.actions[0][1]:
                    b.setProperty("primary", True)
                b.clicked.connect(lambda _=False, k=key: self.app.fix(k))
                row.addWidget(b)
            self.help_layout.addLayout(row)

    def refresh(self) -> None:
        if self.source.count() == 0:
            self.source.blockSignals(True)
            self.source.addItem("All sources", None)
            for code, name in platforms(self.app.conn):
                self.source.addItem(name, code)
            self.source.blockSignals(False)
        rows = self.app.conn.execute(
            """
            SELECT l.id, l.title, l.price_cents, l.shipping_cents, l.seller_name, p.name AS source,
                   e.flip_score, e.profit_cents, e.roi_bps, e.expected_sale_cents, e.comp_count, e.days_to_sell,
                   e.flags_json,
                   (SELECT COUNT(*) - 1 FROM listings d WHERE d.dup_group = l.dup_group AND d.status = 'active') AS dups
            FROM listings l
            JOIN platforms p ON p.id = l.platform_id
            LEFT JOIN listing_evaluations e ON e.listing_id = l.id
            WHERE l.status = 'active'
              AND COALESCE(e.flip_score, 0) >= :min
              AND (:src IS NULL OR p.code = :src)
              AND (:q = '' OR l.title LIKE '%' || :q || '%')
              AND (:hide = 0 OR l.dup_group IS NULL OR l.id = (
                    SELECT d.id FROM listings d WHERE d.dup_group = l.dup_group AND d.status = 'active'
                    ORDER BY d.price_cents + COALESCE(d.shipping_cents, 0), d.id LIMIT 1))
            ORDER BY e.flip_score DESC LIMIT 3000
            """,
            {"min": self.min_score.value(), "src": self.source.currentData(), "q": self.search.text().strip(),
             "hide": int(self.hide_dups.isChecked())},
        ).fetchall()
        out = []
        for r in rows:
            flags = [f["label"] for f in json.loads(r["flags_json"] or "[]") if f["penalty"] > 0]
            days = r["days_to_sell"]
            out.append((r["id"], [
                (str(r["flip_score"]) if r["flip_score"] is not None else "", r["flip_score"]),
                (dollars(r["profit_cents"]), r["profit_cents"]),
                (percent(r["roi_bps"]), r["roi_bps"]),
                (dollars(r["price_cents"]), r["price_cents"]),
                (dollars(r["shipping_cents"]) if r["shipping_cents"] is not None else "?", r["shipping_cents"]),
                (dollars(r["expected_sale_cents"]), r["expected_sale_cents"]),
                (str(r["comp_count"] or 0), r["comp_count"] or 0),
                (f"{days:.0f} d" if days is not None else "", days),
                ("; ".join(flags), len(flags)),
                r["title"], r["source"], r["seller_name"] or "",
                (str(r["dups"]) if r["dups"] and r["dups"] > 0 else "", r["dups"] or 0),
            ]))
        self.table.set_rows(out)
        self.show_issues(len(out))
        self.details.setHtml("<i>Select a listing to see why it scored the way it did.</i>" if out else
                             "<i>No listings yet. Add a saved search (Searches tab) and press Search now, "
                             "or import listings (Import tab).</i>")

    def _row(self):
        lid = self.table.selected_id()
        if lid is None:
            return None
        return self.app.conn.execute(
            """SELECT l.*, p.code AS platform, p.name AS source, e.* FROM listings l
               JOIN platforms p ON p.id = l.platform_id
               LEFT JOIN listing_evaluations e ON e.listing_id = l.id WHERE l.id = ?""", (lid,)).fetchone()

    def show_details(self) -> None:
        r = self._row()
        if r is None:
            return
        e = html.escape
        parts = [f"<b>{e(r['title'])}</b> on {e(r['source'])}"]
        if r["flip_score"] is None:
            parts.append("<br>Not scored yet. Press Rescore.")
        else:
            parts.append(
                f"<br>Ask {dollars(r['price_cents'])} + shipping "
                f"{dollars(r['shipping_cents']) if r['shipping_cents'] is not None else 'unknown (estimated)'}"
                f" = all-in {dollars(r['inbound_cost_cents'])}"
                f"<br>Comps: {r['comp_count']} sales, median {dollars(r['median_cents']) or '-'}, "
                f"planning price (lower quartile) {dollars(r['expected_sale_cents']) or '-'}, "
                f"confidence {r['confidence_bps'] / 100:.0f}%"
            )
            if r["days_to_sell"] is not None:
                parts.append(f", sells in about {r['days_to_sell']:.0f} days")
            if r["sell_through_bps"] is not None:
                parts.append(f", sell-through {r['sell_through_bps'] / 100:.0f}%")
            if r["profit_cents"] is not None:
                parts.append(f"<br>Expected profit selling on {e(r['sell_platform'])}: "
                             f"<b>{dollars(r['profit_cents'])}</b> ({percent(r['roi_bps'])} ROI)")
            flags = json.loads(r["flags_json"] or "[]")
            if flags:
                parts.append("<br>Flags: " + "; ".join(
                    f"{e(f['label'])}" + (f" (−{f['penalty']})" if f["penalty"] else "") for f in flags))
            for w in json.loads(r["warnings_json"] or "[]"):
                parts.append(f"<br><span style='color:#a15c00'>{e(w)}</span>")
        seller = r["seller_name"] or "unknown seller"
        fb = f", {r['seller_feedback_count']} feedback" if r["seller_feedback_count"] is not None else ""
        parts.append(f"<br>Seller: {e(seller)}{fb}. First seen {r['first_seen_at'][:10]}.")
        if r["url"]:
            parts.append(f"<br><a href='{e(r['url'])}'>Open listing</a>")
        self.details.setHtml("".join(parts))

    def open_listing(self) -> None:
        r = self._row()
        if r:
            open_url(r["url"])

    def lens(self) -> None:
        r = self._row()
        if r is None:
            return
        if not r["image_url"]:
            error(self, "This listing has no photo link. Open the listing and use Google Lens from your browser.")
            return
        open_url(google_lens_url(r["image_url"]))

    def sold_search(self) -> None:
        r = self._row()
        if r:
            open_url(ebay_sold_search_url(r["title"]))

    def add_to_cart(self) -> None:
        for lid in self.table.selected_ids():
            if lid not in self.app.cart:
                self.app.cart.append(lid)
        self.app.save_cart()
        self.app.status(f"{len(self.app.cart)} item(s) in cart")

    def bought(self) -> None:
        r = self._row()
        if r is None:
            return
        v = ask(self, "Record purchase", [
            ("price", "Price paid", "money", r["price_cents"]),
            ("ship", "Shipping paid", "money", r["shipping_cents"] or 0),
            ("tax", "Sales tax paid", "money", 0),
            ("date", "Date", "date", None),
            ("notes", "Notes", "text", None),
        ], required=("price",))
        if v is None:
            return
        record_purchase(self.app.conn, listing_id=r["id"], price_cents=v["price"],
                        inbound_shipping_cents=v["ship"] or 0, tax_paid_cents=v["tax"] or 0,
                        purchased_at=v["date"], notes=v["notes"])
        self.app.refresh_all()
        self.app.status("Purchase recorded in the Tracker tab.")

    def add_comp(self) -> None:
        r = self._row()
        if r is None:
            return
        v = ask(self, "Add a sold comp", [
            ("title", "Sold item title", "text", r["title"]),
            ("price", "Sold price", "money", None),
            ("date", "Sold on", "date", date.today().isoformat()),
            ("platform", "Sold on platform", "choice", "ebay", platforms(self.app.conn)),
        ], required=("title", "price"))
        if v is None:
            return
        add_comp(self.app.conn, v["platform"], title=v["title"], sold_price_cents=v["price"],
                 sold_at=v["date"] or iso(now()))
        self.rescore()

    def ignore(self) -> None:
        ids = self.table.selected_ids()
        self.app.conn.executemany("UPDATE listings SET status = 'ignored' WHERE id = ?", [(i,) for i in ids])
        self.app.conn.commit()
        self.refresh()

    @busy
    def rescore(self) -> None:
        try:
            n = Evaluator(self.app.conn).evaluate_all()
        except FeeScheduleError as e:
            error(self, str(e))
            return
        self.app.refresh_all()
        self.app.status(f"Rescored {n} listing(s).")


# ---------------------------------------------------------------------------
# Hot and cheap
# ---------------------------------------------------------------------------

class HotTab(QWidget):
    COLS = ["Hot", "Below median", "Sales/week", "Price", "Median", "Profit", "Score", "Flags", "Title", "Source"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.days = QSpinBox(prefix="Last ", suffix=" days", minimum=3, maximum=90, value=14)
        self.days.valueChanged.connect(self.refresh)
        self.discount = QSpinBox(prefix="At least ", suffix="% below median", minimum=0, maximum=90, value=20)
        self.discount.valueChanged.connect(self.refresh)
        top, _ = button_row(self.days, self.discount, ("Open listing", self.open_listing), ("Add to cart", self.add))
        self.table = DataTable(self.COLS, stretch=8)
        self.table.doubleClicked.connect(lambda _: self.open_listing())
        note = QLabel("Items selling fast right now (sales per week for that model), listed well under their "
                      "median sold price, and still profitable after fees and shipping. Velocity improves as "
                      "snapshots accumulate.")
        note.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(note)
        layout.addLayout(top)
        layout.addWidget(self.table)
        self._urls: dict[int, str | None] = {}

    def refresh(self) -> None:
        items = hot_and_cheap(self.app.conn, days=self.days.value(), min_discount=self.discount.value() / 100)
        self._urls = {h.listing_id: h.url for h in items}
        self.table.set_rows((h.listing_id, [
            (str(h.hot_score), h.hot_score), (f"{h.discount:.0%}", h.discount), (f"{h.sales_per_week:.1f}", h.sales_per_week),
            (dollars(h.price_cents), h.price_cents), (dollars(h.median_cents), h.median_cents),
            (dollars(h.profit_cents), h.profit_cents), (str(h.flip_score), h.flip_score), "; ".join(h.flags),
            h.title, h.platform,
        ]) for h in items)

    def open_listing(self) -> None:
        lid = self.table.selected_id()
        if lid is not None:
            open_url(self._urls.get(lid))

    def add(self) -> None:
        for lid in self.table.selected_ids():
            if lid not in self.app.cart:
                self.app.cart.append(lid)
        self.app.save_cart()
        self.app.status(f"{len(self.app.cart)} item(s) in cart")


# ---------------------------------------------------------------------------
# Cart optimizer
# ---------------------------------------------------------------------------

class CartTab(QWidget):
    COLS = ["Title", "Source", "Seller", "Price", "Shipping", "Other offers"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.table = DataTable(self.COLS, stretch=0)
        self.result = QTextBrowser()
        actions, _ = button_row(("Find cheapest way to buy", self.optimize), ("Remove", self.remove),
                                ("Clear cart", self.clear))
        note = QLabel("Add items from the Deals or Hot tabs. The optimizer tries your deal rules, combined "
                      "shipping, and duplicate listings of the same item on other platforms.")
        note.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(note)
        layout.addWidget(self.table, 3)
        layout.addLayout(actions)
        layout.addWidget(self.result, 2)

    def refresh(self) -> None:
        rows = []
        for lid in list(self.app.cart):
            try:
                offers = offers_for_listing(self.app.conn, lid)
            except ValueError:
                self.app.cart.remove(lid)
                continue
            main = next(o for o in offers if o.listing_id == lid)
            rows.append((lid, [main.title, main.platform, main.seller, (dollars(main.price_cents), main.price_cents),
                               (dollars(main.shipping_cents), main.shipping_cents), str(len(offers) - 1)]))
        self.table.set_rows(rows)

    def remove(self) -> None:
        for lid in self.table.selected_ids():
            self.app.cart.remove(lid)
        self.app.save_cart()
        self.refresh()

    def clear(self) -> None:
        self.app.cart.clear()
        self.app.save_cart()
        self.result.clear()
        self.refresh()

    @busy
    def optimize(self) -> None:
        if not self.app.cart:
            info(self, "The cart is empty.")
            return
        conn = self.app.conn
        wants = [offers_for_listing(conn, lid) for lid in self.app.cart]
        plan = optimize_cart(wants, load_rules(conn), ships_once=ships_once_by_platform(conn))
        e = html.escape
        out = [f"<h3>Total {dollars(plan.total_cents)}"
               + (f" &nbsp;(saves {dollars(plan.savings_cents)} vs. separate orders)" if plan.savings_cents > 0 else "")
               + "</h3>"]
        for g in plan.groups:
            out.append(f"<b>{e(g.seller)}</b> on {e(g.platform)}: items {dollars(g.items_cents)}"
                       f" − discounts {dollars(g.discount_cents)} + shipping {dollars(g.shipping_cents)}"
                       f" = <b>{dollars(g.total_cents)}</b><ul>")
            out += [f"<li>{e(o.title)}: {dollars(o.price_cents)}</li>" for o in g.offers]
            out.append("</ul>")
            if g.applied:
                out.append(f"Deals used: {e(', '.join(g.applied))}<br>")
        if plan.notes:
            out.append("<ul>" + "".join(f"<li>{e(n)}</li>" for n in plan.notes) + "</ul>")
        self.result.setHtml("".join(out))


# ---------------------------------------------------------------------------
# Deal rules
# ---------------------------------------------------------------------------

RULE_LABELS = {
    "percent_off": "Percent off", "amount_off": "Dollars off", "quantity_discount": "Quantity discount",
    "spend_threshold": "Spend threshold", "bundle_price": "Bundle price", "bogo": "Buy X get Y",
    "free_shipping_threshold": "Free shipping threshold",
}
PARAM_FIELDS = {
    "percent_off": [("percent_bps", "Percent off", "percent")],
    "amount_off": [("amount_cents", "Dollars off", "money"), ("min_subtotal_cents", "Minimum order (optional)", "money")],
    "quantity_discount": [("min_qty", "Minimum items", "int"), ("percent_bps", "Percent off", "percent")],
    "spend_threshold": [("threshold_cents", "When the order reaches", "money"), ("amount_cents", "Dollars off", "money")],
    "bundle_price": [("qty", "Items in the bundle", "int"), ("price_cents", "Bundle price", "money")],
    "bogo": [("buy_qty", "Buy", "int"), ("get_qty", "Get", "int"), ("percent_bps", "Percent off the cheaper item(s)", "percent")],
    "free_shipping_threshold": [("threshold_cents", "Free shipping at", "money")],
}


def describe_params(rule_type: str, p: dict) -> str:
    m = lambda k: dollars(p.get(k))  # noqa: E731
    pct = lambda k: percent(p.get(k))  # noqa: E731
    return {
        "percent_off": lambda: f"{pct('percent_bps')} off",
        "amount_off": lambda: f"{m('amount_cents')} off" + (f" orders over {m('min_subtotal_cents')}" if p.get("min_subtotal_cents") else ""),
        "quantity_discount": lambda: f"{pct('percent_bps')} off {p['min_qty']}+ items",
        "spend_threshold": lambda: f"{m('amount_cents')} off at {m('threshold_cents')}",
        "bundle_price": lambda: f"{p['qty']} for {m('price_cents')}",
        "bogo": lambda: f"buy {p['buy_qty']} get {p['get_qty']} {pct('percent_bps')} off",
        "free_shipping_threshold": lambda: f"free shipping at {m('threshold_cents')}",
    }[rule_type]()


class DealsTab(QWidget):
    COLS = ["Active", "Name", "Type", "Applies to", "Deal", "Code", "Stacks", "Priority", "Ends"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.table = DataTable(self.COLS, stretch=4)
        actions, _ = button_row(("Add deal…", self.add), ("Turn on/off", self.toggle), ("Delete", self.delete))
        note = QLabel("Promotions you know about: store sales, seller bundle discounts, coupon codes. "
                      "The cart optimizer applies them. Non-stacking deals: the best one is used. "
                      "Stacking deals combine, lowest priority number first.")
        note.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(note)
        layout.addWidget(self.table)
        layout.addLayout(actions)

    def refresh(self) -> None:
        rows = self.app.conn.execute(
            "SELECT d.*, p.name AS platform FROM deal_rules d LEFT JOIN platforms p ON p.id = d.platform_id ORDER BY d.id DESC"
        ).fetchall()
        self.table.set_rows((r["id"], [
            "yes" if r["active"] else "no", r["name"], RULE_LABELS[r["rule_type"]],
            (r["platform"] or "any platform") + ("" if r["scope"] == "platform" else f", {r['scope']} {r['scope_ref']}"),
            describe_params(r["rule_type"], json.loads(r["params_json"])), r["promo_code"] or "",
            "yes" if r["stackable"] else "no", (str(r["priority"]), r["priority"]), (r["ends_at"] or "")[:10],
        ]) for r in rows)

    def add(self) -> None:
        first = ask(self, "New deal", [("type", "Deal type", "choice", "percent_off", list(RULE_LABELS.items()))])
        if first is None:
            return
        rtype = first["type"]
        fields = [
            ("name", "Name", "text", None),
            ("platform", "Platform", "choice", None, [(None, "Any platform"), *platforms(self.app.conn)]),
            ("scope", "Applies to", "choice", "platform",
             [("platform", "Everything on the platform"), ("seller", "One seller"), ("store", "One store"),
              ("listing", "One listing")]),
            ("scope_ref", "Seller, store, or listing id", "text", None),
            *[(k, label, kind, None) for k, label, kind in PARAM_FIELDS[rtype]],
            ("code", "Promo code (blank = automatic)", "text", None),
            ("stackable", "Stacks with other deals", "check", False),
            ("priority", "Priority (lower first)", "int", 100),
            ("ends", "Ends on (optional)", "date", None),
        ]
        v = ask(self, RULE_LABELS[rtype], fields, required=("name", *[k for k, *_ in PARAM_FIELDS[rtype]
                                                                     if k != "min_subtotal_cents"]))
        if v is None:
            return
        if v["scope"] != "platform" and not v["scope_ref"]:
            error(self, "Enter the seller, store, or listing id this deal applies to.")
            return
        params = {k: v[k] for k in VALID_PARAMS[rtype] | {"min_subtotal_cents"} if v.get(k) is not None}
        try:
            save_rule(self.app.conn, DealRule(
                name=v["name"], rule_type=rtype, params=params, scope=v["scope"],
                scope_ref=v["scope_ref"] if v["scope"] != "platform" else None, platform=v["platform"],
                promo_code=v["code"], stackable=v["stackable"], priority=v["priority"],
            ), ends_at=v["ends"])
        except ValueError as e:
            error(self, str(e))
            return
        self.refresh()

    def toggle(self) -> None:
        for rid in self.table.selected_ids():
            self.app.conn.execute("UPDATE deal_rules SET active = 1 - active WHERE id = ?", (rid,))
        self.app.conn.commit()
        self.refresh()

    def delete(self) -> None:
        self.app.conn.executemany("DELETE FROM deal_rules WHERE id = ?", [(i,) for i in self.table.selected_ids()])
        self.app.conn.commit()
        self.refresh()


# ---------------------------------------------------------------------------
# Flip tracker
# ---------------------------------------------------------------------------

class TrackerTab(QWidget):
    COLS = ["#", "Status", "Title", "Bought", "Cost", "Predicted", "Listed on", "Sold", "Net profit", "Days"]
    MONTH_COLS = ["Month", "Sold", "Revenue", "Selling costs", "Cost of goods", "Net profit", "Avg days"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.table = DataTable(self.COLS, stretch=2)
        self.months = DataTable(self.MONTH_COLS)
        self.accuracy = QLabel()
        self.accuracy.setWordWrap(True)
        actions, _ = button_row(
            ("Add purchase…", self.add), ("Add photos…", self.photos), ("Open photo folder", self.open_photos),
            ("Mark listed…", self.listed), ("Record sale…", self.sold), ("Export CSV for taxes…", self.export),
        )
        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 3)
        layout.addLayout(actions)
        layout.addWidget(QLabel("<b>Monthly totals</b> (by month sold)"))
        layout.addWidget(self.months, 1)
        layout.addWidget(self.accuracy)

    def refresh(self) -> None:
        conn = self.app.conn
        rows = conn.execute(
            """SELECT v.*, s.sale_price_cents,
                      (SELECT GROUP_CONCAT(p.name, ', ') FROM item_listings il JOIN platforms p ON p.id = il.platform_id
                       WHERE il.purchase_id = v.purchase_id AND il.ended_at IS NULL) AS listed_on
               FROM v_flip_pnl v LEFT JOIN sales s ON s.purchase_id = v.purchase_id
               ORDER BY v.purchased_at DESC"""
        ).fetchall()
        self.table.set_rows((r["purchase_id"], [
            (str(r["purchase_id"]), r["purchase_id"]), r["status"], r["title"], r["purchased_at"][:10],
            (dollars(r["cost_basis_cents"]), r["cost_basis_cents"]),
            (dollars(r["predicted_profit_cents"]), r["predicted_profit_cents"]), r["listed_on"] or "",
            ((r["sold_at"] or "")[:10] + (f" for {dollars(r['sale_price_cents'])}" if r["sale_price_cents"] else ""),
             r["sold_at"]),
            (dollars(r["net_profit_cents"]), r["net_profit_cents"]),
            ("" if r["days_held"] is None else str(r["days_held"]), r["days_held"]),
        ]) for r in rows)
        self.months.set_rows((m["month"], [
            m["month"], (str(m["items_sold"]), m["items_sold"]), (dollars(m["gross_revenue_cents"]), m["gross_revenue_cents"]),
            (dollars(m["selling_costs_cents"]), m["selling_costs_cents"]),
            (dollars(m["cost_of_goods_cents"]), m["cost_of_goods_cents"]),
            (dollars(m["net_profit_cents"]), m["net_profit_cents"]), str(m["avg_days_held"] or ""),
        ]) for m in monthly_totals(conn))
        acc = model_accuracy(conn)
        if acc.count == 0:
            self.accuracy.setText("Prediction check: sell a few flips bought through the app to see how accurate "
                                  "its profit estimates are.")
        else:
            bias = acc.mean_error_cents or 0
            lean = "too optimistic" if bias < 0 else "too cautious" if bias > 0 else "on target"
            self.accuracy.setText(
                f"Prediction check over {acc.count} sold flip(s): actual profit differed from predicted by "
                f"{dollars(acc.mean_abs_error_cents)} on average; the model runs {lean} by {dollars(abs(bias))}. "
                f"{acc.within_10_dollars:.0%} were within $10.")

    def _pid(self) -> int | None:
        pid = self.table.selected_id()
        if pid is None:
            info(self, "Select an item first.")
        return pid

    def add(self) -> None:
        v = ask(self, "Add purchase", [
            ("title", "Item", "text", None),
            ("source", "Bought from", "choice", None, [(None, "Thrift store / other"), *platforms(self.app.conn)]),
            ("note", "Where (store, seller)", "text", None),
            ("price", "Price paid", "money", None),
            ("ship", "Shipping paid", "money", 0),
            ("tax", "Sales tax paid", "money", 0),
            ("other", "Other costs (cleaning, repair)", "money", 0),
            ("size", "Size", "text", None),
            ("date", "Date", "date", None),
        ], required=("title", "price"))
        if v is None:
            return
        record_purchase(self.app.conn, title=v["title"], platform_code=v["source"], source_note=v["note"],
                        price_cents=v["price"], inbound_shipping_cents=v["ship"] or 0, tax_paid_cents=v["tax"] or 0,
                        other_cost_cents=v["other"] or 0, size=v["size"], purchased_at=v["date"])
        self.refresh()

    def photos(self) -> None:
        pid = self._pid()
        if pid is None:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Choose photos", "", "Images (*.jpg *.jpeg *.png *.heic *.webp)")
        for f in files:
            add_photo(self.app.conn, pid, f)
        if files:
            self.app.status(f"Added {len(files)} photo(s).")

    def open_photos(self) -> None:
        from ..settings import photo_dir
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        pid = self.table.selected_id()
        folder = photo_dir() / str(pid) if pid is not None else photo_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def listed(self) -> None:
        pid = self._pid()
        if pid is None:
            return
        v = ask(self, "Mark as listed", [
            ("platform", "Listed on", "choice", "ebay", platforms(self.app.conn)),
            ("price", "List price", "money", None),
            ("url", "Listing link", "text", None),
            ("date", "Date", "date", None),
        ], required=("price",))
        if v:
            list_item(self.app.conn, pid, v["platform"], v["price"], url=v["url"], listed_at=v["date"])
            self.refresh()

    def sold(self, pid: int | None = None, platform: str | None = None, price: int | None = None) -> None:
        pid = pid if pid is not None else self._pid()
        if pid is None:
            return
        v = ask(self, "Record sale", [
            ("platform", "Sold on", "choice", platform or "ebay", platforms(self.app.conn)),
            ("price", "Sale price", "money", price),
            ("ship", "Shipping the buyer paid", "money", 0),
            ("fees", "Platform fees (blank = estimate)", "money", None),
            ("label", "Shipping label cost", "money", 0),
            ("supplies", "Supplies", "money", 0),
            ("mtax", "Tax the marketplace collected", "money", 0),
            ("stax", "Tax you collected yourself", "money", 0),
            ("date", "Date", "date", None),
        ], required=("price",))
        if v is None:
            return
        try:
            record_sale(self.app.conn, pid, platform_code=v["platform"], sale_price_cents=v["price"],
                        shipping_charged_cents=v["ship"] or 0, platform_fees_cents=v["fees"],
                        shipping_label_cents=v["label"] or 0, supplies_cents=v["supplies"] or 0,
                        marketplace_tax_cents=v["mtax"] or 0, self_collected_tax_cents=v["stax"] or 0,
                        sold_at=v["date"])
        except FeeScheduleError as e:
            error(self, f"{e} Or enter the fee from your payout.")
            return
        except Exception as e:  # e.g. already sold
            error(self, f"Couldn't record the sale: {e}")
            return
        self.refresh()

    def export(self) -> None:
        year = date.today().year
        path, _ = QFileDialog.getSaveFileName(self, "Export for taxes", f"flips-{year}.csv", "CSV (*.csv)")
        if not path:
            return
        v = ask(self, "Export", [("year", "Year (0 = everything)", "int", year, (0, 2100))])
        if v is None:
            return
        n = export_csv(self.app.conn, path, year=v["year"] or None)
        info(self, f"Wrote {n} row(s) to {path}.")


# ---------------------------------------------------------------------------
# Saved searches and alerts
# ---------------------------------------------------------------------------

class SearchesTab(QWidget):
    COLS = ["Active", "Name", "Search for", "Source", "Max price", "Min profit", "Min score", "Last run"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.table = DataTable(self.COLS, stretch=2)
        actions, _ = button_row(("Add search…", self.add), ("Edit…", self.edit), ("Turn on/off", self.toggle),
                                ("Delete", self.delete), ("Run all now", app.start_refresh))
        box = QGroupBox("Alerts and refresh")
        form = QFormLayout(box)
        self.quiet_start = QTimeEdit(displayFormat="HH:mm")
        self.quiet_end = QTimeEdit(displayFormat="HH:mm")
        self.hours = QSpinBox(minimum=1, maximum=48, suffix=" hours")
        save = QPushButton("Save")
        save.clicked.connect(self.save_settings)
        form.addRow("Quiet hours start", self.quiet_start)
        form.addRow("Quiet hours end", self.quiet_end)
        form.addRow("Search every", self.hours)
        form.addRow(save)
        note = QLabel("Searches run on a timer while the app is open (it keeps running in the system tray). "
                      "New matches pop up as Windows notifications; matches found during quiet hours "
                      "notify after quiet hours end.")
        note.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addLayout(actions)
        layout.addWidget(box)
        layout.addWidget(note)

    def refresh(self) -> None:
        conn = self.app.conn
        rows = conn.execute("SELECT s.*, p.name AS source FROM saved_searches s "
                            "LEFT JOIN platforms p ON p.id = s.platform_id ORDER BY s.id").fetchall()
        self.table.set_rows((r["id"], [
            "yes" if r["active"] else "no", r["name"], r["query"], r["source"] or "all with an API",
            (dollars(r["max_price_cents"]), r["max_price_cents"]), (dollars(r["min_profit_cents"]), r["min_profit_cents"]),
            ("" if r["min_flip_score"] is None else str(r["min_flip_score"]), r["min_flip_score"]),
            (r["last_run_at"] or "never").replace("T", " ").replace("Z", " UTC"),
        ]) for r in rows)
        self.quiet_start.setTime(QTime.fromString(settings.get(conn, "alerts.quiet_start", "22:00"), "HH:mm"))
        self.quiet_end.setTime(QTime.fromString(settings.get(conn, "alerts.quiet_end", "07:00"), "HH:mm"))
        self.hours.setValue(settings.get_int(conn, "refresh.hours", 3))

    def save_settings(self) -> None:
        conn = self.app.conn
        settings.put(conn, "alerts.quiet_start", self.quiet_start.time().toString("HH:mm"))
        settings.put(conn, "alerts.quiet_end", self.quiet_end.time().toString("HH:mm"))
        settings.put(conn, "refresh.hours", self.hours.value())
        self.app.schedule_refresh()
        self.app.status("Saved.")

    def _form(self, r=None):
        api = [(c, n) for c, n in platforms(self.app.conn)
               if self.app.conn.execute("SELECT ingest_method FROM platforms WHERE code = ?", (c,)).fetchone()[0] == "api"]
        return ask(self, "Saved search", [
            ("name", "Name", "text", r["name"] if r else None),
            ("query", "Search for", "text", r["query"] if r else None),
            ("platform", "Source", "choice", r["platform_code"] if r else None, [(None, "All sources with an API"), *api]),
            ("max", "Max price", "money", r["max_price_cents"] if r else None),
            ("profit", "Alert when profit is at least", "money", r["min_profit_cents"] if r else 1500),
            ("score", "…and flip score is at least", "int", r["min_flip_score"] if r else 50, (0, 100)),
        ], required=("name", "query"))

    def add(self) -> None:
        from ..alerts import save_search

        v = self._form()
        if v:
            save_search(self.app.conn, v["name"], v["query"], platform_code=v["platform"], max_price_cents=v["max"],
                        min_profit_cents=v["profit"], min_flip_score=v["score"])
            self.refresh()

    def edit(self) -> None:
        sid = self.table.selected_id()
        if sid is None:
            return
        r = self.app.conn.execute("SELECT s.*, p.code AS platform_code FROM saved_searches s "
                                  "LEFT JOIN platforms p ON p.id = s.platform_id WHERE s.id = ?", (sid,)).fetchone()
        v = self._form(r)
        if v:
            pid = None
            if v["platform"]:
                pid = self.app.conn.execute("SELECT id FROM platforms WHERE code = ?", (v["platform"],)).fetchone()[0]
            self.app.conn.execute(
                "UPDATE saved_searches SET name = ?, query = ?, platform_id = ?, max_price_cents = ?, "
                "min_profit_cents = ?, min_flip_score = ? WHERE id = ?",
                (v["name"], v["query"], pid, v["max"], v["profit"], v["score"], sid))
            self.app.conn.commit()
            self.refresh()

    def toggle(self) -> None:
        for sid in self.table.selected_ids():
            self.app.conn.execute("UPDATE saved_searches SET active = 1 - active WHERE id = ?", (sid,))
        self.app.conn.commit()
        self.refresh()

    def delete(self) -> None:
        self.app.conn.executemany("DELETE FROM saved_searches WHERE id = ?", [(i,) for i in self.table.selected_ids()])
        self.app.conn.commit()
        self.refresh()


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

LISTINGS_TEMPLATE = "title,price,shipping,url,seller,seller_feedback,size,brand,condition,image_url,local_pickup\n"
COMPS_TEMPLATE = "title,sold_price,sold_date,shipping,listed_date\n"


class ImportTab(QWidget):
    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        layout = QVBoxLayout(self)

        box = QGroupBox("Listings from Poshmark, Depop, and other sites without an API")
        v = QVBoxLayout(box)
        self.list_platform = QComboBox()
        row, _ = button_row(QLabel("Platform"), self.list_platform, ("Quick add one…", self.quick_add),
                            ("Import CSV…", self.import_listings), ("Save blank template…", lambda: self.template(LISTINGS_TEMPLATE, "listings-template.csv")))
        v.addLayout(row)
        row, _ = button_row(("Find on Depop…", lambda: self.app.depop_research()))
        v.addLayout(row)
        note = QLabel("Browse the site yourself, then add the listings you're interested in: one at a time "
                      "with Quick add, or many at once from a spreadsheet saved as CSV. Required columns: "
                      "title, price. Optional: shipping, url, seller, seller_feedback, size, brand, condition, "
                      "image_url, local_pickup.")
        note.setWordWrap(True)
        v.addWidget(note)
        layout.addWidget(box)

        box = QGroupBox("Sold prices (comps)")
        v = QVBoxLayout(box)
        self.comp_platform = QComboBox()
        self.comp_source = QComboBox()
        self.comp_source.addItem("My notes", "manual")
        self.comp_source.addItem("eBay Terapeak research", "terapeak")
        row, _ = button_row(QLabel("Sold on"), self.comp_platform, QLabel("From"), self.comp_source,
                            ("Add one sale…", self.add_one_comp), ("Import CSV…", self.import_comps),
                            ("Save blank template…", lambda: self.template(COMPS_TEMPLATE, "sold-template.csv")))
        v.addLayout(row)
        row, _ = button_row(("Get eBay sold prices…", self.ebay_sold))
        v.addLayout(row)
        note = QLabel("Required columns: title, sold_price, sold_date. Optional: shipping, listed_date (for days to "
                      "sell). eBay sold prices through the API need eBay to approve your app for Marketplace "
                      "Insights; until then, research sold listings in Terapeak or eBay's sold search and import them.")
        note.setWordWrap(True)
        v.addWidget(note)
        layout.addWidget(box)

        box = QGroupBox("Brand dictionary")
        v = QVBoxLayout(box)
        row, _ = button_row(("Add brand…", self.add_brand), ("Add model…", self.add_model))
        v.addLayout(row)
        note = QLabel("Brands and models help match titles to comps. Unknown brands still work, matched by "
                      "item type and title words.")
        note.setWordWrap(True)
        v.addWidget(note)
        layout.addWidget(box)
        layout.addStretch(1)

    def refresh(self) -> None:
        if self.list_platform.count():
            return
        for code, name in platforms(self.app.conn):
            if code != "ebay":
                self.list_platform.addItem(name, code)
            self.comp_platform.addItem(name, code)

    def _after_import(self, n: int, problems: list[str]) -> None:
        try:
            Evaluator(self.app.conn).evaluate_all()
        except FeeScheduleError as e:
            problems = [*problems, f"Not scored: {e}"]
        self.app.refresh_all()
        msg = f"Imported {n} row(s)."
        if problems:
            msg += "\n\n" + "\n".join(problems[:20]) + ("\n…" if len(problems) > 20 else "")
        info(self, msg)

    def template(self, text: str, name: str) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save template", name, "CSV (*.csv)")
        if path:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text)

    @busy
    def import_listings(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import listings", "", "CSV (*.csv)")
        if path:
            try:
                self._after_import(*import_listings_csv(self.app.conn, self.list_platform.currentData(), path))
            except (ValueError, UnicodeDecodeError, OSError) as e:
                error(self, f"Couldn't read that file: {e}")

    @busy
    def import_comps(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import sold prices", "", "CSV (*.csv)")
        if path:
            try:
                self._after_import(*import_comps_csv(self.app.conn, self.comp_platform.currentData(), path,
                                                     source=self.comp_source.currentData()))
            except (ValueError, UnicodeDecodeError, OSError) as e:
                error(self, f"Couldn't read that file: {e}")

    def quick_add(self) -> None:
        v = ask(self, f"Add a {self.list_platform.currentText()} listing", [
            ("title", "Title", "text", None), ("price", "Price", "money", None),
            ("ship", "Shipping (blank = unknown)", "money", None), ("url", "Link", "text", None),
            ("seller", "Seller", "text", None), ("feedback", "Seller reviews/feedback count", "text", None),
            ("size", "Size", "text", None), ("brand", "Brand", "text", None), ("image", "Photo link", "text", None),
            ("tag", "Has a photo of the tag/label", "check", True), ("pickup", "Local pickup", "check", False),
        ], required=("title", "price"))
        if v is None:
            return
        quick_add_listing(self.app.conn, self.list_platform.currentData(), title=v["title"], price_cents=v["price"],
                          url=v["url"], shipping_cents=v["ship"], seller=v["seller"], size=v["size"], brand=v["brand"],
                          image_url=v["image"], local_pickup=v["pickup"], has_tag_photo=v["tag"],
                          seller_feedback_count=int(v["feedback"]) if (v["feedback"] or "").isdigit() else None)
        self._after_import(1, [])

    def add_one_comp(self) -> None:
        v = ask(self, "Add a sold comp", [
            ("title", "Title", "text", None), ("price", "Sold price", "money", None),
            ("date", "Sold on", "date", date.today().isoformat()), ("listed", "Listed on (optional)", "date", None),
        ], required=("title", "price"))
        if v:
            n = add_comp(self.app.conn, self.comp_platform.currentData(), title=v["title"], sold_price_cents=v["price"],
                         sold_at=v["date"] or iso(now()), listed_at=v["listed"], source=self.comp_source.currentData())
            self._after_import(n, [])

    @busy
    def ebay_sold(self) -> None:
        from ..ingest import record_sold
        from ..sources.ebay import EbayClient

        creds = settings.get_ebay_credentials()
        if not creds:
            error(self, "Add your eBay keys in Settings first.")
            return
        v = ask(self, "eBay sold prices", [("q", "Search for", "text", None)], required=("q",))
        if not v:
            return
        try:
            client = EbayClient(*creds, sandbox=settings.get_int(self.app.conn, "ebay.sandbox", 0) == 1)
            sold = client.sold(v["q"])
        except SourceError as e:
            error(self, str(e))
            return
        self._after_import(record_sold(self.app.conn, "ebay", sold, source="api"), [])

    def add_brand(self) -> None:
        v = ask(self, "Add brand", [
            ("name", "Brand name", "text", None), ("aliases", "Other spellings (comma separated)", "text", None),
            ("tier", "Tier", "choice", "mid", [(t, t) for t in ("budget", "mid", "premium", "luxury", "unknown")]),
        ], required=("name",))
        if not v:
            return
        conn = self.app.conn
        conn.execute("INSERT OR IGNORE INTO brands (name, tier) VALUES (?, ?)", (v["name"], v["tier"]))
        bid = conn.execute("SELECT id FROM brands WHERE name = ?", (v["name"],)).fetchone()[0]
        for alias in [v["name"], *(v["aliases"] or "").split(",")]:
            if alias.strip():
                conn.execute("INSERT OR REPLACE INTO brand_aliases (alias, brand_id) VALUES (?, ?)",
                             (alias.strip().lower(), bid))
        conn.commit()
        self._reparse()

    def add_model(self) -> None:
        brands = [(r[0], r[1]) for r in self.app.conn.execute("SELECT id, name FROM brands ORDER BY name")]
        v = ask(self, "Add model", [
            ("brand", "Brand", "choice", None, brands), ("name", "Model name", "text", None),
            ("aliases", "How it appears in titles (comma separated)", "text", None),
        ], required=("name",))
        if not v:
            return
        aliases = "|".join(a.strip().lower() for a in [v["name"], *(v["aliases"] or "").split(",")] if a.strip())
        self.app.conn.execute("INSERT OR REPLACE INTO brand_models (brand_id, name, aliases) VALUES (?, ?, ?)",
                              (v["brand"], v["name"], aliases))
        self.app.conn.commit()
        self._reparse()

    @busy
    def _reparse(self) -> None:
        """Re-match stored titles against the updated dictionary, then rescore."""
        from ..matching import TitleParser

        conn = self.app.conn
        parser = TitleParser.from_db(conn)
        for table in ("listings", "sold_comps"):
            for r in conn.execute(f"SELECT id, title FROM {table}").fetchall():
                p = parser.parse(r["title"])
                conn.execute(f"UPDATE {table} SET brand_id = COALESCE(?, brand_id), item_type = COALESCE(?, item_type), "
                             f"model_key = ?, title_tokens = ? WHERE id = ?",
                             (p.brand_id, p.item_type, p.model_key, " ".join(p.tokens), r["id"]))
        conn.commit()
        self._after_import(0, ["Brand dictionary updated and titles re-matched."])


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

FEE_COLS = ["Kind", "From", "To", "Min price", "Max price", "Percent", "Fixed", "On shipping", "On tax", "Verified on", "Note"]


class SettingsTab(QWidget):
    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        layout = QHBoxLayout(self)
        from PySide6.QtWidgets import QScrollArea

        scroll = QScrollArea(widgetResizable=True)
        host = QWidget()
        left = QVBoxLayout(host)
        scroll.setWidget(host)
        layout.addWidget(scroll, 1)
        right = QVBoxLayout()
        layout.addLayout(right, 2)

        box = QGroupBox("Look and layout")
        form = QFormLayout(box)
        row, _ = button_row(("Customize look && layout…", lambda: self.app.customize()))
        form.addRow(row)
        note = QLabel("Theme, accent color, text size, spacing, which tabs show and their order, and Simple mode. "
                      "Also in the View menu (Ctrl+,).")
        note.setWordWrap(True)
        form.addRow(note)
        left.addWidget(box)

        from .. import __version__, winsetup

        box = QGroupBox("Updates and setup")
        form = QFormLayout(box)
        form.addRow("Version", QLabel(__version__))
        self.auto_update = QCheckBox("Check for updates automatically (you choose whether to install)")
        self.auto_update.toggled.connect(lambda on: settings.put(self.app.conn, "update.auto_check", int(on)))
        form.addRow(self.auto_update)
        self.start_with_windows = QCheckBox("Start with Windows (in the tray)")
        self.start_with_windows.setEnabled(winsetup.available())
        self.start_with_windows.toggled.connect(self._set_startup)
        form.addRow(self.start_with_windows)
        row, _ = button_row(("Check for updates", lambda: self.app.check_updates()),
                            ("Setup assistant…", lambda: self.app.setup_assistant()))
        form.addRow(row)
        left.addWidget(box)

        box = QGroupBox("eBay developer keys")
        form = QFormLayout(box)
        self.app_id = QLineEdit()
        self.cert_id = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.sandbox = QCheckBox("Use eBay sandbox (test data)")
        form.addRow("App ID (Client ID)", self.app_id)
        form.addRow("Cert ID (Client Secret)", self.cert_id)
        form.addRow(self.sandbox)
        row, _ = button_row(("Save keys", self.save_keys), ("Test connection", self.test_keys))
        form.addRow(row)
        note = QLabel("Get keys at developer.ebay.com (production keyset). They're stored in Windows Credential "
                      "Manager, not in the app's database.")
        note.setWordWrap(True)
        form.addRow(note)
        left.addWidget(box)

        box = QGroupBox("Profit assumptions")
        form = QFormLayout(box)
        self.sell_platform = QComboBox()
        self.charge_ship = QCheckBox("Buyer pays shipping (off = I offer free shipping)")
        self.purchase_tax = QLineEdit()
        self.buyer_tax = QLineEdit()
        self.supplies = QLineEdit()
        self.lookback = QSpinBox(minimum=7, maximum=365, suffix=" days")
        self.close_to_tray = QCheckBox("Keep running in the tray when the window is closed")
        form.addRow("I resell on", self.sell_platform)
        form.addRow(self.charge_ship)
        form.addRow("Sales tax I pay when buying (%)", self.purchase_tax)
        form.addRow("Typical buyer sales tax (%)", self.buyer_tax)
        form.addRow("Supplies per sale ($)", self.supplies)
        form.addRow("Use comps from the last", self.lookback)
        form.addRow(self.close_to_tray)
        save = QPushButton("Save and rescore")
        save.clicked.connect(self.save_prefs)
        form.addRow(save)
        left.addWidget(box)

        box = QGroupBox("Sell on eBay (your seller account)")
        form = QFormLayout(box)
        self.runame = QLineEdit()
        self.runame.setPlaceholderText("RuName from developer.ebay.com → User Tokens")
        self.ship_zip = QLineEdit()
        self.ship_zip.setPlaceholderText("Ship-from ZIP code")
        self.seller_status = QLabel()
        self.policy_boxes = {k: QComboBox() for k in ("fulfillment", "payment", "return")}
        form.addRow("RuName", self.runame)
        form.addRow("Ship-from ZIP", self.ship_zip)
        form.addRow("Account", self.seller_status)
        row, _ = button_row(("Connect…", self.connect_seller), ("Load policies", self.load_policies),
                            ("Disconnect", self.disconnect_seller))
        form.addRow(row)
        for key, label in (("fulfillment", "Shipping policy"), ("payment", "Payment policy"), ("return", "Return policy")):
            form.addRow(label, self.policy_boxes[key])
        save = QPushButton("Save eBay selling settings")
        save.clicked.connect(self.save_seller)
        form.addRow(save)
        note = QLabel("Lets the Sell tab publish listings, change prices, end listings, and read views for you. "
                      "Your sign-in token is stored in Windows Credential Manager. Only the ZIP is sent as your "
                      "location.")
        note.setWordWrap(True)
        form.addRow(note)
        left.addWidget(box)

        box = QGroupBox("Depop")
        form = QFormLayout(box)
        self.depop_source = QComboBox()
        for code, label in (("auto", "Automatic (Oxylabs if set up, else Parallel)"),
                            ("oxylabs", "Oxylabs: Depop's own search page"),
                            ("parallel", "Parallel: web search sample")):
            self.depop_source.addItem(label, code)
        self.parallel_on = QCheckBox("Include Depop in saved-search runs")
        form.addRow("Search Depop with", self.depop_source)
        form.addRow(self.parallel_on)
        self.oxy_user = QLineEdit(placeholderText="Web Scraper API username")
        self.oxy_pass = QLineEdit(echoMode=QLineEdit.EchoMode.Password, placeholderText="Web Scraper API password")
        form.addRow("Oxylabs user", self.oxy_user)
        form.addRow("Oxylabs password", self.oxy_pass)
        self.oxy_comps = QCheckBox("Also collect eBay sold prices through Oxylabs (one request per search a week)")
        self.oxy_comps.setToolTip("Reads recent eBay sales for each saved search, so the app can estimate profit "
                                  "without eBay's sold-price API. Check that this fits eBay's and Oxylabs' terms.")
        form.addRow(self.oxy_comps)
        self.parallel_key = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.parallel_key.setPlaceholderText("Parallel API key (platform.parallel.ai)")
        self.parallel_max = QSpinBox(minimum=5, maximum=50, suffix=" results per search")
        form.addRow("Parallel API key", self.parallel_key)
        form.addRow("Parallel: up to", self.parallel_max)
        self.depop_status = QLabel()
        self.depop_status.setWordWrap(True)
        form.addRow("Status", self.depop_status)
        row, _ = button_row(("Save", self.save_parallel), ("Test Depop search", self.test_depop),
                            ("Find on Depop…", lambda: self.app.depop_research()))
        form.addRow(row)
        row, _ = button_row(("Remove Oxylabs login", self.clear_oxylabs))
        form.addRow(row)
        note = QLabel("Depop blocks apps from loading its pages directly (it answers \"403 Forbidden\"), so the app "
                      "uses a paid service. <b>Oxylabs</b> loads Depop's real search page for you and returns what "
                      "Depop shows (about a page of results); use the Web Scraper API username and password from "
                      "the Oxylabs dashboard. <b>Parallel</b> searches the web for Depop listings and returns a "
                      "smaller sample. Each search is billed by whichever you use. Either way the app never assumes "
                      "a missing Depop listing sold.")
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.RichText)
        form.addRow(note)
        left.addWidget(box)

        box = QGroupBox("AI listing review (Claude, optional)")
        form = QFormLayout(box)
        self.ai_key = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.ai_key.setPlaceholderText("Leave blank if you've run `ant auth login`")
        self.ai_status = QLabel()
        form.addRow("Anthropic API key", self.ai_key)
        form.addRow("Status", self.ai_status)
        row, _ = button_row(("Save key", self.save_ai_key), ("Remove key", self.clear_ai_key))
        form.addRow(row)
        note = QLabel("The Sell tab's AI opinion sends the draft, its comps summary, and up to 5 photos to Claude. "
                      "Each opinion is a paid API call (usually a few cents). Easiest setup: install Anthropic's "
                      "`ant` tool and run `ant auth login`; or set ANTHROPIC_API_KEY; or paste a key here.")
        note.setWordWrap(True)
        form.addRow(note)
        left.addWidget(box)
        left.addStretch(1)

        box = QGroupBox("Platform fees")
        v = QVBoxLayout(box)
        self.fee_platform = QComboBox()
        self.fee_platform.currentIndexChanged.connect(self.load_fees)
        row, _ = button_row(self.fee_platform, ("Add row", self.add_fee_row), ("Delete row", self.delete_fee_row),
                            ("Mark verified today", self.verify_fees), ("Save fees", self.save_fees))
        v.addLayout(row)
        self.fees = QTableWidget(0, len(FEE_COLS))
        self.fees.setHorizontalHeaderLabels(FEE_COLS)
        self.fees.verticalHeader().setVisible(False)
        v.addWidget(self.fees)
        note = QLabel("Kind: commission, payment_processing, or per_order. Each kind is charged once per sale using "
                      "the row whose price range (min ≤ price < max) covers the sale. When a platform changes its "
                      "fees, set 'To' on the old rows and add new rows, so past sales keep their real fees. "
                      "Check rates on each platform's fee page; rows without a verified date show a warning.")
        note.setWordWrap(True)
        v.addWidget(note)
        right.addWidget(box, 3)

        box = QGroupBox("Shipping label estimates (USPS Ground Advantage)")
        v = QVBoxLayout(box)
        self.rates = QTableWidget(0, 2)
        self.rates.setHorizontalHeaderLabels(["Up to ounces", "Label cost"])
        self.rates.verticalHeader().setVisible(False)
        v.addWidget(self.rates)
        row, _ = button_row(("Save rates", self.save_rates))
        v.addLayout(row)
        right.addWidget(box, 2)
        self._deleted_fee_ids: list[int] = []

    def refresh(self) -> None:
        conn = self.app.conn
        creds = settings.get_ebay_credentials()
        if creds and not self.app_id.text():
            self.app_id.setText(creds[0])
            self.cert_id.setText(creds[1])
        self.sandbox.setChecked(settings.get_int(conn, "ebay.sandbox", 0) == 1)
        if not self.sell_platform.count():
            for code, name in platforms(conn):
                self.sell_platform.addItem(name, code)
                self.fee_platform.addItem(name, code)
        self.sell_platform.setCurrentIndex(max(0, self.sell_platform.findData(settings.get(conn, "sell.platform", "ebay"))))
        self.charge_ship.setChecked(settings.get_int(conn, "sell.charge_shipping", 1) == 1)
        self.purchase_tax.setText(f"{settings.get_int(conn, 'tax.purchase_rate_bps', 0) / 100:g}")
        self.buyer_tax.setText(f"{settings.get_int(conn, 'sell.buyer_tax_bps', 700) / 100:g}")
        self.supplies.setText(f"{settings.get_int(conn, 'profit.default_supplies_cents', 50) / 100:.2f}")
        self.lookback.setValue(settings.get_int(conn, "comps.lookback_days", 90))
        self.close_to_tray.setChecked(settings.get_int(conn, "ui.close_to_tray", 1) == 1)
        self.runame.setText(settings.get(conn, "ebay.runame", "") or "")
        self.ship_zip.setText(settings.get(conn, "ebay.postal_code", "") or "")
        self.seller_status.setText("Connected" if settings.get_ebay_seller_token() else "Not connected")
        for key, box in self.policy_boxes.items():
            saved = settings.get(conn, f"ebay.policy.{key}")
            if saved and box.findData(saved) < 0:
                box.addItem(settings.get(conn, f"ebay.policy.{key}.name", saved) or saved, saved)
            if saved:
                box.setCurrentIndex(box.findData(saved))
        from .. import updater, winsetup

        for box, value in ((self.auto_update, updater.auto_check_on(conn)),
                           (self.start_with_windows, winsetup.starts_with_windows())):
            box.blockSignals(True)
            box.setChecked(value)
            box.blockSignals(False)
        self.parallel_on.setChecked(settings.get_int(conn, "parallel.depop", 1) == 1)
        self.oxy_comps.setChecked(settings.get_int(conn, "comps.oxylabs_ebay", 0) == 1)
        i = self.depop_source.findData(settings.get(conn, "depop.source", "auto") or "auto")
        self.depop_source.setCurrentIndex(max(0, i))
        oxy = settings.get_oxylabs_credentials()
        if oxy and not self.oxy_user.text():
            self.oxy_user.setText(oxy[0])
            self.oxy_pass.setPlaceholderText("Saved (type a new password to replace it)")
        self._depop_status()
        self.parallel_max.setValue(settings.get_int(conn, "parallel.max_results", 20))
        if settings.get_parallel_key() and not self.parallel_key.text():
            self.parallel_key.setPlaceholderText("Saved (type a new key to replace it)")
        from .. import ai

        self.ai_status.setText("Ready" if ai.is_configured() else "Not set up")
        self.load_fees()
        rates = conn.execute("SELECT id, max_ounces, rate_cents FROM shipping_rates "
                             "WHERE service = 'usps_ground_advantage' ORDER BY max_ounces").fetchall()
        self.rates.setRowCount(len(rates))
        for i, r in enumerate(rates):
            a = QTableWidgetItem(str(r["max_ounces"]))
            a.setFlags(a.flags() & ~Qt.ItemFlag.ItemIsEditable)
            a.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.rates.setItem(i, 0, a)
            self.rates.setItem(i, 1, QTableWidgetItem(f"{r['rate_cents'] / 100:.2f}"))

    # -- keys ---------------------------------------------------------------

    def save_keys(self) -> None:
        cid, secret = self.app_id.text().strip(), self.cert_id.text().strip()
        if not cid or not secret:
            error(self, "Enter both the App ID and the Cert ID.")
            return
        try:
            settings.set_ebay_credentials(cid, secret)
        except Exception as e:
            error(self, f"Couldn't save to the credential store: {e}")
            return
        settings.put(self.app.conn, "ebay.sandbox", int(self.sandbox.isChecked()))
        info(self, "eBay keys saved.")

    @busy
    def test_keys(self) -> None:
        from ..sources.base import SearchFilters
        from ..sources.ebay import EbayClient

        cid, secret = self.app_id.text().strip(), self.cert_id.text().strip()
        if not cid or not secret:
            error(self, "Enter both keys first.")
            return
        try:
            found = EbayClient(cid, secret, sandbox=self.sandbox.isChecked()).search("jacket", SearchFilters(limit=3))
        except SourceError as e:
            error(self, str(e))
            return
        info(self, f"Connected to eBay. A test search returned {len(found)} listing(s).")

    # -- eBay seller account ----------------------------------------------------

    def connect_seller(self) -> None:
        from ..selling import ebay_seller

        self.save_seller(quiet=True)
        try:
            seller = ebay_seller(self.app.conn)
            url = seller.consent_url()
        except SourceError as e:
            error(self, str(e))
            return
        open_url(url)
        v = ask(self, "Connect eBay", [("code", "After you agree, paste the address of the page eBay shows", "text",
                                        None)], required=("code",))
        if not v:
            return
        try:
            token = seller.exchange_code(v["code"])
            settings.set_ebay_seller_token(token)
        except SourceError as e:
            error(self, str(e))
            return
        except Exception as e:
            error(self, f"Couldn't save the sign-in: {e}")
            return
        self.seller_status.setText("Connected")
        self.load_policies()

    def disconnect_seller(self) -> None:
        settings.set_ebay_seller_token(None)
        self.seller_status.setText("Not connected")

    @busy
    def load_policies(self) -> None:
        from ..selling import ebay_seller

        try:
            pols = ebay_seller(self.app.conn).policies()
        except SourceError as e:
            error(self, str(e))
            return
        for key, box in self.policy_boxes.items():
            current = box.currentData()
            box.clear()
            for p in pols.get(key, []):
                box.addItem(p.name, p.id)
            if current:
                box.setCurrentIndex(max(0, box.findData(current)))
        if not any(pols.values()):
            info(self, "Your eBay account has no business policies yet. Create them at ebay.com/bp/manage, then "
                 "press Load policies again.")

    def save_seller(self, quiet: bool = False) -> None:
        conn = self.app.conn
        settings.put(conn, "ebay.runame", self.runame.text().strip())
        zip_code = self.ship_zip.text().strip()
        if zip_code and not (zip_code[:5].isdigit() and len(zip_code) in (5, 10)):
            error(self, "Enter a 5-digit ZIP code.")
            return
        settings.put(conn, "ebay.postal_code", zip_code)
        for key, box in self.policy_boxes.items():
            if box.currentData():
                settings.put(conn, f"ebay.policy.{key}", box.currentData())
                settings.put(conn, f"ebay.policy.{key}.name", box.currentText())
        if not quiet:
            info(self, "eBay selling settings saved.")

    # -- Parallel and AI ---------------------------------------------------------

    def _set_startup(self, on: bool) -> None:
        from .. import winsetup

        try:
            winsetup.set_start_with_windows(on)
        except OSError as e:
            error(self, f"Couldn't change the Windows startup setting: {e}")

    def _depop_status(self) -> None:
        client = settings.depop_client(self.app.conn)
        name = type(client).__name__ if client else None
        self.depop_status.setText({"OxylabsDepop": "Using Oxylabs", "ParallelDepop": "Using Parallel"}.get(
            name, "Not set up: add an Oxylabs login or a Parallel key"))

    def clear_oxylabs(self) -> None:
        settings.set_oxylabs_credentials(None, None)
        self.oxy_user.clear()
        self.oxy_pass.clear()
        self.oxy_pass.setPlaceholderText("Web Scraper API password")
        self._depop_status()

    def test_depop(self) -> None:
        from PySide6.QtCore import QThreadPool

        from ..sources.base import SearchFilters
        from .sell_tab import Worker

        self.save_parallel()
        client = settings.depop_client(self.app.conn)
        if client is None:
            error(self, "Add an Oxylabs login or a Parallel key first.")
            return
        self.depop_status.setText("Testing: searching Depop for \"nike\" (one billed request; can take a minute)…")
        worker = Worker(lambda: client.search("nike", SearchFilters(limit=50)))
        worker.signals.done.connect(lambda found: self.depop_status.setText(
            f"Working: {len(found)} Depop listing(s) found for \"nike\"." if found else
            "Connected, but no listings came back. Try Find on Depop with another search."))
        worker.signals.failed.connect(lambda msg: self.depop_status.setText(f"Didn't work: {msg}"))
        QThreadPool.globalInstance().start(worker)

    def save_parallel(self) -> None:
        user, pw = self.oxy_user.text().strip(), self.oxy_pass.text()
        if user and pw:
            try:
                settings.set_oxylabs_credentials(user, pw)
            except Exception as e:
                error(self, f"Couldn't save to the credential store: {e}")
                return
            self.oxy_pass.clear()
            self.oxy_pass.setPlaceholderText("Saved (type a new password to replace it)")
        settings.put(self.app.conn, "depop.source", self.depop_source.currentData())
        settings.put(self.app.conn, "comps.oxylabs_ebay", int(self.oxy_comps.isChecked()))
        key = self.parallel_key.text().strip()
        if key:
            try:
                settings.set_parallel_key(key)
            except Exception as e:
                error(self, f"Couldn't save to the credential store: {e}")
                return
            self.parallel_key.clear()
            self.parallel_key.setPlaceholderText("Saved (type a new key to replace it)")
        settings.put(self.app.conn, "parallel.depop", int(self.parallel_on.isChecked()))
        settings.put(self.app.conn, "parallel.max_results", self.parallel_max.value())
        self._depop_status()
        self.app.status("Depop settings saved.")

    def save_ai_key(self) -> None:
        key = self.ai_key.text().strip()
        if not key:
            error(self, "Paste a key first, or leave it blank and use `ant auth login`.")
            return
        try:
            settings.set_anthropic_key(key)
        except Exception as e:
            error(self, f"Couldn't save to the credential store: {e}")
            return
        self.ai_key.clear()
        self.ai_status.setText("Ready")

    def clear_ai_key(self) -> None:
        settings.set_anthropic_key(None)
        from .. import ai

        self.ai_status.setText("Ready" if ai.is_configured() else "Not set up")

    # -- preferences ----------------------------------------------------------

    def save_prefs(self) -> None:
        conn = self.app.conn
        try:
            values = {
                "tax.purchase_rate_bps": round(float(self.purchase_tax.text() or 0) * 100),
                "sell.buyer_tax_bps": round(float(self.buyer_tax.text() or 0) * 100),
                "profit.default_supplies_cents": round(float(self.supplies.text().lstrip("$") or 0) * 100),
            }
        except ValueError:
            error(self, "Tax rates and supplies must be numbers.")
            return
        for k, val in values.items():
            settings.put(conn, k, val)
        settings.put(conn, "sell.platform", self.sell_platform.currentData())
        settings.put(conn, "sell.charge_shipping", int(self.charge_ship.isChecked()))
        settings.put(conn, "comps.lookback_days", self.lookback.value())
        settings.put(conn, "ui.close_to_tray", int(self.close_to_tray.isChecked()))
        self.app.feed.rescore()

    # -- fees -----------------------------------------------------------------

    def load_fees(self) -> None:
        code = self.fee_platform.currentData()
        if code is None:
            return
        rows = self.app.conn.execute(
            """SELECT f.* FROM fee_schedules f JOIN platforms p ON p.id = f.platform_id WHERE p.code = ?
               ORDER BY f.effective_from DESC, f.fee_kind, f.min_price_cents""", (code,)).fetchall()
        self._deleted_fee_ids = []
        self.fees.setRowCount(0)
        for r in rows:
            self._put_fee_row(r["id"], [
                r["fee_kind"], r["effective_from"], r["effective_to"] or "", f"{r['min_price_cents'] / 100:.2f}",
                "" if r["max_price_cents"] is None else f"{r['max_price_cents'] / 100:.2f}",
                f"{r['percent_bps'] / 100:g}", f"{r['fixed_cents'] / 100:.2f}",
                "yes" if r["applies_to_shipping"] else "no", "yes" if r["applies_to_tax"] else "no",
                r["verified_on"] or "", r["source_note"] or "",
            ])
        self.fees.resizeColumnsToContents()

    def _put_fee_row(self, fid, values) -> None:
        i = self.fees.rowCount()
        self.fees.insertRow(i)
        for c, val in enumerate(values):
            item = QTableWidgetItem(str(val))
            if c == 0:
                item.setData(Qt.ItemDataRole.UserRole, fid)
            self.fees.setItem(i, c, item)

    def add_fee_row(self) -> None:
        self._put_fee_row(None, ["commission", date.today().isoformat(), "", "0.00", "", "0", "0.00", "yes", "no", "", ""])

    def delete_fee_row(self) -> None:
        for r in sorted({i.row() for i in self.fees.selectedIndexes()}, reverse=True):
            fid = self.fees.item(r, 0).data(Qt.ItemDataRole.UserRole)
            if fid is not None:
                self._deleted_fee_ids.append(fid)
            self.fees.removeRow(r)

    def verify_fees(self) -> None:
        rows = sorted({i.row() for i in self.fees.selectedIndexes()}) or range(self.fees.rowCount())
        for r in rows:
            self.fees.setItem(r, 9, QTableWidgetItem(date.today().isoformat()))

    def save_fees(self) -> None:
        from ..imports import parse_money

        conn = self.app.conn
        pid = conn.execute("SELECT id FROM platforms WHERE code = ?", (self.fee_platform.currentData(),)).fetchone()[0]
        parsed = []
        try:
            for r in range(self.fees.rowCount()):
                cell = lambda c: (self.fees.item(r, c).text().strip() if self.fees.item(r, c) else "")  # noqa: E731
                kind = cell(0)
                if kind not in ("commission", "payment_processing", "per_order"):
                    raise ValueError(f"Row {r + 1}: kind must be commission, payment_processing, or per_order")
                for c, label in ((1, "From"), (2, "To"), (9, "Verified on")):
                    if cell(c):
                        date.fromisoformat(cell(c))
                if not cell(1):
                    raise ValueError(f"Row {r + 1}: 'From' date is required")
                parsed.append(dict(
                    id=self.fees.item(r, 0).data(Qt.ItemDataRole.UserRole), kind=kind, frm=cell(1), to=cell(2) or None,
                    lo=parse_money(cell(3)) or 0, hi=parse_money(cell(4)),
                    bps=round(float(cell(5) or 0) * 100), fixed=parse_money(cell(6)) or 0,
                    ship=int(cell(7).lower() in ("yes", "y", "1", "true")), tax=int(cell(8).lower() in ("yes", "y", "1", "true")),
                    verified=cell(9) or None, note=cell(10) or None,
                ))
        except ValueError as e:
            error(self, f"Fees not saved. {e}")
            return
        try:
            with conn:
                conn.executemany("DELETE FROM fee_schedules WHERE id = ?", [(i,) for i in self._deleted_fee_ids])
                for p in parsed:
                    args = (p["kind"], p["frm"], p["to"], p["lo"], p["hi"], p["bps"], p["fixed"], p["ship"], p["tax"],
                            p["verified"], p["note"])
                    if p["id"] is None:
                        conn.execute("""INSERT INTO fee_schedules (fee_kind, effective_from, effective_to, min_price_cents,
                                        max_price_cents, percent_bps, fixed_cents, applies_to_shipping, applies_to_tax,
                                        verified_on, source_note, platform_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                                     (*args, pid))
                    else:
                        conn.execute("""UPDATE fee_schedules SET fee_kind=?, effective_from=?, effective_to=?,
                                        min_price_cents=?, max_price_cents=?, percent_bps=?, fixed_cents=?,
                                        applies_to_shipping=?, applies_to_tax=?, verified_on=?, source_note=? WHERE id=?""",
                                     (*args, p["id"]))
        except Exception as e:
            error(self, f"Fees not saved: {e}")
            return
        self.load_fees()
        self.app.feed.rescore()

    def save_rates(self) -> None:
        from ..imports import parse_money

        updates = []
        for r in range(self.rates.rowCount()):
            cents = parse_money(self.rates.item(r, 1).text())
            if cents is None:
                error(self, f"Row {r + 1}: not a dollar amount.")
                return
            updates.append((cents, self.rates.item(r, 0).data(Qt.ItemDataRole.UserRole)))
        self.app.conn.executemany("UPDATE shipping_rates SET rate_cents = ?, verified_on = date('now') WHERE id = ?", updates)
        self.app.conn.commit()
        self.app.feed.rescore()


__all__ = ["FeedTab", "HotTab", "CartTab", "DealsTab", "TrackerTab", "SearchesTab", "ImportTab", "SettingsTab"]
