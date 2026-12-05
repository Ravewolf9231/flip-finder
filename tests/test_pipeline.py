from datetime import datetime

import pytest

from flipfinder import settings
from flipfinder.alerts import in_quiet_hours, run_cycle, save_search
from flipfinder.comps import comp_stats
from flipfinder.evaluate import Evaluator
from flipfinder.hot import hot_and_cheap
from flipfinder.ingest import ingest_listings, record_sold, sweep_gone
from flipfinder.matching import TitleParser
from flipfinder.scoring import flip_score, risk_flags
from flipfinder.comps import CompStats
from flipfinder.sources.base import SearchFilters, SoldItem, SourceError, SourceListing
from flipfinder.timeutil import days_ago


def detroit_comps(conn, prices=(9000, 9500, 11000, 8500, 10000, 12000, 9800)):
    items = [SoldItem(f"s{i}", "Carhartt Detroit Jacket Blanket Lined size L", p, days_ago(i * 3 + 1),
                      listed_at=days_ago(i * 3 + 7)) for i, p in enumerate(prices)]
    return record_sold(conn, "ebay", items)


def listing(i, price, title="Carhartt Detroit Jacket Size L blanket lined", **kw):
    kw.setdefault("shipping_cents", 900)
    kw.setdefault("seller_feedback_count", 250)
    kw.setdefault("seller_rating_bps", 9990)
    return SourceListing(f"L{i}", title, price, url=f"https://example.test/{i}", **kw)


def test_comp_stats(conn):
    detroit_comps(conn)
    parsed = TitleParser.from_db(conn).parse("Carhartt Detroit jacket L")
    s = comp_stats(conn, parsed)
    assert s.count == 7
    assert s.median_cents == 9800 and s.lower_quartile_cents == 9250
    assert s.confidence == pytest.approx(7 / 12)
    assert s.avg_days_to_sell == pytest.approx(6.0)
    assert s.size_matched


def test_unknown_brand_comps_need_word_overlap(conn):
    record_sold(conn, "ebay", [
        SoldItem("a", "Handmade wool chore coat indigo", 6000, days_ago(2)),
        SoldItem("b", "Handmade wool chore coat indigo", 7000, days_ago(3)),
        SoldItem("c", "Plain rain jacket", 2000, days_ago(3)),
    ])
    parsed = TitleParser.from_db(conn).parse("handmade indigo wool chore coat")
    assert comp_stats(conn, parsed).count == 2


def test_duplicate_comps_are_ignored(conn):
    assert detroit_comps(conn) == 7
    assert detroit_comps(conn) == 0


def test_score_rewards_profit_and_penalizes_risk():
    stats = CompStats(10, 10000, 9000, 0.67, 5.0, 0.8, 6, True)
    clean = flip_score(profit_cents=5000, roi_bps=15000, stats=stats, local_pickup=False, flags=[])
    assert clean == 83  # 35 profit + 15 ROI + 20 speed + 13.4 confidence
    flags = risk_flags(title="Detroit jacket replica", price_cents=2000, stats=stats, seller_feedback_count=0,
                       seller_rating_bps=9500, has_tag_photo=False, shipping_known=False)
    assert {f.code for f in flags} == {"replica_words", "too_cheap", "new_seller", "low_rating", "no_tag_photo",
                                       "shipping_unknown"}
    assert flip_score(profit_cents=5000, roi_bps=15000, stats=stats, local_pickup=False, flags=flags) == 0  # 84 points of penalties
    assert flip_score(profit_cents=-100, roi_bps=-100, stats=stats, local_pickup=True, flags=[]) == 5
    assert flip_score(profit_cents=None, roi_bps=None, stats=stats, local_pickup=False, flags=[]) == 0


def test_inbound_shipping_estimated_or_skipped_for_pickup(conn):
    detroit_comps(conn)
    ids = ingest_listings(conn, "ebay", [listing(1, 3000, shipping_cents=None),
                                         listing(2, 3000, shipping_cents=None, local_pickup=True)])
    ev = Evaluator(conn)
    rows = [conn.execute("SELECT * FROM listings WHERE id = ?", (i,)).fetchone() for i in ids]
    shipped, pickup = ev.evaluate(rows[0]), ev.evaluate(rows[1])
    assert shipped.inbound_cost_cents == 3000 + 1200  # jacket 40oz + 2oz packaging -> 48oz band
    assert pickup.inbound_cost_cents == 3000
    assert "shipping_unknown" in {f.code for f in shipped.flags}
    assert pickup.score > shipped.score


def test_poshmark_sell_platform_has_no_label_cost(conn):
    detroit_comps(conn)
    settings.put(conn, "sell.platform", "poshmark")
    lid = ingest_listings(conn, "ebay", [listing(1, 3000)])[0]
    ev = Evaluator(conn).evaluate(conn.execute("SELECT * FROM listings WHERE id = ?", (lid,)).fetchone())
    # 92.50 sale - 20% = 74.00, minus 0.50 supplies, minus 39.00 cost
    assert ev.profit.profit_cents == 7400 - 50 - 3900


