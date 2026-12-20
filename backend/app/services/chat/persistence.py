"""Persist, meter and audit one finished (or torn-down) chat turn.

Runs from ``stream_reply``'s shielded ``finally``, so every step is individually
contained: a failure here must never mask the turn's real outcome. The audit record
carries metadata only, never message content.

``_finalize_turn`` is called through ``service.py``'s module globals (from
``ChatService.stream_reply``), which is where tests patch it.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from app.core.threadpool import run_in_chat_thread
from app.models.chat import ROLE_ASSISTANT
from app.services.chat import chat_evidence_queries as evidence_queries
from app.services.chat import citations as citations_mod
from app.services.chat import limits
from app.services.chat import message_source_queries
from app.services.chat.chat_metadata_budget import cap_msg_metadata
from app.services.chat.hooks import ChatCompletionContext
from app.services.chat.hooks import fire_message_complete
from app.services.chat.turn import ChatTurn
from app.services.redaction.llm_guard import is_local_provider_async

if TYPE_CHECKING:
    from app.services.llm.llm_types import TurnAccountingLLM

logger = logging.getLogger(__name__)


TITLE_MAX_CHARS = 60


def _title_from(question: str) -> str:
    """Derive a conversation title from its opening question."""
    clean = " ".join(question.split())
    if len(clean) <= TITLE_MAX_CHARS:
        return clean
    cut = clean[:TITLE_MAX_CHARS]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut + "…"


async def _finalize_turn(
    *,
    turn: ChatTurn,
    llm: TurnAccountingLLM,
    messages: list[dict[str, str]],
    masked_count: int,
    conversation_id: int,
    conversation_uuid: str,
    assistant_message_uuid: str,
    user_id: int,
    organization_id: int | None,
    is_first_exchange: bool,
    question: str,
    started: float,
    use_context: bool,
) -> None:
    """Persist, meter and audit one turn. Safe to call during teardown.

    Called from the streaming generator's ``finally`` so a cancelled or
    disconnected stream still records what it produced. Every step is
    individually contained: a failure here must never propagate into the
    teardown path and mask the original exception.
    """
    # Token fallback for providers that report nothing (notably "custom"
    # OpenAI-clones, which can't be sent stream_options.include_usage).
    if turn.prompt_tokens is None and turn.completion_tokens is None:
        try:
            turn.prompt_tokens = await run_in_chat_thread(
                llm.estimate_tokens, "".join(m["content"] for m in messages)
            )
            # Reasoning counts, even though it is not the answer (issue #439). The
            # model generated and was billed for those tokens; separating them out
            # of `answer` so they stop rendering must not also delete them from the
            # meter. Providers that report usage already include them.
            turn.completion_tokens = await run_in_chat_thread(
                llm.estimate_tokens, turn.answer + turn.reasoning
            )
            turn.tokens_estimated = True
        except Exception:
            logger.exception("Token estimation failed")

    turn.total_tokens = (turn.prompt_tokens or 0) + (turn.completion_tokens or 0)
    turn.metadata.setdefault("timings_ms", {})["total"] = int((time.monotonic() - started) * 1000)
    used_citations = citations_mod.extract_used_citations(turn.answer, turn.offered_citations)

    try:
        turn.title = await run_in_chat_thread(
            _persist_reply,
            conversation_id,
            assistant_message_uuid,
            turn,
            used_citations,
            turn.total_tokens,
            llm,
            is_first_exchange,
            question,
        )
    except Exception:
        logger.exception("Failed to persist chat reply %s", assistant_message_uuid)

    await run_in_chat_thread(limits.clear_cancel, assistant_message_uuid)

    # Off the loop: classifying a saved `custom`/`vllm`/`ollama` endpoint may resolve its
    # hostname, and a slow DNS zone would otherwise stall every stream in the process.
    local = await is_local_provider_async(getattr(llm, "config", None))

    try:
        await run_in_chat_thread(
            fire_message_complete,
            ChatCompletionContext(
                conversation_uuid=conversation_uuid,
                message_uuid=assistant_message_uuid,
                user_id=user_id,
                organization_id=organization_id,
                provider=str(llm.config.provider.value),
                model=str(llm.config.model),
                prompt_tokens=turn.prompt_tokens or 0,
                completion_tokens=turn.completion_tokens or 0,
                total_tokens=turn.total_tokens,
                tokens_estimated=turn.tokens_estimated,
                retrieved_chunks=masked_count,
                success=not turn.error,
                cache_read_tokens=turn.cache_read_tokens or 0,
                cache_write_tokens=turn.cache_write_tokens or 0,
                use_context=use_context,
                local=local,
                llm_config_id=getattr(llm.config, "config_id", None),
            ),
        )
    except Exception:  # hooks are contained by contract
        logger.exception("Chat completion hook raised past its guard")

    await run_in_chat_thread(
        _audit_message,
        user_id=user_id,
        organization_id=organization_id,
        conversation_uuid=conversation_uuid,
        message_uuid=assistant_message_uuid,
        llm=llm,
        turn=turn,
        chunk_count=masked_count,
        total_tokens=turn.total_tokens,
    )


def _persist_reply(
    conversation_id: int,
    assistant_message_uuid: str,
    turn: ChatTurn,
    used_citations: list[dict],
    total_tokens: int,
    llm: TurnAccountingLLM,
    is_first_exchange: bool,
    question: str,
) -> str | None:
    """Write the assistant message and bump the conversation. Returns a new title, if set.

    A conversation can legitimately vanish while a turn is still streaming — the
    same user deleting it from another tab, or (in tests) a teardown fixture
    deleting it the moment the test that created it finishes, without waiting
    for a still-in-flight SSE stream to settle. Neither is a bug in the
    persistence path; a stream that outlives the conversation it writes to is
    an ordinary consequence of streaming being concurrent with everything else
    a user can do. So this treats "conversation is gone" as an expected abort,
    not an error: it checks first (the common case, avoiding a doomed INSERT
    and its full-transaction rollback entirely) and still degrades gracefully
    if the conversation is deleted in the narrow window between that check and
    commit (the `IntegrityError` safety net below) — never let either surface
    as the unhandled `chat_message_conversation_id_fkey` ForeignKeyViolation
    the caller would otherwise log as an unexplained error.
    """
    import uuid as uuid_pkg
    from datetime import UTC
    from datetime import datetime

    from sqlalchemy.exc import IntegrityError

    from app.db.session_utils import session_scope
    from app.models.chat import ChatMessage

    title: str | None = None
    try:
        with session_scope() as db:
            conversation = evidence_queries.get_conversation(db, conversation_id)
            if conversation is None:
                logger.info(
                    "Abandoning persistence of chat reply %s: conversation %s no longer "
                    "exists (deleted while the turn was streaming)",
                    assistant_message_uuid,
                    conversation_id,
                )
                return None

            message = ChatMessage(
                uuid=uuid_pkg.UUID(assistant_message_uuid),
                conversation_id=conversation_id,
                role=ROLE_ASSISTANT,
                content=turn.answer,
                reasoning_content=turn.reasoning or None,
                citations=used_citations or None,
                msg_metadata=cap_msg_metadata(turn.metadata) or None,
                prompt_tokens=turn.prompt_tokens,
                completion_tokens=turn.completion_tokens,
                total_tokens=total_tokens,
                tokens_estimated=turn.tokens_estimated,
                provider=str(llm.config.provider.value),
                model=str(llm.config.model),
                status=turn.status(),
                error=turn.error,
            )
            db.add(message)
            # The recordings this answer drew on, cited or only offered, in the same
            # transaction: an answer never exists without its provenance (issue #1213).
            pairs = citations_mod.provenance_pairs(
                turn.offered_citations, used_citations, turn.overview_file_uuids
            )
            if pairs or turn.history_message_ids:
                db.flush()
            if pairs:
                message_source_queries.insert_message_sources(db, int(message.id), pairs)
            # Also the recordings the replayed history drew on: its wording shaped this answer
            # (issue #1213). After the own links, so a source this answer cited keeps its flag.
            if turn.history_message_ids:
                message_source_queries.inherit_message_sources(
                    db, int(message.id), turn.history_message_ids
                )
            # An erasure can commit between the turn reading its inputs and this write; the
            # reply did not exist for it to reach, so it is checked here, in the same
            # transaction as the insert (issue #1213).
            if (
                pairs or turn.history_message_ids
            ) and message_source_queries.sources_erased_meanwhile(
                db, turn.history_message_ids, [file_uuid for file_uuid, _ in pairs]
            ):
                message_source_queries.withdraw_message(db, int(message.id))
                logger.warning(
                    "Withdrew chat reply %s: a recording it used was destroyed while it streamed",
                    assistant_message_uuid,
                )

            conversation.last_message_at = datetime.now(UTC)
            if is_first_exchange and not conversation.title:
                title = _title_from(question)
                conversation.title = title
    except IntegrityError as exc:
        # The existence check above closes most of the window, but not a delete
        # landing between that SELECT and this transaction's commit. Narrowed to
        # IntegrityError specifically (not a bare except) so a genuinely
        # unexpected persistence failure still surfaces loudly to the caller.
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None) or ""
        if constraint.startswith("chat_message_source"):
            # An erasure locked and deleted a recording first, so the source link had nothing to
            # point at: the reply drew on erased content and must not be written (issue #1213).
            logger.warning(
                "Dropped chat reply %s: a recording it used was erased while it streamed (%s)",
                assistant_message_uuid,
                exc.__class__.__name__,
            )
            return None
        logger.info(
            "Abandoning persistence of chat reply %s: conversation %s was deleted mid-persist (%s)",
            assistant_message_uuid,
            conversation_id,
            exc.__class__.__name__,
        )
        return None
    return title


def _audit_message(
    *,
    user_id: int,
    organization_id: int | None,
    conversation_uuid: str,
    message_uuid: str,
    llm: TurnAccountingLLM,
    turn: ChatTurn,
    chunk_count: int,
    total_tokens: int,
) -> None:
    """Record the exchange on the compliance trail — metadata only, never content."""
    try:
        from app.auth.audit import audit_logger
        from app.auth.audit_events import AuditEventType
        from app.auth.audit_events import AuditOutcome

        audit_logger.log(
            event_type=AuditEventType.CHAT_MESSAGE_SEND,
            outcome=AuditOutcome.FAILURE if turn.error else AuditOutcome.SUCCESS,
            user_id=user_id,
            organization_id=organization_id,
            error_code=turn.error_code,
            details={
                "conversation_uuid": conversation_uuid,
                "message_uuid": message_uuid,
                "provider": str(llm.config.provider.value),
                "model": str(llm.config.model),
                "retrieved_chunks": chunk_count,
                "total_tokens": total_tokens,
                "tokens_estimated": turn.tokens_estimated,
                "finish_reason": turn.finish_reason,
            },
        )
    except Exception:  # auditing must not break delivery
        logger.exception("Chat audit write failed")
