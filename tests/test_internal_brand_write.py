"""Writing the brand with a module key: who may, what it merges, what it never wipes."""
import httpx
import pytest

from api.core.config import settings
from api.core.database import get_db
from api.main import app
from api.models.suite import Suite


class _Result:
    def __init__(self, obj):
        self._obj = obj

    def scalar_one_or_none(self):
        return self._obj


class FakeDB:
    def __init__(self, suite):
        self.suite = suite
        self.commits = 0

    async def execute(self, *_args, **_kwargs):
        return _Result(self.suite)

    async def commit(self):
        self.commits += 1


def _client(suite):
    db = FakeDB(suite)
    app.dependency_overrides[get_db] = lambda: db
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return client, db


def _suite() -> Suite:
    suite = Suite(id="s1", owner_id="u1", name="Afkar", slug="afkar")
    suite.organization_id = "o1"
    suite.brand = {"description": "healthy food"}
    suite.strategy = {"marketing_message": "eat well", "marketing_plan": {"pillars": ["a"]}}
    return suite


async def _post(suite, monkeypatch, body, headers=None, keys="oneshare:abc,heartbeat:xyz"):
    monkeypatch.setattr(settings, "internal_service_keys", keys)
    client, db = _client(suite)
    try:
        async with client:
            res = await client.post("/internal/v1/brand", json=body, headers=headers or {})
    finally:
        app.dependency_overrides.clear()
    return res, db


@pytest.mark.asyncio
async def test_without_a_key_there_is_no_write(monkeypatch):
    res, _ = await _post(_suite(), monkeypatch, {"organization_id": "o1", "brand": {"a": 1}})

    assert res.status_code == 401


@pytest.mark.asyncio
async def test_a_key_that_may_only_read_cannot_write(monkeypatch):
    suite = _suite()
    res, db = await _post(
        suite, monkeypatch, {"organization_id": "o1", "brand": {"a": 1}},
        headers={"authorization": "Bearer xyz"},
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "not_allowed"
    assert "a" not in suite.brand
    assert db.commits == 0


@pytest.mark.asyncio
async def test_a_business_without_a_suite_is_404_and_gets_none_created(monkeypatch):
    res, db = await _post(
        None, monkeypatch, {"organization_id": "o9", "brand": {"a": 1}},
        headers={"authorization": "Bearer abc"},
    )

    assert res.status_code == 404
    assert res.json()["detail"] == "no_suite"
    assert db.commits == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"organization_id": "o1"},
    {"organization_id": "o1", "brand": {}, "strategy": {}},
    {"organization_id": "o1", "brand": None, "strategy": None},
])
async def test_nothing_to_save_is_400(monkeypatch, body):
    res, db = await _post(_suite(), monkeypatch, body, headers={"authorization": "Bearer abc"})

    assert res.status_code == 400
    assert res.json()["detail"] == "nothing_to_save"
    assert db.commits == 0


@pytest.mark.asyncio
async def test_brand_merges_and_keeps_what_was_already_there(monkeypatch):
    suite = _suite()
    res, db = await _post(
        suite, monkeypatch, {"organization_id": "o1", "brand": {"tagline": "eat well"}},
        headers={"authorization": "Bearer abc"},
    )

    assert res.status_code == 200
    assert res.json() == {"ok": True}
    assert suite.brand == {"description": "healthy food", "tagline": "eat well"}
    assert db.commits == 1


@pytest.mark.asyncio
async def test_strategy_merges_and_the_marketing_plan_survives(monkeypatch):
    suite = _suite()
    res, db = await _post(
        suite, monkeypatch, {"organization_id": "o1", "strategy": {"language": "ar"}},
        headers={"authorization": "Bearer abc"},
    )

    assert res.status_code == 200
    assert suite.strategy["marketing_plan"] == {"pillars": ["a"]}
    assert suite.strategy["marketing_message"] == "eat well"
    assert suite.strategy["language"] == "ar"
    assert db.commits == 1


@pytest.mark.asyncio
async def test_a_posted_marketing_plan_replaces_the_generated_one(monkeypatch):
    """Accepted behaviour: the merge is shallow, so a block arrives complete."""
    suite = _suite()
    res, db = await _post(
        suite, monkeypatch,
        {"organization_id": "o1", "strategy": {"marketing_plan": {"pillars": ["b"]}}},
        headers={"authorization": "Bearer abc"},
    )

    assert res.status_code == 200
    assert suite.strategy["marketing_plan"] == {"pillars": ["b"]}
    assert suite.strategy["marketing_message"] == "eat well"
    assert db.commits == 1


@pytest.mark.asyncio
async def test_a_suite_with_no_brand_yet_takes_the_posted_one(monkeypatch):
    suite = _suite()
    suite.brand = None
    res, _ = await _post(
        suite, monkeypatch, {"organization_id": "o1", "brand": {"tagline": "x"}},
        headers={"authorization": "Bearer abc"},
    )

    assert res.status_code == 200
    assert suite.brand == {"tagline": "x"}


@pytest.mark.asyncio
async def test_brand_and_strategy_together_merge_and_commit_once(monkeypatch):
    suite = _suite()
    res, db = await _post(
        suite, monkeypatch,
        {"organization_id": "o1", "brand": {"tagline": "t"}, "strategy": {"language": "ar"}},
        headers={"authorization": "Bearer abc"},
    )
    assert res.status_code == 200
    assert suite.brand == {"description": "healthy food", "tagline": "t"}
    assert suite.strategy["language"] == "ar"
    assert suite.strategy["marketing_message"] == "eat well"
    assert db.commits == 1
