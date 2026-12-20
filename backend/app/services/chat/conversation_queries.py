"""Chat conversation, message, project and chat-preference queries behind the chat endpoints.

Lives beside the chat service package rather than inside it. Every function takes the
request's ``Session`` and plain arguments; nothing here commits. The routers decide the
HTTP status for a missing row.
"""

from collections.abc import Collection
from typing import Any
from typing import NamedTuple

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.db.keyset import Keyset
from app.db.keyset import decode_id_cursor
from app.db.keyset import next_id_cursor
from app.db.keyset import split_page
from app.models.chat import ROLE_ASSISTANT
from app.models.chat import ROLE_USER
from app.models.chat import STATUS_SUPERSEDED
from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.models.chat import ChatProject
from app.models.user_llm_settings import UserLLMSettings
from app.services.access.tenant_sharing import shared_visible_in_tenant
from app.services.chat.derived_message_policy import history_view
from app.services.chat.message_source_queries import quarantined_source_message_ids
from app.utils.db_helpers import org_stamp_is
from app.utils.sql_like import escape_like

# --- conversations -----------------------------------------------------------------------


def find_user_conversation(
    db: Session, conversation_uuid: str, user_id: int
) -> ChatConversation | None:
    """The user's conversation with this uuid in any tenant, or None."""
    return (
        db.query(ChatConversation)
        .filter(
            ChatConversation.uuid == conversation_uuid,
            ChatConversation.user_id == user_id,
        )
        .first()
    )


def reachable_file_count(
    db: Session, file_uuids: Collection[str], *, user_id: int, organization_id: int | None
) -> int:
    """How many of these uuids name a row the caller owns or is shared, in any state (#1213).

    Status and availability are ignored (an unfinished, trashed or quarantined pick still
    counts), but the caller's relation to the row is not: a row in another tenant, or one never
    shared with the caller, counts exactly like no row at all. Counting every row would make
    "destroyed" an existence oracle onto any uuid in the deployment (GH #514,
    ``tests/unit/chat/test_chat_trace_permissions.py``). A caller only acts on zero.
    """
    if not file_uuids:
        return 0
    from app.services.access.permission_service import PermissionService

    picked = select(models.MediaFile.id).where(models.MediaFile.uuid.in_(list(file_uuids)))
    reachable = PermissionService.get_accessible_file_ids_subquery(
        db, user_id, organization_id=organization_id, among=picked
    )
    return int(
        db.query(func.count(models.MediaFile.id))
        .filter(models.MediaFile.uuid.in_(list(file_uuids)))
        .filter(models.MediaFile.id.in_(select(reachable)))
        .scalar()
        or 0
    )


def message_counts(db: Session, conversation_ids: list[int]) -> dict[int, int]:
    """Message counts for a page of conversations, in one query."""
    if not conversation_ids:
        return {}
    rows = (
        db.query(ChatMessage.conversation_id, func.count(ChatMessage.id))
        .filter(ChatMessage.conversation_id.in_(conversation_ids))
        .group_by(ChatMessage.conversation_id)
        .all()
    )
    return {int(cid): int(count) for cid, count in rows}


#: Most recently active first: a never-messaged thread sorts by its creation time, so a new
#: chat stays on top. ``id`` makes the order total. The expression is the one
#: ``ix_chat_conversation_user_recency`` indexes; NULLs (no message, no creation time) sort
#: first, PostgreSQL's default for DESC, which a backward scan of that index serves.
CONVERSATION_RECENCY = func.coalesce(
    ChatConversation.last_message_at, ChatConversation.created_at
).label("recency")
CONVERSATION_KEYSET = Keyset(
    [CONVERSATION_RECENCY, ChatConversation.id], ["desc", "desc"], ["first", None]
)


def _conversation_keys(row: ChatConversation) -> tuple[Any, int]:
    """The keyset values of a conversation: Python's ``coalesce``, the same as the SQL one."""
    return (row.last_message_at or row.created_at, row.id)


def list_conversation_page(
    db: Session,
    *,
    user_id: int,
    organization_id: int | None,
    archived: bool,
    title_filter: str | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[ChatConversation], str | None]:
    """One keyset page of the user's conversations in a tenant, most recently active first.

    Returns ``(rows, next_cursor)``; ``next_cursor`` is ``None`` on the last page. A
    conversation messaged between two page requests moves to the top without shifting the
    page after the cursor, which ``OFFSET`` did (a thread repeated or skipped).

    Raises:
        InvalidCursorError: ``cursor`` is not a conversation cursor (the API answers 422).
    """
    query = db.query(ChatConversation).filter(
        ChatConversation.user_id == user_id,
        ChatConversation.is_archived.is_(archived),
    )
    query = (
        query.filter(ChatConversation.organization_id == organization_id)
        if organization_id is not None
        else query.filter(ChatConversation.organization_id.is_(None))
    )
    if title_filter:
        query = query.filter(
            ChatConversation.title.ilike(f"%{escape_like(title_filter)}%", escape="\\")
        )
    values = CONVERSATION_KEYSET.parse(cursor)
    if values is not None:
        query = query.filter(CONVERSATION_KEYSET.predicate(values))
    rows = query.order_by(*CONVERSATION_KEYSET.order_by()).limit(limit + 1).all()
    return split_page(rows, limit, CONVERSATION_KEYSET, values=_conversation_keys)


