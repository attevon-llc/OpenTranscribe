# api: files, export, tasks and lifecycle-gate route detail

Detail moved out of `backend/app/api/CLAUDE.md`. The one-line rules stay there.

## Upload failure boundary (#905)

The boundary is the commit of the row with its `storage_path`. Before that commit (bad MIME,
magic-byte mismatch, oversized, object never landed) delete the row; both
`files/upload.py::process_file_upload` (legacy multipart) and
`files/complete_upload.py::complete_upload` (presigned) agree. At or after it the bytes are in
object storage and the row is real, so a dispatch failure must NEVER delete it: persist
`status=ERROR` plus `last_error_message`, invalidate the file-list cache, and re-raise unchanged
(so `ASRConfigurationError` still reaches `main.py`'s `OpenTranscribeError` handler as 503 with
the real message). Both routes use
`services/files/upload_dispatch.py::dispatch_upload_pipeline_or_mark_error` so this cannot drift.
Before the fix a broad `except Exception` deleted the row and leaked the object, and the
presigned route left a non-`ASRConfigurationError` failure at PENDING forever, invisible to
`orphan_upload_sweeper`, which deliberately skips a PENDING row whose object exists.

`POST /files` holds no transaction while the bytes move (audit H5): the row is committed as
`pending` and the session CLOSED (`_open_upload_record`), the object is uploaded, and a second
short transaction records `storage_path` (`_finish_upload_record`). A pre-storage failure cannot
roll back, so `_discard_upload` deletes the row, and the object too when it had landed. Read
every id you need (`current_user.id`) before the first commit; the close detaches the request's
objects. Bytes are read from Starlette's own spool (`UploadFile.file`), never copied.

