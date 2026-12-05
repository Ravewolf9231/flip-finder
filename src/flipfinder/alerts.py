"""Saved searches, the refresh cycle, and alerts.

One refresh cycle:
  1. run each active saved search on every source that has an adapter
  2. store results (with price snapshots)
  3. mark listings that vanished as probable sales
  4. hash new photos and group duplicates
  5. rescore listings
  6. alert on new matches, unless it's quiet hours (they alert after quiet hours end)

Run it from the app (on a timer) or from Windows Task Scheduler with
`flipfinder run`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Callable

from . import settings
from .dedupe import assign_duplicate_groups, hash_missing_images
from .evaluate import Evaluator
from .ingest import ingest_listings, sweep_gone
from .matching import TitleParser
from .sources.base import SearchFilters, SourceAdapter, SourceError
from .timeutil import days_ago, iso, now


@dataclass(frozen=True)
class Alert:
    search_name: str
    listing_id: int
    title: str
    price_cents: int
    profit_cents: int | None
    flip_score: int
    url: str | None


@dataclass
class CycleReport:
    searches_run: int = 0
    listings_seen: int = 0
    gone: int = 0
    duplicates: int = 0
    scored: int = 0
    alerts: list[Alert] = field(default_factory=list)
    held_for_quiet_hours: int = 0
    comps_added: int = 0
    errors: list[str] = field(default_factory=list)


def _parse_hhmm(text: str) -> time:
    h, m = text.strip().split(":")
    return time(int(h), int(m))


def in_quiet_hours(conn: sqlite3.Connection, local_now: datetime | None = None) -> bool:
    start = settings.get(conn, "alerts.quiet_start")
    end = settings.get(conn, "alerts.quiet_end")
    if not start or not end:
        return False
    t = (local_now or datetime.now()).time()
    s, e = _parse_hhmm(start), _parse_hhmm(end)
    if s == e:
        return False
    return s <= t < e if s < e else (t >= s or t < e)  # e.g. 22:00-07:00 crosses midnight


def save_search(conn: sqlite3.Connection, name: str, query: str, *, platform_code: str | None = None,
                max_price_cents: int | None = None, min_profit_cents: int | None = None,
                min_flip_score: int | None = None, filters: dict | None = None) -> int:
    pid = None
    if platform_code:
        pid = conn.execute("SELECT id FROM platforms WHERE code = ?", (platform_code,)).fetchone()[0]
    cur = conn.execute(
        """INSERT INTO saved_searches (name, platform_id, query, filters_json, max_price_cents, min_profit_cents,
                                       min_flip_score, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (name, pid, query, json.dumps(filters or {}), max_price_cents, min_profit_cents, min_flip_score, iso(now())),
    )
    conn.commit()
    return cur.lastrowid


def _matches(search: sqlite3.Row, row: sqlite3.Row) -> bool:
    if search["max_price_cents"] is not None and row["price_cents"] > search["max_price_cents"]:
        return False
    if search["min_profit_cents"] is not None and (row["profit_cents"] is None or row["profit_cents"] < search["min_profit_cents"]):
        return False
    if search["min_flip_score"] is not None and row["flip_score"] < search["min_flip_score"]:
        return False
    flags = json.loads(row["flags_json"])
    return not any(f["code"] == "replica_words" for f in flags)


def run_cycle(
    conn: sqlite3.Connection,
    adapters: dict[str, SourceAdapter],
    *,
    notify: Callable[[list[Alert]], None] | None = None,
    hash_images: bool = True,
    local_now: datetime | None = None,
    sold_source=None,
) -> CycleReport:
    report = CycleReport()
    try:
        return _cycle(conn, adapters, report, notify=notify, hash_images=hash_images, local_now=local_now,
                      sold_source=sold_source)
    finally:
        save_report(conn, report)


def save_report(conn: sqlite3.Connection, report: CycleReport) -> None:
    """Keep the last run's outcome, so the app can say why there are no deals."""
    settings.put(conn, "refresh.last_report", json.dumps({
        "at": iso(now()), "searches_run": report.searches_run, "listings_seen": report.listings_seen,
        "alerts": len(report.alerts), "comps_added": report.comps_added, "errors": report.errors[:10]}))


