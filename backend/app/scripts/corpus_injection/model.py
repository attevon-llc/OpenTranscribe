"""Eval-harness records: what a corpus is and what one injection run wrote.

The transcript model itself (``Turn``, ``MeetingDoc``, timings) lives in
``app.services.transcript_import.model`` because the transcript importer shares it;
these two are specific to the RAG-evaluation manifest and stay with the harness.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import Any


@dataclass(slots=True)
class CorpusInfo:
    """Static description of a corpus, recorded in the run manifest."""

    key: str
    name: str
    version: str  # pinned commit / release id — whatever identifies THIS copy
    license_tier: str  # "A" publishable, "B" internal-only (see NAS README)
    root: str
    citation: str = ""


@dataclass(slots=True)
class InjectionRecord:
    """One row of the run manifest — what actually landed in the database."""

    corpus: str
    meeting_id: str
    file_uuid: str
    media_file_id: int
    title: str
    turn_count: int
    segment_count: int
    word_count: int
    speaker_count: int
    duration_seconds: float
    timing_source: str
    timing_reference: str | None
    timing_aligned_turns: int
    timing_alignment_rate: float
    synthetic_timing_params: dict[str, Any] | None
    content_sha256: str
    language: str
    action: str  # "created" | "updated" | "skipped" | "dry-run"
    index_task_id: str | None = None
    #: Set when the owner masks and a detection scan was queued. ``None`` means no
    #: scan was needed (redaction off for the owner) or the run was rows-only — not
    #: that one was skipped by mistake. See ``injector.dispatch_redaction``.
    redaction_task_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
