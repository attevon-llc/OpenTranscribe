"""The system prompts seeded at startup: one registry, read by ``initial_data`` and the tests.

``envelope_version`` marks a curated note template, whose summaries are completed to the six
envelope keys (``services/summary_envelope``). A prompt that is not a summary style (speaker
identification) carries none.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core import default_prompts as base
from app.core import note_template_prompts as notes
from app.core.prompt_content_types import ALLOWED_CONTENT_TYPES

#: The envelope the curated prompts below promise (``summary_envelope.ENVELOPE_KEYS``).
ENVELOPE_V1 = 1


@dataclass(frozen=True)
class PromptSeed:
    """One system default prompt."""

    name: str
    description: str
    prompt_text: str
    content_type: str
    envelope_version: int | None = None

    def __post_init__(self) -> None:
        """Refuse a content type the prompts API would reject, so a typo fails at import."""
        if self.content_type not in ALLOWED_CONTENT_TYPES:
            raise ValueError(f"seed {self.name!r} has unknown content_type {self.content_type!r}")


SYSTEM_PROMPT_SEEDS: tuple[PromptSeed, ...] = (
    PromptSeed(
        base.UNIVERSAL_CONTENT_ANALYZER_NAME,
        base.UNIVERSAL_CONTENT_ANALYZER_DESCRIPTION,
        base.UNIVERSAL_CONTENT_ANALYZER_PROMPT,
        "general",
        ENVELOPE_V1,
    ),
    PromptSeed(
        base.SPEAKER_IDENTIFICATION_NAME,
        base.SPEAKER_IDENTIFICATION_DESCRIPTION,
        base.SPEAKER_IDENTIFICATION_PROMPT,
        "speaker_identification",
    ),
    PromptSeed(
        base.QA_PANEL_NAME,
        base.QA_PANEL_DESCRIPTION,
        base.QA_PANEL_PROMPT,
        "qa_panel",
        ENVELOPE_V1,
    ),
    PromptSeed(
        notes.MEETING_NAME,
        notes.MEETING_DESCRIPTION,
        notes.MEETING_PROMPT,
        "meeting",
        ENVELOPE_V1,
    ),
    PromptSeed(
        notes.STANDUP_NAME,
        notes.STANDUP_DESCRIPTION,
        notes.STANDUP_PROMPT,
        "standup",
        ENVELOPE_V1,
    ),
    PromptSeed(
        notes.ONE_ON_ONE_NAME,
        notes.ONE_ON_ONE_DESCRIPTION,
        notes.ONE_ON_ONE_PROMPT,
        "one_on_one",
        ENVELOPE_V1,
    ),
    PromptSeed(
        notes.INTERVIEW_NAME,
        notes.INTERVIEW_DESCRIPTION,
        notes.INTERVIEW_PROMPT,
        "interview",
        ENVELOPE_V1,
    ),
)
