"""Indexes on the chat tables that the runner builds concurrently after startup (#1337, #1213)."""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: Serves ``citations @> '[{"file_uuid": "<uuid>"}]'``, the probe ``scrub_chat_citations`` runs
#: before rewriting history. ``jsonb_path_ops`` is the smaller, faster GIN operator class and
#: supports ``@>`` (PostgreSQL docs, "jsonb Indexing"), the only operator the probe uses. No
#: revision: it adds no column or constraint, so there is nothing for the ladder to detect,
#: and ``_retry_concurrent_indexes`` builds it on every start until it exists.
CITATIONS_GIN = IndexSpec(
    "ix_chat_message_citations_gin",
    "chat_message",
    ("citations jsonb_path_ops",),
    method="gin",
)

CHAT_INDEXES = (CITATIONS_GIN,)

#: Serve ``context->'file_uuids' ?| <uuids>``, the probe an erasure runs to find the conversation
#: scopes that name a recording (``message_source_queries.strip_scope_files``). The default
#: ``jsonb_ops`` class is the one that supports the ``?|`` operator; ``jsonb_path_ops`` does not
#: (PostgreSQL docs, "jsonb Indexing"). An expression index, so the query must spell the same
#: expression. They need ``scope_withdrawn_at`` (v524) only because that revision is what the
#: runner waits for before building them.
CONVERSATION_SCOPE_GIN = IndexSpec(
    "ix_chat_conversation_scope_files",
    "chat_conversation",
    ("(context->'file_uuids')",),
    method="gin",
)
PROJECT_SCOPE_GIN = IndexSpec(
    "ix_chat_project_scope_files",
    "chat_project",
    ("(scope->'file_uuids')",),
    method="gin",
)

CHAT_SCOPE_INDEXES = (CONVERSATION_SCOPE_GIN, PROJECT_SCOPE_GIN)
