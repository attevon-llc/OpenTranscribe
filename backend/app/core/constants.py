"""
Application-wide constants and configuration values.

This module holds the coded defaults of DB-backed settings and the other
magic numbers shared across the application. Domain groups live beside it:
``queues``, ``scratch_paths``, ``languages``, ``embedding_models``,
``chat_defaults``, ``llm_defaults`` and ``redaction_defaults``.
"""

from typing import Literal

# File upload constants
UPLOAD_CHUNK_SIZE = 10 * 1024 * 1024  # 10MB chunks for file uploads
# Speaker-profile avatar ceiling. Enforced while the body streams by
# app/middleware/upload_limit.py and again on the parsed file by the endpoint.
MAX_AVATAR_SIZE = 2 * 1024 * 1024  # 2MB
MAX_FILENAME_LENGTH = 255
DEFAULT_FILE_NAME = "unnamed_file"

# Thumbnail settings (WebP optimized, preserves aspect ratio)
THUMBNAIL_MAX_DIMENSION = 1280  # Longest edge - Full HD for crisp display on any screen
THUMBNAIL_QUALITY_WEBP = 75  # WebP quality (replaces JPEG 85)
# Frame choice: seek a fraction into the media, then let ffmpeg's ``thumbnail`` filter pick the
# most representative non-black frame out of a bounded, evenly sampled batch.
THUMBNAIL_DEFAULT_SEEK_SECONDS = 1.0  # Unknown duration and very short clips
THUMBNAIL_SEEK_FRACTION = 0.05  # Share of the duration to skip (opening slates, title cards)
THUMBNAIL_MAX_SEEK_SECONDS = 30.0  # Never seek deeper than this, however long the media
THUMBNAIL_SAMPLE_FPS = 2  # Candidate frames per second of media
THUMBNAIL_CANDIDATE_FRAMES = 20  # Batch size handed to the ``thumbnail`` filter (10 s window)
THUMBNAIL_BLACK_PERCENT = 98  # A frame at least this % black is not a candidate (blackframe)
# The engine draws the thumbnail (MediaService.Thumbnail); a slow source read fails it, not the upload.
THUMBNAIL_ENGINE_TIMEOUT_S = 120.0

# Speaker matching confidence thresholds
SPEAKER_CONFIDENCE_HIGH = 0.75  # Auto-accept (green)
SPEAKER_CONFIDENCE_MEDIUM = 0.50  # Requires validation (yellow)
SPEAKER_CONFIDENCE_LOW = 0.0  # Requires user input (red)

# Per-dependency bound for the /health/ready checks (issue #1000). Library defaults
# (no Redis socket timeout, minio-py's 300 s + 5 retries) let one slow dependency
# outlast the prober's own timeout and pull a healthy instance from service.
DEPENDENCY_PROBE_TIMEOUT_SECONDS = 2.0
# Lifetime of a credential handed to a Celery task through the encrypted Redis handoff
# (utils/task_secret_handoff.py) instead of as a broker argument. It must outlive: time in
# the queue (allowance), every retry backoff of process_youtube_url_task (30 + 120 + 480 s)
# and the failed attempts that precede each retry (early, retriable failures: allowance each).
# Each attempt reads the secret once at its start, so a long download does not extend it.
TASK_SECRET_QUEUE_ALLOWANCE_SECONDS = 3600
TASK_SECRET_RETRY_BACKOFF_TOTAL_SECONDS = 30 + 120 + 480
TASK_SECRET_FAILED_ATTEMPT_ALLOWANCE_SECONDS = 900
TASK_SECRET_HANDOFF_TTL_SECONDS = (
    TASK_SECRET_QUEUE_ALLOWANCE_SECONDS
    + TASK_SECRET_RETRY_BACKOFF_TOTAL_SECONDS
    + 3 * TASK_SECRET_FAILED_ATTEMPT_ALLOWANCE_SECONDS
)
# Takedown storage calls (quarantine tags, cache-copy deletes) use their own bounded client:
# the shared one waits up to 5 minutes and retries 5 times, which inside a quarantine request
# turns one unreachable storage endpoint into a request that hangs for half an hour.
TAKEDOWN_STORAGE_TIMEOUT_SECONDS = 10.0
# Wall-clock budget for media_revocation.settle_file's re-read-and-reapply rounds.
TAKEDOWN_SETTLE_DEADLINE_SECONDS = 60.0

# Cache control settings
CACHE_CONTROL_MEDIA_MAX_AGE = 86400  # 1 day for media files
CACHE_CONTROL_THUMBNAILS_MAX_AGE = 86400  # 1 day for thumbnails
CACHE_CONTROL_GENERIC_MAX_AGE = 3600  # 1 hour for other files

# Recording settings defaults
DEFAULT_RECORDING_MAX_DURATION = 120  # minutes (2 hours)
DEFAULT_RECORDING_QUALITY = "high"
DEFAULT_RECORDING_AUTO_STOP = True

# Valid recording durations (in minutes)
VALID_RECORDING_DURATIONS = [15, 30, 60, 120, 240, 480]

# Valid recording quality options
VALID_RECORDING_QUALITIES = ["standard", "high", "maximum"]

# OpenSearch settings
OPENSEARCH_DEFAULT_SIZE = 20
OPENSEARCH_MAX_RESULT_WINDOW = 50000

# Neural search bootstrap self-heal (issue #625). See
# app/services/search/neural_bootstrap.py and its CLAUDE.md section for why this is a
# beat task rather than only a startup task.
NEURAL_BOOTSTRAP_STARTUP_DELAY_SECONDS = 15
NEURAL_BOOTSTRAP_BASE_BACKOFF_SECONDS = 600
NEURAL_BOOTSTRAP_MAX_BACKOFF_SECONDS = 21600
NEURAL_BOOTSTRAP_ALERT_AFTER_ATTEMPTS = 3
NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS = 900


# Search & RAG constants
SEARCH_DEFAULT_PAGE_SIZE = 20
SEARCH_MAX_PAGE_SIZE = 100
SEARCH_MAX_SNIPPETS_PER_FILE = 10  # Top occurrences per file (reduces memory/latency)
SEARCH_MAX_SEMANTIC_SNIPPETS_PER_FILE = 2  # Display limit for card view (deprecated)
# Semantic passage marks (#1076 SQ-H)
SEARCH_SEMANTIC_HIGHLIGHT_BUDGET_MS = 60  # time a page may spend picking its semantic passages
SEARCH_SEMANTIC_HIGHLIGHT_MAX_SENTENCES = 200  # sentences embedded per result page
# Did-you-mean (#1076 SQ-S): shown when a search finds fewer files than the threshold.
SEARCH_DIDYOUMEAN_MAX_RESULTS = 3
SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS = 200  # bound on the text the phrase suggester analyses
SEARCH_DIDYOUMEAN_TIMEOUT_MS = 150  # server-side budget; a correction is optional
# SEARCH_HYBRID_MIN_SCORE lives in config.Settings (env-tunable, default 0.005) —
# services/search/result_processing.py reads settings.SEARCH_HYBRID_MIN_SCORE. A same-named
# constant here was dead and shadowed the real value when tuning.

# Org-collection read route for search (#1275, governance plan D-3): a chunk is readable by a
# caller when its ``collection_ids`` names an organization collection they may see. The ids
# are sent in a ``terms`` clause, so above this many the arm is dropped (falling back to the
# per-file ``accessible_user_ids`` term alone) and a WARNING is logged.
MAX_VISIBLE_COLLECTION_TERMS = 10_000

# Content-access audit (#1277, governance plan D-10): a view-class event for the same
# (event, actor, resource, surface) is written at most once per this window.
CONTENT_AUDIT_DEDUP_SECONDS = 900
#: ``SystemSettings`` key (super_admin toggle, default OFF) that, together with the
#: ``audit.content_access`` capability, switches on the view / media-access / export events.
AUDIT_CONTENT_ACCESS_SETTING_KEY = "audit.content_access.enabled"
AUDIT_CONTENT_ACCESS_DEFAULT = False

# One-time thumbnail passes (scale plan 5.2). ``SystemSettings`` keys whose value ``"true"``
# records that a pass reached the end of the library; startup then dispatches nothing. Absent
# (the coded default) means not done. An administrator deletes the row to run a pass again
# (docs-site/docs/operations/runbooks.md).
THUMBNAIL_BACKFILL_DONE_KEY = "thumbnail_backfill_done"
THUMBNAIL_WEBP_MIGRATION_DONE_KEY = "thumbnail_webp_migration_done"

