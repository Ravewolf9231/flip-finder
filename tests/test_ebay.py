import json
import urllib.parse

import pytest

from flipfinder.sources.base import SearchFilters, SourceError
from flipfinder.sources.ebay import EbayClient


class FakeHttp:
    def __init__(self, pages, token_status=200):
        self.pages = list(pages)
        self.calls = []
        self.token_status = token_status

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if "oauth2/token" in url:
            if self.token_status != 200:
                return self.token_status, {"error": "invalid_client", "error_description": "bad keys"}
            return 200, {"access_token": "tok", "expires_in": 7200}
        return self.pages.pop(0)


ITEM = {
    "itemId": "v1|123|0", "title": "Carhartt Detroit Jacket L", "price": {"value": "45.00", "currency": "USD"},
    "itemWebUrl": "https://www.ebay.com/itm/123", "conditionId": "3000",
    "shippingOptions": [{"shippingCostType": "FIXED", "shippingCost": {"value": "9.95", "currency": "USD"}}],
    "seller": {"username": "bob", "feedbackPercentage": "99.6", "feedbackScore": 1500},
    "image": {"imageUrl": "https://i.ebayimg.com/x.jpg"},
    "itemLocation": {"postalCode": "190**", "country": "US"},
}


def test_search_parses_and_paginates():
    page1 = (200, {"total": 3, "itemSummaries": [ITEM, {**ITEM, "itemId": "v1|124|0"}]})
    page2 = (200, {"total": 3, "itemSummaries": [{**ITEM, "itemId": "v1|125|0", "shippingOptions": [
        {"shippingCostType": "CALCULATED"}]}]})
    http = FakeHttp([page1, page2])
    client = EbayClient("id", "secret", http=http)
    client.page_size = 2  # forces a second page
    results = client.search("carhartt detroit", SearchFilters(max_price_cents=10000, limit=3))
    assert [r.external_id for r in results] == ["v1|123|0", "v1|124|0", "v1|125|0"]
    first = results[0]
    assert (first.price_cents, first.shipping_cents, first.seller_rating_bps, first.seller_feedback_count) == (4500, 995, 9960, 1500)
    assert first.condition == "good"
    assert results[2].shipping_cents is None
    token_calls = [c for c in http.calls if "oauth2/token" in c[1]]
    assert len(token_calls) == 1  # token is cached
    q = urllib.parse.parse_qs(urllib.parse.urlparse(http.calls[1][1]).query)
    assert "price:[..100.00]" in q["filter"][0] and "buyingOptions:{FIXED_PRICE}" in q["filter"][0]
    assert http.calls[1][2]["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_US"


def test_bad_credentials_give_clear_error():
    client = EbayClient("id", "secret", http=FakeHttp([], token_status=401))
    with pytest.raises(SourceError, match="Check your App ID"):
        client.search("x", SearchFilters())


def test_rate_limit_and_errors():
    client = EbayClient("id", "secret", http=FakeHttp([(429, {})]))
    with pytest.raises(SourceError, match="rate limit"):
        client.search("x", SearchFilters())


def test_sold_requires_approval_message():
    client = EbayClient("id", "secret", http=FakeHttp([(403, {"errors": [{"message": "Insufficient permissions"}]})]))
    with pytest.raises(SourceError, match="approve"):
        client.sold("x")


def test_sold_parses():
    payload = {"itemSales": [{"itemId": "1", "title": "Levis 501 32x30", "lastSoldPrice": {"value": "40.5"},
                              "lastSoldDate": "2026-11-20T10:00:00.000Z"}, {"title": "missing price"}]}
    sold = EbayClient("id", "secret", http=FakeHttp([(200, payload)])).sold("levis 501")
    assert len(sold) == 1 and sold[0].sold_price_cents == 4050
