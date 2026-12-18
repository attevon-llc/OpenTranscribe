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
    """A page of search-space runs."""

    runs: list[SpaceRun]
    next_cursor: uuid_pkg.UUID | None = Field(
        None, description="Pass as ?cursor= for the next (older) page; null on the last page."
    )


class StartMove(BaseModel):
    """Which model a tenant moves to (a catalog name from the allow-list)."""

    model_config = ConfigDict(extra="forbid")

    model_name: str = Field(min_length=1, max_length=255)


class MoveAccepted(BaseModel):
    """The answer to a move request that was queued."""

    status: Literal["queued"] = "queued"
    task_id: str


class MoveActionAccepted(BaseModel):
    """The answer to a move action that was queued or cancelled."""

    status: Literal["queued", "cancelled"]
    run_uuid: uuid_pkg.UUID


class TenantSearchModel(BaseModel):
    """What an organization admin sees: where the tenant is, what it may pick, how a move goes."""

    current_space: SpaceRef
    allowed_models: list[str]
    open_run: SpaceRun | None = None
    recent_runs: list[SpaceRun]


class MoveRefusalDetail(BaseModel):
    """The reason of a refused move and its fixed message."""

    reason: MoveRefusalReason
    message: str


class MoveRefusal(BaseModel):
    """The body of a 409: why the move was refused (one fixed sentence per reason)."""

    detail: MoveRefusalDetail


class ServedSlot(BaseModel):
    """One model an embedding server serves now (a registry slot), and who uses it."""

    model: str
    catalog_name: str | None = Field(
        None, description="The catalog key of this model; null when it is not in the catalog."
    )
    fingerprint: str
    dimension: int
    window_tokens: int
    dtype_class: str = Field(description="fp32 or fp16.")
    replicas: int = Field(description="Servers that serve exactly this model (round-robin).")
    tenants: int = Field(description="Tenants whose space is produced by this slot.")
    space_keys: list[str]
    ram_mb_cpu: int | None = Field(None, description="Measured catalog RAM; null until measured.")
    vram_mb_fp32: int | None = None
    vram_mb_fp16: int | None = None


class SpaceStat(BaseModel):
    """One vector space with its health and what the cluster holds for it."""

    space: SpaceRef
    health: str = Field(
        description="ok, not_served (no server serves its model) or no_identity (index written "
        "before identities were recorded)."
    )
    tenants: int
    doc_count: int | None = Field(None, description="Null when the cluster could not be read.")
    size_bytes: int | None = None


class SearchSpacesOverview(BaseModel):
    """What the platform admin sees: served models, spaces, and the organization allow-list."""

    provider: str
    max_spaces: int
    slots: list[ServedSlot]
    spaces: list[SpaceStat]
    personal_space_uuid: uuid_pkg.UUID | None = Field(
        None, description="The space the personal scope reads and writes today."
    )
    catalog_models: list[str]
    allowed_models: list[str] | None = Field(
        None, description="The stored allow-list; null while no platform admin has set one."
    )


class AllowListUpdate(BaseModel):
    """The catalog models organization admins may pick from."""

    model_config = ConfigDict(extra="forbid")

    models: list[str] = Field(max_length=64)


class ModelBaseline(BaseModel):
    """One committed measurement (never a live one)."""

    model_name: str
    benchmark: str
    metric: str
    value: float


class LanguageCount(BaseModel):
    """The number of files in one language."""

    language: str | None = Field(None, description="ISO code of the file's language; null unknown.")
    files: int


class LanguageMix(BaseModel):
    """The language mix of a tenant's files, and the committed numbers that frame the choice."""

    total_files: int
    known_files: int = Field(description="Files whose language is known.")
    non_english_files: int
    non_english_percent: float | None = Field(
        None, description="Of the known files; null when none has a known language."
    )
    languages: list[LanguageCount]
    suggest_multilingual: bool
    current_model_multilingual: bool
    english_baseline: ModelBaseline
    multilingual_baseline: ModelBaseline
