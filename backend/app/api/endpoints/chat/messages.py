"""Chat messages: history, streaming send, regenerate, cancel, context estimate.

The send endpoint is the feature's hot path. Everything that can fail cleanly —
authorization, rate limits, quota, LLM availability, scope resolution — is
resolved BEFORE the ``StreamingResponse`` is constructed, so those failures are
ordinary HTTP status codes. Once the stream opens, the status line is committed
and every remaining failure has to arrive as an SSE ``error`` frame instead.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from starlette.concurrency import run_in_threadpool

from app.api.deps_context import get_current_context
from app.api.endpoints.chat.common import get_owned_conversation
from app.api.endpoints.chat.common import read_user_chat_settings
from app.api.endpoints.chat.common import resolve_effective_scope
from app.api.endpoints.chat.common import resolve_llm_config_id
from app.api.endpoints.chat.common import resolve_use_context
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.core.config import settings
from app.core.constants.llm import LLM_CONTEXT_WINDOW_MAX
from app.core.constants.llm import LLM_CONTEXT_WINDOW_MIN
from app.core.enums import LLMTask
from app.db.base import get_db
from app.models.chat import ROLE_USER
from app.models.chat import STATUS_SUPERSEDED
from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.schemas.chat import MAX_ANSWER_TOKENS_REQUEST
from app.schemas.chat import MAX_MESSAGE_CHARS
from app.schemas.chat import AnswerBudget
from app.schemas.chat import ChatScope
from app.schemas.chat import Citation
from app.schemas.chat import ContextEstimate
from app.schemas.chat import MessageCreate
from app.schemas.chat import MessageList
from app.services.access.request_context import RequestContext
from app.services.access.support_access_service import coded_error
from app.services.chat import limits
from app.services.chat.context_resolver import count_scope_files
from app.services.chat.context_resolver import resolve_scope_file_uuids
from app.services.chat.context_resolver import unscoped_hidden_file_uuids
from app.services.chat.conversation_queries import find_user_message
from app.services.chat.conversation_queries import last_user_message
from app.services.chat.conversation_queries import message_owned_in_tenant
from app.services.chat.conversation_queries import message_page
from app.services.chat.conversation_queries import newest_message_id
from app.services.chat.conversation_queries import recent_history
from app.services.chat.conversation_queries import supersede_assistant_replies_after
from app.services.chat.conversation_queries import supersede_message_range
from app.services.chat.derived_message_policy import read_view
from app.services.chat.frames import sse
from app.services.chat.hooks import ChatDispatchContext
from app.services.chat.hooks import fire_before_message
from app.services.chat.message_source_queries import quarantined_source_message_ids
from app.services.chat.prompt_budget import resolve_answer_tokens
from app.services.chat.prompting import build_system_prompt
from app.services.chat.service import ChatService
from app.services.chat.settings import apply_tenant_limits
from app.services.chat.settings import apply_user_preferences
from app.services.chat.settings import get_chat_settings
from app.services.llm import llm_reasoning
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_settings_outage import llm_settings_outage_as_503
from app.services.organizations.tenant_limits import resolve_allowed_models
from app.services.redaction.llm_guard import is_local_provider

logger = logging.getLogger(__name__)

router = APIRouter()

# Streaming responses must not be buffered by nginx or any intermediary, or the
# whole answer arrives at once and the feature loses its point.
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

# Rough tokens-per-file estimate for the context sizing hint (a typical
# transcript chunk set, not the full transcript — chat retrieves excerpts).
#: Chat turns (send, regenerate, edit) per user per minute, across every conversation.
#: A named scope rather than ``@limiter.limit``: the limiter keys buckets by request path
#: by default (``key_style="url"``), which made the limit per conversation, so opening
#: another conversation bought another allowance. ``shared_limit``'s scope replaces the
#: path in the bucket key (slowapi, ``Limiter.shared_limit``).
CHAT_TURN_LIMIT = "20/minute"
CHAT_CANCEL_LIMIT = "60/minute"

_ESTIMATED_TOKENS_PER_FILE = 700


def _serialize_message(message: ChatMessage) -> dict:
    return {
        "uuid": str(message.uuid),
        "role": message.role,
        "content": message.content,
        "reasoning_content": message.reasoning_content,
        "citations": message.citations,
        "msg_metadata": message.msg_metadata,
        "prompt_tokens": message.prompt_tokens,
        "completion_tokens": message.completion_tokens,
        "total_tokens": message.total_tokens,
        "tokens_estimated": bool(message.tokens_estimated),
        "provider": message.provider,
        "model": message.model,
        "status": message.status,
        "error": message.error,
        "source_state": message.source_state,
        "created_at": message.created_at,
    }


def _history_for_prompt(db: Session, conversation_id: int, max_turns: int) -> list[dict[str, str]]:
    """Recent completed turns, oldest first. Superseded/errored turns are skipped.

    ``max_turns`` counts **turn pairs** (a question and its answer), matching the
    ``chat.history_max_turns`` setting name and its admin-UI label — hence the
    ``* 2`` row limit. ``build_messages`` slices to the same unit; when it read
    the value as individual messages instead, half of what was fetched here was
    thrown away every turn and the setting delivered half the depth it promised
    (issue #386).

    ⚠️ Deliberately carries ``role``/``content`` ONLY — a row's ``citations`` are
    never read here and never replayed to the LLM provider (checked against
    issue #817's citation-replay concern: this function has no such bug to fix).
    A citation's ``snippet`` is unmasked transcript text on a local-model
    deployment (``redaction/llm_guard.is_local_provider``), but ``content`` —
    the only field this function forwards — is already the model's own
    previously-generated, already-masked-at-persist-time answer
    (``chat/output_redactor``), so there is nothing here for a takedown to
    leak. Keep it that way if this function ever grows a reason to read more
    of the row.
    """
    rows = recent_history(db, conversation_id, max_turns)
    return [{"role": row.role, "content": row.content} for row in reversed(rows) if row.content]


@router.get("/conversations/{conversation_uuid}/messages", response_model=MessageList)
def list_messages(
    conversation_uuid: str,
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> MessageList:
    """Replay a conversation, oldest first, with citations inline."""
    conversation = get_owned_conversation(db, ctx, conversation_uuid)

    rows, next_cursor = message_page(db, conversation.id, cursor=cursor, limit=limit)

    serialized = [_serialize_message(row) for row in rows]
    _drop_invalid_citations(serialized, conversation_uuid)
    # A citation is persisted at answer time and never re-checked against the
    # file's CURRENT quarantine state — so a file taken down after a
    # conversation cited it stayed fully readable through the conversation's
    # history forever (issue #817). Applied here, after serialization, so it
    # covers the same field shape `export_conversation` masks.
    from app.api.endpoints.chat.citation_takedown import drop_quarantined_citations_bulk
    from app.services.files.file_availability import unavailable_list_exempt

    citation_lists = drop_quarantined_citations_bulk(
        db,
        [m["citations"] or [] for m in serialized],
        include_quarantined=unavailable_list_exempt(ctx.bypass),
    )
    for message, citations in zip(serialized, citation_lists, strict=True):
        message["citations"] = citations
    _apply_source_policy(db, rows, serialized, reviewer=unavailable_list_exempt(ctx.bypass))

    return MessageList(
        messages=serialized,
        limit=limit,
        next_cursor=next_cursor,
    )


def _apply_source_policy(
    db: Session, rows: list[ChatMessage], serialized: list[dict], *, reviewer: bool
) -> None:
    """Show each answer as the deleted-source policy allows (issue #1213).

    A withdrawn answer reads empty; one that drew on a recording now under takedown reads as
    withdrawn for everyone but a takedown reviewer, with the row untouched. One query per page.
    """
    hidden = set() if reviewer else quarantined_source_message_ids(db, [row.id for row in rows])
    for row, message in zip(rows, serialized, strict=True):
        message["content"], message["reasoning_content"], message["source_state"] = read_view(
            message["content"],
            message["reasoning_content"],
            message["source_state"],
            hidden_by_takedown=row.id in hidden,
        )


def _drop_invalid_citations(serialized: list[dict], conversation_uuid: str) -> None:
    """Drop stored citations that no longer validate, so one bad row cannot 500 the list.

    A citation is JSONB written at answer time; one missing a required field (``id``) made
    ``MessageList`` validation raise and the whole conversation unreadable. Logged once per
    request, with the count, not per citation.
    """
    dropped = 0
    for message in serialized:
        stored = message["citations"]
        if not stored:
            continue
        valid = []
        for citation in stored:
            try:
                Citation.model_validate(citation)
            except ValidationError:
                dropped += 1
            else:
                valid.append(citation)
        message["citations"] = valid
    if dropped:
        logger.warning(
            "Dropped %d malformed stored citation(s) listing conversation %s",
            dropped,
            conversation_uuid,
        )


def _prepare_turn(
    request: Request,
    db: Session,
    ctx: RequestContext,
    conversation: ChatConversation,
    content: str,
    search_mode: str | None,
) -> dict:
    """Resolve everything that can fail with a clean HTTP status.

    Returns the keyword arguments for :meth:`ChatService.stream_reply`.

    Raises:
        HTTPException: 400 (no LLM / oversized scope), 402 (quota), 429 (limits), 503 (the
            LLM settings cannot be read).
    """
    # Narrow the admin's settings by any per-tenant ceiling before anything reads
    # them, so the rate-limit checks and the retrieval budget below both see the
    # tightened values. A no-op in the community edition.
    chat_settings = apply_tenant_limits(get_chat_settings(db), ctx.org_id)
    user_defaults = read_user_chat_settings(db, ctx.user.id)
    # Applied AFTER the tenant ceiling so a user preference narrows the already
    # narrowed value and can never widen it back out.
    chat_settings = apply_user_preferences(
        chat_settings,
        final_chunks=user_defaults.get("final_chunks"),
        rerank_enabled=user_defaults.get("rerank_enabled"),
    )

    # NOTE: the hourly quota is checked further down, AFTER the provider is known
    # — it is a spend control and does not apply to a local model. The concurrency
    # slot below is a different question and is always enforced: it bounds GPU
    # contention, which is just as real for a model on our own card.
    slot_id = limits.acquire_stream_slot(ctx.user.id, chat_settings.max_concurrent_streams)
    if slot_id is None:
        raise HTTPException(
            status_code=429,
            detail="Too many chats streaming at once. Wait for one to finish.",
            headers={"Retry-After": "5"},
        )
    # The deployment-wide cap, across every API process: the per-user one alone lets
    # enough users together open more replies than the model can serve.
    if not limits.acquire_global_stream_slot(slot_id, settings.CHAT_MAX_CONCURRENT_STREAMS_GLOBAL):
        limits.release_stream_slot(ctx.user.id, slot_id)
        raise HTTPException(
            status_code=429,
            detail="Chat is answering as many questions as it can right now. Try again shortly.",
            headers={"Retry-After": "5"},
        )

    try:
        llm = _resolve_chat_llm(
            ctx.user.id,
            int(conversation.llm_config_id) if conversation.llm_config_id is not None else None,
        )
        if llm is None:
            raise HTTPException(
                status_code=400,
                detail="No LLM is configured. Add a provider in Settings → AI to use chat.",
            )

        # A tenant may be restricted to a subset of models. Enforced HERE rather than
        # only in the UI: the per-conversation model is user-supplied
        # (`conversation.llm_config_id`), so a client that skips the picker would
        # otherwise pin any model it liked. An empty set means no model is permitted,
        # which is how a suspended tenant is expressed.
        allowed_models = resolve_allowed_models(ctx.org_id)
        if allowed_models is not None and str(llm.config.model) not in allowed_models:
            raise HTTPException(
                status_code=403,
                detail="That model is not available on your plan. Choose another in chat settings.",
            )

        # The hourly quota is a SPEND control, and there is no spend to control
        # when inference runs on this deployment's own GPU: a local model has no
        # per-token bill and no third-party rate limit, so capping a self-hosted
        # user at N messages an hour throttles them for nothing. Keyed off the
        # PROVIDER via the same `is_local_provider` seam the input-masking policy
        # already uses (a local model receives unmasked text because nothing
        # egresses) — never off a global setting, and it fails closed, so any
        # ambiguity reads as remote and the quota still applies.
        #
        # Raised INSIDE the try on purpose: the `except` below releases the
        # concurrency slot acquired above, so a 429 here cannot leak one.
        if not is_local_provider(llm.config):
            allowed, retry_after = limits.check_hourly_limit(
                ctx.user.id, chat_settings.messages_per_hour
            )
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    detail="Hourly chat limit reached. Try again shortly.",
                    headers={"Retry-After": str(retry_after)},
                )

        conv_settings = conversation.settings or {}
        use_context = resolve_use_context(conversation, user_defaults)
        project = conversation.project

        file_uuids = None
        speakers: list[str] = []
        # Populated by `resolve_scope_file_uuids` only when it dropped one of
        # the caller's EXPLICIT file picks (inaccessible, deleted, or
        # quarantined) — most visible for an admin, whose picker offers every
        # tenant file (`list_media_files` ignores `ownership` for admins) while
        # scope resolution has no admin bypass on any axis. Threaded to
        # `stream_reply` below so the discrepancy is surfaced rather than
        # silently reflected only in a smaller `files_searched`.
        scope_diagnostics: dict = {}
        if use_context:
            scope = resolve_effective_scope(conversation, project)
            file_uuids = resolve_scope_file_uuids(db, ctx, scope, diagnostics=scope_diagnostics)
            # Speakers filter WITHIN the resolved recordings rather than
            # reducing them, so it is passed straight to retrieval.
            speakers = scope.speakers
        hidden_file_uuids = (
            unscoped_hidden_file_uuids(db, ctx, file_uuids) if use_context else frozenset()
        )

        assistant_uuid = str(uuid_pkg.uuid4())
        fire_before_message(
            ChatDispatchContext(
                conversation_uuid=str(conversation.uuid),
                user_id=ctx.user.id,
                organization_id=ctx.org_id,
                provider=str(llm.config.provider.value),
                model=str(llm.config.model),
                request_id=assistant_uuid,
            )
        )

        history = _history_for_prompt(db, conversation.id, chat_settings.history_max_turns)
        is_first_exchange = not history

        user_message = ChatMessage(
            conversation_id=conversation.id,
            role=ROLE_USER,
            content=content,
        )
        db.add(user_message)
        conversation.last_message_at = datetime.now(UTC)
        # The conversation can be deleted between the read above and this write —
        # another tab, another device, the retention sweep. SQLAlchemy answers a
        # zero-row UPDATE with `StaleDataError`, which reached the client as a
        # **500** ("expected to update 1 row(s); 0 were matched"). A 500 says the
        # server is broken; the truth is that the thing being written to is gone,
        # which is a 404, and the client already knows how to handle that.
        #
        # Raised INSIDE the outer try on purpose — the `except` below releases the
        # concurrency slot, so this cannot leak one. The rollback is what lets that
        # release run against a usable session.
        try:
            db.commit()
        except StaleDataError:
            # No explicit `db.rollback()` here on purpose. `get_db` closes the
            # session in a `finally`, and `Session.close()` already discards the
            # failed transaction — so a rollback would be redundant in
            # production while being actively harmful under the test suite's
            # savepoint harness, where it unwinds to the fixture savepoint and
            # deletes the very user the request is authenticated as.
            raise HTTPException(
                status_code=404, detail="That conversation no longer exists."
            ) from None
        db.refresh(user_message)

        system_prompt = build_system_prompt(
            use_context=use_context,
            user_system_prompt=user_defaults["system_prompt"],
            project_system_prompt=project.system_prompt if project else None,
            conversation_system_prompt=conv_settings.get("system_prompt"),
            speakers=speakers,
        )

        return {
            "conversation_id": conversation.id,
            "conversation_uuid": str(conversation.uuid),
            "user_id": ctx.user.id,
            "organization_id": ctx.org_id,
            "question": content,
            "history": history,
            "file_uuids": file_uuids,
            "hidden_file_uuids": hidden_file_uuids,
            "speakers": speakers,
            "settings": chat_settings,
            "use_context": use_context,
            "system_prompt": system_prompt,
            "search_mode": search_mode
            or conv_settings.get("search_mode")
            or user_defaults["default_search_mode"],
            "temperature": conv_settings.get("temperature"),
            "max_tokens": conv_settings.get("max_tokens"),
            "top_p": conv_settings.get("top_p"),
            # Resolved HERE, against the model this turn will actually use,
            # rather than trusted from the stored preference (issue #64). The
            # conversation may have been pointed at a different model since the
            # toggle was set, and honouring "no reasoning" on a model whose
            # off-switch was never measured is the false claim this feature
            # exists to avoid. `None` means "build the payload exactly as
            # today", which keeps issue #439's activation intact.
            "enable_thinking": llm_reasoning.resolve_enable_thinking(
                db, llm, conv_settings.get("reasoning")
            ),
            "llm": llm,
            "assistant_message_uuid": assistant_uuid,
            "user_message_uuid": str(user_message.uuid),
            "is_first_exchange": is_first_exchange,
            "scope_files_dropped": scope_diagnostics.get("files_dropped", 0),
            # Carried out so the response wrapper can release exactly this slot.
            "_slot_id": slot_id,
        }
    except Exception:
        # Anything that fails before the stream starts must give the slot back.
        limits.release_stream_slot(ctx.user.id, slot_id)
        raise


def _streaming_response(kwargs: dict, user_id: int) -> StreamingResponse:
    """Wrap the turn generator so the concurrency slot is always released."""
    slot_id = kwargs.pop("_slot_id", None)
    released = threading.Lock()
    done = {"v": False}

    def _release_once() -> None:
        # Both the teardown hook and the finally below may fire; releasing by id
        # is already idempotent, but the guard keeps the intent explicit.
        with released:
            if done["v"]:
                return
            done["v"] = True
        limits.release_stream_slot(user_id, slot_id)

    # Released from INSIDE stream_reply's shielded finally rather than only from
    # the finally below: when Starlette tears this generator down on client
    # disconnect (a closed tab, or the Stop button), the wrapper's finally does
    # not reliably run, so every Stop leaked a slot until its 15-minute expiry.
    # Two aborted generations then locked the user out of chat entirely.
    kwargs["on_teardown"] = _release_once

    async def guarded():
        # A stream may outlive the slot's leak window (a long reasoning answer); re-stamp
        # it while it is alive so the prune in acquire_stream_slot never frees it early.
        # Keepalive frames arrive during long silences, so this runs throughout.
        next_refresh = time.monotonic() + limits.SLOT_REFRESH_INTERVAL_SECONDS
        try:
            async for frame in ChatService.stream_reply(**kwargs):
                if time.monotonic() >= next_refresh:
                    next_refresh = time.monotonic() + limits.SLOT_REFRESH_INTERVAL_SECONDS
                    await run_in_threadpool(limits.refresh_stream_slot, user_id, slot_id)
                yield frame
        except Exception:  # the stream is already open
            logger.exception("Chat stream generator failed")
            yield sse("error", {"code": "provider_error", "message": "Generation failed."})
        finally:
            # Backstop for a failure before the hook could fire.
            _release_once()

    return StreamingResponse(guarded(), media_type="text/event-stream", headers=STREAM_HEADERS)


@router.post("/conversations/{conversation_uuid}/messages")
@limiter.shared_limit(CHAT_TURN_LIMIT, scope="chat-turn", key_func=user_or_ip_key)
def send_message(
    request: Request,
    response: Response,
    conversation_uuid: str,
    body: MessageCreate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
):
    """Send a message and stream the assistant's reply as SSE.

    Frames: ``start``, ``status``, ``sources``, ``delta``, ``usage``, ``done``,
    ``error``. The request body is POSTed (never a query string) so message text
    never lands in access logs or browser history.
    """
    # A plain `def`: everything before the stream is synchronous (the conversation
    # lookup, Redis, key decryption, per-file permission checks, a commit), so FastAPI
    # runs it in the threadpool rather than on the event loop every other request and
    # stream shares. Only the reply itself streams from the loop.
    conversation = get_owned_conversation(db, ctx, conversation_uuid)
    kwargs = _prepare_turn(request, db, ctx, conversation, body.content, body.search_mode)
    # FastAPI closes this session only after the response is SENT, i.e. when the model
    # finishes. _prepare_turn reopened its transaction after committing, so release the
    # pooled connection now: otherwise every in-flight chat holds one for the whole reply.
    user_id = ctx.user.id
    db.close()
    return _streaming_response(kwargs, user_id)


@router.post("/conversations/{conversation_uuid}/regenerate")
@limiter.shared_limit(CHAT_TURN_LIMIT, scope="chat-turn", key_func=user_or_ip_key)
def regenerate(
    request: Request,
    response: Response,
    conversation_uuid: str,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
):
    """Re-answer the last user message, superseding the previous reply."""
    # A plain `def` for the reason given in send_message.
    conversation = get_owned_conversation(db, ctx, conversation_uuid)

    last_user = last_user_message(db, conversation.id)
    if last_user is None:
        raise HTTPException(status_code=400, detail="Nothing to regenerate")

    # Prepare FIRST. _prepare_turn can still fail with 429/400/402, and
    # superseding before that would retire the user's question with nothing to
    # replace it — it vanishes from the thread, from prompt history and from
    # export, with no answer and no way back.
    question = str(last_user.content)
    kwargs = _prepare_turn(request, db, ctx, conversation, question, None)

    supersede_assistant_replies_after(db, conversation.id, last_user.id)
    # The question is re-sent as a fresh turn, so retire the original too.
    last_user.status = STATUS_SUPERSEDED
    # Read before the commit: expire_on_commit would make `ctx.user.id` a lazy reload that
    # reopens a transaction on the request's session, held until the reply finishes.
    user_id = ctx.user.id
    db.commit()
    # Release the pooled connection now, as send_message does: FastAPI closes the
    # session only after the stream has been SENT.
    db.close()
    return _streaming_response(kwargs, user_id)


class MessageEdit(BaseModel):
    """Replace a user message and re-answer from that point."""

    content: str = Field(..., min_length=1, max_length=MAX_MESSAGE_CHARS)


@router.post("/conversations/{conversation_uuid}/messages/{message_uuid}/edit")
@limiter.shared_limit(CHAT_TURN_LIMIT, scope="chat-turn", key_func=user_or_ip_key)
def edit_message(
    request: Request,
    response: Response,
    conversation_uuid: str,
    message_uuid: str,
    body: MessageEdit,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
):
    """Rewrite one of your questions and re-answer from there.

    A conversation is a chain: changing an earlier question invalidates every
    answer that followed it. Rather than delete that history (which would lose
    the audit trail and any citations already acted on), the tail is marked
    ``superseded`` — hidden from the thread and excluded from prompt history,
    but still on record.
    """
    # A plain `def` for the reason given in send_message.
    conversation = get_owned_conversation(db, ctx, conversation_uuid)

    target = find_user_message(db, conversation.id, message_uuid)
    if target is None:
        raise HTTPException(status_code=404, detail="Message not found")

    # Prepare FIRST — see regenerate() for why superseding before a possible
    # 429/400/402 would lose the user's question outright. Note the ordering
    # consequence: _prepare_turn persists the REPLACEMENT question, so the
    # supersede below must be bounded to rows that existed before it, or it
    # would immediately retire the very message it just created.
    boundary = newest_message_id(db, conversation.id)
    kwargs = _prepare_turn(request, db, ctx, conversation, body.content, None)

    # Retire the edited question and everything downstream of it.
    supersede_message_range(db, conversation.id, first_id=target.id, last_id=boundary)
    # Read before the commit and release the connection after it, for the reasons in
    # regenerate().
    user_id = ctx.user.id
    db.commit()
    db.close()
    return _streaming_response(kwargs, user_id)


@router.post("/messages/{message_uuid}/cancel")
@limiter.shared_limit(CHAT_CANCEL_LIMIT, scope="chat-cancel", key_func=user_or_ip_key)
def cancel_message(
    request: Request,
    response: Response,
    message_uuid: str,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> dict:
    """Ask an in-flight generation to stop.

    Belt-and-braces beside client disconnect: a user on a flaky connection may
    hit Stop over a new connection while the original request is still open.

    Ownership is checked even though the id is a uuid4. Without it any
    authenticated user could cancel a generation whose id they learned, and —
    more practically — an unvalidated path segment became a Redis key, letting a
    loop of requests write arbitrary 600s-TTL entries. The rate limit bounds that
    further.
    """
    try:
        parsed = uuid_pkg.UUID(message_uuid)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Message not found") from exc

    # Same tenant rule as get_owned_conversation: a conversation from another tenant is not
    # found.
    if not message_owned_in_tenant(db, parsed, ctx.user.id, ctx.org_id):
        raise HTTPException(status_code=404, detail="Message not found")

    limits.request_cancel(str(parsed))
    return {"status": "cancelling", "message_uuid": message_uuid}


def _resolve_chat_llm(user_id: int, config_id: int | None) -> LLMService | None:
    """The chat LLM for a turn, never a fallback.

    Raises:
        DomainError: 400 for an unusable configuration, 503 when the settings cannot be read.
    """
    try:
        with llm_settings_outage_as_503():
            if config_id is not None:
                return LLMService.create_from_config_id(user_id, config_id)
            return LLMService.create_from_settings(
                user_id=user_id, raise_on_unusable=True, task=LLMTask.CHAT
            )
    except LLMConfigurationError as unusable:
        # A stable code so the client can tell "unusable" from "none configured"; the message
        # is a fixed sentence per failure reason and safe to show.
        raise coded_error(400, "llm_config_unusable", unusable.user_message) from None


def _estimate_warning_level(pct: float | None) -> Literal["ok", "warn", "over", "unknown"]:
    """Bucket a context-usage percentage; ``None`` (no known window) is its own level."""
    if pct is None:
        return "unknown"
    if pct < 70:
        return "ok"
    return "warn" if pct < 100 else "over"


@router.post("/context/estimate", response_model=ContextEstimate)
def estimate_context(
    body: ChatScope,
    assumed_context_window: int | None = Query(
        default=None, ge=LLM_CONTEXT_WINDOW_MIN, le=LLM_CONTEXT_WINDOW_MAX
    ),
    llm_config_uuid: str | None = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ContextEstimate:
    """Estimate how much of the model's context a selection would occupy.

    Advisory only — the prompt builder enforces the real budget. This exists so
    the picker can warn before someone selects 400 recordings.

    When the caller has no usable model the window is unknown, and the response
    says so (``context_window`` null, ``warning_level`` ``unknown``) rather than
    measuring against a guess. ``assumed_context_window`` lets an API caller choose
    a window for that case; it is ignored whenever a model window is known.

    ``llm_config_uuid`` is the conversation's pinned model, the one its turns use; omitted
    means the account default (the same choice ``_prepare_turn`` and ``answer-budget`` make).
    A config the caller may not use is a 404.
    """
    config_id = resolve_llm_config_id(db, ctx, llm_config_uuid)
    file_count = count_scope_files(db, ctx, body)
    window: int | None = None
    source: Literal["model", "assumed", "unknown"] = "unknown"
    unknown_reason: Literal["llm_not_configured", "llm_config_unusable"] | None = None
    with llm_settings_outage_as_503():
        try:
            llm = (
                LLMService.create_from_config_id(ctx.user.id, config_id)
                if config_id is not None
                else LLMService.create_from_settings(
                    user_id=ctx.user.id, raise_on_unusable=True, task=LLMTask.CHAT
                )
            )
        except LLMConfigurationError:
            llm = None
            unknown_reason = "llm_config_unusable"
        else:
            unknown_reason = None if llm else "llm_not_configured"
    if llm is not None:
        window, source = llm.user_context_window, "model"
    else:
        # Reason code and user id only: the log must never carry scope or model details.
        logger.warning(
            "Context estimate for user %s has no known context window (%s)%s",
            ctx.user.id,
            unknown_reason,
            "; using the caller's assumed window" if assumed_context_window else "",
        )
        if assumed_context_window:
            window, source = assumed_context_window, "assumed"

    estimated = file_count * _ESTIMATED_TOKENS_PER_FILE
    pct = round(estimated / window * 100, 1) if window else None

    return ContextEstimate(
        file_count=file_count,
        estimated_tokens=estimated,
        context_window=window,
        context_window_source=source,
        context_window_unknown_reason=unknown_reason,
        pct=pct,
        warning_level=_estimate_warning_level(pct),
    )


@router.get("/answer-budget", response_model=AnswerBudget)
def answer_budget(
    llm_config_uuid: str | None = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> AnswerBudget:
    """Report the reply budget a turn would use, for the chat settings panel.

    ``llm_config_uuid`` is the conversation's pinned model; omitted means the
    account default — the same choice ``_prepare_turn`` makes. Both numbers come
    from ``resolve_answer_tokens`` with the same inputs the stream passes, so the
    panel can never advertise a default the turn does not actually send.

    Raises:
        HTTPException: 404 for a config the caller may not use, 400 when no LLM
            is configured, 503 when the LLM settings cannot be read.
    """
    chat_settings = apply_tenant_limits(get_chat_settings(db), ctx.org_id)
    config_id = resolve_llm_config_id(db, ctx, llm_config_uuid)
    llm = _resolve_chat_llm(ctx.user.id, config_id)
    if llm is None:
        raise HTTPException(status_code=400, detail="No LLM is configured.")

    def resolve(requested: int | None) -> int:
        return resolve_answer_tokens(
            requested=requested,
            tenant_ceiling=chat_settings.max_output_tokens,
            default_tokens=llm.response_tokens,
            context_window=llm.user_context_window,
        )

    return AnswerBudget(
        default_tokens=resolve(None),
        max_tokens=resolve(MAX_ANSWER_TOKENS_REQUEST),
        context_window=llm.user_context_window,
    )
