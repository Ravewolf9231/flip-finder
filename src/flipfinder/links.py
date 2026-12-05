"""Lookup links opened in the browser. Nothing is fetched by the app."""

from __future__ import annotations

from urllib.parse import quote_plus


def google_lens_url(image_url: str) -> str:
    """Google Lens on a listing photo: identifies tags, logos, and the item itself."""
    return f"https://lens.google.com/uploadbyurl?url={quote_plus(image_url)}"


def ebay_sold_search_url(query: str) -> str:
    """eBay's own sold-listings search, for checking comps by hand."""
    return f"https://www.ebay.com/sch/i.html?_nkw={quote_plus(query)}&LH_Sold=1&LH_Complete=1"


def google_search_url(query: str) -> str:
    return f"https://www.google.com/search?q={quote_plus(query)}"
