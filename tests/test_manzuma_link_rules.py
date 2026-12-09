from api.services.manzuma_accounts import ManzumaOrg, ManzumaSub
from api.services.manzuma_link import approval_for, normalize_email, normalize_phone, suite_decision


def test_email_and_phone_normalize_for_matching():
    assert normalize_email("  W@Example.COM ") == "w@example.com"
    assert normalize_email(None) is None
    assert normalize_phone("050-123-4567") == "0501234567"
    assert normalize_phone("+972 50 123 4567") == "+972501234567"
    assert normalize_phone("") is None


def _org(org_id, *subs):
    return ManzumaOrg(org_id, org_id, "owner", tuple(subs))


LIVE = ManzumaSub(module="cosuite", plan="pro", status="active")
CANCELLED = ManzumaSub(module="cosuite", plan="pro", status="cancelled")
ELSEWHERE = ManzumaSub(module="oneshare", plan="starter", status="active")


def test_a_paying_business_approves_the_person():
    assert approval_for((_org("o1", LIVE),)) == "approved"


def test_membership_not_ownership_is_what_the_gate_asks_about():
    """The owner ruled this deliberately: any paying business approves, whatever the role.

    "Paying" also includes a free trial: ACTIVE_SUBSCRIPTION_STATUSES is
    ("active", "trialing"), so a business on trial approves too (pre-existing).
    """
    member_of_paying = ManzumaOrg("o1", "Theirs", "member", (LIVE,))
    assert approval_for((member_of_paying,)) == "approved"


def test_approval_comes_from_any_business_not_the_first():
    assert approval_for((_org("o1"), _org("o2", LIVE))) == "approved"


def test_no_paying_business_means_frozen():
    assert approval_for((_org("o1"), _org("o2"))) == "frozen"


def test_another_module_does_not_approve():
    assert approval_for((_org("o1", ELSEWHERE),)) == "frozen"


def test_a_cancelled_cosuite_subscription_does_not_approve():
    assert approval_for((_org("o1", CANCELLED),)) == "frozen"


def test_nothing_to_read_is_frozen_not_an_error():
    assert approval_for(()) == "frozen"
    assert approval_for(None) == "frozen"


def test_suite_decision_prefers_the_linked_suite():
    assert suite_decision("s1", ["s2"]) == ("use", "s1")


def test_suite_decision_offers_a_single_unlinked_suite():
    assert suite_decision(None, ["s2"]) == ("offer_link", "s2")


def test_suite_decision_creates_when_there_is_nothing_or_too_much_to_choose():
    assert suite_decision(None, []) == ("create", None)
    assert suite_decision(None, ["s2", "s3"]) == ("create", None)
