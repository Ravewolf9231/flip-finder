"""eBay adapter using the official Browse API (active listings).

Needs an eBay developer account: create a keyset at developer.ebay.com and put
the App ID (client id) and Cert ID (client secret) in Settings. The app uses an
application token (client credentials), so no eBay login is involved.

Sold prices come from the Marketplace Insights API, which eBay only enables for
approved apps. `EbayClient.sold` raises a clear error until yours is approved;
meanwhile, enter comps by hand or import them from a CSV.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable

from .base import SearchFilters, SoldItem, SourceError, SourceListing

PROD = "https://api.ebay.com"
SANDBOX = "https://api.sandbox.ebay.com"
SCOPE = "https://api.ebay.com/oauth/api_scope"
INSIGHTS_SCOPE = "https://api.ebay.com/oauth/api_scope/buy.marketplace.insights"

# eBay condition ids -> this app's condition values (approximate for clothing).
_CONDITION_IDS = {
    "1000": "new_with_tags", "1500": "new", "1750": "good", "2750": "like_new", "2990": "like_new",
    "3000": "good", "3010": "good", "4000": "good", "5000": "good", "6000": "fair", "7000": "poor",
}

# (method, url, headers, body) -> (status, parsed json). Injectable for tests.
HttpFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, Any]]]


def _urllib_http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except ValueError:
            payload = {}
        return e.code, payload
    except urllib.error.URLError as e:
        raise SourceError(f"Couldn't reach eBay: {e.reason}") from e


def _cents(money: dict[str, Any] | None) -> int | None:
    if not money or money.get("value") is None:
        return None
    return int((Decimal(str(money["value"])) * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def _error_text(payload: dict[str, Any]) -> str:
    errors = payload.get("errors") or []
    if errors:
        return "; ".join(str(e.get("message") or e.get("longMessage") or e) for e in errors)
    return payload.get("error_description") or payload.get("error") or "unknown error"


class EbayClient:
    platform = "ebay"
    page_size = 200  # eBay's maximum per request

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        sandbox: bool = False,
        marketplace: str = "EBAY_US",
        http: HttpFn = _urllib_http,
        clock: Callable[[], float] = time.time,
    ):
        self.base = SANDBOX if sandbox else PROD
        self.marketplace = marketplace
        self._auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._http = http
        self._clock = clock
        self._tokens: dict[str, tuple[str, float]] = {}

    # -- auth ---------------------------------------------------------------

    def _token(self, scope: str = SCOPE) -> str:
        cached = self._tokens.get(scope)
        if cached and cached[1] > self._clock() + 60:
            return cached[0]
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": scope}).encode()
        status, payload = self._http(
            "POST",
            f"{self.base}/identity/v1/oauth2/token",
            {"Authorization": f"Basic {self._auth}", "Content-Type": "application/x-www-form-urlencoded"},
            body,
        )
        if status != 200 or "access_token" not in payload:
            raise SourceError(f"eBay sign-in failed ({status}): {_error_text(payload)}. Check your App ID and Cert ID.")
        token = payload["access_token"]
        self._tokens[scope] = (token, self._clock() + int(payload.get("expires_in", 7200)))
        return token

    def _get(self, path: str, params: dict[str, Any], scope: str = SCOPE) -> dict[str, Any]:
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        headers = {
            "Authorization": f"Bearer {self._token(scope)}",
            "X-EBAY-C-MARKETPLACE-ID": self.marketplace,
            "Accept": "application/json",
        }
        status, payload = self._http("GET", url, headers, None)
        if status == 401:  # token expired early or was revoked; retry once
            self._tokens.pop(scope, None)
            headers["Authorization"] = f"Bearer {self._token(scope)}"
            status, payload = self._http("GET", url, headers, None)
        if status == 429:
            raise SourceError("eBay rate limit reached. Searches will resume later.")
        if status != 200:
            raise SourceError(f"eBay request failed ({status}): {_error_text(payload)}")
        return payload

    # -- active listings ----------------------------------------------------

    def search(self, query: str, filters: SearchFilters) -> list[SourceListing]:
        filter_parts = ["deliveryCountry:US"]
        if filters.min_price_cents is not None or filters.max_price_cents is not None:
            lo = "" if filters.min_price_cents is None else f"{filters.min_price_cents / 100:.2f}"
            hi = "" if filters.max_price_cents is None else f"{filters.max_price_cents / 100:.2f}"
            filter_parts += [f"price:[{lo}..{hi}]", "priceCurrency:USD"]
        if filters.buy_it_now_only:
            filter_parts.append("buyingOptions:{FIXED_PRICE}")

        listings: list[SourceListing] = []
        offset = 0
        while len(listings) < filters.limit:
            page = min(self.page_size, filters.limit - len(listings))
            payload = self._get(
                "/buy/browse/v1/item_summary/search",
                {"q": query, "limit": page, "offset": offset, "filter": ",".join(filter_parts)},
            )
            items = payload.get("itemSummaries") or []
            listings += [l for l in (self._parse_item(i) for i in items) if l is not None]
            offset += len(items)
            if len(items) < page or offset >= int(payload.get("total", 0)):
                break
        return listings

    @staticmethod
    def _parse_item(item: dict[str, Any]) -> SourceListing | None:
        price = _cents(item.get("price"))
        if price is None or not item.get("itemId"):
            return None
        shipping = None
        for opt in item.get("shippingOptions") or []:
            if opt.get("shippingCostType") == "CALCULATED":
                continue
            cost = _cents(opt.get("shippingCost"))
            if cost is not None:
                shipping = cost if shipping is None else min(shipping, cost)
        seller = item.get("seller") or {}
        rating = seller.get("feedbackPercentage")
        loc = item.get("itemLocation") or {}
        return SourceListing(
            external_id=str(item["itemId"]),
            title=item.get("title", ""),
            price_cents=price,
            url=item.get("itemWebUrl"),
            shipping_cents=shipping,
            currency=(item.get("price") or {}).get("currency", "USD"),
            seller_name=seller.get("username"),
            seller_feedback_count=seller.get("feedbackScore"),
            seller_rating_bps=int(Decimal(str(rating)) * 100) if rating not in (None, "") else None,
            condition=_CONDITION_IDS.get(str(item.get("conditionId", ""))),
            location=", ".join(x for x in (loc.get("city"), loc.get("stateOrProvince"), loc.get("postalCode")) if x) or None,
            local_pickup=bool(item.get("pickupOptions")),
            image_url=(item.get("image") or {}).get("imageUrl"),
            raw=item,
        )

    # -- sold items (restricted API) ----------------------------------------

    def sold(self, query: str, limit: int = 100) -> list[SoldItem]:
        try:
            payload = self._get(
                "/buy/marketplace_insights/v1_beta/item_sales/search",
                {"q": query, "limit": min(limit, 200)},
                scope=INSIGHTS_SCOPE,
            )
        except SourceError as e:
            raise SourceError(
                "eBay sold-price data isn't available to this app yet. It requires eBay to approve "
                f"Marketplace Insights access for your keyset. ({e})"
            ) from e
        out = []
        for s in payload.get("itemSales") or []:
            price = _cents(s.get("lastSoldPrice"))
            if price is None or not s.get("lastSoldDate"):
                continue
            out.append(SoldItem(
                external_id=s.get("itemId"),
                title=s.get("title", ""),
                sold_price_cents=price,
                sold_at=s["lastSoldDate"],
                condition=_CONDITION_IDS.get(str(s.get("conditionId", ""))),
            ))
        return out
