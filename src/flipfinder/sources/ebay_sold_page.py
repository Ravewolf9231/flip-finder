"""eBay sold prices from eBay's own "Sold items" search page, loaded through Oxylabs.

eBay's sold-price API (Marketplace Insights) needs approval from eBay, and a new install has no
comps, so it can't tell a deal from a normal price. This reads the page you'd see with
"Sold items" ticked on eBay search (US sellers, most recent first) and keeps what it can verify:

  - the item number, title, sold price in US dollars, and sold date
  - shipping when the card shows it ("+$8.95 delivery", "Free delivery")

It skips anything it can't read for certain: price ranges (multi-variation listings) and
"best offer accepted" sales, where eBay shows the asking price, not what the buyer paid.

Opt-in, because it reads eBay's website through a paid service rather than eBay's API: one
Oxylabs request per saved search, at most once a week. Check that your use fits eBay's and
Oxylabs' terms.
"""

from __future__ import annotations

import html as htmlmod
import re
import urllib.parse
from datetime import datetime

from .base import SoldItem, SourceError
from .oxylabs import OxylabsClient, save_diagnostic
from .parallel import _cents

SOLD_URL = "https://www.ebay.com/sch/i.html"

_CARD_START = re.compile(r"""<li\b[^>]*(?:class=["'][^"']*\bs-(?:item|card)\b|data-listingid=)""", re.I)
_ITEM_ID = re.compile(r"""(?:/itm/(?:[^"'/?]+/)?(\d{9,14}))|data-listingid=["'](\d{9,14})""")
_TITLE = re.compile(r"""class=["'][^"']*\bs-(?:item|card)__title\b[^"']*["'][^>]*>""")
_PRICE_CLASS = re.compile(r"""class=["'][^"']*\bs-(?:item|card)__price\b[^"']*["'][^>]*>""")
_MONEY = re.compile(r"(?<![A-Za-z])\$\s?(\d{1,6}(?:,\d{3})*(?:\.\d{2})?)")
_SOLD_DATE = re.compile(r"Sold\s+([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4})")
_SHIPPING = re.compile(r"\+\s?\$\s?(\d{1,4}(?:\.\d{2})?)\s+(?:delivery|shipping)", re.I)
_FREE_SHIP = re.compile(r"\bfree\s+(?:delivery|shipping)\b", re.I)
_NOISE = re.compile(r"\b(?:New Listing|Opens in a new window or tab|SPONSORED|Sponsored)\b")


def sold_search_url(query: str) -> str:
    """Completed + sold, US sellers only, 120 per page, newest first."""
    return f"{SOLD_URL}?" + urllib.parse.urlencode({
        "_nkw": query, "LH_Sold": "1", "LH_Complete": "1", "LH_PrefLoc": "1", "_ipg": "120", "_sop": "13",
        "rt": "nc"})


def _text(fragment: str) -> str:
    return " ".join(htmlmod.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _cards(page: str) -> list[str]:
    starts = [m.start() for m in _CARD_START.finditer(page)]
    return [page[a:b] for a, b in zip(starts, starts[1:] + [len(page)])]


def parse_sold_page(page: str) -> list[SoldItem]:
    out: dict[str, SoldItem] = {}
    for card in _cards(page):
        m = _ITEM_ID.search(card)
        if not m:
            continue
        item_id = m.group(1) or m.group(2)
        if item_id in out or item_id.strip("0") in ("123456", ""):
            continue  # eBay's "Shop on eBay" placeholder card
        text = _text(card)
        date = _SOLD_DATE.search(text)
        if not date:
            continue  # not a sold listing (ads, related searches)
        try:
            sold_at = datetime.strptime(" ".join(date.groups()), "%b %d %Y").date().isoformat()
        except ValueError:
            continue
        if re.search(r"best offer accepted", text, re.I):
            continue  # the shown price is the asking price, not what it sold for
        p = _PRICE_CLASS.search(card)
        if not p:
            continue
        price_html = card[p.end():p.end() + 400]
        whole = re.split(r"""<div\b|class=["'][^"']*\bs-(?:item|card)__(?!price)""", price_html, maxsplit=1)[0]
        if re.search(r"\$[\d,.]+\s+to\s+\$", _text(whole)):
            continue  # a price range (multi-variation listing)
        price_html = price_html[:price_html.find("</span>", price_html.find("$")) + 7] if "$" in price_html else ""
        if not price_html or "STRIKETHROUGH" in (card[p.start():p.end()] + price_html).upper():
            continue
        price_text = _text(price_html)
        if " to " in price_text or re.search(r"[A-Z]{1,3}\s?\$", price_text):
            continue  # a price range, or not US dollars ("C $", "AU $")
        money = _MONEY.search(price_text)
        cents = _cents(money.group(1).replace(",", "")) if money else None
        if not cents:
            continue
        t = _TITLE.search(card)
        title = ""
        if t:
            end = card.find("</div>", t.end())
            title = _text(card[t.end():end if end > 0 else t.end() + 600])
        if not title:
            alt = re.search(r"""alt=["']([^"']{8,200})["']""", card)
            title = htmlmod.unescape(alt.group(1)) if alt else ""
        title = " ".join(_NOISE.sub(" ", title).split())
        if len(title) < 5 or title.lower().startswith("shop on ebay"):
            continue
        ship = _SHIPPING.search(text)
        shipping = _cents(ship.group(1)) if ship else (0 if _FREE_SHIP.search(text) else None)
        out[item_id] = SoldItem(external_id=item_id, title=title[:200], sold_price_cents=cents, sold_at=sold_at,
                                shipping_cents=shipping)
    return list(out.values())


class OxylabsEbaySold(OxylabsClient):
    """Recent eBay sales for a search, read from eBay's sold-items page through Oxylabs."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("render", False)   # eBay's search page is plain HTML; no browser needed (cheaper)
        super().__init__(*args, **kwargs)

    def sold(self, query: str) -> list[SoldItem]:
        page = self.fetch(sold_search_url(query))
        items = parse_sold_page(page)
        if not items and not re.search(r"no exact matches|0 results", page, re.I):
            saved = save_diagnostic("ebay-sold.html", page)
            raise SourceError("Oxylabs loaded eBay's sold listings but the app couldn't read them (eBay may have "
                              "blocked the request, or changed its page)."
                              + (f" A copy was saved to {saved}." if saved else ""))
        return items
