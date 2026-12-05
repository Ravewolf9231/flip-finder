"""The interface every marketplace adapter implements."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class SourceError(RuntimeError):
    """A marketplace request failed. The message is safe to show the user."""


@dataclass
class SearchFilters:
    min_price_cents: int | None = None
    max_price_cents: int | None = None
    buy_it_now_only: bool = True
    limit: int = 100


@dataclass
class SourceListing:
    """One listing, normalized. Money in cents; condition uses the schema's values."""

    external_id: str
    title: str
    price_cents: int
    url: str | None = None
    shipping_cents: int | None = None        # None = unknown or calculated at checkout
    currency: str = "USD"
    seller_name: str | None = None
    seller_feedback_count: int | None = None
    seller_rating_bps: int | None = None
    condition: str | None = None
    brand: str | None = None                 # when the source gives a brand field
    size: str | None = None
    location: str | None = None
    local_pickup: bool = False
    image_url: str | None = None
    has_tag_photo: bool | None = None
    raw: dict[str, Any] | None = field(default=None, repr=False)


@dataclass
class SoldItem:
    """A confirmed sale, used as a comp."""

    external_id: str | None
    title: str
    sold_price_cents: int
    sold_at: str
    shipping_cents: int | None = None
    listed_at: str | None = None
    condition: str | None = None


class SourceAdapter(Protocol):
    platform: str

    def search(self, query: str, filters: SearchFilters) -> list[SourceListing]: ...
