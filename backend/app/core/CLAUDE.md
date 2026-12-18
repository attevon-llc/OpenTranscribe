# backend/app/core — config, constants, Celery, cross-cutting singletons

## Purpose

Process-level infrastructure that every other package imports: settings, constants, the Celery
app, security primitives, Prometheus collectors, and the cloud-edition seams. Nothing here
should import `app.api` or `app.services` at module scope.

## Key files

- `config.py` — pydantic-settings `Settings`; the module-level `settings` singleton is the only
  supported import. `extra="ignore"`, so an undeclared/typo'd compose env var is silently
  dropped rather than crashing startup. `Settings` is assembled from field-group mixins
  (`settings_security/storage/search/identity/providers/capacity/...`, plain `BaseSettings`
  subclasses). Put a new field in the mixin of its concern; a validator must live in the class
  that declares every field it names (pydantic checks that at class creation), so the
  cross-mixin pool/batch floor validator and the `validate_auth_settings` model validator stay in
  `config.py`. `tests/unit/test_settings_split_characterization.py` pins the field set, defaults
  and validators.
  **Gate every security control on `settings.is_hardened`, never on
  `ENVIRONMENT in ("production", "prod")`.** `ENVIRONMENT` defaults to `production` and only the
  closed `RELAXED_ENVIRONMENTS` set (`development`/`dev`/`testing`/`test`/`local`) relaxes
  anything, so an unset, empty, or misspelled value fails closed. The old form fails **open**,
  and because nothing passed `ENVIRONMENT` into the containers it was never true in any
  deployment — the default-secret refusal, `DEBUG` enforcement, Redis-password requirement, and
  cookie `Secure` flag were all dead code until #284 A0.3. Dev declares itself via the
  `x-dev-environment` anchor in `deploy/compose/dev/docker-compose.dev.yml`, which prod never loads.
  **`ALLOW_INSECURE_COOKIES` (default `false`) is the one narrow, explicit opt-out from the
  `Secure` half of that** — for a hardened deployment reached over plain HTTP with no
  TLS-terminating reverse proxy in front (a homelab/small-business LAN IP, e.g.
  `http://10.10.10.20:5173`). A browser silently drops a `Secure` cookie sent over plain HTTP to
  anything other than `localhost`/`127.0.0.1`, so without this a LAN-IP login answers 200 with a
  valid `access_token`, the browser never stores the cookie, and the very next request 401s —
  indistinguishable from a wrong password. It relaxes only that one cookie attribute; every other
  hardened-mode control (secrets, rate limits, lockout, `DEBUG`) is unaffected, and it is a no-op
  on an already-relaxed (dev/testing) deployment. Read in `app/api/cookies.py`, not here — see
  its CLAUDE.md. Self-signed HTTPS, a real reverse proxy, and cloud/EC2 deployments all already
  work under the default (`Secure` only requires the `https:` scheme, not a browser-trusted CA),
  so this flag is never the right fix for those; a plain-HTTP LAN is the only legitimate case.
- `constants.py` — magic numbers and the `DEFAULT_*` values backing DB-stored settings (upload,
  watch sources, backup, directory sync, VAD/diarization, support access). **Check here, and in
  the domain modules below, before adding a `.env` var.** Domain groups split out by concern:
  `queues.py` (`CeleryQueues` — **single source of truth for queue names** — the priority
  classes, `gpu_preferred_queue`/`gpu_split_enabled`, cloud-ASR retry),
  `scratch_paths.py` (pipeline scratch + engine shared-volume resolution), `languages.py`,
  `embedding_models.py` (`OPENSEARCH_EMBEDDING_MODELS` tiers, `get_speaker_index*`),
  `chat_defaults.py`, `llm_defaults.py` (incl. `LLM_REASONING_*`, Bedrock), `redaction_defaults.py`.
- `llm_providers.py` — **the LLM provider registry** (v0.10.0, plan §4): one `ProviderSpec` per
  `LLMProvider` member holding every static fact a seam reads (endpoint/URL builder, auth scheme,
  credential kind, wire dialect, `stream_options`, discovery, health/connection-test style, env
  prefix, payload quirks, catalog copy). Lives in `core` because `schemas` and `models` read it.
  **Never** add an `if provider == ...` anywhere else: `tests/unit/test_no_provider_branches_outside_registry.py`
  fails on it. Locality is NOT a field (`redaction.llm_guard.is_local_provider` is the authority).
  `OptionField`/`validate_options`/`effective_base_url` hold a provider's non-secret settings (Vertex
  project, region) and derive its endpoint from them; `rejected_params`, `listed_model_prefix` and
  `AuthScheme.GCP_ADC` are the other L-PROV additions (see `services/notes/llm-features.md`).
  The env-reading runtime functions live with their module; import from the home, never via
  `constants`.
