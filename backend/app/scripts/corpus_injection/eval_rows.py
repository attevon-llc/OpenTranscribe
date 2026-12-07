"""Rows that exist only because the eval harness wrote them (issue #403).

The generic segment/duplicate-span construction is shared with the transcript importer
(``app.services.transcript_import.rows``); the ``rag_eval`` block, the injected media type
and the "points at nothing" storage key below are the harness's own.
"""

from __future__ import annotations

import datetime
from typing import Any

from app.core.enums import RecordedDateSource
from app.services.ingest_artifacts.recorded_date import DateCandidate
from app.services.transcript_import.model import MeetingDoc

#: Not a real media type. Deliberately not ``audio/*`` or ``video/*``: the row has
#: no media, and a MIME type claiming otherwise invites a player to try.
INJECTED_CONTENT_TYPE = "text/vnd.opentranscribe.injected-transcript"

#: Marker key written into ``MediaFile.metadata_important``. Anything reading a
#: file's timings should look here first; the manifest is the offline mirror.
RAG_EVAL_KEY = "rag_eval"


def storage_path(user_id: int, file_id: int, meeting_id: str) -> str:
    """A structurally valid storage key that intentionally points at nothing.

    ``MediaFile.storage_path`` is ``NOT NULL`` and nothing validates that the key
    resolves. Mirroring ``utils/filename.get_safe_storage_filename``'s
    ``user_{uid}/file_{fid}/{name}`` shape keeps anything that parses the key
    working, while ``no-media`` in the leaf names the row honestly for a human
    reading the table.
    """
    # Dots are dropped along with separators: a meeting id is attacker-adjacent
    # (it comes from a third-party corpus's filenames) and ".." surviving into a
    # storage key is the kind of thing that is only harmless until someone joins
    # the key onto a filesystem path.
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in meeting_id)[:96]
    return f"user_{user_id}/file_{file_id}/no-media.{safe}.injected"


def eval_metadata(doc: MeetingDoc, seed: str, tool_version: str, digest: str) -> dict[str, Any]:
    """The ``rag_eval`` block stamped onto ``MediaFile.metadata_important``."""
    return {
        RAG_EVAL_KEY: {
            "injected": True,
            "tool_version": tool_version,
            "content_sha256": digest,
            "corpus": doc.corpus,
            "meeting_id": doc.meeting_id,
            "seed": seed,
            "timing_source": doc.timing.source,
            "timing_reference": doc.timing.reference,
            "timing_aligned_turns": doc.timing.aligned_turns,
            "timing_alignment_rate": round(doc.timing.alignment_rate, 4),
            "synthetic_timing_params": doc.timing.params,
            # Read this before computing anything from a segment time.
            "timings_are_measurements": doc.timing.is_real,
            "has_media": False,
            "turn_count": len(doc.turns),
            **doc.extra,
        }
    }


def recorded_date_candidate(doc: MeetingDoc) -> DateCandidate | None:
    """The meeting's own date, as a ``container`` observation — or ``None``.

    **This is the injector doing what ingest does, not the product reading eval
    metadata**, and the distinction is the whole reason this function is here rather
    than in a service. A real upload's recording date comes out of the container
    headers; a row with no media has no container, and the corpus record *is* the
    artifact the date ships in. Writing it at injection time is the analogue of ffprobe
    running at upload time.

    ⚠️ **No product code may read ``metadata_important['rag_eval']['date']``.** That
    block is the evaluation harness's gold source, and a retrieval or aggregation path
    consulting it would be scoring the corpus against its own answer key — the number
    would measure nothing. The date reaches the product the same way a real file's
    does: through ``media_file.recorded_date``, stamped here, with its provenance.

    Returns ``None`` for a corpus that carries no date, which is most of them —
    QMSum's meetings are undated, and they must stay that way rather than acquiring an
    invented one.
    """
    raw = str(doc.extra.get("date") or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.date.fromisoformat(raw)
    except ValueError:
        # A corpus whose date field is not an ISO date is a corpus we cannot date. Say
        # nothing rather than guess a format — the same rule the filename source follows.
        return None
    return DateCandidate(
        source=RecordedDateSource.CONTAINER,
        date=datetime.datetime(parsed.year, parsed.month, parsed.day, tzinfo=datetime.UTC),
        confidence=1.0,
        evidence=f"{doc.corpus} corpus record: date={raw}",
    )
