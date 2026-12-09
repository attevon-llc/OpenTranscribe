"""Per-file processing provenance: the stored document and its wire shape (issue #1229).

``media_file.processing_provenance`` holds ``ProcessingProvenance``; it is validated on
write (``services/file_provenance.record_stage``) and again on read, so a malformed row
degrades to "not recorded" instead of reaching the client. ``ProcessingStepOut`` is what
the file detail and file status responses carry: one display-ready row per step.

The stored entry is a closed set of short facts. It can never hold a URL, a key or a
configuration id (``extra="forbid"`` plus the ``://`` refusal below), because the file
responses reach every viewer the file is shared with.
"""

import re
from datetime import datetime
from typing import Literal
from typing import get_args

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator

StepName = Literal[
    "transcription", "diarization", "voiceprints", "summary", "topics", "speaker_names"
]
Where = Literal["server", "cloud"]
Timing = Literal["word", "segment", "none"]
#: Why the engine ran the family it ran (``Provenance.asr_routing_reason``). A closed set, so
#: free text (a "model X is not served" sentence) never reaches the stored document.
RoutingReason = Literal[
    "user_choice",
    "auto_speed",
    "auto_task_translate",
    "auto_vocabulary",
    "auto_language_not_supported",
    "lid_unsupported_language",
    "lid_low_confidence",
    "lid_recheck",
    "parakeet_not_served",
    # Set by the backend, not the engine: translation was asked and the model cannot do it.
    "translate_unsupported",
]
ROUTING_REASONS: tuple[str, ...] = get_args(RoutingReason)
#: ``Provenance.asr_warnings``: a code, optionally followed by ``:<language code>``
#: (``vocabulary_not_applied``, ``language_forced:fr``). Free text never reaches the document.
ASR_WARNING_RE = re.compile(r"[a-z_]{1,40}(:[A-Za-z-]{1,16})?")

#: Processing order, which is also the order the UI lists the steps in.
STEP_ORDER: tuple[StepName, ...] = (
    "transcription",
    "diarization",
    "voiceprints",
    "summary",
    "topics",
    "speaker_names",
)


class ProvenanceEntry(BaseModel):
    """What one completed step recorded. Every field is optional: unknown stays unknown."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=200)
    where: Where | None = None
    engine: str | None = Field(default=None, max_length=32)
    execution: str | None = Field(default=None, max_length=32)
    timing: Timing | None = None
    #: Speaker detection: the granularity speaker turns were merged into the text at.
    merge: Timing | None = None
    #: Transcription: why the engine ran this model family (the engine path only).
    routing: RoutingReason | None = None
    #: Transcription: how the word times were made, ``ctc-align:<repository>@<revision>`` when
    #: forced alignment re-timed them; absent for the recogniser's own.
    word_timing: str | None = Field(default=None, max_length=200)
    #: Speaker detection: how voiceprint windows were cut (``tile_to_10s`` or ``native_length``).
    embed_window_rule: str | None = Field(default=None, max_length=32)
    #: Transcription: what the engine did differently from what was asked.
    asr_warnings: list[str] | None = Field(default=None, max_length=8)
    dims: int | None = Field(default=None, ge=1, le=8192)
    #: Summary step: the note template (``summary_prompt.uuid``) that made it. Read back when a
    #: summary is dispatched again after its own record was cleared (reprocess).
    template_uuid: str | None = Field(default=None, min_length=36, max_length=36)
    completed_at: datetime | None = None

    @field_validator("asr_warnings")
    @classmethod
    def _warning_codes(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not all(ASR_WARNING_RE.fullmatch(w) for w in value):
            raise ValueError("asr_warnings holds codes, not text")
        return value

    @field_validator("provider", "model", "engine", "execution", "word_timing")
    @classmethod
    def _no_urls(cls, value: str | None) -> str | None:
        if value is not None and "://" in value:
            raise ValueError("provenance facts never hold a URL")
        return value


class ProcessingProvenance(BaseModel):
    """The whole stored document."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = 1
    steps: dict[StepName, ProvenanceEntry] = Field(default_factory=dict)


class ProcessingStepOut(BaseModel):
    """One step of how a file was processed, ready to render."""

    step: StepName
    status: Literal["done", "off", "not_run", "not_recorded"] = Field(
        description=(
            "done: the step ran (see provider/model/where); off: skipped by choice; "
            "not_run: recorded run, this step has not completed; not_recorded: the file "
            "was processed before this was tracked"
        )
    )
    recorded: Literal["full", "legacy", "none"] = Field(
        description="full: recorded by the step; legacy: read from older columns; none"
    )
    provider: str | None = Field(default=None, description="Stable provider id")
    provider_display: str | None = Field(default=None, description="Display name")
    model: str | None = None
    where: Where | None = Field(
        default=None, description="Where the step ran; null when not known or not run"
    )
    timing: Timing | None = Field(
        default=None, description="Transcription only: timestamp granularity of the text"
    )
    word_timing: str | None = Field(
        default=None,
        description=(
            "Transcription only, on the engine path: set when forced alignment re-timed the "
            "words (ctc-align:<repository>@<revision>); null when the recogniser's own times stand"
        ),
    )
    asr_warnings: list[str] | None = Field(
        default=None,
        description=(
            "Transcription only, on the engine path: what ran differently from what was asked "
            "(vocabulary_not_applied, language_forced:<asked language code>)"
        ),
    )
    embed_window_rule: str | None = Field(
        default=None,
        description="Speaker detection only, on the engine path: how voiceprint windows were cut",
    )
    routing: RoutingReason | None = Field(
        default=None,
        description=(
            "Transcription only, on the engine path: why this model family ran "
            "(for example lid_unsupported_language: the language is not Parakeet's, so Whisper)"
        ),
    )