A size check inside an `UploadFile` handler is too late to protect the disk (#999): FastAPI
spools the whole multipart body first. The ceiling for `POST /files` and the speaker-profile
avatar upload is enforced while the body streams by `middleware/upload_limit.py`
(Content-Length first, then a running count, 413). A new route that accepts an `UploadFile`
needs an entry there. The `POST /files` ceiling is `MAX_UPLOAD_BYTES` plus a framing allowance,
never lower, because the browser falls back to that route for files the presigned flow could not
take. Presigned PUT / multipart never carry bytes through the API.

## Export is a transcript read surface (#85)

`GET /files/{uuid}/export` (subtitle formats included; the separate `/subtitles` route is gone)
is gated like a read. `SubtitleService` masks with the segment's **cached** spans
(`seg.redactions or []`), so on a file whose detection scan never ran, is queued or is mid-flight
the export would write the **raw transcript to disk**. The endpoint calls `_redaction_pending`
(`files/redaction_gate.py`, the same call the detail and segments endpoints use) and answers
**409** when it is True. Not 503: that code is taken by "the policy could not be resolved", a
different problem (the *file* is not ready). Deliberately not an on-demand inline scan: a cold
PII model load is ~10 s on a download request.

The two sibling export paths are covered too: `build_subtitle_archive`
(`services/captions/subtitle_service.py`, the `POST /files/bulk-export/prepare` ZIP via
`tasks/files/media_download.py`) and the burned-in-subtitle render in `video_processing_service`.
Both used to call the generators with **no redaction config** and exported unmasked regardless of
policy, including under the admin `force_export_redacted` floor. `cfg=None` meant "redaction
disabled", indistinguishable from "the caller forgot", so the parameter is now **required and
non-optional** on both and a disabled policy is a config whose `enabled` is False.

Whose policy and when: `services/redaction/export_policy.py`. The **requesting user** (like the
single-file endpoint; the file owner is `llm_guard`'s subject, which governs third-party egress,
not a read), resolved at **run time inside the task** from a `user_id`, never a config serialized
into the Celery signature. A file whose scan is unfinished is *skipped* by the batch (one file
must not fail the other 99) and *refused* by the burn-in, which cannot be un-burned. A file taken
down after dispatch is treated the same way (#818).

A burned-in-subtitle download is keyed by the caller's redaction policy in THREE places that
must move together: the object-storage cache key, the Redis dedup guard
(`download_prep_guard_key`), and the `variant` field every `download_events` message carries and
`_download_event_frame` filters on. The dedup guard collapses concurrent requests for one
`(file, mode)` and the channel is per FILE, so two readers whose policies mask differently would
otherwise share one render. The variant is `export_policy_fingerprint(cfg)`, empty for every
audio mode and for any policy that masks nothing. It is routing only: the worker re-resolves the
real policy and never trusts it.

## SSE: check, subscribe, re-check

`download_stream` (`files/media_delivery.py`) and `bulk_export_stream` (`files/subtitles.py`)
read their readiness signal, subscribe to the pub/sub channel, then read it **again**. A single
check-then-subscribe loses a completion published in the gap and the stream waits on
`get_message` forever (#284 A1.22, #334). `test_handler_blocking_io.py` AST-pins the ordering.

## Tasks

`GET /tasks` and `GET /tasks/{task_id}` read the `task` table (#431) and accept TWO id forms.
Issue #76 had repointed both at `MediaFile` while every writer stayed on `task`, so `progress` was a
hardcoded `0.0 / 0.5 / 1.0`, `error_message` a literal and `task_type` always `"transcription"`
(`TasksGrid.svelte` rendered a permanently half-full bar). Both now join the file's real task
row (`active_task_id` first, else the newest), so ids are **real Celery ids** and feed
`POST /tasks/system/recover-task/{task_id}` directly. A file with no task row yet keeps the
legacy `task_<media_file_id>` id and reports `progress` `0.0`/`1.0` with the file's own
`last_error_message`; **never reintroduce a synthesized mid-point.** `get_task` accepts either
form. `GET /tasks/progress/active` (Redis `ProgressTracker`) stays the live per-stage feed.
`list_tasks` does not swallow exceptions into an empty page (a failed query is a 500: an empty
200 reads as "no tasks"). It has a `status` **query param that shadows `fastapi.status`**, so
raise with a literal code inside that handler.

`POST /files/management/cleanup-orphaned` does not clean up orphans: it runs
`check_for_stuck_files` plus `recover_stuck_file` (bulk stuck-file recovery). Real orphan cleanup
is `POST /admin/data-integrity`. The **path stays** (runbooks and cron call it); the response is
exactly `stuck_files_found`, `recovered`, `errors`, `dry_run` (the dead `marked_orphaned` counter
is gone). Do not re-add an orphan counter. `files/management.py` also enforces admin via an
**inline** `is_admin` check on two handlers, which a dependency-based authz audit will not see.

## Lifecycle gate: `get_current_active_user`, never `get_current_user` (#431)

`tests/unit/startup/test_lifecycle_gate_coverage.py` walks every route's real dependency tree.
`get_current_user` answers "is this credential valid?"; the lifecycle gate (deactivated,
unapproved, rejected, expired, `must_change_password`, unacknowledged banner) lives only in
`get_current_active_user`, so depending on the credential layer opts a route out of all of it.
30 routes did, including `deps_context.get_current_context`, the entry point for ~100 routes (an
expired or force-password-change org admin could reach `POST /org-admin/gdpr/erase-organization`).
`get_current_admin_user` and `get_current_active_superuser` chain through the gate.

Routes that are the remedy for their own gate need no waiver: the exemption is a route-template
check inside the gate (`PASSWORD_CHANGE_EXEMPT_PATHS` / `BANNER_EXEMPT_PATHS`), so
`PUT /users/me` and `POST /auth/banner/acknowledge` depend on the gate and are let through. Only
three waivers are legitimate, listed with reasons in that test: `GET /auth/me` (the SPA reads
`must_change_password` off it), `POST /auth/logout/all` (self-revocation must work from any
state), and `GET /auth/flower-authz` (calls the gate in-body and normalizes every denial to 401,
because nginx `auth_request` forwards a 403 verbatim and treats only 401 as unauthenticated).

## WebSocket

- **The endpoint is `/api/ws`, not `/ws`**: `websockets.endpoint.router` declares `/ws` and
  `main.py` mounts `api_router` under `settings.API_PREFIX`. A websocket to an unmatched path is
  closed by Starlette with a clean **1000**, which reads like the app hanging up.
- **An `Origin` gate runs BEFORE `accept()`** (#903): a handshake whose `Origin` is neither
  same-origin nor in `settings.CORS_ORIGINS` is closed with **4403** unaccepted. The handshake is
  not subject to the same-origin policy, browsers attach cookies to it, and the CORS/CSRF
  middleware (`BaseHTTPMiddleware`-based) does not run here, so this is the only thing between
  any web page and a visiting user's event stream. A **missing** `Origin` passes (non-browser
  clients carry no ambient cookie); same-origin passes because no shipped compose file sets
  `CORS_ORIGINS`. Connection/frame/rate caps are still absent (tracked on #903).
- After the gate the endpoint `accept()`s *before* authenticating (cookie, else a 10 s
  first-message `authenticate` frame), then closes with 4001/4002/4003, not HTTP codes.
- Overload while authenticating the handshake closes `1013 "Server busy"` (RFC 6455 7.4.1),
  never 4003 (the SPA treats 4003 as a bad credential): `_try_authenticate_token` calls
  `reraise_db_overload` first. The per-user and per-process socket caps are per process: total
  = `UVICORN_WORKERS x UVICORN_LIMIT_CONCURRENCY`. `core/loop_lag.py` exports
  `event_loop_lag_seconds`.
- `GET /chat/conversations/{uuid}/messages` drops (and logs once per request) a stored citation
  that no longer validates instead of failing the list.
