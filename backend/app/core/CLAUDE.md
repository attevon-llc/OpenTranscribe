# backend/app/core — config, constants, Celery, cross-cutting singletons

## Purpose

Process-level infrastructure every other package imports: settings, constants, the Celery app,
security primitives, Prometheus collectors and the cloud-edition seams. Nothing here may import
`app.api` or `app.services` at module scope.

## Key files

- `config.py`: pydantic-settings `Settings`; the module-level `settings` singleton is the only
  supported import. `extra="ignore"`, so a typo'd compose env var is silently dropped. `Settings` is
  assembled from field-group mixins in `core/settings/` (`settings_security.py`, `settings_storage.py`,
  `settings_search.py`, `settings_identity.py`, `settings_providers.py`, `settings_capacity.py`, ...).
  Put a new field in the mixin of its concern; a validator lives in the class declaring every field it
  names, so the cross-mixin pool/batch floor validator and `validate_auth_settings` stay in
  `config.py`. `tests/unit/core/test_settings_split_characterization.py` pins fields, defaults, validators.
- **Gate every security control on `settings.is_hardened`, never on
  `ENVIRONMENT in ("production", "prod")`.** `ENVIRONMENT` defaults to `production`; only the closed
  `RELAXED_ENVIRONMENTS` set (`development`/`dev`/`testing`/`test`/`local`) relaxes anything, so an
  unset or misspelled value fails closed. The old form failed **open** and was dead code in every
  deployment until #284 A0.3. Dev declares itself via the `x-dev-environment` anchor in
  `deploy/compose/dev/docker-compose.dev.yml`. `ALLOW_INSECURE_COOKIES` (default `false`) is the one
  narrow opt-out from the `Secure` cookie half, for a hardened deployment on plain HTTP over a LAN IP
  (otherwise login answers 200 and the next request 401s); read in `app/api/cookies.py`. Never the
  right fix for self-signed HTTPS or a real reverse proxy.
- `constants/` (a package, one module per domain): magic numbers and the `DEFAULT_*` values backing
  DB-stored settings. **Check here before adding a `.env` var.** Elsewhere: `queues.py`
  (`CeleryQueues`, the **single source of truth for queue names**, priority classes,
  `gpu_preferred_queue`), `scratch_paths.py`, `languages.py`, `embedding_models.py`, `chat_defaults.py`,
  `llm_defaults.py`, `redaction_defaults.py`.
- `llm_providers.py`: **the LLM provider registry**, one `ProviderSpec` per `LLMProvider` holding
  every static fact a seam reads (endpoint, auth scheme, wire dialect, discovery, health style, env
  prefix, quirks). **Never** add an `if provider == ...` elsewhere
  (`tests/unit/core/test_no_provider_branches_outside_registry.py`). Locality is NOT a field
  (`redaction.llm_guard.is_local_provider` is the authority). Env-reading runtime functions live with
  their module; import from the home, never via `constants`. See `services/llm/llm-features.md`.
- `prompt_content_types.py`, `prompt_seeds.py`, `note_template_prompts.py`: the one definition of the
  legal `SummaryPrompt.content_type` values and the seeded system prompts. Add a type or seed there,
  never as another literal set; detail in `services/summaries/note-templates.md`.