def last_report(conn: sqlite3.Connection) -> dict | None:
    text = settings.get(conn, "refresh.last_report")
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def refresh_sold_comps(conn: sqlite3.Connection, source, searches, report: CycleReport, *,
                       every_days: int = 7) -> None:
    """Fetch recent eBay sales for each saved search (at most once a week each) and store them as comps."""
    from .ingest import record_sold

    for s in searches:
        key = f"comps.fetched.{s['id']}"
        last = settings.get(conn, key)
        if last and last >= days_ago(every_days):
            continue
        try:
            items = source.sold(s["query"])
        except SourceError as e:
            report.errors.append(f"Sold prices for {s['name']}: {e}")
            continue
        report.comps_added += record_sold(conn, "ebay", items, source="api")
        settings.put(conn, key, iso(now()))


def _cycle(conn, adapters, report, *, notify, hash_images, local_now, sold_source) -> CycleReport:
    parser = TitleParser.from_db(conn)
    searches = conn.execute(
        "SELECT s.*, p.code AS platform_code FROM saved_searches s LEFT JOIN platforms p ON p.id = s.platform_id "
        "WHERE s.active = 1"
    ).fetchall()
    hits: dict[int, set[int]] = {}
    if sold_source is not None:
        refresh_sold_comps(conn, sold_source, searches, report,
                           every_days=settings.get_int(conn, "comps.refresh_days", 7))

    for s in searches:
        opts = json.loads(s["filters_json"] or "{}")
        filters = SearchFilters(
            min_price_cents=opts.get("min_price_cents"),
            max_price_cents=s["max_price_cents"],
            buy_it_now_only=opts.get("buy_it_now_only", True),
            limit=int(opts.get("limit", 100)),
        )
        targets = [s["platform_code"]] if s["platform_code"] else list(adapters)
        for code in targets:
            adapter = adapters.get(code)
            if adapter is None:
                continue  # manual-import platform: nothing to search
            try:
                found = adapter.search(s["query"], filters)
            except SourceError as e:
                report.errors.append(f"{s['name']} on {code}: {e}")
                continue
            # Only exhaustive sources can mark runs complete; a sample (Parallel) never implies a sale.
            page_limit = filters.limit if getattr(adapter, "exhaustive", True) else None
            ids = ingest_listings(conn, code, found, query_key=f"search:{s['id']}", page_limit=page_limit,
                                  parser=parser)
            hits.setdefault(s["id"], set()).update(ids)
            report.searches_run += 1
            report.listings_seen += len(ids)
        conn.execute("UPDATE saved_searches SET last_run_at = ? WHERE id = ?", (iso(now()), s["id"]))
    conn.commit()

    report.gone = len(sweep_gone(conn))
    if hash_images:
        try:
            hash_missing_images(conn)
            report.duplicates = assign_duplicate_groups(conn)
        except Exception as e:  # photos are a nice-to-have; never fail the cycle over them
            report.errors.append(f"Photo hashing skipped: {e}")

    try:
        report.scored = Evaluator(conn).evaluate_all()
    except ValueError as e:
        report.errors.append(f"Scoring skipped: {e}")
        return report

    quiet = in_quiet_hours(conn, local_now)
    by_id = {s["id"]: s for s in searches}
    for sid, ids in hits.items():
        s = by_id[sid]
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"""SELECT l.id, l.title, l.price_cents, l.url, e.profit_cents, e.flip_score, e.flags_json
                FROM listings l JOIN listing_evaluations e ON e.listing_id = l.id
                WHERE l.id IN ({marks}) AND l.status = 'active'
                  AND l.id NOT IN (SELECT listing_id FROM alerts_sent WHERE saved_search_id = ?)""",
            (*ids, sid),
        ).fetchall()
        for r in rows:
            if not _matches(s, r):
                continue
            if quiet:
                report.held_for_quiet_hours += 1
                continue
            report.alerts.append(Alert(s["name"], r["id"], r["title"], r["price_cents"], r["profit_cents"],
                                       r["flip_score"], r["url"]))
            conn.execute("INSERT INTO alerts_sent (saved_search_id, listing_id, sent_at) VALUES (?, ?, ?)",
                         (sid, r["id"], iso(now())))
    conn.commit()
    if report.alerts and notify:
        notify(report.alerts)
    return report


def build_adapters(conn: sqlite3.Connection) -> dict[str, SourceAdapter]:
    """Adapters for every source that has credentials configured."""
    adapters: dict[str, SourceAdapter] = {}
    creds = settings.get_ebay_credentials()
    if creds:
        from .sources.ebay import EbayClient

        adapters["ebay"] = EbayClient(*creds, sandbox=settings.get_int(conn, "ebay.sandbox", 0) == 1)
    if settings.get_int(conn, "parallel.depop", 1) == 1:   # "Include Depop in saved-search runs"
        depop = settings.depop_client(conn)
        if depop is not None:
            adapters["depop"] = depop
    return adapters
