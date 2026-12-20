---
title: Operator and integration routes
description: "API routes that the web app does not call, for operators and automation: who may call each, what it does, and which routes are not served by this build."
---

These routes have no screen in the web app. They are for an administrator with `curl`, a cron job
or an integration. Every route here needs an administrator session or service token unless its
row says otherwise. The conventions that hold across routes (base path, authentication, errors,
rate limits) are on [API overview](api-overview.md); the full contract is `backend/openapi.json`.

Each group below gets one table: route, who may call it, what it does, a `curl` example with
placeholders and the error codes.

## Erasure and receipts

GDPR erasure by an administrator and its receipts. Erasure is driven by an API call on purpose; the web app never offers it.

| Route | Methods |
|---|---|
| `/api/admin/gdpr/erase-file/{file_uuid}` | POST |
| `/api/admin/gdpr/erase-user/{user_uuid}` | POST |
| `/api/admin/gdpr/erasure-receipt/ignored-indices` | GET/PUT |
| `/api/admin/gdpr/erasures` | GET |
| `/api/admin/gdpr/erasures/{ledger_uuid}/receipts` | GET |

## Maintenance and timing

Maintenance triggers, search model and index operations, and pipeline timing reads. In the examples,
`$TOKEN` is an administrator access token and `$HOST` is the server address.

In a multi-tenant deployment the timing and search routes, which reach every tenant's data, answer `403` to a tenant administrator and need a super administrator. All of these answer `401` without a valid token and `403` when the caller's role is too low. A list
route that pages returns `next_cursor`: pass it back as `cursor` for the next page; `null` ends the
list. A cursor that was not issued by the route answers `422`.

| Route | Methods | Who may call it | What it does and an example | Error codes |
|---|---|---|---|---|
| `/api/admin/media-duration-backfill` | POST | Super administrator | Queues the one-time media duration backfill. `dry_run` is `true` unless you pass `false`; poll the returned `task_id` on `/api/tasks/{task_id}`. `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/admin/media-duration-backfill?dry_run=true"` | 401, 403 |
| `/api/admin/engine-settings/metrics` | GET | Super administrator | Says whether per-worker engine metrics are collected (they are not; use the Prometheus endpoints). `curl -H "Authorization: Bearer $TOKEN" "$HOST/api/admin/engine-settings/metrics"` | 401, 403 |
| `/api/admin/timing` | GET | Administrator, deployment scope | Persisted pipeline timing rows, newest first, one page per call (`limit` 1 to 100, the keyset page ceiling every cursor-paged list shares; `cursor`, at most 512 characters; optional `user_uuid`). `curl -H "Authorization: Bearer $TOKEN" "$HOST/api/admin/timing?limit=50"` | 401, 403, 422 |
| `/api/admin/timing-summary/recent` | GET | Administrator, deployment scope | The same rows reduced to headline durations, with the same paging. `curl -H "Authorization: Bearer $TOKEN" "$HOST/api/admin/timing-summary/recent?limit=50"` | 401, 403, 422 |
| `/api/admin/timing/{task_id}` | GET | Administrator, deployment scope | One task's live Redis markers merged with its persisted row. `curl -H "Authorization: Bearer $TOKEN" "$HOST/api/admin/timing/$TASK_ID"` | 401, 403, 404, 503 |
| `/api/search/repair-indices` | POST | Administrator, deployment scope | Probes the search indices and repairs the unhealthy ones; the speaker index is rebuilt from the database. `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/search/repair-indices"` | 401, 403, 503 |
| `/api/search/models/neural/{model_name}/register` | POST | Administrator, deployment scope | Registers a neural search model from the build's registry with OpenSearch. The wait is bounded at 300 seconds; if it runs out the answer is 500 and the registration may still finish, so call again to find it. The route stays synchronous so the answer carries the model id. `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/search/models/neural/$MODEL_NAME/register"` | 400, 401, 403, 500, 503 |
| `/api/search/models/neural/{model_name}/deploy` | POST | Administrator, deployment scope | Loads a registered model for inference; only registry models are accepted (400 otherwise). `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/search/models/neural/$MODEL_NAME/deploy"` | 400, 401, 403, 404, 500, 503 |
| `/api/search/models/neural/{model_name}/undeploy` | POST | Administrator, deployment scope | Unloads a model to free memory; it stays registered; only registry models are accepted (400 otherwise). `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/search/models/neural/$MODEL_NAME/undeploy"` | 400, 401, 403, 404, 500, 503 |
| `/api/files/management/cleanup-orphaned` | POST | Administrator | Recovers every file stuck mid-processing (6 hour threshold); `dry_run=true` only counts. The name is historical: it never removed orphans. `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/files/management/cleanup-orphaned?dry_run=true"` | 401, 403 |
| `/api/files/management/stuck` | GET | Any signed-in user, for the files they may read | Lists files stuck in processing, read-only (it repairs nothing), `limit` (1 to 100, default 50) per page; pass `next_cursor` as `cursor` until it is null. `curl -H "Authorization: Bearer $TOKEN" "$HOST/api/files/management/stuck?limit=50"` | 401, 422 |

