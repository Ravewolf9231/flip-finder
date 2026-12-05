"""Flat shipping estimates by item type and weight band.

Start with these estimates, then replace the rates in the shipping_rates table
with what you actually pay. Listings with local pickup skip inbound shipping.
"""

from __future__ import annotations

import sqlite3

PACKAGING_OUNCES = 2
DEFAULT_SERVICE = "usps_ground_advantage"


def item_ounces(conn: sqlite3.Connection, item_type: str | None) -> int:
    row = conn.execute("SELECT ounces FROM item_weights WHERE item_type = ?", (item_type or "item",)).fetchone()
    if row is None:
        row = conn.execute("SELECT ounces FROM item_weights WHERE item_type = 'item'").fetchone()
    return (row[0] if row else 24) + PACKAGING_OUNCES


def label_cents(conn: sqlite3.Connection, ounces: int, service: str = DEFAULT_SERVICE) -> int:
    row = conn.execute(
        "SELECT rate_cents FROM shipping_rates WHERE service = ? AND max_ounces >= ? ORDER BY max_ounces LIMIT 1",
        (service, ounces),
    ).fetchone()
    if row is None:  # heavier than every band: use the top band
        row = conn.execute(
            "SELECT rate_cents FROM shipping_rates WHERE service = ? ORDER BY max_ounces DESC LIMIT 1", (service,)
        ).fetchone()
    if row is None:
        raise ValueError(f"No shipping rates on file for {service}.")
    return row[0]


def estimate_label(conn: sqlite3.Connection, item_type: str | None, service: str = DEFAULT_SERVICE) -> int:
    return label_cents(conn, item_ounces(conn, item_type), service)
