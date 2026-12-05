"""Optional AI listing review with Claude: an outside opinion on photos, title, description, and price.

Off unless you set it up. Each review is one paid API call (usually a few cents; more with
photos). Sign in once with `ant auth login` (Anthropic's command-line tool) or set
ANTHROPIC_API_KEY, or paste an API key in Settings, where it goes to Windows Credential Manager.

Server-side fallbacks are on: if the model declines a request, Anthropic's API re-runs it on
its recommended fallback model in the same call, instead of returning nothing.
"""

from __future__ import annotations

import base64
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import settings
from .coach import Review, _money
from .selling import CONDITION_LABELS, Draft

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_PHOTOS = 5
PHOTO_PX = 1568

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overall": {"type": "string", "description": "Two or three sentences: the honest overall opinion."},
        "attention_score": {"type": "integer", "description": "0-100: how well this listing will draw clicks."},
        "title_options": {"type": "array", "items": {"type": "string"},
                          "description": "Two or three better titles within the platform's limit."},
        "description": {"type": "string", "description": "An improved description, ready to paste."},
        "price_opinion": {"type": "string"},
        "photo_feedback": {"type": "array", "items": {"type": "string"},
                           "description": "Specific notes on the photos provided, cover photo first."},
        "attention_tips": {"type": "array", "items": {"type": "string"},
                           "description": "Concrete steps to get more views, likes, and offers."},
        "buyer_questions": {"type": "array", "items": {"type": "string"},
                            "description": "Questions a buyer would still have after reading the listing."},
    },
    "required": ["overall", "attention_score", "title_options", "description", "price_opinion",
                 "photo_feedback", "attention_tips", "buyer_questions"],
    "additionalProperties": False,
}

SYSTEM = """You review resale listings (mostly clothing and gear) for a small reseller before they post them on
eBay, Poshmark, Depop, Mercari, Grailed, Vinted, or locally. Give a frank, specific opinion that helps the
listing get found, clicked, and bought.

Rules:
- Ground price advice in the sold-comp numbers provided. If there are few or none, say so; never invent
  market statistics, sell-through rates, or percentages.
- Only suggest title words that are plausibly true of this item from its details and photos. Don't add
  colors, materials, or eras you can't see or weren't told.
- Respect the platform's title limit. Write descriptions in plain language: what it is, condition and any
  flaws, measurements, shipping. No hype words, no ALL CAPS, no emoji spam.
- When you rely on general reseller practice rather than the data given, say it's general practice.
- Comment on the actual photos when they're attached (lighting, background, framing, cover choice, missing
  angles like the tag or flaws)."""


class AIError(Exception):
    """Something went wrong talking to Claude; the message is safe to show the user."""


@dataclass(frozen=True)
class Opinion:
    overall: str
    attention_score: int
    title_options: list[str]
    description: str
    price_opinion: str
    photo_feedback: list[str]
    attention_tips: list[str]
    buyer_questions: list[str]
    served_by: str


def _client():
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover - it's a dependency
        raise AIError("The anthropic package isn't installed.") from e
    key = settings.get_anthropic_key()
    try:
        return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    except Exception as e:
        raise AIError("Claude isn't set up. Run `ant auth login` on this computer, set ANTHROPIC_API_KEY, or paste an "
                      f"API key in Settings → AI review. ({e})") from e


def _encode_photo(path: Path) -> dict[str, Any] | None:
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((PHOTO_PX, PHOTO_PX))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
    except Exception:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                       "data": base64.standard_b64encode(buf.getvalue()).decode("ascii")}}


