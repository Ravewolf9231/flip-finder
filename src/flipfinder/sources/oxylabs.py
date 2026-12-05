"""Depop listings through Oxylabs' Web Scraper API (a paid service).

Depop blocks automated requests (a plain request gets "403 Forbidden"). Oxylabs loads the page
through its own network and browsers and hands back the HTML:

    POST https://realtime.oxylabs.io/v1/queries   (HTTP basic auth: your Oxylabs API username/password)
    {"source": "universal", "url": "https://www.depop.com/search/?q=...", "render": "html",
     "geo_location": "United States"}
    -> {"results": [{"content": "<!doctype html>...", "status_code": 200, ...}]}

The app loads Depop's own search results page, the same one you'd see in a browser, so results
match what Depop shows (first page, usually a few dozen items). The page layout isn't a documented
format, so the parser tries, in order: data embedded in the page as JSON, then product links with
the price shown next to them. If Depop changes its page, results may drop to zero until the
parser is updated; the app says so rather than guessing.

Each request is billed by Oxylabs. Like Parallel, this is a sample (one page), so the app never
treats "missing from results" as "sold". Check that your use fits Depop's and Oxylabs' terms.
"""

from __future__ import annotations

import base64
import html as htmlmod
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

from .base import SearchFilters, SourceError, SourceListing
from .parallel import _cents, depop_id, is_depop

ENDPOINT = "https://realtime.oxylabs.io/v1/queries"
DEPOP = "https://www.depop.com"

HttpFn = Callable[[str, dict[str, str], bytes], tuple[int, dict[str, Any]]]


