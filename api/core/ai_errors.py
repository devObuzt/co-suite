"""One error type for "the AI provider refused", carrying why.

Both clients used to raise a bare string, so the only way to tell a rate limit
from a dead API key was to grep the message — and a 401 matched none of the
patterns anyone had written, so it was retried like a blip. `status_code` makes
that a question with an answer.

`__str__` keeps the exact `"Provider 401: detail"` shape the previous
RuntimeError produced, because `classify_provider_limit` and
`safe_generation_error` read the stored text, not the exception.
"""
from __future__ import annotations

from fastapi import HTTPException


class AiProviderError(RuntimeError):
    def __init__(self, provider: str, status_code: int, detail: str = "") -> None:
        self.provider = provider
        self.status_code = int(status_code)
        self.detail = detail or "no detail returned"
        super().__init__(f"{provider} {self.status_code}: {self.detail}")

    @property
    def is_auth_failure(self) -> bool:
        """A rejected or revoked credential. No amount of retrying fixes it."""
        return self.status_code in (401, 403)


def http_error_for_ai_failure(error: Exception) -> HTTPException:
    """Turn a provider failure into an honest HTTP error.

    Both onboarding routes used to sniff the exception text for "529" and tell
    the visitor to try again for everything else. A rejected API key landed in
    "everything else", so the one failure that retrying can never fix was the
    one that asked to be retried — and it was (2026-11-23).
    """
    if isinstance(error, AiProviderError):
        if error.is_auth_failure:
            return HTTPException(
                status_code=502,
                detail="The AI provider rejected our API key. We have to fix this on our side.",
            )
        if error.status_code == 529:
            return HTTPException(
                status_code=503,
                detail="The AI service is temporarily busy. Please try again in a few seconds.",
            )

    # Older call paths still raise plain RuntimeErrors carrying this wording.
    text = str(error).lower()
    if "529" in text or "overloaded" in text:
        return HTTPException(
            status_code=503,
            detail="The AI service is temporarily busy. Please try again in a few seconds.",
        )
    return HTTPException(status_code=500, detail="Generation failed. Please try again.")
