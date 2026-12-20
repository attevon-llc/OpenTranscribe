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

Maintenance triggers, stuck-file recovery and pipeline timing reads.

| Route | Methods |
|---|---|
| `/api/admin/engine-settings/metrics` | GET |
| `/api/admin/media-duration-backfill` | POST |
| `/api/admin/timing` | GET |
| `/api/admin/timing-summary/recent` | GET |
| `/api/admin/timing/{task_id}` | GET |
| `/api/search/models/neural/{model_name}/register` | POST |
| `/api/search/repair-indices` | POST |

Stuck-file routes:

| Route | Method | Who may call it | What it does | Example | Errors |
|---|---|---|---|---|---|
| `/api/files/management/cleanup-orphaned` | POST | Administrator | Recovers every file stuck mid-processing (6 hour threshold); `dry_run=true` only counts. The name is historical: it never removed orphans. | `curl -X POST -H "Authorization: Bearer $TOKEN" "$BASE/api/files/management/cleanup-orphaned?dry_run=true"` | 401, 403 |
| `/api/files/management/stuck` | GET | Any signed-in user, for the files they may read | Lists files stuck in processing, `limit` (1 to 100, default 50) per page; pass `next_cursor` as `cursor` until it is null. | `curl -X GET -H "Authorization: Bearer $TOKEN" "$BASE/api/files/management/stuck?limit=50"` | 401, 422 |

## Task, file and account operations

Per-task status, administrator file and account actions. `$BASE` is `https://your-host`.

| Route | Method | Who may call it | What it does | Example | Errors |
|---|---|---|---|---|---|
| `/api/admin/users/{user_uuid}` | DELETE | Administrator | Deletes a user and all their data; the removal is scheduled in the erasure ledger. | `curl -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/admin/users/<user_uuid>"` | 400, 401, 403, 404, 409 |
| `/api/files/batch-extract` | POST | Any signed-in user, for files they may edit | Queues topic extraction for many files and answers 202 with a task id. Files the caller may not edit are skipped, never named. | `curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"file_uuids":["<file_uuid>"]}' "$BASE/api/files/batch-extract"` | 400, 401, 403, 503 |
| `/api/files/{file_uuid}/force` | DELETE | Administrator | Moves a file to the trash even while a task runs on it. It is reversible. | `curl -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/files/<file_uuid>/force"` | 401, 403, 404 |
| `/api/files/{file_uuid}/recover` | POST | A user who may edit the file | Retries a stuck file. | `curl -X POST -H "Authorization: Bearer $TOKEN" "$BASE/api/files/<file_uuid>/recover"` | 401, 403, 404 |
| `/api/tasks/{task_id}` | GET | The file owner or an administrator | Status of one task; the id is a task id or `task_<file_uuid>`. Another account's task answers 404. | `curl -X GET -H "Authorization: Bearer $TOKEN" "$BASE/api/tasks/<task_id>"` | 400, 401, 404 |

## Usage

Per-day usage series.

| Route | Method | Who may call it | What it does | Example | Errors |
|---|---|---|---|---|---|
| `/api/usage/me/daily` | GET | Any signed-in user | The caller's LLM token totals per day, `days` 1 to the maximum window (default 30). | `curl -X GET -H "Authorization: Bearer $TOKEN" "$BASE/api/usage/me/daily?days=30"` | 401, 422 |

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
