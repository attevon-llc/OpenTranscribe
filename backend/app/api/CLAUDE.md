# backend/app/api — FastAPI routers, endpoints, WebSocket

## Purpose

Every HTTP/WS surface. Endpoints do auth gating, tenant scoping and response shaping; business
logic belongs in `app/services`, pipeline work in `app/tasks`. Long-form route detail lives in
`backend/app/api/notes/` (pointers below); the catalogue of routes with no SPA caller is
`backend/app/api/endpoints/CLAUDE.md`.

## Key files

- `router.py` — the single mount point. Register routers with
  `include_router_with_consistency(router, prefix, tags, capability=...)` (normalizes the
  prefix for nginx trailing-slash parity, optionally attaches a capability gate). `main.py`
  mounts `api_router` under `settings.API_PREFIX` (`/api`).
- `endpoints/auth/` — **also the dependency-injection module.** `get_current_user`,
  `get_current_active_user` (the most-used dependency), `get_current_admin_user`,
  `get_current_active_superuser` and `get_optional_current_user` live in
  `endpoints/auth/dependencies.py` and are re-exported by the package; there is no separate
  deps module. One module per flow (`login`, `registration`, `profile`, `oidc`, `pki`, `methods`,
  `mfa` + `mfa_tokens`, `sessions`), each with its own `APIRouter` included in declaration order.
- `deps_context.py` — tenant-aware DI: `get_current_context` -> `RequestContext(user, org_id,
  org_role)`; `require_org_admin` (the **server-side** authority for org-admin actions, the
  frontend capability check is cosmetic); `require_org_owner` (403 `org_owner_only` for another
  admin, 409 `org_owner_required` when none; whole-organization erasure and ownership transfer);
  for queries, `services/access/tenant_scope.py::context_scope_criterion(model, ctx)`.
- `service_scopes.py` — service-token scope aliases (see Conventions).
- `websockets/` — `endpoint.py`, `handshake.py` (auth and origin policy), `connection_manager.py`
  (in-process `ConnectionManager`), `redis_bridge.py` (subscriber on `websocket_notifications`).
  A module that needs `manager` or `redis_client` reads it through its defining module
  (`connection_manager.manager`): tests patch it there.
