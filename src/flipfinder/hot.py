"""'Hot and cheap': items selling fast right now, listed well below their comps.

velocity  = sales per week for the item's model over the last `days` days
            (confirmed and inferred sales both count)
discount  = 1 - ask / median sold price
hot score = 100 * min(1, velocity / 3 per week) * min(1, discount / 50%)

Items with an unknown brand are left out: "any unbranded jacket" isn't a model.
Listings whose titles admit to being replicas are left out too, and so are
listings that would lose money after fees and shipping (below median isn't
the same as profitable).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from .timeutil import days_ago

FULL_VELOCITY_PER_WEEK = 3.0
FULL_DISCOUNT = 0.5


@dataclass(frozen=True)
class HotItem:
    listing_id: int
    title: str
    platform: str
    url: str | None
    price_cents: int
    median_cents: int
    discount: float
    sales_per_week: float
    profit_cents: int | None
    flip_score: int
    hot_score: int
    flags: tuple[str, ...] = ()


def hot_and_cheap(
    conn: sqlite3.Connection, *, days: int = 14, min_discount: float = 0.2, min_sales: int = 2,
    min_profit_cents: int | None = 1, limit: int = 100
) -> list[HotItem]:
    since = days_ago(days)
    velocity = {
        r[0]: r[1] / (days / 7)
        for r in conn.execute(
            "SELECT model_key, COUNT(*) FROM sold_comps WHERE sold_at >= ? AND model_key IS NOT NULL "
            "AND model_key NOT LIKE 'unknown:%' GROUP BY model_key HAVING COUNT(*) >= ?",
            (since, min_sales),
        )
    }
    if not velocity:
        return []
    rows = conn.execute(
        """
        SELECT l.id, l.title, p.code AS platform, l.url, l.price_cents, l.model_key,
               e.median_cents, e.profit_cents, e.flip_score, e.flags_json
        FROM listings l
        JOIN platforms p ON p.id = l.platform_id
        JOIN listing_evaluations e ON e.listing_id = l.id
        WHERE l.status = 'active' AND e.median_cents > 0
        """
    ).fetchall()
    out = []
    for r in rows:
        v = velocity.get(r["model_key"])
        if v is None:
            continue
        flags = json.loads(r["flags_json"])
        if any(f["code"] == "replica_words" for f in flags):
            continue
        if min_profit_cents is not None and (r["profit_cents"] is None or r["profit_cents"] < min_profit_cents):
            continue
        discount = 1 - r["price_cents"] / r["median_cents"]
        if discount < min_discount:
            continue
        hot = round(100 * min(1, v / FULL_VELOCITY_PER_WEEK) * min(1, discount / FULL_DISCOUNT))
        out.append(HotItem(r["id"], r["title"], r["platform"], r["url"], r["price_cents"], r["median_cents"],
                           round(discount, 3), round(v, 2), r["profit_cents"], r["flip_score"], hot,
                           tuple(f["label"] for f in flags if f["penalty"] > 0)))
    out.sort(key=lambda h: (h.hot_score, h.discount), reverse=True)
    return out[:limit]
