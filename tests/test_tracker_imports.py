import csv
import io

import pytest

from flipfinder.dedupe import assign_duplicate_groups, dhash, hamming, hash_missing_images
from flipfinder.evaluate import Evaluator
from flipfinder.imports import import_comps_csv, import_listings_csv, parse_date, parse_money, quick_add_listing
from flipfinder.ingest import ingest_listings
from flipfinder.sources.base import SourceListing
from flipfinder.tracker import (add_photo, export_csv, list_item, model_accuracy, monthly_totals, record_purchase,
                                record_sale)


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_purchase_from_listing_keeps_prediction(conn, tmp_path):
    import_comps_csv(conn, "ebay", write(tmp_path / "c.csv",
        "Title,Sold Price,Sold Date\n" + "".join(f"Carhartt Detroit Jacket L,${p},2026-11-{d:02d}\n"
                                                 for p, d in [(90, 20), (95, 21), (110, 22), (85, 23), (100, 24)])))
    lid = quick_add_listing(conn, "poshmark", title="Carhartt Detroit Jacket L", price_cents=4000,
                            url="https://poshmark.test/1", shipping_cents=800)
    Evaluator(conn).evaluate_all()
    ev = conn.execute("SELECT * FROM listing_evaluations WHERE listing_id = ?", (lid,)).fetchone()

    pid = record_purchase(conn, listing_id=lid, price_cents=3500, inbound_shipping_cents=800, purchased_at="2026-11-25")
    p = conn.execute("SELECT * FROM purchases WHERE id = ?", (pid,)).fetchone()
    assert p["title"] == "Carhartt Detroit Jacket L"
    assert p["predicted_profit_cents"] == ev["profit_cents"] + 500  # bought $5 under the ask
    assert conn.execute("SELECT status FROM listings WHERE id = ?", (lid,)).fetchone()[0] == "purchased"

    photo = write(tmp_path / "tag.jpg", "fake")
    add_photo(conn, pid, photo, base_dir=tmp_path / "photos")
    add_photo(conn, pid, photo, base_dir=tmp_path / "photos")
    paths = [r[0] for r in conn.execute("SELECT path FROM purchase_photos ORDER BY id")]
    assert paths == [f"{pid}/tag.jpg", f"{pid}/tag-1.jpg"]

    list_item(conn, pid, "ebay", 9500, listed_at="2026-11-26")
    assert conn.execute("SELECT status FROM purchases WHERE id = ?", (pid,)).fetchone()[0] == "listed"
    record_sale(conn, pid, platform_code="ebay", sale_price_cents=9000, shipping_charged_cents=1000,
                shipping_label_cents=1000, supplies_cents=50, sold_at="2026-12-02")
    sale = conn.execute("SELECT * FROM sales").fetchone()
    assert sale["platform_fees_cents"] == 1360 + 40  # estimated from the fee table: 13.6% of $100 + $0.40
    assert conn.execute("SELECT ended_at FROM item_listings").fetchone()[0] == "2026-12-02"

    acc = model_accuracy(conn)
    assert acc.count == 1
    actual = 10000 - 1400 - 1000 - 50 - 4300
    assert acc.mean_error_cents == actual - p["predicted_profit_cents"]

    assert monthly_totals(conn)[0]["net_profit_cents"] == actual
    out = tmp_path / "taxes.csv"
    assert export_csv(conn, out, year=2026) == 1
    rows = list(csv.DictReader(out.open()))
    assert rows[0]["net_profit"] == f"{actual / 100:.2f}" and rows[0]["platform_fees"] == "14.00"
    assert export_csv(conn, out, year=2025) == 0


def test_manual_purchase_needs_title(conn):
    with pytest.raises(ValueError):
        record_purchase(conn, price_cents=500)
    pid = record_purchase(conn, title="Thrift flannel", price_cents=500, source_note="Goodwill")
    assert conn.execute("SELECT status FROM purchases WHERE id = ?", (pid,)).fetchone()[0] == "in_hand"