def _urllib_http(url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:   # rendering a page can take a minute or two
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except ValueError:
            payload = {}
        return e.code, payload
    except urllib.error.URLError as e:
        raise SourceError(f"Couldn't reach Oxylabs: {e.reason}") from e
    except TimeoutError as e:
        raise SourceError("Oxylabs took too long to load the Depop page. Try again.") from e


def search_url(query: str) -> str:
    return f"{DEPOP}/search/?{urllib.parse.urlencode({'q': query})}"


# -- parsing ----------------------------------------------------------------------

_PRICE = re.compile(r"(?:US)?\$\s?(\d{1,5}(?:,\d{3})*(?:\.\d{1,2})?)")
_PRODUCT_HREF = re.compile(r"""href=["'](?:https://www\.depop\.com)?(/products/([A-Za-z0-9_-]+)/?)["']""")
_ALT = re.compile(r"""alt=["']([^"']{8,300})["']""")
_SCRIPT_JSON = re.compile(r"""<script[^>]*type=["']application/(?:ld\+)?json["'][^>]*>(.*?)</script>""", re.S | re.I)


def _price_of(obj: dict[str, Any]) -> tuple[int | None, str]:
    """A product object's price in cents and its currency, from the shapes Depop has used."""
    p = obj.get("pricing") or obj.get("price")
    currency = "USD"
    if isinstance(p, dict):
        currency = (p.get("currencyName") or p.get("currency_name") or p.get("currency") or p.get("priceCurrency")
                    or "USD")
        for key in ("discountedPriceAmount", "discounted_price_amount", "salePriceAmount", "priceAmount",
                    "price_amount", "amount", "value"):
            value = p.get(key)
            if isinstance(value, dict):
                value = value.get("totalPrice") or value.get("amount")
            cents = _cents(value)
            if cents is not None:
                return cents, str(currency).upper()
        for key in ("final_price_key", "original_price_key"):
            cents = _cents(p.get(key))
            if cents is not None:
                return cents, str(currency).upper()
        return None, str(currency).upper()
    cents = _cents(p) if isinstance(p, (int, float, str)) else None
    if cents is None:
        offers = obj.get("offers")
        if isinstance(offers, dict):
            return _cents(offers.get("price")), str(offers.get("priceCurrency") or "USD").upper()
    return cents, str(obj.get("currency") or obj.get("priceCurrency") or currency).upper()


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def title_from_slug(slug: str) -> str:
    """Depop slugs read like "seller-vintage-carhartt-jacket-a1b2"; drop the short code at the end."""
    words = slug.split("-")
    if len(words) > 2 and re.fullmatch(r"[0-9a-f]{3,6}", words[-1]):
        words = words[:-1]
    return " ".join(words)


def _from_json(obj: dict[str, Any]) -> SourceListing | None:
    slug = obj.get("slug")
    url = obj.get("url") if isinstance(obj.get("url"), str) else None
    if not slug and url and is_depop(url) and "/products/" in url:
        slug = depop_id(url)
    if not isinstance(slug, str) or not slug or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
        return None
    cents, currency = _price_of(obj)
    if cents is None or currency != "USD":
        return None
    status = str(obj.get("status") or "").lower()
    if status in ("sold", "sold_out", "inactive", "deleted") or obj.get("sold") is True or obj.get("isSold") is True:
        return None
    title = (obj.get("description") or obj.get("name") or obj.get("title") or "").strip()
    title = " ".join(title.split())[:140] or title_from_slug(slug)
    pic = None
    for key in ("preview", "pictures", "picture", "image", "images"):
        v = obj.get(key)
        if isinstance(v, dict):
            pic = next((x for x in v.values() if isinstance(x, str) and x.startswith("http")), None)
        elif isinstance(v, list) and v:
            first = v[0]
            pic = first if isinstance(first, str) else (
                next((x for x in first.values() if isinstance(x, str) and x.startswith("http")), None)
                if isinstance(first, dict) else None)
        elif isinstance(v, str) and v.startswith("http"):
            pic = v
        if pic:
            break
    sizes = obj.get("sizes") or obj.get("size")
    size = sizes[0] if isinstance(sizes, list) and sizes and isinstance(sizes[0], str) else (
        sizes if isinstance(sizes, str) else None)
    brand = obj.get("brandName") or obj.get("brand_name")
    if isinstance(obj.get("brand"), dict):
        brand = brand or obj["brand"].get("name")
    elif isinstance(obj.get("brand"), str):
        brand = brand or obj["brand"]
    shipping = None
    p = obj.get("pricing") or obj.get("price")
    if isinstance(p, dict):
        shipping = _cents(p.get("nationalShippingCost") or p.get("national_shipping_cost"))
    return SourceListing(external_id=slug, title=title, price_cents=cents, url=f"{DEPOP}/products/{slug}/",
                         shipping_cents=shipping, brand=brand if isinstance(brand, str) else None, size=size,
                         image_url=pic, raw={"via": "oxylabs_json"})


def _json_blobs(page: str) -> Iterator[Any]:
    for m in _SCRIPT_JSON.finditer(page):
        try:
            yield json.loads(htmlmod.unescape(m.group(1)) if m.group(1).lstrip().startswith("&") else m.group(1))
        except ValueError:
            continue
    m = re.search(r"""<script[^>]*id=["']__NEXT_DATA__["'][^>]*>(.*?)</script>""", page, re.S)
    if m:
        try:
            yield json.loads(m.group(1))
        except ValueError:
            pass
    # Next.js app-router pages stream their data as JSON strings inside self.__next_f.push([1, "..."])
    for m in re.finditer(r'self\.__next_f\.push\(\[\d+,\s*"((?:[^"\\]|\\.)*)"\]\)', page):
        try:
            chunk = json.loads(f'"{m.group(1)}"')
        except ValueError:
            continue
        for line in chunk.splitlines():
            _, _, body = line.partition(":")
            if body[:1] in "[{":
                try:
                    yield json.loads(body)
                except ValueError:
                    continue


def _from_links(page: str) -> list[SourceListing]:
    """Product links with the nearest price shown on the card."""
    hits = list(_PRODUCT_HREF.finditer(page))
    out = []
    for i, m in enumerate(hits):
        slug = m.group(2)
        end = hits[i + 1].start() if i + 1 < len(hits) else min(len(page), m.end() + 4000)
        card = page[m.start():end]
        if re.search(r">\s*Sold\s*<", card, re.I):
            continue
        text = re.sub(r"<[^>]+>", " ", card)
        prices = [_cents(p.replace(",", "")) for p in _PRICE.findall(htmlmod.unescape(text))]
        prices = [p for p in prices if p]
        if not prices:
            continue
        alt = _ALT.search(card)
        title = " ".join(htmlmod.unescape(alt.group(1)).split()) if alt else title_from_slug(slug)
        img = re.search(r"""src=["'](https://[^"']+)["']""", card)
        out.append(SourceListing(external_id=slug, title=title[:140], price_cents=min(prices),
                                 url=f"{DEPOP}/products/{slug}/", image_url=img.group(1) if img else None,
                                 raw={"via": "oxylabs_html", "price_from_page": True}))
    return out


def parse_search_page(page: str) -> list[SourceListing]:
    """Listings on a Depop search page. Empty if the layout isn't recognized."""
    found: dict[str, SourceListing] = {}
    for blob in _json_blobs(page):
        for obj in _walk(blob):
            item = _from_json(obj)
            if item and item.external_id not in found:
                found[item.external_id] = item
    if not found:
        for item in _from_links(page):
            found.setdefault(item.external_id, item)
    return list(found.values())


# -- adapter -------------------------------------------------------------------------

def save_diagnostic(name: str, page: str) -> str | None:
    """Keep a copy of a page the app couldn't read, so it can be checked and the reader fixed."""
    try:
        from ..settings import data_dir

        folder = data_dir() / "diagnostics"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(page, encoding="utf-8", errors="replace")
        return str(path)
    except OSError:
        return None


class OxylabsClient:
    """Loads one web page through Oxylabs' Web Scraper API (realtime, universal source)."""

    def __init__(self, username: str, password: str, *, http: HttpFn = _urllib_http, render: bool = True):
        self._auth = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        self._http = http
        self.render = render

    def fetch(self, url: str, *, render: bool | None = None) -> str:
        """The HTML of one page, loaded by Oxylabs."""
        body: dict[str, Any] = {"source": "universal", "url": url, "geo_location": "United States"}
        if self.render if render is None else render:
            body["render"] = "html"
        status, payload = self._http(ENDPOINT, {"Authorization": self._auth, "Content-Type": "application/json",
                                                "Accept": "application/json"}, json.dumps(body).encode())
        if status == 401:
            raise SourceError("Oxylabs rejected the username or password. Use the Web Scraper API user from "
                              "your Oxylabs dashboard (not your login email).")
        if status == 402 or status == 403:
            raise SourceError(f"Oxylabs refused the request ({status}): check your plan or free trial is active.")
        if status == 429:
            raise SourceError("Oxylabs rate limit reached. Searches will resume later.")
        if status != 200:
            msg = payload.get("message") or payload.get("error") or "unknown error"
            raise SourceError(f"Oxylabs request failed ({status}): {msg}")
        results = payload.get("results") or []
        if not results:
            raise SourceError("Oxylabs returned no page.")
        r = results[0]
        code = r.get("status_code")
        if code and int(code) >= 400:
            raise SourceError(f"The site answered {code} through Oxylabs. Try again in a minute.")
        content = r.get("content")
        if not isinstance(content, str):
            content = json.dumps(content)
        return content


class OxylabsDepop(OxylabsClient):
    """A search adapter (like EbayClient) that reads Depop's own search page through Oxylabs."""

    platform = "depop"
    exhaustive = False   # one page of results; a listing missing from it is not evidence it sold

    def search(self, query: str, filters: SearchFilters) -> list[SourceListing]:
        page = self.fetch(search_url(query))
        items = parse_search_page(page)
        if not items and "/products/" in page:
            saved = save_diagnostic("depop-search.html", page)
            raise SourceError("Oxylabs loaded the Depop page but the app couldn't read its listings (Depop may have "
                              "changed its page)." + (f" A copy was saved to {saved} to help fix it." if saved else ""))
        if not items and not re.search(r"no results|couldn.t find|0 results", page, re.I):
            saved = save_diagnostic("depop-search.html", page)
            raise SourceError("Oxylabs loaded the Depop page but it had no listings the app could read (Depop may have "
                              "blocked the request, or changed its page)."
                              + (f" A copy was saved to {saved}." if saved else ""))
        out = []
        for item in items:
            if filters.max_price_cents is not None and item.price_cents > filters.max_price_cents:
                continue
            if filters.min_price_cents is not None and item.price_cents < filters.min_price_cents:
                continue
            out.append(item)
        return out[:max(1, filters.limit)]
