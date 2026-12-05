"""What happens to a chat answer when a recording it drew on is destroyed (issue #1213).

The written policy (owner decision, 2026-12; GDPR Art. 17(1)-(2) for the erasure tier):

* **Ordinary delete** (interactive, bulk, trash purge, retention, account removal): the answer
  text is KEPT and marked ``source_deleted``. The reader's history with the assistant is their
  own record; the UI says the source is gone.
* **GDPR erasure**: the answer is WITHDRAWN. ``content`` and ``reasoning_content`` are emptied
  in the same transaction as the file row delete, so a derived copy of the erased personal data
  does not outlive it. The user's own question stays. Nothing can weaken this tier.
* **Takedown (quarantine)**: reversible, so nothing is rewritten. A message that drew on a
  quarantined recording reads as withdrawn for every reader except a takedown reviewer, and
  reads normally again once the takedown is lifted.
* A conversation whose whole scope was destroyed is refused with 409 ``chat_scope_unavailable``
  (``context_resolver``); its scope keeps the dead UUIDs, which identify nothing.

``state_for`` is the one place a trigger becomes an action. No FastAPI import here; the SQL is
``message_source_queries``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN
from app.services.chat import message_source_queries as queries


class DestroyTrigger(StrEnum):
    """Why a recording is being destroyed, as far as derived chat answers care."""

    ORDINARY = "ordinary"
    ERASURE = "erasure"


@dataclass(frozen=True)
class DerivedMessageResult:
    """How many answers one destroy reached. Counts only."""

    marked: int = 0
    withdrawn: int = 0


def state_for(trigger: DestroyTrigger) -> str:
    """The state a destroy with this trigger gives the answers derived from the file.

    Anything but an explicit ordinary delete withdraws: an unmapped trigger must fail toward the
    stronger action, never fall through to the weaker one.
    """
    return SOURCE_STATE_DELETED if trigger == DestroyTrigger.ORDINARY else SOURCE_STATE_WITHDRAWN


def apply_on_destroy(
    db: Session, file_ids: list[int], *, trigger: DestroyTrigger
) -> DerivedMessageResult:
    """Apply the policy to every answer derived from ``file_ids``. Does not commit.

    Must run in the transaction that deletes the file rows and BEFORE the delete: the delete
    NULLs ``chat_message_source.media_file_id``, after which these files can no longer be found.
    One statement for the whole list.
    """
    if not file_ids:
        return DerivedMessageResult()
    if state_for(trigger) == SOURCE_STATE_WITHDRAWN:
        return DerivedMessageResult(withdrawn=queries.withdraw_messages_for_files(db, file_ids))
    return DerivedMessageResult(marked=queries.mark_messages_for_files(db, file_ids))


def reconcile_orphaned_sources(db: Session) -> int:
    """Mark answers whose source was destroyed without the hook (the daily sweep). No commit.

    Uses the ordinary tier: every erasure path runs the hook in its own transaction, so an
    orphan found here was not an erasure.
    """
    return queries.mark_orphaned_messages(db)


def read_view(
    content: str,
    reasoning_content: str | None,
    source_state: str | None,
    *,
    hidden_by_takedown: bool,
) -> tuple[str, str | None, str | None]:
    """``(content, reasoning_content, source_state)`` as a reader may see them.

    A withdrawn message reads empty even if text somehow survived in the row; a message whose
    source is under takedown reads as withdrawn without the row being touched.
    """
    if hidden_by_takedown or source_state == SOURCE_STATE_WITHDRAWN:
        return "", None, SOURCE_STATE_WITHDRAWN
    return content, reasoning_content, source_state