# On-demand browser playback (the media playback design notes). DB-backed
# SystemSettings ``playback.video_transcode`` and ``playback.max_height``, edited in the admin
# UI with no restart. Resource bounds (cache size, sessions, threads) are deployment facts and live
# in the engine's TOML, not here.
#   auto - a video the browser cannot decode is transcoded to H.264 / AAC on demand
#   off  - such a video plays its sound only
PLAYBACK_VIDEO_TRANSCODE_MODES = ("auto", "off")
DEFAULT_PLAYBACK_VIDEO_TRANSCODE = "auto"
#: The tallest transcoded picture, in pixels (a taller source is scaled down, never up).
PLAYBACK_MAX_HEIGHTS = (480, 720, 1080)
DEFAULT_PLAYBACK_MAX_HEIGHT = 720
#: ``playback.video_encoder``: ``auto`` uses the card's hardware encoder (NVENC) while one is free,
#: and libx264 otherwise; ``cpu`` never touches the GPU. A copied picture (``hls_copy``) needs
#: neither.
PLAYBACK_VIDEO_ENCODERS = ("auto", "cpu")
DEFAULT_PLAYBACK_VIDEO_ENCODER = "auto"
#: ``playback.storage_mode``: ``on_demand`` renders segments when a viewer asks and keeps them in the
#: engine's bounded cache; ``pre_render`` also renders every file that needs it once, in the
#: background, and stores the HLS objects beside the original (``<storage_path>.hls/``).
PLAYBACK_STORAGE_MODES = ("on_demand", "pre_render")
DEFAULT_PLAYBACK_STORAGE_MODE = "on_demand"
#: Object-key prefix of a stored pre-render and the playlist ``media_file.playback_path`` names.
PLAYBACK_PRE_RENDER_SUFFIX = ".hls"
PLAYBACK_PRE_RENDER_PLAYLIST = "main.m3u8"
#: A pre-render waits on the engine in Celery retries, not in a sleeping worker: one poll every
#: ``..._POLL_SECONDS``, at most ``..._MAX_POLLS`` times (4 hours) before the file is given up on.
PLAYBACK_PRE_RENDER_POLL_SECONDS = 15
PLAYBACK_PRE_RENDER_MAX_POLLS = 960
#: Files the admin backfill visits per batch.
PLAYBACK_PRE_RENDER_BACKFILL_BATCH = 100
#: Segment length the engine cuts (``[playback] segment_seconds``, default 6). The backend only uses
#: it to bound a ``seg/<n>`` request before forwarding; the engine's own count is exact.
PLAYBACK_SEGMENT_SECONDS = 6
#: Segment bound for a file whose duration is unknown (about 33 hours of 6 s segments).
PLAYBACK_UNKNOWN_DURATION_SEGMENTS = 20_000
#: The proxy's read timeout: above the engine's own segment wait, so the engine answers (503)
#: before the proxy gives up.
PLAYBACK_PROXY_READ_TIMEOUT_S = 35.0
PLAYBACK_PROXY_MAX_CONNECTIONS = 16
#: One-time playback migration (``tasks/playback_migration``): ``SystemSettings`` keys whose value
#: ``"true"`` records that a pass reached the end of the library. An administrator deletes the row
#: to run a pass again.
PLAYBACK_LEGACY_RETIRE_DONE_KEY = "playback_legacy_retire_done"
PLAYBACK_PROFILE_BACKFILL_DONE_KEY = "playback_profile_backfill_done"
PLAYBACK_MIGRATION_BATCH = 100
#: Rough cost of content auditing, shown in the admin help text (governance plan 3.4): an
#: event is ~0.8 KB; with de-dup an active user writes ~34 KB a day.
AUDIT_EVENT_BYTES_ESTIMATE = 800
AUDIT_ACTIVE_USER_BYTES_PER_DAY_ESTIMATE = 34_000

# How long a mutation (segment edit, speaker reassignment/merge, rediarize) waits
# before a real re-index actually runs (issue #666). A Redis SETNX debounce keyed
# per file coalesces bursts of edits — a user correcting twenty segments in a row
# queues one re-index, not twenty — at the cost of the edit being searchable this
# many seconds later rather than immediately.
TRANSCRIPT_REINDEX_DEBOUNCE_SECONDS = 15


# WebSocket notification types for search
NOTIFICATION_TYPE_REINDEX_PROGRESS = "reindex_progress"
NOTIFICATION_TYPE_REINDEX_COMPLETE = "reindex_complete"
NOTIFICATION_TYPE_REINDEX_STOPPED = "reindex_stopped"

# WebSocket notification types for embedding migration
NOTIFICATION_TYPE_MIGRATION_PROGRESS = "migration_progress"
NOTIFICATION_TYPE_MIGRATION_COMPLETE = "migration_complete"
NOTIFICATION_TYPE_MIGRATION_FINALIZED = "migration_finalized"

# Speaker clustering notification types
NOTIFICATION_TYPE_CLUSTERING_PROGRESS = "clustering_progress"
NOTIFICATION_TYPE_CLUSTERING_COMPLETE = "clustering_complete"
NOTIFICATION_TYPE_CLUSTERING_FILE_COMPLETE = "clustering_file_complete"

# Speaker attribute migration notification types
NOTIFICATION_TYPE_ATTRIBUTE_MIGRATION_PROGRESS = "attribute_migration_progress"
NOTIFICATION_TYPE_ATTRIBUTE_MIGRATION_COMPLETE = "attribute_migration_complete"

# Data integrity / orphan cleanup notification types
NOTIFICATION_TYPE_DATA_INTEGRITY_PROGRESS = "data_integrity_progress"
NOTIFICATION_TYPE_DATA_INTEGRITY_COMPLETE = "data_integrity_complete"

# Progress tracking intervals
PROGRESS_UPDATE_INTERVAL = 1000  # milliseconds
DOWNLOAD_CHECK_INTERVAL = 1000  # milliseconds
MAX_DOWNLOAD_CHECK_COUNT = 60  # seconds

# HTTP status codes (for readability)
HTTP_STATUS_PARTIAL_CONTENT = 206
HTTP_STATUS_RANGE_NOT_SATISFIABLE = 416

# File type patterns
AUDIO_CONTENT_TYPE_PREFIX = "audio/"
VIDEO_CONTENT_TYPE_PREFIX = "video/"
IMAGE_CONTENT_TYPE_PREFIX = "image/"

# WebSocket notification types
NOTIFICATION_TYPE_FILE_CREATED = "file_created"
NOTIFICATION_TYPE_TRANSCRIPTION_STATUS = "transcription_status"
NOTIFICATION_TYPE_SUMMARIZATION_STATUS = "summarization_status"
NOTIFICATION_TYPE_SPEAKER_MATCH = "speaker_match"
# Per-file post-processing task states (app/services/files/post_processing_status.py).
NOTIFICATION_TYPE_POST_PROCESSING_STATUS = "post_processing_status"
# How long a file's post-processing states stay readable after the last report (seconds).
POST_PROCESSING_STATUS_TTL_S = 2 * 24 * 3600

# Sharing notifications
NOTIFICATION_TYPE_COLLECTION_SHARED = "collection_shared"
NOTIFICATION_TYPE_COLLECTION_SHARE_REVOKED = "collection_share_revoked"
NOTIFICATION_TYPE_COLLECTION_SHARE_UPDATED = "collection_share_updated"
# Sent to the members who lose sight of a collection when it is restricted (#1275). The
# payload is the collection uuid only: they already knew it, and a name would disclose a
# restricted collection's existence to a person who no longer may know it.
NOTIFICATION_TYPE_COLLECTION_ACCESS_CHANGED = "collection_access_changed"
NOTIFICATION_TYPE_GROUP_MEMBER_ADDED = "group_member_added"
NOTIFICATION_TYPE_GROUP_MEMBER_REMOVED = "group_member_removed"

# Trash state changes (issue #1101), sent to the file's owner, the actor and the organization's
# admins. The payload is the file uuid and the trash dates; the file's own processing events
# are suppressed while it is in the trash (services/file_availability).
NOTIFICATION_TYPE_FILE_TRASHED = "file_trashed"
NOTIFICATION_TYPE_FILE_RESTORED = "file_restored"

# Token estimation constants for LLM services
CHARS_PER_TOKEN_ESTIMATE = 4.0  # Average characters per token
SUBWORD_TOKENIZATION_FACTOR = 1.3  # Factor for subword tokenization
TOKEN_ESTIMATION_BUFFER = 1.1  # 10% buffer for safety

