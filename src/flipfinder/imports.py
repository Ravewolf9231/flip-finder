"""Manual import, for platforms without a public API (Poshmark, Depop, and others).

Nothing here visits those sites. You bring the data: type a listing into the
quick-add form, or fill a CSV (a spreadsheet saved as CSV works) and import it.

Listings CSV columns (header names are flexible, case doesn't matter):
    title (required), price (required), url, shipping, seller, size, brand,
    condition, image_url, id, seller_feedback, local_pickup
Sold comps CSV columns:
    title (required), sold_price (required), sold_date (required), shipping,
    listed_date, id
"""

from __future__ import annotations

import csv
import hashlib
import re
import sqlite3
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from .ingest import ingest_listings, record_sold
from .sources.base import SoldItem, SourceListing
from .timeutil import iso

_ALIASES = {
    "title": ("title", "name", "item", "item title", "listing title", "description"),
    "price": ("price", "ask", "asking price", "list price", "listing price", "current price"),
    "sold_price": ("sold price", "sold_price", "sale price", "price sold", "sold for", "avg sold price", "price"),
    "sold_date": ("sold date", "sold_date", "date sold", "sale date", "date", "last sold date", "end date"),
    "listed_date": ("listed date", "listed_date", "date listed", "start date"),
    "url": ("url", "link", "listing url", "listing link"),
    "shipping": ("shipping", "shipping cost", "shipping price", "ship"),
    "seller": ("seller", "seller name", "username", "user", "shop"),
    "seller_feedback": ("seller feedback", "feedback", "reviews", "seller reviews", "ratings"),
    "size": ("size",),
    "brand": ("brand",),
    "condition": ("condition",),
    "image_url": ("image", "image url", "image_url", "photo", "photo url", "picture"),
    "id": ("id", "listing id", "item id", "listing_id", "item number"),
    "local_pickup": ("local pickup", "local_pickup", "pickup"),
}

_CONDITION_WORDS = {
    "new with tags": "new_with_tags", "nwt": "new_with_tags", "new": "new", "nwot": "new",
    "like new": "like_new", "excellent": "like_new", "good": "good", "used": "good", "fair": "fair", "poor": "poor",
}


class CsvImportError(ValueError):
    """A row or file couldn't be imported. The message names the problem."""


def parse_money(text: str | None) -> int | None:
    if text is None or not str(text).strip():
        return None
    cleaned = re.sub(r"[^\d.\-]", "", str(text))
    if cleaned in ("", ".", "-"):
        return None
    try:
        return int((Decimal(cleaned) * 100).quantize(Decimal("1"), ROUND_HALF_UP))
    except InvalidOperation:
        return None


_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y",
                 "%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M", "%b-%d-%y %H:%M:%S")


def parse_date(text: str | None) -> str | None:
    if not text or not str(text).strip():
        return None
    t = str(text).strip()
    for parse in (lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")),
                  *[(lambda f: (lambda s: datetime.strptime(s, f)))(f) for f in _DATE_FORMATS]):
        try:
            dt = parse(t)
            return iso(dt if dt.tzinfo else dt.replace(hour=dt.hour or 12))
        except ValueError:
            continue
    return None


