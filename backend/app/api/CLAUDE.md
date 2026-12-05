# backend/app/api — FastAPI routers, endpoints, WebSocket

## Purpose

Every HTTP/WS surface. Endpoints do auth gating, tenant scoping, and response shaping;
business logic belongs in `app/services`, pipeline work in `app/tasks`.

## Key files

- `router.py` — the single mount point. Register new routers here via
  `include_router_with_consistency(router, prefix, tags, capability=...)`, which normalizes
  the prefix (trailing-slash parity for nginx) and optionally attaches a capability gate.
  `main.py` mounts `api_router` under `settings.API_PREFIX` (`/api`).
- `endpoints/auth/` — **also the dependency-injection module.** `get_current_user`,
  `get_current_active_user` (the most-used dependency; count with `rg -c 'Depends\(get_current_active_user\)' backend/app/api`), `get_current_admin_user`,
  `get_current_active_superuser`, `get_optional_current_user` are defined in
  `endpoints/auth/dependencies.py` and re-exported from the package — there is no `deps.py`,
  and `from app.api.endpoints.auth import get_current_active_user` still works. The rest of
  the package is one module per flow (`login`, `registration`, `profile`, `oidc`, `pki`,
  `methods`, `mfa` + `mfa_tokens`, `sessions`), each owning its own `APIRouter` that
  `__init__.py` includes in declaration order.