# Bounds on a model context window, in tokens. Shared by the LLM settings validators and the
# chat context-estimate `assumed_context_window` parameter so the two cannot drift.
LLM_CONTEXT_WINDOW_MIN = 512
LLM_CONTEXT_WINDOW_MAX = 2_000_000

# Stream processing constants
DEFAULT_CHUNK_SIZE = 16384  # 16KB default chunk size
AUDIO_CHUNK_SIZE = 8192  # 8KB for audio streaming

# Speaker analysis pipeline segment duration thresholds
# After merging adjacent segments, only sections above these thresholds are sent to the model.
SPEAKER_SEGMENT_MIN_DURATION = 1.0  # Standard minimum — skip segments shorter than this
SPEAKER_SHORT_SEGMENT_MIN_DURATION = (
    0.5  # Fallback for speakers whose total merged time never reaches 1s
)

# Transcription settings defaults
DEFAULT_GARBAGE_CLEANUP_ENABLED = True
DEFAULT_GARBAGE_CLEANUP_THRESHOLD = 50
# Per-user fairness in the transcription queues (services/transcription_fairness.py).
# A user's runs past this many queued-or-running ones are published one priority step
# lower, so another user's file is not stuck behind a bulk upload. DB-backed
# (SystemSettings key below, read through the settings cache, no restart); 0 disables.
TRANSCRIPTION_FAIR_SHARE_THRESHOLD_KEY = "transcription.fair_share_threshold"
DEFAULT_TRANSCRIPTION_FAIR_SHARE_THRESHOLD = 5

# Transcript chunk size for search and RAG (services/search/chunking_settings.py). DB-backed
# (SystemSettings keys below, read through the settings cache, no restart); a change only applies
# to files indexed afterwards, so the admin UI offers a reindex. Words per chunk and the overlap
# between the pieces of a long speaker turn. The overlap must stay below the target.
SEARCH_CHUNK_TARGET_WORDS_KEY = "search.chunk_target_words"
SEARCH_CHUNK_OVERLAP_WORDS_KEY = "search.chunk_overlap_words"
DEFAULT_SEARCH_CHUNK_TARGET_WORDS = 200
DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS = 40
SEARCH_CHUNK_TARGET_WORDS_RANGE = (50, 1000)
SEARCH_CHUNK_OVERLAP_WORDS_RANGE = (0, 200)

# The ASR engine preference (`asr_family`): which model family the engine uses. `auto` lets the
# engine route by speed and language. The deployment default is stored as
# SystemSettings `transcription.default_asr_family`; a user's own choice wins.
VALID_ASR_FAMILIES = ("auto", "parakeet", "whisper")
DEFAULT_ASR_FAMILY: Literal["auto", "parakeet", "whisper"] = "auto"
ASR_FAMILY_DEFAULT_KEY = "transcription.default_asr_family"

# Hesitation sounds ("um", "uh") in a Parakeet result are dropped by default, the industry
# default (Deepgram `filler_words`, AssemblyAI `disfluencies`); an admin turns verbatim on here.
# SystemSettings `transcription.verbatim_fillers`, read per job, no restart.
VERBATIM_FILLERS_KEY = "transcription.verbatim_fillers"
DEFAULT_VERBATIM_FILLERS = False

# Field groups for the scoped reset (DELETE /user-settings/transcription?group=...).
# The union must equal the fields the PUT handler persists; a unit test enforces it.
TRANSCRIPTION_SETTING_GROUPS: dict[str, tuple[str, ...]] = {
    "language": ("source_language", "translate_to_english", "llm_output_language"),
    "accuracy": (
        "garbage_cleanup_enabled",
        "garbage_cleanup_threshold",
        "vad_threshold",
        "vad_min_silence_ms",
        "vad_min_speech_ms",
        "vad_speech_pad_ms",
        "hallucination_silence_threshold",
        "repetition_penalty",
    ),
    "speakers": (
        "diarization_source",
        "diarization_asr_config_uuid",
    ),
    "engine": ("asr_family",),
}

# Watch Sources global tuning (DB-backed via SystemSettings, admin-UI managed,
# no restart). Coded defaults here are the single source of truth — there are
# NO watch tuning .env vars (only the physical WATCH_FOLDER_PATH mount).
# SystemSettings keys: watch.enabled / watch.file_stability_seconds /
# watch.max_imports_per_scan / watch.fs_events_enabled / watch.fs_events_mode /
# watch.fs_events_poll_seconds.
DEFAULT_WATCH_ENABLED = True
DEFAULT_WATCH_FILE_STABILITY_SECONDS = 30  # skip files modified within N s (still writing)
# Per-scan cap on how many standalone files one scan imports, NOT a concurrency
# limit — imports run serially inline inside scan_single. Raising this lengthens a
# single scan task rather than parallelizing it (issue #295).
DEFAULT_WATCH_MAX_IMPORTS_PER_SCAN = 5
DEFAULT_WATCH_FS_EVENTS_ENABLED = False  # optional watchdog layer (polling is the baseline)
# How the FS-event layer picks an observer per local source (issue #294):
#   auto    — filesystem heuristic + live delivery probe, falling back to the
#             cross-platform PollingObserver when native events don't arrive
#             (macOS/Windows Docker bind mounts, NFS/SMB/NAS mounts).
#   native  — force the platform observer (inotify in our Linux containers).
#   polling — force watchdog's PollingObserver (works everywhere, costs a stat sweep).
#   off     — run no observer at all; Celery polling remains the only mechanism.
DEFAULT_WATCH_FS_EVENTS_MODE = "auto"
WATCH_FS_EVENTS_MODES = ("auto", "native", "polling", "off")
# Stat-sweep interval for the PollingObserver fallback. Lower = lower latency,
# higher = cheaper on a large or network-mounted tree.
DEFAULT_WATCH_FS_EVENTS_POLL_SECONDS = 15

# Transactional auth email (password reset / invitation / verification / security
# notice). The transport is DB-backed: a super_admin designates ONE of the shared
# EmailNotificationConfig rows — the same admin-UI-managed, AES-256-GCM-encrypted
# smtp/m365/exchange stack watch-source notifications use — and auth mail goes out
# through it. The designation is a SystemSettings key rather than a column so it
# needs no migration and no restart.
#
# Empty default = nothing is designated, and app/services/auth/email_service.py falls
# back to the SMTP_* env vars. It deliberately does NOT auto-pick a config: those
# rows are created for specific notification purposes, and mailing password resets
# out of an unrelated mailbox leaks the deployment's auth mail through it.
AUTH_EMAIL_CONFIG_SETTING_KEY = "email.auth_config_uuid"
DEFAULT_AUTH_EMAIL_CONFIG_UUID = ""

# The coded default of settings.FRONTEND_URL, restated here because it is a value
# to REJECT rather than to use: it is set in none of the 23 compose files, so a
# deployment that configures mail but not FRONTEND_URL would mail every user a
# credential link pointing at their own machine. email_service refuses to send
# such a link once a real transport exists.
DEFAULT_FRONTEND_URL = "http://localhost:5173"

# Scheduled database backups (Feature C, issue: data-loss incident).
# DB-backed via SystemSettings (admin-UI managed, no beat restart). Coded defaults
# here are the single source of truth — there are NO backup .env vars. The ONLY
# physical env is BACKUP_HOST_PATH (deploy/compose/docker-compose.backup.yml mount) which lands at
# the container path DEFAULT_BACKUP_DESTINATION. SystemSettings keys: backup.enabled /
# backup.schedule / backup.destination / backup.retention_daily|weekly|monthly /
# backup.encrypt / backup.passphrase_file / backup.include_opensearch /
# backup.last_run_at / backup.last_result.
DEFAULT_BACKUP_ENABLED = False  # opt-in: writes data off the live DB volume
DEFAULT_BACKUP_SCHEDULE = "0 3 * * *"  # cron: daily at 03:00 (worker timezone = UTC)
DEFAULT_BACKUP_DESTINATION = "/backups"  # container path; mount a host dir here
# GFS retention: keep N most-recent daily, N weekly (Mondays), N monthly (1st-of-month).
DEFAULT_BACKUP_RETENTION_DAILY = 7
DEFAULT_BACKUP_RETENTION_WEEKLY = 4
DEFAULT_BACKUP_RETENTION_MONTHLY = 12
DEFAULT_BACKUP_ENCRYPT = False  # gpg AES-256 symmetric; needs a passphrase file
# Path (in-container) to a file whose contents are the gpg symmetric passphrase.
# Empty = no passphrase configured (encryption requested but unconfigured → task errors).
DEFAULT_BACKUP_PASSPHRASE_FILE = ""  # a file PATH default (empty = unset), not a password  # nosec B105
# ⚠️ This used to default to False, justified by a comment calling OpenSearch derived data
# that Postgres could rebuild. That justification was WRONG and the default was dangerous
# (issue #658). The transcript/chunk indices are rebuildable; the SPEAKER indices are not.
# Postgres stores no embedding vectors at all — SpeakerProfile carries only
# embedding_count + last_embedding_update (models/media.py) — so `speakers_v3`/`speakers_v4`
# are the sole copy of a deployment's biometric data, and re-deriving one needs the source
# media (which may be gone) plus a GPU re-embed run. Defaulting this off shipped a
# scheduled backup that silently excluded the only unrecoverable data in the system.
#
# On by default is also the non-noisy choice: the scheduled backup only runs at all when
# `backup.destination` is a writable mount, which in practice means the --with-backup
# overlay — and that same overlay is what allow-lists `path.repo` on the OpenSearch
# container, so the snapshot repository the leg needs is present exactly when the leg can
# run. Where it is not, opensearch_snapshot.perform_snapshot records an "unsupported"
# status naming the voiceprints at risk; it never fails the pg dump.
DEFAULT_BACKUP_INCLUDE_OPENSEARCH = True

