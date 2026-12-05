"""Turn a listing title into brand, model, item type, size, and condition.

    "Carhartt WIP Detroit Jacket size L"  ->  brand Carhartt WIP, model Detroit,
                                              type jacket, size L

Known brands come from the brand dictionary in the database (with aliases and a
little fuzzy matching for typos). Unknown brands go through the same path: they
just have no brand id, so comps and velocity group by item type plus title words.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from dataclasses import dataclass, field

ITEM_TYPES: dict[str, tuple[str, ...]] = {
    "jacket": ("jacket", "parka", "anorak", "windbreaker", "bomber", "shell", "chore coat", "trucker"),
    "coat": ("coat", "overcoat", "peacoat", "trench"),
    "hoodie": ("hoodie", "hooded sweatshirt", "hoody"),
    "sweatshirt": ("sweatshirt", "crewneck", "crew neck"),
    "sweater": ("sweater", "cardigan", "knit", "jumper"),
    "fleece": ("fleece", "pullover fleece", "quarter zip", "1/4 zip"),
    "vest": ("vest", "gilet"),
    "shirt": ("shirt", "button up", "button down", "flannel", "oxford"),
    "polo": ("polo shirt",),
    "tshirt": ("t shirt", "tshirt", "tee", "graphic tee"),
    "jeans": ("jeans", "jean"),
    "pants": ("pants", "trousers", "chinos", "cargos", "joggers", "overalls", "bibs"),
    "shorts": ("shorts", "baggies"),
    "dress": ("dress",),
    "skirt": ("skirt",),
    "sneakers": ("sneakers", "sneaker", "trainers", "running shoes", "dunk", "air max", "air force 1"),
    "boots": ("boots", "boot"),
    "shoes": ("shoes", "loafers", "oxfords", "clogs", "mules"),
    "sandals": ("sandals", "slides"),
    "bag": ("bag", "backpack", "tote", "purse", "handbag", "crossbody", "duffel", "wallet"),
    "hat": ("hat", "cap", "beanie", "snapback"),
    "belt": ("belt",),
    "scarf": ("scarf",),
}

CONDITIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Checked in order; the first match wins.
    ("poor", ("for parts", "as is", "damaged", "heavily worn")),
    ("fair", ("fair condition", "flaws", "flawed", "stain", "stains", "stained", "holes", "hole", "rips", "needs repair")),
    ("new_with_tags", ("nwt", "new with tags", "new with tag", "bnwt", "deadstock", "ds")),
    ("new", ("nwot", "new without tags", "brand new", "bnib", "new in box", "nib", "new")),
    ("like_new", ("euc", "excellent", "like new", "mint", "worn once", "lnwot")),
    ("good", ("vguc", "guc", "good condition", "gently used", "pre owned", "preowned", "used")),
)

_LETTER_SIZES = {
    "xxs": "XXS", "xs": "XS", "s": "S", "m": "M", "l": "L", "xl": "XL", "xxl": "XXL", "xxxl": "XXXL",
    "2xl": "XXL", "3xl": "XXXL", "4xl": "4XL", "5xl": "5XL",
    "small": "S", "medium": "M", "med": "M", "large": "L", "lg": "L",
    "x large": "XL", "xlarge": "XL", "extra large": "XL", "xx large": "XXL", "xxlarge": "XXL",
}
_LETTER = r"(?:xxs|xs|xxxl|xxl|xl|[2-5]xl|s|m|l|small|medium|med|large|lg|x\s?large|extra large|xx\s?large)"
_SIZE_PATTERNS = (
    # "W32 L30" / "32x30" / "32 x 30"
    (re.compile(r"\bw\s?(2[4-9]|3\d|4[0-8])\s*l\s?(2[6-9]|3[0-6])\b"), lambda m: f"{m[1]}x{m[2]}"),
    (re.compile(r"\b(2[4-9]|3\d|4[0-8])\s*[x/]\s*(2[6-9]|3[0-6])\b"), lambda m: f"{m[1]}x{m[2]}"),
    # "size L", "sz 10.5", "size: XL", "mens large"
    (re.compile(rf"\b(?:size|sz|tag size|tagged)\s*[:#-]?\s*({_LETTER}|\d{{1,2}}(?:\.5)?)\b"), lambda m: _norm_size(m[1])),
    (re.compile(rf"\b(?:mens|men s|womens|women s|youth|boys|girls)\s+({_LETTER})\b"), lambda m: _norm_size(m[1])),
    # Multi-letter sizes are unambiguous anywhere: "XL", "2XL"
    (re.compile(r"\b(xxs|xs|xxxl|xxl|xl|[2-5]xl)\b"), lambda m: _norm_size(m[1])),
    # Spelled-out sizes are clear anywhere in a clothing title
    (re.compile(r"\b(small|medium|large|x\s?large|extra large|xx\s?large)\b"), lambda m: _norm_size(m[1])),
    # A lone S/M/L at the very end of the title
    (re.compile(rf"\b({_LETTER})\s*$"), lambda m: _norm_size(m[1])),
)

# Words that describe size rather than the item: XL, 2xl, w32, l30, 32x30, large
_SIZE_TOKEN = re.compile(r"(?:xxs|xs|xxxl|xxl|xl|[2-5]xl|small|medium|med|large|lg|xlarge|xxlarge|[wl]\d\d|\d\dx\d\d)")

STOPWORDS = frozenset(
    """a an and the with for of in on by to from mens men s womens women youth boys girls unisex
    size sz tag tagged nwt nwot euc vguc guc new used vintage vtg rare authentic genuine
    excellent good great condition preowned pre owned brand free shipping fast ship lot""".split()
)


def normalize(text: str) -> str:
    """Lowercase, drop apostrophes, turn other punctuation into spaces."""
    text = text.lower().replace("'", "").replace("’", "").replace("`", "")
    text = re.sub(r"[^a-z0-9./]+", " ", text)
    text = re.sub(r"(?<![0-9])[./]|[./](?![0-9])", " ", text)  # keep 10.5 and 1/4, drop other dots/slashes
    return re.sub(r"\s+", " ", text).strip()


def _norm_size(raw: str) -> str:
    key = re.sub(r"\s+", " ", raw.strip().lower())
    if key in _LETTER_SIZES:
        return _LETTER_SIZES[key]
    return key.upper()


def slug(text: str) -> str:
    return normalize(text).replace(" ", "-")


@dataclass(frozen=True)
class ParsedTitle:
    brand_id: int | None
    brand: str | None
    model: str | None
    item_type: str | None
    size: str | None
    condition: str | None
    tokens: tuple[str, ...] = field(default=())  # distinctive leftover words

    @property
    def model_key(self) -> str:
        """Grouping key for velocity and comps: brand + model when known, else brand + type."""
        brand = slug(self.brand) if self.brand else "unknown"
        if self.model:
            return f"{brand}:{slug(self.model)}"
        return f"{brand}:{self.item_type or 'item'}"


class TitleParser:
    """Holds the brand dictionary in memory. Build one per batch, not per title."""

    def __init__(self, brands: dict[str, tuple[int, str]], models: dict[int, list[tuple[str, tuple[str, ...]]]]):
        # alias (normalized) -> (brand_id, brand name)
        self.brands = {normalize(alias): value for alias, value in brands.items()}
        self.models = models
        self._max_alias_words = max((len(a.split()) for a in self.brands), default=1)
        self._fuzzy_pool = [a for a in self.brands if len(a) >= 5 and " " not in a]
        self._noise_words = STOPWORDS | {
            w for phrases in ITEM_TYPES.values() for p in phrases for w in normalize(p).split()
        } | {w for _, phrases in CONDITIONS for p in phrases for w in p.split()}
        self._type_phrases = sorted(
            ((normalize(p), t) for t, phrases in ITEM_TYPES.items() for p in phrases),
            key=lambda pt: -len(pt[0]),
        )

    @classmethod
    def from_db(cls, conn: sqlite3.Connection) -> "TitleParser":
        brands = {
            r[0]: (r[1], r[2])
            for r in conn.execute("SELECT a.alias, b.id, b.name FROM brand_aliases a JOIN brands b ON b.id = a.brand_id")
        }
        for r in conn.execute("SELECT id, name FROM brands"):
            brands.setdefault(r[1], (r[0], r[1]))
        models: dict[int, list[tuple[str, tuple[str, ...]]]] = {}
        for r in conn.execute("SELECT brand_id, name, aliases FROM brand_models"):
            aliases = tuple(normalize(a) for a in r[2].split("|") if a.strip())
            models.setdefault(r[0], []).append((r[1], aliases))
        return cls(brands, models)

    def parse(self, title: str, *, brand_hint: str | None = None) -> ParsedTitle:
        text = normalize(title)
        words = text.split()
        used = [False] * len(words)

        brand_id, brand = self._find_brand(words, used, brand_hint)
        model = self._find_model(text, brand_id)
        item_type = self._find_type(text)
        size = self._find_size(text)
        condition = self._find_condition(text)

        tokens = tuple(
            dict.fromkeys(
                w for w, u in zip(words, used)
                if not u and len(w) > 1 and w not in self._noise_words and not _SIZE_TOKEN.fullmatch(w)
            )
        )
        return ParsedTitle(brand_id, brand, model, item_type, size, condition, tokens)

    def _find_brand(self, words: list[str], used: list[bool], hint: str | None) -> tuple[int | None, str | None]:
        if hint and normalize(hint) in self.brands:
            bid, name = self.brands[normalize(hint)]
            hint_words = normalize(hint).split()
            for i in range(len(words) - len(hint_words) + 1):
                if words[i:i + len(hint_words)] == hint_words:
                    used[i:i + len(hint_words)] = [True] * len(hint_words)
            return bid, name
        # Longest alias first, then earliest position.
        for n in range(min(self._max_alias_words, len(words)), 0, -1):
            for i in range(len(words) - n + 1):
                phrase = " ".join(words[i:i + n])
                if phrase in self.brands:
                    used[i:i + n] = [True] * n
                    return self.brands[phrase]
        # Typos: "carhart", "patagona". Only for longer words, to avoid false hits.
        for i, w in enumerate(words):
            if len(w) >= 5:
                close = difflib.get_close_matches(w, self._fuzzy_pool, n=1, cutoff=0.86)
                if close:
                    used[i] = True
                    return self.brands[close[0]]
        if hint:
            return None, hint.strip()
        return None, None

    def _find_model(self, text: str, brand_id: int | None) -> str | None:
        if brand_id is None:
            return None
        padded = f" {text} "
        for name, aliases in self.models.get(brand_id, ()):
            if any(f" {a} " in padded for a in aliases):
                return name
        return None

    def _find_type(self, text: str) -> str | None:
        # The head noun usually comes last ("fleece jacket" is a jacket), so take
        # the match that ends latest; ties go to the longer phrase.
        padded = f" {text} "
        best: tuple[int, int, str] | None = None
        for phrase, item_type in self._type_phrases:
            for m in re.finditer(rf"(?<= ){re.escape(phrase)}(?= )", padded):
                cand = (m.end(), len(phrase), item_type)
                if best is None or cand[:2] > best[:2]:
                    best = cand
        return best[2] if best else None

    @staticmethod
    def _find_size(text: str) -> str | None:
        for pattern, fmt in _SIZE_PATTERNS:
            m = pattern.search(text)
            if m:
                return fmt(m)
        return None

    @staticmethod
    def _find_condition(text: str) -> str | None:
        padded = f" {text} "
        for condition, phrases in CONDITIONS:
            if any(f" {p} " in padded for p in phrases):
                return condition
        return None


def token_similarity(a: tuple[str, ...] | list[str] | set[str], b: tuple[str, ...] | list[str] | set[str]) -> float:
    """Jaccard overlap of two token sets, 0..1."""
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)
