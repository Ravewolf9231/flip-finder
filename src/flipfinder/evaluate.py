"""Score listings: comps -> expected price -> profit -> risk flags -> flip score."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from . import settings
from .comps import CompStats, comp_stats
from .fees import load_fee_schedule, percent_of
from .matching import ParsedTitle, TitleParser
from .profit import FlipInputs, ProfitResult, calculate_profit
from .scoring import Flag, flip_score, risk_flags
from .shipping import estimate_label
from .timeutil import iso, now


@dataclass(frozen=True)
class Evaluation:
    listing_id: int
    parsed: ParsedTitle
    stats: CompStats
    inbound_cost_cents: int
    profit: ProfitResult | None
    roi_bps: int | None
    flags: tuple[Flag, ...]
    score: int
    warnings: tuple[str, ...]


class Evaluator:
    """Loads settings, fees and the brand dictionary once, then scores many listings."""

    def __init__(self, conn: sqlite3.Connection, sell_platform: str | None = None):
        self.conn = conn
        self.parser = TitleParser.from_db(conn)
        self.sell_platform = sell_platform or settings.get(conn, "sell.platform", "ebay")
        self.schedule = load_fee_schedule(conn, self.sell_platform)
        plat = conn.execute("SELECT buyer_pays_label FROM platforms WHERE code = ?", (self.sell_platform,)).fetchone()
        self.buyer_pays_label = bool(plat and plat[0])
        self.charge_shipping = settings.get_int(conn, "sell.charge_shipping", 1) == 1
        self.purchase_tax_bps = settings.get_int(conn, "tax.purchase_rate_bps", 0)
        self.buyer_tax_bps = settings.get_int(conn, "sell.buyer_tax_bps", 700)
        self.supplies = settings.get_int(conn, "profit.default_supplies_cents", 50)
        self.lookback = settings.get_int(conn, "comps.lookback_days", 90)
        self._brand_names = dict(conn.execute("SELECT id, name FROM brands").fetchall())

    def parse_row(self, row: sqlite3.Row) -> ParsedTitle:
        hint = self._brand_names.get(row["brand_id"]) if row["brand_id"] else None
        parsed = self.parser.parse(row["title"], brand_hint=hint)
        if row["size"] and not parsed.size:
            parsed = ParsedTitle(parsed.brand_id, parsed.brand, parsed.model, parsed.item_type,
                                 row["size"], parsed.condition, parsed.tokens)
        return parsed

    def evaluate(self, row: sqlite3.Row) -> Evaluation:
        parsed = self.parse_row(row)
        stats = comp_stats(self.conn, parsed, lookback_days=self.lookback, exclude_listing_id=row["id"])

        price = row["price_cents"]
        shipping_known = row["shipping_cents"] is not None or bool(row["local_pickup"])
        if row["local_pickup"] and row["shipping_cents"] is None:
            inbound_ship = 0
        elif row["shipping_cents"] is not None:
            inbound_ship = row["shipping_cents"]
        else:
            inbound_ship = estimate_label(self.conn, parsed.item_type)
        purchase_tax = percent_of(price, self.purchase_tax_bps)
        inbound_cost = price + inbound_ship + purchase_tax

        profit = None
        roi_bps = None
        warnings: list[str] = []
        sale = stats.expected_sale_cents
        if sale is not None:
            label = 0 if self.buyer_pays_label else estimate_label(self.conn, parsed.item_type)
            charged = label if (self.charge_shipping and not self.buyer_pays_label) else 0
            profit = calculate_profit(
                FlipInputs(
                    purchase_price_cents=price,
                    expected_sale_cents=sale,
                    inbound_shipping_cents=inbound_ship,
                    purchase_tax_cents=purchase_tax,
                    shipping_charged_cents=charged,
                    outbound_label_cents=label,
                    supplies_cents=self.supplies,
                    buyer_tax_cents=percent_of(sale + charged, self.buyer_tax_bps),
                ),
                self.schedule,
            )
            roi_bps = (profit.profit_cents * 10_000 // profit.cost_basis_cents) if profit.cost_basis_cents else None
            warnings += [w for w in profit.warnings if not w.startswith("No shipping entered")]
        else:
            warnings.append("No comps yet, so no expected sale price. Add sold comps for this item.")

        flags = risk_flags(
            title=row["title"],
            price_cents=price,
            stats=stats,
            seller_feedback_count=row["seller_feedback_count"],
            seller_rating_bps=row["seller_rating_bps"],
            has_tag_photo=None if row["has_tag_photo"] is None else bool(row["has_tag_photo"]),
            shipping_known=shipping_known,
        )
        score = flip_score(
            profit_cents=profit.profit_cents if profit else None,
            roi_bps=roi_bps,
            stats=stats,
            local_pickup=bool(row["local_pickup"]),
            flags=flags,
        )
        return Evaluation(row["id"], parsed, stats, inbound_cost, profit, roi_bps, tuple(flags), score, tuple(warnings))

    def store(self, ev: Evaluation) -> None:
        s = ev.stats
        self.conn.execute(
            """
            INSERT INTO listing_evaluations
                (listing_id, evaluated_at, sell_platform, expected_sale_cents, median_cents, comp_count,
                 confidence_bps, days_to_sell, sell_through_bps, inbound_cost_cents, profit_cents, roi_bps,
                 flip_score, flags_json, warnings_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(listing_id) DO UPDATE SET
                evaluated_at = excluded.evaluated_at, sell_platform = excluded.sell_platform,
                expected_sale_cents = excluded.expected_sale_cents, median_cents = excluded.median_cents,
                comp_count = excluded.comp_count, confidence_bps = excluded.confidence_bps,
                days_to_sell = excluded.days_to_sell, sell_through_bps = excluded.sell_through_bps,
                inbound_cost_cents = excluded.inbound_cost_cents, profit_cents = excluded.profit_cents,
                roi_bps = excluded.roi_bps, flip_score = excluded.flip_score,
                flags_json = excluded.flags_json, warnings_json = excluded.warnings_json
            """,
            (
                ev.listing_id, iso(now()), self.sell_platform, s.expected_sale_cents, s.median_cents, s.count,
                int(round(s.confidence * 10_000)), s.avg_days_to_sell,
                None if s.sell_through is None else int(round(s.sell_through * 10_000)),
                ev.inbound_cost_cents, ev.profit.profit_cents if ev.profit else None, ev.roi_bps, ev.score,
                json.dumps([{"code": f.code, "label": f.label, "penalty": f.penalty} for f in ev.flags]),
                json.dumps(list(ev.warnings)),
            ),
        )

    def evaluate_all(self, listing_ids: list[int] | None = None) -> int:
        """Rescore active listings (or just the given ones). Returns how many were scored."""
        if listing_ids is None:
            rows = self.conn.execute("SELECT * FROM listings WHERE status = 'active'").fetchall()
        else:
            if not listing_ids:
                return 0
            marks = ",".join("?" * len(listing_ids))
            rows = self.conn.execute(f"SELECT * FROM listings WHERE id IN ({marks})", listing_ids).fetchall()
        for row in rows:
            self.store(self.evaluate(row))
        self.conn.commit()
        return len(rows)