# Backup destination: "local" (mounted dir, default) or "s3" (S3-compatible bucket).
# The s3 path lets homelab/cloud users push dumps off-host to AWS S3 / MinIO / Backblaze /
# Wasabi / etc. All s3.* settings are DB-backed SystemSettings (NO .env); the secret key is
# AES-256-GCM encrypted at rest (app.utils.encryption.encrypt_api_key) and never returned by
# the API (write-only — only a backup.s3_secret_key_set bool is exposed). SystemSettings keys:
# backup.destination_type / backup.s3_endpoint_url / backup.s3_region / backup.s3_bucket /
# backup.s3_prefix / backup.s3_access_key_id / backup.s3_secret_key (encrypted).
DEFAULT_BACKUP_DESTINATION_TYPE = "local"  # "local" | "s3"
DEFAULT_BACKUP_S3_ENDPOINT_URL = ""  # empty = real AWS S3; set for MinIO/B2/Wasabi/etc.
DEFAULT_BACKUP_S3_REGION = ""  # e.g. us-east-1; empty when the endpoint doesn't need one
DEFAULT_BACKUP_S3_BUCKET = ""  # target bucket (must already exist)
DEFAULT_BACKUP_S3_PREFIX = "opentranscribe/"  # key prefix within the bucket
DEFAULT_BACKUP_S3_ACCESS_KEY_ID = ""

# Incremental MinIO media mirror (issue #242) — copies the irreplaceable originals
# (media bucket, minus regenerable prefixes) to a second location on a schedule.
# Same conventions as the DB backup above: DB-backed SystemSettings (backup.mirror_*),
# coded defaults here, NO .env vars beyond the physical mount BACKUP_MIRROR_HOST_PATH
# (deploy/compose/docker-compose.backup.yml → container path DEFAULT_BACKUP_MIRROR_DESTINATION).
# The mirror NEVER deletes destination objects (fat-finger/ransomware protection).
DEFAULT_BACKUP_MIRROR_ENABLED = False  # opt-in: reads the whole media bucket
DEFAULT_BACKUP_MIRROR_SCHEDULE = "30 3 * * *"  # nightly, offset from the 03:00 DB dump
DEFAULT_BACKUP_MIRROR_DESTINATION_TYPE = "local"  # "local" | "s3"
DEFAULT_BACKUP_MIRROR_DESTINATION = "/media-mirror"  # container path; mount a host dir here
DEFAULT_BACKUP_MIRROR_THROTTLE_MS = 0  # inter-object sleep (ms) to cap I/O pressure
DEFAULT_BACKUP_MIRROR_S3_ENDPOINT_URL = ""  # empty = real AWS S3; set for MinIO/B2/etc.
DEFAULT_BACKUP_MIRROR_S3_REGION = ""
DEFAULT_BACKUP_MIRROR_S3_BUCKET = ""  # target bucket (must already exist)
DEFAULT_BACKUP_MIRROR_S3_PREFIX = "opentranscribe-media/"  # key prefix within the bucket
DEFAULT_BACKUP_MIRROR_S3_ACCESS_KEY_ID = ""

# Directory reconciliation / deprovisioning (LDAP).
# DB-backed via SystemSettings (admin-UI managed, no beat restart). Coded defaults
# here are the single source of truth — there are NO directory-sync .env vars; the
# directory connection itself reuses the existing LDAP auth config.
# SystemSettings keys: directory_sync.enabled / directory_sync.schedule /
# directory_sync.dry_run / directory_sync.max_disables_per_run /
# directory_sync.last_run_at / directory_sync.last_result.
#
# Defaults are deliberately the timid ones. The sweep DISABLES accounts, so
# shipping it on-by-default would let a first-boot LDAP misconfiguration lock a
# whole deployment out before anyone saw a log line. Enabled=False + dry_run=True
# means an operator must opt in twice — once to run it, once to let it act.
DEFAULT_DIRECTORY_SYNC_ENABLED = False  # opt-in: disables accounts
DEFAULT_DIRECTORY_SYNC_SCHEDULE = "0 4 * * *"  # cron: daily 04:00 UTC, after the backups
DEFAULT_DIRECTORY_SYNC_DRY_RUN = True  # report what WOULD be disabled, change nothing
# Blast radius per pass. A directory that answers "gone" for everyone (wrong
# search_base, wrong group DN) is indistinguishable from mass offboarding, so the
# cap is what stops one bad config from disabling the deployment in a single run.
DEFAULT_DIRECTORY_SYNC_MAX_DISABLES_PER_RUN = 10

# Same reasoning as DEFAULT_DIRECTORY_SYNC_MAX_DISABLES_PER_RUN, for the AC-2
# inactivity sweep (account_lifecycle_service.py): ACCOUNT_INACTIVE_DAYS has no
# range validation at the env layer, so a misconfigured 0/negative value would
# otherwise make every account with a recorded login a candidate on the first
# tick. Higher than directory sync's 10 because this is a deployment-wide DAILY
# pass, not a 15-minute LDAP reconciliation tick -- a legitimate first enable on
# an established deployment can easily have more than 10 genuinely stale accounts.
ACCOUNT_INACTIVITY_MAX_DISABLES_PER_RUN = 500

# FedRAMP AC-10 concurrent-session ceiling (issue #632). `session_ceiling.
# enforce_session_ceiling` revokes every active session beyond the newest N in one
# UPDATE ... WHERE newest_rank > :limit statement; this bounds the per-call blast radius against a
# large pre-existing backlog (a user who accumulated hundreds of sessions before the
# ceiling became a real invariant). Applied both on the per-login path (login.py) and
# the periodic sweep (session_cap_service.py), the latter with its own, larger cap
# below — a login only ever has to clear its own small overshoot, while the sweep may
# be catching up an entire deployment's backlog in one pass.
SESSION_CAP_EVICTION_BATCH_LIMIT = 50

#: Password sign-in is limited per (client IP, username) at RATE_LIMIT_AUTH_PER_MINUTE;
#: one client IP across all usernames gets this many times that (api/rate_limit.py).
LOGIN_IP_BACKSTOP_MULTIPLIER = 10
SESSION_CAP_SWEEP_MAX_PER_USER = 500

# Silero VAD defaults — used by faster-whisper BatchedInferencePipeline
DEFAULT_VAD_THRESHOLD = 0.5  # Speech detection sensitivity (0.1-0.95)
DEFAULT_VAD_MIN_SILENCE_MS = 2000  # Min silence to split segments (ms)
DEFAULT_VAD_MIN_SPEECH_MS = 250  # Min speech duration to keep (ms)
DEFAULT_VAD_SPEECH_PAD_MS = 400  # Padding around detected speech (ms)

# Accuracy tuning defaults
DEFAULT_HALLUCINATION_SILENCE_THRESHOLD: float | None = None  # None = disabled
DEFAULT_REPETITION_PENALTY = 1.0  # 1.0 = no penalty

# Diarization source options. What each one resolves to, per transcription engine and
# deployment, is decided in one place: services/pipeline_plan.resolve_pipeline_plan.
# ``asr_config`` = another saved ASR configuration's speaker detection, named by the
# ``transcription_diarization_asr_config_uuid`` user setting.
VALID_DIARIZATION_SOURCES = ("provider", "local", "pyannote", "asr_config", "off")
DEFAULT_DIARIZATION_SOURCE = "provider"

