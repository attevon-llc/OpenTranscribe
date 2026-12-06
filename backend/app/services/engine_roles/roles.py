"""The engine roles backend work depends on, named by the engine's contract feature.

The value of each role is the feature the engine advertises for it (``ot_engine_proto::FEATURES``,
``engine/crates/ot-engine-text/src/roles.rs``), so a role read from the engine's health JSON and a
role stored on a waiting ``Task`` row are the same string. The label is the English display
name; the SPA translates by the role key (``engineRoles.<key>`` in every locale).
"""

from __future__ import annotations

import enum
from typing import Final


class EngineRole(enum.StrEnum):
    """One capability of the engine that a task waits on."""

    TEXT_EMBED = "text.embed"
    TEXT_RERANK = "text.rerank"
    TEXT_CLASSIFY = "text.classify"
    TEXT_NER = "text.ner"
    TEXT_PII = "text.pii"
    TEXT_SENTENCES = "text.sentences"
    JOBS_ASR = "jobs.asr"
    JOBS_DIARIZE = "jobs.diarize"
    VOICEPRINT_EMBED = "embed.windows"


ROLE_LABELS: Final[dict[EngineRole, str]] = {
    EngineRole.TEXT_EMBED: "search embeddings",
    EngineRole.TEXT_RERANK: "search reranking",
    EngineRole.TEXT_CLASSIFY: "toxicity detection",
    EngineRole.TEXT_NER: "entity recognition",
    EngineRole.TEXT_PII: "PII detection",
    EngineRole.TEXT_SENTENCES: "sentence splitting",
    EngineRole.JOBS_ASR: "transcription",
    EngineRole.JOBS_DIARIZE: "speaker detection",
    EngineRole.VOICEPRINT_EMBED: "voiceprints",
}

#: Short names an engine may use for a text role in its health JSON (``Role`` without ``text.``).
_ALIASES: Final[dict[str, EngineRole]] = {
    role.value.split(".", 1)[1]: role for role in EngineRole if role.value.startswith("text.")
}


def role_from_wire(key: str) -> EngineRole | None:
    """The role a health-JSON key names (``"text.embed"`` or ``"embed"``), else None."""
    try:
        return EngineRole(key)
    except ValueError:
        return _ALIASES.get(key)
