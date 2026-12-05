"""Listing coach: reviews a draft or a live listing and says what would get it more views and a sale.

Every tip names where it comes from, so you can judge it:
  - "your sold comps (n)"   sales of matching items that you imported or the app recorded
  - "your sales"            your own listing and sale history in this app
  - "photo check"           measured from your photo files (size, brightness, sharpness)
  - "platform rule"         a limit or feature the platform publishes
  - "common practice"       widely used reseller advice, not measured by this app
The coach never invents market statistics. With no comps it says so and falls
back to common practice.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import settings
from .comps import CompStats, find_comps, summarize
from .fees import FeeScheduleError, load_fee_schedule
from .matching import ITEM_TYPES, STOPWORDS, ParsedTitle, TitleParser, normalize
from .profit import _quantile, net_proceeds
from .selling import CONDITION_LABELS, ActiveListing, Draft, draft_photos
from .shipping import estimate_label
from .timeutil import days_between, iso, now

LEVELS = ("fix", "improve", "good", "info")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SPAM_WORDS = {"l@@k", "look", "wow", "must", "see", "hot", "nice", "beautiful", "awesome", "amazing", "cute", "lit",
              "fire", "steal", "deal"}
# Words that carry weight in clothing searches when they're true of the item.
FEATURE_HINTS = ("vintage", "y2k", "90s", "80s", "70s", "made in usa", "union made", "single stitch", "selvedge",
                 "deadstock", "nwt", "blanket lined", "quilted", "sherpa", "fleece lined", "heavyweight", "boxy",
                 "oversized", "cropped", "distressed", "faded", "embroidered", "graphic", "logo", "wool", "leather",
                 "suede", "denim", "canvas", "duck", "corduroy", "cashmere", "merino", "gore tex", "down")


@dataclass(frozen=True)
class Tip:
    area: str        # Title, Price, Photos, Description, Shipping, Platform, Timing, Attention
    level: str       # fix (hurts the listing), improve, good, info
    text: str
    source: str      # see module docstring

    def __post_init__(self) -> None:
        if self.level not in LEVELS:
            raise ValueError(self.level)


@dataclass(frozen=True)
class PriceBands:
    quick_cents: int     # 25th percentile of sold prices: usually sells fastest
    market_cents: int    # median
    stretch_cents: int   # 75th percentile: needs great photos, condition, or patience
    count: int


@dataclass
class Market:
    parsed: ParsedTitle
    comps: list[sqlite3.Row]
    stats: CompStats
    bands: PriceBands | None
    competitors: list[sqlite3.Row] = field(default_factory=list)  # active listings of the same model

    @property
    def source(self) -> str:
        return f"your sold comps ({len(self.comps)})"


@dataclass
class PlatformOption:
    platform: str
    name: str
    payout_cents: int | None     # what you'd net at this price after fees and label, None if fees unknown
    fees_cents: int | None
    label_cents: int
    comp_count: int
    comp_median_cents: int | None
    your_sales: int
    your_avg_days: float | None
    note: str = ""


@dataclass
class Review:
    score: int
    tips: list[Tip]
    market: Market
    bands: PriceBands | None
    keywords: list[tuple[str, float]]
    platforms: list[PlatformOption]
    suggested_title: str
    suggested_price_cents: int | None

    def by_area(self) -> dict[str, list[Tip]]:
        out: dict[str, list[Tip]] = {}
        for t in self.tips:
            out.setdefault(t.area, []).append(t)
        return out


def _money(cents: int | None) -> str:
    return "?" if cents is None else f"${cents / 100:,.2f}"


# ---------------------------------------------------------------------------
# Market data
# ---------------------------------------------------------------------------

def price_bands(prices: list[int]) -> PriceBands | None:
    if len(prices) < 3:
        return None
    s = sorted(prices)
    return PriceBands(_quantile(s, 1, 4), _quantile(s, 1, 2), _quantile(s, 3, 4), len(s))


def _parse_draft(conn: sqlite3.Connection, d: Draft) -> ParsedTitle:
    parser = TitleParser.from_db(conn)
    text = " ".join(x for x in (d.title, d.size and f"size {d.size}") if x)
    parsed = parser.parse(text, brand_hint=d.brand)
    if parsed.item_type is None and d.item_type:
        parsed = ParsedTitle(parsed.brand_id, parsed.brand, parsed.model, d.item_type, parsed.size,
                             parsed.condition, parsed.tokens)
    return parsed


def market_for(conn: sqlite3.Connection, d: Draft) -> Market:
    parsed = _parse_draft(conn, d)
    lookback = settings.get_int(conn, "comps.lookback_days", 90)
    comps = find_comps(conn, parsed, lookback_days=max(lookback, 180))
    competitors = conn.execute(
        """SELECT l.*, p.code AS platform FROM listings l JOIN platforms p ON p.id = l.platform_id
           LEFT JOIN listing_evaluations e ON e.listing_id = l.id
           WHERE l.status = 'active' AND l.model_key = ?
             AND COALESCE(e.flags_json, '') NOT LIKE '%replica_words%'
           ORDER BY l.price_cents""", (parsed.model_key,)
    ).fetchall() if parsed.brand_id or parsed.model else []
    return Market(parsed, comps, summarize(conn, comps, parsed),
                  price_bands([r["sold_price_cents"] for r in comps]), competitors)


def _terms(title: str) -> set[str]:
    """Single words and 2-3 word phrases (phrases may hold a stopword inside: 'made in usa')."""
    words = normalize(title).split()
    out = {w for w in words if w not in STOPWORDS and len(w) > 1}
    for n in (2, 3):
        for i in range(len(words) - n + 1):
            gram = words[i:i + n]
            if gram[0] in STOPWORDS or gram[-1] in STOPWORDS or len(gram[0]) < 2 or len(gram[-1]) < 2:
                continue
            out.add(" ".join(gram))
    return out


def keyword_gaps(title: str, comps: list[sqlite3.Row], *, min_share: float = 0.3, limit: int = 8) -> list[tuple[str, float]]:
    """Words and phrases that appear in many sold comp titles but not in yours, most common first."""
    if len(comps) < 3:
        return []
    have = set(normalize(title).split())
    counts: Counter[str] = Counter()
    for r in comps:
        counts.update(_terms(r["title"]))
    n = len(comps)
    candidates = []
    for term, c in counts.most_common():
        share = c / n
        if share < min_share:
            break
        words = term.split()
        if any(w in have for w in words if w not in STOPWORDS):
            continue  # already in your title, or a phrase built on a word you have
        if any(ch.isdigit() for ch in term):
            continue  # sizes, waist numbers, years differ item to item
        candidates.append((term, share))
    out = candidates
    # Then drop phrases whose words are covered by a more common (or equally common, longer) kept term.
    out.sort(key=lambda t: (-round(t[1], 2), -len(t[0].split())))
    final: list[tuple[str, float]] = []
    used: set[str] = set()
    for term, share in out:
        words = [w for w in term.split() if w not in STOPWORDS]
        if any(w in used for w in words):
            continue  # overlaps a more common term
        final.append((term, share))
        used.update(words)
    return final[:limit]


def _type_word(item_type: str | None) -> str | None:
    if not item_type:
        return None
    return {"tshirt": "T-Shirt"}.get(item_type, item_type.capitalize())


COLOR_WORDS = frozenset("""black white grey gray brown tan khaki beige cream navy blue red green olive orange yellow
    pink purple burgundy maroon teal multicolor camo""".split())


def suggest_title(d: Draft, market: Market, *, limit: int | None = None, with_keywords: bool = True) -> str:
    """Brand, model, item, top keywords from sold titles, color, size: the order buyers search in.

    Keywords from sold titles are only suggestions: they may not be true of your item. Colors
    from other people's sales are never added."""
    limit = limit or d.rules.title_max or 80
    parsed = market.parsed
    words = normalize(d.title).split()
    parts: list[str] = []

    def add(text: str | None) -> None:
        if text and normalize(text) not in normalize(" ".join(parts)):
            parts.append(text)

    add(d.brand or parsed.brand)
    add(parsed.model)
    if d.condition == "new_with_tags":
        parts.insert(0, "NWT")
    type_word = _type_word(d.item_type or parsed.item_type)
    # Keep the seller's own descriptive words (minus filler) before the item word.
    known = normalize(" ".join(filter(None, (d.brand, parsed.brand, parsed.model, d.size, d.color)))).split()
    keep = [w for w in words if w not in STOPWORDS and w not in SPAM_WORDS and w not in known and not w.isdigit()
            and (not type_word or w not in normalize(" ".join(ITEM_TYPES.get(d.item_type or "", ()))).split())]
    if with_keywords:
        keep += [kw for kw, _ in keyword_gaps(d.title, market.comps) if not COLOR_WORDS & set(kw.split())]
    keep = list(dict.fromkeys(keep))
    add(type_word)
    tail = [x for x in (d.color, f"Size {d.size}" if d.size else None) if x]

    def assemble(extra: list[str]) -> str:
        return " ".join([*parts, *extra, *tail])

    extras: list[str] = []
    for w in keep:
        present = set(normalize(assemble(extras)).split())
        if any(x in present for x in w.split() if x not in STOPWORDS):
            continue  # overlaps words already in the title
        nice = " ".join(x if x in STOPWORDS else x.upper() if x in ("usa", "uk") else x.capitalize() for x in w.split())
        candidate = extras + [nice]
        if len(assemble(candidate)) <= limit:
            extras = candidate
    title = assemble(extras)
    return title[:limit].strip()


