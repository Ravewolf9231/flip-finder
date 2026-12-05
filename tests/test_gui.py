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


def test_sell_today_and_customize(qapp, tmp_path):
    from PIL import Image

    from flipfinder import selling
    from flipfinder.gui import theme
    from flipfinder.tracker import add_photo

    db = str(tmp_path / "sell.db")
    c = connect(db)
    init_db(c)
    record_sold(c, "ebay", [SoldItem(f"s{i}", "Carhartt Detroit Jacket Blanket Lined L", p, days_ago(i + 1))
                            for i, p in enumerate([9000, 9500, 10000, 11000])])
    pid = record_purchase(c, title="carhartt detroit jacket L", price_cents=2500)
    img = tmp_path / "front.jpg"
    Image.new("RGB", (1200, 1200), (140, 140, 140)).save(img)
    add_photo(c, pid, img)
    c.close()

    from flipfinder.gui.main import MainWindow

    w = MainWindow(db)
    try:
        # Today: the new item shows up as something to list, and double-click jumps to Sell
        w.go("today")
        w.today.refresh()
        assert any("List: carhartt" in w.today.todo.item(r, 1).text() for r in range(w.today.todo.rowCount()))

        # Sell: pick the item, get a live review, save, and mark it listed
        w.go("sell", pid)
        assert w.sell.draft is not None and w.sell.draft.purchase_id == pid
        assert w.sell.title.text() == "Carhartt Detroit Jacket Size L"
        assert "/ 100" in w.sell.score.text()
        assert "Blanket Lined" in w.sell.suggested_title.text()
        w.sell.use_suggested_title()
        w.sell.run_review()
        assert "Title" in w.sell.tips.toPlainText()
        assert w.sell.where.rowCount() >= 3
        draft_id = w.sell.save(quiet=True)
        selling.mark_listed(w.conn, draft_id, url="https://example.com/x")
        w.sell.refresh()
        assert w.sell.live.rowCount() == 1 and w.sell.inventory.rowCount() == 0
        w.sell.live.selectRow(0)
        assert "FRESH" in w.sell.score.text()

        # Customize: simple mode trims the tabs; dark theme applies; the choice persists
        prefs = theme.load(w.conn)
        prefs.simple_mode = True
        prefs.theme = "dark"
        prefs.font_pt = 12
        w.apply_prefs(prefs)
        theme.save(w.conn, prefs)
        assert w.tabs.count() == len(theme.SIMPLE_TABS)
        assert qapp.palette().window().color().lightness() < 80
        assert qapp.font().pointSize() == 12
        prefs = theme.load(w.conn)
        prefs.simple_mode = False
        prefs.hidden = ["cart", "settings"]   # settings can't be hidden
        prefs.tab_order = ["sell", "today"]
        w.apply_prefs(prefs)
        assert w.tabs.tabText(0) == "Sell" and w.tabs.tabText(1) == "Today"
        assert w.tabs.indexOf(w.cart_tab) < 0 and w.tabs.indexOf(w.settings_tab) >= 0
        w.go("cart")  # a hidden tab still opens when you ask for it
        assert w.tabs.currentWidget() is w.cart_tab
        w.apply_prefs(theme.reset(w.conn))
        assert w.tabs.count() == len(theme.TABS)
    finally:
        w._quitting = True
        w.close()


