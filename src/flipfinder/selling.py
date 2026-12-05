"""Selling your inventory: listing drafts, where each item is listed, price changes, and view stats.

A draft is one item prepared for one platform. eBay drafts can be published
through eBay's API (see sources/ebay_sell.py). For the other platforms there is
no public listing API, so the app copies the listing text and opens the
platform's sell page for you to paste and post, then you mark it listed.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import settings
from .ingest import platform_id
from .settings import photo_dir
from .timeutil import days_between, iso, now
from .tracker import list_item


@dataclass(frozen=True)
class PlatformRules:
    title_max: int | None          # characters; None = no separate title field or no known limit
    description_max: int | None
    photos_max: int | None
    sell_url: str | None
    note: str = ""


# Limits as published by each platform when this was written. Platforms change them;
# the coach treats them as guidance, and eBay enforces its own on publish.
PLATFORM_RULES: dict[str, PlatformRules] = {
    "ebay": PlatformRules(80, None, 24, "https://www.ebay.com/sl/sell",
                          "Search ranks on the title and item specifics. Fill in every specific you can."),
    "poshmark": PlatformRules(80, 1500, 16, "https://poshmark.com/create-listing",
                              "The cover photo is cropped to a square in feeds. Buyers expect to send offers."),
    "depop": PlatformRules(None, 1000, None, "https://www.depop.com/products/create/",
                           "There's no title: the first line of the description acts as one. Up to 5 hashtags."),
    "mercari": PlatformRules(80, 1000, 12, "https://www.mercari.com/sell/"),
    "grailed": PlatformRules(None, None, None, "https://www.grailed.com/sell/new"),
    "vinted": PlatformRules(None, None, None, "https://www.vinted.com/items/new"),
    "local": PlatformRules(None, None, None, None, "Facebook Marketplace or in person: price for a quick cash sale."),
}

PHOTO_KINDS = ("item", "tag", "flaw", "measurement", "detail")
CONDITION_LABELS = {
    "new_with_tags": "New with tags", "new": "New without tags", "like_new": "Like new",
    "good": "Good, gently used", "fair": "Fair, has flaws", "poor": "Poor, for repair or parts",
}
MEASUREMENT_FIELDS = ("pit_to_pit", "length", "sleeve", "shoulders", "waist", "inseam", "rise", "leg_opening",
                      "insole", "width", "height", "depth")


@dataclass
class Draft:
    purchase_id: int
    platform: str
    id: int | None = None
    title: str = ""
    description: str = ""
    price_cents: int | None = None
    accepts_offers: bool = True
    free_shipping: bool = False
    brand: str | None = None
    size: str | None = None
    color: str | None = None
    department: str | None = None   # Men, Women, Unisex, Kids
    condition: str | None = None
    item_type: str | None = None
    measurements: dict[str, str] = field(default_factory=dict)  # name -> "22 in"
    photo_ids: list[int] = field(default_factory=list)          # in display order; first is the cover
    ebay_category_id: str | None = None
    aspects: dict[str, list[str]] = field(default_factory=dict)  # eBay item specifics beyond the named fields
    status: str = "draft"

    @property
    def rules(self) -> PlatformRules:
        return PLATFORM_RULES.get(self.platform, PlatformRules(None, None, None, None))


def _draft_from_row(conn: sqlite3.Connection, r: sqlite3.Row) -> Draft:
    code = conn.execute("SELECT code FROM platforms WHERE id = ?", (r["platform_id"],)).fetchone()[0]
    return Draft(
        id=r["id"], purchase_id=r["purchase_id"], platform=code, title=r["title"], description=r["description"],
        price_cents=r["price_cents"], accepts_offers=bool(r["accepts_offers"]), free_shipping=bool(r["free_shipping"]),
        brand=r["brand"], size=r["size"], color=r["color"], department=r["department"], condition=r["condition"],
        item_type=r["item_type"], measurements=json.loads(r["measurements_json"]),
        photo_ids=json.loads(r["photo_ids_json"]), ebay_category_id=r["ebay_category_id"],
        aspects=json.loads(r["aspects_json"]), status=r["status"],
    )


def get_draft(conn: sqlite3.Connection, draft_id: int) -> Draft:
    r = conn.execute("SELECT * FROM listing_drafts WHERE id = ?", (draft_id,)).fetchone()
    if r is None:
        raise ValueError(f"no draft {draft_id}")
    return _draft_from_row(conn, r)


def find_draft(conn: sqlite3.Connection, purchase_id: int, platform: str) -> Draft | None:
    r = conn.execute("SELECT * FROM listing_drafts WHERE purchase_id = ? AND platform_id = ?",
                     (purchase_id, platform_id(conn, platform))).fetchone()
    return _draft_from_row(conn, r) if r else None


def drafts_for(conn: sqlite3.Connection, purchase_id: int) -> list[Draft]:
    return [_draft_from_row(conn, r) for r in conn.execute(
        "SELECT * FROM listing_drafts WHERE purchase_id = ? ORDER BY id", (purchase_id,))]


def save_draft(conn: sqlite3.Connection, d: Draft) -> int:
    if d.condition is not None and d.condition not in CONDITION_LABELS:
        raise ValueError(f"unknown condition {d.condition!r}")
    if d.price_cents is not None and d.price_cents < 0:
        raise ValueError("price can't be negative")
    values = dict(
        title=d.title.strip(), description=d.description.strip(), price_cents=d.price_cents,
        accepts_offers=int(d.accepts_offers), free_shipping=int(d.free_shipping), brand=d.brand, size=d.size,
        color=d.color, department=d.department, condition=d.condition, item_type=d.item_type,
        measurements_json=json.dumps({k: v for k, v in d.measurements.items() if str(v).strip()}),
        photo_ids_json=json.dumps(d.photo_ids), ebay_category_id=d.ebay_category_id,
        aspects_json=json.dumps(d.aspects), status=d.status, updated_at=iso(now()),
    )
    if d.id is None:
        values.update(purchase_id=d.purchase_id, platform_id=platform_id(conn, d.platform), created_at=values["updated_at"])
        cols = ", ".join(values)
        cur = conn.execute(f"INSERT INTO listing_drafts ({cols}) VALUES ({', '.join('?' * len(values))})",
                           tuple(values.values()))
        d.id = cur.lastrowid
    else:
        sets = ", ".join(f"{k} = ?" for k in values)
        conn.execute(f"UPDATE listing_drafts SET {sets} WHERE id = ?", (*values.values(), d.id))
    conn.commit()
    return d.id


def delete_draft(conn: sqlite3.Connection, draft_id: int) -> None:
    conn.execute("DELETE FROM listing_drafts WHERE id = ?", (draft_id,))
    conn.commit()


def new_draft(conn: sqlite3.Connection, purchase_id: int, platform: str) -> Draft:
    """A draft pre-filled from the purchase, the brand dictionary, and your sold comps (not saved yet)."""
    from . import coach  # coach imports this module

    existing = find_draft(conn, purchase_id, platform)
    if existing:
        return existing
    p = conn.execute(
        "SELECT p.*, b.name AS brand_name FROM purchases p LEFT JOIN brands b ON b.id = p.brand_id WHERE p.id = ?",
        (purchase_id,)).fetchone()
    if p is None:
        raise ValueError(f"no purchase {purchase_id}")
    from .matching import TitleParser

    parsed = TitleParser.from_db(conn).parse(p["title"])
    d = Draft(
        purchase_id=purchase_id, platform=platform, brand=p["brand_name"] or parsed.brand,
        size=p["size"] or parsed.size, item_type=p["item_type"] or parsed.item_type,
        condition=parsed.condition or "good", title=p["title"],
        photo_ids=[r[0] for r in conn.execute(
            "SELECT id FROM purchase_photos WHERE purchase_id = ? ORDER BY sort_order, id", (purchase_id,))],
        free_shipping=platform not in ("poshmark", "vinted", "local")
        and settings.get(conn, "sell.charge_shipping", "1") == "0",
    )
    market = coach.market_for(conn, d)
    d.title = coach.suggest_title(d, market, with_keywords=False) or p["title"]
    bands = market.bands
    if bands:
        d.price_cents = coach.suggested_list_price(bands, d.accepts_offers, platform)
    elif p["predicted_sale_cents"]:
        d.price_cents = p["predicted_sale_cents"]
    d.description = coach.suggest_description(d)
    return d


# -- photos ---------------------------------------------------------------------

@dataclass(frozen=True)
class Photo:
    id: int
    path: Path        # absolute
    kind: str
    caption: str | None


def photos(conn: sqlite3.Connection, purchase_id: int, *, base_dir: Path | None = None) -> list[Photo]:
    base = base_dir or photo_dir()
    return [Photo(r["id"], base / r["path"], r["kind"], r["caption"]) for r in conn.execute(
        "SELECT * FROM purchase_photos WHERE purchase_id = ? ORDER BY sort_order, id", (purchase_id,))]


def set_photo_kind(conn: sqlite3.Connection, photo_id: int, kind: str) -> None:
    if kind not in PHOTO_KINDS:
        raise ValueError(f"photo kind must be one of {', '.join(PHOTO_KINDS)}")
    conn.execute("UPDATE purchase_photos SET kind = ? WHERE id = ?", (kind, photo_id))
    conn.commit()


def draft_photos(conn: sqlite3.Connection, d: Draft, *, base_dir: Path | None = None) -> list[Photo]:
    """The draft's photos in its order; with none chosen, every photo of the item."""
    all_photos = {p.id: p for p in photos(conn, d.purchase_id, base_dir=base_dir)}
    if not d.photo_ids:
        return list(all_photos.values())
    return [all_photos[i] for i in d.photo_ids if i in all_photos]