- `endpoints/system/metrics.py` — `/metrics` and `/metrics/queues`, mounted at **root** (no
  `/api`), unauthenticated by design. `/metrics/queues` is the autoscaler page (queue depth and
  reserved only, one Redis round trip, no DB). DB-backed backup/mirror gauges on `/metrics`
  refresh at most once per `JOB_METRICS_TTL_SECONDS` (#1001).
- `endpoints/scim/` — SCIM 2.0 at **root** (`/scim/v2`), bearer-token authenticated, not rate
  limited; see its CLAUDE.md. `endpoints/tags/` — the tag plane; see its CLAUDE.md.
- `endpoints/chat/` — conversations, messages, export, projects, user and admin settings.
  **`projects.router` is included BEFORE `conversations.router`**: both live under `/chat`,
  FastAPI matches in registration order, and `/chat/projects` would be shadowed. The admin
  settings router requires `get_current_admin_user` on **both** GET and PUT (the UI tab is
  cosmetic). **`export.py` is an export surface and is gated like one** (#863): it masks
  `citations[].snippet`, the only chat-message field not already masked in the database
  (`content` and `reasoning_content` are masked at persist by `chat/output_redactor`); the
  argument, and why there is no `?redact=false`, is in `endpoints/chat/export_redaction.py`.
  `tests/unit/startup/test_export_plane_resolves_a_policy.py` walks the route table so the next export
  route cannot be missed.
- `endpoints/files/` — the files router as a package (`upload`, `crud`, `listing`, `single_file`,
  `media_delivery`, `streaming`, `subtitles`, `reprocess`, `url_processing`, `waveform`, ...).
  `management.py` exports a second router (same `/files` prefix) that includes `bulk_actions`.
  No ORM call lives in these modules (the `sql-layer` guard): row lookups and writes are in
  `services/files/file_route_queries.py` and `services/files/upload_prepare_queries.py`, gallery
  filters in `services/files/file_list_filters.py`, comments in
  `services/files/comment_queries.py`, speaker-segment lookups in
  `services/transcripts/transcript_segment_queries.py`, tag lookups via
  `tag_scope_queries.visible_tag_id` / `tag_sharing_queries.get_tag`. Helpers never commit; each
  route keeps its own commit.

## Conventions / patterns

- **Path params are UUIDs, never DB integers.** Resolve via `services/access/uuid_helpers.py`:
  `get_file_by_uuid_with_permission` also applies the takedown and tenant gates and **conceals by
  default** (a file the caller cannot open is a 404 "File not found", never a 403, #1213;
  `tests/unit/files/test_file_route_conceal_guard.py` fails on an unlisted opt-out or a bare
  `get_file_by_uuid` in a route). `require_resource_owner` replaces copy-pasted 403 checks.
- **The platform-admin bypass is evaluated on the loaded row**
  (`ctx.bypass.allows(org_id=row.organization_id, ...)`), never in front of the lookup. Pass
  `bypass=ctx.bypass` through the chokepoints and never read `current_user.is_admin` to widen
  content access (`tests/unit/tooling/test_platform_bypass_discipline.py`).
- **Two contexts.** `get_current_context` is the content context: it reads
  `X-Support-Access-Grant`, validates the grant per request, writes the use row (fail-closed 503)
  and may assume the granted tenant with `org_role=None`. `get_base_context` never reads the
  header; `require_org_admin`, the grant lifecycle routes and anything that must work with a
  stale header use it. A route depending on `get_current_active_user` but neither context fails
  `test_platform_bypass_route_coverage.py` unless listed with a reason.
  `refuse_under_support_grant` is the 403 for surfaces a grant never reaches (content creation,
  chat, search, every export/download, every `/admin` route by prefix); attach per route or via
  `include_router_with_consistency(refuse_under_grant=...)`.
- Guard with `Depends(get_current_active_user)` / `get_current_admin_user`. `role` is the
  authorization truth; `is_superuser` is only its derived mirror.
- **Never `get_current_user` on an ordinary route**: it checks the credential only; the
  lifecycle gate (deactivated, unapproved, expired, `must_change_password`, banner) is in
  `get_current_active_user`. `tests/unit/startup/test_lifecycle_gate_coverage.py` enforces it; only three
  waivers exist. Detail: `backend/app/api/notes/files-export-and-lifecycle.md`.
- `require_capability(key)` (`core/capabilities.py`) returns **404, not 403** (a gated router
  must look like an unknown route). Platform superusers bypass it.
- Endpoints raise `fastapi.HTTPException` **directly**, deliberately NOT `core/exceptions.py`
  (service layer only). `main.py`'s `OpenTranscribeError` handler maps by MRO, so a subclass
  keeps its family's status.
- Responses carry **pre-formatted display fields** built by `services/files/formatting_service.py`
  (`formatted_duration`, `display_status`, `resolved_speaker_name`, ...). The SPA renders them.
- Transcript read surfaces mask text at read time via `services/redaction/spans.py`; owner reveal
  is `?redact=false`, audited as `transcript.view_unredacted` by **one** implementation,
  `services/redaction/reveal_audit.py::audit_unredacted_reveal` (called from the transcript read,
  `files/subtitles.py`, `files/transcript_export.py` and the document-export worker; `surface`
  tells them apart; the `export_locked` decision is `export_policy.resolve_export_reveal`). Two
  copies of a compliance trail is how one silently stops matching the other.
- **Owner-scoped listings go through `PermissionService.get_accessible_file_ids_subquery`** (owned
  plus shared directly and via groups, org tenant gate). Never write a second sharing rule.
- **Administrators' file pickers are NOT owner-scoped listings**: `GET /admin/holds/files/search`
  and `GET /org-admin/holds/files/search` reach exactly what the hold routes may name (trash and
  takedowns included) through `services/files/admin_file_search.search_files_for_admin`, whose
  text match is the gallery's `apply_search_filter` predicate.
- **Auth-mail readiness for plain admins** (`GET /admin/email/readiness`) returns ONLY
  `deliverable` and `verification_required` (`AuthMailReadinessResponse` is a field allowlist).
  Never add config name/UUID/provider/SMTP flag; those stay on the super_admin
  `/email/designation`. `test_admin_auth_config_routes.py` pins both.
- **Service tokens (#1393): routes are closed to them by default.** To open one, use the
  `api/service_scopes.py` aliases on EVERY auth path and add a row to
  `tests/fixtures/service_token_routes.py`; detail in `backend/app/auth/notes/service-tokens.md`.
- Handler exceptions: an HTTP handler is not a top-level boundary. Catch only what the try body
  can raise, log with `exc_info=True`, and never let an outage read as "no data"
  (`admin_timing` answers 503 via `benchmark_timing.fetch_all_strict`, never 404). The shared
  "stop migration" clean-up is `endpoints/embeddings/migration_stop.py` and reports a failed
  revoke as `warnings`. WebSocket and per-item loops may catch `Exception` with `logger.exception`.
- Middleware order is load-bearing: `ObservabilityMiddleware` is added **last** in `main.py` so it
  runs outermost.

## Traps (one line each; detail in the notes)

Detail for speakers, pipeline plan, lite refusals, privacy and `user.email`:
`backend/app/api/notes/speakers-and-privacy-routes.md`. Detail for upload, export, SSE, tasks,
lifecycle gate and WebSocket: `backend/app/api/notes/files-export-and-lifecycle.md`.

- **Speaker-detection choices are validated by the pipeline plan, never re-derived in a route**
  (#1224/#1225): ask `services/transcription/pipeline_plan.py`, do not add a `source == "..."`
  check; a NEW unrunnable choice is a 409 `{code, message}`.
- **Lite is cloud-only for transcription and speaker detection** (#1228): every local option is a
  409 from `utils/lite_mode.py` or the plan; reprocess refuses BEFORE deleting the transcript.
- **A route that deletes a speaker or moves one out of a cluster/profile uses
  `services/speakers/speaker_cleanup`** (#1214): `capture_speaker_impact` before the write,
  `raise_if_incomplete(reconcile_speaker_impact(...))` after the commit; 503 means the privacy
  cleanup failed although the write committed; re-raise `SpeakerCleanupIncompleteError`.
- **A route that ASSIGNS a speaker to a cluster or profile honours the unassign blacklist**
  (#1233); a 200 from `/batch-verify` can still carry `failed_count > 0`.
- **`user.email` has exactly three writers** (`PUT /users/me`, super_admin `external-email`, IdP
  JIT sync). `PUT /users/{uuid}` never changes it; ⚠️ a `local` account's email is only
  writable through `PUT /users/me` (#912).
- **Privacy policy (#1280):** purge routes build a `PurgeScope` from the request context, never
  the body, and refuse 409 `policy_still_enabled`; any route returning a `Speaker` shapes it
  through `services/privacy/redact_view` after its last commit; voiceprint-creating routes call
  `require_voiceprints`.
- **The upload failure boundary is the commit of the row with its `storage_path`** (#905): before
  it delete the row; at or after it NEVER delete, mark `ERROR` and re-raise (use
  `services/files/upload_dispatch.py::dispatch_upload_pipeline_or_mark_error`). `POST /files`
  holds no transaction while bytes move; read ids before the first commit.
- **A size check inside an `UploadFile` handler is too late** (#999): the ceiling is enforced by
  `middleware/upload_limit.py`; a new `UploadFile` route needs an entry there.
- **Exports are transcript reads** (#85): single-file export answers 409 while redaction is
  pending; batch and burn-in take a REQUIRED redaction config resolved from the requesting user at
  run time inside the task, and a burn-in download is keyed by policy in the cache key, the dedup
  guard and the event `variant` together.
- **Both SSE streams go check -> subscribe -> re-check** (`download_stream`, `bulk_export_stream`);
  `test_handler_blocking_io.py` pins it.
- **`GET /tasks` reads the `task` table** and accepts real Celery ids and legacy
  `task_<media_file_id>`; never reintroduce a synthesized progress mid-point.
- **`POST /files/management/cleanup-orphaned` recovers stuck files, it cleans no orphans**; the
  path stays for runbooks; real orphan cleanup is `POST /admin/data-integrity`.
- **WebSocket:** the path is `/api/ws`; an `Origin` gate runs BEFORE `accept()` (4403); overload
  closes **1013**, never 4003; auth failures close 4001/4002/4003, not HTTP codes.
- **Never touch `websockets.connection_manager.manager` from sync code**; publish with
  `app/utils/websocket_notify.py:send_ws_event`. If the event names a `MediaFile` use
  `services/notifications/file_ws_event.py::send_ws_event_for_file(...)` instead, so a
  taken-down file is not disclosed over a live push (#908). Speaker routes gate on
  `require_speaker_access`, so a quarantined file 404s there too.
- `GET /api/auth/session` must **never 401** (200 for anonymous); it is the SPA's session probe.

## How it connects

Pydantic models in `app/schemas`, logic in `app/services`, dispatch into `app/tasks`. See
`backend/CLAUDE.md`, `backend/app/auth/CLAUDE.md`, `backend/app/services/CLAUDE.md`,
`backend/app/tasks/CLAUDE.md`.