def test_sweep_marks_gone_after_two_complete_runs(conn):
    first = ingest_listings(conn, "ebay", [listing(1, 4000), listing(2, 5000)], query_key="q", page_limit=10,
                            at=days_ago(1))
    ingest_listings(conn, "ebay", [listing(2, 5000)], query_key="q", page_limit=10, at=days_ago(0.6))
    assert sweep_gone(conn) == []  # only one run has missed it so far
    ingest_listings(conn, "ebay", [listing(2, 5000)], query_key="q", page_limit=10, at=days_ago(0.3))
    assert sweep_gone(conn) == [first[0]]
    comp = conn.execute("SELECT * FROM sold_comps WHERE listing_id = ?", (first[0],)).fetchone()
    assert comp["source"] == "inferred" and comp["sold_price_cents"] == 4000
    assert sweep_gone(conn) == []  # idempotent

    # It comes back: reactivated, inferred sale removed.
    ingest_listings(conn, "ebay", [listing(1, 3800), listing(2, 5000)], query_key="q", page_limit=10)
    row = conn.execute("SELECT status, gone_at, price_cents FROM listings WHERE id = ?", (first[0],)).fetchone()
    assert tuple(row) == ("active", None, 3800)
    assert conn.execute("SELECT COUNT(*) FROM sold_comps WHERE listing_id = ?", (first[0],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM listing_snapshots WHERE listing_id = ?", (first[0],)).fetchone()[0] == 3


def test_truncated_runs_never_mark_gone(conn):
    ingest_listings(conn, "ebay", [listing(1, 4000), listing(2, 5000)], query_key="q", page_limit=2, at=days_ago(1))
    for t in (0.6, 0.3):
        ingest_listings(conn, "ebay", [listing(2, 5000), listing(3, 6000)], query_key="q", page_limit=2, at=days_ago(t))
    assert sweep_gone(conn) == []


def test_hot_and_cheap(conn):
    detroit_comps(conn)
    ingest_listings(conn, "ebay", [listing(1, 4500), listing(2, 9500), listing(3, 2500, title="Detroit jacket replica Carhartt"),
                                   listing(4, 3000, title="No name jacket L")])
    Evaluator(conn).evaluate_all()
    hot = hot_and_cheap(conn)
    assert [h.title for h in hot] == ["Carhartt Detroit Jacket Size L blanket lined"]
    assert hot[0].price_cents == 4500 and hot[0].discount == pytest.approx(1 - 4500 / 9800, abs=1e-3)


class FakeAdapter:
    platform = "ebay"

    def __init__(self, results):
        self.results = results
        self.queries = []

    def search(self, query, filters):
        self.queries.append((query, filters))
        if isinstance(self.results, Exception):
            raise self.results
        return self.results


def test_run_cycle_alerts_once_and_respects_quiet_hours(conn):
    detroit_comps(conn)
    save_search(conn, "Detroit under $60", "carhartt detroit", platform_code="ebay", max_price_cents=6000,
                min_profit_cents=1000)
    adapter = FakeAdapter([listing(1, 4500), listing(2, 9500), listing(3, 2500, title="Carhartt Detroit replica")])
    sent = []
    noon = datetime(2026, 12, 4, 12, 0)
    night = datetime(2026, 12, 4, 23, 30)

    held = run_cycle(conn, {"ebay": adapter}, notify=sent.extend, hash_images=False, local_now=night)
    assert held.alerts == [] and held.held_for_quiet_hours == 1

    report = run_cycle(conn, {"ebay": adapter}, notify=sent.extend, hash_images=False, local_now=noon)
    assert [a.title for a in report.alerts] == ["Carhartt Detroit Jacket Size L blanket lined"]
    assert adapter.queries[0][1].max_price_cents == 6000

    again = run_cycle(conn, {"ebay": adapter}, notify=sent.extend, hash_images=False, local_now=noon)
    assert again.alerts == [] and len(sent) == 1


def test_run_cycle_reports_source_errors(conn):
    save_search(conn, "x", "x")
    report = run_cycle(conn, {"ebay": FakeAdapter(SourceError("eBay rate limit reached."))}, hash_images=False)
    assert report.errors == ["x on ebay: eBay rate limit reached."]


@pytest.mark.parametrize("start,end,hour,quiet", [
    ("22:00", "07:00", 23, True), ("22:00", "07:00", 3, True), ("22:00", "07:00", 7, False),
    ("22:00", "07:00", 12, False), ("13:00", "14:00", 13, True), ("13:00", "14:00", 14, False),
])
def test_quiet_hours(conn, start, end, hour, quiet):
    settings.put(conn, "alerts.quiet_start", start)
    settings.put(conn, "alerts.quiet_end", end)
    assert in_quiet_hours(conn, datetime(2026, 1, 1, hour, 0)) is quiet