# Read timeout for the OpenAI-compatible BYO ASR provider (#883): a self-hosted Whisper box can
# take most of an hour on a long recording; 1800 s matches the other long-running ASR providers.
ASR_OPENAI_COMPATIBLE_READ_TIMEOUT_S = 1800

# =============================================================================
# Organization Context Settings
# =============================================================================

# Organization context maximum character length
ORG_CONTEXT_MAX_LENGTH = 10000

# Default organization context settings
DEFAULT_ORG_CONTEXT_TEXT = ""
DEFAULT_ORG_CONTEXT_INCLUDE_DEFAULT_PROMPTS = True
DEFAULT_ORG_CONTEXT_INCLUDE_CUSTOM_PROMPTS = False

# =============================================================================
# Download Quality Settings (URL/YouTube Downloads)
# =============================================================================

VIDEO_QUALITY_OPTIONS: dict[str, str] = {
    "best": "Best Available",
    "2160p": "4K (2160p)",
    "1440p": "1440p (QHD)",
    "1080p": "1080p (Full HD)",
    "720p": "720p (HD)",
    "480p": "480p (SD)",
    "360p": "360p (Low)",
}

AUDIO_QUALITY_OPTIONS: dict[str, str] = {
    "best": "Best Available",
    "320": "320 kbps",
    "192": "192 kbps",
    "128": "128 kbps",
}

DEFAULT_VIDEO_QUALITY = "best"
DEFAULT_AUDIO_ONLY = False
DEFAULT_AUDIO_QUALITY = "best"

VALID_VIDEO_QUALITIES = list(VIDEO_QUALITY_OPTIONS.keys())
VALID_AUDIO_QUALITIES = list(AUDIO_QUALITY_OPTIONS.keys())

# =============================================================================
# Auto-Label Settings
# =============================================================================

DEFAULT_AUTO_LABEL_CONFIDENCE_THRESHOLD = 0.75
FUZZY_MATCH_THRESHOLD = 0.85

# Origin of a tag or of a file-tag association. A NULL origin (legacy rows) is
# treated as manual wherever origins are ranked. TAG_SOURCE_BULK_GROUP labels
# how a Collection was built and never appears on a tag.
TAG_SOURCE_MANUAL = "manual"
TAG_SOURCE_AUTO_AI = "auto_ai"
TAG_SOURCE_AI_ACCEPTED = "ai_accepted"
TAG_SOURCE_BULK_GROUP = "bulk_group"

# WebSocket notification types for auto-labeling
NOTIFICATION_TYPE_AUTO_LABEL_STATUS = "auto_label_status"

# AI Summary settings defaults
DEFAULT_AI_SUMMARY_ENABLED = True

# WebSocket notification type for redaction completion.
NOTIFICATION_TYPE_REDACTION_STATUS = "redaction_status"

# pyannoteAI's diarization model for its cloud diarization and STT-orchestration APIs.
# precision-2 is deprecated by the vendor on 2026-10-17 (#1153); precision-3 replaces it
# and, like precision-2, supports transcription (community-1 does not).
PYANNOTE_DEFAULT_DIARIZATION_MODEL = "precision-3"

# Coarse buckets the SPA's `file_type` filter sends, mapped to the MIME family prefix that
# actually appears in the indexed/stored `content_type` field (`audio/mpeg`, `video/mp4`, ...).
# The single source of truth for both the search plane (services/search/filters.py's
# _file_type_filter_clause) and the gallery plane (files/filtering.py's
# apply_file_type_filter) — issue #871. They used to keep separate copies, and only the
# search plane's got the #463 fix that makes an unrecognized value narrow to nothing instead
# of being silently dropped.
FILE_TYPE_MIME_PREFIXES: dict[str, str] = {"audio": "audio/", "video": "video/"}

# =============================================================================
# Presigned-URL revocation (issue #907)
# =============================================================================
# The S3/MinIO object tag key the restricted presign identity's policy Denies
# s3:GetObject on (StringEquals, value STORAGE_QUARANTINE_TAG_VALUE — see
# storage_presign_identity.QUARANTINE_TAG_VALUE for the case-sensitivity note).
# Both the policy builder (storage_presign_identity.build_presign_policy) and
# the tagger (minio_service.write_object_quarantine_tag) import this ONE constant
# rather than hardcoding the string twice.
STORAGE_QUARANTINE_TAG_KEY = "ot-quarantine"

# =============================================================================
# Support-access grants (issue #1122)
# =============================================================================
# Code constants, not settings, on purpose: the control constrains platform admins, so an
# admin must not be able to widen it from the UI (separation of duties).
SUPPORT_ACCESS_MIN_TTL_MINUTES = 15
SUPPORT_ACCESS_MAX_TTL_MINUTES = 480
SUPPORT_ACCESS_BREAK_GLASS_MAX_TTL_MINUTES = 240
SUPPORT_ACCESS_DEFAULT_TTL_MINUTES = 60
#: An undecided request lapses after this long and can no longer be approved or denied.
SUPPORT_ACCESS_PENDING_EXPIRY_HOURS = 72
#: Cap on a presigned URL minted under a grant. A SigV4 URL is a bearer token, not bound to
#: a user, so revoking the grant does not invalidate one already minted; this bounds the
#: residual access after revocation.
SUPPORT_ACCESS_PRESIGN_MAX_SECONDS = 300
#: Grant creation is rate limited per user so request spam cannot flood approvers.
SUPPORT_ACCESS_REQUEST_RATE_LIMIT = "10/hour"
#: Organization takedown actions are rate limited per user (issue #1253). Every quarantine or
#: release bumps the deployment-wide retrieval-cache version, so one tenant's churn costs every
#: tenant their cache; a per-tenant version is a separate follow-up.
ORG_TAKEDOWN_RATE_LIMIT = "30/hour"
#: Recording notices and outcomes, notifying owners, and reading the notice list (issue #1254).
#: Shared per user across the uuid-bearing routes: the limiter's default bucket includes the
#: path, so a per-route limit would give every distinct uuid a fresh allowance.
TAKEDOWN_NOTICE_RATE_LIMIT = "120/hour"
#: The compliance export is the heaviest read here and returns other tenants' metadata.
TAKEDOWN_EXPORT_RATE_LIMIT = "10/hour"
#: Rows one export may return. A partial export says so (``X-Export-Truncated``).
TAKEDOWN_EXPORT_MAX_ROWS = 20000
#: Rows one audit-log export may return, for the super-admin and the organization-admin export alike
#: (issue #1277). It is also OpenSearch's default ``max_result_window``, so a larger page would fail.
AUDIT_EXPORT_MAX_ROWS = 10000
#: An organization admin's audit export: it reads the whole tenant's history in one request.
ORG_AUDIT_EXPORT_RATE_LIMIT = "10/hour"
#: Placing and releasing organization holds (issue #1276): one budget per user across both POSTs.
#: A hold is rare and deliberate; the limit is a brake on a runaway script, not a workflow.
ORG_HOLD_RATE_LIMIT = "30/hour"
#: Placing and releasing the instance administrator's platform holds (``/admin/holds``, v467): one
#: budget per user across both POSTs, the same brake as the organization's.
ADMIN_HOLD_RATE_LIMIT = "30/hour"
#: The owner's own takedown history, read by the SPA on the settings page.
TAKEDOWN_OWNER_READ_RATE_LIMIT = "120/hour"
#: Header that carries a grant uuid. Never ambient: a request without it has no grant.
SUPPORT_ACCESS_GRANT_HEADER = "X-Support-Access-Grant"

# --- Cloud ASR provider policy (issue #1246) ---------------------------------------------
#: ``SystemSettings`` key: JSON list of the cloud provider ids a plain user may choose.
#: ABSENT (or the JSON ``null``) means every provider is allowed, which is what a
#: deployment did before the policy existed; an empty list means none.
ASR_CLOUD_PROVIDERS_FOR_USERS_KEY = "asr.cloud_providers_for_users"
#: ``SystemSettings`` key: ``"true"``/``"false"``. Whether a plain user may save a cloud
#: provider configuration (and key) of their own. Absent means true.
ASR_USERS_OWN_KEYS_KEY = "asr.users_may_add_own_keys"
#: ``SystemSettings`` key: ``self_hosted`` (every compatible local model) or ``hosted``
#: (commercially usable models only). Absent means ``self_hosted``; the cloud edition is always
#: ``hosted`` whatever is stored (``services/local_models/catalog_profile``).
ASR_MODEL_CATALOG_PROFILE_KEY = "asr.model_catalog_profile"
#: ``SystemSettings`` key: JSON record of the stored local-model choices the v0.7.0 upgrade
#: (``v496_replace_unserved_local_models``) rewrote to the default model because the engine does
#: not serve them, and whether an administrator has dismissed its notice
#: (``services/local_models/model_replacement``).
ASR_MODEL_REPLACEMENT_RECORD_KEY = "asr.unserved_model_replacement"

