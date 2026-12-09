import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from jose import JWTError, jwt
import bcrypt as _bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from .config import settings
from .database import get_db
from ..models.user import User
from ..services.manzuma_accounts import ManzumaOrg, ManzumaSession, verify_session
from ..services.manzuma_link import resolve_user

bearer_scheme = HTTPBearer()
# The session cookie accounts sets on .manzuma.app, production and local.
MANZUMA_COOKIE_NAMES = ("__Secure-manzuma.session", "manzuma.session")
# Optional, because a browser carrying the Manzuma cookie has no bearer token
# to offer and must not be turned away before we look at the cookie.
optional_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return _bcrypt.checkpw(plain.encode(), hashed.encode())


def create_access_token(user_id: str, expires_delta: Optional[timedelta] = None) -> str:
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    return jwt.encode({"sub": user_id, "exp": expire}, settings.secret_key, algorithm=settings.algorithm)


FROZEN_ALLOWED_PREFIXES = ("/api/v1/auth", "/api/v1/funnel")


def _path_in(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


# Explicit allowlist for "funnel" (anonymous self-registered lead) users.
# Anything not matched here is blocked (403 account_frozen), even under
# /api/v1/onboarding or /api/v1/suites — no bare-prefix leakage.
_FUNNEL_GET_PATTERNS = [
    re.compile(p)
    for p in (
        r"^/api/v1/onboarding(/.*)?$",
        r"^/api/v1/suites/?$",
        r"^/api/v1/suites/[^/]+$",
        r"^/api/v1/suites/[^/]+/marketing-plan(/.*)?$",
    )
]

_FUNNEL_POST_EXACT = {
    "/api/v1/onboarding/extract-brand",
    "/api/v1/onboarding/save-brand-step",
    "/api/v1/onboarding/save-brand",
    "/api/v1/onboarding/upload-brand-asset",
    "/api/v1/onboarding/translate-brand-fields",
    "/api/v1/onboarding/generate-strategy",
    "/api/v1/onboarding/generate-brand-assets",
}

_FUNNEL_POST_PATTERNS = [
    re.compile(p)
    for p in (
        r"^/api/v1/suites/[^/]+/marketing-plan/generate$",
        # The whole plan chain as one durable job — this is what the plan page
        # actually calls on arrival. Left off this list it reads to the visitor
        # as "account_frozen", which is what a funnel lead saw on 2026-09-23.
        r"^/api/v1/suites/[^/]+/marketing-plan/full/generate$",
        # The waiting dialog records "notify me on WhatsApp" here.
        r"^/api/v1/suites/[^/]+/marketing-plan/notify$",
        r"^/api/v1/suites/[^/]+/marketing-plan/visuals/generate$",
        # Marketing-plan page generates section by section; each endpoint is
        # additionally cost-capped for funnel leads via enforce_funnel_call_limit.
        r"^/api/v1/suites/[^/]+/marketing-plan/keywords/generate(-more)?$",
        r"^/api/v1/suites/[^/]+/marketing-plan/competitors/generate(-more)?$",
        r"^/api/v1/suites/[^/]+/marketing-plan/demand-supply/generate(-more)?$",
        r"^/api/v1/suites/[^/]+/marketing-plan/personas/generate(-more)?$",
        # خطة العمل (the work-plans page) is part of the funnel journey too:
        # social ideas, the social content plan, and the paid plan.
        r"^/api/v1/suites/[^/]+/marketing-plan/social-ideas/generate$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-ideas/selection$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-plan/generate$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-content-plan/generate$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-content-plan/generate-items$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-content-plan/items/[^/]+/generate$",
        r"^/api/v1/suites/[^/]+/marketing-plan/paid-content-plan/generate$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-content-plan/selection$",
        r"^/api/v1/suites/[^/]+/marketing-plan/paid-content-plan/selection$",
    )
]

# Plan-page edits (save keywords/competitors, tag a competitor, tweak a plan
# item) are cheap DB writes the funnel visitor needs while reviewing the plan.
_FUNNEL_PATCH_PATTERNS = [
    re.compile(p)
    for p in (
        r"^/api/v1/suites/[^/]+/marketing-plan/keywords$",
        r"^/api/v1/suites/[^/]+/marketing-plan/competitors$",
        r"^/api/v1/suites/[^/]+/marketing-plan/competitors/[^/]+$",
        r"^/api/v1/suites/[^/]+/marketing-plan/social-content-plan/items/[^/]+$",
    )
]


# Deleting your own suite is the funnel's "start over": the visitor erases what
# they built and walks the journey again. Scoped to a single suite id — the
# route itself still checks ownership.
_FUNNEL_DELETE_PATTERNS = [re.compile(r"^/api/v1/suites/[^/]+$")]


def _funnel_path_allowed(method: str, path: str) -> bool:
    path = path.rstrip("/") or "/"
    method = method.upper()

    # Auth + funnel-router endpoints are open to any method (register, enroll,
    # state, catalog, recommendations, service-request, etc.).
    if _path_in(path, FROZEN_ALLOWED_PREFIXES):
        return True

    if method == "GET":
        return any(pattern.match(path) for pattern in _FUNNEL_GET_PATTERNS)

    if method == "POST":
        if path in _FUNNEL_POST_EXACT:
            return True
        return any(pattern.match(path) for pattern in _FUNNEL_POST_PATTERNS)

    if method == "PATCH":
        return any(pattern.match(path) for pattern in _FUNNEL_PATCH_PATTERNS)

    if method == "DELETE":
        return any(pattern.match(path) for pattern in _FUNNEL_DELETE_PATTERNS)

    return False


def frozen_path_allowed(approval_status: str, method: str, path: str) -> bool:
    """Per-status API gate. Anything not approved sees only its allowlist."""
    if approval_status == "approved":
        return True
    if approval_status == "funnel":
        return _funnel_path_allowed(method, path)
    return _path_in(path, FROZEN_ALLOWED_PREFIXES)


def enforce_status(user: User, method: str, path: str) -> User:
    """The frozen/funnel gate, unchanged — extracted so both branches share it."""
    if not user.is_super_admin and not frozen_path_allowed(
        user.approval_status or "frozen", method, path
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="account_frozen")
    return user


async def manzuma_session_or_none(request: Request) -> Optional[ManzumaSession]:
    """The verified Manzuma session behind this request, if there is one.

    The single source for "who is this, and which businesses are theirs" — an
    endpoint that decides something about a business must ask here rather than
    believe an id in a request body.
    """
    if not settings.manzuma_sso:
        return None

    cookie = request.headers.get("cookie")
    # Only our own cookie is worth a round trip — and worth handing to anybody.
    if not cookie or not any(name in cookie for name in MANZUMA_COOKIE_NAMES):
        return None

    return await verify_session(cookie=cookie, bearer=None)


MANZUMA_BUSINESS_COOKIE = "manzuma_business"


def selected_org(
    organizations: tuple[ManzumaOrg, ...],
    cookie_header: str | None,
) -> Optional[ManzumaOrg]:
    """The business the person chose in Manzuma, if the cookie names one of theirs.

    The cookie is a hint from the browser, never an authorization: a value
    naming a business outside `organizations` is ignored.
    """
    if not cookie_header:
        return None
    # Scan for the one name we want instead of parsing the whole header: a
    # stdlib parser stops at the first segment it cannot read, so a malformed
    # neighbour would hide our cookie and silently fall back to the first
    # business.
    for piece in cookie_header.split(";"):
        name, sep, value = piece.partition("=")
        if sep and name.strip() == MANZUMA_BUSINESS_COOKIE:
            chosen = value.strip().strip('"')
            return next((o for o in organizations if o.id == chosen), None)
    return None


async def manzuma_user_or_none(request: Request, db) -> Optional[User]:
    """The Manzuma identity for this request, or None to try the legacy path."""
    session = await manzuma_session_or_none(request)
    if not session:
        return None

    # The approval gate reads this org: `resolve_user` hands it to
    # `approval_for`, which approves a brand-new account only when *this* org
    # subscribes to cosuite. `selected_org` exists but is deliberately not
    # wired here — pointing the gate at the chosen business would freeze a
    # first-time user whose paying business is not the selected one.
    org = session.organizations[0] if session.organizations else None
    return await resolve_user(db, session, org)


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    linked = await manzuma_user_or_none(request, db)
    if linked:
        return enforce_status(linked, request.method, request.url.path)

    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    token = credentials.credentials
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        user_id: str = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    except JWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return enforce_status(user, request.method, request.url.path)
