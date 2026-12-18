import uuid as uuid_pkg
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import ColumnElement
from sqlalchemy import DateTime
from sqlalchemy import Enum as SAEnum
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import exists
from sqlalchemy import not_
from sqlalchemy import text

# ``TranscriptSegment`` declares a column literally named ``text``, which shadows
# ``sqlalchemy.text`` inside that class body. The alias is the only way to reach
# the SQL construct from there.
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.orm import synonym
from sqlalchemy.sql import func

from app.core.enums import FileStatus  # re-exported for backward compat
from app.core.infra_requeue_reset import register as _register_infra_requeue_reset
from app.db.base import Base
from app.models.ownership import OwnerSinceMixin
from app.utils.uuid7 import uuid7

if TYPE_CHECKING:
    from app.models.collection import CollectionMember
    from app.models.file_facts import FileFacts
    from app.models.speaker import Speaker
    from app.models.tag import FileTag
    from app.models.topic import TopicSuggestion
    from app.models.upload_batch import UploadBatch
    from app.models.user import User
    from app.services.takedown.media_revocation import MediaRevocationReport


#: Per-file voiceprint consent states (issue #1356): the single source for the CHECK, the schemas
#: and the privacy gate. ``unspecified`` = never stated; ``granted`` = the uploader stated the
#: speakers agreed (a recorded claim, never verified); ``declined`` = no voiceprints for this file.
VOICEPRINT_CONSENT_STATES = ("unspecified", "granted", "declined")

#: Who moved a file to the trash (issue #1101, v463): ``user`` = a person deleted it. ``retention``
#: is allowed by the CHECK but not written today: retention expiry hard-deletes.
TRASH_ORIGINS = ("user", "retention")


