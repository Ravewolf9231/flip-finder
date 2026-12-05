import pytest

from flipfinder.deals import DealRule, Offer, load_rules, offers_for_listing, optimize_cart, quote_group, save_rule
from flipfinder.ingest import ingest_listings
from flipfinder.sources.base import SourceListing


def o(price, seller="anna", platform="ebay", ship=0, ext=None, title=None):
    return Offer(title or f"item {price}", seller, platform, price, ship, external_id=ext)


def total(offers, rules, **kw):
    return quote_group(offers, rules, **kw).total_cents


@pytest.mark.parametrize("rule,offers,expected", [
    (DealRule("20% off", "percent_off", {"percent_bps": 2000}), [o(5000)], 4000),
    (DealRule("20% off one", "percent_off", {"percent_bps": 2000}, scope="listing", scope_ref="x"),
     [o(5000, ext="x"), o(5000, ext="y")], 9000),
    (DealRule("$10 off", "amount_off", {"amount_cents": 1000}, scope="seller", scope_ref="ANNA"), [o(5000)], 4000),
    (DealRule("$10 off other", "amount_off", {"amount_cents": 1000}, scope="seller", scope_ref="bob"), [o(5000)], 5000),
    (DealRule("10% off 2+", "quantity_discount", {"min_qty": 2, "percent_bps": 1000}), [o(5000)], 5000),
    (DealRule("10% off 2+", "quantity_discount", {"min_qty": 2, "percent_bps": 1000}), [o(5000), o(5000)], 9000),
    (DealRule("$15 off $75", "spend_threshold", {"threshold_cents": 7500, "amount_cents": 1500}), [o(5000), o(2000)], 7000),
    (DealRule("$15 off $75", "spend_threshold", {"threshold_cents": 7500, "amount_cents": 1500}), [o(5000), o(2500)], 6000),
    (DealRule("3 for $40", "bundle_price", {"qty": 3, "price_cents": 4000}), [o(2000), o(1500), o(1000), o(500)], 4500),
    (DealRule("2nd 50% off", "bogo", {"buy_qty": 1, "get_qty": 1, "percent_bps": 5000}), [o(3000), o(2000), o(1000)], 5000),
    (DealRule("Free ship $50", "free_shipping_threshold", {"threshold_cents": 5000}), [o(5000, ship=800)], 5000),
    (DealRule("Free ship $50", "free_shipping_threshold", {"threshold_cents": 5000}), [o(4999, ship=800)], 5799),
    (DealRule("Posh only", "percent_off", {"percent_bps": 5000}, platform="poshmark"), [o(5000)], 5000),
])
def test_each_rule_type(rule, offers, expected):
    assert total(offers, [rule]) == expected


def test_non_stackable_picks_best_and_stackable_combine():
    pct = DealRule("15% code", "percent_off", {"percent_bps": 1500}, promo_code="SAVE15")
    amt = DealRule("$20 code", "amount_off", {"amount_cents": 2000}, promo_code="TWENTY")
    sale = DealRule("10% sale", "percent_off", {"percent_bps": 1000}, stackable=True, priority=1)
    q = quote_group([o(10000)], [pct, amt])
    assert q.total_cents == 8000 and q.codes == ["TWENTY"]
    q = quote_group([o(10000)], [pct, amt, sale])
    # sale first (priority 1): 9000, then the better code: 15% of 9000 = 1350 < 2000
    assert q.total_cents == 7000 and q.applied == ["10% sale", "$20 code"]


def test_shipping_combines_when_platform_ships_once():
    offers = [o(1000, ship=700), o(1000, ship=900)]
    assert total(offers, [], ships_once=True) == 2900
    assert total(offers, [], ships_once=False) == 3600


def test_optimizer_prefers_bundling_with_one_seller():
    bundle = DealRule("Anna: 20% off 2+", "quantity_discount", {"min_qty": 2, "percent_bps": 2000},
                      scope="seller", scope_ref="anna")
    jacket = [o(5000, "anna", ship=800, title="jacket"), o(4500, "bob", ship=800, title="jacket")]
    jeans = [o(3000, "anna", ship=800, title="jeans"), o(2800, "cara", ship=800, title="jeans")]
    plan = optimize_cart([jacket, jeans], [bundle], ships_once={"ebay": False})
    sellers = {g.seller for g in plan.groups}
    assert sellers == {"anna"}
    assert plan.total_cents == 8000 - 1600 + 1600
    assert plan.separate_total_cents == 5000 + 800 + 3000 + 800
    assert plan.savings_cents == 1600
    assert any("together saves $16.00" in n for n in plan.notes)


def test_optimizer_greedy_path_for_big_carts(monkeypatch):
    import flipfinder.deals as deals
    monkeypatch.setattr(deals, "MAX_EXHAUSTIVE", 1)
    wants = [[o(1000 + i, "a"), o(900 + i, "b")] for i in range(5)]
    plan = optimize_cart(wants, [])
    assert plan.total_cents == sum(900 + i for i in range(5))


def test_optimizer_rejects_empty_want():
    with pytest.raises(ValueError):
        optimize_cart([[]], [])


def test_rules_round_trip_through_db(conn):
    save_rule(conn, DealRule("Spring", "percent_off", {"percent_bps": 1000}, platform="ebay"), ends_at="2000-01-01")
    save_rule(conn, DealRule("Anna bundle", "bundle_price", {"qty": 2, "price_cents": 3000}, scope="seller",
                             scope_ref="anna", stackable=True))
    rules = load_rules(conn)
    assert [r.name for r in rules] == ["Anna bundle"]  # the expired one is filtered out
    assert rules[0].stackable and rules[0].params == {"qty": 2, "price_cents": 3000}
    with pytest.raises(ValueError, match="needs"):
        save_rule(conn, DealRule("bad", "bogo", {"buy_qty": 1}))


def test_offers_include_cross_platform_duplicates(conn):
    a = ingest_listings(conn, "ebay", [SourceListing("e1", "Patagonia Synchilla L", 4000, shipping_cents=800,
                                                     seller_name="anna")])[0]
    b = ingest_listings(conn, "mercari", [SourceListing("m1", "Patagonia Synchilla fleece L", 3800, seller_name="bob")])[0]
    conn.execute("UPDATE listings SET dup_group = ? WHERE id IN (?, ?)", (a, a, b))
    offers = offers_for_listing(conn, a)
    assert {(x.platform, x.price_cents) for x in offers} == {("ebay", 4000), ("mercari", 3800)}
    assert next(x for x in offers if x.platform == "mercari").shipping_cents > 0  # estimated
