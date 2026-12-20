"""Wire contract of ``POST /admin/files/{uuid}/remove`` (issue #1213)."""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import Field


class RemoveRequest(BaseModel):
    """Remove a file whose takedown was upheld. Irreversible."""

    reason: str | None = Field(
        None,
        max_length=2000,
        description=(
            "Why the file is being removed. Recorded in the audit log and as the outcome note "
            "on every takedown notice record the removal closes."
        ),
    )


class RemoveActionResponse(BaseModel):
    """What a removal did. Ids and counts only; the file no longer exists."""

    uuid: str
    removed: bool = Field(
        ...,
        description=(
            "The file row is gone. False when the stored copies were destroyed but the row "
            "delete was stopped because the takedown changed or another hold landed meanwhile "
            "(see ``stopped_because``); the takedown stays and nothing is recorded as removed."
        ),
    )
    complete: bool = Field(
        ...,
        description=(
            "The file is gone and no stored copy survived. False when ``removed`` is false or a "
            "copy in object storage or the search index survived (see ``residual_errors``); on a "
            "bucket with object lock the object may outlive the row and need manual cleanup."
        ),
    )
    stopped_because: str | None = Field(
        None,
        description="``legal_hold``, ``takedown_changed`` or ``error`` when ``removed`` is false.",
    )
    link_uuids: list[str] = Field(
        ..., description="The takedown notice records the removal closed as ``removed``."
    )
    chat_messages_withdrawn: int = Field(
        ..., description="Chat answers that drew on the file and were emptied with it."
    )
    residual_errors: int = Field(..., description="Copies the destroy could not remove.")
