"""eBay selling, Parallel (Depop), and Claude, each against a fake server: no network, no charges."""

import json
import urllib.parse
from datetime import date
from types import SimpleNamespace

import pytest
from PIL import Image

from flipfinder import ai, selling, settings
from flipfinder.alerts import run_cycle, save_search
from flipfinder.ingest import sweep_gone
from flipfinder.sources.base import SearchFilters, SourceError
from flipfinder.sources.ebay_sell import EbaySeller, Response, extract_code
from flipfinder.sources.parallel import ParallelDepop, depop_id, price_from_text
from flipfinder.tracker import add_photo, record_purchase


class FakeEbay:
    def __init__(self, routes):
        self.routes = routes   # (method, path prefix) -> Response or callable(url, body) -> Response
        self.calls = []

    def __call__(self, method, url, headers, body):
        path = urllib.parse.urlparse(url).path
        self.calls.append((method, path, headers, body))
        if path.endswith("/oauth2/token"):
            return Response(200, {"access_token": "user-token", "expires_in": 7200, "refresh_token": "refresh-1"}, {})
        for (m, prefix), resp in self.routes.items():
            if m == method and path.startswith(prefix):
                return resp(url, body) if callable(resp) else resp
        raise AssertionError(f"unexpected call {method} {path}")


def test_consent_url_and_code_exchange():
    fake = FakeEbay({})
    s = EbaySeller("app-id", "cert", runame="My-RuName", http=fake)
    url = s.consent_url(state="xyz")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith("https://auth.ebay.com/oauth2/authorize")
    assert q["client_id"] == ["app-id"] and q["redirect_uri"] == ["My-RuName"] and q["response_type"] == ["code"]
    assert "sell.inventory" in q["scope"][0]
    pasted = "https://signin.ebay.com/ws/eBayISAPI.dll?ThirdPartyAuthSucessFailure&isAuthSuccessful=true&code=v%5E1.1%23abc&expires_in=299"
    assert extract_code(pasted) == "v^1.1#abc"
    assert extract_code("v%5E1.1%23abc") == "v^1.1#abc"
    assert s.exchange_code(pasted) == "refresh-1"
    form = urllib.parse.parse_qs(fake.calls[0][3].decode())
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["v^1.1#abc"]


def test_without_sign_in_you_get_a_clear_error():
    with pytest.raises(SourceError, match="Connect your eBay seller account"):
        EbaySeller("a", "b", http=FakeEbay({})).policies()


def test_publish_reuses_an_existing_offer_and_sends_the_listing():
    bodies = {}

    def put_item(url, body):
        bodies["item"] = json.loads(body)
        return Response(204, {}, {})

    def put_offer(url, body):
        bodies["offer"] = json.loads(body)
        return Response(204, {}, {})

    fake = FakeEbay({
        ("PUT", "/sell/inventory/v1/inventory_item/FF-3"): put_item,
        ("POST", "/sell/inventory/v1/offer/OF-9/publish"): Response(200, {"listingId": "1234567890"}, {}),
        ("POST", "/sell/inventory/v1/offer"): Response(400, {"errors": [{"message": "Offer entity already exists"}]}, {}),
        ("GET", "/sell/inventory/v1/offer"): Response(200, {"offers": [{"offerId": "OF-9"}]}, {}),
        ("PUT", "/sell/inventory/v1/offer/OF-9"): put_offer,
    })
    s = EbaySeller("a", "b", refresh_token="r", http=fake)
    out = s.publish(sku="FF-3", title="Carhartt Detroit Jacket L", description="Nice", price_cents=8999,
                    condition="new_with_tags", category_id="57988", aspects={"Brand": ["Carhartt"]},
                    image_urls=["https://i.ebayimg.com/1.jpg"], location_key="home",
                    policies={"fulfillment": "F", "payment": "P", "return": "R"}, condition_note="none")
    assert out.listing_id == "1234567890" and out.offer_id == "OF-9"
    assert out.url == "https://www.ebay.com/itm/1234567890"
    assert bodies["item"]["condition"] == "NEW" and "conditionDescription" not in bodies["item"]
    assert bodies["item"]["product"]["aspects"] == {"Brand": ["Carhartt"]}
    assert bodies["offer"]["pricingSummary"]["price"] == {"value": "89.99", "currency": "USD"}
    assert bodies["offer"]["listingPolicies"]["bestOfferTerms"]["bestOfferEnabled"] is True
    put_headers = next(h for m, p, h, _ in fake.calls if m == "PUT")
    assert put_headers["Content-Language"] == "en-US"
    with pytest.raises(SourceError, match="80 characters"):
        s.publish(sku="x", title="x" * 81, description="", price_cents=1, condition=None, category_id="1",
                  aspects={}, image_urls=["u"], policies={}, location_key="k")


