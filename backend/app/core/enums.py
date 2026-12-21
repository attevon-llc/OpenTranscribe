"""Centralized application enums.

Import enums from here instead of from model files to avoid circular
imports and to provide a single source of truth.
"""

import enum


# NOT StrEnum (UP042): str(FileStatus.X) == "FileStatus.X" is load-bearing — the
# status-detail API pins it as a characterization (test_files_management.py) and
# the redaction-guard / on-demand-analytics `str(status)` comparisons would
# silently change behavior. Convert deliberately in its own change, not a codemod.
class FileStatus(str, enum.Enum):  # noqa: UP042 - str() format is load-bearing, see comment above
    """Processing status for media files."""

    PENDING = "pending"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PROCESSING = "processing"
    COMPLETED = "completed"
    ERROR = "error"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    ORPHANED = "orphaned"
    # Abuse / DMCA / safe-harbor takedown. Distinct from the processing lifecycle
    # above: a file in ANY prior state can be quarantined. The authoritative
    # takedown flag is the dedicated ``MediaFile.is_quarantined`` column (so a
    # completed file's processing status survives a takedown and is restored on
    # release); this enum value is the surfaced display status while held.
    QUARANTINED = "quarantined"


#: The statuses a file that MAY be stuck is in: what ``file_job_queries.stuck_file_criteria``
#: selects, and what the partial indexes behind the stuck listing (``app.db.list_indexes``) hold.
STUCK_CANDIDATE_STATUSES = (
    FileStatus.PENDING,
    FileStatus.PROCESSING,
    FileStatus.ERROR,
    FileStatus.ORPHANED,
)


class TranscriptionStage(enum.StrEnum):
    """The user-facing sub-stage a ``transcription_status`` progress frame belongs to.

    The single source of truth for the ``stage`` key on the wire. Member order is the
    display order; the values are the step keys the notification card renders
    (``frontend/src/lib/notifications/processingJob.ts`` ``TRANSCRIPTION_STAGES``, pinned by
    ``tests/unit/notifications/test_transcription_stage_wire.py``). The engine emits these directly, so
    there is no second, engine-internal stage vocabulary to translate.

    ``SPEAKERS`` is the pipeline tail after the transcript is saved: voiceprint matching,
    handing speaker detection to the post stage, and completion. ``rediarize_task`` (the
    post stage, also the manual re-detect) runs ``DIARIZE`` -> ``FINALIZE`` (assign + save)
    -> ``SPEAKERS`` (voiceprints); its first frame follows a completed frame, so the client
    sees it as a new run.
    """

    PREPARE = "prepare"
    TRANSCRIBE = "transcribe"
    DIARIZE = "diarize"
    FINALIZE = "finalize"
    SPEAKERS = "speakers"


class PostProcessingTask(enum.StrEnum):
    """A per-file task that runs after the transcript is committed.

    The single source of truth for the ``tasks`` keys of the ``post_processing_status``
    WebSocket event and of ``GET /api/files/{uuid}/post-processing``
    (``app/services/files/post_processing_status.py``). The notification card files each key under
    a tier (``frontend/src/lib/notifications/processingJob.ts`` ``POST_PROCESSING_TIERS``,
    pinned to this enum by ``tests/unit/speakers/test_post_processing_status.py``), so a new member
    without a tier fails there rather than rendering nowhere.

    Voiceprints and speaker matching are not here: the stage that owns them sends
    ``transcription_status`` frames (stage ``speakers``) and the run's completion.
    """

    SEARCH_INDEXING = "search_indexing"
    FILE_FACTS = "file_facts"
    ANALYTICS = "analytics"
    REDACTION = "redaction"
    SPEAKER_ATTRIBUTES = "speaker_attributes"
    SPEAKER_IDENTIFICATION = "speaker_identification"
    SPEAKER_CLUSTERING = "speaker_clustering"
    SUMMARY = "summary"
    SUMMARY_INDEXING = "summary_indexing"
    TOPICS = "topics"
    #: Applying AI tag/collection suggestions to the file: inside topic extraction on the
    #: pipeline, and per file in a retroactive auto-label run (whose progress is otherwise
    #: one batch-scoped ``auto_label_status`` row).
    AUTO_LABEL = "auto_label"


