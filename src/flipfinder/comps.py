"""Comp engine: find recent sales of the same item and summarize them.

Matching, from strongest to weakest:
  1. same model key (brand + recognized model, e.g. carhartt:detroit)
  2. same brand and item type, with overlapping title words
  3. unknown brand: same item type with strongly overlapping title words
Size matches are preferred when there are enough of them.

Confidence grows with the number of comps: weight / (weight + 5), so 2 comps
give about 0.29, 10 give 0.67, 25 give 0.83. Inferred sales (a listing that
vanished) count half, because some of those were ended, not sold.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .matching import ParsedTitle, token_similarity
from .profit import lower_quartile, median
from .timeutil import days_ago, days_between

SOURCE_WEIGHT = {"api": 1.0, "manual": 1.0, "terapeak": 1.0, "inferred": 0.5}
CONFIDENCE_K = 5.0
MIN_SIZE_MATCHES = 3


@dataclass(frozen=True)
class CompStats:
    count: int
    median_cents: int | None
    lower_quartile_cents: int | None
    confidence: float                 # 0..1
    avg_days_to_sell: float | None
    sell_through: float | None        # sold / (sold + still listed), last 30 days
    sold_last_30: int
    size_matched: bool

    @property
    def expected_sale_cents(self) -> int | None:
        return self.lower_quartile_cents


EMPTY = CompStats(0, None, None, 0.0, None, None, 0, False)


def find_comps(
    conn: sqlite3.Connection,
    parsed: ParsedTitle,
    *,
    lookback_days: int = 90,
    exclude_listing_id: int | None = None,
) -> list[sqlite3.Row]:
    since = days_ago(lookback_days)
    model_key = parsed.model_key
    rows: list[sqlite3.Row]
    if parsed.model:
        rows = conn.execute(
            "SELECT * FROM sold_comps WHERE model_key = ? AND sold_at >= ?", (model_key, since)
        ).fetchall()
        threshold = 0.0
    elif parsed.brand_id is not None:
        rows = conn.execute(
            "SELECT * FROM sold_comps WHERE brand_id = ? AND sold_at >= ? AND (item_type = ? OR ? IS NULL)",
            (parsed.brand_id, since, parsed.item_type, parsed.item_type),
        ).fetchall()
        threshold = 0.2 if parsed.tokens else 0.0
    else:
        if parsed.item_type is None or not parsed.tokens:
            return []
        rows = conn.execute(
            "SELECT * FROM sold_comps WHERE brand_id IS NULL AND item_type = ? AND sold_at >= ?",
            (parsed.item_type, since),
        ).fetchall()
        threshold = 0.4

    matched = [
        r for r in rows
        if (exclude_listing_id is None or r["listing_id"] != exclude_listing_id)
        and (threshold == 0.0 or token_similarity(parsed.tokens, (r["title_tokens"] or "").split()) >= threshold)
    ]
    if parsed.size:
        same_size = [r for r in matched if (r["size"] or "").upper() == parsed.size.upper()]
        if len(same_size) >= MIN_SIZE_MATCHES:
            return same_size
    return matched


def summarize(conn: sqlite3.Connection, comps: list[sqlite3.Row], parsed: ParsedTitle) -> CompStats:
    if not comps:
        return EMPTY
    prices = [r["sold_price_cents"] for r in comps]
    weight = sum(SOURCE_WEIGHT.get(r["source"], 1.0) for r in comps)
    durations = [
        days_between(r["listed_at"], r["sold_at"])
        for r in comps
        if r["listed_at"] and r["sold_at"] and r["sold_at"] >= r["listed_at"]
    ]
    since30 = days_ago(30)
    sold30 = sum(1 for r in comps if r["sold_at"] >= since30)
    active = conn.execute(
        "SELECT COUNT(*) FROM listings WHERE model_key = ? AND status = 'active'", (parsed.model_key,)
    ).fetchone()[0]
    sell_through = sold30 / (sold30 + active) if (sold30 + active) else None
    size_matched = bool(parsed.size) and all((r["size"] or "").upper() == parsed.size.upper() for r in comps)
    return CompStats(
        count=len(comps),
        median_cents=median(prices),
        lower_quartile_cents=lower_quartile(prices),
        confidence=weight / (weight + CONFIDENCE_K),
        avg_days_to_sell=sum(durations) / len(durations) if durations else None,
        sell_through=sell_through,
        sold_last_30=sold30,
        size_matched=size_matched,
    )


def comp_stats(
    conn: sqlite3.Connection, parsed: ParsedTitle, *, lookback_days: int = 90, exclude_listing_id: int | None = None
) -> CompStats:
    return summarize(conn, find_comps(conn, parsed, lookback_days=lookback_days, exclude_listing_id=exclude_listing_id), parsed)