def test_import_listings_csv_flexible_headers(conn, tmp_path):
    f = write(tmp_path / "posh.csv",
              "Listing Title,Asking Price,Link,Seller,Size,Brand,Local Pickup\n"
              "Vintage chore coat,$45.00,https://p.test/a,anna,L,Carhartt,yes\n"
              "No price row,,https://p.test/b,anna,,,\n"
              "Levis 501,30,,bob,32x30,,\n")
    n, problems = import_listings_csv(conn, "poshmark", f)
    assert n == 2 and problems == ["Row 3: needs a title and a price."]
    rows = conn.execute("SELECT title, price_cents, brand_id IS NOT NULL AS has_brand, size, local_pickup "
                        "FROM listings ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("Vintage chore coat", 4500, 1, "L", 1), ("Levis 501", 3000, 1, "32x30", 0)]
    # Importing the same file again updates rather than duplicates.
    import_listings_csv(conn, "poshmark", f)
    assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 2


def test_import_comps_csv_reports_bad_rows_and_duplicates(conn, tmp_path):
    f = write(tmp_path / "sold.csv", "title,sold price,date sold\nA jacket,50,11/20/2026\nB,,11/20/2026\nC,10,nope\n")
    assert import_comps_csv(conn, "ebay", f) == (1, ["Row 3: needs a title, a sold price, and a sold date.",
                                                      "Row 4: needs a title, a sold price, and a sold date."])
    added, problems = import_comps_csv(conn, "ebay", f)
    assert added == 0 and "already imported" in problems[-1]


@pytest.mark.parametrize("text,cents", [("$1,234.50", 123450), ("45", 4500), ("", None), ("abc", None), ("12.345", 1235)])
def test_parse_money(text, cents):
    assert parse_money(text) == cents


@pytest.mark.parametrize("text,expected", [
    ("2026-11-20", "2026-11-20T12:00:00Z"), ("11/20/2026", "2026-11-20T12:00:00Z"),
    ("Nov 20, 2026", "2026-11-20T12:00:00Z"), ("2026-11-20T08:30:00Z", "2026-11-20T08:30:00Z"), ("soon", None),
])
def test_parse_date(text, expected):
    assert parse_date(text) == expected


def _png(color_fn, size=64):
    from PIL import Image
    img = Image.new("RGB", (size, size))
    img.putdata([color_fn(x, y) for y in range(size) for x in range(size)])
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_dhash_matches_resized_copies_not_different_images():
    gradient = _png(lambda x, y: (x * 4, y * 4, 100))
    small = _png(lambda x, y: (x * 8, y * 8, 100), size=32)
    other = _png(lambda x, y: (255 - x * 4, (x * y) % 255, 0))
    assert hamming(dhash(gradient), dhash(small)) <= 6
    assert hamming(dhash(gradient), dhash(other)) > 6


def test_duplicate_groups(conn):
    gradient = _png(lambda x, y: (x * 4, y * 4, 100))
    other = _png(lambda x, y: (255 - x * 4, (x * y) % 255, 0))
    images = {"img://a": gradient, "img://b": gradient, "img://c": other}
    ingest_listings(conn, "ebay", [SourceListing("1", "Patagonia Synchilla", 4000, image_url="img://a")])
    ingest_listings(conn, "mercari", [SourceListing("2", "Patagonia Synchilla", 3800, image_url="img://b"),
                                      SourceListing("3", "Patagonia Synchilla", 3900, image_url="img://c"),
                                      SourceListing("4", "Patagonia Synchilla", 3900, image_url="img://broken")])
    assert hash_missing_images(conn, fetch=lambda u: images[u]) == 3
    assert assign_duplicate_groups(conn) == 1
    groups = dict(conn.execute("SELECT external_id, dup_group FROM listings").fetchall())
    assert groups["1"] == groups["2"] is not None and groups["3"] is None


def test_cli_today_survives_a_narrow_console_encoding(tmp_path, capsys, monkeypatch):
    import io
    import sys

    from flipfinder.cli import main

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert main(["--db", str(tmp_path / "t.db"), "today"]) == 0
    sys.stdout.flush()
    assert b"Nowhere to search yet" in raw.getvalue() and b"sold price(s) to compare against" in raw.getvalue()
