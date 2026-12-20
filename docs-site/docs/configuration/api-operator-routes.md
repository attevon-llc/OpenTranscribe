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
| `/api/files/management/cleanup-orphaned` | POST |
| `/api/files/management/stuck` | GET |
| `/api/search/models/neural/{model_name}/register` | POST |
| `/api/search/repair-indices` | POST |

## Task, file and account operations

Per-task status, administrator file and account actions.

| Route | Methods |
|---|---|
| `/api/admin/users/{user_uuid}` | DELETE |
| `/api/files/batch-extract` | POST |
| `/api/files/{file_uuid}/force` | DELETE |
| `/api/files/{file_uuid}/recover` | POST |
| `/api/tasks/{task_id}` | GET |

## Usage

Per-day usage series.

| Route | Methods |
|---|---|
| `/api/usage/me/daily` | GET |

## Not served by this build

These routes are mounted for deployments that switch on the organizations capability. The open-source build serves no organizations, so they answer `404` here.

| Route | Methods | Who may call it where organizations are on | What it does |
|---|---|---|---|
| `/api/org-admin/gdpr/erase-file/{file_uuid}` | POST | An administrator of the organization | Erases one recording of the caller's own organization, with a receipt. Another organization's recording answers `404`. |
| `/api/org-admin/gdpr/erase-organization` | POST | The organization's owner, after re-entering a password or code and passing `confirm=true` | Schedules the erasure of the whole organization after the grace period. |
| `/api/org-admin/gdpr/erase-user/{user_uuid}` | POST | An administrator of the organization, after re-authenticating | Schedules the erasure of one member's data inside the organization. |
| `/api/org-admin/gdpr/erasures/{ledger_uuid}/receipts` | GET | An administrator of the organization | Reads the receipts of one of the organization's erasures. Another organization's entry answers `404`. |
| `/api/org-admin/ownership/transfer` | POST | The organization's owner | Hands ownership to another administrator of the same organization. |
| `/api/org-admin/support-access` | GET | An administrator of the organization | Lists, by cursor, the support-access grants requested against the organization. |
| `/api/org-admin/support-access/{grant_uuid}/approve` | POST | An administrator of the organization | Approves a pending support-access grant, optionally for a shorter time. |
| `/api/org-admin/support-access/{grant_uuid}/deny` | POST | An administrator of the organization | Denies a pending support-access grant. |
| `/api/org-admin/support-access/{grant_uuid}/uses` | GET | An administrator of the organization | Lists, by cursor, what a grant was used for. |
| `/api/support-access/grants/{grant_uuid}/uses` | GET | The platform administrator who holds the grant, or a super administrator | Lists, by cursor, the uses of one support-access grant. |
| `/api/users/me/support-access` | GET | Any signed-in person | Lists, by cursor, the support-access grants requested against their own workspace. |
| `/api/users/me/support-access/{grant_uuid}/approve` | POST | The owner of the workspace | Approves a pending grant on their own workspace. |
| `/api/users/me/support-access/{grant_uuid}/deny` | POST | The owner of the workspace | Denies a pending grant on their own workspace. |
| `/api/users/me/support-access/{grant_uuid}/uses` | GET | The owner of the workspace | Lists, by cursor, what a grant on their workspace was used for. |