def llm_config_uuid_for_id(db: Session, llm_config_id: int) -> str | None:
    """The public uuid of an LLM configuration row, or None when it no longer exists."""
    row = db.query(UserLLMSettings.uuid).filter(UserLLMSettings.id == llm_config_id).first()
    return str(row[0]) if row is not None else None


def usable_llm_config_id(
    db: Session, llm_config_uuid: str, user_id: int, organization_id: int | None
) -> int | None:
    """Row id of an LLM configuration the user owns or that is shared in their tenant."""
    row = (
        db.query(UserLLMSettings.id)
        .filter(
            UserLLMSettings.uuid == llm_config_uuid,
            shared_visible_in_tenant(
                UserLLMSettings.user_id, UserLLMSettings.is_shared, user_id, organization_id
            ),
        )
        .first()
    )
    return int(row[0]) if row is not None else None


# --- messages ----------------------------------------------------------------------------


def visible_messages(db: Session, conversation_id: int) -> list[ChatMessage]:
    """Every non-superseded message of a conversation, oldest first."""
    return (
        db.query(ChatMessage)
        .filter(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.status != STATUS_SUPERSEDED,
        )
        .order_by(ChatMessage.id.asc())
        .all()
    )


def recent_history(db: Session, conversation_id: int, max_turns: int) -> list[ChatMessage]:
    """The newest ``max_turns * 2`` messages that are neither superseded nor errors, newest first."""
    return (
        db.query(ChatMessage)
        .filter(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.status.notin_([STATUS_SUPERSEDED, "error"]),
        )
        .order_by(ChatMessage.id.desc())
        .limit(max_turns * 2)
        .all()
    )


class PromptHistory(NamedTuple):
    """The turns replayed to the model, and which stored messages they are."""

    #: ``{"role", "content"}`` per turn, oldest first.
    messages: list[dict[str, str]]
    #: The ids of those messages, same order. The new answer inherits their sources.
    message_ids: list[int]


def history_for_prompt(db: Session, conversation_id: int, max_turns: int) -> PromptHistory:
    """Recent completed turns, oldest first, as the model may be shown them.

    ``max_turns`` counts **turn pairs** (a question and its answer), matching the
    ``chat.history_max_turns`` setting name and its admin-UI label, hence the ``* 2`` row limit
    in :func:`recent_history`; ``build_messages`` slices to the same unit (issue #386).
    Superseded and errored turns are skipped. An answer that was withdrawn, or that drew on a
    recording now under takedown, is left out (``derived_message_policy.history_view``; one
    query for the whole window, issue #1213), so the model is not handed text the reader can no
    longer see.

    ⚠️ Deliberately carries ``role``/``content`` ONLY: a row's ``citations`` are never read here
    and never replayed to the LLM provider (issue #817). A citation's ``snippet`` is unmasked
    transcript text on a local-model deployment (``redaction/llm_guard.is_local_provider``),
    but ``content`` is the model's own previously generated, already display-masked answer
    (``chat/output_redactor``). Keep it that way if this function ever grows a reason to read
    more of the row.
    """
    rows = list(reversed(recent_history(db, conversation_id, max_turns)))
    hidden = quarantined_source_message_ids(db, [int(row.id) for row in rows])
    shown = history_view(rows, hidden_ids=hidden)
    return PromptHistory(
        messages=[{"role": row.role, "content": row.content} for row in shown],
        message_ids=[int(row.id) for row in shown],
    )


def message_page(
    db: Session, conversation_id: int, *, cursor: str | None, limit: int
) -> tuple[list[ChatMessage], str | None]:
    """``(rows, next_cursor)`` for a conversation's messages, oldest first, superseded included.

    Keyset on ``id`` (``ix_chat_message_conversation`` is ``(conversation_id, id)``), so a turn
    appended while the client pages is read at the end, never as a repeat of an earlier row.

    Raises:
        InvalidCursorError: ``cursor`` is not a message cursor (the API answers 422).
    """
    after_id = decode_id_cursor(cursor)
    query = db.query(ChatMessage).filter(ChatMessage.conversation_id == conversation_id)
    if after_id is not None:
        query = query.filter(ChatMessage.id > after_id)
    rows = query.order_by(ChatMessage.id.asc()).limit(limit + 1).all()
    page = rows[:limit]
    return page, next_id_cursor([int(r.id) for r in page], limit) if len(rows) > limit else None