def test_sell_step_by_step(qapp, tmp_path, monkeypatch):
    from PIL import Image

    from flipfinder.gui import sell_tab, wizard
    from flipfinder.tracker import add_photo

    db = str(tmp_path / "wiz.db")
    c = connect(db)
    init_db(c)
    record_sold(c, "ebay", [SoldItem(f"s{i}", "Carhartt Detroit Jacket Blanket Lined L", p, days_ago(i + 1))
                            for i, p in enumerate([9000, 9500, 10000, 11000])])
    pid = record_purchase(c, title="carhartt detroit jacket L", price_cents=2500)
    nxt = record_purchase(c, title="levis 501 jeans 32x30", price_cents=900)
    img = tmp_path / "front.jpg"
    Image.new("RGB", (1200, 1200), (140, 140, 140)).save(img)
    add_photo(c, pid, img)
    c.close()

    from flipfinder.gui.main import MainWindow

    opened = []
    monkeypatch.setattr(wizard.SellWizard, "exec", lambda self: opened.append(self.draft.purchase_id) or 0)
    w = MainWindow(db)
    try:
        # Today's to-dos and the Sell tab both lead into the wizard
        w.today.refresh()
        from flipfinder import daily

        todo = next(t for t in daily.todos(w.conn) if t.ref == pid)
        assert todo.tab == "sell_wizard"
        w.go("sell_wizard", pid)
        w.sell.focus_purchase(pid)
        w.sell.open_wizard()
        assert opened == [pid, pid]
        assert "Take the photos" in w.sell.steps_view.toPlainText()

        wiz = wizard.SellWizard(w, pid)
        assert wiz.stack.currentIndex() == wizard.PAGES.index("photos")   # one photo, no tag yet
        assert "Step 1 of 7" in wiz.heading.text()
        for i in range(len(wizard.PAGES)):
            wiz.go(i)
        wiz.go(wizard.PAGES.index("details"))
        wiz.brand.setText("Carhartt")
        wiz.color.setText("Brown")
        wiz.go(wizard.PAGES.index("price"))
        assert wiz.price_options["market"].isVisible() or wiz.price_options["market"].text()
        wiz.custom_price.setText("88")
        wiz._price_changed()
        assert "profit" in wiz.payout.text()
        wiz.go(wizard.PAGES.index("words"))
        assert wiz.draft.price_cents == 8800
        assert wiz.title.text()

        wiz.go(wizard.PAGES.index("where"))
        wiz._switch_platform("poshmark")
        assert wiz.draft.platform == "poshmark" and wiz.draft.price_cents == 8800 and wiz.draft.color == "Brown"
        wiz.go(wizard.PAGES.index("post"))
        assert "Posting on Poshmark" in wiz.post_steps.toPlainText()
        assert wiz.publish.isHidden()
        wiz.link.setText("https://poshmark.com/listing/x")
        wiz._posted()
        assert wiz.listed and wiz.stack.currentIndex() == wizard.PAGES.index("done")
        assert w.conn.execute("SELECT status FROM purchases WHERE id = ?", (pid,)).fetchone()[0] == "listed"
        wiz._another()
        assert opened[-1] == nxt

        # recording the sale shows the shipping steps
        shown = []
        monkeypatch.setattr(sell_tab, "ship_steps_dialog", lambda *a: shown.append(a))
        from flipfinder.tracker import record_sale

        monkeypatch.setattr(w.tracker, "sold", lambda pid, platform, price: record_sale(
            w.conn, pid, platform_code=platform, sale_price_cents=price))
        w.sell.refresh()
        w.sell.live.selectRow(0)
        w.sell.record_sale()
        assert shown and shown[0][2] == "Poshmark"
    finally:
        w._quitting = True
        w.close()


