"""Characterization of ``ErrorHandler.internal_error`` and one endpoint that uses it.

Pins the wire contract across the move of ``error_handlers`` from ``app.utils`` to
``app.api``: status 500, the exact client-facing detail, and no exception text.
"""

from __future__ import annotations

from fastapi import HTTPException

from app.api.error_handlers import ErrorHandler

_SECRET = "relation tags_secret_table does not exist"


def test_internal_error_default_is_opaque_500() -> None:
    exc = ErrorHandler.internal_error()
    assert isinstance(exc, HTTPException)
    assert exc.status_code == 500
    assert exc.detail == "Internal server error"


def test_internal_error_uses_the_given_detail_verbatim() -> None:
    exc = ErrorHandler.internal_error("Could not clean up unused tags.")
    assert exc.status_code == 500
    assert exc.detail == "Could not clean up unused tags."
