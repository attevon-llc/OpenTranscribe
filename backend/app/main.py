"""The FastAPI application: middleware, routers, exception handlers and startup."""

# Telemetry opt-outs must be in os.environ before anything can import pyannote or
# huggingface_hub (both read them at import). Keep this the first import.
from app.core import privacy_env  # noqa: F401  # isort: skip

# isort: split
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextlib import suppress

from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIASGIMiddleware
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response

from app.api.endpoints.scim import router as scim_router
from app.api.endpoints.scim.errors import SCIMError
from app.api.endpoints.scim.errors import scim_error_handler
from app.api.endpoints.system.alertmanager_webhook import router as alertmanager_webhook_router
from app.api.endpoints.system.metrics import router as metrics_router
from app.api.health import router as health_router
from app.api.hold_refusal import hold_refused_handler
from app.api.overload_response import handle_db_overload
from app.api.overload_response import handle_http_exception
from app.api.rate_limit import limiter
from app.api.rate_limit import rate_limit_exceeded_handler
from app.api.router import api_router
from app.api.validation_errors import validation_error_handler
from app.core.config import settings
from app.core.db_overload import OVERLOAD_EXCEPTION_CLASSES
from app.core.env import env_bool
from app.core.env import testing_mode
from app.core.exceptions import ASRConfigurationError
from app.core.exceptions import DomainError
from app.core.exceptions import EmailDeliveryError
from app.core.exceptions import LLMServiceError
from app.core.exceptions import OpenTranscribeError
from app.core.exceptions import SearchIndexError
from app.core.exceptions import StorageError
from app.core.logging_config import configure_logging
from app.core.startup_validation import _validate_production_secrets
from app.core.tracing import setup_tracing
from app.core.version import APP_VERSION
from app.db.keyset import InvalidCursorError
from app.middleware.audit import AuditMiddleware
from app.middleware.csrf import CSRFMiddleware
from app.middleware.demo_readonly import DemoReadOnlyMiddleware
from app.middleware.observability import ObservabilityMiddleware
from app.middleware.request_deadline import RequestDeadlineMiddleware
from app.middleware.robots import RobotsHeaderMiddleware
from app.middleware.tracing import instrument_app
from app.middleware.upload_limit import UploadBodyLimitMiddleware
from app.services.holds.hold_guard import HoldRefusedError
from app.startup.maintenance import _apply_derived_cache_policy
from app.startup.maintenance import _clear_stale_task_state
from app.startup.maintenance import _import_model_licence_acceptances
from app.startup.maintenance import _run_availability_reconcile
from app.startup.maintenance import _run_chat_source_backfill
from app.startup.maintenance import _run_imohash_recompute
from app.startup.maintenance import _run_one_time_embedding_normalization
from app.startup.maintenance import _run_playback_migration
from app.startup.maintenance import _run_quarantine_status_repair
from app.startup.maintenance import _run_search_maintenance
from app.startup.maintenance import _run_startup_recovery
from app.startup.maintenance import _run_tag_tenant_repair
from app.startup.maintenance import _run_thumbnail_migration
from app.startup.maintenance import _run_voiceprint_upgrade_detect
from app.startup.maintenance import _setup_minio
from app.startup.warmups import _enforce_database_role_or_exit
from app.startup.warmups import _initialize_neural_search
from app.startup.warmups import _log_password_blocklist_status
from app.startup.warmups import _log_tenancy_mode_at_startup
from app.startup.warmups import _register_chat_usage_hook
from app.startup.warmups import _start_redaction_probe
from app.startup.warmups import _start_reranker_probe
from app.utils.encryption import STORED_VALUE_UNREADABLE_CODE
from app.utils.encryption import SecretDecryptionError

# Set up logging (text or structured JSON per settings.LOG_FORMAT)
configure_logging()
logger = logging.getLogger(__name__)