# -- listing text -----------------------------------------------------------------

def _measure_label(key: str) -> str:
    return key.replace("_", " ").capitalize()


def listing_text(d: Draft) -> str:
    """Everything to paste into a platform's sell form, in the order those forms ask for it."""
    lines = []
    if d.platform != "depop":  # Depop has no title field
        lines += [f"TITLE: {d.title}", ""]
    lines += [d.description, ""]
    details = [("Price", f"${d.price_cents / 100:.2f}" if d.price_cents is not None else ""),
               ("Brand", d.brand), ("Size", d.size), ("Color", d.color), ("Department", d.department),
               ("Condition", CONDITION_LABELS.get(d.condition or "", ""))]
    lines += [f"{k}: {v}" for k, v in details if v]
    return "\n".join(lines).strip() + "\n"


# -- listings, price changes, stats ----------------------------------------------

def mark_listed(conn: sqlite3.Connection, draft_id: int, *, url: str | None = None, external_id: str | None = None,
                offer_id: str | None = None, listed_at: str | None = None) -> int:
    d = get_draft(conn, draft_id)
    if d.price_cents is None:
        raise ValueError("set a price before listing")
    listed_at = listed_at or iso(now())
    il = list_item(conn, d.purchase_id, d.platform, d.price_cents, url=url, listed_at=listed_at)
    conn.execute("UPDATE item_listings SET draft_id = ?, external_id = ?, offer_id = ? WHERE id = ?",
                 (draft_id, external_id, offer_id, il))
    conn.execute("INSERT INTO item_listing_prices (item_listing_id, changed_at, price_cents) VALUES (?, ?, ?)",
                 (il, listed_at, d.price_cents))
    conn.execute("UPDATE listing_drafts SET status = 'listed', updated_at = ? WHERE id = ?", (listed_at, draft_id))
    conn.commit()
    return il


