"""Wire contract of the speaker-profile privacy routes (issue #1132, lane L2).

``POST /api/privacy/profiles/{uuid}/withdraw-consent`` and ``PUT .../restriction``; the delete
route's 202 body. Logic lives in ``services/privacy/profile_lifecycle.py``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import Field


class WithdrawConsentRequest(BaseModel):
    """Withdraw consent for a profile. Its voiceprints are then deleted: irreversible.

    ``confirm`` must be the literal ``WITHDRAW``; the UI makes the person type it (the same
    shape as the purge confirmation), so a stray request cannot delete data.
    """

    confirm: Literal["WITHDRAW"]


class WithdrawConsentAccepted(BaseModel):
    """202: consent is withdrawn and the purge is queued. Follow it at ``GET /api/privacy/purge/{id}``."""

    consent_record_uuid: UUID = Field(description="The append-only withdrawal record.")
    purge_task_id: str = Field(description="The purge whose status is the deletion report.")


class ProfileRestrictionUpdate(BaseModel):
    """Restrict (``true``) or release (``false``) a profile's biometric processing (Art. 18)."""

    restricted: bool


class ProfileRestriction(BaseModel):
    """The profile's restriction state; ``restricted_at`` is null while it is not restricted."""

    restricted: bool
    restricted_at: datetime | None


class ProfileDeleteAccepted(BaseModel):
    """202 of ``DELETE /api/speaker-profiles/profiles/{uuid}``: the row is gone, the purge runs.

    ``GET /api/privacy/purge/{purge_task_id}`` is the deletion report: counts removed per store,
    the residual measured afterwards, and whether it verified clean.
    """

    purge_task_id: str
