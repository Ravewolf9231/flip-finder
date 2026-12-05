"""Command line: the GUI's engine without the windows.

    flipfinder gui                         open the app
    flipfinder run                         one refresh cycle (for Windows Task Scheduler)
    flipfinder profit --platform ebay --buy 25 --comps 70,80,85,95,110 --max-buy --min-profit 20
    flipfinder import-listings poshmark listings.csv
    flipfinder import-comps ebay sold.csv
    flipfinder export taxes-2026.csv --year 2026
"""

from __future__ import annotations

import argparse
import sys
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .db import connect, init_db
from .fees import FeeScheduleError, load_fee_schedule
from .profit import FlipInputs, calculate_profit, conservative_sale_price, max_buy_price, median
from . import __version__
from .settings import default_db_path


def cents(text: str) -> int:
    try:
        value = Decimal(text.strip().lstrip("$").replace(",", ""))
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a dollar amount: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("amounts can't be negative")
    return int((value * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def money(c: int | None) -> str:
    if c is None:
        return "-"
    sign = "-" if c < 0 else ""
    return f"{sign}${abs(c) / 100:,.2f}"


def bps(text: str) -> int:
    return int((Decimal(text) * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def _profit(conn, args) -> int:
    if args.comps:
        prices = [cents(x) for x in args.comps.split(",") if x.strip()]
        sale = conservative_sale_price(prices)
        print(f"{len(prices)} comps: median {money(median(prices))}, lower quartile {money(sale)} (used)")
    else:
        sale = args.sell
    schedule = load_fee_schedule(conn, args.platform)
    if args.buy is not None:
        r = calculate_profit(
            FlipInputs(
                purchase_price_cents=args.buy, expected_sale_cents=sale, inbound_shipping_cents=args.inbound_ship,
                purchase_tax_cents=args.tax, shipping_charged_cents=args.ship_charged,
                outbound_label_cents=args.label, supplies_cents=args.supplies, buyer_tax_cents=args.buyer_tax,
            ),
            schedule,
        )
        print(f"Gross revenue   {money(r.gross_revenue_cents):>10}")
        for line in r.fees.lines:
            print(f"  {line.kind:<14}{money(-line.amount_cents):>10}")
        print(f"Selling costs   {money(-r.selling_costs_cents):>10}")
        print(f"Cost basis      {money(-r.cost_basis_cents):>10}")
        print(f"Profit          {money(r.profit_cents):>10}")
        print(f"ROI             {r.roi_pct if r.roi_pct is not None else 'n/a'}%")
        print(f"Margin          {r.margin_pct if r.margin_pct is not None else 'n/a'}%")
        for w in r.warnings:
            print(f"! {w}")
    if args.max_buy:
        limit = max_buy_price(
            schedule, sale, min_profit_cents=args.min_profit, min_roi_bps=args.min_roi,
            shipping_charged_cents=args.ship_charged, outbound_label_cents=args.label,
            supplies_cents=args.supplies, buyer_tax_cents=args.buyer_tax, inbound_shipping_cents=args.inbound_ship,
        )
        print("Max buy price   " + ("no price works" if limit is None else money(limit)))
    return 0


def _run(conn) -> int:
    from .alerts import build_adapters, run_cycle

    def notify(alerts):
        for a in alerts:
            print(f"ALERT [{a.search_name}] {a.title}: {money(a.price_cents)}, "
                  f"profit {money(a.profit_cents)}, score {a.flip_score}  {a.url or ''}")

    from . import settings

    adapters = build_adapters(conn)
    if not adapters:
        print("No marketplace keys set up yet (Settings in the app, or EBAY_CLIENT_ID / EBAY_CLIENT_SECRET).")
    r = run_cycle(conn, adapters, notify=notify, sold_source=settings.ebay_sold_client(conn))
    if r.comps_added:
        print(f"Added {r.comps_added} eBay sold price(s).")
    print(f"Searches {r.searches_run}, listings seen {r.listings_seen}, probably sold {r.gone}, "
          f"scored {r.scored}, alerts {len(r.alerts)}, held for quiet hours {r.held_for_quiet_hours}")
    for e in r.errors:
        print(f"! {e}", file=sys.stderr)
    return 1 if r.errors and not r.searches_run else 0


def _doctor(conn, db: str) -> int:
    """Report what's set up. Exit code 1 if something the app needs is broken."""
    from . import settings
    from .db import SCHEMA_VERSION, current_version

    ok = True

    def line(good: bool | None, text: str) -> None:
        print(f"[{'ok' if good else '--' if good is None else 'XX'}] {text}")

    version = current_version(conn)
    line(version == SCHEMA_VERSION, f"Database {db} at schema v{version} (app expects v{SCHEMA_VERSION})")
    ok &= version == SCHEMA_VERSION
    line(bool(settings.get_ebay_credentials()) or None, "eBay developer keys (searching eBay)")
    line(bool(settings.get_ebay_seller_token()) or None, "eBay seller account connected (listing on eBay)")
    depop = settings.depop_client(conn)
    via = {"OxylabsDepop": "Oxylabs", "ParallelDepop": "Parallel"}.get(type(depop).__name__)
    line(bool(depop) or None, f"Depop search ({via})" if via else "Depop search (Oxylabs login or Parallel key)")
    try:
        import anthropic  # noqa: F401

        from .ai import is_configured

        line(is_configured() or None, "Claude sign-in or API key (AI listing opinions)")
    except ImportError as e:
        line(False, f"anthropic package missing: {e}")
        ok = False
    try:
        import PIL  # noqa: F401

        line(True, "Photo checks (Pillow)")
    except ImportError:
        line(False, "Pillow missing: photo checks are off")
        ok = False
    from .diagnose import deal_issues

    issues = deal_issues(conn)
    if issues:
        print("\nWhy there may be no deals:")
        for i in issues:
            print(f"  {'!!' if i.level == 'blocker' else ' !'} {i.title}: {i.detail}")
    print("\n-- = optional and not set up yet. XX = broken.")
    return 0 if ok else 1


def _depop(conn, args) -> int:
    from . import settings
    from .sources.base import SearchFilters, SourceError

    client = settings.depop_client(conn)
    if client is None:
        print("error: set up Oxylabs (OXYLABS_USERNAME/OXYLABS_PASSWORD or Settings → Depop) or a Parallel key "
              "first.", file=sys.stderr)
        return 2
    try:
        found = client.search(args.query, SearchFilters(max_price_cents=args.max, limit=60))
    except SourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for f in found:
        print(f"${f.price_cents / 100:>8,.2f}  {f.title[:70]}\n           {f.url}")
    print(f"\n{len(found)} listing(s) via {type(client).__name__.replace('Depop', '')}.")
    if args.add and found:
        from .evaluate import Evaluator
        from .ingest import ingest_listings

        ingest_listings(conn, "depop", found)
        try:
            Evaluator(conn).evaluate_all()
        except (FeeScheduleError, ValueError):
            pass
        print("Added to Deals.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:  # old Windows consoles use a code page without arrows or curly quotes; never crash on them
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="flipfinder")
    parser.add_argument("--db", help=f"database file (default: {default_db_path()})")
    parser.add_argument("--version", action="version", version=f"Flip Finder {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("gui", help="open the app")
    sub.add_parser("init-db", help="create or upgrade the database")
    sub.add_parser("run", help="run saved searches, detect sales, rescore, and print alerts")
    sub.add_parser("doctor", help="check the setup: database, keys, and optional services")
    sub.add_parser("today", help="print today's to-do list")
    dp = sub.add_parser("depop", help="search Depop (through Oxylabs or Parallel) and print what comes back")
    dp.add_argument("query")
    dp.add_argument("--max", type=cents, help="highest price")
    dp.add_argument("--add", action="store_true", help="also add the results to Deals")

    p = sub.add_parser("profit", help="estimate profit on one flip")
    p.add_argument("--platform", required=True, help="where you'll sell it: ebay, poshmark, depop, ...")
    p.add_argument("--buy", type=cents, help="item price you pay")
    sell = p.add_mutually_exclusive_group(required=True)
    sell.add_argument("--sell", type=cents, help="expected sale price")
    sell.add_argument("--comps", help="comma-separated sold prices; the lower quartile is used")
    p.add_argument("--inbound-ship", type=cents, default=0, help="shipping you pay to get it")
    p.add_argument("--tax", type=cents, default=0, help="sales tax you pay on the purchase")
    p.add_argument("--ship-charged", type=cents, default=0, help="shipping the buyer pays you")
    p.add_argument("--label", type=cents, default=0, help="your outbound label cost")
    p.add_argument("--supplies", type=cents, default=0, help="mailer, tape")
    p.add_argument("--buyer-tax", type=cents, default=0, help="buyer's sales tax (some platforms charge fees on it)")
    p.add_argument("--max-buy", action="store_true", help="show the most you can pay and still hit targets")
    p.add_argument("--min-profit", type=cents, default=0)
    p.add_argument("--min-roi", type=bps, default=0, help="percent, e.g. 50")

    il = sub.add_parser("import-listings", help="import listings from a CSV (Poshmark, Depop, ...)")
    il.add_argument("platform")
    il.add_argument("csv")
    ic = sub.add_parser("import-comps", help="import sold prices from a CSV")
    ic.add_argument("platform")
    ic.add_argument("csv")
    ic.add_argument("--source", choices=["manual", "terapeak"], default="manual")
    ex = sub.add_parser("export", help="export purchases and sales to CSV for taxes")
    ex.add_argument("csv")
    ex.add_argument("--year", type=int)

    args = parser.parse_args(argv)
    if args.command == "gui":
        from .gui.main import main as gui_main

        return gui_main(args.db)

    db = args.db or str(default_db_path())
    conn = connect(db)
    init_db(conn)
    try:
        if args.command == "init-db":
            print(f"Database ready: {db}")
            return 0
        if args.command == "profit":
            return _profit(conn, args)
        if args.command == "run":
            return _run(conn)
        if args.command == "doctor":
            return _doctor(conn, db)
        if args.command == "today":
            from .daily import tip_of_the_day, todos

            items = todos(conn)
            for t in items:
                print(f"{'!' * max(0, 4 - t.priority):3} {t.title}\n    {t.detail}")
            if not items:
                print("Nothing to do. Nice.")
            print(f"\nTip: {tip_of_the_day()}")
            return 0
        if args.command == "depop":
            return _depop(conn, args)
        if args.command in ("import-listings", "import-comps"):
            from .imports import import_comps_csv, import_listings_csv

            if args.command == "import-listings":
                n, problems = import_listings_csv(conn, args.platform, args.csv)
            else:
                n, problems = import_comps_csv(conn, args.platform, args.csv, source=args.source)
            print(f"Imported {n} row(s).")
            for msg in problems:
                print(f"! {msg}")
            return 0
        if args.command == "export":
            from .tracker import export_csv

            print(f"Wrote {export_csv(conn, args.csv, year=args.year)} row(s) to {args.csv}")
            return 0
    except (FeeScheduleError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