class PostProcessingState(enum.StrEnum):
    """Where one :class:`PostProcessingTask` stands for one file.

    ``QUEUED`` and ``SKIPPED`` are decided where the task is (or is not) dispatched;
    ``STARTED``, ``DONE``, ``FAILED`` and a run-time ``SKIPPED`` come from the task itself.
    A Celery retry reports nothing, so the task stays ``STARTED`` across it.
    """

    QUEUED = "queued"
    STARTED = "started"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


#: ``StrEnum``, unlike its neighbour ``FileStatus`` above. Nothing pins ``str(...)`` of
#: this one — it is new, and the values go to the database and the wire as ``.value`` —
#: so there is no reason to carry ``FileStatus``'s deliberate exception.
class RecordedDateSource(enum.StrEnum):
    """Where ``media_file.recorded_date`` came from. **Never absent when a date is set**.

    A derived date whose origin the user cannot see, or correct, is worse than no
    date — it answers "3 meetings in March" with confidence when the truth is 5 and
    offers no way to find out. So the source travels with the value everywhere: in
    the column (``ck_media_file_recorded_date_provenance`` makes a bare date
    unrepresentable), on the wire, in the UI, and in the chat coverage block.

    Members are declared in the order the sources were *specified* (container →
    filename → transcript → llm, then the two that are not derivations). Which one
    **wins** is :data:`PRECEDENCE`, stated separately and on purpose: precedence is a
    policy that has to be explicit, recorded and surfaceable, not an artefact of the
    order somebody happened to write the members in.
    """

    #: The container said so — ffprobe/exiftool ``creation_time``. Cheapest and, for
    #: a file that has not been re-encoded, the most reliable. For an ingest path
    #: with no media (the eval-corpus injector) the source record plays this role.
    CONTAINER = "container"
    #: Parsed out of the filename. How most archives actually encode the date.
    FILENAME = "filename"
    #: The meeting stated its own date out loud. The source unique to this product —
    #: we have the words — and deterministic, so it costs no LLM and works on an
    #: ``LLM_PROVIDER``-empty deployment (#403 D6).
    TRANSCRIPT = "transcript"
    #: LLM extraction from the digest. **Seam only — nothing produces this yet.**
    #: Reserved so the opt-in Stage 7 path does not need a schema change.
    LLM = "llm"
    #: A human typed it. Outranks every derived source and is never overwritten by a
    #: later re-derivation (``recorded_date_locked``).
    MANUAL = "manual"
    #: Every source was absent. Recorded rather than left NULL so "we looked and
    #: found nothing" is distinguishable from "we never looked", which is the
    #: difference between an honest gap and an unrun resolver.
    NONE = "none"


#: Precedence, strongest first — the policy, written down once.
#:
#: ``MANUAL`` first because a hand-entered date is the only value here nobody derived.
#: The rest follow the owner's specified ordering: the container is the cheapest and
#: most reliable signal, a filename is deterministic and is how archives encode a
#: date, the transcript is the source unique to us, and the LLM is the fallback for
#: when the first three are absent or disagree.
#:
#: **Disagreement is normal, not an error** — a recording made on the 14th about the
#: 15th's meeting is an ordinary thing. So losing candidates are kept
#: (``recorded_date_candidates``) and a conflict is surfaced to the user rather than
#: silently resolved by this tuple. Picking one and discarding the others is what
#: turns a helpful inference into an unfalsifiable claim.
#:
#: ``NONE`` is excluded: it is the absence of a candidate, not one that could win.
PRECEDENCE: tuple[RecordedDateSource, ...] = (
    RecordedDateSource.MANUAL,
    RecordedDateSource.CONTAINER,
    RecordedDateSource.FILENAME,
    RecordedDateSource.TRANSCRIPT,
    RecordedDateSource.LLM,
)


class DurationSource(enum.StrEnum):
    """Where ``media_file.duration`` came from (issue #969).

    The column used to be silently overwritten by the transcript's SPEECH EXTENT
    (``max(segment.end)``) on every completed file — trailing silence, music or
    applause was discarded and nobody could tell a corrected row from an
    uncorrected one. This is the provenance that makes the two distinguishable,
    mirroring :class:`RecordedDateSource`.
    """

    #: ffprobe or exiftool read it off the container. The authoritative value.
    CONTAINER = "container"
    #: No container duration was ever recoverable, so the transcript's speech
    #: extent was used as a last resort. Shorter than the real recording by
    #: however much trailing non-speech the file has — measured at ~11s on real
    #: YouTube content.
    TRANSCRIPT_EXTENT = "transcript_extent"
    #: Every source was tried and none produced a usable duration.
    NONE = "none"


