"""Worker process lifecycle hooks: fork init, database-role check, model preload.

Wired to celery's signals by ``connect_signals()``, which ``core/celery.py`` calls at the
point in its registration order where these receivers originally sat (``worker_ready``
receivers run in connection order: the inert-recycling warning, then ``preload_models``,
then the metrics listener).

Nothing here may import ``celery_app``: this module is imported by ``core/celery.py``.
"""

import logging
import os

from app.core.env import env_bool

logger = logging.getLogger(__name__)


def connect_signals() -> None:
    """Connect the lifecycle receivers to celery's signals."""
    from celery import signals

    signals.beat_init.connect(start_watch_source_fs_events)
    signals.worker_process_init.connect(init_worker_process)
    signals.worker_init.connect(verify_database_role)
    signals.worker_ready.connect(preload_models)


# The watch-source FS-event layer needs a long-lived process, and beat is the
# one service that is single-instance by design — running two would double every
# scheduled task, so nobody scales it. Starting it here (and NOT on the workers)
# gives exactly one observer set per deployment. It never raises: any failure
# logs and leaves the every-minute `watch_source.scan_all` poll as the sole
# mechanism, which is the pre-#294 behaviour.
def start_watch_source_fs_events(**kwargs):
    """Start the watchdog-based watch-source observer inside celery-beat."""
    try:
        from app.services.watch_sources.fs_events import start_supervisor

        start_supervisor()
    except Exception as e:  # beat must start regardless
        logger.error(f"Watch-source FS-event supervisor could not be started: {e}", exc_info=True)


def publish_hf_token_to_environment() -> bool:
    """Make the server-environment Hugging Face token visible to ``huggingface_hub``.

    Runs inside every forked prefork child against celery's ``worker_proc_alive_timeout``
    kill timer (issue #631), so it is a dict write and nothing else: no network, no DB, no
    locks. That is why it publishes only the ENVIRONMENT token
    (``services.huggingface_token.publish_env_token_for_fork``); a token saved in Settings
    is resolved, and published the same way, by ``get_hf_token()`` at the first model load.

    ⚠️ **Never call ``huggingface_hub.login()`` from here.** ``login()`` -> ``whoami()``
    issues an HTTPS request through ``requests`` **with no ``timeout=``**, so a degraded
    network path blocks for as long as the kernel's TCP/DNS retries take (23-30 s measured),
    which is what made issue #631 unrecoverable. Exporting ``HF_TOKEN`` gives every
    un-parameterised Hub call the same credential at the cost of one dict write.

    Returns:
        True when this call exported the token, False when there was nothing to export
        or the operator had already published one.
    """
    from app.services.huggingface_token import publish_env_token_for_fork

    return publish_env_token_for_fork()


# Signal handlers for proper database connection management
def init_worker_process(**kwargs):
    """Initialize a forked prefork child: publish the HF token, drop inherited DB sockets.

    ⚠️ **Everything in this function runs against a hard kill timer** (issue #631).
    ``worker_process_init`` fires inside the forked child from
    ``billiard.pool.Worker.after_fork()``, which runs *before*
    ``on_loop_start()`` puts the ``WORKER_UP`` message on the out-queue. The parent armed
    ``asynpool.verify_process_alive`` at fork time; if UP does not arrive within
    ``worker_proc_alive_timeout`` the child is ``SIGKILL``ed and a replacement is forked,
    which then runs this same function. Anything slow here is therefore not "a slow
    start" — it is an unbounded fork/kill loop that consumes no tasks and cannot recover
    on its own.

    So: **no network calls, no locks, no model loads, no unbounded I/O in here.** The two
    steps below are a dict write and a connection-pool reset, both microseconds.
    """
    import time

    started = time.monotonic()
    pid = os.getpid()
    # Issue #631: an entry line with no matching "finished" line, repeating, identifies
    # a stuck fork initializer directly from the container logs. Reconstructing that
    # from `asynpool`'s SIGKILL lines alone took an after-the-fact investigation.
    logger.info("Celery fork init started (pid=%s)", pid)

    if publish_hf_token_to_environment():
        logger.debug("HuggingFace token published to HF_TOKEN for gated model access")

    from app.db.base import engine

    # close=False: the inherited connections share their sockets with the parent, and
    # closing one here sends the server a Terminate that ends the PARENT's session.
    # SQLAlchemy docs, "Using Connection Pools with Multiprocessing or os.fork()".
    engine.dispose(close=False)

    logger.info(
        "Celery fork init finished (pid=%s, elapsed=%.3fs)", pid, time.monotonic() - started
    )


def verify_database_role(**kwargs):
    """Refuse to start a worker whose database role defeats the requested role split.

    Runs once in the main process (``worker_init``), not in the forked children, so it is
    outside the ``worker_process_init`` kill timer. A worker started with an old ``.env``
    would otherwise silently keep running as the table owner.
    """
    from app.db.base import engine
    from app.db.role_check import enforce_runtime_role

    try:
        enforce_runtime_role(engine)
    except RuntimeError as e:
        logger.critical("Audit record protection requested but not effective: %s", e)
        raise SystemExit(1) from e
    finally:
        engine.dispose()


