import json

import pytest

from flipfinder import settings
from flipfinder.alerts import CycleReport, last_report, refresh_sold_comps, run_cycle, save_search
from flipfinder.diagnose import deal_issues
from flipfinder.sources.base import SoldItem, SourceError
from flipfinder.sources.ebay_sold_page import OxylabsEbaySold, parse_sold_page, sold_search_url

# Two layouts eBay has used for search results: classic "s-item" cards and newer "s-card" cards.
CLASSIC = """
<ul class="srp-results">
<li class="s-item s-item__pl-on-bottom"><a href="https://www.ebay.com/itm/123456?x=1" class="s-item__link">
  <div class="s-item__title"><span role="heading">Shop on eBay</span></div><span class="s-item__price">$20.00</span></a></li>
<li class="s-item s-item__pl-on-bottom" id="item1"><div class="s-item__caption"><span class="s-item__caption--signal POSITIVE"><span>Sold  Nov 28, 2026</span></span></div>
  <a href="https://www.ebay.com/itm/226001112222?hash=abc" class="s-item__link">
  <div class="s-item__title"><span role="heading" aria-level="3"><span class="LIGHT_HIGHLIGHT">New Listing</span>Carhartt Detroit Jacket Blanket Lined Brown Duck Men's L</span></div></a>
  <div class="s-item__details"><span class="s-item__price"><span class="POSITIVE">$94.99</span></span>
  <span class="s-item__shipping s-item__logisticsCost">+$12.40 delivery</span></div></li>
<li class="s-item" id="item2"><span class="POSITIVE">Sold  Nov 27, 2026</span>
  <a href="https://www.ebay.com/itm/226003334444"><div class="s-item__title"><span>Carhartt Detroit Jacket J97 Large</span></div></a>
  <span class="s-item__price"><span class="STRIKETHROUGH POSITIVE ITALIC">$120.00</span></span><span>Best offer accepted</span></li>
<li class="s-item" id="item3"><span class="POSITIVE">Sold  Nov 26, 2026</span>
  <a href="https://www.ebay.com/itm/226005556666"><div class="s-item__title"><span>Carhartt Detroit Jacket Lot Sizes</span></div></a>
  <span class="s-item__price"><span class="POSITIVE">$40.00</span> to <span class="POSITIVE">$60.00</span></span></li>
<li class="s-item" id="item4"><span class="POSITIVE">Sold  Nov 25, 2026</span>
  <a href="https://www.ebay.com/itm/226007778888"><div class="s-item__title"><span>Carhartt Detroit Jacket Canada</span></div></a>
  <span class="s-item__price"><span class="POSITIVE">C $90.00</span></span></li>
</ul>"""

CARDS = """
<ul class="srp-results srp-list">
<li data-listingid="236001112222" class="s-card s-card--horizontal"><div class="s-card__caption"><span class="su-styled-text positive default">Sold  Dec 1, 2026</span></div>
  <a class="su-link" href="https://www.ebay.com/itm/236001112222?_skw=carhartt"><div class="s-card__title"><span class="su-styled-text primary default">Vintage Carhartt Detroit Jacket Made in USA XL</span><span class="clipped">Opens in a new window or tab</span></div></a>
  <img alt="Vintage Carhartt Detroit Jacket Made in USA XL" src="https://i.ebayimg.com/x.jpg">
  <div class="s-card__attribute-row"><span class="su-styled-text positive bold large-1 s-card__price">$1,105.00</span></div>
  <div class="s-card__attribute-row"><span>Free delivery</span></div></li>
<li data-listingid="236003334444" class="s-card"><div class="s-card__caption"><span>Sold  Nov 30, 2026</span></div>
  <a href="https://www.ebay.com/itm/236003334444"><div class="s-card__title"><span>Carhartt Detroit J001 Brown</span></div></a>
  <span class="su-styled-text positive bold s-card__price">$75.00</span></li>
</ul>"""


def test_reads_classic_sold_cards():
    items = parse_sold_page(CLASSIC)
    assert [(i.external_id, i.sold_price_cents, i.sold_at, i.shipping_cents) for i in items] == \
        [("226001112222", 9499, "2026-11-28", 1240)]
    assert items[0].title == "Carhartt Detroit Jacket Blanket Lined Brown Duck Men's L"   # "New Listing" removed


