"""Wire contracts for the local model library (#1246).

``/admin/local-models`` lists the catalog with what the engine has installed and serves, and starts
and cancels the one install, which the engine runs (``AdminService.InstallModelSet``). Error codes
are stable strings the SPA translates; the server's ``message`` is a fixed English sentence and
never carries exception text or a token.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel
from pydantic import Field

InstallStatus = Literal[
    "pulling", "converting", "exporting", "verifying", "installed", "failed", "cancelled"
]
LanguageSupport = Literal["multilingual", "english_only", "english_optimized"]
Precision = Literal["fp32", "fp16", "int8"]


class LocalModelInstallState(BaseModel):
    """Where the engine's install of one model stands, or how the last one ended."""

    model_id: str
    status: InstallStatus
    bytes_done: int = 0
    bytes_total: int | None = None
    percent: float | None = None
    error_code: str | None = Field(
        default=None, description="Why it failed: a code the SPA translates."
    )


class PrecisionTradeOut(BaseModel):
    """What a precision costs and saves against the model's default, as measured."""

    wer_delta_pp: float = Field(description="Pooled WER change, percentage points (+ = worse).")
    worst_file_wer_delta_pp: float = Field(description="Largest one-file WER change (+ = worse).")
    speed_change_pct: float = Field(description="Throughput change in percent (+ = faster).")
    vram_change_mib: int = Field(description="Peak GPU memory change in MiB (- = less).")
    dataset: str
    measured_on: str = Field(description="ISO date of the measurement.")
    hardware: str


class PrecisionOption(BaseModel):
    """One precision the engine can serve a model at, with its disclosure."""

    precision: Precision
    is_default: bool = Field(
        description="The precision the engine serves the model at unless told."
    )
    trade: PrecisionTradeOut | None = Field(
        default=None,
        description="The measured trade against the default; null for the default itself and "
        "for a variant that was not measured (never a guessed number).",
    )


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
    installed: bool = Field(
        description="The engine has the model's set on disk, verified against its pinned hashes."
    )
    served: bool = Field(
        description="The engine serves the model now; a set installed since it started is served "
        "from its next start."
    )
    install: LocalModelInstallState | None = Field(
        default=None, description="The install in progress, or the last one that ended."
    )
    is_active: bool = Field(description="The model the transcription workers are set to use.")
    precisions: list[PrecisionOption] = Field(
        default_factory=list,
        description="The precisions the engine can serve this model at, the default first; "
        "empty when the engine offers no choice of precision for it.",
    )
    precision: Precision | None = Field(
        default=None, description="The precision the engine serves the model at (or will)."
    )
    precision_pending: bool = Field(
        default=False,
        description="The chosen precision applies from the model's next load (the default "
        "Whisper model: the engine's next start).",
    )


class StreamingModelEntry(BaseModel):
    """One NVIDIA streaming model the live engine can run, and its licence.

    The page shows the licence, records its acceptance, installs the model through the engine and
    says which one the engine serves.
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
    installed: bool = Field(description="The engine has the model's set on disk, verified.")
    install: LocalModelInstallState | None = None


class LocalModelCatalogResponse(BaseModel):
    """The catalog with the engine's install state of each model."""

    models: list[LocalModelEntry]
    streaming_models: list[StreamingModelEntry] = Field(
        default_factory=list, description="The NVIDIA streaming models of the live engine."
    )
    profile: Literal["self_hosted", "hosted"] = Field(
        description="The deployment's catalog profile; the list holds only models it offers."
    )
    engine_reachable: bool = Field(
        description="The engine answered; when false no install state is known."
    )
    installing: str | None = Field(
        default=None, description="The model whose install is in progress, if any."
    )
    active_model: str


class LocalModelInstallRequest(BaseModel):
    """Install one catalog model or streaming model through the engine."""

    model_id: str = Field(max_length=100)
    acknowledged_licence_id: str | None = Field(
        default=None,
        max_length=100,
        description="Required for a restricted (non-commercial) model: its licence id, echoed "
        "back to show the administrator was shown the licence.",
    )


class LocalModelPrecisionRequest(BaseModel):
    """Serve one installed model at one of the precisions the engine lists for it."""

    model_id: str = Field(max_length=100)
    precision: Precision


class LocalModelCancelRequest(BaseModel):
    """Stop the install of one model."""

    model_id: str = Field(max_length=100)


class LocalModelCancelResponse(BaseModel):
    """Whether an install was stopped."""

    model_id: str
    cancelled: bool


class LocalModelUninstallRequest(BaseModel):
    """Remove one installed model."""

    model_id: str = Field(max_length=100)


class LocalModelUninstallResponse(BaseModel):
    """Whether files of the model were removed."""

    model_id: str
    removed: bool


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
