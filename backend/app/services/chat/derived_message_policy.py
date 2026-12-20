"""What happens to a chat answer when a recording it drew on is destroyed (issue #1213).

The written policy (owner decision, 2026-12; GDPR Art. 17(1)-(2) for the erasure tier):

* **Ordinary delete** (interactive, bulk, trash purge, retention, account removal): the answer
  text is KEPT and marked ``source_deleted``. The reader's history with the assistant is their
  own record; the UI says the source is gone.
* **GDPR erasure and removal under an upheld takedown** (the legal tier, ``ERASURE`` and
  ``LEGAL_REMOVAL``): everything derived from the recording goes in the same
  transaction as the file row delete, so a derived copy of the erased personal data does not
  outlive it. The answer is WITHDRAWN: ``content`` and ``reasoning_content`` are emptied and
  ``msg_metadata`` is cut to the count and timing keys of ``metadata_policy`` (the speaker names,
  rewritten query and plan go), and so is an answer that only REPLAYED a withdrawn one as history (it inherits the earlier answer's sources,
  ``message_source_queries.inherit_message_sources``). The recording is removed from every
  conversation and project scope that named it, and a scope left with nothing is stamped
  ``scope_withdrawn_at`` so it is refused (409) rather than widened to "all accessible". The
  retrieval cache is invalidated (an entry unreachable within 300 s otherwise). The user's own
  question stays. Nothing can weaken this tier.
* **Takedown (quarantine)**: reversible, so nothing is rewritten. A message that drew on a
  quarantined recording reads as withdrawn (text, reasoning and derived diagnostics) for every reader
  except a takedown reviewer, is never replayed to the model as history, is never exported, and
  reads normally again once the takedown is lifted.
* A conversation whose whole scope was destroyed by an ordinary delete is refused with 409
  ``chat_scope_unavailable`` (``context_resolver``); its scope keeps the dead UUIDs, which
  identify nothing and match nothing.

Which tier a destroy takes is decided where it is called: every call to ``purge_media_file`` or
``apply_on_destroy`` is listed with its trigger in
``tests/unit/chat/test_destroy_trigger_call_sites.py``, so a new destroy path cannot be added
without that decision.

``state_for`` is the one place a trigger becomes an action. No FastAPI import here; the SQL is
``message_source_queries``.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session

from app.models.chat import ROLE_ASSISTANT
from app.models.chat import ROLE_USER
from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN
from app.services.chat import message_source_queries as queries
from app.services.chat.metadata_policy import without_derived_text


class DestroyTrigger(StrEnum):
    """Why a recording is being destroyed, as far as derived chat answers care."""

    ORDINARY = "ordinary"
    ERASURE = "erasure"
    #: An administrator removed a recording whose takedown was upheld
    #: (``takedown_removal.remove_file``): the file and what derives from it go together.
    LEGAL_REMOVAL = "legal_removal"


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
    db: Session,
    file_ids: list[int],
    *,
    trigger: DestroyTrigger,
    file_uuids: Sequence[str] = (),
) -> DerivedMessageResult:
    """Apply the policy to every answer derived from ``file_ids``. Does not commit.

    Must run in the transaction that deletes the file rows and BEFORE the delete: the delete
    NULLs ``chat_message_source.media_file_id``, after which these files can no longer be found.
    One statement per table for the whole list. The legal tier also strips the recordings from
    the scopes, which name them by public uuid, so it needs ``file_uuids``.

    Raises:
        ValueError: The legal tier was asked to run without ``file_uuids``. The destroy fails
            visibly rather than leaving the scopes naming an erased recording.
    """
    if not file_ids:
        return DerivedMessageResult()
    if state_for(trigger) != SOURCE_STATE_WITHDRAWN:
        return DerivedMessageResult(marked=queries.mark_messages_for_files(db, file_ids))
    if not file_uuids:
        raise ValueError("a legal-tier destroy must name file_uuids to strip from the scopes")
    from app.services.chat.retrieval_cache import bump_corpus_version

    withdrawn = queries.withdraw_messages_for_files(db, file_ids)
    queries.strip_scope_files(db, file_uuids)
    # Cached retrievals can quote the recording for up to their 300 s lifetime; the chunk index
    # delete bumps this as well, and the legal tier does not depend on that.
    bump_corpus_version()
    return DerivedMessageResult(withdrawn=withdrawn)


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
    msg_metadata: dict[str, Any] | None,
    *,
    hidden_by_takedown: bool,
) -> tuple[str, str | None, str | None, dict[str, Any] | None]:
    """``(content, reasoning_content, source_state, msg_metadata)`` as a reader may see them.

    A withdrawn message reads empty even if text survived in the row; a message whose source is
    under takedown reads as withdrawn without the row being touched. Either way the metadata keeps
    only the count and timing keys (``metadata_policy``), a copy: the stored dict is never changed.
    """
    if hidden_by_takedown or source_state == SOURCE_STATE_WITHDRAWN:
        return "", None, SOURCE_STATE_WITHDRAWN, without_derived_text(msg_metadata)
    return content, reasoning_content, source_state, msg_metadata


def history_view(rows: Sequence[Any], *, hidden_ids: Collection[int]) -> list[Any]:
    """The rows of a conversation's history that may be replayed to the model, oldest first.

    Drops an answer that was withdrawn, one that drew on a recording now under takedown
    (``hidden_ids``) and any row with no text: the model must not be handed text the reader
    can no longer see. The question a dropped answer replied to goes with it, so the replay
    never carries two user turns in a row. Takedown reviewers get no exemption, because a
    reviewer is not who the replay is for.
    """
    kept: list[Any] = []
    for row in rows:
        withheld = (
            not row.content or row.source_state == SOURCE_STATE_WITHDRAWN or row.id in hidden_ids
        )
        if row.role == ROLE_ASSISTANT and withheld:
            if kept and kept[-1].role == ROLE_USER:
                kept.pop()
        elif not withheld:
            kept.append(row)
    return kept
