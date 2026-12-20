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
    removed: bool = Field(True, description="The file row is gone.")
    complete: bool = Field(
        ...,
        description=(
            "Every stored copy is gone and the notice record says so. False when a copy in "
            "object storage or the search index survived (see ``residual_errors``) or the "
            "records could not be closed."
        ),
    )
    link_uuids: list[str] = Field(
        ..., description="The takedown notice records the removal closed as ``removed``."
    )
    chat_messages_withdrawn: int = Field(
        ..., description="Chat answers that drew on the file and were emptied with it."
    )
    residual_errors: int = Field(..., description="Copies the destroy could not remove.")
