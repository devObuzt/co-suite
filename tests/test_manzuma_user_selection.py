import pytest
from starlette.requests import Request

from api.core import security
from api.services.manzuma_accounts import ManzumaOrg


def _orgs():
    return (
        ManzumaOrg(id="o1", name="A", role="owner", subscriptions=()),
        ManzumaOrg(id="o2", name="B", role="owner", subscriptions=()),
    )


def _request(cookie):
    headers = [(b"cookie", cookie.encode())] if cookie else []
    return Request({"type": "http", "headers": headers})


@pytest.fixture
def resolved(monkeypatch):
    seen = {}

    async def fake_session(request):
        return type("S", (), {"organizations": seen["orgs"]})()

    async def fake_resolve(db, session, org):
        seen["org"] = org
        return "user"

    monkeypatch.setattr(security, "manzuma_session_or_none", fake_session)
    monkeypatch.setattr(security, "resolve_user", fake_resolve)
    return seen


@pytest.mark.asyncio
async def test_the_chosen_business_wins_over_the_first(resolved):
    resolved["orgs"] = _orgs()
    await security.manzuma_user_or_none(_request("manzuma_business=o2"), None)
    assert resolved["org"].id == "o2"


@pytest.mark.asyncio
async def test_no_cookie_still_uses_the_first_business(resolved):
    resolved["orgs"] = _orgs()
    await security.manzuma_user_or_none(_request(None), None)
    assert resolved["org"].id == "o1"


@pytest.mark.asyncio
async def test_a_single_business_resolves_as_before(resolved):
    resolved["orgs"] = _orgs()[:1]
    await security.manzuma_user_or_none(_request("manzuma_business=o9"), None)
    assert resolved["org"].id == "o1"
