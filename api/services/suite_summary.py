"""The suite, in the shape other products are allowed to depend on.

The `strategy` column is co-Suite's internal blob and changes whenever its
generators change. This function is the published contract, so a change there
stays here instead of breaking OneShare — and nothing from `connections` is
ever part of it.

Contract v2: `urls` was added (the brand's website and social links). Nothing
was removed or renamed, so a v1 reader is unaffected. The version lives here
and in OneShare's suite-client, not in the response body. `reference_links`
is deliberately not published: it is co-Suite's provenance trail.

Still v2: `audience.problem` now falls back to a stored `target_audience`. No
key was added or renamed — the published shape is unchanged, so this is not a
contract bump and OneShare needs no change.

Why a fallback and not a new key: a test here pins this contract's key set
exactly, so a new key costs a v3 bump plus a line in OneShare's suite-client,
a line in its missing-fields check and an edit to its own pin. The fallback
costs nothing on either side. And the published shape has exactly one reader
(the `internal` router — measured), so no co-Suite screen shows the field.

Both homes are read, deliberately. `brand["target_audience"]` is the canonical
one: the brand extractor produces it, the strategy generator fills it when
empty, and about ten call sites consume it. `strategy["target_audience"]` has
four readers and nothing writes it today; it is read here so this module stays
correct whichever one OneShare ends up writing, instead of being coupled to
the other repo's landing order.

One consequence, accepted: the strategy generator falls back to the literal
"General audience" when it has neither location nor interests to work from,
and that value will surface here — after which OneShare stops asking for an
audience nobody really gave. Taken over the alternative, which is asking in
every conversation even when co-Suite already holds a real answer, and is the
bug this fallback exists to fix.
"""
from typing import Any

from ..models.suite import Suite


def _plan(suite: Suite) -> dict[str, Any]:
    strategy = suite.strategy or {}
    return strategy.get("marketing_plan") or {}


def suite_summary(suite: Suite) -> dict[str, Any]:
    strategy = suite.strategy or {}
    brand = suite.brand or {}
    plan = _plan(suite)
    audience = plan.get("audience") or {}
    demographics = audience.get("demographics") or {}

    return {
        "suite": {
            "id": suite.id,
            "name": suite.name,
            "status": getattr(suite.status, "value", suite.status) or "onboarding",
            "updated_at": suite.updated_at.isoformat() if suite.updated_at else None,
        },
        "brand": {
            "description": brand.get("description") or "",
            "tagline": brand.get("tagline") or "",
            "services": brand.get("services") or [],
        },
        "urls": {
            "website": brand.get("website") or "",
            "social_links": brand.get("social_links") or {},
        },
        "audience": {
            "language": demographics.get("language") or strategy.get("language") or "",
            "demographics": {
                "age": demographics.get("age") or "",
                "gender": demographics.get("gender") or "",
                "social_status": demographics.get("social_status") or "",
            },
            # احتياطي `target_audience`: الجمهور المخزّن بيرجع بالعقد. هالعقد
            # بيقرا `marketing_plan.audience` وبس — وهاد بلوك **مولّد**، فجمهور
            # الشخص المخزّن كان ما يرجع أبداً والإيجنت يسأل عنه كل محادثة.
            #
            # والبراند أوّلاً لأنه المفتاح القانوني: المستخرج بيطلّعه، والمولّد
            # بيملاه لمّا يكون فاضي، و~١٠ محلّات بكوسوت بتقراه. والستراتيجي بعده
            # تا هالموديول يضلّ صح أياً كان المفتاح اللي OneShare بتكتبه، بدل ما
            # يكون مربوطاً بترتيب نزول الريبو التاني. شوف أعلى الملفّ.
            #
            # والخطّة المولّدة بتسبق لما تكون موجودة: الاحتياطي للفراغ وبس.
            "problem": (
                audience.get("problem")
                or brand.get("target_audience")
                or strategy.get("target_audience")
                or ""
            ),
            "personas": audience.get("personas") or [],
            "keywords": plan.get("keywords") or [],
        },
        "marketing_message": strategy.get("marketing_message") or "",
        "content_themes": plan.get("content_themes") or [],
    }
