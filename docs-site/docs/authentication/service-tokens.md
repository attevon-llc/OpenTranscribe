---
sidebar_label: Service tokens
---

# Service tokens for API clients

A **service token** lets a program (a transcription client, an ingest script, an integration)
call a small set of API routes without a person signing in. It can do less than a person: it
holds only the scopes it was issued, it expires, it can be revoked at any time, and it has its own
rate and job limits.

The **Service tokens** tab of Settings → Authentication drives the admin API below
(super_admin); the API can be used directly with a super_admin session.

## Service accounts

![/settings > Authentication > Service tokens: Token list with status chips](/img/screenshots/auth/auth-service-tokens.png)

Tokens belong to a **service account**, not to a person. A service account:

- cannot sign in by any method: no password, no MFA, no sessions, no IdP linking;
- always has the role `user`; it cannot be promoted, and a database constraint enforces that;
- owns the files it uploads, exactly like a person owns theirs, and reads only those files
  (never shared or public files of anyone else);
- is never a share or group target, never offered by user search, invisible to SCIM, and is
  never sent email (its address is in the reserved `.invalid` domain, RFC 6761);
- appears in Settings → User Management, where it can be renamed, deactivated or deleted. Deactivating it
  stops all its tokens at once; deleting it deletes its tokens and, like any account deletion,
  its files.

Only a **super_admin** creates service accounts and issues tokens (the same tier as SCIM tokens).

## Scopes

| Scope | Routes |
|---|---|
| `media:submit` | `POST /api/files/prepare`, `POST /api/files` |
| `media:read` | `GET /api/files/{uuid}`, `GET /api/files/{uuid}/captions`, `GET /api/files/{uuid}/segments` |
| `media:delete` | `DELETE /api/files/{uuid}`, `DELETE /api/files/{uuid}/purge` |

Every other route refuses a service token with 403 `service_token_route_not_permitted`, including
routes added in later releases: a route is closed to service tokens unless it explicitly declares
a scope. Routes that also work without signing in treat a service token as anonymous, and the
notification WebSocket (`/api/ws`) closes with 4003; poll `GET /api/files/{uuid}` instead.

The names `media:stream` and `media:live-read` are reserved for live transcription and are not
issued yet.

## Issue a token

```bash
# 1. Create the service account (super_admin session cookie or bearer JWT)
curl -X POST https://ot.example.com/api/admin/service-accounts \
  -H "Authorization: Bearer $ADMIN_JWT" -H "Content-Type: application/json" \
  -d '{"name": "Archive ingest"}'

# 2. Issue a token to it
curl -X POST https://ot.example.com/api/admin/service-accounts/$ACCOUNT_UUID/tokens \
  -H "Authorization: Bearer $ADMIN_JWT" -H "Content-Type: application/json" \
  -d '{"name": "ingest-prod", "scopes": ["media:submit", "media:read", "media:delete"],
       "expires_in_days": 90, "rate_limit_per_minute": 120, "max_concurrent_jobs": 2}'
```

The answer carries `token`, for example `otst_0190a5b27c1d7e3f8a9b0c1d2e3f4a5b_<43 characters>`.
**It is shown once.** Only a SHA-256 digest is stored; a lost token cannot be recovered, only
replaced. Secret scanners can match the format with
`otst_[0-9a-f]{32}_[A-Za-z0-9_-]{43}`; the 32 hex characters are the token's public id, which
the admin API and the audit log show.

| Field | Default | Bounds |
|---|---|---|
| `expires_in_days` | 90 | 1 to 365 (there is no token without an expiry) |
| `rate_limit_per_minute` | 120 | 1 to 6000 |
| `max_concurrent_jobs` | 2 | 1 to 50 |

## Use a token

Send it as `Authorization: Bearer <token>` (RFC 6750). It is accepted only in that header, never
from a cookie. The whole consumer flow:

