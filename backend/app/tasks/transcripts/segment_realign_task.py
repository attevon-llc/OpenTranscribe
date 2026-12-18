"""Re-align the word timings of a transcript segment whose text was edited (E-2 part 2).

``update_single_transcript_segment`` clears ``segment.words`` because they describe the old
text. This task asks the engine to force-align the new text against the segment's audio and
stores the words; when that cannot be done (alignment off for the language, an engine without
``media.align``, words that do not cover the text, retries spent) it stores the empty-list
marker ``NOT_REALIGNED`` and logs why. Media redaction trusts only aligned timings
(``spans.strict_word_offsets``), so an unaligned segment is refused or widened there, never
muted on a guess. **cpu** queue: the work is one engine call, the audio decode is the engine's.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.celery import celery_app
from app.core.constants.engine_roles import FORCED_ALIGNMENT_LANGUAGES_KEY
from app.core.queues import CPUPriority
from app.core.task_policy import TransientTask
from app.db.session_utils import session_scope
from app.engine_client.config import parse_alignment_languages
from app.engine_client.errors import EngineError
from app.services.system.system_settings_service import get_settings_map
from app.services.transcripts.transcript_realign import repository
from app.services.transcripts.transcript_realign.realign import NOT_REALIGNED
from app.services.transcripts.transcript_realign.realign import Outcome
from app.services.transcripts.transcript_realign.realign import realign

logger = logging.getLogger(__name__)

MAX_RETRIES = 3


@celery_app.task(
    bind=True,
    name="realign_edited_segment",
    base=TransientTask,
    priority=CPUPriority.USER_TRIGGERED,
    max_retries=MAX_RETRIES,
    default_retry_delay=10,
)
def realign_edited_segment(self: Any, segment_uuid: str) -> dict[str, Any]:
    """Store engine word timings for the segment, or the "not re-aligned" marker."""
    with session_scope() as db:
        target = repository.read_target(db, segment_uuid)
        languages = parse_alignment_languages(
            get_settings_map(db, [FORCED_ALIGNMENT_LANGUAGES_KEY]).get(
                FORCED_ALIGNMENT_LANGUAGES_KEY
            )
        )
    if target is None or not target.words_cleared:
        return {"status": "skipped", "segment": segment_uuid}
    try:
        outcome = realign(target, languages)
    except EngineError as exc:
        if self.request.retries >= MAX_RETRIES:
            outcome = Outcome(
                NOT_REALIGNED, f"the engine failed {MAX_RETRIES + 1} times ({type(exc).__name__})"
            )
        else:
            raise self.retry(exc=exc, countdown=exc.retry_after_s or 10) from exc
    with session_scope() as db:
        written = repository.write_words(db, target, outcome.words)
    if outcome.reason:
        logger.warning("segment %s not re-aligned: %s", segment_uuid, outcome.reason)
    return {
        "status": "aligned" if outcome.aligned else "not_realigned",
        "written": written,
        "reason": outcome.reason,
    }
