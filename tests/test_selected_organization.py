from api.core.security import selected_org
from api.services.manzuma_accounts import ManzumaOrg


def _orgs():
    return (
        ManzumaOrg(id="o1", name="A", role="owner", subscriptions=()),
        ManzumaOrg(id="o2", name="B", role="owner", subscriptions=()),
    )


def test_cookie_picks_the_chosen_business_not_the_first():
    assert selected_org(_orgs(), "manzuma_business=o2; other=x").id == "o2"


def test_cookie_for_a_business_they_are_not_in_is_ignored():
    assert selected_org(_orgs(), "manzuma_business=o9") is None


def test_no_cookie_header_is_none():
    assert selected_org(_orgs(), None) is None


def test_a_malformed_cookie_header_is_none_not_a_crash():
    assert selected_org(_orgs(), "manzuma_business") is None


def test_a_header_without_our_cookie_is_none():
    assert selected_org(_orgs(), "other=x") is None


def test_a_malformed_neighbour_before_our_cookie_does_not_hide_it():
    assert selected_org(_orgs(), "bad segment; manzuma_business=o2").id == "o2"
    assert selected_org(_orgs(), 'x="unterminated; manzuma_business="o2"').id == "o2"


def test_a_quoted_value_is_read():
    assert selected_org(_orgs(), 'manzuma_business="o2"').id == "o2"


def test_a_similarly_named_cookie_is_not_ours():
    assert selected_org(_orgs(), "not_manzuma_business=o2") is None
