"""Flip tracker: purchases, photos, where items are listed, sales, and reports.

These rows are your bookkeeping records. Record actual numbers from receipts
and payouts. The CSV export is meant to hand to whoever does your taxes.
"""

from __future__ import annotations

import csv
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .fees import load_fee_schedule
from .ingest import platform_id
from .settings import photo_dir
from .timeutil import iso, now


def record_purchase(
    conn: sqlite3.Connection,
    *,
    price_cents: int,
    title: str | None = None,
    listing_id: int | None = None,
    platform_code: str | None = None,
    source_note: str | None = None,
    purchased_at: str | None = None,
    inbound_shipping_cents: int = 0,
    tax_paid_cents: int = 0,
    other_cost_cents: int = 0,
    size: str | None = None,
    notes: str | None = None,
) -> int:
    """Log a purchase. From a listing, it copies the item details and the app's prediction."""
    fields = dict(
        title=title, platform_id=platform_id(conn, platform_code) if platform_code else None,
        brand_id=None, item_type=None, size=size,
        predicted_sale_cents=None, predicted_profit_cents=None, flip_score=None,
    )
    if listing_id is not None:
        row = conn.execute(
            """SELECT l.*, e.expected_sale_cents, e.profit_cents, e.flip_score, e.inbound_cost_cents
               FROM listings l LEFT JOIN listing_evaluations e ON e.listing_id = l.id WHERE l.id = ?""",
            (listing_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"no listing {listing_id}")
        fields.update(
            title=title or row["title"], platform_id=fields["platform_id"] or row["platform_id"],
            brand_id=row["brand_id"], item_type=row["item_type"], size=size or row["size"],
            predicted_sale_cents=row["expected_sale_cents"], flip_score=row["flip_score"],
        )
        if row["profit_cents"] is not None and row["inbound_cost_cents"] is not None:
            # Re-base the prediction on what you actually paid, not the ask.
            actual_cost = price_cents + inbound_shipping_cents + tax_paid_cents + other_cost_cents
            fields["predicted_profit_cents"] = row["profit_cents"] + row["inbound_cost_cents"] - actual_cost
        conn.execute("UPDATE listings SET status = 'purchased' WHERE id = ?", (listing_id,))
    if not fields["title"]:
        raise ValueError("a purchase needs a title")
    cur = conn.execute(
        """INSERT INTO purchases (listing_id, platform_id, source_note, title, brand_id, item_type, size,
                                  purchased_at, price_cents, inbound_shipping_cents, tax_paid_cents,
                                  other_cost_cents, predicted_sale_cents, predicted_profit_cents, flip_score, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (listing_id, fields["platform_id"], source_note, fields["title"], fields["brand_id"], fields["item_type"],
         fields["size"], purchased_at or iso(now()), price_cents, inbound_shipping_cents, tax_paid_cents,
         other_cost_cents, fields["predicted_sale_cents"], fields["predicted_profit_cents"], fields["flip_score"], notes),
    )
    conn.commit()
    return cur.lastrowid


def add_photo(conn: sqlite3.Connection, purchase_id: int, src: str | Path, *, base_dir: Path | None = None,
              caption: str | None = None) -> int:
    """Copy a photo into the app's photo folder and link it to the purchase."""
    src = Path(src)
    base = base_dir or photo_dir()
    dest_dir = base / str(purchase_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{src.stem}-{n}{src.suffix}"
        n += 1
    shutil.copy2(src, dest)
    cur = conn.execute(
        "INSERT INTO purchase_photos (purchase_id, path, caption, taken_at) VALUES (?, ?, ?, ?)",
        (purchase_id, dest.relative_to(base).as_posix(), caption, iso(now())),  # "/" on every OS
    )
    conn.commit()
    return cur.lastrowid


def list_item(conn: sqlite3.Connection, purchase_id: int, platform_code: str, list_price_cents: int,
              *, url: str | None = None, listed_at: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO item_listings (purchase_id, platform_id, url, list_price_cents, listed_at) VALUES (?, ?, ?, ?, ?)",
        (purchase_id, platform_id(conn, platform_code), url, list_price_cents, listed_at or iso(now())),
    )
    conn.execute("UPDATE purchases SET status = 'listed' WHERE id = ? AND status IN ('in_transit', 'in_hand')",
                 (purchase_id,))
    conn.commit()
    return cur.lastrowid


def estimate_fees(conn: sqlite3.Connection, platform_code: str, sale_price_cents: int,
                  shipping_charged_cents: int = 0, buyer_tax_cents: int = 0, on: str | None = None) -> int:
    schedule = load_fee_schedule(conn, platform_code, on[:10] if on else None)
    return schedule.compute(sale_price_cents, shipping_charged_cents, buyer_tax_cents).total_cents


def record_sale(
    conn: sqlite3.Connection,
    purchase_id: int,
    *,
    platform_code: str | None,
    sale_price_cents: int,
    sold_at: str | None = None,
    shipping_charged_cents: int = 0,
    platform_fees_cents: int | None = None,
    shipping_label_cents: int = 0,
    supplies_cents: int = 0,
    marketplace_tax_cents: int = 0,
    self_collected_tax_cents: int = 0,
    notes: str | None = None,
) -> int:
    """Log a sale. Prefer the exact fee from your payout; if omitted, it's estimated from the fee table."""
    sold_at = sold_at or iso(now())
    if platform_fees_cents is None:
        platform_fees_cents = (
            estimate_fees(conn, platform_code, sale_price_cents, shipping_charged_cents, marketplace_tax_cents, sold_at)
            if platform_code else 0
        )
    pid = platform_id(conn, platform_code) if platform_code else None
    cur = conn.execute(
        """INSERT INTO sales (purchase_id, platform_id, sold_at, sale_price_cents, shipping_charged_cents,
                              platform_fees_cents, shipping_label_cents, supplies_cents, marketplace_tax_cents,
                              self_collected_tax_cents, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (purchase_id, pid, sold_at, sale_price_cents, shipping_charged_cents, platform_fees_cents,
         shipping_label_cents, supplies_cents, marketplace_tax_cents, self_collected_tax_cents, notes),
    )
    conn.execute("UPDATE purchases SET status = 'sold' WHERE id = ?", (purchase_id,))
    conn.execute("UPDATE item_listings SET ended_at = ? WHERE purchase_id = ? AND ended_at IS NULL", (sold_at, purchase_id))
    conn.commit()
    return cur.lastrowid


EXPORT_COLUMNS = [
    "purchase_id", "title", "bought_from", "purchased_at", "item_price", "inbound_shipping", "tax_paid",
    "other_costs", "cost_basis", "status", "sold_on", "sold_at", "sale_price", "shipping_charged",
    "platform_fees", "shipping_label", "supplies", "refund", "marketplace_collected_tax",
    "self_collected_tax", "net_profit", "days_held",
]


def _d(cents: int | None) -> str:
    return "" if cents is None else f"{cents / 100:.2f}"


def export_csv(conn: sqlite3.Connection, path: str | Path, *, year: int | None = None) -> int:
    """Write every purchase and its sale (if any). With a year: items bought or sold that year."""
    args: tuple = ()
    where = ""
    if year is not None:
        where = "WHERE substr(p.purchased_at, 1, 4) = ? OR substr(s.sold_at, 1, 4) = ?"
        args = (str(year), str(year))
    rows = conn.execute(
        f"""SELECT p.*, s.sold_at, s.sale_price_cents, s.shipping_charged_cents, s.platform_fees_cents,
                   s.shipping_label_cents, s.supplies_cents, s.refund_cents, s.marketplace_tax_cents,
                   s.self_collected_tax_cents, bp.name AS bought_from, sp.name AS sold_on,
                   v.cost_basis_cents, v.net_profit_cents, v.days_held
            FROM purchases p
            LEFT JOIN sales s ON s.purchase_id = p.id
            LEFT JOIN platforms bp ON bp.id = p.platform_id
            LEFT JOIN platforms sp ON sp.id = s.platform_id
            JOIN v_flip_pnl v ON v.purchase_id = p.id
            {where}
            ORDER BY p.purchased_at""",
        args,
    ).fetchall()
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(EXPORT_COLUMNS)
        for r in rows:
            w.writerow([
                r["id"], r["title"], r["bought_from"] or r["source_note"] or "", r["purchased_at"][:10],
                _d(r["price_cents"]), _d(r["inbound_shipping_cents"]), _d(r["tax_paid_cents"]),
                _d(r["other_cost_cents"]), _d(r["cost_basis_cents"]), r["status"], r["sold_on"] or "",
                (r["sold_at"] or "")[:10], _d(r["sale_price_cents"]), _d(r["shipping_charged_cents"]),
                _d(r["platform_fees_cents"]), _d(r["shipping_label_cents"]), _d(r["supplies_cents"]),
                _d(r["refund_cents"]), _d(r["marketplace_tax_cents"]), _d(r["self_collected_tax_cents"]),
                _d(r["net_profit_cents"]), "" if r["days_held"] is None else r["days_held"],
            ])
    return len(rows)


def monthly_totals(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM v_monthly_totals ORDER BY month DESC").fetchall()


@dataclass(frozen=True)
class Accuracy:
    count: int
    mean_error_cents: int | None        # actual - predicted; negative means the model is too optimistic
    mean_abs_error_cents: int | None
    within_10_dollars: float | None     # share of flips predicted within $10


def model_accuracy(conn: sqlite3.Connection) -> Accuracy:
    """How well predicted profit matched actual profit on sold flips."""
    rows = conn.execute(
        "SELECT predicted_profit_cents, net_profit_cents FROM v_flip_pnl "
        "WHERE net_profit_cents IS NOT NULL AND predicted_profit_cents IS NOT NULL"
    ).fetchall()
    if not rows:
        return Accuracy(0, None, None, None)
    errors = [r[1] - r[0] for r in rows]
    return Accuracy(
        count=len(errors),
        mean_error_cents=round(sum(errors) / len(errors)),
        mean_abs_error_cents=round(sum(abs(e) for e in errors) / len(errors)),
        within_10_dollars=sum(1 for e in errors if abs(e) <= 1000) / len(errors),
    )