def change_price(conn: sqlite3.Connection, item_listing_id: int, price_cents: int, *, at: str | None = None) -> None:
    if price_cents < 0:
        raise ValueError("price can't be negative")
    at = at or iso(now())
    conn.execute("UPDATE item_listings SET list_price_cents = ? WHERE id = ?", (price_cents, item_listing_id))
    conn.execute("INSERT INTO item_listing_prices (item_listing_id, changed_at, price_cents) VALUES (?, ?, ?)",
                 (item_listing_id, at, price_cents))
    conn.execute("""UPDATE listing_drafts SET price_cents = ?, updated_at = ?
                    WHERE id = (SELECT draft_id FROM item_listings WHERE id = ?)""", (price_cents, at, item_listing_id))
    conn.commit()


def end_listing(conn: sqlite3.Connection, item_listing_id: int, *, at: str | None = None) -> None:
    """Take a listing down (unsold). The item goes back to in hand if it's listed nowhere else."""
    at = at or iso(now())
    row = conn.execute("SELECT purchase_id, draft_id FROM item_listings WHERE id = ?", (item_listing_id,)).fetchone()
    if row is None:
        raise ValueError(f"no listing {item_listing_id}")
    conn.execute("UPDATE item_listings SET ended_at = ? WHERE id = ? AND ended_at IS NULL", (at, item_listing_id))
    if row["draft_id"]:
        conn.execute("UPDATE listing_drafts SET status = 'draft' WHERE id = ?", (row["draft_id"],))
    still = conn.execute("SELECT 1 FROM item_listings WHERE purchase_id = ? AND ended_at IS NULL",
                         (row["purchase_id"],)).fetchone()
    if not still:
        conn.execute("UPDATE purchases SET status = 'in_hand' WHERE id = ? AND status = 'listed'", (row["purchase_id"],))
    conn.commit()


