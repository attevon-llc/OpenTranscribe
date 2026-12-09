"""Wire contract of the consent notices and consent records (issue #1132, lane L3).

* ``GET /privacy/notices`` returns every notice in force (:class:`NoticeOut`); ``PUT`` and
  ``DELETE /admin/privacy-notices/{key}`` (super_admin) set and clear an operator's text.
* A consent names the notice the person saw as a :class:`NoticeRefIn` (key, version, sha256 of the
  text served); a stale one is refused with 409 ``consent_notice_outdated``.

Error bodies (``detail``): 404 ``{"code": "unknown_notice"}``; 409 ``{"code": "version_exists"}`` (a
version number already served with other text) and ``{"code": "consent_notice_outdated"}``; 422
``{"code": "invalid_notice", ...}``. Every shipped text is a template: not legal advice, counsel to
review.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from app.schemas.privacy_settings import NoticeKey

NoticeSource = Literal["built_in", "operator"]
SHA256_PATTERN = r"^[0-9a-f]{64}$"


class NoticeOut(BaseModel):
    """One consent notice as served."""

    key: str
    version: str
    sha256: str = Field(description="Hex SHA-256 of the UTF-8 bytes of ``markdown``.")
    title: str
    purpose: str
    markdown: str
    source: NoticeSource = Field(description="``built_in`` template, or the operator's own text.")
    locale: str = Field(description="Notices are English only; an operator supplies a translation.")


class NoticeOverrideIn(BaseModel):
    """``PUT /admin/privacy-notices/{key}``: the operator's own text."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=32)
    markdown: str = Field(min_length=1, max_length=20_000)


class NoticeRefIn(BaseModel):
    """The notice a person saw when they consented."""

    model_config = ConfigDict(extra="forbid")

    key: NoticeKey
    version: str = Field(min_length=1, max_length=32)
    sha256: str = Field(pattern=SHA256_PATTERN)
