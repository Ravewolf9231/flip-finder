"""Deal engine and cart optimizer.

A deal is a rule with a scope (one listing, a seller or store, or a whole
platform), a type, and parameters (see deal_rules in schema.sql). Items in a
cart are grouped by seller, because that's how orders, shipping, and most
promotions work.

Within one seller's group, the engine tries every choice of at most one
non-stackable rule, together with all stackable rules, and keeps the cheapest.
Listing-level discounts apply first, then order-level ones by priority.

The cart optimizer takes a list of wants. Each want can have several candidate
offers (the same item from different sellers or platforms), and the optimizer
picks the combination with the lowest total. Small carts are searched
exhaustively; large ones use greedy choice plus improvement passes.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
from dataclasses import dataclass, field

from .fees import percent_of
from .timeutil import iso, now

MAX_EXHAUSTIVE = 20_000


@dataclass(frozen=True)
class Offer:
    title: str
    seller: str
    platform: str
    price_cents: int
    shipping_cents: int = 0
    listing_id: int | None = None
    external_id: str | None = None


@dataclass(frozen=True)
class DealRule:
    name: str
    rule_type: str
    params: dict
    scope: str = "platform"
    scope_ref: str | None = None
    platform: str | None = None
    promo_code: str | None = None
    stackable: bool = False
    priority: int = 100
    id: int | None = None

    def applies_to(self, platform: str, seller: str, offers: list[Offer]) -> bool:
        if self.platform and self.platform != platform:
            return False
        if self.scope == "platform":
            return True
        if self.scope in ("seller", "store"):
            return (self.scope_ref or "").casefold() == seller.casefold()
        if self.scope == "listing":
            return any(o.external_id == self.scope_ref for o in offers)
        return False


@dataclass
class GroupQuote:
    platform: str
    seller: str
    offers: list[Offer]
    items_cents: int
    discount_cents: int
    shipping_cents: int
    applied: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)

    @property
    def total_cents(self) -> int:
        return self.items_cents - self.discount_cents + self.shipping_cents


@dataclass
class CartPlan:
    groups: list[GroupQuote]
    separate_total_cents: int   # buying each chosen item in its own order
    notes: list[str]

    @property
    def total_cents(self) -> int:
        return sum(g.total_cents for g in self.groups)

    @property
    def savings_cents(self) -> int:
        return self.separate_total_cents - self.total_cents


# ---------------------------------------------------------------------------
# Applying rules to one seller's group
# ---------------------------------------------------------------------------

def _apply(rule: DealRule, prices: list[int], offers: list[Offer], state: dict) -> bool:
    """Apply one rule to the running state. Returns True if it changed the price."""
    p = rule.params
    subtotal = sum(prices) - state["discount"]
    before = (sum(prices), state["discount"], state["shipping"])
    t = rule.rule_type

    if rule.scope == "listing" and t in ("percent_off", "amount_off"):
        for i, o in enumerate(offers):
            if o.external_id == rule.scope_ref:
                cut = percent_of(prices[i], p["percent_bps"]) if t == "percent_off" else p["amount_cents"]
                prices[i] -= min(cut, prices[i])
    elif t == "percent_off":
        state["discount"] += percent_of(subtotal, p["percent_bps"])
    elif t == "amount_off":
        if subtotal >= p.get("min_subtotal_cents", 0):
            state["discount"] += min(p["amount_cents"], subtotal)
    elif t == "quantity_discount":
        if len(prices) >= p["min_qty"]:
            state["discount"] += percent_of(subtotal, p["percent_bps"])
    elif t == "spend_threshold":
        if subtotal >= p["threshold_cents"]:
            state["discount"] += min(p["amount_cents"], subtotal)
    elif t == "bundle_price":
        ordered = sorted(prices, reverse=True)  # bundle the priciest items: best for the buyer
        for i in range(0, len(ordered) - p["qty"] + 1, p["qty"]):
            chunk = sum(ordered[i:i + p["qty"]])
            if chunk > p["price_cents"]:
                state["discount"] += chunk - p["price_cents"]
    elif t == "bogo":
        block = p["buy_qty"] + p["get_qty"]
        ordered = sorted(prices, reverse=True)
        for i in range(0, len(ordered) - block + 1, block):
            for cheap in ordered[i + p["buy_qty"]:i + block]:
                state["discount"] += percent_of(cheap, p["percent_bps"])
    elif t == "free_shipping_threshold":
        if subtotal >= p["threshold_cents"]:
            state["shipping"] = 0
    else:
        raise ValueError(f"unknown rule type {t!r}")

    state["discount"] = min(state["discount"], sum(prices))
    return (sum(prices), state["discount"], state["shipping"]) != before


def quote_group(
    offers: list[Offer], rules: list[DealRule], *, ships_once: bool = False
) -> GroupQuote:
    """Cheapest price for buying these offers from one seller in one order."""
    platform, seller = offers[0].platform, offers[0].seller
    base_shipping = max(o.shipping_cents for o in offers) if ships_once else sum(o.shipping_cents for o in offers)
    applicable = [r for r in rules if r.applies_to(platform, seller, offers)]
    stackable = [r for r in applicable if r.stackable]
    single = [r for r in applicable if not r.stackable]

    best: GroupQuote | None = None
    for choice in [None, *single]:
        chosen = sorted([*stackable, *([choice] if choice else [])], key=lambda r: (r.scope != "listing", r.priority))
        prices = [o.price_cents for o in offers]
        state = {"discount": 0, "shipping": base_shipping}
        applied = [r for r in chosen if _apply(r, prices, offers, state)]
        item_cut = sum(o.price_cents for o in offers) - sum(prices)
        quote = GroupQuote(
            platform, seller, list(offers),
            items_cents=sum(o.price_cents for o in offers),
            discount_cents=state["discount"] + item_cut,
            shipping_cents=state["shipping"],
            applied=[r.name for r in applied],
            codes=[r.promo_code for r in applied if r.promo_code],
        )
        if best is None or (quote.total_cents, len(quote.applied)) < (best.total_cents, len(best.applied)):
            best = quote
    assert best is not None
    return best


# ---------------------------------------------------------------------------
# Cart optimizer
# ---------------------------------------------------------------------------

def _plan_total(choice: tuple[Offer, ...], rules: list[DealRule], ships_once: dict[str, bool]) -> tuple[int, list[GroupQuote]]:
    groups: dict[tuple[str, str], list[Offer]] = {}
    for o in choice:
        groups.setdefault((o.platform, o.seller.casefold()), []).append(o)
    quotes = [quote_group(g, rules, ships_once=ships_once.get(k[0], False)) for k, g in groups.items()]
    return sum(q.total_cents for q in quotes), quotes


def optimize_cart(
    wants: list[list[Offer]],
    rules: list[DealRule],
    *,
    ships_once: dict[str, bool] | None = None,
) -> CartPlan:
    """Pick one offer per want so the whole cart costs the least."""
    if not wants or any(not w for w in wants):
        raise ValueError("every item in the cart needs at least one offer")
    ships_once = ships_once or {}

    combos = 1
    for w in wants:
        combos *= len(w)
    if combos <= MAX_EXHAUSTIVE:
        best = min(itertools.product(*wants), key=lambda c: _plan_total(c, rules, ships_once)[0])
    else:
        # Greedy: cheapest standalone offer per want, then swap one want at a time while it helps.
        current = [min(w, key=lambda o: quote_group([o], rules, ships_once=ships_once.get(o.platform, False)).total_cents)
                   for w in wants]
        improved = True
        while improved:
            improved = False
            for i, w in enumerate(wants):
                for o in w:
                    trial = current[:i] + [o] + current[i + 1:]
                    if _plan_total(tuple(trial), rules, ships_once)[0] < _plan_total(tuple(current), rules, ships_once)[0]:
                        current, improved = trial, True
        best = tuple(current)

    _, quotes = _plan_total(tuple(best), rules, ships_once)
    separate = sum(quote_group([o], rules, ships_once=ships_once.get(o.platform, False)).total_cents for o in best)

    notes = []
    for q in quotes:
        if len(q.offers) > 1:
            alone = sum(quote_group([o], rules, ships_once=ships_once.get(o.platform, False)).total_cents for o in q.offers)
            if alone > q.total_cents:
                notes.append(
                    f"Buying {len(q.offers)} items from {q.seller} ({q.platform}) together saves "
                    f"${(alone - q.total_cents) / 100:,.2f} versus separate orders."
                )
        for code in q.codes:
            notes.append(f"Enter code {code} at checkout with {q.seller}.")
    for w, chosen in zip(wants, best):
        if len(w) > 1:
            others = [o for o in w if o is not chosen]
            notes.append(f'"{chosen.title}": chose {chosen.seller} on {chosen.platform} over {len(others)} other offer(s).')
    return CartPlan(quotes, separate, notes)


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def load_rules(conn: sqlite3.Connection, at: str | None = None) -> list[DealRule]:
    at = at or iso(now())
    rows = conn.execute(
        """SELECT d.*, p.code AS platform_code FROM deal_rules d LEFT JOIN platforms p ON p.id = d.platform_id
           WHERE d.active = 1 AND (d.starts_at IS NULL OR d.starts_at <= ?) AND (d.ends_at IS NULL OR d.ends_at > ?)""",
        (at, at),
    ).fetchall()
    return [
        DealRule(
            name=r["name"], rule_type=r["rule_type"], params=json.loads(r["params_json"]), scope=r["scope"],
            scope_ref=r["scope_ref"], platform=r["platform_code"], promo_code=r["promo_code"],
            stackable=bool(r["stackable"]), priority=r["priority"], id=r["id"],
        )
        for r in rows
    ]


def ships_once_by_platform(conn: sqlite3.Connection) -> dict[str, bool]:
    return {r[0]: bool(r[1]) for r in conn.execute("SELECT code, bundles_ship_once FROM platforms")}


def offers_for_listing(conn: sqlite3.Connection, listing_id: int, *, include_duplicates: bool = True) -> list[Offer]:
    """The listing itself plus any active duplicates of it on other platforms or from other sellers."""
    row = conn.execute("SELECT dup_group FROM listings WHERE id = ?", (listing_id,)).fetchone()
    if row is None:
        raise ValueError(f"no listing {listing_id}")
    if include_duplicates and row["dup_group"] is not None:
        where, args = "l.dup_group = ? AND (l.status = 'active' OR l.id = ?)", (row["dup_group"], listing_id)
    else:
        where, args = "l.id = ?", (listing_id,)
    rows = conn.execute(
        f"""SELECT l.id, l.title, l.external_id, l.price_cents, l.shipping_cents, l.seller_name, l.item_type, p.code
            FROM listings l JOIN platforms p ON p.id = l.platform_id WHERE {where}""",
        args,
    ).fetchall()
    from .shipping import estimate_label  # local import: avoids a cycle at module load

    return [
        Offer(
            title=r["title"], seller=r["seller_name"] or "(unknown seller)", platform=r["code"],
            price_cents=r["price_cents"],
            shipping_cents=r["shipping_cents"] if r["shipping_cents"] is not None else estimate_label(conn, r["item_type"]),
            listing_id=r["id"], external_id=r["external_id"],
        )
        for r in rows
    ]


VALID_PARAMS = {
    "percent_off": {"percent_bps"},
    "amount_off": {"amount_cents"},
    "quantity_discount": {"min_qty", "percent_bps"},
    "spend_threshold": {"threshold_cents", "amount_cents"},
    "bundle_price": {"qty", "price_cents"},
    "bogo": {"buy_qty", "get_qty", "percent_bps"},
    "free_shipping_threshold": {"threshold_cents"},
}


def validate_params(rule_type: str, params: dict) -> None:
    missing = VALID_PARAMS[rule_type] - params.keys()
    if missing:
        raise ValueError(f"{rule_type} needs {', '.join(sorted(missing))}")
    for k, v in params.items():
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise ValueError(f"{k} must be a non-negative whole number")
    if rule_type == "bundle_price" and params["qty"] < 1:
        raise ValueError("bundle qty must be at least 1")
    if rule_type == "bogo" and (params["buy_qty"] < 1 or params["get_qty"] < 1):
        raise ValueError("buy and get quantities must be at least 1")


def save_rule(conn: sqlite3.Connection, rule: DealRule, *, starts_at: str | None = None, ends_at: str | None = None) -> int:
    validate_params(rule.rule_type, rule.params)
    pid = None
    if rule.platform:
        pid = conn.execute("SELECT id FROM platforms WHERE code = ?", (rule.platform,)).fetchone()[0]
    cur = conn.execute(
        """INSERT INTO deal_rules (name, platform_id, scope, scope_ref, rule_type, params_json, promo_code,
                                   stackable, priority, starts_at, ends_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (rule.name, pid, rule.scope, rule.scope_ref, rule.rule_type, json.dumps(rule.params), rule.promo_code,
         int(rule.stackable), rule.priority, starts_at, ends_at),
    )
    conn.commit()
    return cur.lastrowid