```bash
H="Authorization: Bearer $OTST"
# Reserve a file record
curl -X POST https://ot.example.com/api/files/prepare -H "$H" -H "Content-Type: application/json" \
  -d '{"filename": "meeting.wav", "file_size": 1048576, "content_type": "audio/wav"}'
# Upload the bytes (X-File-ID from the answer above; skip the LLM summary if you do not need it)
curl -X POST https://ot.example.com/api/files -H "$H" -H "X-File-ID: $FILE_ID" \
  -H "X-Skip-Summary: true" -F "file=@meeting.wav"
# Poll until status is "completed"
curl https://ot.example.com/api/files/$FILE_UUID -H "$H"
# Fetch the results
curl https://ot.example.com/api/files/$FILE_UUID/captions -H "$H"
curl https://ot.example.com/api/files/$FILE_UUID/segments -H "$H"
# Delete: move to the trash, then purge
curl -X DELETE https://ot.example.com/api/files/$FILE_UUID -H "$H"
curl -X DELETE https://ot.example.com/api/files/$FILE_UUID/purge -H "$H"
```

Notes for clients:

- **Deleting is two calls.** `DELETE /api/files/{uuid}` moves a finished file to the trash (an
  unfinished upload is destroyed at once); `DELETE .../purge` (202) erases it. `media:delete`
  grants both. A purge answers **409** when the file is under a legal hold or a takedown: treat it
  as "kept on purpose", do not retry.
- `GET .../captions` answers **409** while the file's redaction scan is still running; retry later.
- Uploads above the deployment's `MAX_UPLOAD_BYTES` answer **413**.
- An upload you abandon after `/prepare` counts against `max_concurrent_jobs` until you
  `DELETE` it or the orphan sweeper removes it.
- **Legal documents:** when the deployment requires users to accept legal documents before
  processing, a service account has accepted none and its uploads are refused with that gate's
  error. There is no per-request bypass in this release.

## Errors

| Status | `detail.code` | When |
|---|---|---|
| 401 | `service_token_invalid` | malformed, unknown, or wrong secret (one answer for all three) |
| 401 | `service_token_expired` | past `expires_at` |
| 401 | `service_token_revoked` | revoked, or rotated with no grace |
| 401 | `service_token_owner_inactive` | the service account is deactivated |
| 403 | `service_token_route_not_permitted` | the route is not open to service tokens |
| 403 | `service_token_scope_required` | the token lacks the route's scope (`detail.required_scopes`) |
| 429 | `service_token_rate_limited` | over `rate_limit_per_minute`; `Retry-After` in seconds |
| 429 | `service_token_concurrency_limit` | a submit while `max_concurrent_jobs` files are in flight (`detail.limit`, `detail.in_flight`); `Retry-After: 30` |

The expired, revoked and owner-inactive reasons are given only to a caller holding the correct
secret. 401 answers carry `WWW-Authenticate: Bearer error="invalid_token"`, the scope 403 carries
`WWW-Authenticate: Bearer error="insufficient_scope", scope="..."` (RFC 6750 section 3.1). The
in-flight limit is a soft cap: two simultaneous submits can both pass the count.

## Rotate and revoke

```bash
# Replace a token; the old one keeps working for the grace period (0 to 168 hours, default 24)
curl -X POST https://ot.example.com/api/admin/service-accounts/$ACCOUNT_UUID/tokens/$TOKEN_UUID/rotate \
  -H "Authorization: Bearer $ADMIN_JWT" -H "Content-Type: application/json" \
  -d '{"grace_period_hours": 24, "expires_in_days": 90}'
# Revoke at once (idempotent)
curl -X DELETE https://ot.example.com/api/admin/service-accounts/$ACCOUNT_UUID/tokens/$TOKEN_UUID \
  -H "Authorization: Bearer $ADMIN_JWT"
```

A revocation is checked in the database on every request, so it takes effect on the token's very
next call. `GET /api/admin/service-accounts` and `GET .../{account_uuid}/tokens` list accounts
and tokens (cursor paging: pass `next_cursor` back as `cursor`; `limit` 1 to 200) with each
token's status (`active`, `expiring_soon` within 14 days, `expired`, `revoked`, `rotated`) and
`last_used_at` (updated at most once a minute). Lists never show a token or its digest.

## Audit and monitoring

Creating an account, and issuing, rotating and revoking a token, are audited
(`admin.service_account.create`, `admin.service_token.create`, `.rotate`, `.revoke`) with the
super_admin as actor and the service account as target. A refused token whose record exists is
audited as `auth.service_token.refused` with the reason and route, at most 10 events per token
per minute so a looping client cannot flood the audit log. No audit event or log line contains a
token. The Prometheus counter `service_token_requests_total{outcome}` counts every outcome.
