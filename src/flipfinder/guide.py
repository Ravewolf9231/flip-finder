"""How to sell, step by step: the steps, how far a draft has got, and per-platform posting steps.

Platform sell screens change often, so posting steps name what to fill in rather than
where each button sits.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .selling import PLATFORM_RULES, Draft, draft_photos

# The shots that sell clothing, in the order to take them. (kind, label, why)
SHOT_LIST: tuple[tuple[str, str, str], ...] = (
    ("item", "Front, whole item", "Your cover photo. Hang it or lay it flat, filling most of the frame, plain background."),
    ("item", "Back, whole item", "Buyers want to see there's nothing wrong on the back."),
    ("tag", "Brand tag", "Proves the brand and helps buyers spot fakes."),
    ("tag", "Size and care tag", "Shows the size and material, so buyers don't have to ask."),
    ("detail", "Close-ups", "Fabric texture, logo, zipper, buttons, hardware."),
    ("flaw", "Any flaws", "Stains, holes, pilling, fading. Showing them prevents returns."),
    ("measurement", "Measurements", "Tape measure across the chest or waist, laid flat."),
)

# What to measure, by item type, with how. Keys match selling.MEASUREMENT_FIELDS.
MEASURE_GUIDE: dict[str, tuple[tuple[str, str], ...]] = {
    "top": (("pit_to_pit", "Lay flat, measure straight across from armpit to armpit."),
            ("length", "From the top of the shoulder by the collar straight down to the hem."),
            ("sleeve", "From the shoulder seam to the end of the cuff."),
            ("shoulders", "Seam to seam across the back of the shoulders.")),
    "bottom": (("waist", "Lay flat, measure straight across the top of the waistband, then double it."),
               ("inseam", "From the crotch seam down the inside of the leg to the hem."),
               ("rise", "From the crotch seam up to the top of the waistband, front."),
               ("leg_opening", "Straight across the bottom of one leg.")),
    "shoes": (("insole", "Inside length from heel to toe, if you can measure it."),),
    "bag": (("width", "Across the widest part."), ("height", "Bottom to top, not counting the strap."),
            ("depth", "Front to back at the base.")),
}
BOTTOMS = {"jeans", "pants", "shorts", "skirt"}


def measure_kind(item_type: str | None) -> str:
    if item_type in BOTTOMS:
        return "bottom"
    if item_type in ("sneakers", "boots", "shoes", "sandals"):
        return "shoes"
    if item_type in ("bag", "hat", "belt", "scarf"):
        return "bag"
    return "top"


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    done: bool
    required: bool
    note: str


STEP_TITLES = (
    ("photos", "Take the photos"),
    ("details", "Fill in the details"),
    ("measure", "Measure it"),
    ("price", "Set the price"),
    ("words", "Title and description"),
    ("where", "Choose where to sell"),
    ("post", "Post it"),
)


def progress(conn: sqlite3.Connection, d: Draft, *, base_dir: Path | None = None) -> list[Step]:
    """Which steps a draft has finished, with what's left on each."""
    pics = draft_photos(conn, d, base_dir=base_dir)
    kinds = {p.kind for p in pics}
    steps = []

    missing_shots = []
    if len(pics) < 4:
        missing_shots.append(f"{4 - len(pics)} more photo(s)")
    if "tag" not in kinds:
        missing_shots.append("a tag photo")
    steps.append(Step("photos", "Take the photos", not missing_shots, True,
                      "Done: " + f"{len(pics)} photos" if not missing_shots else "Still need " + ", ".join(missing_shots)))

    missing = [label for label, v in (("brand", d.brand), ("size", d.size), ("condition", d.condition),
                                      ("color", d.color)) if not v]
    steps.append(Step("details", "Fill in the details", not missing, True,
                      "Done" if not missing else "Missing " + ", ".join(missing)))

    wanted = [k for k, _ in MEASURE_GUIDE[measure_kind(d.item_type)]]
    have = [k for k in wanted if d.measurements.get(k)]
    need = 1 if measure_kind(d.item_type) in ("shoes",) else 2
    steps.append(Step("measure", "Measure it", len(have) >= min(need, len(wanted)), False,
                      f"{len(have)} of {len(wanted)} measurements" + ("" if have else " (optional, but buyers ask)")))

    steps.append(Step("price", "Set the price", d.price_cents is not None, True,
                      f"${d.price_cents / 100:,.2f}" if d.price_cents is not None else "No price yet"))

    title_ok = bool(d.title.strip()) or d.platform == "depop"
    limit = d.rules.title_max
    too_long = limit is not None and len(d.title) > limit
    desc_ok = len(d.description.strip()) >= 60 and not ("[" in d.description and "]" in d.description)
    note = []
    if not title_ok:
        note.append("no title")
    if too_long:
        note.append(f"title over {limit} characters")
    if not desc_ok:
        note.append("description needs filling in" if "[" in d.description else "description is short")
    steps.append(Step("words", "Title and description", title_ok and not too_long and desc_ok, True,
                      "Done" if not note else ", ".join(note).capitalize()))

    steps.append(Step("where", "Choose where to sell", True, True, PLATFORM_NAMES.get(d.platform, d.platform)))
    steps.append(Step("post", "Post it", d.status == "listed", True,
                      "Listed" if d.status == "listed" else "Not posted yet"))
    return steps