#: ``system_settings`` key of revision v502's record: how many account emails it lower-cased and
#: the account ids of each address held by accounts that differ only in case (audit D9).
EMAIL_CASE_RECORD_KEY = "auth.email_case_normalisation"

# --- DOCX / PDF transcript export (issue #1278) ------------------------------------------
# Safety bounds, not tuning: a document export that exceeds one of them is refused, so none of
# them is an environment variable or a SystemSettings row.
#: Numbered lines on each PDF page. Fixed so a page:line pair is a stable citation: the page
#: size changes the line height, never the grid.
DOCUMENT_LINES_PER_PAGE = 25
#: Hard cap on laid-out lines (about 2,400 pages, eight times a measured four-hour recording).
DOCUMENT_EXPORT_MAX_LINES = 60_000
#: Celery soft time limit of one document render, in seconds. Never retried.
DOCUMENT_EXPORT_SOFT_TIME_LIMIT_S = 300
#: Where the images carry the pinned Noto fonts the PDF renderer embeds (see the ``fonts``
#: stage of ``Dockerfile.prod``/``Dockerfile.lite``).
DOCUMENT_FONT_DIR = "/usr/share/fonts/opentranscribe"
#: Expiry of the Redis guard that collapses a repeated identical export request onto one job.
DOCUMENT_EXPORT_GUARD_TTL_S = 300

# --- Privacy policy layer (issues #1280, #1279) ------------------------------------------
# Instance layer of the restrict-only privacy policy (``app.services.privacy.policy``).
# Platform (extension resolver), instance, organization and user are ANDed; any layer off
# means off. Defaults are coded here, not in ``.env``: an operator edits them in the admin UI.
#: ``SystemSettings`` key: ``"true"``/``"false"``. May voiceprints exist and be matched at all?
PRIVACY_VOICEPRINT_MATCHING_KEY = "privacy.voiceprint_matching_enabled"
#: ``SystemSettings`` key: ``"true"``/``"false"``. May gender be inferred from voice or names?
PRIVACY_GENDER_INFERENCE_KEY = "privacy.gender_inference_enabled"
#: Both default ON: an upgrade deletes and rewrites nothing and gender inference stays on by
#: default (owner decision 2026-10-25), with a user notice that it can be switched off. It is
#: not result-neutral for a person who had already switched gender detection off: that user
#: layer is the pre-existing setting below, so their stored inferred gender is hidden.
DEFAULT_PRIVACY_VOICEPRINT_MATCHING_ENABLED = True
DEFAULT_PRIVACY_GENDER_INFERENCE_ENABLED = True
#: ``SystemSettings`` key: ``"true"``/``"false"``. When on, a file whose per-file voiceprint
#: consent is not ``granted`` is treated as declined (issue #1356). Default OFF. Turning it on
#: hides voiceprints of existing files (they are ``unspecified``) and deletes nothing.
PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY = "privacy.voiceprint_upload_consent_required"
DEFAULT_PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED = False

#: Self-service account erasure (issue #1354). OFF by default: in an employer-run deployment erasure
#: is the controller's process. The grace period is capped so grace plus retry time stays inside the
#: Art. 12(3) one-month window (``ERASURE_SLA_DAYS`` = 30), because the SLA clock starts at the request.
GDPR_SELF_ERASURE_ENABLED_KEY = "gdpr.self_erasure_enabled"
GDPR_SELF_ERASURE_GRACE_DAYS_KEY = "gdpr.self_erasure_grace_days"
DEFAULT_GDPR_SELF_ERASURE_ENABLED = False
DEFAULT_GDPR_SELF_ERASURE_GRACE_DAYS = 14
MAX_GDPR_SELF_ERASURE_GRACE_DAYS = 21
#: An organization admin's erasure request (issue #1105) waits this long before it runs, so any
#: organization admin can cancel a mistaken or hostile request. Hours, 24-168. Every scheduled
#: erasure is also capped at ``MAX_GDPR_SELF_ERASURE_GRACE_DAYS`` (see
#: ``scheduled_erasure_service.MAX_SCHEDULED_DELAY``): the SLA clock starts at the request.
GDPR_ORG_ERASURE_DELAY_HOURS_KEY = "gdpr.org_erasure_delay_hours"
GDPR_ORG_MEMBER_ERASURE_DELAY_HOURS_KEY = "gdpr.org_member_erasure_delay_hours"
DEFAULT_GDPR_ORG_ERASURE_DELAY_HOURS = 72
MIN_GDPR_ORG_ERASURE_DELAY_HOURS = 24
MAX_GDPR_ORG_ERASURE_DELAY_HOURS = 168
#: Grace period (days) before the PERSONAL files of an account an administrator removed are erased
#: (issue #1104, criterion OD-4). 0 erases at once. Default 14 and cap 21, the self-service grace
#: values, because the Art. 12(3) clock starts at the request (plan 1091 section 11, row "Admin-initiated
#: account deletion grace": "cap it like D1 (default 14, max 21)").
GDPR_REMOVED_MEMBER_GRACE_DAYS_KEY = "gdpr.removed_member_grace_days"
DEFAULT_GDPR_REMOVED_MEMBER_GRACE_DAYS = 14
#: ``UserSetting`` key for the user layer of voiceprint matching. The gender user layer is the
#: existing ``speaker_attribute_gender_detection_enabled``.
PRIVACY_USER_VOICEPRINT_MATCHING_KEY = "privacy_voiceprint_matching_enabled"
PRIVACY_USER_GENDER_DETECTION_KEY = "speaker_attribute_gender_detection_enabled"
#: How long the write backstop (``assert_voiceprint_write_allowed``) trusts a per-scope answer.
#: Entry gates read fresh; only the backstop caches, and the purge task's second pass runs
#: later than this so a write that raced a switch-off is still caught.
PRIVACY_WRITE_BACKSTOP_TTL_SECONDS = 10.0

# Legal acceptance records of a deleted account are kept, pseudonymised, for this many days
# after the deletion (v451), then deleted by tasks/legal_retention.py. The database function
# legal_acceptance_retention_days() reads the setting and applies the floor; v451 freezes a copy
# of both numbers and its consistency test asserts they still agree. 0 is not allowed: a value
# below the floor reads as the floor.
LEGAL_ACCEPTANCE_RETENTION_DAYS_KEY = "legal.acceptance_retention_days"
DEFAULT_LEGAL_ACCEPTANCE_RETENTION_DAYS = 2190  # 6 years
MIN_LEGAL_ACCEPTANCE_RETENTION_DAYS = 365

# Hard floor for AUDIT_LOG_RETENTION_DAYS (0 = keep forever is the only value below it that is
# accepted). Enforced at startup in config and again inside the audit_prune() SQL function.
AUDIT_RETENTION_FLOOR_DAYS = 365

# Audit outbox (v459, services/audit_outbox.py, issue #1329). A relay pass claims at
# most BATCH rows; a claim is a lease that lapses after LEASE seconds (a relay that died mid-pass
# releases its rows that way). A failed delivery is retried after BASE * 2^(attempts - 1)
# seconds, capped at MAX. A pending row older than STUCK_AFTER (or a rejected one) is "stuck":
# the relay logs it at ERROR and the audit_outbox_stuck_events gauge counts it. Sent rows are
# deleted after SENT_RETENTION_DAYS (the sink holds them).
AUDIT_OUTBOX_BATCH_SIZE = 100
AUDIT_OUTBOX_LEASE_SECONDS = 120
AUDIT_OUTBOX_RETRY_BASE_SECONDS = 30
AUDIT_OUTBOX_RETRY_MAX_SECONDS = 300
AUDIT_OUTBOX_STUCK_AFTER_SECONDS = 900
AUDIT_OUTBOX_SENT_RETENTION_DAYS = 7

