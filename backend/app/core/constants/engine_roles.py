"""Coded defaults and limits of engine routing: families, forced alignment, the job stream, role retries."""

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
