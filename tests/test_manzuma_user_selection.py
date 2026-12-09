"""Which business reaches `resolve_user`, and so the new-account approval gate.

`manzuma_user_or_none` passes the first organization, never the one the
`manzuma_business` cookie names. `selected_org` is tested on its own in
tests/test_selected_organization.py; it is deliberately not wired in here,
because `resolve_user` feeds this org to `approval_for` and a first-time user
whose paying business is not the selected one would be frozen.
"""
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
async def test_a_new_user_resolves_against_the_first_business(resolved):
    orgs = _orgs()
    resolved["orgs"] = orgs
    await security.manzuma_user_or_none(_request(None), None)
    assert resolved["org"] is orgs[0]


@pytest.mark.asyncio
async def test_the_business_cookie_does_not_move_the_approval_gate(resolved):
    orgs = _orgs()
    resolved["orgs"] = orgs
    await security.manzuma_user_or_none(_request("manzuma_business=o2"), None)
    assert resolved["org"] is orgs[0]
    assert resolved["org"] is not orgs[1]