def test_reads_newer_card_layout():
    items = {i.external_id: i for i in parse_sold_page(CARDS)}
    a = items["236001112222"]
    assert a.title == "Vintage Carhartt Detroit Jacket Made in USA XL" and a.sold_price_cents == 110500
    assert a.sold_at == "2026-12-01" and a.shipping_cents == 0
    assert items["236003334444"].sold_price_cents == 7500 and items["236003334444"].shipping_cents is None


def test_sold_url_and_fetch():
    url = sold_search_url("carhartt detroit jacket")
    assert url.startswith("https://www.ebay.com/sch/i.html?_nkw=carhartt+detroit+jacket&LH_Sold=1&LH_Complete=1")
    sent = []

    def http(endpoint, headers, body):
        sent.append(json.loads(body))
        return 200, {"results": [{"content": CARDS, "status_code": 200}]}

    assert len(OxylabsEbaySold("u", "p", http=http).sold("carhartt detroit jacket")) == 2
    assert "render" not in sent[0]            # plain HTML: no browser rendering, cheaper
    blocked = OxylabsEbaySold("u", "p", http=lambda *a: (200, {"results": [{"content": "<html>Pardon</html>"}]}))
    with pytest.raises(SourceError, match="couldn't read"):
        blocked.sold("x")
    empty = OxylabsEbaySold("u", "p", http=lambda *a: (200, {"results": [{"content": "No exact matches found"}]}))
    assert empty.sold("x") == []


class FakeSold:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def sold(self, query):
        self.calls.append(query)
        if self.fail:
            raise SourceError("blocked")
        return [SoldItem(f"{query}-{i}", f"Carhartt Detroit Jacket {i}", 9000 + i * 100, "2026-12-01")
                for i in range(4)]


def test_sold_prices_are_fetched_once_a_week_per_search(conn):
    save_search(conn, "Detroit", "carhartt detroit jacket")
    save_search(conn, "Chore", "carhartt chore coat")
    src = FakeSold()
    report = run_cycle(conn, {}, sold_source=src, hash_images=False)
    assert src.calls == ["carhartt detroit jacket", "carhartt chore coat"] and report.comps_added == 8
    run_cycle(conn, {}, sold_source=src, hash_images=False)
    assert len(src.calls) == 2                                   # not again within the week
    assert conn.execute("SELECT COUNT(*) FROM sold_comps WHERE source = 'api'").fetchone()[0] == 8
    assert last_report(conn)["comps_added"] == 0

    r = CycleReport()
    settings.put(conn, "comps.fetched.1", "")
    refresh_sold_comps(conn, FakeSold(fail=True), conn.execute("SELECT * FROM saved_searches").fetchall(), r)
    assert r.errors == ["Sold prices for Detroit: blocked"]


def test_diagnosis_explains_each_missing_piece(conn, monkeypatch):
    titles = [i.title for i in deal_issues(conn)]
    assert titles[:2] == ["Nowhere to search yet", "No saved searches"]
    assert any("sold price" in t for t in titles)

    monkeypatch.setenv("EBAY_CLIENT_ID", "a")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "b")
    save_search(conn, "Detroit", "carhartt detroit jacket", max_price_cents=6000)
    titles = [i.title for i in deal_issues(conn)]
    assert "Nowhere to search yet" not in titles and "Searches haven't run yet" in titles

    run_cycle(conn, {"ebay": type("Broken", (), {"search": lambda self, q, f: (_ for _ in ()).throw(
        SourceError("eBay rejected the keys"))})()}, hash_images=False)
    issue = next(i for i in deal_issues(conn) if "problem" in i.title)
    assert "eBay rejected the keys" in issue.detail and issue.actions == (("Search again", "run"),)

    # sold prices: point at Oxylabs collection when it's available
    monkeypatch.setenv("OXYLABS_USERNAME", "u")
    monkeypatch.setenv("OXYLABS_PASSWORD", "p")
    comps = next(i for i in deal_issues(conn) if "sold price" in i.title)
    assert comps.actions[0] == ("Collect eBay sold prices", "auto_comps")
    assert settings.ebay_sold_client(conn) is None
    settings.put(conn, "comps.oxylabs_ebay", 1)
    assert isinstance(settings.ebay_sold_client(conn), OxylabsEbaySold)
    assert next(i for i in deal_issues(conn) if "sold price" in i.title).actions[0] == ("Search now", "run")