def _read(path: str | Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise CsvImportError("The file is empty or has no header row.")
        header = {h: re.sub(r"\s+", " ", (h or "").strip().lower().replace("_", " ")) for h in reader.fieldnames}
        rows = []
        for raw in reader:
            row: dict[str, str] = {}
            for field, names in _ALIASES.items():
                wanted = {n.replace("_", " ") for n in names}
                for h, norm in header.items():
                    if norm in wanted and raw.get(h) not in (None, "") and field not in row:
                        row[field] = raw[h].strip()
            rows.append(row)
        return rows


def _external_id(row: dict[str, str]) -> str:
    if row.get("id"):
        return row["id"]
    basis = row.get("url") or f"{row.get('title', '')}|{row.get('price', '')}|{row.get('seller', '')}"
    return "manual-" + hashlib.sha1(basis.encode()).hexdigest()[:16]


def _truthy(text: str | None) -> bool:
    return (text or "").strip().lower() in ("1", "yes", "y", "true", "x")


def import_listings_csv(conn: sqlite3.Connection, platform_code: str, path: str | Path) -> tuple[int, list[str]]:
    """Returns (rows imported, problems). Rows with problems are skipped, not fatal."""
    listings, problems = [], []
    for n, row in enumerate(_read(path), start=2):
        price = parse_money(row.get("price"))
        if not row.get("title") or price is None:
            problems.append(f"Row {n}: needs a title and a price.")
            continue
        listings.append(SourceListing(
            external_id=_external_id(row), title=row["title"], price_cents=price, url=row.get("url"),
            shipping_cents=parse_money(row.get("shipping")), seller_name=row.get("seller"),
            seller_feedback_count=int(row["seller_feedback"]) if (row.get("seller_feedback") or "").isdigit() else None,
            size=row.get("size"), brand=row.get("brand"),
            condition=_CONDITION_WORDS.get((row.get("condition") or "").lower()),
            image_url=row.get("image_url"), local_pickup=_truthy(row.get("local_pickup")),
        ))
    ingest_listings(conn, platform_code, listings)
    return len(listings), problems


def import_comps_csv(conn: sqlite3.Connection, platform_code: str, path: str | Path,
                     *, source: str = "manual") -> tuple[int, list[str]]:
    """Import sold prices (from your notes, Terapeak research, etc.). Returns (rows added, problems)."""
    items, problems = [], []
    for n, row in enumerate(_read(path), start=2):
        price = parse_money(row.get("sold_price"))
        sold_at = parse_date(row.get("sold_date"))
        if not row.get("title") or price is None or sold_at is None:
            problems.append(f"Row {n}: needs a title, a sold price, and a sold date.")
            continue
        items.append(SoldItem(
            external_id=row.get("id") or _external_id({**row, "price": row.get("sold_price", "")}),
            title=row["title"], sold_price_cents=price, sold_at=sold_at,
            shipping_cents=parse_money(row.get("shipping")), listed_at=parse_date(row.get("listed_date")),
        ))
    added = record_sold(conn, platform_code, items, source=source)
    if added < len(items):
        problems.append(f"{len(items) - added} row(s) were already imported and were skipped.")
    return added, problems


def quick_add_listing(conn: sqlite3.Connection, platform_code: str, *, title: str, price_cents: int,
                      url: str | None = None, shipping_cents: int | None = None, seller: str | None = None,
                      size: str | None = None, brand: str | None = None, image_url: str | None = None,
                      seller_feedback_count: int | None = None, local_pickup: bool = False,
                      has_tag_photo: bool | None = None) -> int:
    row = {"url": url or "", "title": title, "price": str(price_cents), "seller": seller or ""}
    listing = SourceListing(
        external_id=_external_id(row), title=title, price_cents=price_cents, url=url,
        shipping_cents=shipping_cents, seller_name=seller, size=size, brand=brand, image_url=image_url,
        seller_feedback_count=seller_feedback_count, local_pickup=local_pickup, has_tag_photo=has_tag_photo,
    )
    return ingest_listings(conn, platform_code, [listing])[0]


def add_comp(conn: sqlite3.Connection, platform_code: str, *, title: str, sold_price_cents: int, sold_at: str,
             source: str = "manual", shipping_cents: int | None = None, listed_at: str | None = None) -> int:
    ext = "manual-" + hashlib.sha1(f"{title}|{sold_price_cents}|{sold_at}".encode()).hexdigest()[:16]
    return record_sold(conn, platform_code, [SoldItem(ext, title, sold_price_cents, sold_at, shipping_cents, listed_at)],
                       source=source)
