"""Extracting a brand from links with a module key: who may, what it returns, what it never writes."""
import logging

import httpx
import pytest
from fastapi import HTTPException

from api.core.ai_errors import AiProviderError
from api.core.config import settings
from api.core.database import get_db
from api.main import app
from api.models.suite import Suite
from api.routers import internal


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


def _suite() -> Suite:
    suite = Suite(id="s1", owner_id="u1", name="Afkar", slug="afkar")
    suite.organization_id = "o1"
    suite.brand = {"description": "existing"}
    return suite


async def _post(monkeypatch, body, suite=None, headers=None, extractor=None):
    monkeypatch.setattr(settings, "internal_service_keys", "oneshare:abc,heartbeat:xyz")
    calls = []

    async def fake(urls, business_name, **kwargs):
        calls.append((urls, business_name, kwargs))
        if extractor:
            return extractor()
        return {"description": "SECRET-DESCRIPTION", "tagline": "SECRET-TAGLINE"}

    monkeypatch.setattr(internal, "extract_brand_from_sources", fake)
    db = FakeDB(suite)
    app.dependency_overrides[get_db] = lambda: db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            res = await c.post("/internal/v1/extract-brand", json=body, headers=headers or {})
    finally:
        app.dependency_overrides.clear()
    return res, db, calls


OK = {"authorization": "Bearer abc"}
BODY = {"organization_id": "o1", "urls": ["https://afkar.com", "https://instagram.com/afkar"]}


@pytest.mark.asyncio
async def test_without_a_key_it_is_401(monkeypatch):
    res, _, calls = await _post(monkeypatch, BODY, _suite())
    assert res.status_code == 401
    assert calls == []


@pytest.mark.asyncio
async def test_another_module_is_403(monkeypatch):
    res, _, calls = await _post(monkeypatch, BODY, _suite(), {"authorization": "Bearer xyz"})
    assert res.status_code == 403
    assert res.json()["detail"] == "not_allowed"
    assert calls == []


@pytest.mark.asyncio
async def test_no_suite_is_404(monkeypatch):
    res, _, calls = await _post(monkeypatch, BODY, None, OK)
    assert res.status_code == 404
    assert res.json()["detail"] == "no_suite"
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("urls", [[], ["  "]])
async def test_no_usable_urls_is_400(monkeypatch, urls):
    res, _, calls = await _post(monkeypatch, {"organization_id": "o1", "urls": urls}, _suite(), OK)
    assert res.status_code == 400
    assert res.json()["detail"] == "no_urls"
    assert calls == []


@pytest.mark.asyncio
async def test_success_returns_brand_with_links_and_writes_nothing(monkeypatch):
    suite = _suite()
    body = {**BODY, "urls": [" https://afkar.com ", "", "https://instagram.com/afkar"], "business_name": "Afkar"}
    res, db, calls = await _post(monkeypatch, body, suite, OK)

    assert res.status_code == 200
    brand = res.json()["brand"]
    assert brand["description"] == "SECRET-DESCRIPTION"
    assert brand["website"] == "https://afkar.com"
    assert brand["social_links"]["instagram"] == "https://instagram.com/afkar"
    assert calls[0][0] == ["https://afkar.com", "https://instagram.com/afkar"]
    assert calls[0][1] == "Afkar"
    assert "ai_provider" not in calls[0][2]
    assert db.commits == 0
    assert suite.brand == {"description": "existing"}


@pytest.mark.asyncio
async def test_provider_overload_is_503(monkeypatch):
    def boom():
        raise RuntimeError("Error code: 529 - overloaded_error")

    res, db, _ = await _post(monkeypatch, BODY, _suite(), OK, extractor=boom)
    assert res.status_code == 503
    assert db.commits == 0


@pytest.mark.asyncio
async def test_rejected_provider_key_is_502(monkeypatch):
    def boom():
        raise AiProviderError("openai", 401)

    res, db, _ = await _post(monkeypatch, BODY, _suite(), OK, extractor=boom)
    assert res.status_code == 502
    assert db.commits == 0


@pytest.mark.asyncio
async def test_other_failure_is_500_and_http_errors_pass_untouched(monkeypatch):
    def boom():
        raise RuntimeError("something else")

    res, _, _ = await _post(monkeypatch, BODY, _suite(), OK, extractor=boom)
    assert res.status_code == 500

    def teapot():
        raise HTTPException(status_code=418, detail="teapot")

    res, _, _ = await _post(monkeypatch, BODY, _suite(), OK, extractor=teapot)
    assert res.status_code == 418


@pytest.mark.asyncio
async def test_log_has_module_org_and_count_but_no_payload(monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        res, _, _ = await _post(monkeypatch, BODY, _suite(), OK)
    assert res.status_code == 200
    text = " ".join(r.getMessage() for r in caplog.records if r.name == internal.log.name)
    assert "oneshare" in text and "o1" in text
    assert "SECRET-DESCRIPTION" not in text and "SECRET-TAGLINE" not in text
    assert "afkar.com" not in text and "instagram.com" not in text


@pytest.mark.asyncio
async def test_more_than_ten_urls_is_422(monkeypatch):
    urls = [f"https://site{i}.com" for i in range(11)]
    res, _, calls = await _post(monkeypatch, {"organization_id": "o1", "urls": urls}, _suite(), OK)
    assert res.status_code == 422
    assert calls == []


@pytest.mark.asyncio
async def test_non_http_scheme_is_400(monkeypatch):
    res, _, calls = await _post(
        monkeypatch, {"organization_id": "o1", "urls": ["file:///etc/passwd"]}, _suite(), OK
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "bad_url_scheme"
    assert calls == []


@pytest.mark.asyncio
async def test_a_url_over_2048_chars_is_400(monkeypatch):
    url = "https://afkar.com/" + "a" * 3000
    res, _, calls = await _post(monkeypatch, {"organization_id": "o1", "urls": [url]}, _suite(), OK)
    assert res.status_code == 400
    assert res.json()["detail"] == "url_too_long"
    assert calls == []
