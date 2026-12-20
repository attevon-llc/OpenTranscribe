"""One batch of the derived-answer provenance backfill (issue #1213).

Answers persisted before ``inherit_message_sources`` existed link only to the recordings they drew
on themselves, so erasing a recording missed a later answer that only replayed the earlier one.
A batch covers the next ``batch_size`` conversations by id and, in this order: adds the inherited
links, withdraws the later answers of a conversation where an erasure already ran, and cuts every
withdrawn answer's metadata to the count and timing keys. Idempotent; the caller commits once per
batch and keeps the cursor (``tasks/chat/source_backfill``). No Celery or FastAPI import.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.services.chat import source_backfill_queries as queries


@dataclass(frozen=True)
class BatchResult:
    """What one batch covered and changed. Counts only."""

    last_id: int
    has_more: bool
    conversations: int = 0
    inherited: int = 0
    withdrawn: int = 0
    stripped: int = 0


def run_batch(db: Session, after_id: int, batch_size: int) -> BatchResult:
    """Backfill the next ``batch_size`` conversations above ``after_id``. Does not commit."""
    ids = queries.conversation_ids_after(db, after_id, batch_size + 1)
    window = ids[:batch_size]
    if not window:
        return BatchResult(last_id=after_id, has_more=False)
    upto = window[-1]
    return BatchResult(
        last_id=upto,
        has_more=len(ids) > batch_size,
        conversations=len(window),
        inherited=queries.inherit_earlier_sources(db, after_id, upto),
        withdrawn=queries.withdraw_after_withdrawn(db, after_id, upto),
        stripped=queries.strip_withdrawn_metadata(db, after_id, upto),
    )