def suggested_list_price(bands: PriceBands, accepts_offers: bool, platform: str) -> int:
    """Market price, plus room to negotiate where buyers expect to send offers."""
    base = bands.market_cents
    if accepts_offers or platform == "poshmark":
        base = round(base * 1.12)
    # End in 0 or 5 dollars below $50, whole dollars above: tidy prices read as considered.
    dollars = base / 100
    if dollars >= 20:
        dollars = round(dollars)
    return int(round(dollars * 100))


def suggest_description(d: Draft) -> str:
    """A plain, scannable description: what it is, condition, measurements, shipping."""
    name = " ".join(x for x in (d.brand, _type_word(d.item_type)) if x) or "Item"
    lines = [d.title or name, ""]
    facts = [("Brand", d.brand), ("Size", d.size), ("Color", d.color),
             ("Condition", CONDITION_LABELS.get(d.condition or ""))]
    lines += [f"{k}: {v}" for k, v in facts if v]
    if d.condition in ("good", "fair", "poor"):
        lines.append("Flaws: [describe any wear, stains, or repairs, and point to the photo that shows each]")
    if d.measurements:
        lines += ["", "Measurements (laid flat):"]
        lines += [f"- {k.replace('_', ' ').capitalize()}: {v}" for k, v in d.measurements.items()]
    else:
        lines += ["", "Measurements (laid flat): [pit to pit, length, sleeve or waist and inseam]"]
    lines += ["", "Ships within 1 business day." if d.platform != "local" else "Local pickup."]
    if d.accepts_offers and d.platform != "local":
        lines.append("Offers welcome.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Photo checks (measured with Pillow)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PhotoReport:
    path: Path
    width: int
    height: int
    brightness: float   # 0 (black) .. 255 (white), mean luminance
    sharpness: float    # edge strength; low means blurry or very plain
    error: str | None = None


def check_photo(path: Path) -> PhotoReport:
    try:
        from PIL import Image, ImageFilter, ImageOps, ImageStat

        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            gray = im.convert("L")
            gray.thumbnail((512, 512))
            brightness = ImageStat.Stat(gray).mean[0]
            edges = gray.filter(ImageFilter.FIND_EDGES)
            ew, eh = edges.size
            if ew > 8 and eh > 8:
                edges = edges.crop((2, 2, ew - 2, eh - 2))  # the filter rings at the image border
            sharpness = ImageStat.Stat(edges).var[0]
        return PhotoReport(path, w, h, brightness, sharpness)
    except Exception as e:  # missing file, HEIC without a plugin, corrupt image
        return PhotoReport(path, 0, 0, 0.0, 0.0, f"{type(e).__name__}: {e}")


# Rough thresholds, tuned on test images. Treat warnings as "look again", not verdicts.
MIN_EBAY_PX = 500
GOOD_PX = 1600
DARK = 75
BRIGHT = 235
BLURRY = 30.0


def photo_tips(conn: sqlite3.Connection, d: Draft, *, base_dir: Path | None = None) -> list[Tip]:
    tips: list[Tip] = []
    pics = draft_photos(conn, d, base_dir=base_dir)
    n = len(pics)
    rules = d.rules
    if n == 0:
        return [Tip("Photos", "fix", "Add photos. Listings without photos barely get shown or clicked.", "common practice")]
    if n < 4:
        tips.append(Tip("Photos", "fix", f"Only {n} photo(s). Aim for 6 to 10: front, back, tag, fabric close-up, "
                        "details, any flaws, and the item laid flat with a tape measure.", "common practice"))
    elif n < 6:
        tips.append(Tip("Photos", "improve", f"{n} photos. Adding a few more (tag, close-ups, back) answers buyer "
                        "questions before they ask.", "common practice"))
    else:
        tips.append(Tip("Photos", "good", f"{n} photos.", "common practice"))
    if rules.photos_max and n > rules.photos_max:
        tips.append(Tip("Photos", "fix", f"{d.platform.capitalize()} takes up to {rules.photos_max} photos; "
                        f"only the first {rules.photos_max} will be used.", "platform rule"))
    kinds = {p.kind for p in pics}
    if "tag" not in kinds:
        tips.append(Tip("Photos", "improve", "No photo marked as the tag. Brand and size tags prove authenticity and "
                        "size; mark one with 'Set photo type'.", "common practice"))
    if d.condition in ("fair", "poor", "good") and "flaw" not in kinds:
        tips.append(Tip("Photos", "info", "If the item has any wear, show it in a photo marked 'flaw'. Disclosed "
                        "flaws lead to fewer returns.", "common practice"))
    if "measurement" not in kinds and not d.measurements:
        tips.append(Tip("Photos", "improve", "Add a photo with a tape measure across the chest or waist, or type the "
                        "measurements into the draft.", "common practice"))

    reports = [check_photo(p.path) for p in pics]
    for i, r in enumerate(reports, 1):
        label = "Cover photo" if i == 1 else f"Photo {i}"
        if r.error:
            tips.append(Tip("Photos", "info", f"{label} couldn't be read ({r.path.name}). If it's HEIC, export it "
                            "as JPEG.", "photo check"))
            continue
        long_side = max(r.width, r.height)
        if d.platform == "ebay" and long_side < MIN_EBAY_PX:
            tips.append(Tip("Photos", "fix", f"{label} is {r.width}x{r.height}. eBay requires at least {MIN_EBAY_PX}px "
                            "on the longest side.", "platform rule"))
        elif long_side < 1000:
            tips.append(Tip("Photos", "improve", f"{label} is small ({r.width}x{r.height}). Buyers zoom in; "
                            f"{GOOD_PX}px or more looks sharp.", "photo check"))
        if r.brightness < DARK:
            tips.append(Tip("Photos", "improve", f"{label} looks dark. Shoot near a window in daylight or add light.",
                            "photo check"))
        elif r.brightness > BRIGHT:
            tips.append(Tip("Photos", "improve", f"{label} looks washed out. Lower the exposure so color and texture "
                            "show.", "photo check"))
        if r.sharpness < BLURRY:
            tips.append(Tip("Photos", "improve", f"{label} may be blurry or very plain. Check the focus.",
                            "photo check"))
    cover = reports[0]
    if not cover.error and cover.width and d.platform in ("poshmark", "depop", "mercari"):
        ratio = cover.width / cover.height
        if not 0.8 <= ratio <= 1.25:
            tips.append(Tip("Photos", "improve", "The cover photo isn't close to square, so feeds will crop it. "
                            "Center the item with space around it.", "platform rule" if d.platform == "poshmark"
                            else "common practice"))
    tips.append(Tip("Photos", "info", "The cover photo decides most clicks: the whole item, filling the frame, on a "
                    "plain uncluttered background. Hung or worn shots of clothing tend to beat crumpled flat lays.",
                    "common practice"))
    return tips


# ---------------------------------------------------------------------------
# Sales history
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class History:
    platform_sales: dict[str, tuple[int, float | None]]   # code -> (sales, avg days listed to sold)
    avg_drop_before_sale: float | None                     # share off the first list price at sale time
    sold_with_offers: int
    sale_count: int
    median_views_at_sale: int | None


def history(conn: sqlite3.Connection) -> History:
    rows = conn.execute(
        """SELECT s.sold_at, s.sale_price_cents, pl.code,
                  (SELECT MIN(il.listed_at) FROM item_listings il WHERE il.purchase_id = s.purchase_id
                   AND il.platform_id = s.platform_id) AS listed_at,
                  (SELECT x.price_cents FROM item_listing_prices x JOIN item_listings il ON il.id = x.item_listing_id
                   WHERE il.purchase_id = s.purchase_id ORDER BY x.changed_at, x.id LIMIT 1) AS first_price,
                  (SELECT MAX(st.views) FROM listing_stats st JOIN item_listings il ON il.id = st.item_listing_id
                   WHERE il.purchase_id = s.purchase_id) AS views
           FROM sales s LEFT JOIN platforms pl ON pl.id = s.platform_id"""
    ).fetchall()
    per: dict[str, list[float | None]] = {}
    drops, views = [], []
    for r in rows:
        days = days_between(r["listed_at"], r["sold_at"]) if r["listed_at"] and r["sold_at"] >= r["listed_at"] else None
        per.setdefault(r["code"] or "other", []).append(days)
        if r["first_price"]:
            drops.append(max(0.0, 1 - r["sale_price_cents"] / r["first_price"]))
        if r["views"] is not None:
            views.append(r["views"])
    platform_sales = {}
    for code, ds in per.items():
        known = [x for x in ds if x is not None]
        platform_sales[code] = (len(ds), sum(known) / len(known) if known else None)
    offers = sum(1 for d in drops if d > 0)
    return History(platform_sales, sum(drops) / len(drops) if drops else None, offers, len(rows),
                   sorted(views)[len(views) // 2] if views else None)


# ---------------------------------------------------------------------------
# Platform comparison
# ---------------------------------------------------------------------------

def compare_platforms(conn: sqlite3.Connection, d: Draft, price_cents: int, market: Market,
                      hist: History | None = None) -> list[PlatformOption]:
    hist = hist or history(conn)
    supplies = settings.get_int(conn, "profit.default_supplies_cents", 50)
    label = estimate_label(conn, d.item_type or market.parsed.item_type)
    by_platform: dict[int, list[int]] = {}
    for r in market.comps:
        by_platform.setdefault(r["platform_id"], []).append(r["sold_price_cents"])
    out = []
    for p in conn.execute("SELECT * FROM platforms ORDER BY id"):
        code = p["code"]
        if code == "local":
            ship_charged, seller_label = 0, 0
        elif p["buyer_pays_label"]:        # Poshmark, Vinted: the buyer pays the platform for the label
            ship_charged, seller_label = 0, 0
        elif d.free_shipping:
            ship_charged, seller_label = 0, label
        else:                              # buyer pays shipping, you buy the label with it
            ship_charged, seller_label = label, label
        local = code == "local"
        try:
            schedule = load_fee_schedule(conn, code)
            payout, fees = net_proceeds(schedule, price_cents, ship_charged, seller_label, 0 if local else supplies)
            payout_cents, fee_cents, note = payout, fees.total_cents, "" if fees.all_verified else "fees unverified"
        except FeeScheduleError:
            payout_cents, fee_cents, note = None, None, "add its fees in Settings"
        prices = by_platform.get(p["id"], [])
        sales, avg_days = hist.platform_sales.get(code, (0, None))
        out.append(PlatformOption(code, p["name"], payout_cents, fee_cents, seller_label, len(prices),
                                  sorted(prices)[len(prices) // 2] if prices else None, sales, avg_days, note))
    return out


# ---------------------------------------------------------------------------
# Draft review
# ---------------------------------------------------------------------------

def _names_type(title: str, item_type: str) -> bool:
    text = f" {normalize(title)} "
    return any(f" {normalize(a)} " in text for a in (item_type, *ITEM_TYPES.get(item_type, ())))


def _title_tips(d: Draft, market: Market, keywords: list[tuple[str, float]]) -> list[Tip]:
    tips: list[Tip] = []
    title = d.title.strip()
    limit = d.rules.title_max
    if d.platform == "depop":
        first = d.description.strip().splitlines()[0] if d.description.strip() else ""
        if len(first) < 20:
            tips.append(Tip("Title", "improve", "Depop has no title field: make the description's first line say "
                            "brand, item, and size, since that's what shows in search.", "platform rule"))
        return tips
    if not title:
        return [Tip("Title", "fix", "Add a title.", "platform rule")]
    if limit and len(title) > limit:
        tips.append(Tip("Title", "fix", f"Title is {len(title)} characters; {d.platform.capitalize()} allows {limit}.",
                        "platform rule"))
    elif limit and len(title) < limit * 0.6:
        tips.append(Tip("Title", "improve", f"Title uses {len(title)} of {limit} characters. Search matches title "
                        "words, so use the space for the words buyers type: brand, model, item, material, style, "
                        "color, size.", "common practice"))
    words = normalize(title).split()
    if (d.brand or market.parsed.brand) and normalize(d.brand or market.parsed.brand or "") not in normalize(title):
        tips.append(Tip("Title", "fix", f"Put the brand ({d.brand or market.parsed.brand}) in the title. It's the "
                        "most searched word for branded clothing.", "common practice"))
    if d.item_type and not _names_type(title, d.item_type):
        tips.append(Tip("Title", "improve", f"Say what it is ({_type_word(d.item_type)}) in the title.",
                        "common practice"))
    if d.size and normalize(d.size) not in words and f"size {normalize(d.size)}" not in normalize(title):
        tips.append(Tip("Title", "improve", f"Add the size ({d.size}). Many buyers search by size.", "common practice"))
    spam = [w for w in words if w in SPAM_WORDS]
    if spam:
        tips.append(Tip("Title", "improve", f"Drop filler words ({', '.join(dict.fromkeys(spam))}). Nobody searches "
                        "for them and they push out real keywords.", "common practice"))
    letters = [c for c in title if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7 and len(letters) > 12:
        tips.append(Tip("Title", "improve", "Avoid ALL CAPS. Normal capitalization is easier to read.",
                        "common practice"))
    if keywords:
        listed = ", ".join(f"'{k}' ({s:.0%})" for k, s in keywords[:5])
        tips.append(Tip("Title", "improve", f"Words in many sold titles for this item that yours lacks: {listed}. "
                        "Add the ones that are true of your item.", market.source))
    elif len(market.comps) >= 3:
        tips.append(Tip("Title", "good", "Your title covers the common words in sold titles for this item.",
                        market.source))
    return tips


def _price_tips(d: Draft, market: Market, hist: History) -> list[Tip]:
    tips: list[Tip] = []
    bands = market.bands
    price = d.price_cents
    if price is None:
        return [Tip("Price", "fix", "Set a price." + (f" Similar items sold for {_money(bands.quick_cents)} to "
                                                     f"{_money(bands.stretch_cents)}." if bands else ""),
                    market.source if bands else "common practice")]
    if bands is None:
        n = len(market.comps)
        tips.append(Tip("Price", "info", f"Only {n} matching sale(s) on file, too few to judge the price. Search eBay "
                        "sold listings (Deals tab → eBay sold search) and add a few comps in Import.",
                        market.source if n else "common practice"))
    else:
        tips.append(Tip("Price", "info", f"Sold prices for this item: quick sale {_money(bands.quick_cents)}, typical "
                        f"{_money(bands.market_cents)}, top end {_money(bands.stretch_cents)}.", market.source))
        target = price
        if d.accepts_offers:
            target = round(price * (1 - (hist.avg_drop_before_sale if hist.avg_drop_before_sale is not None else 0.1)))
        if price < bands.quick_cents * 0.9:
            tips.append(Tip("Price", "improve", f"{_money(price)} is under 3 of every 4 sales of this item. You "
                            f"could ask {_money(bands.quick_cents)} or more and still sell quickly.", market.source))
        elif target > bands.stretch_cents:
            tips.append(Tip("Price", "improve", f"Even after offers, you'd likely end near {_money(target)}, above 3 "
                            "of every 4 sales. Expect a slow sale unless condition or size is unusually good.",
                            market.source))
        else:
            tips.append(Tip("Price", "good", f"{_money(price)} sits within what this item sells for.", market.source))
        timed = [(r["sold_price_cents"], days_between(r["listed_at"], r["sold_at"])) for r in market.comps
                 if r["listed_at"] and r["sold_at"] >= r["listed_at"]]
        if len(timed) >= 6:
            timed.sort()
            half = len(timed) // 2
            low = sum(t for _, t in timed[:half]) / half
            high = sum(t for _, t in timed[half:]) / (len(timed) - half)
            if high > low * 1.3:
                tips.append(Tip("Price", "info", f"In your comps, the cheaper half sold in {low:.0f} days on average "
                                f"and the pricier half in {high:.0f}. Pricing lower trades money for speed.",
                                market.source))
    if market.competitors and price is not None:
        cheaper = [r for r in market.competitors if r["price_cents"] < price]
        tips.append(Tip("Price", "info" if len(cheaper) < 3 else "improve",
                        f"{len(cheaper)} of {len(market.competitors)} active listings of this item that the app is "
                        f"tracking are cheaper (lowest {_money(market.competitors[0]['price_cents'])}).",
                        "active listings the app tracks"))
    if d.accepts_offers:
        if hist.avg_drop_before_sale is not None and hist.sale_count >= 5:
            tips.append(Tip("Price", "info", f"Your sales closed {hist.avg_drop_before_sale:.0%} below the first list "
                            "price on average; leave about that much room.", "your sales"))
        else:
            tips.append(Tip("Price", "info", "With offers on, list about 10 to 15% above the price you'd accept. "
                            "Buyers on Poshmark, Mercari, and eBay expect to negotiate.", "common practice"))
    elif d.platform in ("poshmark", "mercari", "depop"):
        tips.append(Tip("Price", "improve", f"Turn on offers: on {d.platform.capitalize()} most sales start as an "
                        "offer, and offer tools are how you reach interested buyers.", "common practice"))
    return tips


def _description_tips(d: Draft) -> list[Tip]:
    tips: list[Tip] = []
    text = d.description.strip()
    rules = d.rules
    if len(text) < 60:
        tips.append(Tip("Description", "fix", "The description is too short. Cover what it is, condition and flaws, "
                        "measurements, and material.", "common practice"))
    if rules.description_max and len(text) > rules.description_max:
        tips.append(Tip("Description", "fix", f"Description is {len(text)} characters; {d.platform.capitalize()} "
                        f"allows {rules.description_max}.", "platform rule"))
    if "[" in text and "]" in text:
        tips.append(Tip("Description", "fix", "Fill in or delete the [bracketed] placeholders.", "common practice"))
    low = normalize(text)
    if not d.measurements and not any(w in low for w in ("pit to pit", "ptp", "length", "inseam", "waist",
                                                          "measure", "inches", " in ")):
        tips.append(Tip("Description", "improve", "Add measurements. Sizes vary by brand and era, and measurements "
                        "cut down on questions and returns.", "common practice"))
    elif d.measurements:
        tips.append(Tip("Description", "good", "Measurements included.", "common practice"))
    if d.condition in ("good", "fair", "poor") and not any(w in low for w in ("flaw", "stain", "wear", "hole", "fade",
                                                                              "no flaws", "no stains", "pilling")):
        tips.append(Tip("Description", "improve", "Say plainly whether there are flaws (or 'no flaws'). Clear "
                        "condition notes protect you in 'not as described' disputes.", "common practice"))
    if d.platform == "depop":
        tags = [w for w in text.split() if w.startswith("#")]
        if len(tags) > 5:
            tips.append(Tip("Description", "fix", f"{len(tags)} hashtags; Depop allows 5.", "platform rule"))
        elif not tags:
            tips.append(Tip("Description", "improve", "Add up to 5 hashtags for style and era (e.g. #y2k #workwear).",
                            "platform rule"))
    if not d.color:
        tips.append(Tip("Description", "improve", "Set the color. Platforms use it for search filters.",
                        "common practice"))
    if d.platform == "ebay":
        missing = [k for k, v in (("Brand", d.brand), ("Size", d.size), ("Color", d.color),
                                  ("Department", d.department)) if not v]
        if missing:
            tips.append(Tip("Description", "improve", f"Fill in item specifics: {', '.join(missing)}. eBay's search "
                            "filters use them, and listings missing them drop out of filtered searches.",
                            "platform rule"))
    return tips


def _shipping_tips(conn: sqlite3.Connection, d: Draft, market: Market) -> list[Tip]:
    tips: list[Tip] = []
    if d.platform in ("poshmark", "vinted", "local"):
        return tips
    shipped = [r for r in market.comps if r["shipping_cents"] is not None]
    if len(shipped) >= 6:
        free = [r for r in shipped if r["shipping_cents"] == 0]
        share = len(free) / len(shipped)
        tips.append(Tip("Shipping", "info", f"{share:.0%} of your comps with shipping data sold with free shipping.",
                        market.source))
    label = estimate_label(conn, d.item_type or market.parsed.item_type)
    if not d.free_shipping:
        tips.append(Tip("Shipping", "info", f"Free shipping (price raised by about {_money(label)} to cover the label) "
                        "is a search filter on eBay and Mercari and makes the price look final.", "common practice"))
    tips.append(Tip("Shipping", "info", "Ship within one business day. Fast handling helps seller ratings and, on "
                    "eBay, search placement.", "common practice"))
    return tips


def _timing_tips(market: Market) -> list[Tip]:
    dated = []
    for r in market.comps:
        try:
            dated.append(datetime.fromisoformat(r["sold_at"][:10]).weekday())
        except ValueError:
            continue
    if len(dated) >= 15:
        counts = Counter(dated)
        top = counts.most_common(2)
        text = " and ".join(f"{WEEKDAYS[d]} ({c / len(dated):.0%})" for d, c in top)
        return [Tip("Timing", "info", f"Your comps for this item sold most often on {text}. List or refresh the day "
                    "before.", market.source)]
    return [Tip("Timing", "info", "Many resellers list in the evening and on weekends, when more people browse. "
                "It's a habit, not something this app has measured for your items.", "common practice")]


def _attention_tips(d: Draft) -> list[Tip]:
    by_platform = {
        "poshmark": ("Share your listings to followers every day; sharing moves them up in feeds. Use 'Offer to "
                     "Likers' once someone likes it, and drop the price by 10% or more to notify likers."),
        "depop": "Refresh listings (edit and save) now and then; recently updated items show higher.",
        "mercari": "Price drops notify people who liked the item. Reply fast to questions; it shows on your profile.",
        "ebay": ("Use 'Send offers' to watchers once a listing has a few. Promoted Listings (pay a percent only if "
                 "it sells through the ad) can lift views on competitive items."),
        "grailed": "Bump your listing when the option comes up, and send offers to people who follow it.",
        "vinted": "Respond to favorites with a bundle discount or a personal offer.",
        "local": "Post in local buy/sell groups too, and reply to messages within the hour.",
    }
    text = by_platform.get(d.platform)
    return [Tip("Attention", "info", text, "platform feature")] if text else []


PENALTY = {"fix": 14, "improve": 5}


def review(conn: sqlite3.Connection, d: Draft, *, base_dir: Path | None = None) -> Review:
    market = market_for(conn, d)
    hist = history(conn)
    keywords = keyword_gaps(d.title, market.comps)
    tips = [
        *_title_tips(d, market, keywords),
        *_price_tips(d, market, hist),
        *photo_tips(conn, d, base_dir=base_dir),
        *_description_tips(d),
        *_shipping_tips(conn, d, market),
        *_timing_tips(market),
        *_attention_tips(d),
    ]
    score = 100 - sum(PENALTY.get(t.level, 0) for t in tips)
    price = d.price_cents or (suggested_list_price(market.bands, d.accepts_offers, d.platform) if market.bands else None)
    options = compare_platforms(conn, d, price, market, hist) if price else []
    if options:
        known = [o for o in options if o.payout_cents is not None and o.platform != "local"]
        if known:
            best = max(known, key=lambda o: o.payout_cents or 0)
            here = next((o for o in known if o.platform == d.platform), None)
            if here and best.platform != here.platform and (best.payout_cents or 0) - (here.payout_cents or 0) >= 300:
                tips.append(Tip("Platform", "info", f"At {_money(price)}, {best.name} would pay you about "
                                f"{_money(best.payout_cents)} vs {_money(here.payout_cents)} here. List on both and "
                                "end the other when it sells.", "your fee table"))
        busiest = max(options, key=lambda o: o.comp_count)
        if busiest.comp_count >= 5 and busiest.platform != d.platform:
            tips.append(Tip("Platform", "info", f"Most of your comps for this item sold on {busiest.name} "
                            f"({busiest.comp_count}).", market.source))
    return Review(max(0, min(100, score)), tips, market, market.bands, keywords, options,
                  suggest_title(d, market), suggested_list_price(market.bands, d.accepts_offers, d.platform)
                  if market.bands else None)


# ---------------------------------------------------------------------------
# Live listing health
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Health:
    status: str              # fresh, ok, slow, stale
    tips: list[Tip]
    expected_days: float | None
    suggested_price_cents: int | None


def listing_health(conn: sqlite3.Connection, listing: ActiveListing, *, at: str | None = None) -> Health:
    """How a live listing is doing and what to do next."""
    from .selling import get_draft

    at = at or iso(now())
    tips: list[Tip] = []
    expected: float | None = None
    source = "common practice"
    if listing.draft_id:
        market = market_for(conn, get_draft(conn, listing.draft_id))
    else:
        from .selling import Draft as _D

        market = market_for(conn, _D(purchase_id=listing.purchase_id, platform=listing.platform, title=listing.title))
    if market.stats.avg_days_to_sell is not None and len(market.comps) >= 3:
        expected, source = market.stats.avg_days_to_sell, market.source
    hist = history(conn)
    own = hist.platform_sales.get(listing.platform)
    if expected is None and own and own[1] is not None and own[0] >= 3:
        expected, source = own[1], "your sales"
    bands = market.bands
    days = listing.days_listed
    limit = expected * 1.5 if expected is not None else 30
    status = "fresh" if days < 3 else "ok"
    suggested = None
    if days > limit * 2:
        status = "stale"
    elif days > limit:
        status = "slow"
    if status in ("slow", "stale"):
        basis = f"items like this sold in about {expected:.0f} days" if expected is not None else "30 days is long"
        target = bands.market_cents if bands and listing.price_cents > bands.market_cents else None
        cut = round(listing.price_cents * 0.9)
        suggested = max(target or 0, cut) if target and target < listing.price_cents else cut
        floor = listing.cost_basis_cents
        msg = (f"Listed {days} days; {basis}. Try {_money(suggested)} (10% off"
               + (f", near the typical sale of {_money(bands.market_cents)}" if target else "") + ").")
        if suggested < floor:
            msg += f" That's below your cost of {_money(floor)}, so consider another platform instead."
        tips.append(Tip("Price", "improve" if status == "slow" else "fix", msg, source))
        if status == "stale":
            tips.append(Tip("Attention", "improve", "Relist it as a new listing with a new cover photo and reworked "
                            "title. Fresh listings get a visibility bump on most platforms.", "common practice"))
    s = listing.stats
    if s is None:
        tips.append(Tip("Attention", "info", "Enter its views and likes now and then (Update stats) so the coach can "
                        "tell whether the problem is being found, being clicked, or the price.", "common practice"))
    else:
        age = max(1, days)
        if s.impressions is not None and s.views is not None and s.impressions >= 200:
            ctr = s.views / s.impressions
            if ctr < 0.01:
                tips.append(Tip("Photos", "improve", f"Shown in search {s.impressions:,} times but clicked "
                                f"{ctr:.1%} of the time. Search finds it; the cover photo or price in search results "
                                "isn't winning the click. Try a new cover photo first.", "your listing stats"))
        if s.impressions is not None and s.impressions < 15 * age and age >= 7:
            tips.append(Tip("Title", "improve", f"Only {s.impressions:,} search impressions in {age} days: buyers "
                            "aren't finding it. Rework the title keywords, fill every item specific, and check the "
                            "category.", "your listing stats"))
        if s.views is not None and age >= 7 and s.views < 2 * age and s.impressions is None:
            tips.append(Tip("Title", "improve", f"{s.views} views in {age} days is low. Rework the title and cover "
                            "photo, then share or refresh it.", "your listing stats"))
        if (s.likes or 0) >= 3 and not s.offers:
            tips.append(Tip("Attention", "improve", f"{s.likes} people liked or watch it but nobody has offered. Send "
                            "them an offer (10 to 15% off); that's often all it takes.", "your listing stats"))
        if (s.views or 0) >= 60 and not s.likes and not s.offers:
            tips.append(Tip("Price", "improve", f"{s.views} views and no likes or offers: people look and pass. Check "
                            "the price against comps and make the flaws and measurements clear.", "your listing stats"))
        if hist.median_views_at_sale and s.views is not None and s.views >= hist.median_views_at_sale * 2 and days > 7:
            tips.append(Tip("Price", "info", f"It has {s.views} views, about twice what your sold items had when they "
                            f"sold ({hist.median_views_at_sale}). Interest is there; the price is the likely block.",
                            "your sales"))
    if not tips:
        tips.append(Tip("Attention", "good", "Nothing to change yet.", "common practice"))
    return Health(status, tips, expected, suggested)