def ready_to_post(steps: list[Step]) -> bool:
    return all(s.done for s in steps if s.required and s.key != "post")


PLATFORM_NAMES = {"ebay": "eBay", "poshmark": "Poshmark", "depop": "Depop", "mercari": "Mercari",
                  "grailed": "Grailed", "vinted": "Vinted", "local": "Local / in person"}

# Steps to post on each platform once the draft is ready. {photos} is the photo folder.
POSTING_STEPS: dict[str, tuple[str, ...]] = {
    "ebay": (
        "Easiest: press Publish to eBay. The app uploads the photos and creates the listing (connect your eBay "
        "seller account in Settings once, and pick a category with Suggest).",
        "Or by hand: press Copy listing & open site. eBay's listing page opens.",
        "Search for your item type, then choose the closest category.",
        "Upload the photos from {photos}, cover photo first.",
        "Paste the title. Fill in condition and every item specific you can (brand, size, color, department, "
        "material, style).",
        "Paste the description. Set Buy It Now at your price and turn on Best Offer if you accept offers.",
        "Pick shipping (your shipping policy or calculated shipping) and press List it.",
        "Copy the listing's web address and paste it into the app, then press I posted it.",
    ),
    "poshmark": (
        "Press Copy listing & open site. Poshmark's listing page opens (or use the Poshmark app: tap Sell).",
        "Add the photos from {photos}. The first is the cover; it's cropped square, so center the item.",
        "Paste the title and the description.",
        "Pick the category, size, brand, color, and condition.",
        "Enter your listing price. The buyer pays shipping with Poshmark's prepaid label.",
        "Press List, then Share it to your followers.",
        "Copy the listing's web address and paste it into the app, then press I posted it.",
    ),
    "depop": (
        "Press Copy listing & open site, or open the Depop app and tap Sell.",
        "Add the photos from {photos}, best one first.",
        "Paste the description. Its first line is what shows in search, so start with brand, item, and size. "
        "Add up to 5 hashtags.",
        "Pick the category, brand, size, condition, and color.",
        "Enter the price and choose a shipping option.",
        "Post it, then copy its link into the app and press I posted it.",
    ),
    "mercari": (
        "Press Copy listing & open site, or open the Mercari app and tap Sell.",
        "Add the photos from {photos}.",
        "Paste the title and description. Pick the category, brand, size, and condition.",
        "Choose shipping: who pays, and a prepaid label or your own.",
        "Enter the price and press List.",
        "Copy its link into the app and press I posted it.",
    ),
    "grailed": (
        "Press Copy listing & open site. Grailed's sell page opens.",
        "Pick the designer, category, and size, then paste the title and description.",
        "Add the photos from {photos}.",
        "Set the price and the shipping cost for each region you ship to, then publish.",
        "Copy its link into the app and press I posted it.",
    ),
    "vinted": (
        "Press Copy listing & open site, or open the Vinted app and tap Sell.",
        "Add the photos from {photos}.",
        "Paste the title and description. Pick the category, brand, size, and condition.",
        "Enter the price (the buyer pays shipping) and upload it.",
        "Copy its link into the app and press I posted it.",
    ),
    "local": (
        "Press Copy listing & open site to copy the text, then post it on Facebook Marketplace or a local "
        "buy/sell group with the photos from {photos}.",
        "Price it for a quick cash sale. Local buyers expect to haggle a little.",
        "Reply to messages fast. Meet in a public place (many police stations have safe exchange spots), check "
        "the payment before handing the item over, and don't accept checks or overpayments.",
        "Press I posted it (the link is optional).",
    ),
}