def last_user_message(db: Session, conversation_id: int) -> ChatMessage | None:
    """The conversation's newest user message."""
    return (
        db.query(ChatMessage)
        .filter(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == ROLE_USER,
        )
        .order_by(ChatMessage.id.desc())
        .first()
    )


def supersede_assistant_replies_after(db: Session, conversation_id: int, message_id: int) -> None:
    """Mark every assistant message after ``message_id`` superseded (bulk UPDATE, no commit)."""
    db.query(ChatMessage).filter(
        ChatMessage.conversation_id == conversation_id,
        ChatMessage.role == ROLE_ASSISTANT,
        ChatMessage.id > message_id,
    ).update({ChatMessage.status: STATUS_SUPERSEDED}, synchronize_session=False)


def find_user_message(db: Session, conversation_id: int, message_uuid: str) -> ChatMessage | None:
    """A user-role message of the conversation by uuid, or None."""
    return (
        db.query(ChatMessage)
        .filter(
            ChatMessage.uuid == message_uuid,
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == ROLE_USER,
        )
        .first()
    )


def newest_message_id(db: Session, conversation_id: int) -> int | None:
    """Highest message id in the conversation, or None when it has none."""
    result: int | None = (
        db.query(func.max(ChatMessage.id))
        .filter(ChatMessage.conversation_id == conversation_id)
        .scalar()
    )
    return result


def supersede_message_range(
    db: Session, conversation_id: int, *, first_id: int, last_id: int | None
) -> None:
    """Mark messages with ``first_id <= id <= last_id`` superseded (bulk UPDATE, no commit)."""
    db.query(ChatMessage).filter(
        ChatMessage.conversation_id == conversation_id,
        ChatMessage.id >= first_id,
        ChatMessage.id <= last_id,
    ).update({ChatMessage.status: STATUS_SUPERSEDED}, synchronize_session=False)


def message_owned_in_tenant(
    db: Session, message_uuid: object, user_id: int, organization_id: int | None
) -> bool:
    """Whether the message belongs to one of the user's conversations in the tenant."""
    return (
        db.query(ChatMessage.id)
        .join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id)
        .filter(
            ChatMessage.uuid == message_uuid,
            ChatConversation.user_id == user_id,
            org_stamp_is(ChatConversation.organization_id, organization_id),
        )
        .first()
        is not None
    )


# --- projects ----------------------------------------------------------------------------


def find_user_project(db: Session, project_uuid: str, user_id: int) -> ChatProject | None:
    """The user's chat project with this uuid in any tenant, or None."""
    return (
        db.query(ChatProject)
        .filter(ChatProject.uuid == project_uuid, ChatProject.user_id == user_id)
        .first()
    )


def conversation_counts(db: Session, project_ids: list[int]) -> dict[int, int]:
    """Conversation counts for a page of projects, in one query."""
    if not project_ids:
        return {}
    rows = (
        db.query(ChatConversation.project_id, func.count(ChatConversation.id))
        .filter(ChatConversation.project_id.in_(project_ids))
        .group_by(ChatConversation.project_id)
        .all()
    )
    return {int(pid): int(count) for pid, count in rows if pid is not None}


def list_user_projects(db: Session, user_id: int, *, include_archived: bool) -> list[ChatProject]:
    """The user's projects across tenants, alphabetical (callers filter the tenant)."""
    query = db.query(ChatProject).filter(ChatProject.user_id == user_id)
    if not include_archived:
        query = query.filter(ChatProject.is_archived.is_(False))
    return query.order_by(func.lower(ChatProject.name)).all()


def detach_conversations(db: Session, project_id: int) -> None:
    """Clear ``project_id`` on the project's conversations (bulk UPDATE, no commit)."""
    db.query(ChatConversation).filter(ChatConversation.project_id == project_id).update(
        {ChatConversation.project_id: None}, synchronize_session=False
    )


# --- preferences -------------------------------------------------------------------------


def setting_rows(
    db: Session, user_id: int, setting_keys: Collection[str]
) -> list[models.UserSetting]:
    """The user's stored settings among ``setting_keys``."""
    return (
        db.query(models.UserSetting)
        .filter(
            models.UserSetting.user_id == user_id,
            models.UserSetting.setting_key.in_(list(setting_keys)),
        )
        .all()
    )
