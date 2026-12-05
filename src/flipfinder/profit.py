"""Profit calculator.

All money is integer cents. The expected sale price should be conservative:
use `conservative_sale_price(comps)`, the lower quartile of recent sold prices,
not the median.

Definitions
    gross revenue  = sale price + shipping the buyer pays you
    selling costs  = platform fees + outbound shipping label + supplies
    net proceeds   = gross revenue - selling costs
    cost basis     = purchase price + inbound shipping + tax you paid + other costs
    profit         = net proceeds - cost basis
    ROI %          = profit / cost basis
    margin %       = profit / gross revenue

Tax the buyer pays is not your revenue. It only matters here because some
platforms charge their percentage on a total that includes it.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable

from .fees import FeeBreakdown, FeeSchedule, percent_of


@dataclass(frozen=True)
class FlipInputs:
    purchase_price_cents: int
    expected_sale_cents: int
    inbound_shipping_cents: int = 0   # shipping you pay to get the item
    purchase_tax_cents: int = 0       # sales tax you pay when buying
    other_cost_cents: int = 0         # cleaning, repairs
    shipping_charged_cents: int = 0   # what the buyer pays you for shipping
    outbound_label_cents: int = 0     # the label you buy to ship it
    supplies_cents: int = 0           # poly mailer, tape
    buyer_tax_cents: int = 0          # sales tax on the buyer's order (affects some fees)

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{f.name} must be a non-negative integer number of cents, got {value!r}")


@dataclass(frozen=True)
class ProfitResult:
    gross_revenue_cents: int
    fees: FeeBreakdown
    selling_costs_cents: int
    net_proceeds_cents: int
    cost_basis_cents: int
    profit_cents: int
    roi_pct: Decimal | None      # None when cost basis is zero (free item)
    margin_pct: Decimal | None   # None when revenue is zero
    warnings: tuple[str, ...]

    @property
    def fees_cents(self) -> int:
        return self.fees.total_cents


def _pct(numerator: int, denominator: int) -> Decimal | None:
    if denominator == 0:
        return None
    return (Decimal(numerator) * 100 / Decimal(denominator)).quantize(Decimal("0.1"), ROUND_HALF_UP)


def net_proceeds(
    schedule: FeeSchedule,
    sale_price_cents: int,
    shipping_charged_cents: int = 0,
    outbound_label_cents: int = 0,
    supplies_cents: int = 0,
    buyer_tax_cents: int = 0,
) -> tuple[int, FeeBreakdown]:
    """What lands in your account after fees, label, and supplies, and the fee breakdown."""
    fees = schedule.compute(sale_price_cents, shipping_charged_cents, buyer_tax_cents)
    gross = sale_price_cents + shipping_charged_cents
    return gross - fees.total_cents - outbound_label_cents - supplies_cents, fees


def calculate_profit(inputs: FlipInputs, schedule: FeeSchedule) -> ProfitResult:
    net, fees = net_proceeds(
        schedule,
        inputs.expected_sale_cents,
        inputs.shipping_charged_cents,
        inputs.outbound_label_cents,
        inputs.supplies_cents,
        inputs.buyer_tax_cents,
    )
    gross = inputs.expected_sale_cents + inputs.shipping_charged_cents
    cost_basis = (
        inputs.purchase_price_cents
        + inputs.inbound_shipping_cents
        + inputs.purchase_tax_cents
        + inputs.other_cost_cents
    )
    profit = net - cost_basis

    warnings = []
    if not fees.all_verified:
        warnings.append(f"{schedule.platform} fee rates have not been verified; check them on the platform's fee page.")
    if inputs.shipping_charged_cents == 0 and inputs.outbound_label_cents == 0:
        warnings.append("No shipping entered. Confirm the platform covers the label or enter shipping costs.")
    if profit < 0:
        warnings.append("This flip loses money at the expected sale price.")

    return ProfitResult(
        gross_revenue_cents=gross,
        fees=fees,
        selling_costs_cents=fees.total_cents + inputs.outbound_label_cents + inputs.supplies_cents,
        net_proceeds_cents=net,
        cost_basis_cents=cost_basis,
        profit_cents=profit,
        roi_pct=_pct(profit, cost_basis),
        margin_pct=_pct(profit, gross),
        warnings=tuple(warnings),
    )


def max_buy_price(
    schedule: FeeSchedule,
    expected_sale_cents: int,
    *,
    min_profit_cents: int = 0,
    min_roi_bps: int = 0,
    shipping_charged_cents: int = 0,
    outbound_label_cents: int = 0,
    supplies_cents: int = 0,
    buyer_tax_cents: int = 0,
    inbound_shipping_cents: int = 0,
    purchase_tax_bps: int = 0,
    other_cost_cents: int = 0,
) -> int | None:
    """Highest item price that still meets both the profit and ROI targets.

    Returns None if no price works, even free. `purchase_tax_bps` is the sales
    tax rate you pay on the item price (0 if you buy for resale tax-exempt).
    """
    net, _ = net_proceeds(
        schedule, expected_sale_cents, shipping_charged_cents,
        outbound_label_cents, supplies_cents, buyer_tax_cents,
    )
    # profit >= min_profit         =>  basis <= net - min_profit
    # profit >= roi * basis        =>  basis <= net / (1 + roi)
    max_basis = min(net - min_profit_cents, (net * 10_000) // (10_000 + min_roi_bps))

    def basis(price: int) -> int:
        return price + inbound_shipping_cents + other_cost_cents + percent_of(price, purchase_tax_bps)

    if basis(0) > max_basis:
        return None
    # Closed-form estimate, then correct for tax rounding.
    price = max(0, ((max_basis - inbound_shipping_cents - other_cost_cents) * 10_000) // (10_000 + purchase_tax_bps))
    while price > 0 and basis(price) > max_basis:
        price -= 1
    while basis(price + 1) <= max_basis:
        price += 1
    return price


# ---------------------------------------------------------------------------
# Comp statistics used to pick the expected sale price
# ---------------------------------------------------------------------------

def _quantile(sorted_cents: list[int], q_num: int, q_den: int) -> int:
    """Linear-interpolated quantile (same as numpy's default), rounded half up to the cent."""
    if not sorted_cents:
        raise ValueError("need at least one sold price")
    n = len(sorted_cents)
    lo, rem = divmod((n - 1) * q_num, q_den)
    if rem == 0:
        return sorted_cents[lo]
    scaled = sorted_cents[lo] * q_den + (sorted_cents[lo + 1] - sorted_cents[lo]) * rem
    return (2 * scaled + q_den) // (2 * q_den)


def lower_quartile(sold_prices_cents: Iterable[int]) -> int:
    return _quantile(sorted(sold_prices_cents), 1, 4)


def median(sold_prices_cents: Iterable[int]) -> int:
    return _quantile(sorted(sold_prices_cents), 1, 2)


def conservative_sale_price(sold_prices_cents: Iterable[int]) -> int:
    """The price to plan around: the lower quartile of recent sold comps."""
    return lower_quartile(sold_prices_cents)