class CollectionVisibility(enum.StrEnum):
    """Who in an organization may see an organization collection (issue #1275).

    ``ORGANIZATION`` is the v422 model: every member. ``RESTRICTED`` limits it to the
    collection's creator, the organization admins and whoever it is explicitly shared with.
    A personal collection is always ``ORGANIZATION`` (``ck_collection_visibility``).
    """

    ORGANIZATION = "organization"
    RESTRICTED = "restricted"


class TakedownOrigin(enum.StrEnum):
    """Which authority currently holds a taken-down or legally held file (issue #1253).

    Stored in ``media_file.takedown_origin`` and also used as the *authority* a
    takedown actor acts with, because the rule that ties them together is one line:
    an actor may release what its own authority placed, and the platform may release
    anything. The platform's authority outranks the organization's, so an
    organization administrator can never lift a takedown the operator placed.
    """

    #: Placed by the deployment operator (platform administrators).
    PLATFORM = "platform"
    #: Placed by an administrator of the organization that owns the file.
    ORGANIZATION = "organization"


class TakedownNoticeType(enum.StrEnum):
    """What kind of legal notice (or operator action) a takedown record documents (issue #1254)."""

    DMCA = "dmca"
    COURT_ORDER = "court_order"
    ABUSE_REPORT = "abuse_report"
    #: A breach of the deployment's acceptable-use policy.
    AUP = "aup"
    OTHER = "other"
    #: No third-party notice: the operator acted on its own and recorded why.
    OPERATOR_ACTION = "operator_action"


class TakedownLinkStatus(enum.StrEnum):
    """Where one file stands under one takedown notice (issue #1254).

    ``RELEASED`` is set only by the release action, so the record can never say a file
    was restored while it is still hidden. ``REMOVED`` is set only by the removal action
    (``takedown_removal.remove_file``), after the file was destroyed under an upheld takedown.
    Both end the link.
    """

    OPEN = "open"
    COUNTER_NOTICE = "counter_notice"
    UPHELD = "upheld"
    RELEASED = "released"
    REMOVED = "removed"


class TakedownNotifyEvent(enum.StrEnum):
    """What a takedown notification told its recipient."""

    QUARANTINED = "quarantined"
    RELEASED = "released"


class TakedownNotifyStatus(enum.StrEnum):
    """The outcome of one takedown notification attempt."""

    SENT = "sent"
    FAILED = "failed"
    SKIPPED_NO_TRANSPORT = "skipped_no_transport"
    SKIPPED_NO_RECIPIENT = "skipped_no_recipient"


class ReasoningOffSwitch(enum.StrEnum):
    """What a probe concluded about a model's "do not reason" parameter (issue #64).

    Lives here rather than beside the probe because three layers read it — the
    service that measures it, the Pydantic response that carries it, and the
    capability read on the chat path — and a second copy in the schema module
    is how the wire contract and the measurement drift apart.

    **Only ``WORKS`` may render a user-facing control.** Every other value means
    the request is built exactly as it is today. The distinctions between them
    are diagnostic, not behavioural: an operator debugging a missing toggle
    needs "I never probed this" to look different from "I probed it and the
    model ignored the parameter".
    """

    #: Never probed, or the probe could not complete.
    UNKNOWN = "unknown"
    #: This provider has no off-switch parameter this build knows how to send,
    #: so there is nothing to probe. Distinct from UNKNOWN on purpose.
    UNSUPPORTED = "unsupported"
    #: Probed: the model reported no separated reasoning even when asked for it,
    #: so a switch would have nothing to turn off.
    NO_REASONING = "no_reasoning"
    #: Probed: "off" was indistinguishable from not asking. The measured
    #: gemma-4-e4b case.
    ABSENT = "absent"
    #: Probed: "off" removed the reasoning. The only value that renders a control.
    WORKS = "works"


