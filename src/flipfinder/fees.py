"""Platform fee schedules.

A schedule is a set of tiers. For each fee kind (commission, payment processing,
per-order), exactly one tier must match the item's sale price. The fee for that
kind is percent of its base plus a fixed amount; the platform's total fee is the
sum across kinds.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

FEE_KINDS = ("commission", "payment_processing", "per_order")


class FeeScheduleError(ValueError):
    """The fee table can't produce a fee for this sale."""


def percent_of(base_cents: int, bps: int) -> int:
    """`bps` basis points of `base_cents`, rounded half up to the cent."""
    if base_cents < 0 or bps < 0:
        raise ValueError("percent_of expects non-negative inputs")
    return (base_cents * bps + 5_000) // 10_000


@dataclass(frozen=True)
class FeeTier:
    kind: str
    percent_bps: int = 0
    fixed_cents: int = 0
    min_price_cents: int = 0
    max_price_cents: int | None = None  # exclusive; None = no cap
    applies_to_shipping: bool = True
    applies_to_tax: bool = False
    verified: bool = False

    def __post_init__(self) -> None:
        if self.kind not in FEE_KINDS:
            raise ValueError(f"unknown fee kind {self.kind!r}")

    def matches(self, sale_price_cents: int) -> bool:
        if sale_price_cents < self.min_price_cents:
            return False
        return self.max_price_cents is None or sale_price_cents < self.max_price_cents


@dataclass(frozen=True)
class FeeLine:
    kind: str
    base_cents: int
    amount_cents: int
    verified: bool


@dataclass(frozen=True)
class FeeBreakdown:
    lines: tuple[FeeLine, ...]

    @property
    def total_cents(self) -> int:
        return sum(line.amount_cents for line in self.lines)

    @property
    def all_verified(self) -> bool:
        return all(line.verified for line in self.lines)


@dataclass(frozen=True)
class FeeSchedule:
    platform: str
    tiers: tuple[FeeTier, ...]

    def compute(
        self,
        sale_price_cents: int,
        shipping_charged_cents: int = 0,
        buyer_tax_cents: int = 0,
    ) -> FeeBreakdown:
        if not self.tiers:
            raise FeeScheduleError(f"No fee rates on file for {self.platform}. Add them before estimating profit.")
        lines = []
        for kind in FEE_KINDS:
            of_kind = [t for t in self.tiers if t.kind == kind]
            if not of_kind:
                continue
            matching = [t for t in of_kind if t.matches(sale_price_cents)]
            if len(matching) != 1:
                problem = "no tier covers" if not matching else "overlapping tiers cover"
                raise FeeScheduleError(
                    f"{self.platform} {kind}: {problem} a sale price of {sale_price_cents} cents. Fix the fee table."
                )
            tier = matching[0]
            base = sale_price_cents
            if tier.applies_to_shipping:
                base += shipping_charged_cents
            if tier.applies_to_tax:
                base += buyer_tax_cents
            amount = percent_of(base, tier.percent_bps) + tier.fixed_cents
            lines.append(FeeLine(kind, base, amount, tier.verified))
        return FeeBreakdown(tuple(lines))


def load_fee_schedule(
    conn: sqlite3.Connection, platform_code: str, on: date | str | None = None
) -> FeeSchedule:
    """Fee tiers for a platform in effect on a date (default: today)."""
    on_str = (on or date.today()).isoformat() if not isinstance(on, str) else on
    platform = conn.execute("SELECT id FROM platforms WHERE code = ?", (platform_code,)).fetchone()
    if platform is None:
        raise FeeScheduleError(f"Unknown platform {platform_code!r}.")
    rows = conn.execute(
        """
        SELECT fee_kind, percent_bps, fixed_cents, min_price_cents, max_price_cents,
               applies_to_shipping, applies_to_tax, verified_on
        FROM fee_schedules
        WHERE platform_id = ?
          AND effective_from <= ?
          AND (effective_to IS NULL OR effective_to > ?)
        ORDER BY fee_kind, min_price_cents
        """,
        (platform[0], on_str, on_str),
    ).fetchall()
    if not rows:
        raise FeeScheduleError(
            f"No fee rates on file for {platform_code} as of {on_str}. Add them before estimating profit."
        )
    tiers = tuple(
        FeeTier(
            kind=r[0],
            percent_bps=r[1],
            fixed_cents=r[2],
            min_price_cents=r[3],
            max_price_cents=r[4],
            applies_to_shipping=bool(r[5]),
            applies_to_tax=bool(r[6]),
            verified=r[7] is not None,
        )
        for r in rows
    )
    return FeeSchedule(platform_code, tiers)
