"""What the setup assistant does, separate from its screens so it can be tested.

Starter searches are well-known resale categories with a buy-price cap that leaves room for
profit at typical sold prices. They're starting points: the Deals tab scores every result
against your own sold comps, and you can edit or delete any search in the Searches tab.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from . import settings
from .alerts import save_search


@dataclass(frozen=True)
class Starter:
    name: str
    query: str
    max_price_cents: int
    group: str


STARTERS: tuple[Starter, ...] = (
    Starter("Carhartt Detroit jacket", "carhartt detroit jacket", 6000, "Workwear"),
    Starter("Carhartt chore coat", "carhartt chore coat", 4500, "Workwear"),
    Starter("Carhartt double knee pants", "carhartt double knee", 3000, "Workwear"),
    Starter("Dickies work pants", "dickies 874 work pants", 1500, "Workwear"),
    Starter("Levi's 501 jeans", "levis 501", 2000, "Denim"),
    Starter("Levi's orange tab", "levis orange tab vintage", 2500, "Denim"),
    Starter("Wrangler vintage jeans", "wrangler vintage jeans", 1800, "Denim"),
    Starter("Patagonia fleece", "patagonia fleece", 3500, "Outdoor"),
    Starter("Patagonia Synchilla", "patagonia synchilla snap-t", 3500, "Outdoor"),
    Starter("The North Face Nuptse", "north face nuptse", 8000, "Outdoor"),
    Starter("Arc'teryx jacket", "arcteryx jacket", 12000, "Outdoor"),
    Starter("Barbour waxed jacket", "barbour waxed jacket", 9000, "Outdoor"),
    Starter("Pendleton wool shirt", "pendleton wool shirt", 3000, "Vintage"),
    Starter("Harley-Davidson tee", "vintage harley davidson t shirt", 3000, "Vintage"),
    Starter("Vintage Nike windbreaker", "vintage nike windbreaker", 3000, "Vintage"),
    Starter("Ralph Lauren sweater", "polo ralph lauren sweater", 2500, "Vintage"),
    Starter("Red Wing boots", "red wing boots", 9000, "Shoes"),
    Starter("Dr. Martens boots", "dr martens boots", 5000, "Shoes"),
    Starter("Lululemon", "lululemon", 2500, "Women's"),
    Starter("Free People", "free people", 2000, "Women's"),
)
DEFAULT_PICKS = ("carhartt detroit jacket", "levis 501", "patagonia fleece", "north face nuptse",
                 "vintage harley davidson t shirt")


def parse_custom(text: str) -> list[str]:
    """Your own searches, typed one per line or separated by commas."""
    out = []
    for part in re.split(r"[,\n;]", text or ""):
        q = " ".join(part.split())
        if len(q) >= 3 and q.lower() not in (x.lower() for x in out):
            out.append(q)
    return out


def existing_queries(conn: sqlite3.Connection) -> set[str]:
    return {r[0].strip().lower() for r in conn.execute("SELECT query FROM saved_searches")}


def add_searches(conn: sqlite3.Connection, starters: list[Starter], custom: list[str], *,
                 min_profit_cents: int, min_score: int, custom_max_cents: int | None = None) -> int:
    """Save the chosen searches, skipping any you already have. Returns how many were added."""
    have = existing_queries(conn)
    added = 0
    for name, query, cap in [(s.name, s.query, s.max_price_cents) for s in starters] + \
                            [(q, q, custom_max_cents) for q in custom]:
        if query.lower() in have:
            continue
        save_search(conn, name, query, max_price_cents=cap, min_profit_cents=min_profit_cents,
                    min_flip_score=min_score)
        have.add(query.lower())
        added += 1
    return added


@dataclass
class Profile:
    platform: str = "ebay"
    zip_code: str = ""
    buyer_pays_shipping: bool = True
    purchase_tax_pct: float = 0.0
    weekly_goal: int = 10
    refresh_hours: int = 3


def load_profile(conn: sqlite3.Connection) -> Profile:
    return Profile(
        platform=settings.get(conn, "sell.platform", "ebay") or "ebay",
        zip_code=settings.get(conn, "ebay.postal_code", "") or "",
        buyer_pays_shipping=settings.get_int(conn, "sell.charge_shipping", 1) == 1,
        purchase_tax_pct=settings.get_int(conn, "tax.purchase_rate_bps", 0) / 100,
        weekly_goal=settings.get_int(conn, "goal.weekly_listings", 10),
        refresh_hours=settings.get_int(conn, "refresh.hours", 3),
    )


def save_profile(conn: sqlite3.Connection, p: Profile) -> None:
    zip_code = p.zip_code.strip()
    if zip_code and not re.fullmatch(r"\d{5}(-\d{4})?", zip_code):
        raise ValueError("ZIP code should look like 12345.")
    settings.put(conn, "sell.platform", p.platform)
    settings.put(conn, "ebay.postal_code", zip_code)
    settings.put(conn, "sell.charge_shipping", int(p.buyer_pays_shipping))
    settings.put(conn, "tax.purchase_rate_bps", round(max(0.0, min(p.purchase_tax_pct, 20.0)) * 100))
    settings.put(conn, "goal.weekly_listings", max(1, int(p.weekly_goal)))
    settings.put(conn, "refresh.hours", max(1, min(24, int(p.refresh_hours))))


def needs_setup(conn: sqlite3.Connection) -> bool:
    return settings.get(conn, "setup.done") != "1"


def mark_done(conn: sqlite3.Connection) -> None:
    settings.put(conn, "setup.done", "1")
