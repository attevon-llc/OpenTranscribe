"""Wire contracts for the local Whisper model library (#1246).

``/admin/local-models`` lists the catalog with what is on disk, starts and cancels the one
download. Error codes are stable strings the SPA translates; the server's ``message`` is a fixed
English sentence and never carries exception text or a token.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

DownloadStatus = Literal["queued", "downloading", "verifying", "completed", "failed", "cancelled"]
LanguageSupport = Literal["multilingual", "english_only", "english_optimized"]


class LocalModelDownloadState(BaseModel):
    """Where the (single) model download stands."""

    model_id: str
    status: DownloadStatus
    bytes_done: int = 0
    bytes_total: int | None = None
    percent: float | None = None
    error_code: str | None = None
    updated_at: datetime


class LocalModelEntry(BaseModel):
    """One catalog model and its state in this deployment's cache."""

    id: str
    display_name: str
    repo_id: str
    approx_bytes: int
    vram_hint_gb: float
    language_support: LanguageSupport
    supports_translation: bool
    is_default: bool
    family: Literal["whisper", "parakeet"]
    language_count: int = Field(description="How many languages the model transcribes.")
    timestamp_grid_ms: int = Field(description="Resolution of the model's word times.")
    licence_id: str
    licence_url: str
    commercial_use: bool
    restricted: bool = Field(
        description="Non-commercial weights: the download needs the licence acknowledged."
    )
    recommended_for: list[str] = Field(
        description="The tasks this model is the recommended pick for."
    )
    licence_acceptance_required: bool = Field(
        description="The operator must accept the licence before the model is offered or loaded."
    )
    licence_accepted: bool = Field(
        description="The current licence version has an acceptance on record (true when none is required)."
    )
    licence_version: str | None = Field(
        default=None, description="sha256 of the licence file the acceptance must name."
    )
    downloaded: bool
    partial: bool = Field(description="A download was interrupted and left partial files.")
    present_bytes: int
    is_active: bool = Field(description="The model the transcription workers are set to use.")


class StreamingModelEntry(BaseModel):
    """One NVIDIA streaming model the live engine can run, and its licence.

    These are installed on the engine host (``scripts/download-models.sh``), not downloaded here;
    the page shows the licence, records its acceptance and says which one the engine serves.
    """

    id: str = Field(description="The engine's model set name.")
    display_name: str
    approx_bytes: int
    multilingual: bool
    language_count: int = Field(description="How many languages live sessions can use it for.")
    licence_id: str
    licence_name: str
    licence_url: str
    model_card_url: str
    licence_acceptance_required: bool
    licence_accepted: bool
    licence_version: str = Field(description="sha256 of the model card the acceptance must name.")
    serving: bool | None = Field(
        description="The engine runs live sessions on this model now; null when it cannot be asked."
    )


class LocalModelCatalogResponse(BaseModel):
    """The catalog, the download in flight (if any) and the cache's free space."""

    models: list[LocalModelEntry]
    streaming_models: list[StreamingModelEntry] = Field(
        default_factory=list, description="The NVIDIA streaming models of the live engine."
    )
    profile: Literal["self_hosted", "hosted"] = Field(
        description="The deployment's catalog profile; the list holds only models it offers."
    )
    download: LocalModelDownloadState | None = None
    free_bytes: int
    cache_writable: bool
    active_model: str


class LocalModelDownloadRequest(BaseModel):
    """Start downloading one catalog model."""

    model_id: str = Field(max_length=100)
    acknowledged_licence_id: str | None = Field(
        default=None,
        max_length=100,
        description="Required for a restricted (non-commercial) model: its licence id, echoed "
        "back to show the administrator was shown the licence.",
    )


class LicenceAcceptanceRequest(BaseModel):
    """Accept the current licence of one catalog model (the admin acknowledges its version)."""

    model_id: str = Field(max_length=100)
    licence_version: str = Field(
        min_length=64,
        max_length=64,
        description="The version the administrator was shown; refused when it is no longer current.",
    )


class LicenceAcceptanceResponse(BaseModel):
    """The acceptance is on record."""

    model_id: str
    licence_version: str
