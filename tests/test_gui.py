"""Smoke test: the app opens, every tab loads real data, and the main actions run."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from flipfinder.db import connect, init_db  # noqa: E402
from flipfinder.deals import DealRule, save_rule  # noqa: E402
from flipfinder.ingest import ingest_listings, record_sold  # noqa: E402
from flipfinder.sources.base import SoldItem, SourceListing  # noqa: E402
from flipfinder.timeutil import days_ago  # noqa: E402
from flipfinder.tracker import record_purchase  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_app_opens_and_tabs_work(qapp, tmp_path):
    db = str(tmp_path / "app.db")
    c = connect(db)
    init_db(c)
    record_sold(c, "ebay", [SoldItem(f"s{i}", "Carhartt Detroit Jacket L", p, days_ago(i + 1))
                            for i, p in enumerate([9000, 9500, 10000, 11000])])
    ingest_listings(c, "ebay", [SourceListing("a", "Carhartt Detroit Jacket L", 4000, shipping_cents=900,
                                              seller_name="anna"),
                                SourceListing("b", "Carhartt Detroit Jacket M", 4200, shipping_cents=900,
                                              seller_name="anna")])
    save_rule(c, DealRule("anna 2+", "quantity_discount", {"min_qty": 2, "percent_bps": 1000}, scope="seller",
                          scope_ref="anna"))
    record_purchase(c, title="Thrift flannel", price_cents=500)
    c.close()

    from flipfinder.gui.main import MainWindow

    w = MainWindow(db)
    try:
        w.feed.rescore()
        assert w.feed.table.rowCount() == 2
        assert w.feed.table.item(0, 0).text() != ""  # scored
        w.feed.table.selectRow(0)
        assert "Comps: 4 sales" in w.feed.details.toPlainText()
        w.feed.table.selectAll()
        w.feed.add_to_cart()
        assert len(w.cart) == 2
        w.cart_tab.refresh()
        w.cart_tab.optimize()
        assert "anna 2+" in w.cart_tab.result.toPlainText()
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            w.tabs.currentWidget().refresh()
        assert w.tracker.table.rowCount() == 1
        assert w.deals.table.rowCount() == 1
        assert w.settings_tab.fees.rowCount() == 4  # eBay rows
    finally:
        w._quitting = True
        w.close()