def record_stats(conn: sqlite3.Connection, item_listing_id: int, *, impressions: int | None = None,
                 views: int | None = None, likes: int | None = None, offers: int | None = None,
                 source: str = "manual", at: str | None = None) -> int:
    """Totals as shown on the platform right now (not the change since last time)."""
    if all(v is None for v in (impressions, views, likes, offers)):
        raise ValueError("enter at least one number")
    cur = conn.execute(
        """INSERT INTO listing_stats (item_listing_id, captured_at, source, impressions, views, likes, offers)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (item_listing_id, at or iso(now()), source, impressions, views, likes, offers))
    conn.commit()
    return cur.lastrowid


@dataclass(frozen=True)
class Stats:
    captured_at: str
    impressions: int | None
    views: int | None
    likes: int | None
    offers: int | None


def latest_stats(conn: sqlite3.Connection, item_listing_id: int) -> Stats | None:
    """The newest value of each number (a later entry may have left some blank)."""
    rows = conn.execute("SELECT * FROM listing_stats WHERE item_listing_id = ? ORDER BY captured_at DESC, id DESC",
                        (item_listing_id,)).fetchall()
    if not rows:
        return None
    pick = {k: next((r[k] for r in rows if r[k] is not None), None) for k in ("impressions", "views", "likes", "offers")}
    return Stats(rows[0]["captured_at"], **pick)


@dataclass(frozen=True)
class ActiveListing:
    id: int
    purchase_id: int
    title: str
    platform: str
    platform_name: str
    price_cents: int
    first_price_cents: int
    listed_at: str
    days_listed: int
    url: str | None
    external_id: str | None
    offer_id: str | None
    draft_id: int | None
    cost_basis_cents: int
    stats: Stats | None


def active_listings(conn: sqlite3.Connection, *, at: str | None = None) -> list[ActiveListing]:
    at = at or iso(now())
    out = []
    for r in conn.execute(
        """SELECT il.*, p.title, pl.code, pl.name AS platform_name, v.cost_basis_cents,
                  (SELECT price_cents FROM item_listing_prices x WHERE x.item_listing_id = il.id
                   ORDER BY changed_at, id LIMIT 1) AS first_price
           FROM item_listings il JOIN purchases p ON p.id = il.purchase_id
           JOIN platforms pl ON pl.id = il.platform_id JOIN v_flip_pnl v ON v.purchase_id = p.id
           WHERE il.ended_at IS NULL ORDER BY il.listed_at"""
    ):
        out.append(ActiveListing(
            id=r["id"], purchase_id=r["purchase_id"], title=r["title"], platform=r["code"],
            platform_name=r["platform_name"], price_cents=r["list_price_cents"],
            first_price_cents=r["first_price"] if r["first_price"] is not None else r["list_price_cents"],
            listed_at=r["listed_at"], days_listed=max(0, int(days_between(r["listed_at"], at))), url=r["url"],
            external_id=r["external_id"], offer_id=r["offer_id"], draft_id=r["draft_id"],
            cost_basis_cents=r["cost_basis_cents"], stats=latest_stats(conn, r["id"]),
        ))
    return out


def unlisted_inventory(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Items you have (or have coming) that aren't listed anywhere yet, oldest first."""
    return conn.execute(
        """SELECT p.*, v.cost_basis_cents,
                  (SELECT COUNT(*) FROM purchase_photos ph WHERE ph.purchase_id = p.id) AS photo_count,
                  (SELECT COUNT(*) FROM listing_drafts d WHERE d.purchase_id = p.id) AS draft_count
           FROM purchases p JOIN v_flip_pnl v ON v.purchase_id = p.id
           WHERE p.status IN ('in_hand', 'in_transit')
             AND NOT EXISTS (SELECT 1 FROM item_listings il WHERE il.purchase_id = p.id AND il.ended_at IS NULL)
           ORDER BY p.purchased_at"""
    ).fetchall()



# -- eBay -------------------------------------------------------------------------

def ebay_seller(conn: sqlite3.Connection):
    """An EbaySeller from your saved keys and seller sign-in."""
    from .sources.base import SourceError
    from .sources.ebay_sell import EbaySeller

    creds = settings.get_ebay_credentials()
    if not creds:
        raise SourceError("Add your eBay developer keys in Settings first.")
    return EbaySeller(creds[0], creds[1], runame=settings.get(conn, "ebay.runame"),
                      refresh_token=settings.get_ebay_seller_token(),
                      sandbox=settings.get_int(conn, "ebay.sandbox", 0) == 1)


def ebay_aspects(d: Draft) -> dict[str, list[str]]:
    aspects = {k: list(v) for k, v in d.aspects.items() if v}
    for name, value in (("Brand", d.brand), ("Size", d.size), ("Color", d.color), ("Department", d.department),
                        ("Type", (d.item_type or "").capitalize() or None)):
        if value and name not in aspects:
            aspects[name] = [value]
    return aspects


def ebay_sku(d: Draft) -> str:
    return f"FF-{d.purchase_id}"


def publish_ebay(conn: sqlite3.Connection, draft_id: int, seller, *, base_dir: Path | None = None) -> int:
    """Upload photos, create the eBay listing, and record it. Returns the item_listings id."""
    from .sources.base import SourceError

    d = get_draft(conn, draft_id)
    if d.platform != "ebay":
        raise ValueError("this draft isn't for eBay")
    missing = [label for label, v in (("price", d.price_cents), ("title", d.title), ("eBay category", d.ebay_category_id))
               if not v]
    if missing:
        raise SourceError("Set the " + ", ".join(missing) + " first.")
    policies = {k: settings.get(conn, f"ebay.policy.{k}") for k in ("fulfillment", "payment", "return")}
    if not all(policies.values()):
        raise SourceError("Pick your eBay shipping, payment, and return policies in Settings first.")
    postal = settings.get(conn, "ebay.postal_code")
    if not postal:
        raise SourceError("Enter your ship-from ZIP code in Settings first.")
    location = settings.get(conn, "ebay.location_key", "flipfinder-home")
    seller.ensure_location(location, postal)
    pics = draft_photos(conn, d, base_dir=base_dir)
    if not pics:
        raise SourceError("Add photos to the item first.")
    urls = [seller.upload_photo(p.path) for p in pics[:24]]
    previous = conn.execute("SELECT offer_id FROM item_listings WHERE draft_id = ? AND offer_id IS NOT NULL "
                            "ORDER BY id DESC LIMIT 1", (draft_id,)).fetchone()
    flaws = next((line.split(":", 1)[1].strip() for line in d.description.splitlines()
                  if line.lower().startswith("flaws:")), None)
    result = seller.publish(
        sku=ebay_sku(d), title=d.title, description=d.description.replace("\n", "<br>"), price_cents=d.price_cents,
        condition=d.condition, category_id=d.ebay_category_id, aspects=ebay_aspects(d), image_urls=urls,
        policies=policies, location_key=location, best_offer=d.accepts_offers, condition_note=flaws,
        offer_id=previous[0] if previous else None,
    )
    return mark_listed(conn, draft_id, url=result.url, external_id=result.listing_id, offer_id=result.offer_id)


def sync_ebay_stats(conn: sqlite3.Connection, seller, *, at: str | None = None) -> int:
    """Pull impressions and views for your live eBay listings. Returns how many were updated."""
    live = {l.external_id: l for l in active_listings(conn) if l.platform == "ebay" and l.external_id}
    if not live:
        return 0
    n = 0
    for t in seller.traffic(list(live)):
        listing = live.get(t.listing_id)
        if listing and (t.impressions is not None or t.views is not None):
            record_stats(conn, listing.id, impressions=t.impressions, views=t.views, source="ebay_api", at=at)
            n += 1
    return n