async def _drain_websockets() -> None:
    """Close live WebSockets on shutdown so the process doesn't hang to SIGKILL.

    See ``ConnectionManager.drain`` (issue #284 A1.21). Never raises — a failure here
    must not block shutdown.
    """
    try:
        from app.api.websockets.connection_manager import manager

        await manager.drain()
    except Exception as e:  # never block shutdown on drain
        logger.warning(f"WebSocket drain failed (non-fatal): {e}", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """FastAPI lifespan: the event-loop lag sampler wraps the startup/shutdown body."""
    from app.core.loop_lag import loop_lag_monitor

    async with loop_lag_monitor(), _lifespan_body(app):
        yield


@asynccontextmanager
async def _lifespan_body(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown events."""
    # First, and in test mode too: the thread limiter belongs to this event loop, and
    # every request it serves depends on its size relative to the DB pool (#1169).
    from app.core.threadpool import configure_api_threadpool

    configure_api_threadpool()

    from app.engine_client.playback import close_async_client as close_playback_proxy_client
    from app.services.audit import audit_spool

    # Audit events are recorded in PostgreSQL and indexed off the request. Also in test mode:
    # the unit suite turns the spool off with AUDIT_LOG_ASYNC_INDEXING, not by skipping this.
    audit_spool.install()

    if testing_mode():
        logger.info("Test mode: skipping startup tasks")
        yield
        return

    logger.info("Starting application...")
    from app.api.rate_limit import log_redis_reachability

    await asyncio.to_thread(log_redis_reachability)
    _validate_production_secrets()

    # Migrations run here only in single-container mode (RUN_MIGRATIONS_ON_STARTUP=true,
    # the default, and the dev stack). Wherever the one-shot migrate step runs
    # (`python -m app.startup.migrate`: the compose `migrate` service, a Kubernetes Job) the
    # API is started with it false, so N replicas never race Alembic (issue #284 A1.4).
    # When gated off we do NOT silently trust the DB: readiness asserts the schema is at
    # head and fails 503 otherwise, so a replica started against an un-migrated database
    # never takes traffic. A wedged lock holder now fails this path too, after
    # MIGRATION_LOCK_TIMEOUT_S, instead of hanging the process.
    if settings.RUN_MIGRATIONS_ON_STARTUP:
        from app.db.migrations import run_migrations

        try:
            run_migrations()
        except Exception as e:
            logger.critical(f"Database migration failed — aborting startup: {e}")
            raise SystemExit(1) from e
    else:
        logger.info(
            "RUN_MIGRATIONS_ON_STARTUP=false — skipping migrations; the migrate step "
            "(python -m app.startup.migrate) owns them. Readiness will verify the schema is at head."
        )

    _enforce_database_role_or_exit()

    _log_tenancy_mode_at_startup()

    _register_chat_usage_hook()

    _log_password_blocklist_status()

    # Seed initial data (admin user, default tags, system prompts). The migrate step
    # (`python -m app.startup.migrate`) seeds too; here it runs inline when this process owns
    # migrations, and is elected otherwise, which still covers a migrate job that only runs
    # `alembic upgrade head`. init_db is idempotent and tolerates a concurrent insert.
    from app.startup.migrate import seed_initial_data
    from app.utils.boot_once import run_once_per_boot

    if settings.RUN_MIGRATIONS_ON_STARTUP or run_once_per_boot("seed_initial_data"):
        seed_initial_data()

    # Check OpenSearch index health (auto-repair corrupted shards from unclean shutdowns).
    #
    # ensure_*_exist are idempotent no-ops once the indices are there, so every replica
    # may run them. check_and_repair_indices is NOT cheap and acts on shared cluster
    # state, so it is elected — N replicas repairing the same indices concurrently is
    # wasted work at best (issue #284 A1.15).
    try:
        from app.services.opensearch_service import check_and_repair_indices
        from app.services.opensearch_service import ensure_indices_exist
        from app.services.search.index_admin import ensure_chunks_index_exists
        from app.services.search.index_health import check_and_repair_chunks_index
        from app.services.search.synonyms import ensure_synonym_file
        from app.utils.boot_once import run_once_per_boot

        # Only this process mounts the synonym directory, and OpenSearch refuses to create the
        # chunk index while its rule file is absent; a worker may create it first (#1076 SQ-L).
        ensure_synonym_file()
        ensure_indices_exist()
        # A 0.6.x chunk index joins the rewrite alias here, before any erasure, ACL rewrite or
        # maintenance pass addresses it through that alias (an alias add, never a reindex).
        ensure_chunks_index_exists()
        if run_once_per_boot("opensearch_repair_indices"):
            check_and_repair_indices()
            # The chunk plane's health lives one layer up, in services/search —
            # its repair needs the reindex coordinator, and importing that from
            # opensearch_service forms a package cycle (issue #540).
            check_and_repair_chunks_index()
    except Exception as e:
        logger.warning(f"OpenSearch startup health check failed (non-fatal): {e}", exc_info=True)

    # Sync speaker profile data from PostgreSQL to OpenSearch. A worker task, once per boot
    # window: at scale the sync takes minutes and must not hold up API health (#1337).
    try:
        from app.tasks.speakers.speaker_profile_sync_task import (
            speaker_profile_opensearch_sync_task,
        )
        from app.utils.boot_once import run_once_per_boot

        if run_once_per_boot("speaker_profile_sync_dispatch"):
            speaker_profile_opensearch_sync_task.delay()
    except Exception as e:
        logger.warning(
            f"Speaker profile sync could not be scheduled (non-fatal): {e}", exc_info=True
        )

    # Derived-cache retention (per process) and the one-time legacy reclaims (elected).
    _apply_derived_cache_policy()

    # Clear stale reindex cancel requests (locks and progress now expire on their own;
    # see _clear_stale_task_state). Still elected: a replica booting later must not
    # drop a cancel request a user made after the first replica came up.
    try:
        from app.utils.boot_once import run_once_per_boot

        if run_once_per_boot("clear_stale_task_state"):
            _clear_stale_task_state()
    except Exception as e:
        logger.warning(f"Migration state cleanup failed (non-fatal): {e}", exc_info=True)

    _start_redaction_probe()
    _start_reranker_probe()

    logger.info("Setting up MinIO and task recovery...")
    minio_task = asyncio.create_task(run_in_threadpool(_setup_minio))
    recovery_task = asyncio.create_task(_run_startup_recovery())
    search_maintenance = asyncio.create_task(_run_search_maintenance())
    availability_reconcile = asyncio.create_task(_run_availability_reconcile())
    thumbnail_migration = asyncio.create_task(_run_thumbnail_migration())
    playback_migration = asyncio.create_task(_run_playback_migration())
    neural_search_task = asyncio.create_task(_initialize_neural_search())
    embedding_migration = asyncio.create_task(_run_one_time_embedding_normalization())
    imohash_recompute_task = asyncio.create_task(_run_imohash_recompute())
    chat_source_backfill_task = asyncio.create_task(_run_chat_source_backfill())
    tag_tenant_repair = asyncio.create_task(_run_tag_tenant_repair())
    quarantine_status_repair = asyncio.create_task(_run_quarantine_status_repair())
    voiceprint_upgrade_detect = asyncio.create_task(_run_voiceprint_upgrade_detect())
    licence_import = asyncio.create_task(run_in_threadpool(_import_model_licence_acceptances))

    yield

    logger.info("Shutting down application...")

    await _drain_websockets()
    await asyncio.to_thread(audit_spool.shutdown)
    await close_playback_proxy_client()

    for task in [
        minio_task,
        recovery_task,
        search_maintenance,
        availability_reconcile,
        thumbnail_migration,
        playback_migration,
        neural_search_task,
        embedding_migration,
        imohash_recompute_task,
        chat_source_backfill_task,
        tag_tenant_repair,
        quarantine_status_repair,
        voiceprint_upgrade_detect,
        licence_import,
    ]:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def _resolve_docs_urls() -> tuple[str | None, str | None, str | None]:
    """Resolve the OpenAPI schema, Swagger UI, and ReDoc URLs.

    Swagger UI is anonymously reachable wherever it is mounted (nginx proxies
    ``/api/`` straight through), and it enumerates the whole admin/auth attack
    surface. A hardened deployment therefore publishes none of the three; set
    ``ENABLE_API_DOCS=true`` to opt back in.

    Returns:
        The three URLs, or ``(None, None, None)`` when the docs are disabled.
    """
    opted_in = env_bool("ENABLE_API_DOCS", False)
    if settings.is_hardened and not opted_in:
        return None, None, None
    return (
        f"{settings.API_PREFIX}/openapi.json",
        f"{settings.API_PREFIX}/docs",
        f"{settings.API_PREFIX}/redoc",
    )


_openapi_url, _swagger_url, _redoc_url = _resolve_docs_urls()

# Create FastAPI app with lifespan and consistent routing configuration
app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Audio transcription and analysis API",
    version=APP_VERSION,
    openapi_url=_openapi_url,
    docs_url=_swagger_url,
    redoc_url=_redoc_url,
    lifespan=lifespan,
    # Disable redirect_slashes to prevent 307 redirects that expose Docker internal hostnames
    # Routes should be defined with "" (not "/") to match paths without trailing slash
    redirect_slashes=False,
    # Increase default timeout to 1 hour for large file uploads
    default_timeout=3600,
)

# Request deadline (app/db/request_deadline.py). Added FIRST, so it is the innermost
# middleware and the deadline covers only the app's own work. Pure ASGI: no child task.
app.add_middleware(RequestDeadlineMiddleware)

# Upload size limits enforced while the body streams (issue #999). Added BEFORE CORS so
# it runs INSIDE it (see the ordering note at ObservabilityMiddleware): its early 413
# still carries the CORS headers a browser needs to read the error.
app.add_middleware(UploadBodyLimitMiddleware)

# App-wide request-body ceiling. FastAPI reads a JSON/form body before any dependency
# (authentication included) runs, so this is what stops an anonymous caller making the
# process buffer an arbitrarily large body. FastAPI's own build_middleware_stack does not
# honour Starlette's `max_body_size` constructor argument, hence the explicit middleware.
# Added AFTER the upload limit so it runs OUTSIDE it: the upload middleware's nested
# limit then raises this one for the two file-carrying routes.
app.add_middleware(RequestBodyLimitMiddleware, max_body_size=settings.MAX_REQUEST_BODY_BYTES)

# Public read-only demo (issue #628): a pass-through unless DEMO_MODE is on, then every write
# and every WebSocket is refused before routing. Added AFTER the upload limit so it runs
# OUTSIDE it (a refused upload never reads its body) and before CORS so it runs inside it
# (the 403 still carries CORS headers).
app.add_middleware(DemoReadOnlyMiddleware)

# Set up CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "Accept",
        "Accept-Language",
        "X-Request-ID",
        "X-CSRF-Token",
    ],
    # Defence in depth (issue #788): the SPA is same-origin in dev (Vite proxy)
    # and prod (nginx), so a browser can already read these response headers
    # without this — but exposing them removes a trap for any future
    # split-host or third-party client that isn't.
    expose_headers=["Retry-After", "X-RateLimit-Limit", "Content-Disposition"],
)

# Mark every API response as non-indexable (issue #668). Response-header-only,
# so its position relative to the other middleware below is not load-bearing.
app.add_middleware(RobotsHeaderMiddleware)

# Add Audit Middleware for request ID tracking (FedRAMP AU-2/AU-3)
app.add_middleware(AuditMiddleware)

# CSRF protection for cookie-based authentication (C2 security hardening)
app.add_middleware(CSRFMiddleware)

# Public demo only (#628): slowapi applies the limiter's default (per-client-IP) limit to
# every undecorated route through this middleware; decorated routes keep their own.
if settings.DEMO_MODE:
    app.add_middleware(SlowAPIASGIMiddleware)

# Observability MUST be the LAST add_middleware call so it runs OUTERMOST.
# Starlette semantics (verified 0.48.0): add_middleware does
# `user_middleware.insert(0, ...)` and the stack is built over `reversed(...)`,
# so the LAST-added middleware is the OUTERMOST — NOT the add-call order. The
# resulting runtime order is: Observability -> CSRF -> Audit -> CORS -> router.
# That lets us record CSRF 403 rejections plus every routed request, and read
# request.state.{request_id,user_id,client_ip} (set by inner layers during
# call_next on the shared scope) after call_next returns. Do NOT "fix" the
# order by reordering these calls.
app.add_middleware(ObservabilityMiddleware)

# Tracing (off unless TRACING_ENABLED): the server span wraps the whole stack, so it goes last.
if setup_tracing("opentranscribe-backend"):
    instrument_app(app)


# Global handler for the application exception hierarchy.
# Maps domain-specific exceptions to appropriate HTTP status codes so that
# any ``OpenTranscribeError`` raised in endpoint code is automatically
# serialised as a structured JSON response.
#
# Deliberately `async def` even though it never awaits, which is the one shape the
# issue #320 sweep leaves alone: the body is a dict lookup and a JSONResponse
# construction, with no I/O to block the loop. Starlette does accept a plain `def`
# handler, but it dispatches one through `run_in_threadpool`, so declaring it `def`
# would buy a thread hop on every error response and free nothing.
@app.exception_handler(OpenTranscribeError)
async def handle_app_error(request: Request, exc: OpenTranscribeError) -> JSONResponse:
    """Answer an application error with its mapped status and body."""
    status_map = {
        StorageError: 503,
        SearchIndexError: 503,
        LLMServiceError: 502,
        EmailDeliveryError: 503,
        ASRConfigurationError: 503,
    }
    # Walk the MRO so a subclass (speaker_cleanup's SearchIndexError) keeps its family's code.
    status = next((status_map[c] for c in type(exc).__mro__ if c in status_map), 500)
    return JSONResponse(
        status_code=status,
        content={"detail": exc.message},
    )


# A DomainError is a deliberate refusal raised below the API layer. Delegating to FastAPI's own
# HTTPException handler makes status, body bytes, headers and the body-less-status branch those of
# the HTTPException it replaces, by construction. Starlette picks the handler by walking the MRO,
# so this beats handle_app_error above for every DomainError subclass.
@app.exception_handler(DomainError)
async def handle_domain_error(request: Request, exc: DomainError) -> Response:
    """Answer a domain error through the standard HTTP exception handler."""
    return await http_exception_handler(
        request, HTTPException(status_code=exc.status_code, detail=exc.detail, headers=exc.headers)
    )


# Database overload (pool timeout, statement timeout, request deadline): 503 + Retry-After,
# one log line, no traceback (api/overload_response). A 5xx HTTPException raised from one is
# answered the same way; every other HTTPException goes to FastAPI's own handler.
for _overload_class in OVERLOAD_EXCEPTION_CLASSES:
    app.add_exception_handler(_overload_class, handle_db_overload)
app.add_exception_handler(StarletteHTTPException, handle_http_exception)


# A stored secret that cannot be decrypted (rotated key, tampered value) is a state the
# user fixes by re-entering it: a stable code, never the exception text.
@app.exception_handler(SecretDecryptionError)
async def handle_secret_decryption_error(
    request: Request, exc: SecretDecryptionError
) -> JSONResponse:
    """Answer a secret that cannot be decrypted with a server error body."""
    return JSONResponse(
        status_code=409,
        content={
            "detail": "A stored secret cannot be decrypted. Re-enter it.",
            "code": STORED_VALUE_UNREADABLE_CODE,
        },
    )


# A HoldRefusedError no route translated (legal-hold freeze backstop): 409 FILE_UNDER_LEGAL_HOLD.
app.add_exception_handler(HoldRefusedError, hold_refused_handler)


# A keyset cursor this server did not mint, or minted for another sort (app/db/keyset.py): the
# client sent a bad parameter, so 422 with a stable code, never a 500. The body matches the
# routes that map it themselves (privacy_consent._cursor).
@app.exception_handler(InvalidCursorError)
async def handle_invalid_cursor(request: Request, exc: InvalidCursorError) -> JSONResponse:
    """Answer a foreign or malformed keyset cursor with 422 ``invalid_cursor``."""
    return JSONResponse(status_code=422, content={"detail": {"code": "invalid_cursor"}})


# FastAPI's default 422, with any echoed credential removed from the body (api/validation_errors).
app.add_exception_handler(RequestValidationError, validation_error_handler)

# Include the API router
app.include_router(api_router, prefix=settings.API_PREFIX)

# Set up rate limiting
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)


# Prometheus scrape endpoint, mounted at ROOT (no API_PREFIX) next to /health.
# Unauthenticated by design — nginx denies it and the host port is LAN-only.

app.include_router(metrics_router)

# Liveness / readiness probes, also at ROOT.
app.include_router(health_router)

# Alertmanager webhook, also at ROOT: bearer-authenticated, nginx denies /internal/.
app.include_router(alertmanager_webhook_router)

# SCIM 2.0 provisioning, mounted at ROOT rather than under API_PREFIX: RFC 7644 §3.1
# fixes the base path, and every IdP connector appends "/Users" to whatever base URL
# it is given. Its errors must be SCIM Error resources, not FastAPI's {"detail": ...},
# or an administrator reading their connector log sees an opaque status code.

app.include_router(scim_router)
app.add_exception_handler(SCIMError, scim_error_handler)


# Static files are served by nginx in production, not by FastAPI
# Removed conflicting static file mounting to prevent nginx conflicts

# Run the application if executed directly
if __name__ == "__main__":
    import uvicorn

    # Binding to 0.0.0.0 is required for Docker containers
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)  # noqa: S104 - dev-only __main__ runner inside the container  # nosec B104 - dev-only __main__ runner inside the container
