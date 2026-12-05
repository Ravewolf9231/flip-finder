"""Depop listings through Parallel (parallel.ai), a paid web search API.

Depop has no public API. Parallel searches the public web and live store listings for
you, so the app never loads Depop pages itself. Two Parallel endpoints are used:

  - Shopping Search (POST /v1/shopping/search): product results with price, merchant,
    condition, and image. Only results whose page is on depop.com are kept.
  - Web Search (POST /v1/search) limited to depop.com/products/: a fallback when Shopping
    Search finds no Depop items. Prices are read from the page excerpt, so they're less
    certain; such listings are tagged "price from excerpt".

Each call is billed by Parallel. Results are a sample, not every Depop listing, so the app
never treats "not in this search" as "sold" for Depop. Use it for searching and research
you start, at the refresh interval you choose, not as a crawler. Check that your use fits
Depop's and Parallel's terms.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable

from .base import SearchFilters, SourceError, SourceListing

API = "https://api.parallel.ai"
DEPOP_HOSTS = ("depop.com", "www.depop.com")

HttpFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, Any]]]


def _urllib_http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except ValueError:
            payload = {}
        return e.code, payload
    except urllib.error.URLError as e:
        raise SourceError(f"Couldn't reach Parallel: {e.reason}") from e


def _error_text(status: int, payload: dict[str, Any]) -> str:
    err = payload.get("error")
    if isinstance(err, dict):
        return err.get("message") or str(err)
    if status == 401:
        return "the API key was rejected"
    if status == 402:
        return "the account is out of credit"
    return str(err or payload.get("detail") or "unknown error")


def _cents(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int((Decimal(str(value)) * 100).quantize(Decimal("1"), ROUND_HALF_UP))
    except InvalidOperation:
        return None


def is_depop(url: str | None) -> bool:
    if not url:
        return False
    host = urllib.parse.urlparse(url).netloc.lower()
    return host in DEPOP_HOSTS or host.endswith(".depop.com")


def depop_id(url: str) -> str:
    """Depop product pages look like https://www.depop.com/products/<seller>-<slug>/; the slug is the id."""
    path = urllib.parse.urlparse(url).path.strip("/")
    parts = path.split("/")
    if len(parts) >= 2 and parts[0] == "products":
        return parts[1]
    return path or url


_PRICE = re.compile(r"(?:US\s?)?\$\s?(\d{1,5}(?:,\d{3})*(?:\.\d{2})?)")
_CONDITIONS = {"new": "new", "used": "good", "refurbished": "good"}


def price_from_text(text: str) -> int | None:
    """The first dollar amount in a page excerpt."""
    m = _PRICE.search(text or "")
    return _cents(m.group(1).replace(",", "")) if m else None