class ContextWindowStatus(enum.StrEnum):
    """What a discovery probe concluded about a model's context window (issue #533).

    The sibling of :class:`ReasoningOffSwitch`, for the same reason it lives
    here: the probe service, the Pydantic response, and the settings UI all
    read it, and a second copy is how they drift.

    **Only ``MEASURED`` carries a number.** Every other value means the user's
    declared ``max_tokens`` stands untouched — the probe never guesses, and
    never guesses upward least of all: an over-declared window turns into
    provider 400s or silent truncation, which is the failure #533 documents.
    """

    #: Never probed, or the probe could not complete.
    UNKNOWN = "unknown"
    #: This provider exposes no discovery endpoint this build knows how to
    #: read (Anthropic/OpenRouter/custom OpenAI-clones). Distinct from UNKNOWN
    #: on purpose: "cannot ask" is different from "never asked".
    UNSUPPORTED = "unsupported"
    #: The endpoint answered but did not name this model, or named it without
    #: a window field — the number could not be read, not "there isn't one".
    NOT_FOUND = "not_found"
    #: The endpoint did not answer (connection refused, timeout, non-2xx).
    UNREACHABLE = "unreachable"
    #: The endpoint reported the model's maximum context length.
    MEASURED = "measured"


class LLMTask(enum.StrEnum):
    """The kinds of work a user can assign their own LLM connection to (v0.10.0, plan section 7.1).

    The value is stored in ``llm_task_assignment.task`` (frozen copy in the v490 CHECK, pinned by
    a test) and appears in the API path of ``/llm-settings/task-assignments/{task}``.
    """

    SUMMARY = "summary"
    #: The default for a NEW conversation; a conversation's pinned model still wins.
    CHAT = "chat"
    #: Never applied automatically: the task only chooses which model produces suggestions.
    SPEAKER_SUGGESTIONS = "speaker_suggestions"
    TOPICS = "topics"
    #: Sends raw transcript text to find personal data, so only a LOCAL connection may serve it.
    REDACTION_DETECTION = "redaction_detection"


class LLMErrorCode(enum.StrEnum):
    """Why a connection's last real call failed: a closed set, never provider error text.

    Stored in ``user_llm_settings.last_error_code`` (frozen copy in the v491 CHECK, pinned by a
    test). Provider prose can echo the prompt, so only the class of failure is kept.
    """

    AUTH_FAILED = "auth_failed"
    RATE_LIMITED = "rate_limited"
    MODEL_NOT_FOUND = "model_not_found"
    QUOTA_EXCEEDED = "quota_exceeded"
    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"
    BUDGET_REFUSED = "budget_refused"
    EGRESS_REFUSED = "egress_refused"


class LLMTestReason(enum.StrEnum):
    """Why "Test connection" failed: a closed set the settings UI maps to its own sentences.

    Returned as ``ConnectionTestResponse.reason_code`` beside the (English) ``message``. Like
    :class:`LLMErrorCode` it names a CLASS of failure and never carries provider text, which can
    echo the prompt. The frontend holds one localized sentence per member
    (``llm.connections.reason.<value>``), pinned by a test against this enum.
    """

    AUTH_FAILED = "auth_failed"
    KEY_REQUIRED = "key_required"
    STORED_KEY_UNREADABLE = "stored_key_unreadable"
    MODEL_NOT_FOUND = "model_not_found"
    ENDPOINT_NOT_FOUND = "endpoint_not_found"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    QUOTA_EXCEEDED = "quota_exceeded"
    ENDPOINT_BLOCKED = "endpoint_blocked"
    #: Server-side Google Cloud credentials (Application Default Credentials) are missing.
    ADC_UNAVAILABLE = "adc_unavailable"
    #: The server's own AWS credential chain found nothing and none were entered.
    CREDENTIALS_UNAVAILABLE = "credentials_unavailable"
    #: A region or model id the provider cannot serve (Bedrock region, inference profile).
    CONFIG_INVALID = "config_invalid"
    EMPTY_RESPONSE = "empty_response"
    PROVIDER_ERROR = "provider_error"
    UNKNOWN = "unknown"


