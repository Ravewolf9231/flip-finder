"""Store listings and sold comps, keep price history, and detect probable sales.

Every observed listing gets a snapshot row, so price history builds from the
first search. A listing that stops appearing in a search is marked 'gone' only
after `confirm_runs` complete runs of that search in a row missed it (a run is
complete when it returned fewer results than its page limit, so nothing was cut
off). Each gone listing becomes an 'inferred' sold comp; if it reappears, it's
reactivated and the inferred comp is deleted.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Iterable

from .matching import TitleParser
from .sources.base import SoldItem, SourceListing
from .timeutil import iso, now


def platform_id(conn: sqlite3.Connection, code: str) -> int:
    row = conn.execute("SELECT id FROM platforms WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown platform {code!r}")
    return row[0]


def _brand_id_for(conn: sqlite3.Connection, name: str | None) -> int | None:
    if not name:
        return None
    row = conn.execute(
        "SELECT b.id FROM brands b WHERE b.name = ? "
        "UNION SELECT a.brand_id FROM brand_aliases a WHERE a.alias = ? LIMIT 1",
        (name.strip(), name.strip().lower()),
    ).fetchone()
    return row[0] if row else None


def ingest_listings(
    conn: sqlite3.Connection,
    platform_code: str,
    listings: Iterable[SourceListing],
    *,
    query_key: str | None = None,
    page_limit: int | None = None,
    at: str | None = None,
    parser: TitleParser | None = None,
) -> list[int]:
    """Insert or update listings, snapshot each one, and record the search run. Returns listing ids."""
    at = at or iso(now())
    pid = platform_id(conn, platform_code)
    parser = parser or TitleParser.from_db(conn)
    listings = list(listings)
    ids: list[int] = []

    for item in listings:
        parsed = parser.parse(item.title, brand_hint=item.brand)
        brand_id = parsed.brand_id if parsed.brand_id is not None else _brand_id_for(conn, item.brand)
        values = dict(
            url=item.url, title=item.title, brand_id=brand_id, item_type=parsed.item_type,
            size=item.size or parsed.size, condition=item.condition or parsed.condition,
            price_cents=item.price_cents, shipping_cents=item.shipping_cents, currency=item.currency,
            seller_name=item.seller_name, seller_feedback_count=item.seller_feedback_count,
            seller_rating_bps=item.seller_rating_bps, location=item.location,
            local_pickup=int(item.local_pickup), image_url=item.image_url,
            has_tag_photo=None if item.has_tag_photo is None else int(item.has_tag_photo),
            model_key=parsed.model_key, title_tokens=" ".join(parsed.tokens),
            raw_json=json.dumps(item.raw) if item.raw is not None else None,
        )
        existing = conn.execute(
            "SELECT id, status, image_url FROM listings WHERE platform_id = ? AND external_id = ?",
            (pid, item.external_id),
        ).fetchone()
        if existing is None:
            cols = ["platform_id", "external_id", "first_seen_at", "last_seen_at", *values]
            cur = conn.execute(
                f"INSERT INTO listings ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [pid, item.external_id, at, at, *values.values()],
            )
            lid = cur.lastrowid
        else:
            lid = existing["id"]
            if existing["image_url"] != item.image_url:
                values["image_hash"] = None  # photo changed: rehash
            sets = ", ".join(f"{k} = ?" for k in values)
            conn.execute(f"UPDATE listings SET {sets}, last_seen_at = ? WHERE id = ?", [*values.values(), at, lid])
            if existing["status"] == "gone":
                conn.execute("UPDATE listings SET status = 'active', gone_at = NULL WHERE id = ?", (lid,))
                conn.execute("DELETE FROM sold_comps WHERE listing_id = ? AND source = 'inferred'", (lid,))
        conn.execute(
            "INSERT OR REPLACE INTO listing_snapshots (listing_id, captured_at, price_cents, shipping_cents, is_active) "
            "VALUES (?, ?, ?, ?, 1)",
            (lid, at, item.price_cents, item.shipping_cents),
        )
        ids.append(lid)

    if query_key is not None:
        complete = page_limit is not None and len(listings) < page_limit
        run = conn.execute(
            "INSERT INTO search_runs (query_key, platform_id, ran_at, result_count, complete) VALUES (?, ?, ?, ?, ?)",
            (query_key, pid, at, len(listings), int(complete)),
        ).lastrowid
        conn.executemany(
            "INSERT OR IGNORE INTO listing_search_hits (search_run_id, listing_id) VALUES (?, ?)",
            [(run, lid) for lid in ids],
        )
    conn.commit()
    return ids


def record_sold(
    conn: sqlite3.Connection,
    platform_code: str,
    items: Iterable[SoldItem],
    *,
    source: str = "api",
    parser: TitleParser | None = None,
) -> int:
    """Store confirmed sales as comps. Duplicates (same platform + id) are skipped. Returns rows added."""
    pid = platform_id(conn, platform_code)
    parser = parser or TitleParser.from_db(conn)
    added = 0
    for s in items:
        p = parser.parse(s.title)
        cur = conn.execute(
            """INSERT OR IGNORE INTO sold_comps
               (platform_id, external_id, title, brand_id, item_type, size, condition, sold_price_cents,
                shipping_cents, listed_at, sold_at, source, model_key, title_tokens)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (pid, s.external_id, s.title, p.brand_id, p.item_type, p.size, s.condition or p.condition,
             s.sold_price_cents, s.shipping_cents, s.listed_at, s.sold_at, source, p.model_key, " ".join(p.tokens)),
        )
        added += cur.rowcount
    conn.commit()
    return added