class ParallelDepop:
    """A search adapter (like EbayClient) for Depop listings found through Parallel."""

    platform = "depop"
    exhaustive = False   # a listing missing from results is not evidence it sold

    def __init__(self, api_key: str, *, http: HttpFn = _urllib_http, max_results: int = 20,
                 web_fallback: bool = True):
        self._key = api_key
        self._http = http
        self.max_results = max_results
        self.web_fallback = web_fallback
        self.session_id: str | None = None

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if self.session_id:
            body = {**body, "session_id": self.session_id}
        status, payload = self._http("POST", f"{API}{path}",
                                     {"x-api-key": self._key, "Content-Type": "application/json",
                                      "Accept": "application/json"}, json.dumps(body).encode())
        if status == 429:
            raise SourceError("Parallel rate limit reached. Searches will resume later.")
        if status != 200:
            raise SourceError(f"Parallel request failed ({status}): {_error_text(status, payload)}")
        self.session_id = payload.get("session_id") or self.session_id
        return payload

    # -- shopping search ------------------------------------------------------

    def _shopping(self, query: str, filters: SearchFilters, limit: int) -> list[SourceListing]:
        body: dict[str, Any] = {
            "search_queries": [f"{query} depop", f"depop {query} used"][:2],
            "objective": f"Secondhand items listed for sale on Depop (depop.com) matching: {query}. "
                         "Only Depop product pages.",
            "condition": "any",
            "advanced_settings": {"max_results": limit, "location": "us"},
        }
        if filters.min_price_cents is not None:
            body["min_price"] = filters.min_price_cents / 100
        if filters.max_price_cents is not None:
            body["max_price"] = filters.max_price_cents / 100
        payload = self._post("/v1/shopping/search", body)
        out = []
        for r in payload.get("results") or []:
            if r.get("availability") == "out_of_stock":
                continue
            candidates = [(r.get("url"), r.get("price"), r.get("currency"))]
            candidates += [(o.get("url"), o.get("price"), o.get("currency")) for o in r.get("offers") or []]
            for url, price, currency in candidates:
                cents = _cents(price)
                if not is_depop(url) or cents is None or (currency or "USD").upper() != "USD":
                    continue
                out.append(SourceListing(
                    external_id=depop_id(url), title=r.get("title") or "", price_cents=cents, url=url,
                    brand=r.get("brand"), condition=_CONDITIONS.get(r.get("condition") or ""),
                    image_url=r.get("image_url"), raw={"via": "parallel_shopping", **r},
                ))
                break
        return out

    # -- web search fallback --------------------------------------------------

    def _web(self, query: str, filters: SearchFilters, limit: int) -> list[SourceListing]:
        payload = self._post("/v1/search", {
            "objective": f"Depop product listings currently for sale matching: {query}. Include the price.",
            "search_queries": [f"{query} depop", f"{query} for sale depop"],
            "mode": "fast",
            "max_chars_total": 6000,
            "advanced_settings": {"max_results": limit,
                                  "source_policy": {"include_domains": ["depop.com/products"]}},
        })
        out = []
        for r in payload.get("results") or []:
            url = r.get("url")
            if not is_depop(url) or "/products/" not in url:
                continue
            text = " ".join(r.get("excerpts") or [])
            if re.search(r"\bsold\b", text, re.I) and not re.search(r"add to (bag|basket)|buy now", text, re.I):
                continue  # sold pages
            cents = price_from_text(text)
            if cents is None:
                continue
            if filters.max_price_cents is not None and cents > filters.max_price_cents:
                continue
            if filters.min_price_cents is not None and cents < filters.min_price_cents:
                continue
            title = re.sub(r"\s*\|\s*Depop\s*$", "", r.get("title") or "").strip()
            out.append(SourceListing(external_id=depop_id(url), title=title, price_cents=cents, url=url,
                                     raw={"via": "parallel_web", "price_from_excerpt": True, **r}))
        return out

    def search(self, query: str, filters: SearchFilters) -> list[SourceListing]:
        limit = max(1, min(self.max_results, filters.limit))
        found = self._shopping(query, filters, limit)
        if not found and self.web_fallback:
            found = self._web(query, filters, limit)
        seen: set[str] = set()
        unique = []
        for item in found:
            if item.external_id not in seen:
                seen.add(item.external_id)
                unique.append(item)
        return unique

    # -- one page ---------------------------------------------------------------

    def extract(self, url: str) -> dict[str, Any]:
        """Title, excerpts, and price for one Depop listing (for checking a deal before buying)."""
        if not is_depop(url):
            raise SourceError("That isn't a Depop link.")
        payload = self._post("/v1/extract", {
            "urls": [url],
            "objective": "The item's title, price, size, brand, condition, shipping cost, and whether it is sold.",
            "max_chars_total": 4000,
        })
        errors = payload.get("errors") or []
        results = payload.get("results") or []
        if not results:
            reason = errors[0].get("error_type") if errors else "no content"
            raise SourceError(f"Parallel couldn't read that page ({reason}).")
        r = results[0]
        text = " ".join(r.get("excerpts") or [])
        return {"url": r.get("url", url), "title": r.get("title"), "price_cents": price_from_text(text),
                "sold": bool(re.search(r"\bsold\b", text, re.I)), "excerpts": r.get("excerpts") or []}
