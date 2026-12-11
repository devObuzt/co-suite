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


async def test_an_over_long_url_does_not_burn_a_quota_slot(monkeypatch):
    """The two caps must treat a malformed input the same way.

    The URL-count cap is a Pydantic `max_length`, so it rejects before the
    handler runs and never touches the funnel counter. The length cap is a
    hand-written check, and while it sat after `enforce_funnel_call_limit`
    one malformed URL cost the person a call out of five while the other cap
    cost nothing — same bad input, different price.
    """
    gate_calls: list[str] = []

    async def counting_gate(_db, _user, action, _limit):
        gate_calls.append(action)

    async def no_gate(*args, **kwargs):
        return None

    async def fake_extract(urls, *args, **kwargs):
        return {}

    monkeypatch.setattr(onboarding, "enforce_funnel_call_limit", counting_gate)
    monkeypatch.setattr(onboarding, "require_suite_access", no_gate)
    monkeypatch.setattr(onboarding, "extract_brand_from_sources", fake_extract)

    body = onboarding.ExtractBrandRequest(
        suite_id="s1", urls=["https://afkar.example/" + "a" * 3000]
    )
    with pytest.raises(HTTPException) as err:
        await onboarding.extract_brand(body, current_user=object(), db=object())

    assert err.value.detail == "url_too_long"
    assert gate_calls == []  # the counter was never reached


async def test_a_good_url_does_burn_a_quota_slot(monkeypatch):
    """The companion: proves the test above pins ordering, not a dead gate."""
    gate_calls: list[str] = []

    async def counting_gate(_db, _user, action, _limit):
        gate_calls.append(action)

    async def no_gate(*args, **kwargs):
        return None

    async def fake_extract(urls, *args, **kwargs):
        return {}

    monkeypatch.setattr(onboarding, "enforce_funnel_call_limit", counting_gate)
    monkeypatch.setattr(onboarding, "require_suite_access", no_gate)
    monkeypatch.setattr(onboarding, "extract_brand_from_sources", fake_extract)

    body = onboarding.ExtractBrandRequest(suite_id="s1", urls=["https://afkar.example/"])
    await onboarding.extract_brand(body, current_user=object(), db=object())

    assert gate_calls == ["extract_brand"]
