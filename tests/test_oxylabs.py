import base64
import json

import pytest

from flipfinder import settings
from flipfinder.cli import main as cli
from flipfinder.sources.base import SearchFilters, SourceError
from flipfinder.sources.oxylabs import OxylabsDepop, parse_search_page, search_url, title_from_slug
from flipfinder.sources.parallel import ParallelDepop

PRODUCTS = [
    {"id": 1, "slug": "vintagebob-carhartt-detroit-jacket-brown-a1b2", "status": "ONSALE",
     "price": {"priceAmount": "85.00", "currencyName": "USD", "nationalShippingCost": "8.00"},
     "preview": {"150": "https://media.depop.com/a/P1.jpg"}, "sizes": ["L"], "brandName": "Carhartt"},
    {"id": 2, "slug": "shopsue-carhartt-chore-coat-c3d4", "status": "ONSALE",
     "price": {"priceAmount": "60.00", "discountedPriceAmount": "48.00", "currencyName": "USD"},
     "preview": {"150": "https://media.depop.com/b/P1.jpg"}, "sizes": ["M"]},
    {"id": 3, "slug": "gone-carhartt-vest-e5f6", "status": "SOLD",
     "price": {"priceAmount": "30.00", "currencyName": "USD"}},
    {"id": 4, "slug": "uk-carhartt-hoodie-0a0b", "price": {"priceAmount": "25.00", "currencyName": "GBP"}},
]
CATEGORY = {"slug": "mens-jackets", "name": "Jackets"}   # has a slug but no price: not a listing


def next_data_page() -> str:
    data = {"props": {"pageProps": {"categories": [CATEGORY], "initialData": {"products": PRODUCTS}}}}
    return (f"<html><body><div id='root'></div><script id=\"__NEXT_DATA__\" type=\"application/json\">"
            f"{json.dumps(data)}</script></body></html>")


def app_router_page() -> str:
    payload = "5:" + json.dumps({"products": PRODUCTS[:2]}) + "\n"
    return f"<html><script>self.__next_f.push([1, {json.dumps(payload)}])</script></html>"


def cards_page() -> str:
    return """<ul>
      <li><a href="/products/vintagebob-carhartt-detroit-jacket-brown-a1b2/"><img alt="Vintage Carhartt Detroit
        jacket, blanket lined, size L" src="https://media.depop.com/a/P1.jpg"></a><p>$85.00</p><p>L</p></li>
      <li><a href="/products/shopsue-carhartt-chore-coat-c3d4/"><img src="https://media.depop.com/b/P1.jpg"></a>
        <p><s>$60.00</s></p><p>$48.00</p></li>
      <li><a href="/products/gone-carhartt-vest-e5f6/"><img alt="Carhartt vest"></a><p>Sold</p><p>$30.00</p></li>
      <li><a href="/products/noprice-thing-9999/"></a></li>
    </ul>"""


@pytest.mark.parametrize("page", [next_data_page(), app_router_page()])
def test_parses_embedded_data(page):
    found = {f.external_id: f for f in parse_search_page(page)}
    assert set(found) == {"vintagebob-carhartt-detroit-jacket-brown-a1b2", "shopsue-carhartt-chore-coat-c3d4"}
    a = found["vintagebob-carhartt-detroit-jacket-brown-a1b2"]
    assert a.price_cents == 8500 and a.shipping_cents == 800 and a.size == "L" and a.brand == "Carhartt"
    assert a.url == "https://www.depop.com/products/vintagebob-carhartt-detroit-jacket-brown-a1b2/"
    assert a.image_url == "https://media.depop.com/a/P1.jpg"
    assert a.title == "vintagebob carhartt detroit jacket brown"   # no description in the data: from the slug
    assert found["shopsue-carhartt-chore-coat-c3d4"].price_cents == 4800   # the discounted price