def sweep_gone(conn: sqlite3.Connection, *, confirm_runs: int = 2) -> list[int]:
    """Mark listings that dropped out of complete searches as gone, and log them as inferred sales."""
    gone: list[int] = []
    queries = conn.execute("SELECT DISTINCT query_key, platform_id FROM search_runs").fetchall()
    for q in queries:
        recent = conn.execute(
            "SELECT id, ran_at, complete FROM search_runs WHERE query_key = ? AND platform_id = ? "
            "ORDER BY ran_at DESC, id DESC LIMIT ?",
            (q["query_key"], q["platform_id"], confirm_runs),
        ).fetchall()
        if len(recent) < confirm_runs or not all(r["complete"] for r in recent):
            continue
        earliest = min(r["ran_at"] for r in recent)
        recent_ids = [r["id"] for r in recent]
        marks = ",".join("?" * len(recent_ids))
        candidates = conn.execute(
            f"""
            SELECT l.*, MAX(sr.ran_at) AS last_hit
            FROM listings l
            JOIN listing_search_hits h ON h.listing_id = l.id
            JOIN search_runs sr ON sr.id = h.search_run_id
            WHERE sr.query_key = ? AND sr.platform_id = ? AND l.status = 'active'
              AND l.last_seen_at < ?
              AND l.id NOT IN (SELECT listing_id FROM listing_search_hits WHERE search_run_id IN ({marks}))
            GROUP BY l.id
            """,
            (q["query_key"], q["platform_id"], earliest, *recent_ids),
        ).fetchall()
        for l in candidates:
            gone_at = conn.execute(
                "SELECT MIN(ran_at) FROM search_runs WHERE query_key = ? AND platform_id = ? AND ran_at > ?",
                (q["query_key"], q["platform_id"], l["last_hit"]),
            ).fetchone()[0]
            conn.execute("UPDATE listings SET status = 'gone', gone_at = ? WHERE id = ?", (gone_at, l["id"]))
            conn.execute(
                "INSERT INTO listing_snapshots (listing_id, captured_at, price_cents, shipping_cents, is_active) "
                "VALUES (?, ?, ?, ?, 0) ON CONFLICT DO NOTHING",
                (l["id"], gone_at, l["price_cents"], l["shipping_cents"]),
            )
            conn.execute(
                """INSERT OR IGNORE INTO sold_comps
                   (platform_id, external_id, title, brand_id, item_type, size, condition, sold_price_cents,
                    shipping_cents, listed_at, sold_at, source, listing_id, model_key, title_tokens)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'inferred', ?, ?, ?)""",
                (l["platform_id"], l["external_id"], l["title"], l["brand_id"], l["item_type"], l["size"],
                 l["condition"], l["price_cents"], l["shipping_cents"], l["first_seen_at"], gone_at, l["id"],
                 l["model_key"], l["title_tokens"]),
            )
            gone.append(l["id"])
    conn.commit()
    return gone
