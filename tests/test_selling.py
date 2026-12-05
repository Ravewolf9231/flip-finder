import sqlite3
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFilter

from flipfinder import coach, daily, selling
from flipfinder.db import SCHEMA_VERSION, _sql, connect, current_version, init_db
from flipfinder.ingest import record_sold
from flipfinder.sources.base import SoldItem
from flipfinder.timeutil import days_ago
from flipfinder.tracker import add_photo, record_purchase, record_sale

TITLES = [
    "Carhartt Detroit Jacket Blanket Lined Brown Duck Mens L",
    "Vintage Carhartt Detroit Jacket Blanket Lined Made in USA L",
    "Carhartt Detroit Jacket Blanket Lined Vintage Faded L",
    "Carhartt Detroit Jacket Blanket Lined Made in USA L",
    "Carhartt Detroit Jacket Brown Duck L",
]


@pytest.fixture
def market(conn):
    record_sold(conn, "ebay", [
        SoldItem(f"s{i}", TITLES[i % 5], p, days_ago(i + 1), listed_at=days_ago(i + 12))
        for i, p in enumerate([9000, 9500, 10000, 11000, 8000, 12000, 9900, 10500])
    ])
    return conn


def sharp_photo(path: Path, size=(1600, 1600), color=(150, 150, 150)) -> Path:
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    for x in range(0, size[0], 40):
        d.line([(x, 0), (x, size[1])], fill=(20, 20, 20), width=6)
    im.save(path)
    return path


# -- migrations ----------------------------------------------------------------