- `prompt_content_types.py`, `prompt_seeds.py`, `note_template_prompts.py` — note templates (#562): the one definition of the legal `SummaryPrompt.content_type` values (`SELECTABLE_` / `INTERNAL_` / `ALLOWED_CONTENT_TYPES`), the registry of system prompts `initial_data` seeds (`SYSTEM_PROMPT_SEEDS`), and the four curated template texts. Add a type or a seed there, never as another literal set; detail in `services/notes/note-templates.md`.
- `celery.py` — `celery_app` and its config; queues/routes in `celery_routing.py`, beat in `celery_beat.py`, fork-init/preload hooks in `celery_worker_lifecycle.py`. Patches
  `torch.load(weights_only=False)` *before* any ML import; the whole ML block is skipped when
  `SKIP_CELERY=true` (test startup, **and** `scripts/celery_pool_healthcheck.py`, which is a
  CLI client that never runs a task — measured 7.3 s -> 2.8 s per probe).
  ⚠️ **`init_worker_process` (`celery_worker_lifecycle.py`) runs inside every forked prefork child, against a kill timer.**
  `worker_process_init` fires from `billiard.pool.Worker.after_fork()`, which runs *before*
  `on_loop_start()` puts `WORKER_UP`; the parent SIGKILLs any child that misses
  `worker_proc_alive_timeout` and forks a replacement, which runs the same code. So a slow
  step there is not a slow start, it is a self-sustaining fork/kill loop that accepts **zero**
  tasks and recovers only when the slowness does (69,231 kills over 10 h 46 m, issue #631 —
  the cause was `huggingface_hub.login()`, whose `whoami()` goes out through `requests` with no
  `timeout=`). No network, no locks, no model loads in that function; it does not authenticate to
  the Hub at all (no Hugging Face token exists any more). `worker_proc_alive_timeout` (`CELERY_PROC_ALIVE_TIMEOUT`, default 30 s) is
  defence in depth over celery's bare 4.0 s, not the fix.
  ⚠️ **That kill timer covers respawns only, so the absence of `Timed out waiting for UP
  message` in a worker's logs proves nothing.** It is armed from `on_process_up` via
  `hub.call_later`, so the initial pool population predates it and a hub blocked in a long
  callback cannot fire it. `preload_models` runs on `worker_ready` in that same MainProcess
  main thread, so any call added there must be bounded (`hf_hub_offline.load_with_timeout`
  for a Hub load): an unbounded one freezes the loop for however long that fault takes, and the
  storm detection goes down with it. It loads no model today (the CPU Whisper warm-up went with
  the Python CPU path; transcription runs in `ot-engine`). Read `init_worker_process`'s `fork
  init started`/`finished` pairs when the `asynpool` line is missing — those come from the
  child.
  ⚠️ **Redis socket settings are what let a worker survive a SILENT broker drop (issue #1144).**
  kombu passes `socket_keepalive=None`, which turns redis-py's keepalive OFF, and on a
  connection error `Channel.close()` drains the in-flight BRPOP with a blocking `recv()` — with
  no `socket_timeout` that wedged the MainProcess loop forever (alive, Ready, consuming
  nothing). `broker_transport_options` therefore sets keepalive (+ TCP_USER_TIMEOUT) and a
  finite `socket_timeout` (`CELERY_REDIS_SOCKET_TIMEOUT`, 30 s — must stay well above kombu's
  1 s BRPOP wait). Keep the broker's `retry_on_timeout` **False**: its one redis-py retry
  reconnects a dead pubsub socket and re-issues `parse_response(block=True)`, which reads with
  `timeout=None` by design and re-wedges the loop (reproduced with py-spy).
- `enums.py` — centralized enums (`FileStatus`), imported from here instead of model modules to
  break import cycles. `TranscriptionStage` is the wire vocabulary of
  `transcription_status.stage`, shared by the engine and the task layer (see
  `app/tasks/CLAUDE.md`). `ReasoningOffSwitch` lives here rather than beside its probe because
  three layers read it (the service that measures it, the Pydantic response that carries it,
  and the chat path that gates on it).
- **`LLM_REASONING_*` in `llm_defaults.py` are a probe's INSTRUMENT SETTINGS, not tunables** —
  prompt, temperature 0, token ceiling, the 10% suppression tolerance and the 32-character
  floor. Changing one re-defines what "the off-switch works" means, so change it with the
  measurement that justifies the new value. The *result* is not here at all: it is a
  `SystemSettings` row keyed by a (provider, base_url, model) fingerprint, written only by
  the probe. Full rationale: `app/services/CLAUDE.md`.
- `validation_errors.py` — `main.py`'s 422 handler: FastAPI's default body with each error's `input`
  dropped when it concerns a sensitive field (`SENSITIVE_FIELDS`: `api_key`, `aws_*`) or is a body
  containing one. The default echoes the failing value, i.e. a submitted secret. A new write-only
  credential field belongs in that set.
- `exceptions.py` — the `OpenTranscribeError` hierarchy, handled globally in `main.py`.
  **Rule:** below `app/api`, raise a `DomainError` subclass, never `fastapi.HTTPException`. Any
  `except HTTPException` must also catch `DomainError` (`except (HTTPException, DomainError)`); the
  `main.py` handler renders both identically (status, detail, headers), and a guard test enforces the catch.
  **Service-layer only** — endpoints keep raising `HTTPException` (see its docstring).
- `task_cancellation.py` — the **per-run** cooperative stand-down (#823), and
  `worker_shutdown.py`'s **process-wide** one (#809). `stand_down_if_requested(where)` is the
  single checkpoint every GPU stage boundary calls; it answers both triggers, cancel first.
  The two signals are deliberately different shapes and must not be merged: a shutdown is one
  `threading.Event` meaning "this worker is going away", a cancel is a Redis key naming ONE run
  (`transcription_cancel:{task_id}`) resolved through a per-thread `ContextVar` scope, so
  cancelling one file cannot stand down a sibling on the same `--pool=threads` worker. The
  read fails **open** (an unreachable Redis is not a cancellation); the write reports failure
  so the caller can stop claiming a stop it never armed. Outcomes differ too — see
  `app/tasks/CLAUDE.md`. Stdlib-plus-lazy-Redis, so it stays importable on a CPU-only worker.
- `redis.py` — `get_redis()`, the process-wide **sync Redis (db 0) singleton**. Don't call
  `redis.from_url` directly; the documented exceptions (auth rate-limit/lockout, cache db 1,
  async clients) are listed in its docstring. Code that runs while serving a request uses
  `get_request_redis()` instead: same db, but with `REDIS_REQUEST_*_TIMEOUT_SECONDS` socket
  bounds, so a hung Redis fails the call open in seconds rather than holding a thread forever.
  `tests/unit/test_request_path_redis_is_bounded.py` fails on any `get_redis` under `app/api`,
  `app/auth`, `app/services` or the request-reached core/utils modules it lists; a justified
  exception (a blocking read) goes in its `ALLOWED` table with the reason.
- `capabilities.py` — server-driven feature gating; `require_capability()` dependency,
  `set_capability_resolver()` for the cloud edition, plus the audience taxonomy.
  ⚠️ A registered resolver's result **fails closed** (#868, `CLOUD_SEAM_VERSION` 6): only an
  explicit `True` grants. Omitted keys, non-bool values, `None`, or a raising resolver all deny —
  they no longer inherit the (mostly `True`) community defaults. Test doubles that override one
  key must spread `{**COMMUNITY_CAPABILITIES, key: value}`.
  Deployment-locked user settings (#1109) go through `locked_settings.py`
  (`effective_whisper_model`, `locked_transcription_fields`): enforce them wherever the value is
  USED (endpoint and task), with no platform-admin bypass. Task-time reads pass no request, so
  those keys must resolve per deployment, not per tier.
  **Viewer overlay (#1274, `CLOUD_SEAM_VERSION` 10).** `GET /system/capabilities` resolves the caller
  optionally and returns `get_capabilities_for_viewer(request, user)`: for platform staff
  (`is_platform_staff` = active `is_superuser`, the same predicate `require_capability`'s bypass now
  uses) every key in `PLATFORM_OVERLAY_KEYS` (platform audience minus `NO_PLATFORM_BYPASS`) reads
  `True` whatever the resolver said, including when it raised. Tenants, plain admins and anonymous
  callers get the resolver's answer untouched, and user/team/org-admin keys are never overlaid. The
  overlay is core's, so resolvers do not re-implement it. **Adding a
  `require_capability(key, platform_admin_bypass=False)` gate (or a deployment-locked key enforced
  elsewhere) means declaring the key in `NO_PLATFORM_BYPASS`**; `require_capability` raises
  `ValueError` at import otherwise. The response is `private, no-store` with `Vary: Cookie,
  Authorization`, since the body is per viewer. A resolver must still handle `request=None`
  (task-time reads) and an anonymous request.
- `settings_cache.py` — in-process TTL cache in front of `SystemSettings` reads.
- `opensearch_auth.py` — `opensearch_connection_kwargs()`, the single builder for every
  `OpenSearch(...)` client (search plane ×2, audit writer + reader, admin audit export).
  `OPENSEARCH_AUTH=basic` (default) reproduces the previous inline kwargs exactly;
  `sigv4` signs with the AWS credential chain for a managed domain and **forces
  `RequestsHttpConnection`** — `AWSV4SignerAuth` is a `requests` AuthBase, so under
  opensearch-py's default urllib3 transport it is silently ignored and every request
  goes out unsigned (a blanket 403). Don't build a client inline again.
- `security.py` — password hashing (FIPS-aware PBKDF2 iteration counts), JWT algorithm
  selection (`accepted_algorithms`, `signing_algorithm`); the WebSocket/SAML verifier `verify_token` is `auth/token_verify.py`. Access tokens are minted by `auth/direct_auth.create_access_token`. `auth/auth_settings.py` layers DB config over `.env` for auth —
  `get_auth_settings(db)` returns a `DynamicAuthSettings` that resolves **DB > .env > coded
  default**. Resolve it **once per request** and pass it down: a handler that resolves it for
  enforcement but reads `settings.*` for the audit record documents a policy nobody applied.
- `auth/process_auth_settings.py` (in app/auth, beside `AuthConfigService`) — `get_process_auth_settings()`, the same `DynamicAuthSettings`
  rule for enforcement points that hold no session (lockout, password policy, PKI revocation,
  MFA). Process-wide cache, 30 s TTL (infinite under `TESTING`), primed after commit by
  `AuthConfigService.set_config` and cleared per test by the autouse
  `_clear_process_auth_cache` fixture. Prefer `get_auth_settings(db)` whenever a session exists.
- `auth/auth_settings.py`'s `proxy_*` properties are the layered readers for trusted-header auth;
  the `.env` fallbacks (`PROXY_*` in `config.py`) exist mainly so `main.py`'s fail-closed
  boot guard can see `PROXY_ENABLED`/`PROXY_TRUSTED_PROXIES` before a DB session exists.
- `env.py` — the one reader for env-driven tuning knobs (`env_int/env_float/env_bool/env_str`,
  `env_raw` for unstripped values, `env_publish` for the sanctioned write that hands a value to a
  library or child process). A malformed value warns and uses the default (never aborts startup).
  `scripts/guards/check_raw_env.py` holds raw `os.environ`/`os.getenv` reads in `backend/app` at 0.
- `legacy_auth_env.py` — **input adapter, not a second implementation.** It translates the
  historical `KEYCLOAK_*` environment names onto the canonical `OIDC_*` ones *before* `Settings`
  is built, so nothing downstream (including `auth_config_keys.ENV_TO_CONFIG_MAPPING`) ever
  sees the old spelling. The legacy name **wins** when both are set. No removal is planned —
  renaming a user-owned `.env` is not something this project gets to do — but
  `deprecated_oidc_env_names()` drives one startup log line. This is one of only two files under
  `backend/app/` allowed to name the retired provider; `tests/unit/test_oidc_naming_invariant.py`
  fails the build otherwise.
- `request_context.py` — **the** per-request correlation `ContextVar`, in one place. There were
  two objects both *named* `"request_id"` (`middleware/audit.py` set one, `auth/audit.py` read
  the other); a `ContextVar`'s display name is documentation, not identity, so every audit event
  fell back to a fresh random id and a multi-event flow could not be reconstructed. Stdlib-only,
  so `middleware`, `auth`, `core` and the Celery hooks can all import it without a cycle.
- `metrics.py`, `db_metrics.py`, `celery_metrics.py`, `backup_metrics.py`, `route_template.py` —
  Prometheus collectors on the default registry, plus the bounded route-label resolver.
- `inert.py` + `inert_reach.py` (+ `app/api/inert_routes.py`, the Starlette-aware half, kept
  in the HTTP layer by `guard-api-boundary`) — **assert-inert** (#898): proves a visit cannot
  start background work, the public demo's acceptance test (#628, exit criterion E1). Three parts,
  and a verdict of `INERT` (exit 0), `NOT INERT` (1) or **`NOT MEASURED` (3)**:
  1. **Publish counter.** The one `before_task_publish` receiver in `celery.py` calls
     `inert.record_task_published(sender)` *before* the queue-wait stamp, incrementing
     `celery_tasks_published_total{task}`. `PublishWindow` diffs it around a crawl, after
     sending a self-test publish (`task="opentranscribe.inert.probe"`) through the same
     signal. If the count does not move the result is `NOT MEASURED`, never a zero: Celery's
     `Signal.send` swallows receiver exceptions, so a broken counter is otherwise silent. The
     counter is per process: the API process counts what requests published.
  2. **Route model** (`api/inert_routes.model_routes`). Branches on the Starlette route type:
     `Route` (has methods), `WebSocketRoute` (reported as `WEBSOCKET`, `bypasses_http_middleware=True`:
     `BaseHTTPMiddleware` passes non-`http` scopes straight through, so a demo guard written
     as HTTP middleware cannot cover `/api/ws`), `Mount` (recursed), anything else fails
     closed as `unmodelled`. Per route it walks the endpoint and its dependency tree through
     `app.*` code by AST (module globals, in-function imports, `self.`) to a
     `.delay`/`.apply_async`/`send_task` or a `BackgroundTasks.add_task` (in-process, so the
     runtime counter cannot see it), and prints the chain with `file:line`.
     It is **flow-insensitive and a lower bound**: an `if DEMO_MODE: return` guard does not
     clear a route, and a call through a local variable is not followed. The runtime counter
     is the proof; the model names what a crawl must hit.
  3. **Beat plane.** `celery_beat.BEAT_ENTRY_EFFECT` classifies every entry as `read-only`,
     `mutating` or `ingest` (a separate table because `celery.beat.ScheduleEntry(**entry)`
     rejects unknown keys). Adding a beat entry means classifying it here.
  Gate: `tests/unit/test_inert_checker.py` + `test_beat_entry_effects.py`.
  `GET_ROUTES_THAT_ENQUEUE` there is a **ratchet**: a new safe-method route that reaches a
  publish fails it; a route made inert leaves the fixture in the same change. On a deployment:
  `python -m app.scripts.assert_inert [--json]` inside the backend container (`app.core` may not
  import `app.main`, so the entry point lives in `app/scripts/`). NOT MEASURED (exit 3) also covers
  fewer than `MIN_ROUTES_MODELLED` routes and any unresolved import; MUTATING/INGEST beat entries
  fail unless `probe_demo_publish_refusal()` proves `DEMO_MODE` refuses publishes.
  `scripts/ops/demo/demo-reset.sh` gates on the exit code.
- `tenancy.py` — `UNSCOPED` sentinel + `OrgScope`; stdlib-only so any layer can import it.
  `tenant_limits.py` — per-org limit resolver hooks (community no-op).

## Conventions / patterns

- Queue names always come from `CeleryQueues`; `task_create_missing_queues=False` turns a typo
  into a dispatch-time error instead of a silent phantom queue.
- Prometheus labels must stay bounded — never `user_id`, raw request paths, or SQL text. Route
  labels use the post-routing **template** via `route_template.route_label`.
- Cloud behavior is injected through registry hooks, never `if edition == "cloud"` in feature code.

## Gotchas

- **Import-linter (pre-commit) forbids `app.*` from importing `cloud` or the managed edition's
  vendor packages.** The authoritative list is the contract itself —
  `backend/pyproject.toml [tool.importlinter]`; the hook runs `lint-imports` from `backend/`.
  Keep seams as resolver hooks so the static AST check stays clean. Don't restate the vendor
  names here: CI's seam guard greps `backend/app` and `frontend/src` for them and fails the
  build on any match, **including in docs** — that is what took master red at `2a71fb1`.
- `SETTINGS_CACHE_TTL` (30 s) staleness is **cross-process by design**: an admin change is
  instant in the API process but up to 30 s stale in Celery workers. The cache fully bypasses
  when `TESTING=true`, read from `os.environ` at call time.
- `celery_metrics.queue_snapshot()` is the SINGLE source for both `/metrics` and
  `/api/system/stats` (issue #892 — those used to be two implementations that disagreed).
  kombu shards priority queues into `f"{queue}\x06\x16{prio}"` lists — a bare `LLEN <queue>`
  **undercounts**; pending depth is the sum over all 10 sub-lists, read in one pipelined round
  trip. `celery_queue_depth` stays **pending-only** (dashboards/alerts depend on its meaning);
  `celery_queue_reserved` is new — unacked-from-the-broker, i.e. messages a worker has picked
  up and not yet acknowledged (prefetched, or RUNNING under `acks_late=True`). Autoscale on
  `celery_queue_depth + celery_queue_reserved`, which is exactly what the admin Statistics UI
  now displays via `stats_helpers.get_queue_depths`.
  ⚠️ `reserved` **excludes orphans**: a transcription-stage `unacked` entry whose run holds no
  lease (a worker killed while holding it) is counted in `orphaned` instead — before, it stayed
  "reserved" for the whole 6 h visibility timeout and kept autoscaled GPUs up for nothing.
  Other `acks_late` tasks have no lease to check and still count as reserved.
- `broker_orphans.py` — orphan-reaper plumbing; the sweep is `services/transcription/orphan_reaper.py`
  (beat `system.reclaim_orphaned_deliveries`, every `BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS`). Restores a dead worker's stage to the **head** of its
  queue with kombu's own `QoS.restore_by_tag(leftmost=False)` (so it is also gone from
  `unacked` and can never come back as a 6 h duplicate), and re-dispatches runs whose message
  is gone too. Never act on an `unacked` entry without the three checks it makes: no live lease,
  older than `BROKER_ORPHAN_STALE_SECONDS`/its ETA, and not reported by `inspect` as held by a
  live worker. Don't "fix" slow recovery by lowering `CELERY_VISIBILITY_TIMEOUT`: Redis has no
  per-message lease, so a lower value re-runs every long live task.
  ⚠️ A run whose file is being cancelled (`CANCELLING`/`cancellation_requested`) still has an
  `in_progress` Task row, so `transcription_retry.run_status` reports it as `"cancelled"`, not
  `"current"`: the reaper discards its delivery and `recover_lost_run` never re-dispatches it
  (a replacement run carries no cancel flag). `reconcile_cancellation` resolves the file.
  Non-stage deliveries have no lease: they are restored only after
  `BROKER_ORPHAN_UNTRACKED_STALE_SECONDS` past delivery/ETA with no live holder and no
  `task_replay` heartbeat, capped by `BROKER_ORPHAN_MAX_REQUEUES`; a `task_replay`-recorded one
  is discarded, since that sweep re-sends it under the same id.
  ⚠️ `read_queued_run_ids` measures the stage lists first (`LLEN` + `MEMORY USAGE`) and returns
  `None` ("cannot tell", so no run is judged lost) above `QUEUE_SCAN_MAX_ENTRIES` (20,000) or
  `QUEUE_SCAN_MAX_BYTES` (64 MB). Never go back to an unconditional `LRANGE 0 -1`: the `gpu`
  queue is shared, and a 15 GB backlog was once copied into the cpu-worker every 60 s.
- **Every user-triggered (`CPUPriority.USER_TRIGGERED`) and `download.*` task is classified**
  (#1159): on `task_replay.REPLAYABLE_TASKS`, or in `_USER_TASKS_NOT_REPLAYED`
  (`tests/unit/test_lost_task_replay.py`) with a written reason. The guard reads the Celery
  registry, so a new task of either kind fails it until decided. Replay needs no `acks_late`
  (it re-sends from its own heartbeat record; `acks_late` would add the broker's redelivery as a
  second path to the same duplicate). Idempotence evidence: `test_user_task_replay_idempotence.py`.
  A task goes on the list only with a test that runs it twice; unsure means NOT replayable. The
  non-trivial ones make their side effect idempotent: the speaker merge stamps `merged_from`
  on the averaged voiceprint in the same write, the speaker update's matching pass skips a row
  its same match already labeled (`speaker_update._carries_this_match`), and the playlist claims
  each download with one conditional UPDATE before it sends it (task id, due time and the import's
  download options in `metadata_raw`). A claim lost before its send is re-sent by `system.health_check` under the same
  task id once `PLAYLIST_DISPATCH_GRACE_SECONDS` past due; `youtube_processing._starts_claimed_download`
  starts only one delivery per id. A download has no Task row: its liveness is a
  `task_liveness` lease keyed `download_run_id(file_uuid)` (`run_heartbeat(..., chained=False)`,
  so a return releases it and only a Celery retry hands it back as QUEUED), and
  `identify_stuck_downloading_files` recovers a DOWNLOADING file only when that lease is DEAD.
  A delivery lost after it started the claim (`download_started`, epoch s) but before DOWNLOADING
  is re-sent by the same finder once it started a grace ago and its lease is DEAD, under a NEW id.
  Accepted bounds: overlapping downloads of one file (only after a duplicate exists) share the
  lease, so the first to finish makes the other read DEAD; a lost Celery-retry message leaves the
  file in DOWNLOADING for up to `TRANSCRIPTION_QUEUE_MAX_WAIT` (7 days), as transcription accepts.
- `task_liveness.run_heartbeat` hands the run back as **queued** only on a normal return, a
  Celery `Retry` or `Reject(requeue=True)`. Any other exit leaves it DEAD — a cold-shutdown
  `SystemExit` is deliberately NOT handed back here. On billiard 4.3.0 the cancel ACKED a running
  `acks_late` task and a "queued" marker hid the lost run for `TRANSCRIPTION_QUEUE_MAX_WAIT_SECONDS`
  (a week); billiard >= 4.3.1 (pinned) reports the job lost so Celery requeues it to the head of
  its queue, and `broker_orphans.read_queued_run_ids` keeps the reaper from re-dispatching that
  run. Pinned by `unit/test_billiard_shutdown_is_not_acked.py` and the live cold-shutdown test.
- `db_metrics` per-request counting stores a **mutable dict** in a ContextVar: `BaseHTTPMiddleware`
  runs `call_next` in a child task, so re-`set()`ing the var would not propagate back.
- `FileStatus` is `(str, enum.Enum)` and deliberately **not** `StrEnum` — `str(FileStatus.X) ==
  "FileStatus.X"` is pinned by characterization tests and redaction/analytics comparisons.
- The API runs `UVICORN_WORKERS` processes (default 2; `scripts/api-start.sh`). Every number here
  described as per process (pool, `UVICORN_LIMIT_CONCURRENCY`, threadpool, per-user WebSocket cap,
  `settings_cache`) is multiplied by it. Connection budget: `(DB_POOL_SIZE + DB_MAX_OVERFLOW + 1
  readiness) x UVICORN_WORKERS` against `PG_MAX_CONNECTIONS` (`test_db_connection_budget.py`).
- `metrics_multiprocess.py`: with more than one worker the script sets `PROMETHEUS_MULTIPROC_DIR`
  and `/metrics` renders `MultiProcessCollector` on a fresh registry. Rules (prometheus_client
  docs): every `Gauge` declares `multiprocess_mode` (`livesum` per-process quantities,
  `mostrecent` scrape-refreshed values, which allows `set` only), no custom collector on the
  default registry (the pool gauges are event-driven Gauges for that reason), and dead workers'
  `live*` files are swept at import. Pinned by `test_gauge_multiprocess_modes.py`. Dev runs one
  process (`--reload`), tests the plain registry.

## Settings that stay environment-only (issue #566, D15/D15b)

Moving a knob into the admin UI was decided per setting, not wholesale. These stay in `.env` on
purpose, so do not add UI fields or `SystemSettings` keys for them without a new decision:

- Search fusion knobs (`SEARCH_FUSION_STRATEGY` and the RRF constants) and index topology
  (`OPENSEARCH_*_INDEX_SHARDS`/`REPLICAS`, index timeouts): changing them needs a reindex or is
  an operator capacity choice, not a per-tenant preference.
- Whisper model and mode (`WHISPER_MODEL`, `WHISPER_HYBRID_MODE`, other `WHISPER_*`): tied to
  the model cache and the GPU image.
- YouTube transport (`YOUTUBE_DOWNLOAD_RATE_LIMIT`, `YOUTUBE_COOKIE_*`, the
  `YOUTUBE_PLAYLIST_STAGGER_*` and `YOUTUBE_PRE_DOWNLOAD_JITTER_*` keys): host and network
  specific, and the cookie settings reference host paths.
- Chunk sizing: deferred (D15b) because the values have no recorded provenance to justify a UI.
- GPU placement, FIPS mode and bootstrap values read before a database session exists.

What did move (DB-backed, seeded once from the old env value, which is never read again): the
five `youtube.*` policy keys (`core/youtube_defaults.py`) and the `transcription.default_vad_*`
keys. `tests/unit/test_moved_env_settings_not_in_template.py` fails if any of those names comes
back as an active line in `.env.example`.

## Caching rule

**Cache only where invalidation is provable; where it is not, say why.** A TTL alone is not an
invalidation: it bounds how stale an answer can be, it does not make it correct. The existing
cache keys on a corpus version so a change makes old entries unreachable instead of waiting out
the TTL. Do not add another without naming what invalidates it.

**Never cache across requests a value downstream of a policy that can change underneath it**
(issue #920). In this codebase that is three planes:

- **redaction config** (`resolve_effective_config`): a value masked for one caller is not what
  another should see, and an admin tightening the policy must take effect at once;
- **quarantine / takedown state** (`file_availability.available_pred`, `takedown_service`): a
  cached hit re-serves a file an admin just removed (#818 reopened);
- **permission / share scope** (`get_accessible_file_ids_subquery`): a revoked recipient must
  not keep reading from a cache.

The privacy policy (`services/privacy/policy.py`) belongs with these: its layers hide
voiceprint and gender data, and its only cross-request cache is the documented few-second
write backstop.

**Request-scoped memos are safe**: the scope is one request or one task step, so nothing
outlives the write that would invalidate it. Examples: `PrivacyView` (one batched policy read
per request) and resolving `resolve_effective_config` once per request. Cache freely where the
value does not depend on policy: pure computation, process-lifetime configuration, model and
tokenizer handles, static lookups, and keys that are a fingerprint provably covering every input.

**Every cross-request cache states three things** in its docstring: (1) its invalidation
signal; (2) what makes that signal complete (every write that changes the answer emits it);
(3) **where in the write path the signal is emitted**. The third is not optional.
`update_file_access_index` is asynchronous, so bumping the chat corpus version at the share
revocation *endpoints* would invalidate while the ACL rewrite is still in flight. The next
query would miss, re-read the not-yet-rewritten index, and re-cache the revoked content for a
fresh TTL. A correct signal emitted before the write it describes makes things worse, not
better. The bump therefore sits after the rewrite's `update_by_query` loop. Each new cache also
needs a test showing the invalidating event really invalidates (not just that a hit returns),
and no cache goes on a redaction, quarantine or share-scope path without a tested invalidation
covering all three.

- The search response cache (`services/search/search_cache.py`) was **removed** (concurrency
  audit L8): its key used the one global corpus version, so any write anywhere emptied it, and its
  invalidation was not provable (Redis down fell back to TTL-only; a summary regeneration bumped
  nothing). The reasoning is in `hybrid_search_service.py`'s module docstring.
- `services/chat/retrieval_cache.py` (Redis, key `chat:corpus:version`): `corpus_version()` (`:45`)
  is in every key; `bump_corpus_version()` (`:75`) is the only invalidation. Callers: chunk
  indexing/deletion (`search/indexing_service.py:269`, `search/indexing/chunk_plane.py:75`), the ACL
  rewrite (`tasks/search_file_field_tasks.py:134`, after its `update_by_query` loop), rename
  propagation (`tasks/rename_propagation_task.py:293`), takedown (`services/takedown_service.py:366,516`)
  and collection changes (`api/endpoints/media_collections.py:346`). The key is deliberately
  ACL-blind (module docstring); a share revocation is covered only by that ACL-rewrite bump.
  Not provable: the counter is global and best-effort (a failed bump or a Redis outage leaves a
  stale entry for up to the TTL; the bump never raises).