class MediaFile(OwnerSinceMixin, Base):
    __tablename__ = "media_file"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # No index=True: the UNIQUE constraint's own index (media_file_uuid_key) serves every uuid
    # lookup, and v501 dropped the plain duplicate beside it.
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("user.id"), nullable=False)
    # Cloud-edition seam: tenant scope (NULL = personal). Written by the cloud layer.
    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id"), nullable=True, index=True
    )
    filename: Mapped[str | None] = mapped_column(String, index=True)
    storage_path: Mapped[str] = mapped_column(String, nullable=False)  # Path in MinIO/S3
    upload_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # When processing completed
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)  # Duration in seconds
    # Where ``duration`` came from (v431, issue #969) — mirrors ``recorded_date_source``.
    # NULL means "written before #969 was fixed; provenance unknown" — the pre-fix
    # pipeline unconditionally overwrote this column with the transcript's speech
    # extent, so an un-backfilled NULL row's duration is presumptively wrong. See
    # ``app.core.enums.DurationSource``.
    duration_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # BigInteger, not Integer: the column is bigint in Postgres and the app
    # advertises 15 GB uploads (MAX_UPLOAD_BYTES), well past Integer's 2.1 GB
    # ceiling. The model said Integer while the database said bigint — reads
    # still worked (Python ints are arbitrary precision), but the model was
    # wrong, DDL generated from it would have been too narrow, and the sibling
    # models (pipeline_timing.file_size_bytes, watch_source) already use
    # BigInteger. Found by scripts/guards/check-schema-drift.py.
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)  # Size in bytes
    content_type: Mapped[str] = mapped_column(String, nullable=False)  # MIME type
    is_public: Mapped[bool | None] = mapped_column(
        Boolean, default=False
    )  # Whether file is publicly accessible
    language: Mapped[str | None] = mapped_column(String, nullable=True)  # Detected language code
    # Legacy column had no explicit nullable= → DDL is nullable. Keep nullable=True for
    # schema-equivalence, but type the attribute as non-Optional: a default=PENDING is
    # always applied so it is never None in practice, and call sites read `.value`
    # unconditionally. (The Mapped[] annotation and the explicit nullable= kwarg are
    # allowed to disagree; the kwarg drives DDL.)
    status: Mapped[FileStatus] = mapped_column(
        SAEnum(
            FileStatus,
            native_enum=False,
            create_constraint=False,
            values_callable=lambda e: [s.value for s in e],
        ),
        nullable=True,
        default=FileStatus.PENDING,
        index=True,
    )
    summary_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )  # Complete structured AI summary (flexible format)
    # Vestigial (#67): a document id in the retired ``transcript_summaries`` index.
    # Nothing sets it any more — ``summary_data`` above is the only copy of a
    # summary — but existing rows on an upgraded deployment still carry one, so
    # readers tolerate it and the clear paths (regenerate / reprocess / delete)
    # drain it. Kept rather than dropped because a migration that removes it is a
    # destructive change to user rows for no functional gain.
    summary_opensearch_id: Mapped[str | None] = mapped_column(String, nullable=True)
    summary_status: Mapped[str | None] = mapped_column(
        String, default="pending", nullable=True
    )  # pending, processing, completed, failed, not_configured, disabled
    summary_schema_version: Mapped[int | None] = mapped_column(
        Integer, default=1
    )  # Track summary schema evolution
    asr_task: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # The ASR task that ran: "transcribe" or "translate" (None: saved before v483)

    # Content redaction lifecycle (detection runs once per transcript, cached on segments)
    redaction_status: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # pending | processing | done | failed (None = not yet run)
    redaction_model_version: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Detector model version that produced the cached spans (for upgrade re-index)
    # Which detectors the cached spans actually REFLECT. `redaction_status = done` says
    # the scan finished, not that every detector ran: an unavailable one is reported as
    # skipped and still reaches `done` (see detectors/DetectorUnavailableError). Without
    # this, a read path could mask nothing, report success, and send unexamined PII to a
    # provider. NULL = scanned before v392, coverage unknown — see
    # `services/redaction/coverage.py` for why that is trusted rather than refused.
    redaction_coverage: Mapped[list[str] | None] = mapped_column(ARRAY(String), nullable=True)
    # Client-declared content fingerprint of the source the user selected — the
    # file itself for a plain upload, the SOURCE VIDEO for client-extracted audio.
    # imohash (32 hex) since issue #342; SHA-256 (64 hex) on rows predating it.
    # Compared by exact equality only, so the two vintages never collide.
    file_hash: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    # Constant-time content fingerprint (first/middle/last byte samples + size).
    # Complements file_hash for server-side dedup + artifact cache keys. Not
    # collision-resistant; do NOT use for security-sensitive equality checks.
    imohash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    thumbnail_path: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Path to video thumbnail in storage
    # Pre-rendered playback copy (``playback.storage_mode = pre_render``, a follow-up); NULL
    # under the default ``on_demand`` mode, where the engine transcodes a viewer's request.
    # Deleted and quarantine-tagged together with the original when set.
    playback_path: Mapped[str | None] = mapped_column(String, nullable=True)
    # How a browser plays the original: ``{"v": 1, "route": direct|hls_copy|hls_video|hls_audio, ...}``
    # (``services/playback/decision.build_profile``). NULL = not probed yet, read as direct.
    playback_profile: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    # Detailed metadata fields
    metadata_raw: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )  # Complete raw metadata from extraction
    metadata_important: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )  # Important metadata for display

    # Waveform visualization data
    waveform_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )  # Cached waveform data for visualization

    # Media technical specs
    media_format: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Container format (MP4, MOV, etc.)
    codec: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Codec used (H.264, AAC, etc.)
    frame_rate: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # Frames per second for video
    frame_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )  # Total frames for video
    resolution_width: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )  # Video width in pixels
    resolution_height: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )  # Video height in pixels
    aspect_ratio: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Aspect ratio (16:9, etc.)

    # Audio specs
    audio_channels: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )  # Number of audio channels
    audio_sample_rate: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )  # Audio sample rate (Hz)
    audio_bit_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Audio bit depth
    # Every audio track ffprobe found at ingest (issue #1263, v469): a list of
    # {index, codec, channels, language, title, default}; ``index`` is the N of ``-map 0:a:N``.
    # NULL = not probed yet.
    audio_streams: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    # The track the user chose to transcribe and play. NULL = the first audio stream, which is
    # what every decode path read before v469. Read through ``utils.audio_stream``.
    audio_stream_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Creation information
    #
    # ⚠️ ``creation_date`` is the CONTAINER's claim and nothing else. It used to be
    # the end of a silent fallback chain (container metadata → filesystem mtime →
    # ``upload_time``) that recorded no provenance, so a value copied from
    # ``upload_time`` was indistinguishable from one read out of the file. That chain
    # is gone: the fallbacks are now explicit ``recorded_date_source`` values below.
    # Rows written before v391 may still hold a laundered value, which is exactly why
    # v391 does not backfill ``recorded_date`` from this column.
    creation_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Original creation date, as the container states it (NULL = the container did not)
    last_modified_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Last modified date

    # --- When the recording actually happened, and how we know (v391, #403 R7) ---
    #
    # Distinct from ``upload_time`` (when the bytes arrived) and from ``creation_date``
    # (what the container claims). This is the resolved answer to "when did this
    # meeting happen", and it never travels without its source — see
    # ``app.core.enums.RecordedDateSource``.
    # No ``index=True``: that would declare a FULL index under the same name the
    # migration gives a PARTIAL one, which is precisely the ORM/DDL disagreement
    # ``test_orm_ddl_divergence`` exists to catch. The partial index is declared in
    # ``__table_args__`` instead, with its predicate.
    recorded_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_date_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    recorded_date_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Every source's observation, winner and losers alike, so a disagreement is
    #: inspectable instead of buried in whichever branch of the resolver ran first.
    recorded_date_candidates: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, nullable=True
    )
    #: The user set the date by hand. No re-derivation may overwrite a locked row —
    #: this is what makes "you can correct it" permanent rather than true until the
    #: next reindex.
    recorded_date_locked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )

    # Device information
    device_make: Mapped[str | None] = mapped_column(String, nullable=True)  # Device manufacturer
    device_model: Mapped[str | None] = mapped_column(String, nullable=True)  # Device model

    # Content information
    title: Mapped[str | None] = mapped_column(String, nullable=True)  # Content title from metadata
    author: Mapped[str | None] = mapped_column(String, nullable=True)  # Content author/artist
    description: Mapped[str | None] = mapped_column(Text, nullable=True)  # Content description
    source_url: Mapped[str | None] = mapped_column(
        String(2048), nullable=True
    )  # Original source URL (e.g., YouTube URL)

    # Task tracking and error handling fields
    active_task_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )  # Current Celery task ID
    task_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # When current task started
    task_last_update: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Last task progress update
    cancellation_requested: Mapped[bool | None] = mapped_column(
        Boolean, default=False
    )  # User requested cancellation
    retry_count: Mapped[int | None] = mapped_column(Integer, default=0)  # Number of retry attempts
    max_retries: Mapped[int | None] = mapped_column(
        Integer, default=3
    )  # Maximum retry attempts allowed
    last_error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # Last error encountered
    error_category: Mapped[str | None] = mapped_column(
        String(50), nullable=True, index=True
    )  # Classified error type
    force_delete_eligible: Mapped[bool | None] = mapped_column(
        Boolean, default=False
    )  # Can be force deleted if orphaned
    recovery_attempts: Mapped[int | None] = mapped_column(
        Integer, default=0
    )  # Number of recovery attempts
    last_recovery_attempt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Last recovery attempt time

    # Processing model tracking
    whisper_model: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # e.g., "large-v3-turbo", "large-v3"
    requested_whisper_model: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Model user asked for at upload
    # What the column holds since the catalog gained Parakeet: any catalog model id, not only a
    # Whisper one. The column keeps its name (no migration); new code reads this alias.
    requested_local_model = synonym("requested_whisper_model")
    # The rest of the file's per-file request, so a retry or recovery re-dispatches what the
    # user chose rather than falling back to defaults. NULL = "not asked" (saved setting wins).
    requested_disable_diarization: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # v470 (issue #1263): the language forced for one run; NULL = the user's saved setting.
    requested_source_language: Mapped[str | None] = mapped_column(Text, nullable=True)
    diarization_model: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # e.g., "pyannote/speaker-diarization-3.1"
    embedding_mode: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # "v3" (512d) or "v4" (256d)

    # ASR provider tracking
    asr_provider: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Provider used (local/deepgram/etc.)
    asr_model: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Model used for transcription
    diarization_provider: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Provider used for diarization
    diarization_disabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )  # True when user explicitly skipped diarization
    # Per-step provider/model/where record (issue #1229), {"v": 1, "steps": {...}}. Written
    # only by services/file_provenance.record_stage (one atomic jsonb_set); NULL = processed
    # before recording began. Deferred: the gallery loads this row whole and never reads it.
    processing_provenance: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True, deferred=True
    )

    # Upload batch tracking
    upload_batch_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("upload_batch.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Abuse / DMCA / safe-harbor takedown (issue: abuse intake). Independent of
    # the processing ``status`` so a COMPLETED file can be taken down and later
    # restored to exactly its prior state. While quarantined the file is excluded
    # from every read surface (gallery list, detail, search, streaming, download,
    # thumbnail) for non-admins; admins still see it for review. The original
    # transcript/media are NEVER deleted by a takedown — masking/hiding is a
    # read-time transform, the row stays for the audit + appeal trail.
    is_quarantined: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", index=True
    )
    quarantine_reason: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # Free-text takedown reason (DMCA notice ref, AUP clause, etc.)
    quarantined_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # When the takedown was applied
    quarantined_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id"), nullable=True
    )  # Admin who applied the takedown
    pre_quarantine_status: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # Processing status at takedown time, restored verbatim on release (v371)
    # Source-of-truth legal hold. When set, the storage object is protected from
    # deletion (best-effort S3/MinIO object legal-hold mirrors this flag) so the
    # evidence can't be destroyed while a dispute/notice is open.
    legal_hold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Which authority holds the file (issue #1253, v442): ``TakedownOrigin`` value,
    # 'platform' or 'organization'. "Platform wins": an organization administrator can
    # release only what an organization placed. Set only by ``takedown_service``; a
    # database trigger keeps it consistent with the two flags above (held with no
    # origin reads as 'platform', nothing held means no origin), so a writer that sets
    # ``is_quarantined`` directly can never leave a file the organization could release.
    takedown_origin: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Per-file voiceprint consent (issue #1356, v454). See ``VOICEPRINT_CONSENT_STATES``. Read by
    # ``services/privacy/policy`` after the layered switches; only ever RESTRICTS.
    voiceprint_consent: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unspecified", server_default="unspecified"
    )
    voiceprint_consent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    voiceprint_consent_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    # A recording that is still being made over a live session (v480, issue #69). While its
    # ``live_session`` is not ``ended`` the live sweeper, not stuck-file recovery, owns the row.
    live: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Where the file came from (v494, transcript import #797). NULL = an upload, which every row
    # that predates the column is. ``import`` marks a transcript with no media: its
    # ``storage_path`` is a ``no-media/`` sentinel the storage seam refuses to read, and the
    # reprocess, waveform, download and playback surfaces refuse it by this column.
    source_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Trash state (issue #1101, v463). NULL ``deleted_at`` = live. Read only through
    # ``app.services.files.file_availability`` (``tests/unit/test_file_availability_single_source.py``):
    # a trashed file is unavailable on every normal read surface, for everyone.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("user.id", ondelete="SET NULL", name="fk_media_file_deleted_by_user"),
        nullable=True,
    )
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trash_origin: Mapped[str | None] = mapped_column(String(16), nullable=True)

    if TYPE_CHECKING:
        # Non-persisted, TYPE_CHECKING-only: `takedown_service.quarantine_file`/
        # `release_file` stamp these plain (non-`Mapped`) attributes onto the
        # instance they return, to report the presigned-URL-revocation storage-plane
        # outcome to the admin quarantine/release endpoint (issue #907) without a DB
        # column or a second return type. `TYPE_CHECKING` keeps this invisible to
        # SQLAlchemy's declarative scanner at import time — it exists purely so mypy
        # accepts `file.presign_revoked = ...` — and nothing here creates a "true"
        # unmapped ORM attribute name collision.
        presign_revoked: bool
        presign_tag_cleared: bool
        media_revocation: MediaRevocationReport
        # Response-only URLs `files/detail_response.set_file_urls` stamps for serialization (declared on
        # `schemas.media.MediaFile`); same TYPE_CHECKING-only reasoning as above.
        download_url: str | None
        thumbnail_url: str | None

    # Declared here, not only in v391, because a constraint the database enforces and
    # Python never states is invisible until it fires at runtime — see
    # ``tests/unit/test_orm_ddl_divergence.py``, whose allowlist is empty by
    # measurement. The two that carry design rather than hygiene:
    #
    #   * ``ck_media_file_recorded_date_provenance`` makes a date with no recorded
    #     origin a state the database will not hold. The rule is not "remember to set
    #     the source" — it is that forgetting is rejected.
    #   * ``ck_media_file_recorded_date_locked_is_manual`` stops a re-derivation from
    #     relabelling a hand-entered date as machine-derived while leaving it locked.
    __table_args__ = (
        # One owning row per stored object key (v456, issue #1357). Same definitions as
        # app.db.object_key_indexes, which builds them.
        Index(
            "uq_media_file_storage_path",
            "storage_path",
            unique=True,
            postgresql_where=text("storage_path IS NOT NULL AND storage_path <> ''"),
        ),
        Index(
            "uq_media_file_thumbnail_path",
            "thumbnail_path",
            unique=True,
            postgresql_where=text("thumbnail_path IS NOT NULL AND thumbnail_path <> ''"),
        ),
        Index(
            "uq_media_file_playback_path",
            "playback_path",
            unique=True,
            postgresql_where=text("playback_path IS NOT NULL AND playback_path <> ''"),
        ),
        # The recovery exclusion and the sweeper read live files only (v480).
        Index("ix_media_file_live", "id", postgresql_where=text("live")),
        # Substring search of the administrators' file pickers (``ILIKE '%x%'``); built
        # CONCURRENTLY by ``app/db/trigram_indexes.py`` once v500's pg_trgm exists.
        Index(
            "ix_media_file_filename_trgm",
            "filename",
            postgresql_using="gin",
            postgresql_ops={"filename": "gin_trgm_ops"},
        ),
        Index(
            "ix_media_file_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
        # "My imported transcripts" (v494); built CONCURRENTLY by ``app/db/source_kind_indexes.py``.
        Index(
            "ix_media_file_user_source_kind",
            "user_id",
            "source_kind",
            postgresql_where=text("source_kind IS NOT NULL"),
        ),
        CheckConstraint(
            "source_kind IS NULL OR source_kind IN ('upload', 'import', 'url', 'watch')",
            name="ck_media_file_source_kind",
        ),
        CheckConstraint(
            "voiceprint_consent IN ('unspecified', 'granted', 'declined')",
            name="ck_media_file_voiceprint_consent",
        ),
        Index(
            "ix_media_file_voiceprint_declined",
            "id",
            postgresql_where=text("voiceprint_consent = 'declined'"),
        ),
        CheckConstraint(
            "takedown_origin IS NULL OR takedown_origin IN ('platform', 'organization')",
            name="ck_media_file_takedown_origin_valid",
        ),
        CheckConstraint(
            "trash_origin IS NULL OR trash_origin IN ('user', 'retention')",
            name="ck_media_file_trash_origin",
        ),
        # v469 (issue #1263): the chosen track is a ``-map 0:a:N`` ordinal.
        CheckConstraint(
            "audio_stream_index IS NULL OR audio_stream_index >= 0",
            name="ck_media_file_audio_stream_index",
        ),
        CheckConstraint(
            "playback_profile IS NULL OR jsonb_typeof(playback_profile) = 'object'",
            name="ck_media_file_playback_profile_object",
        ),
        CheckConstraint(
            "requested_source_language IS NULL "
            "OR requested_source_language ~ '^(auto|[a-z]{2,3})$'",
            name="ck_media_file_requested_source_language",
        ),
        CheckConstraint(
            "asr_task IS NULL OR asr_task IN ('transcribe', 'translate')",
            name="ck_media_file_asr_task",
        ),
        CheckConstraint(
            "(deleted_at IS NULL AND purge_after IS NULL AND trash_origin IS NULL "
            "AND deleted_by_user_id IS NULL) "
            "OR (deleted_at IS NOT NULL AND purge_after IS NOT NULL AND trash_origin IS NOT NULL)",
            name="ck_media_file_trash_state",
        ),
        # Keyset list orders (gallery "mine" in each sort, the trash); built by
        # ``app/db/list_indexes.py``.
        Index("ix_media_file_user_upload_time_id", "user_id", "upload_time", "id"),
        Index("ix_media_file_user_completed_at_id", "user_id", "completed_at", "id"),
        Index("ix_media_file_user_filename_id", "user_id", "filename", "id"),
        Index("ix_media_file_user_duration_id", "user_id", "duration", "id"),
        Index("ix_media_file_user_file_size_id", "user_id", "file_size", "id"),
        # The takedown review lists (admin_file_queries.takedown_review_pred).
        Index(
            "ix_media_file_takedown_review",
            text("quarantined_at DESC NULLS LAST"),
            text("id DESC"),
            postgresql_where=text("is_quarantined OR legal_hold"),
        ),
        Index(
            "ix_media_file_org_takedown_review",
            "organization_id",
            text("quarantined_at DESC NULLS LAST"),
            text("id DESC"),
            postgresql_where=text("is_quarantined OR legal_hold"),
        ),
        Index(
            "ix_media_file_trash_user",
            "user_id",
            "deleted_at",
            "id",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_media_file_trash_org",
            "organization_id",
            "deleted_at",
            "id",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        # Built after the upgrade by the runner (app.db.trash_indexes), not by v463.
        Index(
            "ix_media_file_trash_due",
            "purge_after",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        CheckConstraint(
            "recorded_date_source IS NULL OR recorded_date_source IN "
            "('container', 'filename', 'transcript', 'llm', 'manual', 'none')",
            name="ck_media_file_recorded_date_source",
        ),
        CheckConstraint(
            "recorded_date IS NULL OR recorded_date_source IS NOT NULL",
            name="ck_media_file_recorded_date_provenance",
        ),
        CheckConstraint(
            "recorded_date_confidence IS NULL OR "
            "(recorded_date_confidence >= 0 AND recorded_date_confidence <= 1)",
            name="ck_media_file_recorded_date_confidence",
        ),
        CheckConstraint(
            "NOT recorded_date_locked OR recorded_date_source = 'manual'",
            name="ck_media_file_recorded_date_locked_is_manual",
        ),
        # v431 (#969). No provenance-required companion CHECK like
        # ``ck_media_file_recorded_date_provenance``: every pre-existing row already
        # has a duration and a NULL source, and the migration deliberately does not
        # backfill (see v431's docstring) — that pairing would refuse to insert on
        # a live production schema.
        CheckConstraint(
            "duration_source IS NULL OR duration_source IN "
            "('container', 'transcript_extent', 'none')",
            name="ck_media_file_duration_source",
        ),
        Index(
            "ix_media_file_recorded_date",
            "recorded_date",
            postgresql_where=text("recorded_date IS NOT NULL"),
        ),
    )

    # Relationships
    user: Mapped["User"] = relationship(
        "User", back_populates="media_files", foreign_keys=[user_id]
    )
    upload_batch: Mapped["UploadBatch | None"] = relationship(
        "UploadBatch", back_populates="media_files"
    )
    transcript_segments: Mapped[list["TranscriptSegment"]] = relationship(
        "TranscriptSegment", back_populates="media_file", cascade="all, delete-orphan"
    )
    speakers: Mapped[list["Speaker"]] = relationship(
        "Speaker", back_populates="media_file", cascade="all, delete-orphan"
    )
    comments: Mapped[list["Comment"]] = relationship(
        "Comment", back_populates="media_file", cascade="all, delete-orphan"
    )
    file_tags: Mapped[list["FileTag"]] = relationship(
        "FileTag", back_populates="media_file", cascade="all, delete-orphan"
    )
    tasks: Mapped[list["Task"]] = relationship(
        "Task", back_populates="media_file", cascade="all, delete-orphan"
    )
    analytics: Mapped["Analytics | None"] = relationship(
        "Analytics",
        back_populates="media_file",
        uselist=False,
        cascade="all, delete-orphan",
    )
    collection_memberships: Mapped[list["CollectionMember"]] = relationship(
        "CollectionMember", back_populates="media_file", cascade="all, delete-orphan"
    )
    # Topic extraction and suggestions
    topic_suggestions: Mapped["TopicSuggestion | None"] = relationship(
        "TopicSuggestion", back_populates="media_file", cascade="all, delete-orphan", uselist=False
    )
    # Deterministic ingest artifacts (#383 Phase 2): stats, extractive digest, keyphrases.
    # `passive_deletes` because the FK is ON DELETE CASCADE — without it SQLAlchemy would
    # SELECT the row (and its digest JSONB) just to DELETE it on every file deletion.
    facts_row: Mapped["FileFacts | None"] = relationship(
        "FileFacts",
        back_populates="media_file",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class TranscriptSegment(Base):
    __tablename__ = "transcript_segment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    media_file_id: Mapped[int] = mapped_column(Integer, ForeignKey("media_file.id"), nullable=False)
    speaker_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("speaker.id"), nullable=True)
    start_time: Mapped[float] = mapped_column(Float, nullable=False)  # Start time in seconds
    end_time: Mapped[float] = mapped_column(Float, nullable=False)  # End time in seconds
    text: Mapped[str] = mapped_column(Text, nullable=False)
    is_overlap: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )  # From overlapping speech separation
    overlap_group_id: Mapped[uuid_pkg.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )  # Groups overlapping segments together
    overlap_confidence: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # Confidence of overlap detection
    words: Mapped[list | None] = mapped_column(
        JSONB, nullable=True
    )  # Word-level timestamps: [{"word": "...", "start": 0.1, "end": 0.25, "score": 0.95}]
    confidence: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # ASR confidence score (0.0–1.0)
    # Content redaction: cached detection spans (original text is never modified).
    # [{"char_start": int, "char_end": int, "word_start": int|None, "word_end": int|None,
    #   "category": "pii|toxicity|profanity|custom", "entity_type": "NAME|EMAIL|...",
    #   "detector": "presidio|gliner|toxicity|wordlist|llm", "confidence": float}]
    redactions: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Segment-level toxicity scores (no char span): {"toxic": 0.91, "insult": 0.81, ...}
    toxicity: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # UNIQUE (media_file_id, start_time, end_time, md5(text)) — one utterance per
    # (file, span, content). ``v071`` created it as a real UNIQUE constraint;
    # ``v353`` replaced it with this functional unique index because btree's
    # 2704-byte key limit broke on seven-minute monologues. That history is why it
    # is declarable ONLY as an ``Index`` over a ``text()`` expression, never as a
    # ``UniqueConstraint``, and why ``app/db/schema_detect/legacy.py``'s v071/v073
    # detection arms probe ``pg_constraint`` for it and correctly find nothing.
    #
    # ASR never collides on it — one segment per detected utterance, timings
    # float-distinct. A turn-per-segment corpus collides immediately (two speakers
    # both saying "Yeah ." over each other get the same span from the reference),
    # and because it surfaces as ``IntegrityError`` the whole transaction aborts.
    __table_args__ = (
        Index(
            "uq_transcript_segment_content",
            "media_file_id",
            "start_time",
            "end_time",
            sa_text("md5(text)"),  # sa_text: this class has a column named `text`
            unique=True,
        ),
    )

    # Relationships
    media_file: Mapped["MediaFile"] = relationship(
        "MediaFile", back_populates="transcript_segments"
    )
    speaker: Mapped["Speaker | None"] = relationship(
        "Speaker", back_populates="transcript_segments"
    )


class Comment(Base):
    __tablename__ = "comment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    media_file_id: Mapped[int] = mapped_column(Integer, ForeignKey("media_file.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("user.id"), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # Timestamp in seconds, null for general comments
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Relationships
    media_file: Mapped["MediaFile"] = relationship("MediaFile", back_populates="comments")
    user: Mapped["User"] = relationship("User", back_populates="comments")


#: The partial UNIQUE index behind "one active task row per file and step" (``v448``, issue
#: #1185). Named here so code that must tell its violation apart from any other integrity error
#: (``services.jobs.task_row_supersede_queries.is_active_row_conflict``) matches on one definition.
TASK_ACTIVE_INDEX = "uq_task_active_per_file_type"


class Task(OwnerSinceMixin, Base):
    __tablename__ = "task"

    # A file has at most one pending/in_progress row per task_type (corpus-wide rows with no
    # file are exempt: NULLs are distinct). Mirrors ``v448``; the migration resolves existing
    # duplicates first and the writers (``create_task_record``, the reopen paths) take the
    # conflict deliberately rather than swallowing it.
    __table_args__ = (
        Index(
            TASK_ACTIVE_INDEX,
            "media_file_id",
            "task_type",
            unique=True,
            postgresql_where=text("status IN ('pending', 'in_progress')"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)  # Celery task ID
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("user.id"), nullable=False)
    media_file_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_file.id"), nullable=True
    )
    task_type: Mapped[str] = mapped_column(
        String, nullable=False
    )  # E.g., "transcription", "summarization"
    status: Mapped[str] = mapped_column(
        String, nullable=False
    )  # "pending", "in_progress", "completed", "failed"
    progress: Mapped[float | None] = mapped_column(Float, default=0.0)  # Progress as percentage
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Relationships
    user: Mapped["User"] = relationship("User")
    media_file: Mapped["MediaFile | None"] = relationship("MediaFile", back_populates="tasks")

    # ⚠️ Do NOT add a non-mapped attribute here to carry a computed value out of a
    # helper. A `duration_seconds` transient briefly lived on this class for issue
    # #753's notification chip and was wrong twice over: as a bare `float | None` it
    # raised `MappedAnnotationError` at class-definition time (SQLAlchemy 2.0
    # Annotated Declarative scans every annotated class attribute and rejects anything
    # that is neither `Mapped[...]` nor `ClassVar[...]`), so `import app.models.media`
    # failed and the whole app refused to start; and as a `ClassVar[...]` it satisfied
    # SQLAlchemy but made every write a mypy error, because assigning to a ClassVar
    # through an instance is a type error even though Python permits it.
    #
    # The value is now simply RETURNED — `task_status.update_task_status_with_duration`
    # hands back `(task, duration_seconds)`. Smuggling a computed value out on an ORM
    # object was fighting both tools because it was the wrong shape.


class Analytics(Base):
    __tablename__ = "analytics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    media_file_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_file.id"), unique=True
    )

    # Overall analytics structure matching frontend expectations
    overall_analytics: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )  # Complete analytics structure

    # Computation metadata
    computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Analytics computation version

    # Relationships
    media_file: Mapped["MediaFile"] = relationship("MediaFile", back_populates="analytics")


def exclude_open_live_files() -> ColumnElement[bool]:
    """``media_file`` rows stuck-file recovery may look at: not a live file with a live session.

    A file with ``live`` set whose session is not ``ended`` belongs to the live sweeper, which
    finalises it from its checkpoints (plan section 6.6). A criterion, not a query, so the
    recovery selectors of every layer can AND it in. ``media_file.live`` is read first (false for
    almost every row), then the session is looked up by its unique ``media_file_id``.
    """
    from app.models.live_session import LiveSession  # live_session imports this module

    open_session = exists().where(
        LiveSession.media_file_id == MediaFile.id, LiveSession.state != "ended"
    )
    return not_(MediaFile.live.is_(True) & open_session)


# Issue #1162: clear a file's infrastructure-requeue count on every terminal status write.
# Registered here so every process that can write a MediaFile status has it.
_register_infra_requeue_reset()
