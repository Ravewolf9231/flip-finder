"""Why there are no deals: what's missing, in the order to fix it, with the button that fixes it.

Deals need three things: somewhere to search (eBay keys, or Depop through Oxylabs/Parallel), saved
searches, and sold prices to compare against (without them the app can't estimate profit, so
nothing qualifies as a deal). This checks each, plus what went wrong in the last run.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import settings
from .alerts import last_report
from .timeutil import days_ago


@dataclass(frozen=True)
class Issue:
    level: str        # blocker (no deals until fixed), warn (few or poor deals), info
    title: str
    detail: str
    actions: tuple[tuple[str, str], ...] = ()   # (button text, action key)


def deal_issues(conn: sqlite3.Connection) -> list[Issue]:
    out: list[Issue] = []
    ebay = bool(settings.get_ebay_credentials())
    depop = settings.depop_client(conn) is not None and settings.get_int(conn, "parallel.depop", 1) == 1
    oxylabs = settings.get_oxylabs_credentials() is not None
    if not ebay and not depop:
        out.append(Issue(
            "blocker", "Nowhere to search yet",
            "Deals come from eBay (free developer keys from developer.ebay.com: create a Production keyset and "
            "paste the App ID and Cert ID) or from Depop (an Oxylabs or Parallel account). Until one is "
            "connected, searches have nothing to look through.",
            (("Add eBay keys", "settings"), ("Set up Depop", "settings"))))

    active = conn.execute("SELECT COUNT(*) FROM saved_searches WHERE active = 1").fetchone()[0]
    if active == 0:
        out.append(Issue("blocker", "No saved searches",
                         "The app only looks for what you ask it to. Add a search, or pick starter ones in the "
                         "setup assistant.", (("Pick searches", "setup"), ("Searches tab", "searches"))))

    report = last_report(conn)
    ran = conn.execute("SELECT 1 FROM saved_searches WHERE last_run_at IS NOT NULL LIMIT 1").fetchone()
    if active and (ebay or depop) and not ran and not report:
        out.append(Issue("warn", "Searches haven't run yet",
                         "They run every few hours while the app is open. Run them now to see deals.",
                         (("Search now", "run"),)))
    if report and report.get("errors"):
        errs = report["errors"]
        out.append(Issue("warn", f"The last search had {len(errs)} problem(s)",
                         " • ".join(errs[:4]) + (" …" if len(errs) > 4 else ""), (("Search again", "run"),)))
    elif report and report.get("searches_run") and not report.get("listings_seen"):
        out.append(Issue("warn", "The last search found no listings",
                         "Nothing matched under your max prices. Try raising the max price or broadening the "
                         "search words in the Searches tab.", (("Searches tab", "searches"),)))

    comps = conn.execute("SELECT COUNT(*) FROM sold_comps WHERE sold_at >= ?",
                         (days_ago(settings.get_int(conn, "comps.lookback_days", 90)),)).fetchone()[0]
    listings = conn.execute("SELECT COUNT(*) FROM listings WHERE status = 'active'").fetchone()[0]
    priced = conn.execute("SELECT COUNT(*) FROM listing_evaluations WHERE profit_cents IS NOT NULL").fetchone()[0]
    if comps < 10:
        auto_on = settings.get_int(conn, "comps.oxylabs_ebay", 0) == 1
        if oxylabs and not auto_on:
            fix = (("Collect eBay sold prices", "auto_comps"), ("Add sold prices by hand", "import"))
            how = ("Turn on 'Collect eBay sold prices' to read recent eBay sales for each of your searches "
                   "through Oxylabs (one request per search a week), or add some by hand.")
        elif oxylabs and auto_on:
            fix = (("Search now", "run"), ("Add sold prices by hand", "import"))
            how = "Sold-price collection is on; the next search run fills them in."
        else:
            fix = (("Add sold prices", "import"), ("Set up Oxylabs", "settings"))
            how = ("Add some in Import → Sold prices (from eBay's sold search or Terapeak), or set up Oxylabs and "
                   "the app collects them for you. eBay's own sold-price API needs approval from eBay.")
        out.append(Issue(
            "blocker" if listings and not priced else "warn",
            f"Only {comps} sold price(s) to compare against",
            "A deal is a listing priced well under what the same item sells for, so the app needs recent sold "
            f"prices to estimate profit{'; right now ' + str(listings) + ' listing(s) have no profit estimate' if listings and not priced else ''}. "
            + how, fix))
    return out


def summary(conn: sqlite3.Connection) -> str:
    """One line for the status bar."""
    issues = deal_issues(conn)
    blockers = [i for i in issues if i.level == "blocker"]
    if blockers:
        return f"No deals yet: {blockers[0].title.lower()}."
    return ""
