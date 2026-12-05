import pytest

from flipfinder.matching import TitleParser, normalize, token_similarity


@pytest.fixture
def parser(conn):
    return TitleParser.from_db(conn)


@pytest.mark.parametrize("title,brand,model,item_type,size,condition", [
    ("Carhartt WIP Detroit Jacket size L", "Carhartt WIP", "Detroit", "jacket", "L", None),
    ("Carhartt Detroit Jacket Blanket Lined Medium", "Carhartt", "Detroit", "jacket", "M", None),
    ("Vintage Levi's 501 Jeans W32 L30 USA", "Levi's", "501", "jeans", "32x30", None),
    ("Levis 505 jeans 34 x 32 EUC", "Levi's", "505", "jeans", "34x32", "like_new"),
    ("Patagonia Retro-X Fleece Jacket Mens XL EUC", "Patagonia", "Retro-X", "jacket", "XL", "like_new"),
    ("NWT Carhart Active Jacket J130 2XL", "Carhartt", "Active Jacket", "jacket", "XXL", "new_with_tags"),
    ("Nike Air Max 90 sz 10.5", "Nike", "Air Max", "sneakers", "10.5", None),
    ("Arcteryx Beta AR shell Large stain on sleeve", "Arc'teryx", "Beta", "jacket", "L", "fair"),
    ("The North Face Nuptse 700 puffer jacket womens S", "The North Face", "Nuptse", "jacket", "S", None),
    ("Unbranded wool chore coat medium", None, None, "jacket", "M", None),
    ("Patagucci Better Sweater 1/4 zip", "Patagonia", "Better Sweater", "fleece", None, None),
])
def test_parse(parser, title, brand, model, item_type, size, condition):
    p = parser.parse(title)
    assert (p.brand, p.model, p.item_type, p.size, p.condition) == (brand, model, item_type, size, condition)


def test_model_key_groups_same_item_across_wordings(parser):
    a = parser.parse("Carhartt Detroit Jacket Size L")
    b = parser.parse("vtg CARHART detroit blanket lined jkt")
    assert a.model_key == b.model_key == "carhartt:detroit"
    assert parser.parse("Carhartt hoodie L").model_key == "carhartt:hoodie"
    assert parser.parse("No-name hoodie").model_key == "unknown:hoodie"


def test_tokens_drop_noise(parser):
    p = parser.parse("NWT Mens Carhartt Detroit Jacket Blanket Lined Size XL Brown")
    assert set(p.tokens) == {"detroit", "blanket", "lined", "brown"}


def test_brand_hint_for_unknown_brand(parser):
    p = parser.parse("Cool vintage jacket", brand_hint="Some Small Label")
    assert p.brand == "Some Small Label" and p.brand_id is None


def test_normalize_and_similarity():
    assert normalize("Levi's 501® Jeans, 32x30!") == "levis 501 jeans 32x30"
    assert normalize("size 10.5 1/4 zip.") == "size 10.5 1/4 zip"
    assert token_similarity(["a", "b"], ["b", "c"]) == pytest.approx(1 / 3)
    assert token_similarity([], ["a"]) == 0