def test_parses_product_cards_when_no_data():
    found = {f.external_id: f for f in parse_search_page(cards_page())}
    assert set(found) == {"vintagebob-carhartt-detroit-jacket-brown-a1b2", "shopsue-carhartt-chore-coat-c3d4"}
    a = found["vintagebob-carhartt-detroit-jacket-brown-a1b2"]
    assert a.title == "Vintage Carhartt Detroit jacket, blanket lined, size L" and a.price_cents == 8500
    assert a.raw["price_from_page"] is True
    assert found["shopsue-carhartt-chore-coat-c3d4"].price_cents == 4800
    assert title_from_slug("shopsue-carhartt-chore-coat-c3d4") == "shopsue carhartt chore coat"


def fake_http(status=200, content=None, code=200, calls=None):
    def http(url, headers, body):
        if calls is not None:
            calls.append((url, headers, json.loads(body)))
        if status != 200:
            return status, {"message": "nope"}
        return 200, {"results": [{"content": content if content is not None else next_data_page(),
                                  "status_code": code, "url": "x"}]}
    return http


def test_search_sends_the_depop_page_to_oxylabs_and_filters():
    calls = []
    client = OxylabsDepop("user", "pw", http=fake_http(calls=calls))
    found = client.search("carhartt jacket", SearchFilters(max_price_cents=6000))
    assert [f.price_cents for f in found] == [4800]
    url, headers, body = calls[0]
    assert url == "https://realtime.oxylabs.io/v1/queries"
    assert headers["Authorization"] == "Basic " + base64.b64encode(b"user:pw").decode()
    assert body == {"source": "universal", "url": search_url("carhartt jacket"), "geo_location": "United States",
                    "render": "html"}
    assert body["url"] == "https://www.depop.com/search/?q=carhartt+jacket"
    assert OxylabsDepop.exhaustive is False


@pytest.mark.parametrize("http,msg", [
    (fake_http(status=401), "username or password"),
    (fake_http(status=500), r"failed \(500\)"),
    (fake_http(code=403), "Depop answered 403"),
    (fake_http(content="<html>nothing here</html>"), "no listings the app could read"),
])
def test_errors_are_explained(http, msg):
    with pytest.raises(SourceError, match=msg):
        OxylabsDepop("u", "p", http=http).search("x", SearchFilters())


def test_depop_source_choice(conn, monkeypatch):
    assert settings.depop_client(conn) is None
    monkeypatch.setenv("PARALLEL_API_KEY", "k")
    assert isinstance(settings.depop_client(conn), ParallelDepop)
    monkeypatch.setenv("OXYLABS_USERNAME", "u")
    monkeypatch.setenv("OXYLABS_PASSWORD", "p")
    assert isinstance(settings.depop_client(conn), OxylabsDepop)          # automatic prefers Oxylabs
    settings.put(conn, "depop.source", "parallel")
    assert isinstance(settings.depop_client(conn), ParallelDepop)
    settings.put(conn, "depop.source", "oxylabs")
    monkeypatch.delenv("OXYLABS_PASSWORD")
    assert settings.depop_client(conn) is None

    from flipfinder.alerts import build_adapters

    settings.put(conn, "depop.source", "auto")
    monkeypatch.setenv("OXYLABS_PASSWORD", "p")
    assert isinstance(build_adapters(conn)["depop"], OxylabsDepop)
    settings.put(conn, "parallel.depop", 0)
    assert "depop" not in build_adapters(conn)


def test_cli_depop(tmp_path, monkeypatch, capsys):
    db = str(tmp_path / "c.db")
    assert cli(["--db", db, "depop", "carhartt"]) == 2
    monkeypatch.setattr(settings, "depop_client", lambda conn: OxylabsDepop("u", "p", http=fake_http()))
    assert cli(["--db", db, "depop", "carhartt", "--add"]) == 0
    out = capsys.readouterr().out
    assert "$   85.00" in out and "2 listing(s) via Oxylabs" in out and "Added to Deals" in out
    from flipfinder.db import connect

    assert connect(db).execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 2
