"""Which note template a summary was made with, and which one to reuse when it is made again.

A summary records the template that produced it (:func:`template_stamp`, written into
``summary_data.metadata.template`` by ``tasks/summarization._persist_summary``). Every path that
dispatches a summary without a person choosing a template (retry, bulk action, reprocess,
stuck-file recovery) asks :func:`template_for_redispatch` and passes the answer as
``prompt_uuid``, so the second summary of a file is made with the template of the first, not with
whatever the owner's default has become (the v0.10.0 design notes).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.prompt import SummaryPrompt
from app.models.prompt import prompt_text_sha256
from app.services.summaries.summary_prompt_queries import collection_default_prompt_uuid
from app.services.summaries.summary_prompt_queries import prompt_text_digest_by_uuid
from app.services.summaries.summary_prompt_queries import usable_prompt_uuids


def template_stamp(prompt: SummaryPrompt) -> dict[str, str | None]:
    """The facts a summary keeps about its template: who it was and what its text hashed to.

    The digest is the stored one (the ORM restamps it on every write of the text) and is
    computed from the text only for a row that predates the column.
    """
    digest = prompt.prompt_text_sha256 or prompt_text_sha256(str(prompt.prompt_text))
    return {
        "uuid": str(prompt.uuid),
        "name": str(prompt.name),
        "content_type": prompt.content_type,
        "prompt_text_sha256": digest,
    }


def stamped_template_uuid(summary_data: Mapping[str, Any] | None) -> str | None:
    """The template uuid a stored summary names in ``metadata.template``, if any."""
    metadata = (summary_data or {}).get("metadata")
    template = metadata.get("template") if isinstance(metadata, Mapping) else None
    found = template.get("uuid") if isinstance(template, Mapping) else None
    return found if isinstance(found, str) and found else None


def template_is_outdated(db: Session, summary_data: Mapping[str, Any] | None) -> bool | None:
    """Say whether the template was edited after this summary was made (decision D10: disclose only).

    ``True`` when the digest stamped into the summary differs from the template's text digest now;
    ``False`` when they match; ``None`` when it cannot be said (no stamp, a template that is gone,
    or a row without a digest). Nothing regenerates because of the answer.
    """
    metadata = (summary_data or {}).get("metadata")
    stamp = metadata.get("template") if isinstance(metadata, Mapping) else None
    if not isinstance(stamp, Mapping):
        return None
    stamped, uuid = stamp.get("prompt_text_sha256"), stamp.get("uuid")
    if not (isinstance(stamped, str) and isinstance(uuid, str) and uuid):
        return None
    current = prompt_text_digest_by_uuid(db, uuid)
    return None if current is None else current != stamped


def recorded_template_uuid(processing_provenance: Mapping[str, Any] | None) -> str | None:
    """The template uuid the file's provenance records for its summary step, if any.

    This outlives the summary itself: reprocess clears ``summary_data`` before it dispatches, but
    the provenance document is only restarted by a new transcription run.
    """
    steps = (processing_provenance or {}).get("steps")
    entry = steps.get("summary") if isinstance(steps, Mapping) else None
    found = entry.get("template_uuid") if isinstance(entry, Mapping) else None
    return found if isinstance(found, str) and found else None


def template_for_redispatch(db: Session, media_file: MediaFile) -> str | None:
    """The ``prompt_uuid`` to hand a summary task that nobody chose a template for.

    Order: the template the file's current summary names, then the one its provenance recorded
    for the summary step (reprocess clears the summary first, the provenance survives), then the
    default of the file's first collection. A candidate counts only while it is active and its owner-of-the-file may still
    run it (the resolver's own rule), so a template that was deleted, deactivated or unshared
    since falls through to the next. ``None`` means "no template to pin": the worker then
    resolves the owner's own default, which is the third step of the order.

    Call it BEFORE anything clears ``summary_data`` (a retry resets the summary first).
    """
    candidates = [
        c
        for c in (
            stamped_template_uuid(media_file.summary_data),
            recorded_template_uuid(media_file.processing_provenance),
            collection_default_prompt_uuid(db, int(media_file.id)),
        )
        if c
    ]
    usable = usable_prompt_uuids(db, candidates, int(media_file.user_id))
    return next((c for c in candidates if str(c) in usable), None)