- `celery.py` (`celery_app`), `celery_routing.py`, `celery_beat.py`, `celery_worker_lifecycle.py`.
  ⚠️ `init_worker_process` runs in every forked child against a kill timer: no network, locks or
  model loads (a slow step is a fork/kill loop, #631). Redis socket timeouts and keepalive keep a
  worker alive through a silent broker drop (#1144; keep `retry_on_timeout` False). Detail:
  `backend/app/core/notes/celery-and-queues.md`.
- `enums.py`: centralized enums (`FileStatus`, `TranscriptionStage`, `ReasoningOffSwitch`), imported
  from here to break import cycles. `FileStatus` is `(str, enum.Enum)`, deliberately **not**
  `StrEnum` (`str(FileStatus.X) == "FileStatus.X"` is pinned by tests).
- **`LLM_REASONING_*` in `llm_defaults.py` are a probe's INSTRUMENT SETTINGS, not tunables.** Changing
  one redefines "the off-switch works"; change it with the measurement that justifies it. The result
  is a `SystemSettings` row, written only by the probe (`app/services/CLAUDE.md`).
- `validation_errors.py`: `main.py`'s 422 handler drops each error's `input` for a sensitive field
  (`SENSITIVE_FIELDS`: `api_key`, `aws_*`). A new write-only credential field belongs in that set.
- `exceptions.py`: `OpenTranscribeError` hierarchy, handled in `main.py`. **Below `app/api`, raise a
  `DomainError` subclass, never `fastapi.HTTPException`**; any `except HTTPException` must also catch
  `DomainError` (a guard test enforces it). Endpoints keep raising `HTTPException`.
- `task_cancellation.py` / `worker_shutdown.py`: cooperative stand-down; per-run cancel and
  process-wide shutdown are different shapes, never merge them (notes file above).
- `redis.py`: `get_redis()` is the process-wide sync Redis (db 0) singleton; don't call
  `redis.from_url` directly. Code serving a request uses `get_request_redis()` (bounded socket
  timeouts, so a hung Redis fails open in seconds). `tests/unit/tooling/test_request_path_redis_is_bounded.py`
  fails on any `get_redis` under the request paths it lists; justified exceptions go in its `ALLOWED`.
- `capabilities.py`: `require_capability()`, `set_capability_resolver()`. ⚠️ A resolver's result fails
  closed (only explicit `True` grants); a `require_capability(..., platform_admin_bypass=False)` gate
  needs its key in `NO_PLATFORM_BYPASS`. `locked_settings.py` enforces deployment-locked settings at
  use. Detail: `backend/app/core/notes/assert-inert-and-capabilities.md`.
- The in-process TTL cache over `SystemSettings` reads (30 s) is `services/system/settings_cache.py`:
  it reads the table, so it sits in the service layer.
- `opensearch_auth.py`: `opensearch_connection_kwargs()` is the single builder for every
  `OpenSearch(...)` client. `sigv4` forces `RequestsHttpConnection` (otherwise requests go out
  unsigned, a blanket 403). Don't build a client inline.
- `security.py`: password hashing (FIPS-aware PBKDF2), JWT algorithm selection. Verifier is
  `auth/token_verify.py`; access tokens are minted by `auth/direct_auth.create_access_token`.
  `auth/auth_settings.py` (app/auth): `get_auth_settings(db)` resolves **DB > .env > coded default**; resolve it
  **once per request** and pass it down (a handler that enforces from it but audits from
  `settings.*` documents a policy nobody applied). Its `proxy_*` properties back trusted-header auth;
  the `PROXY_*` `.env` fallbacks exist so `main.py`'s boot guard sees them before a DB session.
  `auth/process_auth_settings.py` is the same rule for session-less enforcement points (30 s TTL,
  primed after commit by `AuthConfigService.set_config`); prefer `get_auth_settings(db)`.
- `env.py`: the one reader for env-driven knobs (`env_int/env_float/env_bool/env_str`, `env_raw`,
  `env_publish`); a malformed value warns and uses the default.
  `scripts/guards/check_raw_env.py` holds raw `os.environ`/`os.getenv` reads in `backend/app` at 0.
- `legacy_auth_env.py`: **input adapter, not a second implementation.** Translates `KEYCLOAK_*` onto
  `OIDC_*` before `Settings` is built; legacy wins when both are set; no removal planned. One of two
  files allowed to name the retired provider (`tests/unit/auth/test_oidc_naming_invariant.py`).
- `request_context.py`: **the** per-request correlation `ContextVar` (two same-named vars once made
  every audit event fall back to a random id). Stdlib-only.
- `metrics.py`, `db_metrics.py`, `celery_metrics.py`, `backup_metrics.py`, `route_template.py`,
  `metrics_multiprocess.py`: Prometheus collectors and the bounded route-label resolver.
- `inert.py`, `inert_reach.py`: assert-inert (#898), the public demo's acceptance test; a beat entry
  must be classified in `celery_beat.BEAT_ENTRY_EFFECT`. Notes file above.
- `tenancy.py` (`UNSCOPED`, `OrgScope`; stdlib-only), `tenant_limits.py` (per-org limit hooks).
- `broker_orphans.py`: orphan-reaper plumbing (the sweep is `services/transcription/orphan_reaper.py`);
  never act on an `unacked` entry without its three checks and never lower
  `CELERY_VISIBILITY_TIMEOUT` to speed recovery. `task_liveness.py`, `task_replay.py`: every user-triggered or `download.*` task must be classified
  (`tests/unit/jobs/test_lost_task_replay.py`). Notes file above.

## Rules

- Queue names always come from `CeleryQueues`; `task_create_missing_queues=False` turns a typo into a
  dispatch-time error.
- Prometheus labels stay bounded: never `user_id`, raw paths or SQL text; use
  `route_template.route_label`.
- Cloud behavior is injected through registry hooks, never `if edition == "cloud"` in feature code.
- `celery_metrics.queue_snapshot()` is the SINGLE source for `/metrics` and `/api/system/stats`;
  a bare `LLEN <queue>` undercounts (kombu shards priority queues).
- **Cache only where invalidation is provable**, and never across requests a value downstream of
  redaction config, quarantine/takedown state or share scope (#920). Every cross-request cache states
  its invalidation signal, why it is complete and where in the write path it fires. Full rule and the
  existing caches: `backend/app/core/notes/caching-rule.md`.
- Settings that stay environment-only (search fusion, Whisper, YouTube transport, GPU placement,
  FIPS): do not add UI fields for them without a new decision
  (`backend/app/core/notes/assert-inert-and-capabilities.md`).

## Traps

- **Import-linter forbids `app.*` from importing `cloud` or the managed edition's vendor packages.**
  The list is the contract in `backend/pyproject.toml [tool.importlinter]` (hook runs `lint-imports`
  from `backend/`). Don't restate vendor names here: CI's seam guard greps `backend/app` and
  `frontend/src` for them, **including in docs** (it took master red at `2a71fb1`).
- `SETTINGS_CACHE_TTL` staleness is **cross-process by design**: instant in the API process, up to
  30 s stale in Celery workers. The cache bypasses entirely when `TESTING=true`.
- The API runs `UVICORN_WORKERS` processes (default 2); every per-process number (pool, concurrency
  limit, threadpool, WebSocket cap, settings cache) is multiplied by it. Connection budget is pinned
  by `test_db_connection_budget.py`.

## Checks

`tests/unit/core/test_settings_split_characterization.py`, `test_no_provider_branches_outside_registry.py`,
`test_request_path_redis_is_bounded.py`, `test_oidc_naming_invariant.py`, `test_lost_task_replay.py`,
`test_inert_checker.py`, `test_gauge_multiprocess_modes.py`; `lint-imports`.
