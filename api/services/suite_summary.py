"""The suite, in the shape other products are allowed to depend on.

The `strategy` column is co-Suite's internal blob and changes whenever its
generators change. This function is the published contract, so a change there
stays here instead of breaking OneShare — and nothing from `connections` is
ever part of it.

Contract v2: `urls` was added (the brand's website and social links). Nothing
was removed or renamed, so a v1 reader is unaffected. The version lives here
and in OneShare's suite-client, not in the response body. `reference_links`
is deliberately not published: it is co-Suite's provenance trail.

Still v2: `audience.problem` now falls back to `strategy["target_audience"]`,
the key OneShare writes. No key was added or renamed — the published shape is
unchanged, so this is not a contract bump and OneShare needs no change.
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
            # احتياطي `target_audience`: الجمهور اللي OneShare بتخزنه بيرجع.
            # بتكتبه مفتاحاً علوياً بـ`strategy` (`marketing_plan` بلوك مولّد،
            # والكتابة فوقه بتمحي الخطّة)، وهالعقد بيقرا `marketing_plan.audience`
            # وبس — فالجمهور المخزّن كان ما يرجع أبداً والإيجنت يسأل عنه كل مرّة.
            # والخطّة المولّدة بتسبق لما تكون موجودة: الاحتياطي للفراغ وبس.
            "problem": audience.get("problem") or strategy.get("target_audience") or "",
            "personas": audience.get("personas") or [],
            "keywords": plan.get("keywords") or [],
        },
        "marketing_message": strategy.get("marketing_message") or "",
        "content_themes": plan.get("content_themes") or [],
    }
