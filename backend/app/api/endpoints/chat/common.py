"""Shared helpers for the chat endpoints.

Ownership lookup lives here because it is the authorization boundary for the
whole feature: every conversation and message route resolves through
:func:`get_owned_conversation`, which requires BOTH the owning user and a
matching tenant stamp, and 404s (never 403) on a miss so a probe cannot confirm
that someone else's conversation exists.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core import chat_defaults
from app.core.enums import LLMTask
from app.core.env import is_truthy
from app.models.chat import ChatConversation
from app.models.chat import ChatProject
from app.schemas.chat import ChatScope
from app.schemas.chat import ConversationDetail
from app.schemas.chat import ConversationSettings
from app.schemas.chat import ConversationSummary
from app.services.access.request_context import RequestContext
from app.services.access.support_access_service import coded_error
from app.services.chat.context_resolver import ChatScopeUnavailableError
from app.services.chat.context_resolver import available_scope_file_count
from app.services.chat.context_resolver import scope_is_unavailable
from app.services.chat.conversation_queries import find_user_conversation
from app.services.chat.conversation_queries import llm_config_uuid_for_id
from app.services.chat.conversation_queries import setting_rows
from app.services.chat.conversation_queries import usable_llm_config_id
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_settings_outage import llm_settings_outage_as_503

logger = logging.getLogger(__name__)

# Per-user preference keys (UserSetting).
USER_SETTING_KEYS = {
    "system_prompt": "chat.system_prompt",
    "use_context_default": "chat.use_context_default",
    "default_search_mode": "chat.default_search_mode",
    # RAG preferences. Clamped against the admin value at request time — stored
    # here as a wish, enforced as a ceiling by apply_user_preferences.
    "final_chunks": "chat.final_chunks",
    "rerank_enabled": "chat.rerank_enabled",
}


def get_owned_conversation(
    db: Session, ctx: RequestContext, conversation_uuid: str
) -> ChatConversation:
    """Load a conversation the caller owns, in their tenant scope.

    Raises:
        HTTPException: 404 when it doesn't exist, isn't theirs, or belongs to a
            different tenant — all indistinguishable by design.
    """
    conversation = find_user_conversation(db, conversation_uuid, ctx.user.id)
    if conversation is None or conversation.organization_id != ctx.org_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


def effective_scope_withdrawn(conversation: ChatConversation, project: ChatProject | None) -> bool:
    """Whether the scope a turn would use was emptied by an erasure (issue #1213).

    The conversation's own scope counts, and so does the project's when the conversation pins
    nothing of its own and would inherit it. A withdrawn scope has no recording left, which on
    its own would read as "all accessible", so it must be refused, not resolved.
    """
    if conversation.scope_withdrawn_at is not None:
        return True
    if project is None or project.scope_withdrawn_at is None:
        return False
    return ChatScope(**conversation.scope).is_empty


def effective_scope_origin(
    conversation: ChatConversation, project: ChatProject | None
) -> Literal["conversation", "project"]:
    """Whose scope a turn uses: the project's only when the conversation pins nothing of its own.

    Mirrors :func:`resolve_effective_scope`'s precedence, including a project scope an erasure
    emptied (which has no recording left but is still the one in force).
    """
    if conversation.scope_withdrawn_at is not None or project is None:
        return "conversation"
    if not ChatScope(**conversation.scope).is_empty:
        return "conversation"
    if project.scope_withdrawn_at is not None or project.has_scope:
        return "project"
    return "conversation"


def resolve_effective_scope(
    conversation: ChatConversation, project: ChatProject | None
) -> ChatScope:
    """The scope a turn actually retrieves against (issue #360).

    Precedence: the conversation's own pinned recordings, else the project's
    pinned default, else empty — which ``resolve_scope_file_uuids`` turns into
    ``None``, meaning "everything the caller can access".

    That last step is why this function must not be clever. An empty scope means
    "all accessible", while an *explicitly resolved but empty* file list means
    "match nothing". Returning a ChatScope with empty lists when a project pins
    nothing preserves the first meaning; inventing an empty file_uuids list here
    would silently switch a project to the second and answer every question with
    "no relevant excerpts".

    Speakers are a separate axis, so the conversation's own speaker filter
    survives inheriting the project's recordings — "what did Dana say" stays
    scoped to Dana while widening to the client's calls.

    Args:
        conversation: The conversation being answered.
        project: Its owning project, or None when ungrouped.

    Returns:
        The scope to resolve into file UUIDs.

    Raises:
        ChatScopeUnavailableError: An erasure emptied the scope (:func:`effective_scope_withdrawn`).
    """
    if effective_scope_withdrawn(conversation, project):
        raise ChatScopeUnavailableError()
    conv_scope = ChatScope(**conversation.scope)
    if not conv_scope.is_empty or project is None or not project.has_scope:
        return conv_scope

    inherited = ChatScope(**project.default_scope)
    return ChatScope(
        file_uuids=inherited.file_uuids,
        collection_uuids=inherited.collection_uuids,
        tag_names=inherited.tag_names,
        speakers=conv_scope.speakers or inherited.speakers,
    )


def conversation_settings(conversation: ChatConversation) -> ConversationSettings:
    """Per-conversation overrides as a schema object (empty when unset)."""
    raw = conversation.settings or {}
    return ConversationSettings(
        use_context=raw.get("use_context"),
        system_prompt=raw.get("system_prompt"),
        temperature=raw.get("temperature"),
        max_tokens=raw.get("max_tokens"),
        top_p=raw.get("top_p"),
        search_mode=raw.get("search_mode"),
        reasoning=raw.get("reasoning"),
    )


def read_user_chat_settings(db: Session, user_id: int) -> dict:
    """Load the user's chat preferences, with coded defaults for unset keys."""
    rows = setting_rows(db, user_id, USER_SETTING_KEYS.values())
    stored = {str(row.setting_key): str(row.setting_value) for row in rows}

    use_context_raw = stored.get(USER_SETTING_KEYS["use_context_default"])
    return {
        "system_prompt": stored.get(
            USER_SETTING_KEYS["system_prompt"], chat_defaults.DEFAULT_CHAT_SYSTEM_PROMPT
        ),
        "use_context_default": (
            chat_defaults.DEFAULT_CHAT_USE_CONTEXT
            if use_context_raw is None
            else is_truthy(use_context_raw)
        ),
        "default_search_mode": stored.get(
            USER_SETTING_KEYS["default_search_mode"], chat_defaults.DEFAULT_CHAT_SEARCH_MODE
        ),
        # None = inherit the admin value; both are ceilings, never floors.
        "final_chunks": (
            int(stored[USER_SETTING_KEYS["final_chunks"]])
            if stored.get(USER_SETTING_KEYS["final_chunks"])
            else None
        ),
        "rerank_enabled": (
            is_truthy(stored[USER_SETTING_KEYS["rerank_enabled"]])
            if stored.get(USER_SETTING_KEYS["rerank_enabled"]) is not None
            else None
        ),
    }


def resolve_use_context(conversation: ChatConversation, user_defaults: dict) -> bool:
    """Per-conversation toggle when set, otherwise the user's default.

    Forced to True when the ``chat.ungrounded`` capability is off. Ungrounded chat
    is the one switch that turns a grounded transcript assistant into a
    general-purpose chatbot, so an edition may withhold it without disabling chat.
    Degrading to grounded (rather than rejecting the request) keeps the feature
    usable: the user still gets an answer, just one anchored to their transcripts.

    Enforced here rather than in the UI because the toggle is user-supplied
    (``conversation.settings``), so a client that skips the control would otherwise
    set it freely.
    """
    from app.core.capabilities import capability_enabled

    raw = (conversation.settings or {}).get("use_context")
    resolved = bool(user_defaults["use_context_default"]) if raw is None else bool(raw)
    if not resolved and not capability_enabled("chat.ungrounded"):
        return True
    return resolved


def to_summary(conversation: ChatConversation, message_count: int = 0) -> ConversationSummary:
    """Build the list-view summary of a conversation."""
    return ConversationSummary(
        uuid=str(conversation.uuid),
        title=conversation.title,
        is_archived=bool(conversation.is_archived),
        last_message_at=conversation.last_message_at,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=message_count,
        project_uuid=str(conversation.project.uuid) if conversation.project else None,
    )


def to_detail(
    db: Session,
    ctx: RequestContext,
    conversation: ChatConversation,
    user_defaults: dict,
    message_count: int = 0,
) -> ConversationDetail:
    """Full conversation record, including the resolved use-context value."""
    llm_config_uuid = None
    if conversation.llm_config_id is not None:
        llm_config_uuid = llm_config_uuid_for_id(db, conversation.llm_config_id)
    scope = ChatScope(**conversation.scope)
    scope_unavailable = effective_scope_withdrawn(
        conversation, conversation.project
    ) or scope_is_unavailable(db, ctx, resolve_effective_scope(conversation, conversation.project))

    return ConversationDetail(
        uuid=str(conversation.uuid),
        title=conversation.title,
        is_archived=bool(conversation.is_archived),
        last_message_at=conversation.last_message_at,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=message_count,
        project_uuid=str(conversation.project.uuid) if conversation.project else None,
        scope=scope,
        settings=conversation_settings(conversation),
        llm_config_uuid=llm_config_uuid,
        use_context=resolve_use_context(conversation, user_defaults),
        scope_unavailable=scope_unavailable,
        scope_unavailable_reason=(
            effective_scope_origin(conversation, conversation.project)
            if scope_unavailable
            else None
        ),
        scope_files_available=available_scope_file_count(db, ctx, scope),
    )


def resolve_llm_config_id(
    db: Session, ctx: RequestContext, llm_config_uuid: str | None
) -> int | None:
    """Map a user-visible LLM config uuid to its row id, if the caller may use it.

    Usable = the caller's own, or shared within the caller's active tenant.
    """
    if not llm_config_uuid:
        return None

    config_id = usable_llm_config_id(db, llm_config_uuid, ctx.user.id, ctx.org_id)
    if config_id is None:
        raise HTTPException(status_code=404, detail="LLM configuration not found")
    return config_id


def resolve_chat_llm(user_id: int, config_id: int | None) -> LLMService | None:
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
