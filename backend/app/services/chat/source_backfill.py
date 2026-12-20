"""One batch of the derived-answer provenance backfill (issue #1213).

Answers persisted before ``inherit_message_sources`` existed link only to the recordings they drew
on themselves, so erasing a recording missed a later answer that only replayed the earlier one.
A batch covers the next ``batch_size`` conversations by id, but stops before the conversation that
would take it past ``max_messages`` messages (always at least one conversation), so a few huge
conversations cannot make one long transaction. Within it, in this order: adds the inherited
links, withdraws the later answers of a conversation where an erasure already ran, and cuts every
withdrawn answer's metadata to the count and timing keys. Idempotent; the caller commits once per
batch and keeps the cursor (``tasks/chat/source_backfill``). No Celery or FastAPI import.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.services.chat import source_backfill_queries as queries

#: Messages one batch may cover. The inherit join is quadratic in one conversation's answers, so a
#: single conversation over the cap is still processed alone (it cannot be split by id).
MAX_MESSAGES_PER_BATCH = 20_000


@dataclass(frozen=True)
class BatchResult:
    """What one batch covered and changed. Counts only."""

    last_id: int
    has_more: bool
    conversations: int = 0
    inherited: int = 0
    withdrawn: int = 0
    stripped: int = 0


def _window(sizes: list[tuple[int, int]], batch_size: int, max_messages: int) -> list[int]:
    """The leading conversations that fit the batch size and the message cap (at least one)."""
    window: list[int] = []
    messages = 0
    for conversation_id, count in sizes[:batch_size]:
        if window and messages + count > max_messages:
            break
        window.append(conversation_id)
        messages += count
    return window


def run_batch(
    db: Session, after_id: int, batch_size: int, max_messages: int = MAX_MESSAGES_PER_BATCH
) -> BatchResult:
    """Backfill the next conversations above ``after_id``. Does not commit."""
    sizes = queries.conversation_sizes_after(db, after_id, batch_size + 1)
    window = _window(sizes, batch_size, max_messages)
    if not window:
        return BatchResult(last_id=after_id, has_more=False)
    upto = window[-1]
    return BatchResult(
        last_id=upto,
        has_more=len(sizes) > len(window),
        conversations=len(window),
        inherited=queries.inherit_earlier_sources(db, after_id, upto),
        withdrawn=queries.withdraw_after_withdrawn(db, after_id, upto),
        stripped=queries.strip_withdrawn_metadata(db, after_id, upto),
    )
