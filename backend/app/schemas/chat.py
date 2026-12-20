"""Wire contracts for the RAG chat API (issue #52).

The scope shape ``{file_uuids, collection_uuids, tag_names}`` appears in the
conversation record, the create/patch bodies and the context estimator, so it is
defined once here and reused. An all-empty scope means "every transcript I can
access" — authorization is still enforced at query time, never by the scope.

Caps are deliberate abuse controls, not UI conveniences: they bound both the
Postgres scope resolution and the OpenSearch ``terms`` filter it produces.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator

from app.core import chat_defaults

SearchMode = Literal["hybrid", "semantic", "keyword"]

MAX_MESSAGE_CHARS = 8000
MAX_SYSTEM_PROMPT_CHARS = 2000
#: Largest per-conversation answer budget a client may store; the turn clamps it further.
MAX_ANSWER_TOKENS_REQUEST = 200_000

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _validate_uuid_list(values: list[str]) -> list[str]:
    """Reject anything that is not a canonical UUID, and store the rest lower case.

    One spelling, because an erasure finds the scopes that name a recording by an exact match on
    the lower-case text (``message_source_queries.strip_scope_files``).
    """
    for value in values:
        if not _UUID_RE.match(value):
            raise ValueError(f"Invalid UUID: {value!r}")
    return [value.lower() for value in values]


class ChatWarningCode(StrEnum):
    """Codes a ``warning`` SSE frame's ``code`` field may carry (issue #52+).

    Must mirror `frontend/src/lib/types/chat.ts`'s ``ChatWarningCode`` union
    exactly — a code present on only one side means either the server reports
    a problem nobody ever sees (missing from the TS union, silently dropped by
    the client) or the client claims to handle a code the server never sends.
    `tests/unit/schemas/test_chat_sse_contract.py` checks both directions.

    The chat service builds every ``warning`` frame's ``code`` from this enum
    (`tests/unit/chat/test_warning_frames_use_the_enum.py` fails on a literal).
    """

    CONTEXT_DROPPED = "context_dropped"
    NO_CONTEXT = "no_context"
    #: The chunk-plane search itself raised or had no OpenSearch client,
    #: distinct from `NO_CONTEXT` where the search ran and genuinely found
    #: nothing (issue #438's open half — landed on `frontend/src/lib/types/
    #: chat.ts` and in `services/search/chunk_retrieval.py` while this enum
    #: was being written; added here so the two sides agree).
    RETRIEVAL_FAILED = "retrieval_failed"
    UNSUPPORTED_LANGUAGE = "unsupported_language"
    #: A speaker filter matched more than one candidate and could not be
    #: resolved to a single person without asking (no emitter yet).
    AMBIGUOUS_SPEAKER = "ambiguous_speaker"
    #: A recurrence/trend block was requested but could not be produced for
    #: this scope (no emitter yet).
    RECURRENCE_UNAVAILABLE = "recurrence_unavailable"
    #: The router's query plan could not be built or failed to execute, and
    #: the turn fell back to an unplanned answer (no emitter yet).
    PLAN_FAILED = "plan_failed"
    #: The question's detected language did not match what the router
    #: expected/could route with confidence (no emitter yet).
    ROUTER_LANGUAGE_UNMATCHED = "router_language_unmatched"


class ChatScope(BaseModel):
    """Which transcripts a conversation may retrieve from (empty = all accessible).

    ``speakers`` is a different axis from the other three: files, collections and
    tags choose WHICH RECORDINGS to search, while speakers narrow to WHO WAS
    TALKING within them. Because chunks are speaker turns, a speaker filter is
    exact — "what did Dana say about pricing" retrieves only Dana's words.
    """

    file_uuids: list[str] = Field(default_factory=list, max_length=100)
    collection_uuids: list[str] = Field(default_factory=list, max_length=20)
    tag_names: list[str] = Field(default_factory=list, max_length=20)
    speakers: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("file_uuids", "collection_uuids")
    @classmethod
    def _check_uuids(cls, v: list[str]) -> list[str]:
        return _validate_uuid_list(v)

    @field_validator("tag_names", "speakers")
    @classmethod
    def _check_names(cls, v: list[str]) -> list[str]:
        for name in v:
            if not name.strip() or len(name) > 200:
                raise ValueError("Names must be 1-200 characters")
        return v

    @property
    def is_empty(self) -> bool:
        """Whether the RECORDING scope is unset (speakers are a separate axis).

        Speakers deliberately do not count here: "everything Dana said, across
        all my recordings" is a valid and useful scope, and it still resolves
        the file set to "all accessible".
        """
        return not (self.file_uuids or self.collection_uuids or self.tag_names)


class ConversationSettings(BaseModel):
    """Per-conversation overrides (None = inherit the user's default).

    ``max_tokens`` and ``top_p`` are validated for shape only. The real ceiling
    is the model's context window and any per-tenant cap, neither of which is
    knowable here — both are applied when the turn is assembled.
    """

    use_context: bool | None = None
    system_prompt: str | None = Field(default=None, max_length=MAX_SYSTEM_PROMPT_CHARS)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=256, le=MAX_ANSWER_TOKENS_REQUEST)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    search_mode: SearchMode | None = None
    #: Whether the model should reason before answering (issue #64). ``False``
    #: is honoured **only** where a probe measured a working off-switch for the
    #: model in play (``services/llm_reasoning``); on every other model the
    #: request is built exactly as it is today, because a provider accepting the
    #: parameter is not evidence the model obeys it. Storing a preference the
    #: current model cannot honour is deliberate — it applies again if the
    #: conversation is later pointed at a model that can.
    reasoning: bool | None = None


class ConversationCreate(BaseModel):
    """The request body that starts a conversation."""

    title: str | None = Field(default=None, max_length=255)
    scope: ChatScope = Field(default_factory=ChatScope)
    llm_config_uuid: str | None = None
    settings: ConversationSettings | None = None
    # Joining a project makes the conversation inherit its scope and prompt layer.
    project_uuid: str | None = None


class ConversationUpdate(BaseModel):
    """PATCH body — only provided fields are applied."""

    title: str | None = Field(default=None, max_length=255)
    is_archived: bool | None = None
    scope: ChatScope | None = None
    llm_config_uuid: str | None = None
    settings: ConversationSettings | None = None
    # "" moves the conversation out to ungrouped; None leaves it where it is.
    project_uuid: str | None = None


class Citation(BaseModel):
    """One retrieved excerpt the answer may reference as ``[n]``.

    The FULL union across every citation kind the RAG pipeline can produce (issue #464 amendment
    a).

    ⚠️ **Widened deliberately, ALL AT ONCE, rather than kind by kind.** Pydantic
    v2 silently DROPS a dict key that is not a declared field on validation (no
    ``extra="forbid"`` here, by the repo's own no-aliases-anywhere convention) —
    and ``ChatMessageOut.citations`` validates straight from the persisted
    ``chat_message.citations`` JSONB column (``models/chat.py``,
    ``Mapped[list | None]``) every time a conversation is reloaded. Before this
    widening, ``chat/citations.py.build_citation`` already put ``kind`` and
    ``digest_section`` into that dict at STREAM time (`KIND_CHUNK` /
    `KIND_DIGEST`, ``chunk.source.digest_section``) and both survived the SSE
    frame — but neither field existed here, so both were silently gone the
    moment the SAME message was read back after a reload: a digest citation the
    user saw correctly labelled mid-stream rendered as an ordinary quote after
    a refresh, with no error anywhere. Any later citation kind should reuse
    this union rather than re-triggering the same silent-drop bug and
    re-migrating every already-persisted message a second time.

    ``kind`` values in play: ``"chunk"`` (a transcript speech turn — the
    default, matching every citation minted before this field existed),
    ``"digest"`` (extractive prose spanning several turns — never a quote),
    ``"summary"`` (issue #464 — LLM-generated prose about the recording; a
    LABELLED INTERPRETATION, never a quote, and never attributed to a
    speaker).

    ``snippet`` is stored/returned post-masking, matching what was sent to the LLM.
    """

    id: int
    #: See the kind list in the class docstring. Untyped ``str`` rather than a
    #: ``Literal``/enum on purpose: a new kind added by a later lane, in a file
    #: outside this one, must not need an edit here to stay valid.
    kind: str = "chunk"
    file_uuid: str
    title: str = ""
    chunk_index: int = 0
    #: ``None`` for a kind with no natural single timestamp (``"summary"``) —
    #: the absence is a first-class case here for the same reason the
    #: frontend ``ChatSource`` type makes it optional, not a ``0`` sentinel a
    #: client would render as 0:00.
    start_time: float | None = 0.0
    end_time: float | None = None
    speaker: str | None = None
    snippet: str = ""
    #: Set for ``kind in ("digest", "summary")`` — which extractive section (or,
    #: for a summary citation, the sentinel index ``chat/mapreduce.
    #: scope_digest_hits`` uses) the citation draws from. ``None`` for a chunk.
    digest_section: int | None = None
    #: Issue #526, ``kind == "chunk"`` ONLY. True when ``chat/context_expansion.py``
    #: widened this citation's ``start_time``/``end_time``/``snippet`` to the
    #: chunk's surrounding exchange before masking — see
    #: ``chat/citations.py.build_citation``'s docstring for why this can never
    #: disagree with the widened span it describes, and why it exists at all
    #: (``chunk_index`` still names the ORIGINAL, unexpanded indexed chunk).
    #: Absent/``False`` on every citation minted before this field existed,
    #: which is the correct read for them: none of them were ever expanded.
    expanded: bool = False
    #: Issue #832. The whitespace-normalized length of the excerpt BEFORE
    #: truncation (``chat/citations.py``'s ``content_chars``) — a plain integer
    #: count, never text. ``None`` is correct for any citation persisted before
    #: this field existed, matching the "silently dropped, not fabricated" rule
    #: this class's docstring already documents for ``kind``/``digest_section``:
    #: a field absent from this schema is stripped on every reload, so a new
    #: field must be declared here or it vanishes the moment the SAME message
    #: is read back.
    content_chars: int | None = None


class ChatMessageOut(BaseModel):
    """A chat message as returned to the client."""

    model_config = ConfigDict(from_attributes=True)

    uuid: str
    role: str
    content: str
    # A provider's separately-streamed reasoning/"thinking" text (v384). None for
    # user messages and for any assistant reply whose provider never streamed one.
    reasoning_content: str | None = None
    citations: list[Citation] | None = None
    msg_metadata: dict[str, Any] | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    tokens_estimated: bool = False
    provider: str | None = None
    model: str | None = None
    status: str = "complete"
    error: str | None = None
    # Issue #1213: ``source_deleted`` = a recording this answer drew on was deleted (text
    # kept); ``withdrawn`` = it was erased, or is under takedown (``content`` is empty). The UI
    # renders the localized note or tombstone; the backend never stores that text.
    source_state: Literal["source_deleted", "withdrawn"] | None = None
    created_at: datetime | None = None


class ConversationSummary(BaseModel):
    """Sidebar row — no messages."""

    model_config = ConfigDict(from_attributes=True)

    uuid: str
    title: str | None = None
    is_archived: bool = False
    last_message_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    message_count: int = 0
    # NULL = ungrouped. The sidebar groups on this.
    project_uuid: str | None = None


class ConversationDetail(ConversationSummary):
    """A conversation with its scope and settings."""

    # Pydantic v2 deep-copies model defaults per instance, so a bare instance is
    # safe here and keeps mypy happy (default_factory over a BaseModel subclass
    # trips the plugin's overload resolution).
    scope: ChatScope = ChatScope()
    settings: ConversationSettings = ConversationSettings()
    llm_config_uuid: str | None = None
    use_context: bool = True  # resolved value (conversation override ∪ user default)
    # True when no recording the scope names explicitly is reachable by the caller any more
    # (destroyed, or no longer shared) and nothing else (collection, tag) keeps it alive: the
    # next turn would answer 409 chat_scope_unavailable.
    scope_unavailable: bool = False
    # Whose scope is the unavailable one: the conversation's own picks, or the project's that it
    # inherits (choosing "search all" clears the conversation's own scope, which then falls back
    # to the project's, so the UI must send the user to the project). None when available.
    scope_unavailable_reason: Literal["conversation", "project"] | None = None
    # Of ``scope.file_uuids``, how many the caller can still reach (same rule as
    # ``scope_unavailable``): the context bar's source count, so a deleted pick stops counting.
    scope_files_available: int = 0


class ConversationList(BaseModel):
    """One keyset page of the sidebar; pass ``next_cursor`` back as ``cursor`` for the next."""

    conversations: list[ConversationSummary]
    limit: int
    next_cursor: str | None


class ProjectCreate(BaseModel):
    """A new project. Everything except the name is optional."""

    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    system_prompt: str | None = Field(default=None, max_length=MAX_SYSTEM_PROMPT_CHARS)
    scope: ChatScope = ChatScope()
    llm_config_uuid: str | None = None


class ProjectUpdate(BaseModel):
    """PATCH body — only provided fields are applied."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    system_prompt: str | None = Field(default=None, max_length=MAX_SYSTEM_PROMPT_CHARS)
    scope: ChatScope | None = None
    llm_config_uuid: str | None = None
    is_archived: bool | None = None


class ProjectSummary(BaseModel):
    """Sidebar group header."""

    model_config = ConfigDict(from_attributes=True)

    uuid: str
    name: str
    description: str | None = None
    is_archived: bool = False
    conversation_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ProjectDetail(ProjectSummary):
    """A chat project with its system prompt."""

    system_prompt: str | None = None
    scope: ChatScope = ChatScope()
    llm_config_uuid: str | None = None
    # True when the project pins any recordings, i.e. new chats inherit a scope
    # rather than searching everything. Surfaced so the UI can say so plainly.
    has_scope: bool = False


class ProjectList(BaseModel):
    """The user's chat projects."""

    projects: list[ProjectSummary]
    total: int


class MessageList(BaseModel):
    """One keyset page of a thread, oldest first; ``next_cursor`` continues it."""

    messages: list[ChatMessageOut]
    limit: int
    next_cursor: str | None


class MessageCreate(BaseModel):
    """The request body that sends one user message."""

    content: str = Field(..., min_length=1, max_length=MAX_MESSAGE_CHARS)
    search_mode: SearchMode | None = None


class ChatUserSettings(BaseModel):
    """Per-user chat defaults (``GET/PUT /user-settings/chat``).

    ``final_chunks`` and ``rerank_enabled`` are preferences that may only ever
    TIGHTEN the admin's platform values — a user can make their own chats
    cheaper and faster, never more expensive than the operator permits. ``None``
    inherits. The clamp itself lives in ``apply_user_preferences``; the ceiling
    is not knowable here.
    """

    system_prompt: str = Field("", max_length=MAX_SYSTEM_PROMPT_CHARS)
    use_context_default: bool = True
    default_search_mode: SearchMode = "hybrid"
    final_chunks: int | None = Field(default=None, ge=1, le=50)
    rerank_enabled: bool | None = None
    # Response-only: what this user's chats actually get (their stored value clamped by the
    # admin ceiling, else the admin value). The UI renders it and never derives a default.
    effective_rerank_enabled: bool = False


class ChatUserSettingsUpdate(BaseModel):
    """A change to the user's chat settings; ``None`` fields stay unchanged."""

    system_prompt: str | None = Field(default=None, max_length=MAX_SYSTEM_PROMPT_CHARS)
    use_context_default: bool | None = None
    default_search_mode: SearchMode | None = None
    final_chunks: int | None = Field(default=None, ge=1, le=50)
    rerank_enabled: bool | None = None


class ContextEstimate(BaseModel):
    """How much of the model's context window a scope would occupy.

    ``context_window`` is ``None`` when no model window is known and the caller supplied no
    ``assumed_context_window``: a made-up number would read as a measurement (it once
    under-measured several evaluation runs at 8192), so ``pct`` is ``None`` and
    ``warning_level`` is ``"unknown"`` instead.
    """

    file_count: int
    estimated_tokens: int
    context_window: int | None
    #: ``model`` = the user's configured model's window; ``assumed`` = the caller's
    #: ``assumed_context_window`` (only used when no model window is known); ``unknown``.
    context_window_source: Literal["model", "assumed", "unknown"]
    #: Why no model window is known. Set when ``context_window_source`` is not ``model``.
    context_window_unknown_reason: Literal["llm_not_configured", "llm_config_unusable"] | None = (
        None
    )
    pct: float | None
    warning_level: Literal["ok", "warn", "over", "unknown"] = "ok"


class AnswerBudget(BaseModel):
    """The reply budget a turn would use for one model, so the UI can show it.

    Computed by the same ``resolve_answer_tokens`` the stream uses, so what the
    settings panel calls "default" is exactly what an unset conversation sends,
    and ``max_tokens`` is exactly where a larger override is clamped — the clamp
    is shown to the user rather than applied silently.
    """

    #: Sent as ``max_tokens`` when the conversation sets no override.
    default_tokens: int
    #: The largest override honoured (tenant cap and half the context window).
    max_tokens: int
    #: The model's (measured-narrowed) context window the two are derived from.
    context_window: int


class ChatAdminSettings(BaseModel):
    """Platform-admin RAG knobs (all DB-backed SystemSettings; no ``.env`` vars).

    Defaults are the ``core.chat_defaults`` constants the server applies
    (``services/chat/settings.ChatSettings``), so the OpenAPI document cannot advertise others.
    """

    candidate_pool: int = Field(default=chat_defaults.DEFAULT_CHAT_RAG_CANDIDATE_POOL, ge=1, le=500)
    final_chunks: int = Field(default=chat_defaults.DEFAULT_CHAT_RAG_FINAL_CHUNKS, ge=1, le=100)
    max_chunks_per_file: int = Field(
        default=chat_defaults.DEFAULT_CHAT_RAG_MAX_CHUNKS_PER_FILE, ge=1, le=50
    )
    rerank_enabled: bool = chat_defaults.DEFAULT_CHAT_RAG_RERANK_ENABLED
    rerank_max_pairs: int = Field(
        default=chat_defaults.DEFAULT_CHAT_RAG_RERANK_MAX_PAIRS, ge=1, le=500
    )
    query_rewrite_enabled: bool = chat_defaults.DEFAULT_CHAT_RAG_QUERY_REWRITE_ENABLED
    cache_ttl_seconds: int = Field(
        default=chat_defaults.DEFAULT_CHAT_RAG_CACHE_TTL_SECONDS, ge=0, le=86400
    )
    semantic_cache_enabled: bool = chat_defaults.DEFAULT_CHAT_RAG_SEMANTIC_CACHE_ENABLED
    semantic_cache_threshold: float = Field(
        default=chat_defaults.DEFAULT_CHAT_RAG_SEMANTIC_CACHE_THRESHOLD, ge=0.5, le=1.0
    )
    history_max_turns: int = Field(
        default=chat_defaults.DEFAULT_CHAT_HISTORY_MAX_TURNS, ge=1, le=50
    )
    messages_per_hour: int = Field(
        default=chat_defaults.DEFAULT_CHAT_MESSAGES_PER_HOUR, ge=1, le=10000
    )
    max_concurrent_streams: int = Field(
        default=chat_defaults.DEFAULT_CHAT_MAX_CONCURRENT_STREAMS, ge=1, le=20
    )
    retention_days: int = Field(default=chat_defaults.DEFAULT_CHAT_RETENTION_DAYS, ge=0, le=3650)
    speaker_facet_content_scope: bool = (
        chat_defaults.DEFAULT_CHAT_AGGREGATE_SPEAKER_FACET_CONTENT_SCOPE
    )
    speaker_stats_enabled: bool = chat_defaults.DEFAULT_CHAT_AGGREGATE_SPEAKER_STATS_ENABLED
    map_tier_summaries: bool = chat_defaults.DEFAULT_CHAT_MAP_TIER_SUMMARIES
    speaker_resolver_enabled: bool = chat_defaults.DEFAULT_CHAT_SPEAKER_RESOLVER_ENABLED
    map_tier_speaker_summaries: bool = chat_defaults.DEFAULT_CHAT_MAP_TIER_SPEAKER_SUMMARIES
    recurrence_enabled: bool = chat_defaults.DEFAULT_CHAT_RECURRENCE_ENABLED
    planner_enabled: bool = chat_defaults.DEFAULT_CHAT_PLANNER_ENABLED
    planner_max_parallel_legs: int = Field(
        default=chat_defaults.DEFAULT_CHAT_PLANNER_MAX_PARALLEL_LEGS, ge=1, le=8
    )
    enrichment_enabled: bool = chat_defaults.DEFAULT_CHAT_ENRICHMENT_ENABLED
    trace_enabled: bool = chat_defaults.DEFAULT_CHAT_TRACE_ENABLED
    context_expansion_enabled: bool = chat_defaults.DEFAULT_CHAT_CONTEXT_EXPANSION_ENABLED
    overview_citable: bool = chat_defaults.DEFAULT_CHAT_OVERVIEW_CITABLE
    overview_block_rule: bool = chat_defaults.DEFAULT_CHAT_OVERVIEW_BLOCK_RULE
    overview_after_excerpts: bool = chat_defaults.DEFAULT_CHAT_OVERVIEW_AFTER_EXCERPTS


class ChatAdminSettingsUpdate(BaseModel):
    """A change to the deployment's chat settings; ``None`` fields stay unchanged."""

    candidate_pool: int | None = Field(default=None, ge=1, le=500)
    final_chunks: int | None = Field(default=None, ge=1, le=100)
    max_chunks_per_file: int | None = Field(default=None, ge=1, le=50)
    rerank_enabled: bool | None = None
    rerank_max_pairs: int | None = Field(default=None, ge=1, le=500)
    query_rewrite_enabled: bool | None = None
    cache_ttl_seconds: int | None = Field(default=None, ge=0, le=86400)
    semantic_cache_enabled: bool | None = None
    semantic_cache_threshold: float | None = Field(default=None, ge=0.5, le=1.0)
    history_max_turns: int | None = Field(default=None, ge=1, le=50)
    messages_per_hour: int | None = Field(default=None, ge=1, le=10000)
    max_concurrent_streams: int | None = Field(default=None, ge=1, le=20)
    retention_days: int | None = Field(default=None, ge=0, le=3650)
    speaker_facet_content_scope: bool | None = None
    speaker_stats_enabled: bool | None = None
    map_tier_summaries: bool | None = None
    speaker_resolver_enabled: bool | None = None
    map_tier_speaker_summaries: bool | None = None
    recurrence_enabled: bool | None = None
    planner_enabled: bool | None = None
    planner_max_parallel_legs: int | None = Field(default=None, ge=1, le=8)
    enrichment_enabled: bool | None = None
    trace_enabled: bool | None = None
    context_expansion_enabled: bool | None = None
    overview_citable: bool | None = None
    overview_block_rule: bool | None = None
    overview_after_excerpts: bool | None = None
