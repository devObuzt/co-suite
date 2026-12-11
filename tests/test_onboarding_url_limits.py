"""The authenticated onboarding door has to cap URLs like the internal one.

Every URL in the list becomes an outbound fetch, fanned out through one
unbounded `asyncio.gather`. `internal.py` capped the count and the length;
this door declared `urls: list[str] = []` and capped neither, so the only
difference between the two was which caller happened to be holding a
session.
"""
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.routers import internal, onboarding
from api.services import multi_scraper


def test_both_doors_share_one_pair_of_limits():
    """Not "the same numbers" — the same constants, so they cannot drift."""
    assert onboarding.MAX_URLS is multi_scraper.MAX_URLS
    assert internal.MAX_URLS is multi_scraper.MAX_URLS
    assert onboarding.MAX_URL_LENGTH is multi_scraper.MAX_URL_LENGTH
    assert internal.MAX_URL_LENGTH is multi_scraper.MAX_URL_LENGTH


def test_more_urls_than_the_cap_is_rejected_by_the_schema():
    urls = [f"https://site{i}.example" for i in range(multi_scraper.MAX_URLS + 1)]
    with pytest.raises(ValidationError):
        onboarding.ExtractBrandRequest(suite_id="s1", urls=urls)


def test_exactly_the_cap_is_accepted():
    urls = [f"https://site{i}.example" for i in range(multi_scraper.MAX_URLS)]
    body = onboarding.ExtractBrandRequest(suite_id="s1", urls=urls)
    assert len(body.urls) == multi_scraper.MAX_URLS


async def test_an_over_long_url_is_400_and_never_fetched(monkeypatch):
    """A megabyte-long "URL" is not a business page, and it is not scraped."""
    calls: list[list[str]] = []

    async def no_gate(*args, **kwargs):
        return None

    async def fake_extract(urls, *args, **kwargs):
        calls.append(urls)
        return {}

    monkeypatch.setattr(onboarding, "enforce_funnel_call_limit", no_gate)
    monkeypatch.setattr(onboarding, "require_suite_access", no_gate)
    monkeypatch.setattr(onboarding, "extract_brand_from_sources", fake_extract)

    body = onboarding.ExtractBrandRequest(
        suite_id="s1", urls=["https://afkar.example/" + "a" * 3000]
    )
    with pytest.raises(HTTPException) as err:
        await onboarding.extract_brand(body, current_user=object(), db=object())

    assert err.value.status_code == 400
    assert err.value.detail == "url_too_long"
    assert calls == []


async def test_a_normal_url_still_reaches_the_scraper(monkeypatch):
    """The companion: the cap is the reason above, not the stubs."""
    calls: list[list[str]] = []

    async def no_gate(*args, **kwargs):
        return None

    async def fake_extract(urls, *args, **kwargs):
        calls.append(urls)
        return {"name": "Afkar"}

    monkeypatch.setattr(onboarding, "enforce_funnel_call_limit", no_gate)
    monkeypatch.setattr(onboarding, "require_suite_access", no_gate)
    monkeypatch.setattr(onboarding, "extract_brand_from_sources", fake_extract)

    body = onboarding.ExtractBrandRequest(suite_id="s1", urls=["https://afkar.example/"])
    await onboarding.extract_brand(body, current_user=object(), db=object())

    assert calls == [["https://afkar.example/"]]
