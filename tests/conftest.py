import pytest

from flipfinder.db import connect, init_db


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLIPFINDER_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("EBAY_CLIENT_ID", raising=False)
    monkeypatch.delenv("EBAY_CLIENT_SECRET", raising=False)
    for var in ("EBAY_SELLER_REFRESH_TOKEN", "PARALLEL_API_KEY", "ANTHROPIC_API_KEY", "OXYLABS_USERNAME",
                "OXYLABS_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
