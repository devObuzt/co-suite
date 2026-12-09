"""The internal API other Manzuma products call. Service keys only. Reads are open to every
product; writes are limited to named modules.

A product asks by Manzuma organization id — the business — because that is the
identifier every product already has. `404` means the business has no suite
yet, which the caller turns into an invitation, not an error.
"""
import logging
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.database import get_db
from ..core.service_auth import require_module
from ..models.suite import Suite
from ..services.brand_ai import extract_brand_from_sources
from ..services.brand_links import merge_submitted_links
from ..services.suite_erase import erase_manzuma_user
from ..services.suite_summary import suite_summary

log = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/v1", tags=["internal"])


@router.get("/suite")
async def read_suite(
    organization_id: str = Query(..., min_length=1),
    module: str = Depends(require_module),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Suite).where(Suite.organization_id == organization_id))
    suite = result.scalar_one_or_none()
    if not suite:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no_suite")

    log.info("[internal] %s read suite %s for org %s", module, suite.id, organization_id)
    return suite_summary(suite)


# Accounts owns identity, so accounts is the only product allowed to end one.
ERASING_MODULE = "accounts"


@router.post("/erase-user")
async def erase_user(
    manzuma_user_id: str = Body(..., embed=True, min_length=1),
    module: str = Depends(require_module),
    db: AsyncSession = Depends(get_db),
):
    """Delete this person's co-Suite side. Called when they close their account.

    Read access is shared with every product; this is not. A key that may read
    a strategy must not be able to delete one, so the module is checked by name
    on top of the key being valid.
    """
    if module != ERASING_MODULE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not_allowed")

    result = await erase_manzuma_user(db, manzuma_user_id)
    log.info("[internal] %s erased user %s (%s suites)", module, manzuma_user_id, result["suites"])
    return result


# Read access is shared with every product; writing the brand is not. Only
# OneShare's agent collects it in conversation. A set, so a second product is a
# one-token change.
WRITING_MODULES = {"oneshare"}


class BrandWrite(BaseModel):
    organization_id: str = Field(..., min_length=1)
    brand: Optional[dict] = None
    strategy: Optional[dict] = None


@router.post("/brand")
async def write_brand(
    body: BrandWrite,
    module: str = Depends(require_module),
    db: AsyncSession = Depends(get_db),
):
    """Save the brand a product collected for this business.

    The business arrives in the body, not guessed from a cookie. A business with
    no suite is a 404, never a created suite: a module key must not adopt accounts.
    """
    if module not in WRITING_MODULES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not_allowed")

    result = await db.execute(select(Suite).where(Suite.organization_id == body.organization_id))
    suite = result.scalar_one_or_none()
    if not suite:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no_suite")

    written = []
    # Shallow merge: a block's own top-level keys are replaced, so a caller
    # must send the complete block — posting strategy.marketing_plan replaces
    # the whole generated plan, with no undo.
    if body.brand:
        suite.brand = {**(suite.brand or {}), **body.brand}
        written.append("brand")
    if body.strategy:
        suite.strategy = {**(suite.strategy or {}), **body.strategy}
        written.append("strategy")
    if not written:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="nothing_to_save")

    await db.commit()
    # Block names only: the brand is the business's own copy, never logged.
    log.info("[internal] %s wrote %s for org %s", module, ",".join(written), body.organization_id)
    return {"ok": True}


# Fan-out bound inside one call; OneShare's own capability caps lower.
MAX_URLS = 10
MAX_URL_LENGTH = 2048


class ExtractBrandRequest(BaseModel):
    organization_id: str = Field(..., min_length=1)
    urls: list[str] = Field(default_factory=list, max_length=MAX_URLS)
    business_name: Optional[str] = None
    user_language: str = "en"


def _http_error_for_extraction_failure(error: Exception) -> HTTPException:
    """Map an extractor failure to an HTTP error: 503 when the provider is overloaded, else 500.

    This duplicates the inline mapping in routers/onboarding.py on purpose. The
    branch fix/ai-keys-and-pdf-libs adds api/core/ai_errors.py with a richer
    http_error_for_ai_failure that also returns 502 for a rejected key; whoever
    merges that branch should replace this function with it.
    """
    if "529" in str(error) or "overloaded" in str(error).lower():
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The AI service is temporarily busy. Please try again in a few seconds.",
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Brand research failed. Please try again.",
    )


@router.post("/extract-brand")
async def extract_brand(
    body: ExtractBrandRequest,
    module: str = Depends(require_module),
    db: AsyncSession = Depends(get_db),
):
    """Read the business's links and return a brand draft. Nothing is saved.

    The agent shows the draft to the person; only once they confirm does the
    caller save it through POST /brand. There is no call cap in v1 on purpose:
    measure first (the log line carries the url count), cap later.
    """
    if module not in WRITING_MODULES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not_allowed")

    result = await db.execute(select(Suite).where(Suite.organization_id == body.organization_id))
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no_suite")

    urls = [u.strip() for u in body.urls if u.strip()]
    if not urls:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="no_urls")
    if any(len(u) > MAX_URL_LENGTH for u in urls):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="url_too_long")
    if not all(u.lower().startswith(("http://", "https://")) for u in urls):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="bad_url_scheme")

    try:
        brand = await extract_brand_from_sources(
            urls, body.business_name, user_language=body.user_language
        )
    except HTTPException:
        raise
    except Exception as e:
        log.exception("[internal] brand extraction failed for org %s", body.organization_id)
        raise _http_error_for_extraction_failure(e)

    # Counts only: never a url, never extracted text.
    log.info("[internal] %s extracted brand for org %s from %d urls", module, body.organization_id, len(urls))
    return {"brand": merge_submitted_links(dict(brand or {}), urls)}
