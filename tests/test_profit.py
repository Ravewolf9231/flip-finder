from decimal import Decimal

import pytest

from flipfinder.fees import FeeSchedule, FeeScheduleError, FeeTier, percent_of
from flipfinder.profit import (
    FlipInputs,
    calculate_profit,
    conservative_sale_price,
    lower_quartile,
    max_buy_price,
    median,
)

EBAY = FeeSchedule("ebay", (
    FeeTier("commission", 1360, 0, 0, 750_000, applies_to_tax=True),
    FeeTier("commission", 235, 0, 750_000, None, applies_to_tax=True),
    FeeTier("per_order", 0, 30, 0, 1001),
    FeeTier("per_order", 0, 40, 1001, None),
))
POSHMARK = FeeSchedule("poshmark", (
    FeeTier("commission", 0, 295, 0, 1500, applies_to_shipping=False),
    FeeTier("commission", 2000, 0, 1500, None, applies_to_shipping=False),
))
FREE = FeeSchedule("local", (FeeTier("commission", verified=True),))


def test_percent_of_rounds_half_up():
    assert percent_of(1000, 1360) == 136
    assert percent_of(1, 5000) == 1      # 0.5 cent rounds up
    assert percent_of(3, 1000) == 0      # 0.3 cent rounds down


def test_ebay_fee_includes_shipping_and_tax():
    fees = EBAY.compute(8500, shipping_charged_cents=900, buyer_tax_cents=600)
    commission, per_order = fees.lines
    assert commission.base_cents == 10_000
    assert commission.amount_cents == 1360
    assert per_order.amount_cents == 40
    assert fees.total_cents == 1400


def test_poshmark_tiers_at_boundary():
    assert POSHMARK.compute(1499).total_cents == 295
    assert POSHMARK.compute(1500).total_cents == 300
    assert POSHMARK.compute(5000, shipping_charged_cents=999).total_cents == 1000


def test_tier_gap_and_overlap_are_errors():
    gap = FeeSchedule("x", (FeeTier("commission", 1000, 0, 0, 1000),))
    with pytest.raises(FeeScheduleError, match="no tier"):
        gap.compute(5000)
    overlap = FeeSchedule("x", (FeeTier("commission", 1000), FeeTier("commission", 500)))
    with pytest.raises(FeeScheduleError, match="overlapping"):
        overlap.compute(5000)
    with pytest.raises(FeeScheduleError):
        FeeSchedule("x", ()).compute(5000)


def test_full_profit_example():
    r = calculate_profit(
        FlipInputs(
            purchase_price_cents=2500,
            expected_sale_cents=8500,
            inbound_shipping_cents=800,
            purchase_tax_cents=150,
            shipping_charged_cents=900,
            outbound_label_cents=850,
            supplies_cents=50,
        ),
        EBAY,
    )
    # fees: 13.6% of 94.00 = 12.78 (12.784 rounds down) + 0.40 = 13.18
    assert r.fees_cents == 1318
    assert r.gross_revenue_cents == 9400
    assert r.selling_costs_cents == 2218
    assert r.net_proceeds_cents == 7182
    assert r.cost_basis_cents == 3450
    assert r.profit_cents == 3732
    assert r.roi_pct == Decimal("108.2")
    assert r.margin_pct == Decimal("39.7")
    assert any("not been verified" in w for w in r.warnings)


def test_loss_and_zero_basis():
    loss = calculate_profit(FlipInputs(purchase_price_cents=5000, expected_sale_cents=4000, outbound_label_cents=800), EBAY)
    assert loss.profit_cents < 0
    assert any("loses money" in w for w in loss.warnings)
    free = calculate_profit(FlipInputs(purchase_price_cents=0, expected_sale_cents=1000, outbound_label_cents=1), FREE)
    assert free.roi_pct is None
    assert free.profit_cents == 999
    assert free.warnings == ()


@pytest.mark.parametrize("bad", [-1, 1.5, True, "100"])
def test_inputs_must_be_non_negative_int_cents(bad):
    with pytest.raises(ValueError):
        FlipInputs(purchase_price_cents=bad, expected_sale_cents=1000)


def test_quartiles():
    prices = [7000, 8000, 8500, 9500, 11000]
    assert median(prices) == 8500
    assert lower_quartile(prices) == 8000
    assert conservative_sale_price([9500, 7000, 11000, 8000, 8500]) == 8000
    assert lower_quartile([1000, 2000]) == 1250
    assert lower_quartile([1000, 1001]) == 1000   # 1000.25 rounds down
    assert lower_quartile([4200]) == 4200
    with pytest.raises(ValueError):
        lower_quartile([])


@pytest.mark.parametrize("min_profit,min_roi,tax_bps", [(2000, 0, 0), (0, 5000, 0), (2000, 5000, 600), (0, 0, 600)])
def test_max_buy_price_is_the_exact_limit(min_profit, min_roi, tax_bps):
    common = dict(shipping_charged_cents=900, outbound_label_cents=850, supplies_cents=50)
    limit = max_buy_price(EBAY, 8500, min_profit_cents=min_profit, min_roi_bps=min_roi,
                          inbound_shipping_cents=800, purchase_tax_bps=tax_bps, **common)

    def result(price):
        return calculate_profit(FlipInputs(
            purchase_price_cents=price, expected_sale_cents=8500, inbound_shipping_cents=800,
            purchase_tax_cents=percent_of(price, tax_bps), **common), EBAY)

    def meets(r):
        return r.profit_cents >= min_profit and r.profit_cents * 10_000 >= min_roi * r.cost_basis_cents

    assert meets(result(limit))
    assert not meets(result(limit + 1))


def test_max_buy_price_none_when_nothing_works():
    assert max_buy_price(EBAY, 1000, min_profit_cents=5000, outbound_label_cents=800) is None