def test_setup_assistant_and_updates(qapp, tmp_path, monkeypatch):
    from flipfinder import quickstart, settings, updater
    from flipfinder.gui import updates
    from flipfinder.gui.main import MainWindow
    from flipfinder.gui import setup_assistant
    from flipfinder.gui.setup_assistant import SetupAssistant

    problems = []
    monkeypatch.setattr(setup_assistant, "error", lambda parent, msg: problems.append(msg))
    saved = {}
    monkeypatch.setattr(settings, "set_ebay_credentials", lambda a, b: saved.update(ebay=(a, b)))
    monkeypatch.setattr(settings, "get_ebay_credentials", lambda: saved.get("ebay"))
    w = MainWindow(str(tmp_path / "setup.db"))
    try:
        assert quickstart.needs_setup(w.conn)
        wiz = SetupAssistant(w)
        wiz.show()
        wiz.next()                                        # welcome → you
        wiz.you.platform.setCurrentIndex(wiz.you.platform.findData("depop"))
        wiz.you.zip.setText("bad")
        wiz.next()
        assert wiz.currentPage() is wiz.you and "ZIP" in problems[-1]   # bad ZIP keeps you on the page
        wiz.you.zip.setText("43215")
        wiz.next()
        assert wiz.currentPage() is wiz.searches and settings.get(w.conn, "sell.platform") == "depop"
        checked = [s for cb, s in wiz.searches.boxes if cb.isChecked()]
        assert len(checked) == len(quickstart.DEFAULT_PICKS)
        wiz.searches.custom.setPlainText("filson tin cloth")
        wiz.searches.custom_max.setText("45")
        wiz.next()
        assert wiz.searches.added == 6
        wiz.accounts.ebay_id.setText("app-id")
        wiz.next()
        assert wiz.currentPage() is wiz.accounts and "both" in problems[-1]   # needs both eBay keys
        wiz.accounts.ebay_secret.setText("cert-id")
        wiz.next()
        assert saved["ebay"] == ("app-id", "cert-id")
        wiz.background.hours.setValue(4)
        wiz.background.updates.setChecked(False)
        wiz.next()
        assert settings.get_int(w.conn, "refresh.hours", 0) == 4 and not updater.auto_check_on(w.conn)
        text = wiz.done_page.summary.text()
        assert "6 deal search(es) saved" in text and "eBay connected" in text
        started = []
        monkeypatch.setattr(w, "start_refresh", lambda: started.append(1))
        wiz.done_page.search_now.setChecked(True)
        wiz.accept()
        assert started and not quickstart.needs_setup(w.conn)
        assert w.searches.table.rowCount() == 6

        # an update you put off stays one click away; skipping hides it until you ask
        release = updater.latest_release(lambda url: {
            "body": "- New", "assets": [
                {"name": "FlipFinder-Setup-9.9.9.exe", "browser_download_url": "https://e.test/s.exe", "size": 1},
                {"name": "SHA256SUMS.txt", "browser_download_url": "https://e.test/sums"}]})
        w.set_pending_update(release)
        assert w.update_button.isVisibleTo(w) and "9.9.9" in w.update_button.text()
        dlg = updates.UpdateDialog(w, release)
        assert "New" in dlg.findChildren(updates.QTextBrowser)[0].toPlainText()
        shown = []
        monkeypatch.setattr(updates, "info", lambda parent, msg: shown.append(msg))
        dlg.update_now()                                     # tests run from source: explains git pull
        assert shown and "git pull" in shown[0]
        dlg.skip()
        assert settings.get(w.conn, "update.skipped") == "9.9.9" and not w.update_button.isVisibleTo(w)
    finally:
        w._quitting = True
        w.close()


def test_deals_tab_explains_why_it_is_empty(qapp, tmp_path, monkeypatch):
    from flipfinder import settings
    from flipfinder.gui.main import MainWindow

    w = MainWindow(str(tmp_path / "empty.db"))
    try:
        w.feed.refresh()
        assert w.feed.help_box.isVisibleTo(w.feed)
        text = " ".join(lbl.text() for lbl in w.feed.help_box.findChildren(QtWidgets.QLabel))
        assert "Nowhere to search yet" in text and "No saved searches" in text
        buttons = {b.text() for b in w.feed.help_box.findChildren(QtWidgets.QPushButton)}
        assert {"Add eBay keys", "Pick searches"} <= buttons
        w.fix("settings")
        assert w.tabs.currentWidget() is w.settings_tab
        runs = []
        monkeypatch.setattr(w, "start_refresh", lambda: runs.append(1))
        w.fix("auto_comps")
        assert settings.get_int(w.conn, "comps.oxylabs_ebay", 0) == 1 and runs == [1]
        w.today.refresh()
        assert any("Nowhere to search yet" in w.today.todo.item(r, 1).text() for r in range(w.today.todo.rowCount()))
    finally:
        w._quitting = True
        w.close()
