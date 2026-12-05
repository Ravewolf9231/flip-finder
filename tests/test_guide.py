from pathlib import Path

from PIL import Image, ImageDraw

from flipfinder import guide, selling
from flipfinder.tracker import add_photo, record_purchase


def _photo(path: Path) -> Path:
    im = Image.new("RGB", (1200, 1200), (150, 150, 150))
    d = ImageDraw.Draw(im)
    for x in range(0, 1200, 40):
        d.line([(x, 0), (x, 1200)], fill=(20, 20, 20), width=6)
    im.save(path)
    return path


def _steps(conn, d):
    return {s.key: s for s in guide.progress(conn, d)}


def test_progress_tracks_each_step(conn, tmp_path):
    pid = record_purchase(conn, title="levis 501 jeans 32x30", price_cents=800)
    d = selling.new_draft(conn, pid, "ebay")
    s = _steps(conn, d)
    assert [x.key for x in guide.progress(conn, d)] == [k for k, _ in guide.STEP_TITLES]
    assert not s["photos"].done and "4 more photo(s)" in s["photos"].note and "tag photo" in s["photos"].note
    assert not s["post"].done and s["where"].done
    assert not guide.ready_to_post(guide.progress(conn, d))

    for i in range(4):
        add_photo(conn, pid, _photo(tmp_path / f"p{i}.jpg"))
    d.photo_ids = [p.id for p in selling.photos(conn, pid)]
    assert "tag photo" in _steps(conn, d)["photos"].note
    selling.set_photo_kind(conn, d.photo_ids[2], "tag")
    assert _steps(conn, d)["photos"].done

    d.brand, d.size, d.condition, d.color = "Levi's", "32x30", "good", None
    assert _steps(conn, d)["details"].note == "Missing color"
    d.color = "Blue"
    assert _steps(conn, d)["details"].done

    d.item_type = "jeans"
    assert guide.measure_kind("jeans") == "bottom" and guide.measure_kind("sneakers") == "shoes"
    assert guide.measure_kind(None) == "top"
    d.measurements = {"waist": "32 in"}
    m = _steps(conn, d)["measure"]
    assert not m.done and not m.required and m.note.startswith("1 of 4")
    d.measurements["inseam"] = "30 in"
    assert _steps(conn, d)["measure"].done

    d.price_cents = None
    assert not _steps(conn, d)["price"].done
    d.price_cents = 4500
    assert _steps(conn, d)["price"].note == "$45.00"

    d.title = "x" * 81
    d.description = "Short."
    w = _steps(conn, d)["words"]
    assert not w.done and "over 80" in w.note and "short" in w.note
    d.title = "Levi's 501 Jeans Blue 32x30"
    d.description = "Levi's 501 straight leg jeans. Condition: [describe any flaws]. Measurements below." * 2
    assert "filling in" in _steps(conn, d)["words"].note
    d.description = d.description.replace("[describe any flaws]", "light fading, no holes")
    assert _steps(conn, d)["words"].done
    assert guide.ready_to_post(guide.progress(conn, d))

    d.id = selling.save_draft(conn, d)
    selling.mark_listed(conn, d.id, url="https://example.com/1")
    assert _steps(conn, selling.get_draft(conn, d.id))["post"].done


def test_depop_needs_no_title(conn):
    pid = record_purchase(conn, title="nike hoodie M", price_cents=500)
    d = selling.new_draft(conn, pid, "depop")
    d.title = ""
    assert "no title" not in _steps(conn, d)["words"].note.lower()


def test_posting_steps_and_guide():
    for code in selling.PLATFORM_RULES:
        steps = guide.posting_steps(code, "C:/photos/7")
        assert steps and all("{" not in s for s in steps)
    assert any("C:/photos/7" in s for s in guide.posting_steps("poshmark", "C:/photos/7"))
    assert any("Publish to eBay" in s for s in guide.posting_steps("ebay", "x"))
    assert any("public" in s.lower() for s in guide.posting_steps("local", "x"))
    page = guide.guide_html()
    for heading in ("Take the photos", "Measure it", "Set the price", "Post it", "When it sells"):
        assert heading in page
    for name in ("eBay", "Poshmark", "Depop", "Mercari"):
        assert f"<h4>{name}</h4>" in page
    one = guide.guide_html("depop")
    assert "<h4>Depop</h4>" in one and "<h4>eBay</h4>" not in one