class LLMProvider(enum.StrEnum):
    """Supported LLM providers."""

    OPENAI = "openai"
    VLLM = "vllm"
    OLLAMA = "ollama"
    ANTHROPIC = "anthropic"
    OPENROUTER = "openrouter"
    #: AWS-native, reached through boto3's Converse API (see
    #: ``services/llm_bedrock.py``). No ``base_url``. A configuration may carry its own
    #: region and AWS credentials (write-only, stored encrypted); blank means the
    #: server's region and boto3 credential chain (``services/bedrock_settings.py``).
    BEDROCK = "bedrock"
    #: Groq's OpenAI-compatible API (https://console.groq.com/docs/openai).
    GROQ = "groq"
    #: Google Gemini API through its OpenAI-compatible layer
    #: (https://aistudio.google.com/docs/openai).
    GEMINI = "gemini"
    #: Google Vertex AI through its OpenAI-compatible endpoint, signed in with the server's
    #: Application Default Credentials (``services/llm_vertex_auth.py``); no API key.
    VERTEX = "vertex"
    #: Tinfoil's confidential-computing inference (OpenAI-compatible; this server does not
    #: verify the enclave attestation, see the provider note).
    TINFOIL = "tinfoil"
    CUSTOM = "custom"
    # Legacy - kept for backward compatibility with existing database records
    CLAUDE = "claude"  # Deprecated: use ANTHROPIC instead


class NotificationType(enum.StrEnum):
    """The ``type`` of a websocket notification frame: the single source of the backend's set.

    ``frontend/src/lib/notifications/types.ts`` (``NOTIFICATION_TYPES``) and
    ``lib/websocket/frameRouting.ts`` (``FRAME_ROUTES``) must name every member
    (``tests/unit/test_notification_types_reach_the_frontend.py``). The sections of the old
    ``NOTIFICATION_TYPE_*`` constants (search reindex, embedding migration, clustering,
    sharing, trash, auto-label, redaction) are kept as the order here.
    """

    REINDEX_PROGRESS = "reindex_progress"
    REINDEX_COMPLETE = "reindex_complete"
    MIGRATION_COMPLETE = "migration_complete"
    MIGRATION_FINALIZED = "migration_finalized"
    CLUSTERING_PROGRESS = "clustering_progress"
    CLUSTERING_COMPLETE = "clustering_complete"
    CLUSTERING_FILE_COMPLETE = "clustering_file_complete"
    ATTRIBUTE_MIGRATION_PROGRESS = "attribute_migration_progress"
    ATTRIBUTE_MIGRATION_COMPLETE = "attribute_migration_complete"
    DATA_INTEGRITY_PROGRESS = "data_integrity_progress"
    DATA_INTEGRITY_COMPLETE = "data_integrity_complete"
    POST_PROCESSING_STATUS = "post_processing_status"
    COLLECTION_SHARED = "collection_shared"
    COLLECTION_SHARE_REVOKED = "collection_share_revoked"
    COLLECTION_SHARE_UPDATED = "collection_share_updated"
    COLLECTION_ACCESS_CHANGED = "collection_access_changed"
    GROUP_MEMBER_ADDED = "group_member_added"
    GROUP_MEMBER_REMOVED = "group_member_removed"
    FILE_TRASHED = "file_trashed"
    FILE_RESTORED = "file_restored"
    AUTO_LABEL_STATUS = "auto_label_status"
    REDACTION_STATUS = "redaction_status"


class TaskStatus(enum.StrEnum):
    """The lifecycle word of a ``Task`` row, on the wire as ``Task.status``."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    #: A terminal, non-error outcome: the task ran but deliberately did no real work (an
    #: idempotency guard found the result already present, or a duplicate dispatch was caught
    #: mid-flight). Distinct from COMPLETED so the Tasks UI can tell "did the work" apart from
    #: "correctly decided not to" (issue #622).
    SKIPPED = "skipped"
    #: Parked because the engine role the task needs could not serve after its bounded retries;
    #: ``system.health_check`` re-queues it when the role reports ready. Not active: the
    #: re-driven run opens a new row.
    WAITING = "waiting"


class UserErrorReason(enum.StrEnum):
    """User-facing error reasons for classification (the wire ``error_reason``)."""

    FILE_QUALITY = "file_quality"
    NO_AUDIO_TRACK = "no_audio_track"
    EMPTY_FILE = "empty_file"
    NO_SPEECH = "no_speech"
    FORMAT_ISSUE = "format_issue"
    PROCESSING_ERROR = "processing_error"
    INTERRUPTED = "interrupted"
    NETWORK_ERROR = "network_error"
    PERMISSION_ERROR = "permission_error"
    DIARIZATION_NOT_CONFIGURED = "diarization_not_configured"
    PIPELINE_NOT_RUNNABLE = "pipeline_not_runnable"
    LIVE_RECORDING_FAILED = "live_recording_failed"
    UNCLASSIFIED = "unclassified"