def build_prompt(d: Draft, review: Review | None) -> str:
    lines = [f"Platform: {d.platform}" + (f" (title limit {d.rules.title_max} characters)" if d.rules.title_max else
                                         " (no separate title field)" if d.platform == "depop" else ""),
             f"Title: {d.title}", f"Price: {_money(d.price_cents)}", f"Offers accepted: {'yes' if d.accepts_offers else 'no'}",
             f"Shipping: {'free (seller pays)' if d.free_shipping else 'buyer pays'}"]
    for label, value in (("Brand", d.brand), ("Size", d.size), ("Color", d.color), ("Department", d.department),
                         ("Item type", d.item_type), ("Condition", CONDITION_LABELS.get(d.condition or ""))):
        if value:
            lines.append(f"{label}: {value}")
    if d.measurements:
        lines.append("Measurements: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in d.measurements.items()))
    lines += ["", "Description:", d.description or "(empty)", ""]
    if review is not None:
        m = review.market
        if review.bands:
            b = review.bands
            lines.append(f"Sold comps on file: {b.count} matching sales. 25th percentile {_money(b.quick_cents)}, "
                         f"median {_money(b.market_cents)}, 75th percentile {_money(b.stretch_cents)}.")
        else:
            lines.append(f"Sold comps on file: {len(m.comps)} (too few for a price range).")
        if m.stats.avg_days_to_sell is not None:
            lines.append(f"Average days from listing to sale in those comps: {m.stats.avg_days_to_sell:.0f}.")
        if review.keywords:
            lines.append("Words common in sold titles but missing here: "
                         + ", ".join(f"{k} ({s:.0%} of sales)" for k, s in review.keywords))
        sample = [r["title"] for r in m.comps[:8]]
        if sample:
            lines.append("Some sold titles: " + " | ".join(sample))
        if m.competitors:
            prices = [r["price_cents"] for r in m.competitors]
            lines.append(f"Active competing listings tracked: {len(prices)}, from {_money(min(prices))} to "
                         f"{_money(max(prices))}.")
        flagged = [f"{t.area}: {t.text}" for t in review.tips if t.level in ("fix", "improve")]
        if flagged:
            lines += ["", "The app's own checks flagged:"] + [f"- {x}" for x in flagged[:15]]
    lines += ["", "Review this listing."]
    return "\n".join(lines)


def get_opinion(d: Draft, review: Review | None, photo_paths: list[Path], *, client=None,
                effort: str = "medium") -> Opinion:
    """One Claude call: returns a structured opinion. Raises AIError with a readable message."""
    import anthropic

    client = client or _client()
    content: list[dict[str, Any]] = []
    for i, path in enumerate(photo_paths[:MAX_PHOTOS], 1):
        block = _encode_photo(path)
        if block:
            content += [{"type": "text", "text": "Cover photo:" if i == 1 else f"Photo {i}:"}, block]
    content.append({"type": "text", "text": build_prompt(d, review)})
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
            system=SYSTEM,
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError as e:
        raise AIError("Claude rejected the sign-in. Run `ant auth login` again or check the API key in Settings.") from e
    except anthropic.PermissionDeniedError as e:
        raise AIError(f"This API key can't use {MODEL}. Check your Anthropic Console account.") from e
    except anthropic.RateLimitError as e:
        raise AIError("Claude is rate-limiting this account. Wait a minute and try again.") from e
    except anthropic.BadRequestError as e:
        raise AIError(f"Claude couldn't take this request: {e.message}") from e
    except anthropic.APIStatusError as e:
        raise AIError(f"Claude returned an error ({e.status_code}). Try again shortly.") from e
    except anthropic.APIConnectionError as e:
        raise AIError("Couldn't reach Claude. Check your internet connection.") from e

    if response.stop_reason == "refusal":
        raise AIError("Claude declined to review this listing.")
    if response.stop_reason == "max_tokens":
        raise AIError("Claude's answer was cut off. Try again with fewer photos.")
    text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
    if not text:
        raise AIError("Claude returned no answer.")
    try:
        data = json.loads(text)
    except ValueError as e:
        raise AIError("Claude's answer wasn't in the expected format. Try again.") from e
    return Opinion(
        overall=data["overall"], attention_score=max(0, min(100, int(data["attention_score"]))),
        title_options=list(data["title_options"]), description=data["description"],
        price_opinion=data["price_opinion"], photo_feedback=list(data["photo_feedback"]),
        attention_tips=list(data["attention_tips"]), buyer_questions=list(data["buyer_questions"]),
        served_by=getattr(response, "model", MODEL),
    )


def is_configured() -> bool:
    """A quick local check (no network): a saved key, an environment key, or an `ant auth login` sign-in."""
    import os

    if settings.get_anthropic_key() or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    try:  # the SDK's own check for a sign-in profile; private, so tolerate it moving
        from anthropic.lib.credentials._constants import _has_auto_discoverable_credentials

        return bool(_has_auto_discoverable_credentials())
    except Exception:
        return False