def test_photo_upload_follows_location_header(tmp_path):
    img = tmp_path / "a.jpg"
    Image.new("RGB", (800, 800), (120, 120, 120)).save(img)
    fake = FakeEbay({
        ("POST", "/commerce/media/v1_beta/image/create_image_from_file"):
            Response(201, {}, {"location": "https://apim.ebay.com/commerce/media/v1_beta/image/IMG1"}),
        ("GET", "/commerce/media/v1_beta/image/IMG1"): Response(200, {"imageUrl": "https://i.ebayimg.com/IMG1.jpg"}, {}),
    })
    s = EbaySeller("a", "b", refresh_token="r", http=fake)
    assert s.upload_photo(img) == "https://i.ebayimg.com/IMG1.jpg"
    upload = next(c for c in fake.calls if c[1].endswith("create_image_from_file"))
    assert upload[2]["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b'name="image"' in upload[3]


def test_traffic_report_parsing():
    seen = {}

    def report(url, body):
        seen["q"] = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        return Response(200, {
            "header": {"metrics": [{"key": "LISTING_IMPRESSION_TOTAL"}, {"key": "LISTING_VIEWS_TOTAL"},
                                   {"key": "CLICK_THROUGH_RATE"}]},
            "records": [{"dimensionValues": [{"value": "111"}],
                         "metricValues": [{"value": 2400}, {"value": 31}, {"value": 1.29}]}],
        }, {})

    s = EbaySeller("a", "b", refresh_token="r", http=FakeEbay({("GET", "/sell/analytics/v1/traffic_report"): report}))
    [t] = s.traffic(["111", "222"], today=date(2026, 12, 5))
    assert (t.listing_id, t.impressions, t.views, t.click_through) == ("111", 2400, 31, 1.29)
    assert "listing_ids:{111|222}" in seen["q"]["filter"][0]
    assert "date_range:[20261105..20261205]" in seen["q"]["filter"][0]


class FakeSeller:
    def __init__(self):
        self.calls = []

    def ensure_location(self, key, postal):
        self.calls.append(("location", key, postal))

    def upload_photo(self, path):
        self.calls.append(("photo", path.name))
        return f"https://i.ebayimg.com/{path.name}"

    def publish(self, **kw):
        self.calls.append(("publish", kw))
        return SimpleNamespace(listing_id="999", offer_id="OF-1", url="https://www.ebay.com/itm/999")

    def traffic(self, ids):
        return [SimpleNamespace(listing_id="999", impressions=500, views=12)]


def test_publish_ebay_records_the_listing_and_syncs_stats(conn, tmp_path):
    pid = record_purchase(conn, title="Carhartt Detroit Jacket L", price_cents=2500)
    img = tmp_path / "a.jpg"
    Image.new("RGB", (800, 800), (120, 120, 120)).save(img)
    add_photo(conn, pid, img, base_dir=tmp_path / "photos")
    d = selling.Draft(purchase_id=pid, platform="ebay", title="Carhartt Detroit Jacket L", price_cents=9500,
                      brand="Carhartt", size="L", description="Jacket.\nFlaws: small mark on cuff")
    draft_id = selling.save_draft(conn, d)
    seller = FakeSeller()
    with pytest.raises(SourceError, match="eBay category"):
        selling.publish_ebay(conn, draft_id, seller, base_dir=tmp_path / "photos")
    d.ebay_category_id = "57988"
    selling.save_draft(conn, d)
    with pytest.raises(SourceError, match="policies"):
        selling.publish_ebay(conn, draft_id, seller, base_dir=tmp_path / "photos")
    for k in ("fulfillment", "payment", "return"):
        settings.put(conn, f"ebay.policy.{k}", k.upper())
    settings.put(conn, "ebay.postal_code", "15001")
    il = selling.publish_ebay(conn, draft_id, seller, base_dir=tmp_path / "photos")
    publish = next(c[1] for c in seller.calls if c[0] == "publish")
    assert publish["sku"] == f"FF-{pid}" and publish["condition_note"] == "small mark on cuff"
    assert publish["aspects"]["Brand"] == ["Carhartt"] and publish["image_urls"] == ["https://i.ebayimg.com/a.jpg"]
    row = conn.execute("SELECT external_id, offer_id, url FROM item_listings WHERE id = ?", (il,)).fetchone()
    assert tuple(row) == ("999", "OF-1", "https://www.ebay.com/itm/999")
    assert selling.sync_ebay_stats(conn, seller) == 1
    stats = selling.active_listings(conn)[0].stats
    assert (stats.impressions, stats.views) == (500, 12)


# -- Parallel / Depop ----------------------------------------------------------------

def fake_parallel(shopping=None, web=None, status=200):
    calls = []

    def http(method, url, headers, body):
        calls.append((url, headers, json.loads(body)))
        if status != 200:
            return status, {"type": "error", "error": {"ref_id": "x", "message": "Invalid API key"}}
        if url.endswith("/v1/shopping/search"):
            return 200, {"search_id": "s", "session_id": "sess-1", "results": shopping or []}
        if url.endswith("/v1/search"):
            return 200, {"search_id": "w", "session_id": "sess-1", "results": web or []}
        raise AssertionError(url)

    return http, calls


def test_parallel_shopping_keeps_only_depop_and_maps_fields():
    http, calls = fake_parallel(shopping=[
        {"url": "https://www.depop.com/products/annavintage-carhartt-detroit-jacket/", "title": "Carhartt Detroit Jacket",
         "price": 45.0, "currency": "USD", "brand": "Carhartt", "condition": "used",
         "image_url": "https://media.depop.com/a.jpg", "availability": "in_stock"},
        {"url": "https://www.ebay.com/itm/1", "title": "Other store", "price": 30, "currency": "USD",
         "offers": [{"url": "https://www.depop.com/products/bob-detroit/", "price": 52.5, "currency": "USD"}]},
        {"url": "https://www.amazon.com/x", "title": "Not depop", "price": 20, "currency": "USD"},
        {"url": "https://www.depop.com/products/sold-one/", "title": "Gone", "price": 10, "availability": "out_of_stock"},
    ])
    client = ParallelDepop("key-1", http=http)
    found = client.search("carhartt detroit jacket", SearchFilters(max_price_cents=6000, limit=100))
    assert [(f.external_id, f.price_cents) for f in found] == [("annavintage-carhartt-detroit-jacket", 4500),
                                                              ("bob-detroit", 5250)]
    assert found[0].condition == "good" and found[0].brand == "Carhartt"
    url, headers, body = calls[0]
    assert headers["x-api-key"] == "key-1"
    assert body["max_price"] == 60.0 and body["condition"] == "any"
    assert body["advanced_settings"]["max_results"] == 20  # capped by the adapter
    assert client.session_id == "sess-1"


def test_parallel_web_fallback_reads_prices_from_excerpts():
    http, calls = fake_parallel(shopping=[], web=[
        {"url": "https://www.depop.com/products/x-levis-501/", "title": "Levi's 501 32x30 | Depop",
         "excerpts": ["Levi's 501 jeans. $38.00 + shipping. Add to bag"]},
        {"url": "https://www.depop.com/products/y-sold/", "title": "Sold jeans", "excerpts": ["This item is sold $20"]},
        {"url": "https://www.depop.com/products/z-noprice/", "title": "No price", "excerpts": ["Nice jeans"]},
    ])
    found = ParallelDepop("k", http=http).search("levis 501", SearchFilters())
    assert [(f.title, f.price_cents) for f in found] == [("Levi's 501 32x30", 3800)]
    assert found[0].raw["price_from_excerpt"] is True
    web_body = calls[1][2]
    assert web_body["advanced_settings"]["source_policy"]["include_domains"] == ["depop.com/products"]


def test_parallel_errors_are_readable():
    http, _ = fake_parallel(status=401)
    with pytest.raises(SourceError, match="Invalid API key"):
        ParallelDepop("bad", http=http).search("x", SearchFilters())
    assert price_from_text("Price US $1,250.00") == 125000
    assert depop_id("https://www.depop.com/products/abc-def/?ref=1") == "abc-def"


def test_depop_results_never_become_inferred_sales(conn):
    save_search(conn, "detroit", "carhartt detroit jacket")
    rounds = [
        [{"url": "https://www.depop.com/products/a/", "title": "Carhartt Detroit Jacket L", "price": 40, "currency": "USD"},
         {"url": "https://www.depop.com/products/b/", "title": "Carhartt Detroit Jacket M", "price": 45, "currency": "USD"}],
        [], [], [],
    ]
    for results in rounds:
        http, _ = fake_parallel(shopping=results, web=[])
        run_cycle(conn, {"depop": ParallelDepop("k", http=http)}, hash_images=False)
    assert conn.execute("SELECT COUNT(*) FROM listings WHERE status = 'active'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM sold_comps").fetchone()[0] == 0
    assert sweep_gone(conn) == []


def test_build_adapters_adds_depop_with_a_parallel_key(conn, monkeypatch):
    from flipfinder.alerts import build_adapters

    assert "depop" not in build_adapters(conn)
    monkeypatch.setenv("PARALLEL_API_KEY", "k")
    assert isinstance(build_adapters(conn)["depop"], ParallelDepop)
    settings.put(conn, "parallel.depop", 0)
    assert "depop" not in build_adapters(conn)


# -- Claude ------------------------------------------------------------------------------

class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def fake_client(response):
    messages = FakeMessages(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


OPINION = {"overall": "Solid item; weak cover photo.", "attention_score": 140, "title_options": ["A", "B"],
           "description": "Better text", "price_opinion": "Fair", "photo_feedback": ["Brighter"],
           "attention_tips": ["Share daily"], "buyer_questions": ["Measurements?"]}


def test_ai_opinion_request_and_parsing(tmp_path):
    img = tmp_path / "a.png"
    Image.new("RGB", (3000, 2000), (100, 100, 100)).save(img)
    response = SimpleNamespace(stop_reason="end_turn", model=ai.MODEL, content=[
        SimpleNamespace(type="thinking", thinking="..."), SimpleNamespace(type="text", text=json.dumps(OPINION))])
    client, messages = fake_client(response)
    d = selling.Draft(purchase_id=1, platform="poshmark", title="Carhartt jacket", price_cents=5000, brand="Carhartt")
    op = ai.get_opinion(d, None, [img], client=client)
    assert op.attention_score == 100 and op.title_options == ["A", "B"]
    kw = messages.kwargs
    assert kw["model"] == "claude-opus-5-5"
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert kw["thinking"] == {"type": "adaptive"}
    assert kw["output_config"]["format"]["type"] == "json_schema"
    content = kw["messages"][0]["content"]
    assert content[1]["type"] == "image" and content[1]["source"]["media_type"] == "image/jpeg"
    assert "title limit 80" in content[-1]["text"]


def test_ai_refusal_and_bad_output_raise_readable_errors():
    for response, match in (
        (SimpleNamespace(stop_reason="refusal", content=[]), "declined"),
        (SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="not json")]), "format"),
        (SimpleNamespace(stop_reason="max_tokens", content=[]), "cut off"),
    ):
        client, _ = fake_client(response)
        with pytest.raises(ai.AIError, match=match):
            ai.get_opinion(selling.Draft(purchase_id=1, platform="ebay"), None, [], client=client)


def test_ai_not_configured_by_default(monkeypatch):
    monkeypatch.setattr(settings, "get_anthropic_key", lambda: None)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", "")
    monkeypatch.delenv("ANTHROPIC_PROFILE", raising=False)
    assert ai.is_configured() is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert ai.is_configured() is True