def test_v1_database_upgrades_without_losing_data(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript(_sql("schema.sql"))
    c.execute("INSERT INTO schema_version (version) VALUES (1)")
    c.executescript(_sql("seed.sql"))
    c.execute("INSERT INTO purchases (id, title, purchased_at, price_cents) VALUES (7, 'Old jacket', '2026-01-01', 900)")
    c.execute("INSERT INTO purchase_photos (purchase_id, path, taken_at) VALUES (7, '7/a.jpg', '2026-01-01')")
    c.commit()
    c.close()

    conn = connect(path)
    init_db(conn)
    assert current_version(conn) == SCHEMA_VERSION == 2
    assert conn.execute("SELECT title FROM purchases WHERE id = 7").fetchone()[0] == "Old jacket"
    assert conn.execute("SELECT kind FROM purchase_photos").fetchone()[0] == "item"
    init_db(conn)  # running again changes nothing
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 2


def test_newer_database_is_refused(conn):
    conn.execute("INSERT INTO schema_version (version) VALUES (99)")
    with pytest.raises(RuntimeError, match="newer"):
        init_db(conn)


# -- drafts and listings ---------------------------------------------------------

def test_new_draft_is_prefilled_and_round_trips(market, tmp_path):
    pid = record_purchase(market, title="carhartt detroit jacket L", price_cents=2500)
    d = selling.new_draft(market, pid, "ebay")
    assert d.id is None
    assert d.brand == "Carhartt" and d.size == "L" and d.item_type == "jacket"
    assert d.title == "Carhartt Detroit Jacket Size L"     # no guessed keywords in the starting title
    assert d.price_cents and d.price_cents > 9000           # market plus room for offers
    assert "Measurements" in d.description
    d.measurements = {"pit_to_pit": "24 in", "length": ""}
    d.aspects = {"Material": ["Cotton"]}
    draft_id = selling.save_draft(market, d)
    again = selling.get_draft(market, draft_id)
    assert again.measurements == {"pit_to_pit": "24 in"}
    assert again.aspects == {"Material": ["Cotton"]}
    assert selling.new_draft(market, pid, "ebay").id == draft_id  # reopens the saved one
    assert selling.ebay_aspects(again)["Brand"] == ["Carhartt"]


def test_listing_lifecycle(conn):
    pid = record_purchase(conn, title="Patagonia Synchilla fleece M", price_cents=1200)
    assert [r["id"] for r in selling.unlisted_inventory(conn)] == [pid]
    d = selling.Draft(purchase_id=pid, platform="poshmark", title="Patagonia Synchilla Fleece M", price_cents=6500)
    draft_id = selling.save_draft(conn, d)
    il = selling.mark_listed(conn, draft_id, url="https://poshmark.com/listing/x", listed_at=days_ago(20))
    assert selling.unlisted_inventory(conn) == []
    assert conn.execute("SELECT status FROM purchases WHERE id = ?", (pid,)).fetchone()[0] == "listed"
    selling.change_price(conn, il, 5800)
    selling.record_stats(conn, il, views=40, likes=5)
    selling.record_stats(conn, il, views=55)
    live = selling.active_listings(conn)
    assert len(live) == 1
    l = live[0]
    assert (l.price_cents, l.first_price_cents, l.days_listed) == (5800, 6500, 20)
    assert (l.stats.views, l.stats.likes) == (55, 5)  # newest value of each number
    assert selling.get_draft(conn, draft_id).price_cents == 5800
    selling.end_listing(conn, il)
    assert selling.active_listings(conn) == []
    assert conn.execute("SELECT status FROM purchases WHERE id = ?", (pid,)).fetchone()[0] == "in_hand"
    with pytest.raises(ValueError):
        selling.record_stats(conn, il)


def test_listing_text_and_platform_rules():
    d = selling.Draft(purchase_id=1, platform="depop", title="ignored", description="Levi's 501 jeans 32x30\n#vintage",
                      price_cents=4000, brand="Levi's", size="32x30")
    text = selling.listing_text(d)
    assert "TITLE" not in text and text.startswith("Levi's 501")
    assert "Price: $40.00" in text
    assert selling.Draft(purchase_id=1, platform="ebay").rules.title_max == 80


# -- coach ------------------------------------------------------------------------

def test_keyword_gaps_prefers_phrases_and_skips_overlaps(conn):
    rows = [{"title": t} for t in TITLES]
    gaps = dict(coach.keyword_gaps("carhartt detroit jacket L", rows))
    assert gaps["blanket lined"] == 0.8
    assert "made in usa" in gaps
    assert not any(k in gaps for k in ("blanket", "lined", "jacket", "lined made"))
    assert coach.keyword_gaps("x", rows[:2]) == []  # too few comps to say


def test_suggested_title_fits_and_never_adds_colors(market):
    d = selling.Draft(purchase_id=1, platform="ebay", title="carhartt detroit jacket", brand="Carhartt", size="L",
                      item_type="jacket")
    m = coach.market_for(market, d)
    title = coach.suggest_title(d, m)
    assert title.startswith("Carhartt Detroit Jacket")
    assert "Blanket Lined" in title and title.endswith("Size L")
    assert "Brown" not in title
    assert len(title) <= 80
    words = title.lower().split()
    assert len(words) == len(set(words))
    assert len(coach.suggest_title(d, m, limit=30)) <= 30


def test_review_scores_a_weak_draft_low_and_a_good_one_high(market, tmp_path):
    pid = record_purchase(market, title="carhartt detroit jacket L", price_cents=2500)
    weak = selling.Draft(purchase_id=pid, platform="ebay", title="WOW LOOK carhartt detroit", price_cents=3000)
    r = coach.review(market, weak, base_dir=tmp_path)
    assert r.score < 50
    fixes = " ".join(t.text for t in r.tips if t.level == "fix")
    assert "Add photos" in fixes and "too short" in fixes
    assert any("filler" in t.text for t in r.tips)
    assert any("under 3 of every 4 sales" in t.text and t.source.startswith("your sold comps") for t in r.tips)

    for i, kind in enumerate(["item", "item", "tag", "item", "measurement", "item"]):
        add_photo(market, pid, sharp_photo(tmp_path / f"p{i}.png"), base_dir=tmp_path / "photos")
    market.execute("UPDATE purchase_photos SET kind = 'tag' WHERE id = 3")
    market.execute("UPDATE purchase_photos SET kind = 'measurement' WHERE id = 5")
    good = selling.Draft(
        purchase_id=pid, platform="ebay", title="Carhartt Detroit Jacket Blanket Lined Made in USA Brown Duck Size L",
        price_cents=10500, brand="Carhartt", size="L", color="Brown", department="Men", condition="good",
        item_type="jacket", measurements={"pit_to_pit": "25 in", "length": "27 in"},
        description="Carhartt Detroit jacket, blanket lined, brown duck canvas. Size L. Gently used, no flaws: no "
                    "stains, holes, or fading. Pit to pit 25 in, length 27 in. Ships next business day.")
    r = coach.review(market, good, base_dir=tmp_path / "photos")
    assert r.score >= 80, [t for t in r.tips if t.level in ("fix", "improve")]
    assert not [t for t in r.tips if t.level == "fix"]
    ebay = next(o for o in r.platforms if o.platform == "ebay")
    assert ebay.comp_count == 8 and ebay.payout_cents is not None and ebay.payout_cents < 10500


def test_photo_checks_measure_real_problems(tmp_path):
    small_dark = tmp_path / "dark.jpg"
    Image.new("RGB", (400, 300), (15, 15, 15)).save(small_dark)
    blurry = tmp_path / "blur.png"
    sharp_photo(blurry)
    Image.open(blurry).filter(ImageFilter.GaussianBlur(25)).save(blurry)
    good = sharp_photo(tmp_path / "good.png")
    r_dark, r_blur, r_good = (coach.check_photo(p) for p in (small_dark, blurry, good))
    assert r_dark.brightness < coach.DARK and max(r_dark.width, r_dark.height) < coach.MIN_EBAY_PX
    assert r_blur.sharpness < coach.BLURRY < r_good.sharpness
    assert coach.DARK < r_good.brightness < coach.BRIGHT
    assert coach.check_photo(tmp_path / "missing.jpg").error


def test_listing_health_diagnoses_stats(market):
    pid = record_purchase(market, title="Carhartt Detroit Jacket L", price_cents=2500)
    draft_id = selling.save_draft(market, selling.Draft(purchase_id=pid, platform="ebay",
                                                        title="Carhartt Detroit Jacket L", price_cents=13000))
    il = selling.mark_listed(market, draft_id, listed_at=days_ago(60))
    selling.record_stats(market, il, impressions=2000, views=10, likes=4)
    h = coach.listing_health(market, selling.active_listings(market)[0])
    assert h.status == "stale"
    assert h.suggested_price_cents == 11700  # 10% off; still above the typical sale
    text = " ".join(t.text for t in h.tips)
    assert "clicked" in text and "Send them an offer" in text and "Relist" in text

    fresh = selling.save_draft(market, selling.Draft(purchase_id=record_purchase(market, title="Carhartt Detroit L",
                                                                                 price_cents=100),
                                                     platform="ebay", title="Carhartt Detroit Jacket L", price_cents=9000))
    selling.mark_listed(market, fresh)
    h2 = coach.listing_health(market, selling.active_listings(market)[-1])
    assert h2.status == "fresh" and h2.suggested_price_cents is None


def test_history_learns_from_your_sales(conn):
    for i in range(3):
        pid = record_purchase(conn, title=f"Tee {i}", price_cents=300)
        d = selling.save_draft(conn, selling.Draft(purchase_id=pid, platform="mercari", title=f"Tee {i}", price_cents=2000))
        selling.mark_listed(conn, d, listed_at=days_ago(10))
        record_sale(conn, pid, platform_code="mercari", sale_price_cents=1800, platform_fees_cents=0,
                    sold_at=days_ago(4))
    h = coach.history(conn)
    sales, avg_days = h.platform_sales["mercari"]
    assert sales == 3 and round(avg_days) == 6
    assert h.avg_drop_before_sale == pytest.approx(0.1)


# -- Today --------------------------------------------------------------------------

def test_today_lists_what_to_do(market, tmp_path):
    record_purchase(market, title="No photos yet", price_cents=500, purchased_at=days_ago(9))
    b = record_purchase(market, title="Ready to list", price_cents=500)
    add_photo(market, b, sharp_photo(tmp_path / "x.png"), base_dir=tmp_path / "photos")
    c = record_purchase(market, title="Carhartt Detroit Jacket L", price_cents=2500)
    d = selling.save_draft(market, selling.Draft(purchase_id=c, platform="ebay", title="Carhartt Detroit Jacket L",
                                                 price_cents=13000))
    selling.mark_listed(market, d, listed_at=days_ago(60))
    items = daily.todos(market)
    titles = [t.title for t in items]
    assert titles[0].startswith(("Photograph: No photos yet", "Lower price"))
    assert "List: Ready to list" in titles
    assert any(t.title.startswith("Lower price") and t.tab == "sell_listing" for t in items)
    assert any(t.title.startswith("Update views") for t in items)
    s = daily.snapshot(market)
    assert (s.listed_count, s.unlisted_count) == (1, 2)
    assert s.cash_tied_up_cents == 3500
    assert daily.tip_of_the_day()
