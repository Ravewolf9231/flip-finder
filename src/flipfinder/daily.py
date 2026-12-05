"""The Today page: what needs doing, in order, and how the business is going.

Built only from your own data in the app. Each to-do says why it's on the list and which
tab handles it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import settings
from .coach import listing_health
from .selling import active_listings, unlisted_inventory
from .timeutil import days_ago, days_between, iso, now


@dataclass(frozen=True)
class Todo:
    priority: int        # 1 = do first
    title: str
    detail: str
    tab: str             # where: sell_wizard or sell (ref = purchase), sell_listing (ref = listing), tracker, ...
    ref: int | None = None


@dataclass(frozen=True)
class Snapshot:
    profit_this_month_cents: int
    sales_this_month: int
    listed_count: int
    listed_value_cents: int          # sum of current list prices
    unlisted_count: int
    cash_tied_up_cents: int          # cost of everything bought and not yet sold
    listed_this_week: int
    weekly_goal: int
    new_deals_today: int
    best_deal_title: str | None
    best_deal_score: int | None


TIPS = (
    "Photograph several items in one session with the same light and background. Batching is the fastest way to list more.",
    "List within a few days of buying. Items sitting in a bag don't sell, and you forget the details.",
    "Measure every garment (pit to pit, length). It answers the most common buyer question before it's asked.",
    "Answer messages fast. A quick reply often turns a question into a sale.",
    "Re-check fees and label costs every few months in Settings so profit estimates stay honest.",
    "Cross-list your best items on two platforms, and end the other listing the moment one sells.",
    "A price drop of 10% or more notifies likers on Poshmark. Use it on items with likes and no offers.",
    "Keep a spare roll of tape, poly mailers, and a scale by your packing spot so shipping takes minutes.",
    "Look at what sold, not what's listed. Asking prices are wishes; sold prices are the market.",
    "Note flaws plainly in the listing. Clear disclosure prevents most returns.",
    "Your cover photo decides the click: the whole item, centered, on a plain background.",
    "When an item passes 60 days, relist it fresh or move it to another platform.",
    "Track every purchase, even $2 ones, so your tax export is complete.",
    "Buy what you know sells. Use the Hot & cheap tab before a thrift run.",
)


def tip_of_the_day(on: date | None = None) -> str:
    on = on or date.today()
    return TIPS[on.toordinal() % len(TIPS)]


def snapshot(conn: sqlite3.Connection, *, today: date | None = None) -> Snapshot:
    today = today or date.today()
    month = today.strftime("%Y-%m")
    m = conn.execute("SELECT net_profit_cents, items_sold FROM v_monthly_totals WHERE month = ?", (month,)).fetchone()
    live = active_listings(conn)
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    listed_week = conn.execute("SELECT COUNT(DISTINCT purchase_id) FROM item_listings WHERE listed_at >= ?",
                               (week_start,)).fetchone()[0]
    tied = conn.execute("SELECT COALESCE(SUM(cost_basis_cents), 0) FROM v_flip_pnl WHERE sold_at IS NULL "
                        "AND purchase_id IN (SELECT id FROM purchases WHERE status IN "
                        "('in_transit', 'in_hand', 'listed'))").fetchone()[0]
    best = conn.execute(
        """SELECT l.title, e.flip_score FROM listings l JOIN listing_evaluations e ON e.listing_id = l.id
           WHERE l.status = 'active' AND l.first_seen_at >= ? AND e.profit_cents > 0
           ORDER BY e.flip_score DESC LIMIT 1""", (days_ago(1),)).fetchone()
    new_deals = conn.execute(
        """SELECT COUNT(*) FROM listings l JOIN listing_evaluations e ON e.listing_id = l.id
           WHERE l.status = 'active' AND l.first_seen_at >= ? AND e.flip_score >= 60 AND e.profit_cents > 0""",
        (days_ago(1),)).fetchone()[0]
    return Snapshot(
        profit_this_month_cents=(m["net_profit_cents"] or 0) if m else 0,
        sales_this_month=(m["items_sold"] or 0) if m else 0,
        listed_count=len(live), listed_value_cents=sum(l.price_cents for l in live),
        unlisted_count=len(unlisted_inventory(conn)), cash_tied_up_cents=tied,
        listed_this_week=listed_week, weekly_goal=settings.get_int(conn, "goal.weekly_listings", 10),
        new_deals_today=new_deals, best_deal_title=best["title"] if best else None,
        best_deal_score=best["flip_score"] if best else None,
    )


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def todos(conn: sqlite3.Connection, *, at: str | None = None, limit: int = 40) -> list[Todo]:
    at = at or iso(now())
    out: list[Todo] = []

    for r in unlisted_inventory(conn):
        age = int(days_between(r["purchased_at"], at))
        if r["status"] == "in_transit":
            if age >= 10:
                out.append(Todo(3, f"Check delivery: {r['title']}", f"Bought {age} days ago and still marked in "
                                "transit. Mark it in hand when it arrives.", "tracker", r["id"]))
            continue
        if r["photo_count"] == 0:
            out.append(Todo(1 if age >= 7 else 2, f"Photograph: {r['title']}",
                            f"In hand {age} day(s), no photos yet. Double-click to start: the steps begin with "
                            "photos, then the app drafts the listing for you.", "sell_wizard", r["id"]))
        else:
            out.append(Todo(1 if age >= 7 else 2, f"List: {r['title']}",
                            f"Photos ready{', draft started' if r['draft_count'] else ''}. In hand {age} day(s); "
                            f"{_money(r['cost_basis_cents'])} tied up. Double-click to list it step by step.",
                            "sell_wizard", r["id"]))

    for listing in active_listings(conn, at=at):
        health = listing_health(conn, listing, at=at)
        if health.status in ("slow", "stale") and health.suggested_price_cents:
            out.append(Todo(1 if health.status == "stale" else 2,
                            f"Lower price: {listing.title}",
                            f"{listing.days_listed} days on {listing.platform_name} at {_money(listing.price_cents)}. "
                            f"Suggested {_money(health.suggested_price_cents)}.", "sell_listing", listing.id))
        s = listing.stats
        if s and (s.likes or 0) >= 3 and not s.offers:
            out.append(Todo(2, f"Send offers: {listing.title}",
                            f"{s.likes} likes or watchers and no offers on {listing.platform_name}.", "sell_listing",
                            listing.id))
        stale_stats = s is None or days_between(s.captured_at, at) >= 7
        if listing.days_listed >= 3 and stale_stats and listing.platform != "local":
            auto = listing.platform == "ebay" and listing.external_id
            out.append(Todo(4, f"Update views/likes: {listing.title}",
                            "Sync eBay stats on the Sell tab." if auto else
                            f"Copy the view and like counts from {listing.platform_name} into Update stats.",
                            "sell_listing", listing.id))

    old_fees = conn.execute(
        """SELECT DISTINCT p.name FROM fee_schedules f JOIN platforms p ON p.id = f.platform_id
           WHERE f.effective_to IS NULL AND (f.verified_on IS NULL OR f.verified_on < ?)""",
        ((datetime.fromisoformat(at[:10]) - timedelta(days=180)).date().isoformat(),)).fetchall()
    if old_fees:
        names = ", ".join(r[0] for r in old_fees)
        out.append(Todo(5, "Check platform fees", f"Fees for {names} haven't been verified in 6 months. Check each "
                        "platform's fee page and press 'Mark verified today'.", "settings"))

    from .diagnose import deal_issues

    for issue in deal_issues(conn):
        if issue.level == "blocker" or "sold price" in issue.title:
            tab = {"run": "feed", "setup": "searches", "auto_comps": "feed"}.get(issue.actions[0][1],
                                                                               issue.actions[0][1]) \
                if issue.actions else "feed"
            out.append(Todo(1 if issue.level == "blocker" else 3, issue.title, issue.detail, tab))
    out.sort(key=lambda t: t.priority)
    return out[:limit]