# Wall-clock bound on the CPU-lightweight Whisper warm-up (issue #631). Matched to
# celery-cpu-worker's `start_period: 120s` in docker-compose.yml, which is both the
# allowance the deployment declares for this load AND the window in which a frozen
# MainProcess goes unnoticed — see the call site for why those being the same number is
# the point.
_CPU_WHISPER_PRELOAD_TIMEOUT_S = 120.0


def preload_models(**kwargs):
    """Preload AI models at worker startup.

    ⚠️ This runs on ``worker_ready``, in the **MainProcess main thread** — the thread that
    also runs celery's event loop, and therefore ``asynpool.verify_process_alive``. A model
    load that stalls here does not merely delay startup: it freezes the loop, so a forked
    child that never signals UP is neither SIGKILLed nor logged, and the respawn-storm
    signature (``Timed out waiting for UP message``) does not appear at all. Every load
    below must be bounded. See ``init_worker_process`` for the fork side of issue #631.

    CPU-transcribe workers: Load the lightweight Whisper model into RAM. GPU models live in
    ``ot-engine``; no Celery worker loads one.
    """
    # CPU lightweight model preloading
    if env_bool("PRELOAD_CPU_WHISPER", False):
        try:
            from app.transcription.config import TranscriptionConfig as CpuTranscriptionConfig

            cpu_config = CpuTranscriptionConfig.for_cpu_lightweight()
            logger.info(
                f"Preloading CPU lightweight model '{cpu_config.model_name}' "
                f"(compute_type={cpu_config.compute_type})..."
            )
            import faster_whisper

            from app.utils.hf_hub_offline import hf_offline_requested
            from app.utils.hf_hub_offline import load_with_timeout

            # NOT named `kwargs`: this function's own signature already binds that name.
            load_kwargs: dict[str, bool] = {}
            if hf_offline_requested():
                load_kwargs["local_files_only"] = True

            # Load model to warm the cache — subsequent loads are instant.
            #
            # ⚠️ BOUNDED, and not merely for tidiness (issue #631). `WhisperModel(...)`
            # resolves the model through the HuggingFace Hub, and **nothing on that path
            # sets a timeout** — the duration of a failure is whatever the client's retry
            # chain happens to produce for that particular fault. It runs on
            # `worker_ready`, in the **MainProcess main thread**, so a stall here freezes
            # the worker's event loop — and that loop is what runs
            # `asynpool.verify_process_alive`. A frozen loop means a forked child that
            # misses its UP message is neither killed nor logged, so the respawn-storm
            # signature never appears. Bounding this is part of making that detection
            # trustworthy, not a separate cleanup.
            #
            # ⚠️ Be precise about what the bound buys. Measured in the prod image against a
            # blackholed huggingface.co, the UNBOUNDED call returned on its own after
            # 140.0 s and the bounded one after 125.7 s — so for *that* fault it saves
            # about 14 s. Its value is that it is a **declared** ceiling: a TCP blackhole
            # happens to terminate, whereas an endpoint that accepts the connection and
            # never answers does not (there is no read timeout here either), and neither
            # does a resolver that keeps retrying.
            #
            # 120 s is not a round number: it is celery-cpu-worker's own `start_period` in
            # docker-compose.yml. That is the window during which a frozen MainProcess is
            # INVISIBLE — outside it, a worker that cannot answer `inspect stats` already
            # fails the healthcheck. Matching the two means the freeze cannot outlive the
            # window in which nothing would notice it. Failing is cheap either way: this
            # only warms a cache, and the first task loads the model anyway.
            _model = load_with_timeout(
                lambda: faster_whisper.WhisperModel(
                    cpu_config.model_name,
                    device="cpu",
                    compute_type="int8",
                    **load_kwargs,
                ),
                timeout=_CPU_WHISPER_PRELOAD_TIMEOUT_S,
                label=f"CPU lightweight Whisper model ({cpu_config.model_name})",
            )
            del _model
            logger.info(f"CPU lightweight model '{cpu_config.model_name}' preloaded successfully")
        except Exception as e:  # preload only warms a cache; the first task loads the model
            logger.warning(f"CPU lightweight model preloading failed: {e}", exc_info=True)

    # Content redaction runs in the engine (Text.DetectPii, Text.Classify); nothing loads here.
    # The dedicated celery-redaction worker (PRELOAD_REDACTION_MODELS=true) asks the engine once
    # whether it serves the detectors, so an outage is logged at worker start, not mid-scan.
    if env_bool("PRELOAD_REDACTION_MODELS", False):
        try:
            from app.core.config import settings
            from app.services.redaction.detector_probe import probe_detectors

            probe_detectors(use_gliner=settings.REDACTION_PII_USE_GLINER)
        except Exception as e:  # an operator signal; every scan fails closed on its own
            logger.warning(f"Redaction detector probe failed: {e}", exc_info=True)