- `deps_context.py` — tenant-aware DI: `get_current_context` → `RequestContext(user, org_id,
  org_role)`, `require_org_admin` (the **server-side** authority for org-admin actions — the
  frontend capability check is cosmetic), `require_org_owner` (v468: the organization's single owner; 403 `org_owner_only` for another admin, 409 `org_owner_required` when there is none; used for the whole-organization erasure and the ownership transfer), and, for queries, `services.tenant_scope.context_scope_criterion(model, ctx)`.
- `websockets.py` — `/ws`, the in-process `ConnectionManager`, and the Redis subscriber on the
  `websocket_notifications` channel.
- `endpoints/metrics.py` — `/metrics` and `/metrics/queues`, mounted at **root** (no `/api`),
  unauthenticated by design. `/metrics/queues` is the autoscaler page: only
  `celery_queue_depth`/`celery_queue_reserved`, one Redis round trip, no DB. On `/metrics` the
  DB-backed backup/mirror gauges refresh at most once per `JOB_METRICS_TTL_SECONDS` (#1001).
- `endpoints/scim/` — SCIM 2.0, also mounted at **root** (`/scim/v2`, RFC 7644 §3.1 fixes the
  base path). Bearer-token authenticated, not session-authenticated, and deliberately **not**
  rate limited; its errors are SCIM Error resources via `main.py`'s `SCIMError` handler.
- `endpoints/chat/` — conversations, messages, export, projects, plus the user and admin
  settings routers. **`projects.router` is included BEFORE `conversations.router`**: both live
  under `/chat` and FastAPI matches in registration order, so `/chat/projects` would otherwise
  be shadowed. The admin settings router requires `get_current_admin_user` on **both** GET and
  PUT — the UI tab is cosmetic, that dependency is the authority.
  **`export.py` is an export surface and is gated like one** (#863): it resolves the
  requesting user's `EffectiveRedactionConfig` and masks `citations[].snippet`, which is the
  only field of a chat message that is NOT already masked in the database — `content` and
  `reasoning_content` are masked at persist time by `chat/output_redactor`, a snippet is
  masked only by the *egress* policy and a local-model deployment leaves that unmasked by
  design. The argument, and why there is deliberately no `?redact=false` here, is in
  `endpoints/chat/export_redaction.py`. `tests/unit/test_export_plane_resolves_a_policy.py`
  walks the live route table so the next export route cannot be missed the way this one was.
- `endpoints/files/` — the oversized files router split into a package (`upload`, `crud`,
  `listing`, `single_file`, `media_delivery`, `streaming`, `subtitles`, `reprocess`, `url_processing`, `waveform`, …).
  `management.py` exports a second router (same `/files` prefix) that includes `bulk_actions`; verbs in `bulk_action_handlers` and `bulk_rework_actions`.
  No ORM call lives in these modules (the `orm_call_in_api` guard): row lookups and writes are in
  `services/file_route_queries.py` and `services/upload_prepare_queries.py`, the gallery filters in
  `services/file_list_filters.py`, which `listing` imports directly.
  The helpers never commit; each route keeps its own commit. Comments use `services/comment_queries.py`,
  speaker-segment lookups `services/transcript_segment_queries.py`, tag lookups `tag_scope.visible_tag_id` / `tag_sharing.get_tag`.

## Conventions / patterns

- **Path params are UUIDs, never DB integers** (`/{file_uuid}`, `/{speaker_uuid}`). Resolve via
  `app/services/uuid_helpers.py` — `get_file_by_uuid_with_permission` also applies the takedown
  and tenant gates and **conceals by default** (`conceal_inaccessible=True`: a file the caller cannot
  open is a 404 "File not found", never a 403, issue #1213; `tests/unit/test_file_route_conceal_guard.py`
  fails on an unlisted opt-out or a bare `get_file_by_uuid` in a route), `require_resource_owner` replaces copy-pasted 403 checks. The platform-admin
  bypass is **evaluated on the loaded row** (`ctx.bypass.allows(org_id=row.organization_id, ...)`),
  never in front of the lookup; pass `bypass=ctx.bypass` through the chokepoints and never read
  `current_user.is_admin` to widen content access (`tests/unit/test_platform_bypass_discipline.py`
  fails on a new site without a reasoned allowlist entry).
- **Two contexts.** `get_current_context` is the content context: it reads the
  `X-Support-Access-Grant` header, validates the grant on every request, writes the request-level
  use row (fail-closed 503) and may assume the granted tenant with `org_role=None`.
  `get_base_context` never reads the header and is what `require_org_admin`, the grant lifecycle
  routes and everything that must keep working with a stale header use. A route that depends on
  `get_current_active_user` but neither context fails `test_platform_bypass_route_coverage.py`
  unless it is listed there with a reason. `refuse_under_support_grant` is the 403 for surfaces a
  grant never reaches (content creation, chat, search, every export/download, every `/admin` route
  by prefix); attach it per route or via `include_router_with_consistency(refuse_under_grant=...)`.
- Guard with `Depends(get_current_active_user)` / `get_current_admin_user`. `role` is the
  authorization truth; `is_superuser` is only its derived mirror.
- Endpoints raise `fastapi.HTTPException` **directly** — deliberately NOT `core/exceptions.py`,
  which is reserved for the service layer (see its module docstring).
- Responses carry **pre-formatted display fields** built by `services/formatting_service.py`
  (`formatted_duration`, `display_status`, `resolved_speaker_name`, …). The SPA renders them.
- Read surfaces mask transcript text at read time via `services/redaction/spans.py`; owner
  reveal is `?redact=false`, audited as `transcript.view_unredacted` by **one** implementation,
  `services/redaction/reveal_audit.py::audit_unredacted_reveal`, called from the transcript read,
  `files/subtitles.py`, `files/transcript_export.py` and the document-export worker (`surface`
  distinguishes them; the `export_locked` decision is `export_policy.resolve_export_reveal`). The export half was missing entirely
  until #85 — the more consequential of the two, since that reveal leaves the application as a
  file on disk — and this file claimed both were audited until it was checked. Two copies of a
  compliance trail is how one of them silently stops matching the other.
- **Owner-scoped listings go through `PermissionService.get_accessible_file_ids_subquery`** —
  it already covers owned files plus collections shared directly and via groups, and applies the
  org tenant gate. Never write a second sharing rule beside it.
- **Administrators' file pickers are NOT owner-scoped listings.** `GET /admin/holds/files/search`
  (every tenant, `get_current_admin_user`, audited with `audit_metadata_access`) and
  `GET /org-admin/holds/files/search` (`require_org_admin` + `org.legal_hold`, the organization's
  files) reach exactly what the hold routes may name, trash and takedowns included. Both call
  `services/admin_file_search.search_files_for_admin`, whose text match
  (`title_or_filename_matches`) is the same predicate the gallery's `apply_search_filter` uses.

- **Auth-mail readiness for plain admins** (`GET /admin/email/readiness`, `get_current_admin_user`) returns ONLY `deliverable` and `verification_required` (`AuthMailReadinessResponse` is a field allowlist). Never add the config name/UUID/provider/env-SMTP flag to it: those stay on the super_admin `/email/designation`. `test_admin_auth_config_routes.py` pins both the 403 on the designation and the absence of secrets here.

- **Service tokens (#1393): routes are closed to them by default.** To open one, use the
  `api/service_scopes.py` aliases on EVERY auth path and add a row to
  `tests/fixtures/service_token_routes.py`; detail in `backend/app/auth/notes/service-tokens.md`.

## Endpoints with no frontend caller — deliberate API surface

Routes the SPA never calls are deliberate (maintenance tooling, compliance, monitoring, automation, model administration, debug); before deleting one as "dead", check the catalogue in `backend/app/api/endpoints/CLAUDE.md`.
## How it connects

Pydantic models in `app/schemas`, logic in `app/services`, dispatch into `app/tasks`.
See `backend/CLAUDE.md`, `backend/app/auth/CLAUDE.md`, `backend/app/services/CLAUDE.md`,
`backend/app/tasks/CLAUDE.md`.

## Gotchas

- **`/ws` answers database overload with close code 1013, never 4003.** A pool, statement or
  deadline timeout while authenticating the handshake closes `1013 "Server busy"` (RFC 6455
  7.4.1, IANA "Try Again Later"); 4003 means "invalid token" and the SPA treats it as a
  credential problem. `_try_authenticate_token` calls `reraise_db_overload` first. The per-user
  socket cap and the per-process cap are per process: total open sockets =
  `UVICORN_WORKERS x UVICORN_LIMIT_CONCURRENCY`. `core/loop_lag.py` exports
  `event_loop_lag_seconds`. `GET /chat/conversations/{uuid}/messages` drops (and logs once per
  request) a stored citation that no longer validates instead of failing the list.
- **Speaker-detection choices are validated by the pipeline plan, never re-derived here
  (#1224).** `GET /user-settings/pipeline` (`endpoints/pipeline_settings.py`, capability
  `transcription.prefs`, read-only, DB reads only) returns the four steps of the caller's next
  file from `services/pipeline_plan`. `PUT /user-settings/transcription` resolves the plan on
  the would-be state and answers **409 with `detail: {"code", "message"}`** (stable code + the
  fixed sentence from `pipeline_plan.ISSUE_MESSAGES`, never exception text) for a NEW
  `diarization_source` / `diarization_asr_config_uuid` that produces a diarization-step
  error; re-saving an unchanged stored value is never refused. An endpoint that changes what
  the plan depends on must ask the plan, not add a `source == "..."` check. The ASR-side
  switches ask it too (#1225, `services/asr_switch_plan`): `set-active` / `clear-active`
  answer the same 409 for an error the switch would INTRODUCE and otherwise return
  `pipeline_issues`; `POST /asr-settings` returns `auto_activated` (a first config that would
  break speaker detection is saved but not activated) and `pipeline_issues`; delete promotes
  the first remaining config that keeps the choice runnable, else clears, and answers the
  switch shape too (`config_uuid` + `pipeline_issues`, #1236). `PUT /asr-settings/config/{uuid}`
  with `is_active: false` is a switch as well (an off configuration is treated as absent, #1207):
  it asks the plan for every user whose active pointer names the config, the owner and the members
  of a shared one, and answers the same 409. A #1109-locked source is never
  refused on the diarization step. `DELETE /asr-settings/config/{uuid}` and `/all` answer
  `ASRConfigDeleted` (the switch shape plus `deleted` and `diarizer_source_reverted`, #1226):
  a deleted config named as someone's speaker detector (`asr_config`) resets that choice for
  every holder, and `diarizer_source_reverted` says whether the caller's was.
- **Lite is cloud-only for transcription and speaker detection (#1228): every local option is
  a 409 with the plan's `{code, message}`**, from `utils/lite_mode.py` (`refuse_on_lite`,
  `plan_refusal`) or the plan itself. `local_asr_unavailable`: an ASR switch onto local
  Whisper (`set-active` a local config, `clear-active`, deleting the last config that can
  transcribe), creating/updating a `local` config, `/asr-settings/local-model/{set,restart}`
  (restart used to broadcast a shutdown to EVERY worker on lite), engine-settings
  `transcriber_backend`, and any per-file `whisper_model` (`services/local_models/model_choice`, the
  one chokepoint upload/URL/reprocess share). `local_diarization_unavailable`: the settings
  PUT for "this server", engine-settings `diarizer_backend`/`diarizer_require_sidecar`, and a
  manual re-detection whose plan resolves to this server's engine (Automatic included).
  `GET /transcription/system-defaults` omits `local` on lite. Reprocess (single and bulk)
  refuses an unrunnable plan BEFORE deleting the transcript or clearing speakers
  (`files/reprocess.refuse_unrunnable_rerun`). Pinned row by row, each with a full-image
  control, in `tests/api/test_lite_settings_refusals.py`.
- **A route that deletes a speaker or moves one out of a cluster/profile must use
  `services/speaker_cleanup`** (issue #1214): `capture_speaker_impact` before the write,
  `raise_if_incomplete(reconcile_speaker_impact(...))` after the commit. Hand-rolling
  `remove_speaker_embedding` / `delete_cluster_embedding` / a profile recompute is how every
  per-speaker path came to leave the removed voice inside a centroid or profile embedding. The routes covered:
  `DELETE /speakers/{uuid}`, `POST /speakers/{uuid}/merge/{target}`,
  `POST /speakers/{uuid}/verify`, `PUT /transcripts/segments/{uuid}/speaker` (orphan cleanup),
  `DELETE /speaker-profiles/profiles/{uuid}`, and `/speaker-clusters` unassign, split, merge,
  promote, batch-verify and `DELETE`. When the cleanup cannot finish they answer **503** with a
  fixed message although the change committed — the status reports the privacy cleanup, not
  the write. A route wrapping its body in `except Exception` must re-raise
  `SpeakerCleanupIncompleteError` (as `verify_speaker_identification` and
  `delete_speaker_profile` do) or it becomes a 500.
- **A route that ASSIGNS a speaker to a cluster or profile must honour the blacklist an
  unassign recorded** (issue #1233; rule and per-path table in
  `app/services/CLAUDE.md` → "Unassigning"). `POST /speaker-clusters/{uuid}/unassign` now
  also unlinks the cluster's promoted profile and records cannot-link + profile blacklist
  rows; `/split` is the same unassignment, and so is `/speakers/{uuid}/verify?action=reject`
  on a linked speaker. Bulk routes REFUSE a blocked speaker and say so
  (`/batch-verify` per-speaker `errors` + `blocked_speaker_uuids`, `/{source}/merge/{target}`'s
  `blocked_speaker_uuids`); single-speaker explicit routes (`/speaker-profiles/speakers/{uuid}/assign-profile`,
  `/speakers/{uuid}/verify?action=accept`, a typed display name, and `/batch-verify` with
  `override_unassignment: true` for exactly ONE speaker — 422 for more) LIFT it via
  `speaker_identity_rules.lift_profile_blacklist`. A 200 from `/batch-verify` can still carry
  `failed_count > 0`: a client must never read it as success. `POST /speakers/{uuid}/merge/{target}` carries
  the source's rows to the target (`carry_blacklist`) before the CASCADE drops them. Use the
  `speaker_cleanup` helpers; a second blacklist check is how the old one-direction cannot-link
  check came to exist beside a profile-only one.
- **`main.py`'s `OpenTranscribeError` handler maps by MRO**, so a subclass keeps its family's
  status (`SpeakerCleanupIncompleteError` → `SearchIndexError` → 503). It matched the exact
  type only before #1214, which turned every subclass into a 500.
- **The upload failure boundary is the commit of the row with its `storage_path`** (issue #905).
  Before that commit — bad MIME, magic-byte mismatch, oversized, object never landed — delete the
  row; both `files/upload.py::process_file_upload` (legacy multipart) and
  `files/complete_upload.py::complete_upload` (presigned) already agree here. At or after that
  commit the bytes are in object storage and the row is real, so a dispatch failure must NEVER
  delete it — persist `status=ERROR` + `last_error_message`, invalidate the file-list cache, and
  re-raise unchanged (so `ASRConfigurationError` still reaches `main.py`'s `OpenTranscribeError`
  handler as 503 with the real message). Both routes funnel their post-commit dispatch through
  `files/upload_dispatch.py::dispatch_upload_pipeline_or_mark_error` so this can't drift between them
  again. Before this fix, the legacy route's single broad `except Exception` around the whole
  request body caught a post-storage dispatch failure the same as a pre-storage one and deleted
  the row + leaked the MinIO object; the presigned route had no handling around dispatch at all,
  so a non-`ASRConfigurationError` failure left the row at PENDING forever — invisible to
  `orphan_upload_sweeper`, which deliberately skips a PENDING row whose object exists.
- **`POST /files` holds no transaction while the bytes move** (audit H5). The row is committed
  as `pending` and the session CLOSED (`_open_upload_record`), the object is uploaded, and a
  second short transaction records `storage_path` (`_finish_upload_record`). Because the row is
  already committed, a pre-storage failure cannot roll back: `_discard_upload` deletes the row,
  and the object too when it had already landed. Read every id you need (`current_user.id`)
  before the first commit; the close detaches the request's objects. The bytes are read from
  Starlette's own spool (`UploadFile.file`), never copied into a second one.
- **A size check inside an `UploadFile` handler is too late to protect the disk** (issue #999).
  FastAPI spools the whole multipart body to a temp file before the handler runs. The byte
  ceiling for `POST /files` and the speaker-profile avatar upload is enforced while the body
  streams, by `middleware/upload_limit.py` (Content-Length first, then a running count → 413).
  A new route that accepts an `UploadFile` needs an entry there. The `POST /files` ceiling is
  `MAX_UPLOAD_BYTES` + framing allowance — never lower, because the browser falls back to that
  route for files the presigned flow could not take. Presigned PUT / multipart never carry
  bytes through the API and are not governed by it.
- **`user.email` on an existing account is writable through exactly THREE authorities**
  (issue #867 follow-up): the account holder themselves, via `PUT /users/me` (password-proven);
  a super_admin, via `PUT /admin/users/{uuid}/external-email`, for an already-linked account
  accepting an IdP's updated address; and the IdP itself at JIT sync. **`PUT /users/{uuid}` is
  not one of them** — it 403s on an email *change* for every caller, including super_admin
  (a plain admin write with no password proof used to be a fourth, ungated writer — the same
  account-takeover shape `auth/account_linking.py` exists to close on the other paths) and
  no-ops on resubmitting the unchanged value. See `test_admin_user_update_privilege_boundary.py`.
  ⚠️ Since issue #912, the super_admin authority above also refuses an `auth_type == local`
  target outright, even one carrying an external identifier column — the third authority on
  `user.email` for a `local` account is `PUT /users/me` alone, matching "for a `local` account
  the email *is* the credential identity" above. `link-identity`
  (`PUT /admin/users/{uuid}/link-identity`) is the fourth admin-facing identity write in this
  neighbourhood, but it writes `oidc_subject`/`ldap_uid`/`pki_subject_dn` (and, since #912,
  `auth_type`) — never `user.email` — so it does not add a fourth authority to the list above.
- **Privacy policy (#1280): a purge route never decides authority itself, and a list route never shows what the policy hides.**
  All three purge routes build a `PurgeScope` from the request context (never the body) and call
  `privacy.queue_purge`, which refuses with 409 `policy_still_enabled` unless the target is OFF at the purging layer or above,
  fails closed, and queues `privacy.purge_voiceprints`. The body must carry the literal `confirm: "PURGE"` (422 otherwise).
  `POST /admin/privacy-policy/purge-reverify` (super_admin) queues `privacy.purge_reverify` now, with `grace_seconds` >= 300 so a purge still running is not failed as interrupted.
  Speaker, profile and cluster responses are shaped through `services/privacy/redact_view` (`redact_speaker_rows`,
  `derived_profile_genders`, `PrivacyView`): inferred gender serializes as `null` and an unverified voiceprint suggestion is
  omitted while the owner's scope has the feature off, using `set_committed_value` so the DB row is never changed. A route that
  would CREATE or RECOMPUTE voiceprints (cluster recluster, analyze-outliers, promote, merge, split) calls
  `require_voiceprints` and answers 409 `{code: "voiceprints_disabled", locked_by}`; list routes keep their response models and
  return empty. Per-record decisions take the scope from the record's row (file or profile owner and organization), not from
  `ctx`; the cluster actions act on the caller's own active scope (`current_user`, `ctx.org_id`).
  A response that EMBEDS a speaker is shaped too: `files/transcript_view.redact_response_speakers` (file detail and
  `GET /files/{uuid}/segments`) and `redact_speaker_rows` in the segment text-edit and speaker-reassign responses; the stored
  `attribute_confidence` keys `gender`, `alignment` and `alignment_hint` are withheld together. A NEW route that returns a
  `Speaker` (directly or on a segment) must do the same, after its last commit. `GET|PUT /user-settings/speaker-attributes`
  resolve for `ctx.org_id` (`gender_locked_by`: platform, instance, organization or null; the user's own switch is never a lock).
  `GET /embeddings/migration/status` carries `policy_skipped`, and `POST /embeddings/migration/start` is 409 `voiceprints_disabled`
  only when EVERY recording is in a forbidden scope. A plan PREVIEW (no `media_file_id`) is judged in the request's active
  organization; a real file in its own row's organization.
- **Privacy policy (#1280), lists and filters.** A page of files (`GET /files`, `GET /collections/{uuid}/media`)
  builds ONE `PrivacyView` and hands it to `FormattingService.format_media_file(..., privacy=)`: the speaker
  chips ask the voiceprint policy per file scope, not per speaker. A `speaker` filter matches the name the page
  shows: `services/file_list_filters.hidden_speaker_name_clause` (SQL twin of `hide_machine_identities`) makes a display
  name a voiceprint made unmatchable while its file's voiceprints are off (the diarizer name always matches), and
  the list loads the label columns up front (`LIST_SPEAKER_COLUMNS`). `GET /speaker-profiles/profiles` counts only
  the links `machine_identity_clauses` does not hide. A response that embeds a speaker redacts before computing
  status (`redact_speaker_rows` recomputes the status of every row it changed); `tests/api/test_segment_edit_response_privacy.py`
  pins both segment-edit endpoints. A switch change is relabelled by `services/privacy/label_reindex.py` (see
  `services/search/CLAUDE.md`); the three `policy_admin` writers take the acting user for its audit event.
- `require_capability(key)` (`core/capabilities.py`) returns **404, not 403** — a gated router
  must look like an unknown route. Platform superusers bypass it.
- **The tag plane** (`endpoints/tags/` package; three scopes, per-owner tags with a shared tier at `user_id IS NULL`, a tag share grants vocabulary not administration, bulk tag paths stay batched, `DELETE /tags/cleanup` defaults to the caller's tags): `backend/app/api/endpoints/tags/CLAUDE.md`. Mixing the scopes up is the bug.
- `GET /api/auth/session` must **never 401** (200 for anonymous); it is the SPA's session probe.
- **`GET /tasks` and `GET /tasks/{task_id}` read the `task` table (fixed in #431) — and accept
  TWO id forms.** #76 had repointed both at `MediaFile` while every writer stayed on `task`, so
  `progress` was hardcoded `0.0 / 0.5 / 1.0`, `error_message` was the literal
  `"Transcription failed"`, and `task_type` was always `"transcription"` (making
  `?task_type=summarization` unmatchable). Anything polling saw a constant `0.5`, which
  `TasksGrid.svelte` rendered as a permanently half-full bar. Both now join the file's real task
  row — `active_task_id` first, else the newest — so ids are **real Celery ids** and feed
  `POST /tasks/system/recover-task/{task_id}` directly. A file with no task row yet keeps the
  legacy `task_<media_file_id>` id and reports `progress` `0.0`/`1.0` with the file's own
  `last_error_message`; **never reintroduce a synthesized mid-point.** `get_task` accepts either
  form. `GET /tasks/progress/active` (Redis `ProgressTracker`) remains the live per-stage feed.
  Related: `list_tasks` no longer swallows exceptions into an empty successful page — a failed
  query is a 500, because an empty 200 is indistinguishable from "this user has no tasks". Note
  `list_tasks` has a `status` **query param that shadows `fastapi.status`**, so raise with a
  literal code inside that handler.
- **Depend on `get_current_active_user`, never `get_current_user`, on an ordinary route** —
  and `tests/unit/test_lifecycle_gate_coverage.py` now enforces it by walking every route's real
  dependency tree. `get_current_user` answers "is this credential valid?"; the *lifecycle* gate
  (deactivated, unapproved, rejected, expired, `must_change_password`, unacknowledged banner)
  lives only in `get_current_active_user`, so depending on the credential layer silently opts a
  route out of all of it. 30 routes were doing exactly that (#431). The big one was **`deps_context.get_current_context`** —
  the credential entry point for ~100 routes (all of chat, org-admin, tags, collections,
  comments, search, upload prepare/cancel) — which meant an expired or force-password-change org
  admin could reach `POST /org-admin/gdpr/erase-organization`. `get_current_admin_user` and
  `get_current_active_superuser` were always correct; they chain through the gate.
  **Remedy-for-its-own-gate routes need no waiver**: the exemption lives *inside* the gate as a
  route-template check (`PASSWORD_CHANGE_EXEMPT_PATHS` / `BANNER_EXEMPT_PATHS`), which survives a
  dependency refactor, so `PUT /users/me` and `POST /auth/banner/acknowledge` depend on the gate
  and are let through by it. Only three waivers are legitimate, all listed with reasons in that
  test: `GET /auth/me` (the SPA reads `must_change_password` off it to render the forced-change
  screen — gating it would 403 the probe), `POST /auth/logout/all` (self-revocation must work
  from any state, else a rejected account's refresh token keeps rotating with no kill switch),
  and `GET /auth/flower-authz` (calls the gate in-body and normalizes every denial to 401,
  because nginx `auth_request` forwards a 403 verbatim and treats only 401 as unauthenticated).
  Note `files/management.py` also enforces admin via an **inline** `is_admin` check on two
  handlers, so a dependency-based authz audit still will not see those.
- **`POST /files/management/cleanup-orphaned` does not clean up orphaned anything.** It runs
  `check_for_stuck_files` + `recover_stuck_file` — it is the bulk sibling of
  `POST /tasks/system/fix-file/{uuid}`. Real orphan cleanup is `POST /admin/data-integrity`.
  The **path stays** (runbooks and cron jobs call it); the docstring, the OpenAPI summary and the
  403 detail now say "recover stuck files", and the dead `"marked_orphaned"` counter — initialized,
  never incremented, so it reported `0` in every deployment ever — is **gone** from the response,
  which is now exactly `stuck_files_found` · `recovered` · `errors` · `dry_run` (#431). It had no
  consumer in `frontend/src` or the tests. Don't re-add an orphan counter to this handler; nothing
  in it marks a file orphaned.
- **`GET /admin/stats`: `system.version` is `core.version.APP_VERSION` and `system.gpu` is always
  a LIST.** The version was a hardcoded `"1.0.0"` that no release moved, so the admin panel
  disagreed with `/health` and the About dialog about the running build; and the
  stats-collection `except` branch substituted a bare **dict** for `gpu` while every
  `get_gpu_usage()` return is a list, so the key's type depended on whether psutil raised (#431).
  Note the sibling `GET /system/stats` spells the same list `gpus` and is what the SPA reads —
  `/admin/stats`' `gpu` has no frontend consumer, so don't "align" the names without checking the
  runbooks.
- **`GET /files/{uuid}/subtitles` is a transcript read surface and is gated like one.**
  `SubtitleService` masks with the segment's **cached** spans (`seg.redactions or []`), so on a
  file whose detection scan never ran, is queued, or is mid-flight there is nothing to apply and
  the export writes the **raw transcript to disk** — with nothing in the file to say the scan was
  incomplete. The endpoint therefore calls the same `_redaction_pending` (`files/redaction_gate.py`) the
  detail and segments endpoints use, and answers **409** when it returns True. Not 503: that code
  is already taken by `_resolve_subtitle_redaction`'s "the policy could not be resolved", and the
  two are different problems (the server is fine; the *file* is not ready). Deliberately not an
  on-demand inline scan either — a cold PII model load is ~10 s on a download request, and the
  page the file would be exported from already answers "not yet".
  Its **two sibling export paths are now covered too** (#85): `build_subtitle_archive` (the
  `POST /files/bulk-export/prepare` ZIP, via `tasks/media_download.py`) and the burned-in-subtitle
  render in `video_processing_service`. Both used to call the generators with **no redaction
  config at all** and exported unmasked regardless of policy — including under the admin
  `force_export_redacted` floor, i.e. a control that read as enforced and was not. `cfg=None`
  meant "redaction disabled" to `_redact_segments_inplace`, which is indistinguishable from "the
  caller forgot", so no gate could fire; the parameter is now **required and non-optional** on
  both, and a disabled policy is spelled by a config whose `enabled` is False. Whose policy, when
  it is resolved, and what the alternatives leak: `services/redaction/export_policy.py`. The
  short version — the **requesting user** (matching the single-file endpoint beside it; the file
  owner is `llm_guard`'s subject, and that governs third-party egress rather than a read), and at
  **run time inside the task** from a `user_id`, never a config serialized into the Celery
  signature. A file whose scan is unfinished is *skipped* by the batch (one file must not fail
  the other 99) and *refused* by the burn-in, which cannot be un-burned. A file taken down
  after dispatch is treated the same way — skipped by the batch, refused by the burn-in (#818).
- **A burned-in-subtitle download is keyed by the caller's redaction policy, in three
  places at once** (#85): the object-storage cache key, the Redis dedup guard
  (`download_prep_guard_key`), and the `variant` field every `download_events` message
  carries and `_download_event_frame` filters on. All three must move together. The cache key
  alone is not enough — the dedup guard collapses concurrent requests for one `(file, mode)`
  into a single build and the channel is per FILE, so two readers whose policies mask
  differently would share one render and the second would receive the first one's video. The
  variant is `export_policy_fingerprint(cfg)`, empty for every audio mode and for any policy
  that masks nothing, so those keys/guards/events are byte-identical to before. It is
  **routing only**: the worker re-resolves the real policy at run time and never trusts it.
- **Both SSE streams go check → subscribe → re-check.** `download_stream` (`files/media_delivery.py`)
  and `bulk_export_stream` (`files/subtitles.py`) read their readiness signal, subscribe to the
  pub/sub channel, then read it **again**. A single check-then-subscribe loses a worker
  completion published in the gap and the stream waits on `get_message` forever (#284 A1.22,
  #334). `test_handler_blocking_io.py` AST-pins the ordering for both.
- **The WS endpoint is `/api/ws`, not `/ws`** — `websockets.router` declares `/ws` and
  `main.py` mounts `api_router` under `settings.API_PREFIX`. A websocket to an unmatched
  path is closed by Starlette's router with a clean **1000**, which reads exactly like the
  app hanging up on you; that is what a test connecting to `/ws` sees.
- **An `Origin` gate runs BEFORE `accept()`** (issue #903): a handshake whose `Origin` is
  neither same-origin nor in `settings.CORS_ORIGINS` is closed with **4403** without ever
  being accepted. The handshake is not subject to the same-origin policy and browsers
  attach cookies to it, while CORS/CSRF middleware here is `BaseHTTPMiddleware`-based and
  does not run on this path — so this is the only thing standing between any web page and
  a visiting user's live event stream. A **missing** `Origin` passes (non-browser clients
  carry no ambient cookie); same-origin passes because `CORS_ORIGINS` is set by no shipped
  compose file and a gate keyed only on it would refuse every production deployment.
  Connection/frame/rate caps are still absent — tracked separately on #903.
- After that gate, the endpoint `accept()`s *before* authenticating (cookie, else a 10 s
  first-message `authenticate` frame), then closes with 4001/4002/4003 — not HTTP status
  codes.
- Never touch `websockets.manager` from sync code; publish with
  `app/utils/websocket_notify.py:send_ws_event` (Redis pub/sub) so all API/worker processes reach
  the connection-owning process. **If the event names a `MediaFile`**, use
  `send_ws_event_for_file(..., file_id=… | file_uuid=… | file_uuids=…)` instead — `send_ws_event`
  itself has no notion of quarantine, and a taken-down file must not be disclosed over a live WS
  push (issue #908). Both `speakers.py::verify_speaker_identification` and `::confirm_speaker_gender`
  also gate on `file_availability.is_unavailable` before mutating anything, so a quarantined file
  404s there exactly like every other resource lookup.
- Middleware order is load-bearing: `ObservabilityMiddleware` is added **last** in `main.py` so
  it runs outermost.
- Exception handling in handlers: an HTTP handler is not a top-level boundary, FastAPI's own
  exception handlers are. Catch only what the try body can raise and log with `exc_info=True`;
  an outage must not read as "no data" (`admin_timing` answers 503 via
  `benchmark_timing.fetch_all_strict`, never 404). The shared "stop migration" clean-up lives in
  `endpoints/migration_stop.py` and reports a failed revoke as `warnings`, not silence.
  WebSocket loops and per-item loops may catch `Exception`, but with `logger.exception`.
