"""A new person's approval does not depend on which business is selected.

Entitlement belongs to the person: they are approved when ANY of their
businesses pays for co-Suite. `resolve_user` takes no organization, so the
`manzuma_business` cookie has nothing to steer. These tests pin what a
first-time user actually feels, the `approval_status` of the row created for
them, with and without the cookie. `selected_org` is tested on its own in
tests/test_selected_organization.py; it answers which business an operation is
about, not whether the person may use co-Suite.
"""
import pytest
from starlette.requests import Request

from api.core import security
from api.services import manzuma_link
from api.services.manzuma_accounts import ManzumaOrg, ManzumaSession, ManzumaSub
from tests.test_manzuma_link_resolve_user import FakeDB

PAYING = (ManzumaSub(module="cosuite", plan="pro", status="active"),)


def _orgs(first_pays, second_pays):
    return (
        ManzumaOrg(id="o1", name="A", role="owner", subscriptions=PAYING if first_pays else ()),
        ManzumaOrg(id="o2", name="B", role="owner", subscriptions=PAYING if second_pays else ()),
    )


def _request(cookie):
    headers = [(b"cookie", cookie.encode())] if cookie else []
    return Request({"type": "http", "headers": headers})


async def _arrive(monkeypatch, orgs, cookie):
    session = ManzumaSession(
        user_id="u1", email="new@example.com", phone=None, name="New", organizations=orgs,
        email_verified=True,
    )

    async def fake_session(request):
        return session

    monkeypatch.setattr(security, "manzuma_session_or_none", fake_session)
    db = FakeDB({})
    # resolve_user is the real one; only the session lookup is faked.
    assert security.resolve_user is manzuma_link.resolve_user
    user = await security.manzuma_user_or_none(_request(cookie), db)
    return user.approval_status


COOKIES = [None, "manzuma_business=o1", "manzuma_business=o2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cookie", COOKIES)
async def test_only_the_second_business_paying_approves_the_new_user(monkeypatch, cookie):
    assert await _arrive(monkeypatch, _orgs(False, True), cookie) == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize("cookie", COOKIES)
async def test_no_paying_business_freezes_the_new_user(monkeypatch, cookie):
    assert await _arrive(monkeypatch, _orgs(False, False), cookie) == "frozen"
