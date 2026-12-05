"""Listing on eBay through eBay's Sell APIs, signed in as you (the seller).

Setup, once:
  1. In your eBay developer account, open User Tokens for your production keyset and
     create a "RuName" (redirect URL name). Leave the accepted URL as eBay's default page.
  2. In Settings, paste the RuName and press "Connect eBay seller account". Your browser
     opens eBay; sign in and agree. eBay then shows a page whose address contains
     "code=...". Copy that whole address into the app.
  3. Your seller account needs business policies (shipping, payment, returns). Most accounts
     have them; if not, create them at ebay.com/bp/manage. Pick them in Settings.

The refresh token eBay returns lasts about 18 months and is kept in Windows Credential
Manager. Nothing here was run against live eBay while writing it (no seller account was
available), so it follows eBay's documentation; errors from eBay are shown as eBay words them.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from .base import SourceError
from .ebay import PROD, SANDBOX

AUTH_PROD = "https://auth.ebay.com/oauth2/authorize"
AUTH_SANDBOX = "https://auth.sandbox.ebay.com/oauth2/authorize"
MEDIA_PROD = "https://apim.ebay.com"
MEDIA_SANDBOX = "https://apim.sandbox.ebay.com"
SELL_SCOPES = (
    "https://api.ebay.com/oauth/api_scope",
    "https://api.ebay.com/oauth/api_scope/sell.inventory",
    "https://api.ebay.com/oauth/api_scope/sell.account",
    "https://api.ebay.com/oauth/api_scope/sell.analytics.readonly",
)
CATEGORY_TREE_US = "0"

# This app's condition -> Inventory API condition. Clothing categories accept these; eBay
# rejects a condition a category doesn't allow, and the error says which ones it takes.
CONDITIONS = {
    "new_with_tags": "NEW", "new": "NEW_OTHER", "like_new": "USED_EXCELLENT", "good": "USED_EXCELLENT",
    "fair": "USED_GOOD", "poor": "FOR_PARTS_OR_NOT_WORKING",
}


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, Any]
    headers: dict[str, str]


# (method, url, headers, body) -> Response. Injectable for tests.
SellHttp = Callable[[str, str, dict[str, str], bytes | None], Response]


def _urllib_http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> Response:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return Response(resp.status, json.loads(raw) if raw else {}, {k.lower(): v for k, v in resp.headers.items()})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"error": raw[:300].decode("utf-8", "replace")}
        return Response(e.code, payload, {k.lower(): v for k, v in (e.headers or {}).items()})
    except urllib.error.URLError as e:
        raise SourceError(f"Couldn't reach eBay: {e.reason}") from e


def _error_text(payload: dict[str, Any]) -> str:
    errors = payload.get("errors") or []
    if errors:
        return "; ".join(str(e.get("longMessage") or e.get("message") or e) for e in errors)
    return payload.get("error_description") or payload.get("error") or "unknown error"


def extract_code(pasted: str) -> str:
    """Accept the bare code or the whole address eBay showed after you agreed."""
    pasted = pasted.strip()
    if "code=" in pasted:
        query = urllib.parse.urlparse(pasted).query or pasted.split("?", 1)[-1]
        values = urllib.parse.parse_qs(query).get("code")
        if values:
            return values[0]
    return urllib.parse.unquote(pasted)


def _money(cents: int) -> dict[str, str]:
    return {"value": f"{Decimal(cents) / 100:.2f}", "currency": "USD"}


@dataclass(frozen=True)
class Policy:
    id: str
    name: str


@dataclass(frozen=True)
class Published:
    sku: str
    offer_id: str
    listing_id: str

    @property
    def url(self) -> str:
        return f"https://www.ebay.com/itm/{self.listing_id}"


@dataclass(frozen=True)
class Traffic:
    listing_id: str
    impressions: int | None
    views: int | None
    click_through: float | None


class EbaySeller:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        runame: str | None = None,
        refresh_token: str | None = None,
        sandbox: bool = False,
        marketplace: str = "EBAY_US",
        http: SellHttp = _urllib_http,
        clock: Callable[[], float] = time.time,
    ):
        self.client_id = client_id
        self.base = SANDBOX if sandbox else PROD
        self.media_base = MEDIA_SANDBOX if sandbox else MEDIA_PROD
        self.auth_url = AUTH_SANDBOX if sandbox else AUTH_PROD
        self.runame = runame
        self.refresh_token = refresh_token
        self.marketplace = marketplace
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._http = http
        self._clock = clock
        self._access: tuple[str, float] | None = None

    # -- sign-in ------------------------------------------------------------

    def consent_url(self, state: str | None = None) -> str:
        if not self.runame:
            raise SourceError("Add your eBay RuName in Settings first.")
        params = {"client_id": self.client_id, "redirect_uri": self.runame, "response_type": "code",
                  "scope": " ".join(SELL_SCOPES), "state": state or uuid.uuid4().hex}
        return f"{self.auth_url}?{urllib.parse.urlencode(params, quote_via=urllib.parse.quote)}"

    def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        r = self._http("POST", f"{self.base}/identity/v1/oauth2/token",
                       {"Authorization": f"Basic {self._basic}", "Content-Type": "application/x-www-form-urlencoded"},
                       urllib.parse.urlencode(form).encode())
        if r.status != 200 or "access_token" not in r.body:
            raise SourceError(f"eBay sign-in failed ({r.status}): {_error_text(r.body)}")
        self._access = (r.body["access_token"], self._clock() + int(r.body.get("expires_in", 7200)))
        return r.body

    def exchange_code(self, pasted: str) -> str:
        """Trade the code from eBay's consent page for a refresh token. Returns the refresh token to store."""
        body = self._token_request({"grant_type": "authorization_code", "code": extract_code(pasted),
                                    "redirect_uri": self.runame or ""})
        if not body.get("refresh_token"):
            raise SourceError("eBay didn't return a refresh token. Try connecting again.")
        self.refresh_token = body["refresh_token"]
        return self.refresh_token

    def _token(self) -> str:
        if self._access and self._access[1] > self._clock() + 60:
            return self._access[0]
        if not self.refresh_token:
            raise SourceError("Connect your eBay seller account in Settings first.")
        self._token_request({"grant_type": "refresh_token", "refresh_token": self.refresh_token,
                             "scope": " ".join(SELL_SCOPES)})
        return self._access[0]  # type: ignore[index]

    # -- requests -----------------------------------------------------------

    def _call(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None,
              base: str | None = None, ok: tuple[int, ...] = (200, 201, 204)) -> Response:
        url = f"{base or self.base}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json",
                   "X-EBAY-C-MARKETPLACE-ID": self.marketplace}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Language"] = "en-US"
            data = json.dumps(body).encode()
        r = self._http(method, url, headers, data)
        if r.status == 401:
            self._access = None
            headers["Authorization"] = f"Bearer {self._token()}"
            r = self._http(method, url, headers, data)
        if r.status == 429:
            raise SourceError("eBay rate limit reached. Try again in a while.")
        if r.status not in ok:
            raise SourceError(f"eBay said ({r.status}): {_error_text(r.body)}")
        return r

    # -- account setup --------------------------------------------------------

    def policies(self) -> dict[str, list[Policy]]:
        """Your business policies: {'fulfillment': [...], 'payment': [...], 'return': [...]}."""
        out = {}
        for kind in ("fulfillment", "payment", "return"):
            body = self._call("GET", f"/sell/account/v1/{kind}_policy", params={"marketplace_id": self.marketplace}).body
            items = body.get(f"{kind}Policies") or []
            out[kind] = [Policy(str(p.get(f"{kind}PolicyId")), p.get("name", "")) for p in items]
        return out

    def ensure_location(self, key: str, postal_code: str) -> None:
        """Create the ship-from location eBay needs on every offer (only the ZIP is sent)."""
        r = self._call("GET", f"/sell/inventory/v1/location/{urllib.parse.quote(key)}", ok=(200, 404))
        if r.status == 200:
            return
        self._call("POST", f"/sell/inventory/v1/location/{urllib.parse.quote(key)}", body={
            "location": {"address": {"postalCode": postal_code, "country": "US"}},
            "locationTypes": ["WAREHOUSE"], "merchantLocationStatus": "ENABLED", "name": "Flip Finder ship-from",
        })

    # -- catalog help --------------------------------------------------------

    def suggest_categories(self, query: str) -> list[tuple[str, str]]:
        """(category id, 'Clothing > Men > Coats & Jackets') best first."""
        body = self._call("GET", f"/commerce/taxonomy/v1/category_tree/{CATEGORY_TREE_US}/get_category_suggestions",
                          params={"q": query}).body
        out = []
        for s in body.get("categorySuggestions") or []:
            cat = s.get("category") or {}
            ancestors = [a.get("categoryName", "") for a in reversed(s.get("categoryTreeNodeAncestors") or [])]
            out.append((str(cat.get("categoryId")), " > ".join([*ancestors, cat.get("categoryName", "")])))
        return out

    def required_aspects(self, category_id: str) -> list[tuple[str, bool, list[str]]]:
        """(aspect name, required?, a few allowed values) for the category's item specifics."""
        body = self._call("GET", f"/commerce/taxonomy/v1/category_tree/{CATEGORY_TREE_US}/get_item_aspects_for_category",
                          params={"category_id": category_id}).body
        out = []
        for a in body.get("aspects") or []:
            constraint = a.get("aspectConstraint") or {}
            values = [v.get("localizedValue", "") for v in (a.get("aspectValues") or [])[:12]]
            out.append((a.get("localizedAspectName", ""), bool(constraint.get("aspectRequired")), values))
        return out

    # -- photos -----------------------------------------------------------------

    def upload_photo(self, path: Path) -> str:
        """Upload a photo to eBay's picture hosting; returns its eBay image URL."""
        boundary = uuid.uuid4().hex
        data = path.read_bytes()
        ctype = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{path.name}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
        headers = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json",
                   "Content-Type": f"multipart/form-data; boundary={boundary}"}
        r = self._http("POST", f"{self.media_base}/commerce/media/v1_beta/image/create_image_from_file", headers, body)
        if r.status not in (200, 201):
            raise SourceError(f"eBay photo upload failed ({r.status}): {_error_text(r.body)}")
        if r.body.get("imageUrl"):
            return r.body["imageUrl"]
        location = r.headers.get("location")
        if not location:
            raise SourceError("eBay accepted the photo but didn't say where it is.")
        image = self._call("GET", urllib.parse.urlparse(location).path, base=self.media_base).body
        if not image.get("imageUrl"):
            raise SourceError("eBay didn't return a URL for the uploaded photo.")
        return image["imageUrl"]

    # -- listing ----------------------------------------------------------------

    def publish(self, *, sku: str, title: str, description: str, price_cents: int, condition: str | None,
                category_id: str, aspects: dict[str, list[str]], image_urls: list[str], policies: dict[str, str],
                location_key: str, best_offer: bool = True, condition_note: str | None = None,
                offer_id: str | None = None) -> Published:
        """Create or update the inventory item and offer, then publish. Safe to retry with the same SKU."""
        if not image_urls:
            raise SourceError("eBay needs at least one photo.")
        if len(title) > 80:
            raise SourceError("eBay titles are limited to 80 characters.")
        item: dict[str, Any] = {
            "availability": {"shipToLocationAvailability": {"quantity": 1}},
            "condition": CONDITIONS.get(condition or "good", "USED_EXCELLENT"),
            "product": {"title": title, "description": description, "aspects": aspects, "imageUrls": image_urls[:24]},
        }
        if condition_note and item["condition"] != "NEW":
            item["conditionDescription"] = condition_note[:1000]
        self._call("PUT", f"/sell/inventory/v1/inventory_item/{urllib.parse.quote(sku)}", body=item)
        offer: dict[str, Any] = {
            "sku": sku, "marketplaceId": self.marketplace, "format": "FIXED_PRICE", "availableQuantity": 1,
            "categoryId": category_id, "listingDescription": description, "merchantLocationKey": location_key,
            "pricingSummary": {"price": _money(price_cents)},
            "listingPolicies": {"fulfillmentPolicyId": policies["fulfillment"], "paymentPolicyId": policies["payment"],
                                "returnPolicyId": policies["return"],
                                "bestOfferTerms": {"bestOfferEnabled": bool(best_offer)}},
        }
        if offer_id:
            self._call("PUT", f"/sell/inventory/v1/offer/{offer_id}", body=offer)
        else:
            r = self._call("POST", "/sell/inventory/v1/offer", body=offer, ok=(200, 201, 400))
            if r.status == 400:
                # An offer for this SKU may already exist from an earlier attempt: reuse it.
                existing = self._call("GET", "/sell/inventory/v1/offer",
                                      params={"sku": sku, "marketplace_id": self.marketplace}).body
                offers = existing.get("offers") or []
                if not offers:
                    raise SourceError(f"eBay said (400): {_error_text(r.body)}")
                offer_id = str(offers[0]["offerId"])
                self._call("PUT", f"/sell/inventory/v1/offer/{offer_id}", body=offer)
            else:
                offer_id = str(r.body["offerId"])
        published = self._call("POST", f"/sell/inventory/v1/offer/{offer_id}/publish").body
        return Published(sku, offer_id, str(published.get("listingId", "")))

    def change_price(self, sku: str, offer_id: str, price_cents: int) -> None:
        self._call("POST", "/sell/inventory/v1/bulk_update_price_quantity", body={"requests": [{
            "sku": sku, "offers": [{"offerId": offer_id, "availableQuantity": 1, "price": _money(price_cents)}],
        }]})

    def end(self, offer_id: str) -> None:
        self._call("POST", f"/sell/inventory/v1/offer/{offer_id}/withdraw")

    # -- traffic -----------------------------------------------------------------

    def traffic(self, listing_ids: list[str], *, days: int = 30, today: date | None = None) -> list[Traffic]:
        """Impressions, page views, and click-through for your listings (eBay keeps up to 2 years)."""
        if not listing_ids:
            return []
        today = today or date.today()
        start = today - timedelta(days=min(days, 90))
        metrics = ["LISTING_IMPRESSION_TOTAL", "LISTING_VIEWS_TOTAL", "CLICK_THROUGH_RATE"]
        out: list[Traffic] = []
        for i in range(0, len(listing_ids), 200):
            chunk = listing_ids[i:i + 200]
            flt = (f"marketplace_ids:{{{self.marketplace}}},"
                   f"date_range:[{start:%Y%m%d}..{today:%Y%m%d}],listing_ids:{{{'|'.join(chunk)}}}")
            body = self._call("GET", "/sell/analytics/v1/traffic_report",
                              params={"dimension": "LISTING", "filter": flt, "metric": ",".join(metrics)}).body
            header = [m.get("key") for m in (body.get("header") or {}).get("metrics") or []] or metrics
            for rec in body.get("records") or []:
                dims = rec.get("dimensionValues") or [{}]
                values = {k: (v or {}).get("value") for k, v in zip(header, rec.get("metricValues") or [])}

                def num(key: str) -> int | None:
                    v = values.get(key)
                    return int(float(v)) if v not in (None, "") else None

                ctr = values.get("CLICK_THROUGH_RATE")
                out.append(Traffic(str(dims[0].get("value")), num("LISTING_IMPRESSION_TOTAL"),
                                   num("LISTING_VIEWS_TOTAL"), float(ctr) if ctr not in (None, "") else None))
        return out
