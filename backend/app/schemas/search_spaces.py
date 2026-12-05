"""Wire contract of tenant moves between embedding spaces (#978 SM-C).

Public ids only: a space and a run are named by their uuid, an organization by its uuid, and the
page cursor is the uuid of the last run returned. No integer key is on the wire.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

MoveRefusalReason = Literal[
    "unknown_model",
    "not_allowed",
    "not_served",
    "too_many_spaces",
    "provider_not_remote",
    "same_space",
    "move_open",
    "run_in_progress",
    "disk_short",
    "no_tenant_space",
    "not_in_window",
    "source_unavailable",
    "tenant_changed",
    "not_cancellable",
    "not_a_move",
]


class SpaceRef(BaseModel):
    """One vector space, as the admin screens name it."""

    uuid: uuid_pkg.UUID
    space_key: str
    model: str
    dimension: int
    state: Literal["building", "live", "retiring", "retired"]


class SpaceRun(BaseModel):
    """One run of the search-index run table: a rebuild, a copy or a tenant move."""

    uuid: uuid_pkg.UUID
    kind: Literal["rebuild", "copy", "tenant_move"]
    state: str
    organization_uuid: uuid_pkg.UUID | None = Field(
        None, description="The tenant of a move; null is the personal scope (or a rebuild)."
    )
    source_space: SpaceRef | None = None
    target_space: SpaceRef | None = None
    created_at: datetime
    swapped_at: datetime | None = None
    finished_at: datetime | None = None
    retention_ends_at: datetime | None = Field(
        None, description="When the retained copy is deleted and a rollback is no longer possible."
    )
    total_batches: int
    error: str | None = Field(None, description="A fixed sentence; never a raw error.")
    can_cancel: bool
    can_rollback: bool


class SpaceRunPage(BaseModel):
    runs: list[SpaceRun]
    next_cursor: uuid_pkg.UUID | None = Field(
        None, description="Pass as ?cursor= for the next (older) page; null on the last page."
    )


class StartMove(BaseModel):
    """Which model a tenant moves to (a catalog name from the allow-list)."""

    model_config = ConfigDict(extra="forbid")

    model_name: str = Field(min_length=1, max_length=255)


class MoveAccepted(BaseModel):
    status: Literal["queued"] = "queued"
    task_id: str


class MoveActionAccepted(BaseModel):
    status: Literal["queued", "cancelled"]
    run_uuid: uuid_pkg.UUID


class TenantSearchModel(BaseModel):
    """What an organization admin sees: where the tenant is, what it may pick, how a move goes."""

    current_space: SpaceRef
    allowed_models: list[str]
    open_run: SpaceRun | None = None
    recent_runs: list[SpaceRun]


class MoveRefusalDetail(BaseModel):
    reason: MoveRefusalReason
    message: str


class MoveRefusal(BaseModel):
    """The body of a 409: why the move was refused (one fixed sentence per reason)."""

    detail: MoveRefusalDetail
