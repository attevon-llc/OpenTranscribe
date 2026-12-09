"""The HTTP form of a consent or notice refusal, shared by every route that records consent (#1132)."""

from __future__ import annotations

from fastapi import HTTPException

from app.services.privacy.consent_service import ConsentError
from app.services.privacy.notices import NoticeError


def consent_http_error(exc: NoticeError | ConsentError) -> HTTPException:
    """The refusal as ``{"code": ...}`` with its status: the stable code only, never the text."""
    return HTTPException(status_code=exc.status, detail={"code": exc.code})
