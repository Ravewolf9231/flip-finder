"""Authenticity and risk flags, and the 0-100 flip score.

Score parts (before penalties):
    profit      up to 35   full marks at $50+ profit
    ROI         up to 15   full marks at 150%+
    speed       up to 20   from average days to sell (7 days or less = full),
                           else from sell-through, else a neutral 5
    confidence  up to 20   from the comp count (see comps.py)
    pickup      +5         local pickup available
Each risk flag subtracts its penalty. A flip that loses money scores at most 5.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .comps import CompStats

REPLICA_WORDS = re.compile(
    r"\b(replica|reps?|inspired|dupe|fake|knock\s?off|1\s?:\s?1|unauthentic|not authentic|look\s?alike|"
    r"mirror quality|aaa quality|style of|similar to)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Flag:
    code: str
    label: str
    penalty: int


def risk_flags(
    *,
    title: str,
    price_cents: int,
    stats: CompStats,
    seller_feedback_count: int | None,
    seller_rating_bps: int | None,
    has_tag_photo: bool | None,
    shipping_known: bool,
) -> list[Flag]:
    flags = []
    m = REPLICA_WORDS.search(title)
    if m:
        flags.append(Flag("replica_words", f'Title says "{m.group(0)}"', 40))
    if stats.median_cents and stats.count >= 3 and price_cents < stats.median_cents * 0.35:
        flags.append(Flag("too_cheap", "Ask is under 35% of comps: check authenticity", 15))
    if seller_feedback_count is not None and seller_feedback_count < 5:
        flags.append(Flag("new_seller", f"Seller has {seller_feedback_count} feedback", 10))
    if seller_rating_bps is not None and seller_rating_bps < 9700:
        flags.append(Flag("low_rating", f"Seller rating {seller_rating_bps / 100:.1f}%", 8))
    if has_tag_photo is False:
        flags.append(Flag("no_tag_photo", "No tag or label photo", 8))
    if stats.count < 3:
        flags.append(Flag("few_comps", f"Only {stats.count} comps", 0))
    if not shipping_known:
        flags.append(Flag("shipping_unknown", "Shipping cost unknown (estimated)", 3))
    return flags


def speed_fraction(stats: CompStats) -> float:
    if stats.avg_days_to_sell is not None:
        d = stats.avg_days_to_sell
        return 1.0 if d <= 7 else max(0.0, 1 - (d - 7) / 53)  # 60+ days = 0
    if stats.sell_through is not None:
        return min(1.0, stats.sell_through / 0.6)
    return 0.25


def flip_score(
    *, profit_cents: int | None, roi_bps: int | None, stats: CompStats, local_pickup: bool, flags: list[Flag]
) -> int:
    if profit_cents is None:  # no comps, so no expected price
        return 0
    profit_pts = 35 * min(1.0, max(0, profit_cents) / 5000)
    roi_pts = 15 * min(1.0, max(0, roi_bps or 0) / 15000)
    speed_pts = 20 * speed_fraction(stats)
    conf_pts = 20 * stats.confidence
    bonus = 5 if local_pickup else 0
    score = profit_pts + roi_pts + speed_pts + conf_pts + bonus - sum(f.penalty for f in flags)
    if profit_cents <= 0:
        score = min(score, 5)
    return int(round(max(0, min(100, score))))