## Task, file and account operations

Per-task status, administrator file and account actions. `$HOST` is the server address.

| Route | Method | Who may call it | What it does | Example | Errors |
|---|---|---|---|---|---|
| `/api/admin/users/{user_uuid}` | DELETE | Administrator | Deletes a user and all their data; the removal is scheduled in the erasure ledger. | `curl -X DELETE -H "Authorization: Bearer $TOKEN" "$HOST/api/admin/users/<user_uuid>"` | 400, 401, 403, 404, 409 |
| `/api/files/batch-extract` | POST | Any signed-in user, for files they may edit | Queues topic extraction for many files and answers 202 with a task id. Files the caller may not edit are skipped, never named. | `curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"file_uuids":["<file_uuid>"]}' "$HOST/api/files/batch-extract"` | 400, 401, 403, 503 |
| `/api/files/{file_uuid}/force` | DELETE | Administrator | Moves a file to the trash even while a task runs on it. It is reversible. | `curl -X DELETE -H "Authorization: Bearer $TOKEN" "$HOST/api/files/<file_uuid>/force"` | 401, 403, 404 |
| `/api/files/{file_uuid}/recover` | POST | A user who may edit the file | Retries a stuck file. | `curl -X POST -H "Authorization: Bearer $TOKEN" "$HOST/api/files/<file_uuid>/recover"` | 401, 403, 404 |
| `/api/tasks/{task_id}` | GET | The file owner or an administrator | Status of one task; the id is a task id or `task_<file_uuid>`. Another account's task answers 404. | `curl -X GET -H "Authorization: Bearer $TOKEN" "$HOST/api/tasks/<task_id>"` | 400, 401, 404 |

## Usage

Per-day usage series.

| Route | Method | Who may call it | What it does | Example | Errors |
|---|---|---|---|---|---|
| `/api/usage/me/daily` | GET | Any signed-in user | The caller's LLM token totals per day, `days` 1 to the maximum window (default 30). | `curl -X GET -H "Authorization: Bearer $TOKEN" "$HOST/api/usage/me/daily?days=30"` | 401, 422 |

## Not served by this build

These routes are mounted for deployments that switch on the organizations capability. The open-source build serves no organizations, so they answer `404` here.

| Route | Methods |
|---|---|
| `/api/org-admin/gdpr/erase-file/{file_uuid}` | POST |
| `/api/org-admin/gdpr/erase-organization` | POST |
| `/api/org-admin/gdpr/erase-user/{user_uuid}` | POST |
| `/api/org-admin/gdpr/erasures/{ledger_uuid}/receipts` | GET |
| `/api/org-admin/ownership/transfer` | POST |
| `/api/org-admin/support-access` | GET |
| `/api/org-admin/support-access/{grant_uuid}/approve` | POST |
| `/api/org-admin/support-access/{grant_uuid}/deny` | POST |
| `/api/org-admin/support-access/{grant_uuid}/uses` | GET |
| `/api/support-access/grants/{grant_uuid}/uses` | GET |
| `/api/users/me/support-access` | GET |
| `/api/users/me/support-access/{grant_uuid}/approve` | POST |
| `/api/users/me/support-access/{grant_uuid}/deny` | POST |
| `/api/users/me/support-access/{grant_uuid}/uses` | GET |