AFTER_POSTING: tuple[str, ...] = (
    "Days 1 to 3: share or refresh it once a day if the platform has that (Poshmark sharing, Depop refresh).",
    "Day 3 and day 7: enter its views and likes with Update stats (eBay syncs them for you). The coach then "
    "tells you what to fix.",
    "When people like or watch it: send them an offer, 10 to 15% off.",
    "Day 14 to 30 with no sale: lower the price about 10% (the Today tab will suggest the amount), or try "
    "another platform.",
    "After 60 days: relist it fresh with a new cover photo and title.",
)

WHEN_IT_SELLS: tuple[str, ...] = (
    "Press Record sale on the Sell tab so your profit and taxes stay right. If you can, use the exact fee "
    "from your payout.",
    "Get the label. Poshmark, Mercari, Depop, and Vinted give you a prepaid label on the order page. On eBay, "
    "buy it from the order page (Print shipping label) so tracking uploads automatically.",
    "Pack it: fold it neatly, put clothing in a poly mailer (or a box for shoes and anything heavy), and add a "
    "short thank-you note if you like.",
    "Weigh the package. If the label is for a lighter weight, buy the right one; underpaid packages come back "
    "or cost you extra.",
    "Ship within one business day. Drop it at the post office or schedule a free USPS pickup, and keep the "
    "receipt or scan until the buyer has it.",
    "If you paid for the label yourself, enter its cost in the sale so your profit is right.",
    "The platform pays you after delivery (or after the buyer accepts the order on Poshmark).",
)


def posting_steps(platform: str, photo_folder: str) -> list[str]:
    return [s.format(photos=photo_folder) for s in POSTING_STEPS.get(platform, POSTING_STEPS["local"])]


def guide_html(platform: str | None = None) -> str:
    """The whole how-to-sell guide, for the Help menu."""
    import html

    def ol(items) -> str:
        return "<ol>" + "".join(f"<li>{html.escape(x)}</li>" for x in items) + "</ol>"

    parts = ["<h2>How to sell an item, step by step</h2>",
             "<p>Open the Sell tab and press <b>Sell step by step</b>. It walks you through these steps for one "
             "item and checks each one.</p>",
             "<h3>1. Take the photos</h3>", ol(f"{label}: {why}" for _, label, why in SHOT_LIST),
             "<p>Daylight near a window works best. Use a plain wall, door, or bedsheet as the background.</p>",
             "<h3>2. Fill in the details</h3><p>Brand, size, color, condition, and department (men, women, "
             "unisex, kids). Platforms use these for search filters.</p>",
             "<h3>3. Measure it</h3>",
             ol(f"{k.replace('_', ' ').capitalize()}: {how}" for k, how in MEASURE_GUIDE["top"] + MEASURE_GUIDE["bottom"]),
             "<h3>4. Set the price</h3><p>The app shows what matching items sold for: <b>quick sale</b> (lowest "
             "quarter of sales), <b>typical</b> (median), and <b>top end</b>. If you accept offers, list 10 to 15% "
             "above the price you'd take.</p>",
             "<h3>5. Title and description</h3><p>Title: brand, model, item, key features, color, size, in that "
             "order. Description: what it is, condition and flaws, measurements, shipping. The app writes both "
             "for you to edit.</p>",
             "<h3>6. Choose where to sell</h3><p>The app compares what you'd actually get paid on each platform "
             "after fees and shipping, and where similar items sold.</p>",
             "<h3>7. Post it</h3>"]
    codes = [platform] if platform else list(POSTING_STEPS)
    for code in codes:
        parts += [f"<h4>{html.escape(PLATFORM_NAMES.get(code, code))}</h4>",
                  ol(posting_steps(code, "the item's photo folder"))]
        rules = PLATFORM_RULES.get(code)
        if rules and rules.note:
            parts.append(f"<p><i>{html.escape(rules.note)}</i></p>")
    parts += ["<h3>8. After posting</h3>", ol(AFTER_POSTING), "<h3>9. When it sells</h3>", ol(WHEN_IT_SELLS)]
    return "".join(parts)