# Outcome events (``audit_logger.log``) are written to the outbox on a small pool of their own
# (services/audit_spool.py; one per API process, counted by test_db_connection_budget), never
# the request's: a request thread holding a pooled connection
# must not wait for a second one from the same pool. The write is one INSERT, so both bounds are
# short; past either, ``log()`` falls back to indexing synchronously.
AUDIT_SPOOL_POOL_SIZE = 1
AUDIT_SPOOL_MAX_OVERFLOW = 1
AUDIT_SPOOL_TIMEOUT_SECONDS = 0.5
AUDIT_SPOOL_CONNECT_TIMEOUT_SECONDS = 2
AUDIT_SPOOL_STATEMENT_TIMEOUT_MS = 1000
# After a failed write the spool is skipped for this long, so a down database costs one
# connect attempt per window instead of one per event (the fallback is the 2 s index write).
AUDIT_SPOOL_BACKOFF_SECONDS = 5
AUDIT_SPOOL_SHUTDOWN_JOIN_SECONDS = 5

# Opt-in voiceprint retention (tasks/voiceprint_retention.py). 0 = off; an operator sets e.g. 24.
PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY = "privacy.voiceprint_retention_months"
DEFAULT_PRIVACY_VOICEPRINT_RETENTION_MONTHS = 0

# --- Legal documents required before processing ------------------------------------------
# ``app.legal.processing_gate``. Both are ``SystemSettings`` rows edited in the admin UI
# (Settings -> Legal); the coded defaults below turn the gate OFF, the community default.
#: Comma-separated document keys the owner of a file must have accepted (current text) before
#: any processing of that file starts. Empty = gate off.
LEGAL_PROCESSING_REQUIRED_KEYS_KEY = "legal.processing_required_document_keys"
DEFAULT_LEGAL_PROCESSING_REQUIRED_KEYS = ""
#: Whose acceptance satisfies the gate: ``"user"`` (the file owner's own), ``"organization"``
#: (an org-scope acceptance for the file's organization) or ``"either"``.
LEGAL_PROCESSING_ACCEPTANCE_SCOPE_KEY = "legal.processing_acceptance_scope"
LEGAL_PROCESSING_ACCEPTANCE_SCOPES = ("user", "organization", "either")
DEFAULT_LEGAL_PROCESSING_ACCEPTANCE_SCOPE = "either"
#: How long a resolved gate configuration is trusted. Same window as the privacy backstop.
LEGAL_PROCESSING_GATE_TTL_SECONDS = PRIVACY_WRITE_BACKSTOP_TTL_SECONDS

#: Reads of the erasure receipts (``/admin/gdpr/erasures``, ``/org-admin/gdpr/erasures``).
ERASURE_RECEIPT_READ_RATE_LIMIT = "120/minute"

# --- LLM token limits (issue #790, owner decision D13) ----------------------------------
# A TOKEN limit, not a dollar one: prices change and a local model costs nothing per token,
# while tokens are what every call can be measured in. Every LLM feature (chat, summaries,
# topics, speaker identification, the LLM redaction detector) draws on the same budget at the
# shared ``LLMService`` call seam. ``0`` means unlimited, the default, so an upgrade changes
# nothing until an admin sets a limit. Edited in Settings -> AI usage (admin), no restart.
#: Tokens one user may spend per UTC day.
LLM_BUDGET_USER_DAILY_TOKENS_KEY = "llm.budget.user_daily_tokens"
DEFAULT_LLM_BUDGET_USER_DAILY_TOKENS = 0
#: Tokens the whole instance may spend per UTC calendar month.
LLM_BUDGET_INSTANCE_MONTHLY_TOKENS_KEY = "llm.budget.instance_monthly_tokens"
DEFAULT_LLM_BUDGET_INSTANCE_MONTHLY_TOKENS = 0
#: ``"true"`` exempts calls to a model on this deployment (``is_local_provider``) from both
#: limits. They are still counted, so the usage view stays complete.
LLM_BUDGET_LOCAL_UNLIMITED_KEY = "llm.budget.local_unlimited"
DEFAULT_LLM_BUDGET_LOCAL_UNLIMITED = False
#: Upper bound an admin may set for either limit (a typo guard, about 1e12 tokens).
LLM_BUDGET_MAX_TOKENS = 1_000_000_000_000

# --- Anonymous usage report (issue #1019, owner decision D14) ---------------------------
# Double opt-in: the images ship DO_NOT_TRACK=1, so an operator first sets DO_NOT_TRACK=0 in
# .env; then nothing is sent until a super admin turns it on in Settings -> Privacy, and
# ``DO_NOT_TRACK``, ``OPENTRANSCRIBE_TELEMETRY=false``, ``OPENTRANSCRIBE_DEMO_MODE`` or a
# missing receiver key force it off regardless. Logic: ``app/services/system/telemetry.py``; the
# public description of every field: ``docs-site/docs/operations/telemetry.md``.
#: ``SystemSettings`` key: ``"true"``/``"false"``. The administrator's choice.
TELEMETRY_ENABLED_KEY = "telemetry.enabled"
DEFAULT_TELEMETRY_ENABLED = False
#: ``SystemSettings`` key: a random UUID4 created when the report is turned on and deleted when
#: it is turned off. Never derived from the host, the network or any account.
TELEMETRY_INSTALL_ID_KEY = "telemetry.install_id"
#: ``SystemSettings`` keys: ISO-8601 UTC times of the last accepted send and the last attempt.
#: The due check reads the attempt, so an unreachable receiver is tried once a day, not hourly.
TELEMETRY_LAST_SENT_AT_KEY = "telemetry.last_sent_at"
TELEMETRY_LAST_ATTEMPT_AT_KEY = "telemetry.last_attempt_at"
#: Bumped whenever a field is added or removed, in the same change as the docs page.
TELEMETRY_SCHEMA_VERSION = 1
#: One report a day, spread by a per-install offset of up to an hour either side so that
#: installs do not all report on the same minute.
TELEMETRY_INTERVAL_SECONDS = 24 * 3600
TELEMETRY_JITTER_SECONDS = 3600
#: The whole request, connect included. No retry: a failure waits for the next day.
TELEMETRY_TIMEOUT_SECONDS = 5.0
#: The event name the receiver files the report under.
TELEMETRY_EVENT_NAME = "opentranscribe_heartbeat"

# --- Trash (issue #1101) -------------------------------------------------------------------
# A person's delete moves a file to the trash; the hourly ``files.purge_trash`` beat task
# destroys it when ``purge_after`` passes. ``purge_after`` is stamped at trash time, so changing
# the window never shortens or extends a file already in the trash. Edited in Settings -> Data
# Management -> Retention (admin), no restart. Retention expiry does NOT go through the trash.
TRASH_RETENTION_DAYS_KEY = "files.trash_retention_days"
DEFAULT_TRASH_RETENTION_DAYS = 30
MIN_TRASH_RETENTION_DAYS = 1
MAX_TRASH_RETENTION_DAYS = 90
#: Most files one purge tick destroys; the rest wait for the next tick.
TRASH_PURGE_BATCH_SIZE = 200

# --- Per-user hide of media files (issue #1102) -----------------------------------------
#: Most files one user may hide. Search excludes a user's hidden files with one OpenSearch
#: ``terms`` clause, and this cap keeps that clause far below ``index.max_terms_count``
#: (65,536). A constant, not a setting: raising it is a capacity decision about the index.
HIDDEN_MEDIA_PER_USER_CAP = 10_000


# --- Service tokens (issue #1393) -------------------------------------------------------
# Per-token columns and coded limits, not SystemSettings and not env vars. The bounds are
# also CHECK constraints on ``service_token`` (v473).
SERVICE_TOKEN_DEFAULT_TTL_DAYS = 90
SERVICE_TOKEN_MAX_TTL_DAYS = 365
SERVICE_TOKEN_DEFAULT_RATE_PER_MINUTE = 120
SERVICE_TOKEN_MAX_RATE_PER_MINUTE = 6000
SERVICE_TOKEN_DEFAULT_MAX_CONCURRENT_JOBS = 2
SERVICE_TOKEN_MAX_CONCURRENT_JOBS = 50
SERVICE_TOKEN_CONCURRENCY_RETRY_AFTER_SECONDS = 30
SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS = 60
SERVICE_TOKEN_REFUSAL_AUDIT_PER_MINUTE = 10
SERVICE_TOKEN_ROTATION_DEFAULT_GRACE_HOURS = 24
SERVICE_TOKEN_ROTATION_MAX_GRACE_HOURS = 168
SERVICE_TOKEN_EXPIRING_SOON_DAYS = 14

# --- Search synonyms (issue #1076 SQ-L) -------------------------------------------------
# ONE ``SystemSettings`` key holds ``{"enabled": bool, "rules": [str, ...]}`` as JSON, so the
# switch and the rules change atomically. Absent means OFF with no rules (the default).
SEARCH_SYNONYMS_SETTING_KEY = "search.synonyms"
# The rule file OpenSearch loads (``synonyms_path``), seen from the backend container. Shared
# with OpenSearch through the ``opensearch-synonyms`` model-cache bind mount, which OpenSearch
# sees as ``config/analysis``. A fixed path: an admin never supplies a file name.
SEARCH_SYNONYMS_DIR = "/search-synonyms"

# The engine's licence record directory (``<models>/engine/licences``), mounted read-write into the
# API container: the setup scripts append to it, the admin UI appends to it, the startup import
# reads it (services/local_models/licence_acceptance.py).
MODEL_LICENCES_DIR = "/model-licences"
SEARCH_SYNONYMS_FILE_NAME = "ot_synonyms.txt"
# Bounds on what an admin may save. Each is enforced twice: by the request schema (422 before
# the body is read into memory) and by ``synonym_rules.validate_rules``.
SEARCH_SYNONYMS_MAX_RULES = 2000
SEARCH_SYNONYMS_MAX_RULE_CHARS = 200
SEARCH_SYNONYMS_MAX_TERMS_PER_RULE = 10


# =============================================================================
# Engine routing and the thin engine task (the v0.8.0 batch pipeline design notes)
# =============================================================================
# The engine is the only local model runtime: every local GPU transcription and this server's
# speaker detection run there. ``engine.engine_families`` (a DB-backed ``SystemSettings`` read
# with ``get_setting``; no environment variable, no restart) is an admin kill switch: a
# comma separated list of the families the engine may serve. A family left out, or a
# deployment with no engine secret mounted, is refused at dispatch, never rerouted.
ENGINE_FAMILIES_KEY = "engine.engine_families"
ENGINE_FAMILY_NAMES = ("parakeet", "whisper", "external")
DEFAULT_ENGINE_FAMILIES: tuple[str, ...] = ENGINE_FAMILY_NAMES

# Word re-timing by wav2vec2 CTC forced alignment on the engine path
# (docs/design/v080_alignment_flag_plan.md): a comma separated list of ISO 639-1 codes, DB-backed
# and edited in the admin Engine panel. Empty, the default, keeps Whisper's own word times for
# every language; the measurement in docs/results/benchmarks/v080/rf-al/README.md decides it.
FORCED_ALIGNMENT_LANGUAGES_KEY = "engine.forced_alignment_languages"
#: Languages with a pinned alignment model set (``align-<code>`` in engine/models/manifest.toml).
FORCED_ALIGNMENT_SUPPORTED_LANGUAGES: tuple[str, ...] = ("en",)

# Deadline of one job stream. The Celery visibility timeout is 6 h; a stream that outlives
# the file's own duration ceiling is a stuck engine, not a long file.
ENGINE_STREAM_TIMEOUT_S = 6 * 3600
# How often the cancel flag and the worker-shutdown flag are read while a stream is open.
ENGINE_CONTROL_POLL_S = 2.0
# After a cancel was forwarded, how long the engine gets to end the stream before the task
# drops the stream itself.
ENGINE_CANCEL_GRACE_S = 10.0
# ``RESOURCE_EXHAUSTED`` retries: not stage failures, so the bound is generous; the delay is
# the longer of the engine's ``retry_after`` and an exponential backoff (``BACKOFF_BASE_S`` x 2^n
# for the n-th retry), plus jitter, capped. The backoff is the floor because the engine's hint can
# be tens of milliseconds while a model waits for memory, which made every queued file resubmit
# (and cancel) every few seconds for as long as the card stayed full.
ENGINE_BUSY_MAX_RETRIES = 120
ENGINE_BUSY_RETRY_CAP_S = 120.0
ENGINE_BUSY_JITTER_S = 5.0
ENGINE_BUSY_BACKOFF_BASE_S = 2.0

# A post-transcript task whose engine role cannot serve (the model failed to load, the engine
# answered 503, it is unreachable) retries on exponential backoff with full jitter, honouring
# the engine's Retry-After, at most ENGINE_ROLE_MAX_RETRIES times; then its Task row is parked
# as "waiting for <role>" and system.health_check re-queues it once the role reports ready
# (app/services/engine_roles). Worst case before parking: every delay at the larger of its cap
# and the Retry-After bound, 6 x 600 s = 1 h with these values.
ENGINE_ROLE_RETRY_BASE_S = 10
ENGINE_ROLE_RETRY_CAP_S = 300
ENGINE_ROLE_MAX_RETRIES = 6
#: A Retry-After longer than this is read as this: a broken header must not park a task for days.
ENGINE_ROLE_RETRY_AFTER_MAX_S = 600
#: Waiting rows re-queued per health-check pass, and the spacing between their dispatches.
ENGINE_ROLE_REDRIVE_BATCH = 25
ENGINE_ROLE_REDRIVE_SPACING_S = 2
#: Re-drives of one task before it is failed for good: a role that reports ready but keeps
#: failing must not cycle forever. The user's own retry still works afterwards.
ENGINE_ROLE_MAX_REDRIVES = 3

# Voiceprint upgrade (v0.8.0 Wave E, the v0.8.0 speaker-embedding cutover design notes).
# DB-backed SystemSettings with these coded defaults; both are RAW cosine, never an OpenSearch
# score. Provisional until L0-G measures them (S4b same-speaker intra_cosine p1; S10's tau at
# FAR 1% for 5 s windows).
VOICEPRINT_UPGRADE_QUALITY_FLOOR_KEY = "voiceprint_upgrade.quality_floor"
VOICEPRINT_UPGRADE_QUALITY_FLOOR = 0.35
VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD_KEY = "voiceprint_upgrade.outlier_threshold"
VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD = 0.45

# Live transcription (v0.8.0, issue #69; the v0.8.0 live transcription design notes).
# DB-backed SystemSettings edited in the admin UI with no restart. The engine's infrastructure
# knobs (`max_streams`, `keys_dir`, ...) are in its own TOML, not here.
LIVE_ENABLED_KEY = "live.enabled"
DEFAULT_LIVE_ENABLED = True
LIVE_MAX_SESSIONS_PER_USER_KEY = "live.max_sessions_per_user"
DEFAULT_LIVE_MAX_SESSIONS_PER_USER = 1
#: ``auto`` or one engine of ``models.live_session.ENGINES``; used when a request says ``auto``.
LIVE_DEFAULT_ENGINE_KEY = "live.default_engine"
DEFAULT_LIVE_DEFAULT_ENGINE = "auto"
#: ``follow_batch`` | ``suggestion_only``. Restrict-only: it can only weaken what batch allows.
#: The default is ``suggestion_only`` (H-2 of the live transcription prior-art notes): a name
#: shown on a band nobody has measured on live windows is the failure D17 exists to prevent. An
#: administrator raises it to ``follow_batch`` once HIGH-band precision >= 0.95 is measured (T11).
LIVE_IDENTITY_DISPLAY_KEY = "live.identity_display"
DEFAULT_LIVE_IDENTITY_DISPLAY = "suggestion_only"
# The live match bands are the batch bands (SPEAKER_CONFIDENCE_*) shifted by an offset, in RAW
# cosine, sent to the engine per session (it keeps no threshold of its own). The offsets and the
# matcher parameters are uncalibrated starting values: spike S10 has no result, so they are zero
# and the numbers below are the plan's (hold_ticks) or a conservative guess (the rest) until T11.
LIVE_SPEAKER_BAND_HIGH_OFFSET = 0.0
LIVE_SPEAKER_BAND_MEDIUM_OFFSET = 0.0
#: HIGH needs this much margin over the second best profile.
LIVE_SPEAKER_BAND_MARGIN = 0.05
#: A shown identity is withdrawn only below its band minus this.
LIVE_SPEAKER_BAND_HYSTERESIS = 0.05
#: Consecutive diarization ticks the same top profile must hold before it is shown.
LIVE_SPEAKER_BAND_HOLD_TICKS = 3
#: Clean speech of one speaker needed before a match is considered.
LIVE_SPEAKER_BAND_MIN_EVIDENCE_S = 3.0
#: Seconds without a heartbeat before the sweeper finalises an open session.
LIVE_ABANDON_AFTER_S_KEY = "live.abandon_after_s"
DEFAULT_LIVE_ABANDON_AFTER_S = 120
