# Plan: scoped, revocable service tokens (issue #1393)

- Issue: <https://github.com/attevon-llc/OpenTranscribe/issues/1393> (milestone v0.8.0)
- Branch / worktree: `feat/1393-service-tokens` at `.claude/worktrees/1393-service-tokens`, based on `release/v0.7.0`
- Written: 2026-12-04, planning pass only. No code was changed. Every `file:line` below was read on this branch.
- Executor: a fresh implementation agent with no memory of the planning conversation. Read this whole file,
  then the nested `CLAUDE.md` files it names, before the first commit.

## 1. Summary

Add a machine-to-machine credential that can do less than a person:

- A **service account** is a `user` row with `auth_type = 'service'`. It cannot sign in by any method, has no
  password, no MFA, no sessions, role `user` only (database CHECK), and appears in the admin user list with a badge.
  Ordinary per-user ownership isolates its files from everyone else's.
- A **service token** belongs to one service account. Wire format `otst_<public id>_<secret>`, sent as
  `Authorization: Bearer <token>` (RFC 6750 section 2.1). Only a SHA-256 digest is stored; the plaintext is returned
  once, by the create (or rotate) response.
- **Scopes** `media:submit`, `media:read`, `media:delete` are declared per route with FastAPI `Security(...,
  scopes=[...])` and checked in `get_current_user` through `SecurityScopes`, the documented FastAPI pattern. A route
  that declares no scope refuses every service token, so new routes are closed by default. A generated route sweep
  proves it.
- **Lifecycle:** super_admin creates, lists, rotates and revokes. Mandatory expiry (default 90 days, max 365),
  `last_used_at`, revocation checked in the database on every request, audit events for create, rotate, revoke and
  refusals.
- **Limits:** a per-token request rate (slowapi's own `limits` strategy over the shared Redis storage) and a per-token
  cap on in-flight jobs for submit routes, both answered 429 with `Retry-After`.

## 2. Non-goals

- User-created personal access tokens. Only an administrator issues tokens, only to service accounts.
- OAuth 2.0 client registration, client credentials grant, token introspection endpoint.
- The MCP server (#560). It can later reuse the token type and add scopes.
- The presigned upload flow (`POST /files/complete`, multipart routes) and URL ingest. The consumer uses
  `/files/prepare` + `POST /files`; opening more routes later is one `Security` declaration plus one row in the
  route table (section 9.4).
- Per-service-account transcription, LLM or ASR settings UI. The account runs on deployment defaults, plus the
  per-request headers `POST /files` already reads (speaker counts, `X-Skip-Summary`).
- Organization (multi-tenant) membership for service accounts. They are always personal scope.
- A checksum segment in the token (GitHub's CRC32). Not promised to the consumer; the fixed-length regex is enough
  for secret scanners.

## 3. Decisions at a glance, and changes to the promised names

All promised names are kept: `Authorization: Bearer`, `otst_<public id>_<secret>`, a non-interactive service account,
the three scopes, closed by default, 401 / 403 / 429 + `Retry-After`, expiry default 90 d and max 1 y, last-used,
audit of create / revoke / refusal.

**Two clarifications the consumer must hear (not renames):**

1. **Deleting a file is two calls.** `DELETE /api/files/{uuid}` moves a completed file to the **trash** (issue #1101,
   `backend/app/api/endpoints/files/cancel_upload.py:24-41`); only an unfinished upload is destroyed at once. To
   erase, the consumer then calls `DELETE /api/files/{uuid}/purge` (202, `files/trash.py:136-166`). `media:delete`
   grants both. A legal hold or takedown answers 409 on purge; the consumer must treat 409 as "kept on purpose".
   We do not add a second, purge-immediately delete path for service accounts (root `CLAUDE.md`: never two paths
   for one job).
2. **`<public id>` is the token row's UUID in 32-character lowercase hex** (no hyphens). One public id per row, the
   same one the admin API uses; no second identifier column.

Other decisions, made by industry practice (each is argued in its section):

| Topic | Decision |
|---|---|
| Account marker | `auth_type = 'service'` (new value in `DB_ADMITTED_AUTH_TYPES`, not in `VALID_AUTH_TYPES`), plus a shape CHECK |
| Admin tier | super_admin (same tier and capability as SCIM tokens: an integration credential is infrastructure) |
| Hash | SHA-256 over the full token string, constant-time compare after an indexed lookup by UUID |
| Scope mechanism | FastAPI `SecurityScopes` on `get_current_user`; `Security(...)` on every auth path of an opened route |
| Optional-auth routes | a service token is anonymous there (never a principal, never offered to external verifiers) |
| WebSocket `/api/ws` | refused (close 4003); the consumer polls |
| Check order | authenticate (401) -> rate limit (429) -> scope (403) -> concurrency, submit only (429) |
| Legal processing gate | no bypass; owner question 1 (section 20) |
| Migration | `v473_add_service_tokens` (re-derive the head first, section 6.4) |

## 4. How requests authenticate today (findings)

### 4.1 The dependency chain

- `oauth2_scheme = OAuth2PasswordBearer(tokenUrl=".../auth/token", auto_error=False)`
  (`backend/app/api/endpoints/auth/dependencies.py:52`) extracts the `Authorization: Bearer` value.
- `get_current_user` (`dependencies.py:123-212`): header token first, then the httpOnly cookie (`:139-140`); offers the
  token to registered external verifiers (cloud seam) first (`:151`), then decodes the local JWT, checks `exp`, the
  `type == access` purpose binding (`:186`), and the revocation verdict (JTI blacklist + per-user epoch,
  `token_service.access_token_revoked`, `:194`), loads the user by UUID (`_load_token_user`, `:55-120`, which sets
  `request.state.user_id` / `org_id` at `:85-86`) and ends its read transaction (`:211`).
- `get_current_active_user` (`dependencies.py:215-262`) applies the lifecycle gates in this order: inactive (400),
  proxy identity consistency, approval, account expiry, login banner, forced password change
  (`api/endpoints/auth/lifecycle_gates.py:139, :244, :437, :299`). `get_current_admin_user` (`:380`) and
  `get_current_active_superuser` (`:399`) chain through it.
- `get_base_context` / `get_current_context` (`backend/app/api/deps_context.py:86, :175`) chain through
  `get_current_active_user` and build `RequestContext(user, org_id, org_role, bypass)`. `refuse_under_support_grant`
  (`:189`) depends on `get_current_context`.
- `get_optional_current_user` (`dependencies.py:265-377`) parses the header itself (`:286-292`), offers it to external
  verifiers (`:304-333`), and returns `None` (anonymous) on any failure.
- The WebSocket handshake (`backend/app/api/websockets.py:499`) also offers the token to external verifiers first
  (`:511-513`), then verifies a local JWT.
- MFA is enforced only at sign-in (`api/endpoints/auth/login_completion.py:149` `_check_mfa_requirement`); there is
  no per-request MFA gate. Approval state is `user.approval_status` (`auth/approval.py`). PKI, proxy, LDAP, OIDC and
  SAML all end in a session for a `user` row; the only route to a session is a password or IdP sign-in followed by a
  JWT mint (`auth/direct_auth.py:47` `create_access_token`, `auth/refresh_tokens.py:87` `create_refresh_token`,
  callers `login_completion.py:220`, `auth/proxy.py:130`, `services/account_security_service.py:219`).

**Where the service-token path plugs in:** at the top of `get_current_user`, before the external-verifier seam and
before the cookie fallback. Every authenticated route reaches `get_current_user` (directly or through
`get_current_active_user` / the contexts; `tests/unit/test_lifecycle_gate_coverage.py` enforces that ordinary routes
go through `get_current_active_user`), so every route sees the same identity: the service account's `User` row. The
lifecycle gates, the contexts, tenant scoping and ownership checks then run unchanged.

Three sites hand a raw bearer string to external verifiers today: `get_current_user` (`dependencies.py:151`),
`get_optional_current_user` (`:304`), `websockets._try_authenticate_token` (`websockets.py:511`). All three must
short-circuit on the `otst_` prefix **before** that seam, or a cloud edition's verifier would receive our secret.

### 4.2 Existing precedent: SCIM bearer tokens

`backend/app/services/scim_token_service.py` (SHA-256 digest at rest, plaintext once, `last_used_at`, one-way
revocation), `models/scim_token.py`, `api/endpoints/scim/auth.py:251-296` (bearer only, cookies ignored on purpose,
`WWW-Authenticate: Bearer realm=...` on 401), `api/endpoints/admin_scim_tokens.py` (super_admin CRUD, audit
`ADMIN_SETTINGS_CHANGE`), UI `frontend/src/components/settings/SCIMTokenSettings.svelte`. Service tokens follow this
shape. The difference that forces a service account: SCIM routes form a separate surface with their own dependency
(`require_scim_token`), while service tokens must reach ordinary `/api/files` routes, which are written against a
`User`.

### 4.3 Scope mechanism: FastAPI `SecurityScopes`

There is no existing per-route permission or scope mechanism (searched `SecurityScopes|security_scopes|scopes=`;
only role dependencies and `require_capability`, `api/capability_dependency.py:17`, which is a feature switch). The
documented FastAPI pattern fits exactly
(<https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/>): the base dependency declares a `SecurityScopes`
parameter and receives the union of scopes declared by every `Security(dep, scopes=[...])` on the path from the route
down to it.

Verified on the pinned FastAPI 0.136.3 (`fastapi/dependencies/models.py:47-82`, and a throwaway script run during
planning):

- `security_scopes: SecurityScopes = _NO_SCOPES` (a default) is still injected, so the existing direct callers that
  pass keyword arguments keep working (`api/endpoints/auth/mfa_enrollment.py:271`, `auth/profile.py:50`, tests).
- The dependency cache key includes the scopes once a dependency uses them, so a route whose auth paths all declare
  the same scopes resolves `get_current_user` once; a sibling `Depends(get_current_active_user)` on the same route
  resolves it again with **no** scopes and therefore refuses a service token. That is the fail-closed direction; the
  declaration-consistency test (section 17) keeps it from surprising an author.

### 4.4 CSRF, refresh tokens, sessions

- `middleware/csrf.py:129-131` skips CSRF for any request carrying `Authorization: Bearer`. Correct for service tokens
  (no ambient credential). `get_current_user` never falls back to the cookie when a header token exists, so a forged
  browser request cannot ride a bad header into a cookie session. No change.
- A session is a `refresh_token` row (`backend/app/auth/CLAUDE.md`, "A session IS a refresh_token row"). Service
  tokens create no such row, so they never count against `MAX_CONCURRENT_SESSIONS`, the `session.cap_sweep`, idle or
  absolute timeouts, or the per-user revocation epoch. Revocation of a service token is its own `revoked_at` column.
- The AC-2 inactivity sweep never disables a NULL `last_login_at`
  (`services/account_lifecycle_service.py:20, :135-138`). Service tokens must never stamp `last_login_at`; they stamp
  `service_token.last_used_at`. Mandatory token expiry is the inactivity control for this credential.

### 4.5 First-run wizard, seats, counts, legal acceptance

- First-run wizard only inspects the caller's own credential (`api/endpoints/first_run_wizard.py:45`). No change.
- Community has no seat or user limit (`core/capabilities.py:161` `"organizations": False`); telemetry counts no users
  (`services/telemetry.py`). No change.
- Login banner (AC-8) and forced password change are human controls; both gates exempt service accounts (section 8.5).
- Legal processing gate: the subject is the file's owner (`app/legal/processing_gate.py:1-23`,
  `require_processing_allowed` at `:232`, called by `/files/prepare` and `POST /files`). With required documents
  configured, a service account has accepted nothing and its uploads are refused with the gate's existing error.
  Community default is no required documents. See owner question 1.

## 5. Documented patterns and libraries used

| Need | Source | How it is used |
|---|---|---|
| Bearer transport, 401/403 headers | RFC 6750 sections 2.1, 3, 3.1 | `WWW-Authenticate: Bearer error="invalid_token"` on 401, `error="insufficient_scope", scope="..."` on 403 |
| Scope syntax | RFC 6749 section 3.3 | space-free `resource:action` tokens |
| Per-route scopes | FastAPI "OAuth2 scopes" (link above) | `SecurityScopes` in `get_current_user`; `scopes=` on `oauth2_scheme` for the OpenAPI document |
| Secret generation | Python `secrets.token_urlsafe(32)` (docs: 32 bytes is the recommended default) | 256-bit secret, 43 base64url chars |
| Hash at rest | NIST SP 800-63B section 5.1.2.2 (look-up secrets with at least 112 bits of entropy SHALL be hashed with an approved one-way function; salting and key stretching are for lower-entropy secrets); OWASP Password Storage Cheat Sheet (slow hashes target low-entropy passwords); GitHub, "Behind GitHub's new authentication token formats" (2021: prefixed, high-entropy tokens stored hashed) | `hashlib.sha256`, FIPS 180-4 approved, already used for SCIM tokens under `FIPS_MODE` |
| Constant-time compare | Python `hmac.compare_digest` | digest comparison after the lookup by UUID |
| Rate limiting | slowapi 0.1.10 (already the app limiter, `api/rate_limit.py:189-256`) and its engine `limits` 5.8.0, `MovingWindowRateLimiter.hit` / `get_window_stats` (<https://limits.readthedocs.io/en/stable/strategies.html>) | `limiter.limiter` (slowapi's public accessor for the strategy over the shared Redis storage, with its fallback) keyed per token |
| 429 + Retry-After | RFC 6585 section 4, RFC 9110 section 10.2.3; OWASP API Security Top 10 2023 API4 (unrestricted resource consumption) | same body shape and header as `rate_limit_exceeded_handler` (`api/rate_limit.py:351-399`) |
| Reserved address | RFC 2606 / RFC 6761 (`.invalid` never resolves) | service account email `service-<uuid hex>@service-account.invalid` |
| Fair GPU share | existing `services/transcription_fairness.py` (Celery Redis priorities) | service accounts are users, so their backlog is already demoted behind other users' work |

**Custom code and its justification.** No library verifies an opaque, database-backed bearer token inside FastAPI's
dependency tree; the token resolver is about 80 lines on top of the primitives above, following the SCIM precedent.
The concurrency cap is a count query reusing an existing index (no library models "jobs in flight for this owner").
The audit throttle reuses `limits`. Nothing else is hand-rolled.

## 6. Data model and migration

### 6.1 `user` changes

- `core/auth_types.py`: add `AUTH_TYPE_SERVICE = "service"` and append it to `DB_ADMITTED_AUTH_TYPES` (`:55-62`).
  **Do not** add it to `VALID_AUTH_TYPES` (`:26-33`): that list is what an administrator may assign through
  `UserCreate` / `UserUpdate` (`schemas/user.py:88, :141`), invitations (`schemas/invitation.py:42`) and
  `users.py:95`, so a service account can only be made by the service-account service. Update both docstrings to
  say so. `local_password_allowed` (`auth/utils.py:12`) already refuses any unlisted type ("fails closed"), and
  `mfa_tokens.py:104` already denies local MFA setup to it.
- New CHECK `ck_user_service_account_shape` on `user`:
  `auth_type <> 'service' OR (role = 'user' AND hashed_password = '!EXTERNAL_AUTH_NO_LOCAL_PASSWORD!' AND
  allow_local_fallback = false AND ldap_uid IS NULL AND oidc_subject IS NULL AND saml_subject IS NULL AND
  pki_subject_dn IS NULL AND external_id IS NULL AND external_org_id IS NULL)`.
  The sentinel is `auth/constants.py:223` `EXTERNAL_AUTH_NO_PASSWORD`; render the CHECK body from that constant in a
  helper beside `auth_type_check_sql` (`core/auth_types.py:65`) so model and migration share one source. This makes
  "a service account can hold a password, a role or an IdP identity" impossible in the database, not only in code.
- New partial index `ix_user_service_account_uuid ON "user" (uuid DESC) WHERE auth_type = 'service'`. Query: the
  keyset page of `GET /admin/service-accounts`.
- Declare all three in `models/user.py` `__table_args__` (`:209-262`).

### 6.2 New table `service_token` (`models/service_token.py`)

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY` | standing rule; never leaves the backend. Model: `mapped_column(BigInteger, Identity(always=True), primary_key=True)` |
| `uuid` | `UUID NOT NULL`, `uq_service_token_uuid` UNIQUE | Python default `uuid7`; the public id (admin URLs, audit, embedded in the token) |
| `owner_user_id` | `INTEGER NOT NULL REFERENCES "user"(id) ON DELETE CASCADE` | the service account; deleting the account deletes its credentials |
| `name` | `VARCHAR(255) NOT NULL` | operator label |
| `secret_hash` | `CHAR(64) NOT NULL`, CHECK `secret_hash ~ '^[0-9a-f]{64}$'` | SHA-256 hex of the full token string |
| `scopes` | `TEXT[] NOT NULL`, CHECK `cardinality(scopes) >= 1 AND scopes <@ ARRAY['media:submit','media:read','media:delete']::text[]` | CHECK body rendered from `core/service_scopes.py` |
| `rate_limit_per_minute` | `INTEGER NOT NULL`, CHECK 1..6000 | |
| `max_concurrent_jobs` | `INTEGER NOT NULL`, CHECK 1..50 | |
| `created_by` | `INTEGER NULL REFERENCES "user"(id) ON DELETE SET NULL` | issuing super_admin |
| `created_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | |
| `expires_at` | `TIMESTAMPTZ NOT NULL`, CHECK `expires_at > created_at AND expires_at <= created_at + INTERVAL '366 days'` | mandatory expiry in the database |
| `last_used_at` | `TIMESTAMPTZ NULL` | stamped at most once per 60 s |
| `revoked_at` | `TIMESTAMPTZ NULL` | set once, never cleared |
| `revoked_by` | `INTEGER NULL REFERENCES "user"(id) ON DELETE SET NULL` | |
| `replaced_by_id` | `BIGINT NULL REFERENCES service_token(id) ON DELETE SET NULL` | set by rotate |

Indexes (each names its query, in a migration comment):

- `uq_service_token_uuid (uuid)`: the per-request lookup `get_token_with_owner`, revoke and rotate by UUID.
- `ix_service_token_owner_uuid (owner_user_id, uuid DESC)`: the token list of one account (keyset), the
  active-token summary for a page of accounts, and the FK cascade on account delete.
- `ix_service_token_created_by (created_by) WHERE created_by IS NOT NULL`,
  `ix_service_token_revoked_by (revoked_by) WHERE revoked_by IS NOT NULL`,
  `ix_service_token_replaced_by (replaced_by_id) WHERE replaced_by_id IS NOT NULL`: the `ON DELETE SET NULL` lookups
  (standing rule: FK columns used in deletes are indexed). `last_used_at` is deliberately unindexed so its update
  stays a HOT update.

Constants in `app/core/service_scopes.py` (new, no imports beyond stdlib):
`SCOPE_MEDIA_SUBMIT`, `SCOPE_MEDIA_READ`, `SCOPE_MEDIA_DELETE`, `SERVICE_TOKEN_SCOPES: dict[str, str]` (scope ->
English description, also passed to `oauth2_scheme`), `service_token_scopes_check_sql()`.
Numbers in `app/core/constants.py`: `SERVICE_TOKEN_DEFAULT_TTL_DAYS = 90`, `SERVICE_TOKEN_MAX_TTL_DAYS = 365`,
`SERVICE_TOKEN_DEFAULT_RATE_PER_MINUTE = 120`, `SERVICE_TOKEN_MAX_RATE_PER_MINUTE = 6000`,
`SERVICE_TOKEN_DEFAULT_MAX_CONCURRENT_JOBS = 2`, `SERVICE_TOKEN_MAX_CONCURRENT_JOBS = 50`,
`SERVICE_TOKEN_CONCURRENCY_RETRY_AFTER_SECONDS = 30`, `SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS = 60`,
`SERVICE_TOKEN_REFUSAL_AUDIT_PER_MINUTE = 10`, `SERVICE_TOKEN_ROTATION_DEFAULT_GRACE_HOURS = 24`,
`SERVICE_TOKEN_ROTATION_MAX_GRACE_HOURS = 168`, `SERVICE_TOKEN_EXPIRING_SOON_DAYS = 14`. These are per-token
columns or coded limits, not `SystemSettings` and not env vars (root `CLAUDE.md`: check DB-backed settings before
adding env vars; none is needed).

### 6.3 Repository functions (`backend/app/services/service_token_queries.py`)

SQL lives only here (pattern: `services/file_route_queries.py`, `services/scim_queries.py`). Every function names
its index in its docstring.

- `get_token_with_owner(db, token_uuid: UUID) -> tuple[ServiceToken, User] | None`: one `SELECT ... JOIN "user"`
  by `uq_service_token_uuid` + `user_pkey`.
- `touch_last_used(db, token_id: int) -> None`: `UPDATE service_token SET last_used_at = now() WHERE id = :id AND
  (last_used_at IS NULL OR last_used_at < now() - make_interval(secs => :resolution))`.
- `count_in_flight_files(db, owner_id: int) -> int`: `SELECT count(*) FROM media_file WHERE user_id = :owner AND
  status = ANY(:active) AND deleted_at IS NULL`, active = `pending, queued, downloading, processing, cancelling`
  (`core/enums.py:14`). Uses `idx_media_file_user_status_upload (user_id, status, upload_time DESC)`
  (`alembic/versions/v100_optimize_query_performance.py:48-49`).
- `insert_service_account(db, *, name, approved_by) -> User`, `get_service_account(db, account_uuid) -> User | None`
  (`WHERE uuid = :u AND auth_type = 'service'`), `list_service_accounts(db, *, before_uuid, limit) -> list[User]`
  (`ix_user_service_account_uuid`, selects only `id, uuid, full_name, is_active, created_at`).
- `token_summaries_for_owners(db, owner_ids: list[int]) -> dict[int, TokenSummary]`: one `GROUP BY owner_user_id`
  with `owner_user_id = ANY(:ids)` (active count, max `last_used_at`). No query per account.
- `insert_token(db, **columns) -> ServiceToken`, `list_tokens_for_owner(db, owner_id, *, before_uuid, limit)`,
  `get_token_for_owner(db, owner_id, token_uuid, *, for_update: bool) -> ServiceToken | None`,
  `mark_revoked(db, token_id, actor_id) -> None` (`UPDATE ... WHERE id = :id AND revoked_at IS NULL`),
  `shorten_expiry(db, token_id, grace_hours) -> None`
  (`SET expires_at = LEAST(expires_at, now() + make_interval(hours => :g))`), `set_replaced_by(db, old_id, new_id)`.

None of these commit; the service decides the unit of work (pattern: `api/CLAUDE.md`, "The helpers never commit").

### 6.4 Migration `v473_add_service_tokens`

1. **Re-derive the head first:** `python3 scripts/release-tests/lib/alembic-head.py backend`. On this branch it is
   `v472_add_audit_outbox_line_written`. If another lane has taken v473 by the time you start, take the next free
   number and use it everywhere this plan says v473 (`backend/alembic/CLAUDE.md`, "PARALLEL LANES").
2. Docstring first (why, affected deployments, community behaviour, detection marker, downgrade note), hand-written
   ids, idempotent SQL (`IF NOT EXISTS`, `DO $$ ... $$` guards), `SET LOCAL lock_timeout = '30s'` like v472.
3. Upgrade: drop and re-add `ck_user_auth_type_valid` and `ck_user_invitation_auth_type_valid` with the widened set
   (copy v383's shape; never `UPDATE ... WHERE auth_type NOT IN (...)`, which `core/auth_types.py:51-54` forbids);
   add `ck_user_service_account_shape`; create `ix_user_service_account_uuid`; create `service_token` with its
   constraints and indexes. The `user` table is small, so a plain `CREATE INDEX` is acceptable (say so in a comment;
   `CREATE INDEX CONCURRENTLY` cannot run inside the migration transaction).
4. Downgrade: refuse while any `auth_type = 'service'` row exists (raise with a message telling the operator to delete
   the service accounts first), then drop `service_token`, the index and the shape CHECK, and re-narrow the two
   auth-type CHECKs. Refusing beats deleting accounts and their files silently (the v382 lesson in
   `backend/alembic/CLAUDE.md`).
5. Detection arm: add `has_service_token: bool` to the newest era module's facts
   (`app/db/schema_detect/data_safety.py:41` probe, `matches_v473` after `:106`, prepend to `ARMS` at `:110`, update the
   module docstring's range), and the step to `_MODERN_CHAIN` in `tests/unit/test_schema_detection_ladder.py`.
6. Consistency test `tests/unit/test_v473_migration_consistency.py` modelled on `test_v377`/`test_v378`: down_revision,
   vendor neutrality, `assert_detected_at_or_after`, the CHECK bodies equal the rendered constants, the downgrade
   refusal SQL is present.
7. Move `tests/unit/test_auth_type_allowlist_single_source.py`'s pinned "newest migration that sets the constraint"
   from v383 to v473.

## 7. Token format, generation, hashing

New pure module `backend/app/auth/service_token_format.py` (no `app.services` import; `app.auth` must not import it):

- `TOKEN_PREFIX = "otst_"`, `TOKEN_RE = re.compile(r"^otst_([0-9a-f]{32})_([A-Za-z0-9_-]{43})$")`.
- `looks_like_service_token(raw: str | None) -> bool` (prefix test only, used by the three short-circuits).
- `parse(raw) -> tuple[UUID, str] | None` (strict full-match; the secret may contain `_`, the fixed lengths make the
  split unambiguous).
- `build(token_uuid: UUID, secret: str) -> str`, `new_secret() -> str` (`secrets.token_urlsafe(32)`).
- `digest(raw: str) -> str` and `digest_matches(raw: str, stored_hex: str) -> bool`
  (`hmac.compare_digest(digest(raw), stored_hex)`).

**One digest implementation:** create `backend/app/auth/bearer_secret.py` with `sha256_hex(raw: str) -> str` and
`constant_time_equals(a: str, b: str) -> bool`; `service_token_format.digest` and
`services/scim_token_service.hash_token` (`:43-45`) both call it (SCIM's stored digests are byte-identical, so no SCIM
migration). This removes the second copy rather than adding a third.

Why lookup by UUID then compare (instead of SCIM's lookup by hash): the public id is a stable row id the admin UI,
audit events and logs can show without revealing anything, and it lets the resolver tell "known token, wrong secret"
(audit-worthy, row-attributed) from "unknown token" (metric only). The comparison is constant time.

## 8. Authentication flow changes

### 8.1 `dependencies.py`

- `oauth2_scheme = OAuth2PasswordBearer(tokenUrl=..., auto_error=False, scopes=SERVICE_TOKEN_SCOPES)` so the OpenAPI
  document lists the scopes (FastAPI docs pattern). The password flow ignores scopes; the docs page says tokens are
  admin-issued.
- `get_current_user(request, token=Depends(oauth2_scheme), db=Depends(get_db), security_scopes: SecurityScopes =
  _NO_SCOPES)` (keyword with a default; module constant `_NO_SCOPES = SecurityScopes()`):
  1. If the **header** token `looks_like_service_token`: `user = authenticate_service_token(request, db, token,
     security_scopes.scopes)`; `end_read_transaction(db, user)`; return. Never reaches the external seam or the JWT
     decoder.
  2. Cookie fallback unchanged, except a cookie value that `looks_like_service_token` is a 401 (a service token is
     accepted only from the `Authorization` header).
  3. JWT path unchanged, plus: `_load_token_user` refuses (401, same `credentials_exception`) a user whose
     `auth_type == AUTH_TYPE_SERVICE`. A session JWT for a service account is useless even if some mint path is
     missed later.
- `get_optional_current_user`: return `None` immediately when the header token `looks_like_service_token` (before
  `has_verifiers()` at `:302`), and treat a service account behind a JWT as anonymous.
- `websockets._try_authenticate_token`: same short-circuit before `:511`, and refuse a service account (close 4003,
  the existing invalid-token code).

### 8.2 `backend/app/api/endpoints/auth/service_token_auth.py` (new, API layer)

`authenticate_service_token(request, db, raw: str, required_scopes: list[str]) -> User`:

1. `result = service_token_service.verify(db, raw)` (outcomes `OK`, `MALFORMED`, `UNKNOWN`, `BAD_SECRET`, `EXPIRED`,
   `REVOKED`, `OWNER_INACTIVE`). Anything but `OK` raises 401 with `WWW-Authenticate: Bearer error="invalid_token"`
   and `detail={"code", "message"}`. Codes: `service_token_invalid` for malformed, unknown and bad secret (one
   message, so an unauthenticated caller learns nothing); `service_token_expired`, `service_token_revoked`,
   `service_token_owner_inactive` only when the secret matched (only the holder sees why). A refusal for a row that
   exists is audited (section 12); malformed/unknown is metric plus warning only.
2. Rate limit: `retry = rate_limit.hit_service_token_limit(str(token.uuid), token.rate_limit_per_minute)`; when not
   `None`, 429, code `service_token_rate_limited`, headers `Retry-After`, `X-RateLimit-Limit`. Not audited (metric
   and a warning log without the token).
3. Scope: `if not required_scopes` -> 403 `service_token_route_not_permitted`; `elif not set(required_scopes) <=
   set(token.scopes)` -> 403 `service_token_scope_required` with `required_scopes` in `detail` and
   `WWW-Authenticate: Bearer error="insufficient_scope", scope="<space separated>"`. Audited (throttled).
4. Concurrency, only when `SCOPE_MEDIA_SUBMIT in required_scopes`: `in_flight = count_in_flight_files(db, owner.id)`;
   `>= token.max_concurrent_jobs` -> 429 `service_token_concurrency_limit`, `detail` carries `limit` and `in_flight`,
   `Retry-After: SERVICE_TOKEN_CONCURRENCY_RETRY_AFTER_SECONDS`.
5. `touch_last_used`, commit, then set `request.state.user_id = owner.id`, `request.state.org_id = None`,
   `request.state.service_token_uuid = str(token.uuid)`; return the owner `User`.

It holds no connection across the Redis call longer than the existing auth path does: the lookup is one statement,
the Redis hit runs, then the update and commit. `reraise_db_overload` on any broad catch (`core/db_overload.py`).

### 8.3 `backend/app/services/service_token_service.py` (logic, no FastAPI import)

`create_service_account(db, *, name, actor) -> User` (email `service-<uuid hex>@service-account.invalid`,
`full_name = name`, `auth_type = service`, `hashed_password = EXTERNAL_AUTH_NO_PASSWORD`, `approval_status =
'approved'`, `approved_by = actor.id`, `email_verified = False`, role `user`);
`issue_token(db, *, account, name, scopes, expires_in_days, rate_limit_per_minute, max_concurrent_jobs, actor) ->
tuple[ServiceToken, str]`; `rotate_token(db, *, account, token_uuid, grace_period_hours, expires_in_days, actor) ->
tuple[ServiceToken, str]` (row lock on the old token; 409 when it is not active; grace 0 revokes the old token, grace
over 0 shortens its expiry; links `replaced_by_id`); `revoke_token(db, *, account, token_uuid, actor) -> ServiceToken`
(idempotent, never un-revokes); `verify(db, raw) -> VerifyResult`; `display_status(token, now) -> str` (`active`,
`expiring_soon`, `expired`, `revoked`, `rotated`). Raises `core/exceptions.py` domain errors
(`ResourceNotFoundError`, a conflict error) that `main.py`'s handler maps by MRO. The plaintext exists only in the
return value of `issue_token` / `rotate_token`; never logged, never in an exception message.

### 8.4 Closed by default: how it is guaranteed and tested

- The only way a service token becomes a principal is `authenticate_service_token`, and it refuses an empty
  `required_scopes`. `required_scopes` is non-empty only when every auth path of the route carries `Security(...,
  scopes=[...])`. A route written with plain `Depends` (every existing and every future route) refuses.
- Optional-auth routes and the WebSocket never yield a service principal (section 8.1). Public routes stay public.
- SCIM (`/scim/v2`) has its own bearer dependency; an `otst_` token there is simply not a SCIM token (401).
- Tests (section 17): the declaration-consistency walker (light), the generated route sweep (wave), and the mutation
  proof that deleting the empty-scope refusal turns the sweep red.

### 8.5 Lifecycle gates

In `lifecycle_gates.py`: `_banner_refusal_reason` returns `None` and `_password_change_owed` returns `False` for
`auth_type == AUTH_TYPE_SERVICE`, each with a one-line reason (AC-8 consent and password rotation are human controls;
the service account has neither a person nor a password). Keeping the exemption **inside** the gates means
`admitted_on_optional_auth` (`:203`) agrees automatically, and
`tests/unit/test_optional_auth_lifecycle_gates.py::TestNoGateIsLeftOut` is untouched. Inactive, approval and expiry
still apply. Check that `_enforce_proxy_identity_consistency` (`external_token.py:34`) is a no-op for non-proxy
accounts; if not, exempt `service` the same way.

## 9. Service accounts cannot become people

Each guard below is a 409 or 404 with a fixed `{"code": "service_account_not_editable", "message"}` unless noted, and
each has an API test.

1. **No sessions:** `_load_token_user` refusal (8.1) plus a mint-time guard `assert_interactive_account(user)`
   (new, `app/auth/service_accounts.py`) called from `login_completion._generate_login_tokens` (`:220`),
   `refresh_tokens.create_refresh_token` (`:87`, it has `user_id`; take the user or check by id),
   `auth/proxy.py:130` and `account_security_service.reissue_current_session` (`:183`).
2. **No password:** `account_security_service.assert_password_auth_possible` (`:69`) already refuses via
   `local_password_allowed`; the shape CHECK makes it impossible in the database too.
3. **No IdP linking:** `auth/account_linking.py` `assert_email_link_permitted` (`:137`) and
   `assert_provider_id_link_permitted` (`:200`) refuse a `service` target (the single linking rule; do not add a
   fifth). The `.invalid` address cannot be asserted by a real IdP, but the rule must not rely on that.
4. **Admin identity edits:** refuse a service-account target in `PUT /users/{uuid}` except `full_name` and
   `is_active` (`users_admin_edit.py:110`; changing `auth_type` away from `service` would turn the integration into a
   person who owns its files), `PUT /admin/users/{uuid}/link-identity` (`admin_identity.py:62`),
   `PUT .../external-email` (`:193`), `POST .../mfa/reset` (`:357`), `POST .../reset-password`
   (`admin_accounts.py:64`), `PUT .../role` (`:450`). Deactivate and delete stay allowed (`DELETE /admin/users/{uuid}`,
   `admin.py:326`, and the GDPR erasure route): they are how an admin kills the integration and its data.
5. **Not a share or group target, not in directory search:** exclude `auth_type = 'service'` in
   `services/user_lookup.search_users_paginated` (`:153`), and refuse a service account as the target of a collection
   share, group membership, prompt share and speaker-collection share (find the writers with
   `rg -n "target_user_id|add_member|GroupMember\(" backend/app/services backend/app/api/endpoints`). Defense in depth
   for `media:read` "files this service account owns": `uuid_helpers.get_file_by_uuid_with_permission` (`:256`) and
   `trash_access.get_trashed_file` (`:67`) answer not-found when the caller is a service account and
   `file.user_id != user.id`, so a share row inserted any other way still grants nothing.
6. **Invisible to SCIM:** `services/scim_queries.list_users_page` (`:49`) and the SCIM user lookup by id exclude
   service accounts (an IdP must not deactivate or rename them; GET/PATCH/DELETE on one is a SCIM 404).
7. **No email:** `services/email_service.py` `_send_email` (and the notification path in `services/notification_service.py`
   if it does not go through it) skips any recipient whose domain ends in `.invalid`, with a debug log (RFC 6761:
   applications must not attempt delivery). One chokepoint instead of hunting every sender.
8. **Never stamp `last_login_at`** (4.4).

## 10. Opened routes and their scopes

Add `backend/app/api/service_scopes.py` with `Annotated` aliases so each route declares its scope once per parameter:
`MediaSubmitContext`, `MediaSubmitUser`, `MediaReadContext`, `MediaReadUser`, `MediaDeleteContext`, `MediaDeleteUser`
(each `Annotated[RequestContext | User, Security(get_current_context | get_current_active_user, scopes=[...])]`),
and `media_submit_grant_refusal = Security(refuse_under_support_grant, scopes=[SCOPE_MEDIA_SUBMIT])` for the routers'
`dependencies=[...]`.

| Route | File | Scope | Auth paths to convert |
|---|---|---|---|
| `POST /api/files/prepare` | `files/prepare_upload.py:162` | `media:submit` | `dependencies=[Depends(refuse_under_support_grant)]`, `ctx` |
| `POST /api/files` | `files/__init__.py:166` | `media:submit` | grant refusal, `ctx`, `_active` |
| `GET /api/files/{file_uuid}` | `files/single_file.py:55` | `media:read` | `ctx`, `_active` |
| `GET /api/files/{file_uuid}/captions` | `files/captions.py:48` | `media:read` | `current_user`, `ctx` |
| `GET /api/files/{file_uuid}/segments` | `files/segments.py:45` | `media:read` | `current_user`, `ctx` |
| `DELETE /api/files/{file_uuid}` | `files/cancel_upload.py:24` | `media:delete` | `current_user` (it uses `get_current_user`), `ctx` |
| `DELETE /api/files/{file_uuid}/purge` | `files/trash.py:136` | `media:delete` | `ctx`, `_active` |

Human sessions are unaffected: scopes restrict service tokens only; user sessions are authorized by role and ownership
exactly as before. `X-Skip-Summary` is already parsed by `POST /files` (`files/__init__.py:189-193`), so no change.
Notes for the docs page: `GET /captions` answers 409 while the file's redaction scan is incomplete
(`api/CLAUDE.md`, subtitles gotcha) and the consumer should retry; uploads go through `middleware/upload_limit.py`
(413 above `MAX_UPLOAD_BYTES`).

`tests/fixtures/service_token_routes.py` holds `SERVICE_TOKEN_ROUTES: dict[str, str]` ("METHOD path" -> scope), the
reviewable list of everything a service token can reach. Opening a route means editing this table.

## 11. Rate and concurrency limits

- **Rate:** new `hit_service_token_limit(token_uuid: str, per_minute: int) -> int | None` in `api/rate_limit.py`
  (the one home of limiter storage). It builds `limits.RateLimitItemPerMinute(per_minute)`, calls
  `limiter.limiter.hit(item, "service_token", token_uuid)`, and on refusal returns
  `max(1, ceil(get_window_stats(...).reset_time - time.time()))`. It honours `settings.RATE_LIMIT_ENABLED` and the
  limiter's existing Redis fallback and degradation recording. No new store, no new decorator.
- **Concurrency:** section 8.2 step 4. It is a soft cap: two parallel submits can both pass the count before either
  inserts, so a burst can overshoot by at most (parallel requests minus one). Accepted because its purpose is GPU
  fairness, the consumer runs at most 1-2 jobs, and `transcription_fairness.over_fair_share` still demotes any
  backlog. A strict cap would need a lock held from the count in the auth dependency to the insert in the handler,
  across two transactions, which the request lifecycle rules forbid (`app/db/CLAUDE.md`, "Request connection
  lifecycle"). Say this in the docstring.
- Prometheus: `service_token_requests_total{outcome}` with a closed label set (`ok`, `invalid`, `expired`, `revoked`,
  `owner_inactive`, `rate_limited`, `scope_refused`, `route_refused`, `concurrency_limited`), registered where
  `core/metrics.py` registers its counters. No token label (cardinality).

## 12. Audit and logging

- `auth/audit_events.py` (`:16`): add `SERVICE_ACCOUNT_CREATE = "admin.service_account.create"`,
  `SERVICE_TOKEN_CREATE = "admin.service_token.create"`, `SERVICE_TOKEN_ROTATE = "admin.service_token.rotate"`,
  `SERVICE_TOKEN_REVOKE = "admin.service_token.revoke"`, `SERVICE_TOKEN_REFUSED = "auth.service_token.refused"`.
  `tests/unit/test_audit_event_emitters.py` requires each to have a real emitter.
- Admin events: `user_id` = the acting super_admin, `target_user_id` / `target_username` = the service account
  (`auth/CLAUDE.md`, actor vs subject; `tests/unit/test_audit_actor_target.py`), `details` = `{token_uuid, name,
  scopes, expires_at, rate_limit_per_minute, max_concurrent_jobs}` (rotate adds `replaced_token_uuid`,
  `grace_period_hours`). Never the secret, never the digest. Emit through `audit_logger.log` with
  `_get_client_info(request)` like `admin_scim_tokens.py`.
- Refusal events: `user_id` = the service account, `outcome = FAILURE`, `details = {token_uuid, reason, method,
  route}` where `route` is the route template (`core/route_template.route_label`) and reason is one of `bad_secret`,
  `expired`, `revoked`, `owner_inactive`, `scope_required`, `route_not_permitted` (+ `required_scopes`). Throttled per
  token with `limits` at `SERVICE_TOKEN_REFUSAL_AUDIT_PER_MINUTE` (key `service_token_refusal_audit`), so a looping
  client cannot flood the audit index; the metric counts every refusal. Unknown or malformed tokens are not audited
  (no row to attribute; metric and warning only).
- Logging: add `ServiceTokenRedactionFilter` to `core/logging_config.py` (attached in `_build_handler`, `:41`, beside
  `RequestIdFilter`), replacing `otst_([0-9a-f]{32})_[A-Za-z0-9_-]+` with `otst_\1_[redacted]` in the formatted
  message. Defense in depth only; the code must never log the token, and the test checks raw records (17).
- Frontend audit viewer: add the five event values to `frontend/src/components/settings/AuditLogViewer.svelte`
  (`:26` list) with keys `settings.auditLog.events.serviceAccountCreate`, `.serviceTokenCreate`,
  `.serviceTokenRotate`, `.serviceTokenRevoke`, `.serviceTokenRefused`.

## 13. Admin API

New module `backend/app/api/endpoints/admin_service_accounts.py`, schemas in `backend/app/schemas/service_token.py`,
mounted in `api/router.py` next to the SCIM router (`:386-395`):
`include_router_with_consistency(admin_service_accounts.router, prefix="/admin/service-accounts",
tags=["service-accounts"], capability="auth.config_ui")`. Every route depends on `get_current_active_superuser`.
Handlers are thin: parse, call one service function, audit, serialize.

| Method and path | Body | Success | Errors |
|---|---|---|---|
| `GET /admin/service-accounts?cursor=&limit=` | | 200 `ServiceAccountPage {items: ServiceAccountResponse[], next_cursor}` | 400 bad cursor |
| `POST /admin/service-accounts` | `ServiceAccountCreate {name: 1..255}` | 201 `ServiceAccountResponse` | 422 |
| `GET /admin/service-accounts/{account_uuid}/tokens?cursor=&limit=` | | 200 `ServiceTokenPage` | 404 not a service account |
| `POST /admin/service-accounts/{account_uuid}/tokens` | `ServiceTokenCreate` | 201 `ServiceTokenCreatedResponse` | 404; 409 `service_account_inactive`; 422 |
| `POST /admin/service-accounts/{account_uuid}/tokens/{token_uuid}/rotate` | `ServiceTokenRotate` | 201 `ServiceTokenCreatedResponse` | 404; 409 `service_token_not_active` |
| `DELETE /admin/service-accounts/{account_uuid}/tokens/{token_uuid}` | | 200 `ServiceTokenResponse` (idempotent revoke, SCIM precedent) | 404 |

- UUID path parameters go through `services/uuid_helpers` so a malformed UUID answers like every other admin path.
  A UUID that names a human account is a 404 (a token is never issued to a person).
- `ServiceAccountCreate`: `name`. `ServiceTokenCreate`: `name` (1..255), `scopes: list[Literal["media:submit",
  "media:read", "media:delete"]]` (min 1, unique), `expires_in_days: int` (1..365, default 90),
  `rate_limit_per_minute: int` (1..6000, default 120), `max_concurrent_jobs: int` (1..50, default 2).
  `ServiceTokenRotate`: `grace_period_hours: int` (0..168, default 24), `expires_in_days` (as above).
  Server computes `expires_at`, so client clocks and time zones cannot matter.
- `ServiceAccountResponse`: `uuid`, `name`, `is_active`, `created_at`, `active_token_count`, `last_used_at`.
  `ServiceTokenResponse`: `uuid`, `name`, `scopes`, `created_at`, `expires_at`, `last_used_at`, `revoked_at`,
  `rate_limit_per_minute`, `max_concurrent_jobs`, `display_status`, `replaced_by_uuid`.
  `ServiceTokenCreatedResponse` adds `token` (the only plaintext copy).
- Paging: keyset on `uuid DESC` (uuid7 is time-ordered), `limit` 1..200 default 50, `next_cursor` is the last UUID or
  null; no `OFFSET`.
- No delete or deactivate route here: the Users page already does both (`DELETE /admin/users/{uuid}`,
  `PUT /users/{uuid}` `is_active`), and deleting the account cascades its tokens. The UI links there.

## 14. Admin UI and i18n

- `frontend/src/lib/api/serviceTokens.ts`: `ServiceAccountsApi` (`list`, `create`, `listTokens`, `createToken`,
  `rotateToken`, `revokeToken`) on `$lib/axios`; types are aliases of `components['schemas'][...]` from
  `$lib/api/generated/openapi.d.ts` (`frontend/src/lib/api/CLAUDE.md`, "Wire types come from the contract"); hand-write
  only the request shapes with defaulted fields. Test `serviceTokens.test.ts`.
- Components in `frontend/src/components/settings/`: `ServiceTokenSettings.svelte` (container: info panel, accounts
  list, create-account form), `ServiceAccountTokens.svelte` (token table for one account: name, scopes, status badge,
  expires, last used, rotate, revoke), `ServiceTokenCreateModal.svelte` (name, scope checkboxes with descriptions,
  expiry select 30/90/180/365 days, rate and concurrency fields with help text), `ServiceTokenSecretModal.svelte`
  (shows the token once with `CopyButton`, a "you will not see this again" warning, and a curl example with the
  token). Reuse what `SCIMTokenSettings.svelte` uses: `FormField`, `Badge`, `CopyButton`, `BaseModal`,
  `ConfirmationModal`, `createConfirmDialog`, `EmptyState`, `SettingsSkeleton`, `formatDateTime`, `toastStore`,
  `getErrorMessage`. Use `$lib`, `$components`, `$stores` aliases. Light/dark parity, RTL-safe layout for `ar`.
- Wire the tab: `AuthenticationSettings.svelte` tab list (`:139`, beside `scim`), id `serviceTokens`, gated exactly like
  the SCIM tab; lazy loader `serviceTokens: () => import('$components/settings/ServiceTokenSettings.svelte')` in
  `frontend/src/lib/settings/sectionLoaders.ts` (`:86`).
- `frontend/src/components/UserManagementTable.svelte`: a "Service account" badge when `auth_type === 'service'`, and
  hide reset password, MFA reset, role, link identity and external email for those rows (the backend refuses anyway).
  Update its tests.
- i18n keys in **all 12 locales** (`frontend/src/lib/i18n/locales/{ar,de,en,es,fr,it,ja,ko,nl,pt,ru,zh}.json`), real
  translations with accents (`lib/i18n/accents.test.ts`), no leading-punctuation fragments (`sourceCopy.test.ts`):
  `settings.authentication.tab.serviceTokens`;
  `settings.serviceTokens.{infoTitle, infoDescription, docsLink, loadFailed, accountsTitle, addAccount, accountName,
  accountNamePlaceholder, createAccount, accountInactive, emptyAccountsTitle, emptyAccountsDescription, tokensTitle,
  addToken, tokenName, tokenNamePlaceholder, scopes, scopeMediaSubmit, scopeMediaSubmitHelp, scopeMediaRead,
  scopeMediaReadHelp, scopeMediaDelete, scopeMediaDeleteHelp, expiresInDays, expiresHelp, rateLimit, rateLimitHelp,
  maxConcurrentJobs, maxConcurrentJobsHelp, created, expires, lastUsed, neverUsed, status, statusActive,
  statusExpiringSoon, statusExpired, statusRevoked, statusRotated, rotate, rotateTitle, rotateGrace, rotateGraceHelp,
  revoke, revokeTitle, revokeMessage, create, createdTitle, createdWarning, curlExample, manageAccountInUsers}`;
  `settings.serviceTokens.toast.{accountCreated, accountCreateFailed, created, createFailed, rotated, rotateFailed,
  revoked, revokeFailed}`; `settings.users.serviceAccountBadge`; the five `settings.auditLog.events.*` keys.
  `npm run check:i18n` enforces parity.

## 15. Docs

- New page `docs-site/docs/authentication/service-tokens.md`, added to `docs-site/sidebars.ts` after
  `authentication/groups`: what a service account is, creating one and a token (screens), scopes, expiry and
  rotation, revocation, limits and the 429 contract, the full call sequence with curl (`/files/prepare`,
  `POST /files` with `X-File-ID` and `X-Skip-Summary: true`, polling `GET /files/{uuid}`, `/captions`, `/segments`,
  `DELETE` then `DELETE .../purge`), every error code from sections 8.2 and 13, the 409s (captions before the redaction
  scan, purge of a held file), and the secret-scanner regex `otst_[0-9a-f]{32}_[A-Za-z0-9_-]{43}`. Say plainly that
  there is no per-request legal-gate bypass (section 20, question 1).
- Mention and link it from `docs-site/docs/user-guide/admin-authentication-settings.md` and
  `docs-site/docs/authentication/overview.md`.
- `backend/app/auth/CLAUDE.md`: a short "Service tokens" section (where the resolver lives, closed by default, the
  three short-circuits, the guards). `backend/app/api/CLAUDE.md`: how to open a route (aliases + route table).
- `CHANGELOG.md` (Keep a Changelog, Unreleased, Added).
- Cloud seam: behaviour change only (tokens starting `otst_` are never offered to registered external verifiers;
  `get_current_user` gains a defaulted `security_scopes` parameter). No import path moves, so no
  `CLOUD_SEAM_VERSION` bump; add a row to the target release's `docs/design/v<release>_downstream_changes.md`.

## 16. Registries and gates a new route, table or credential must update

Expect these to go red until updated; update them in the commit that causes the change:

| Gate | Update |
|---|---|
| `tests/unit/test_route_privilege_tiers.py` `SUPER_ADMIN_PREFIXES` (`:37`) | add `"/api/admin/service-accounts"` |
| `tests/unit/test_platform_access_matrix.py` | run `scripts/generate-platform-access-matrix.py --write`, read the diff; add a `PLATFORM_OP_RULES` row in `tests/fixtures/platform_access_matrix.py` before the account-admin rule (`:106`) for `admin/service-accounts`, category `account-admin`, reason: "creates non-person integration accounts and their credentials; a human account's UUID is a 404; every create, rotate and revoke is audited". Do not just append to the account-admin regex: its reason text says "no media content", and a token for a service account does reach that account's media |
| `tests/unit/test_hold_freeze_coverage.py` | classify the four write routes in the `_AUTH` table (`:669` neighbourhood) |
| `tests/unit/test_platform_bypass_route_coverage.py` | confirm `/admin` prefix coverage, else list the routes with a reason |
| `tests/unit/test_user_deletion_fk_coverage.py` (`:447` neighbourhood) | dispositions for `service_token.created_by`, `.revoked_by` (SET NULL); `owner_user_id` CASCADE is swept by the database |
| `app/services/erasure_receipt/stores_pg.py` (`:257`) | `"service_token": "removed by ON DELETE CASCADE with the service account; integration credential, no personal content"` |
| `tests/unit/test_schema_detection_ladder.py` `_MODERN_CHAIN` | add v473 |
| `tests/unit/test_auth_type_allowlist_single_source.py` | pin to v473 |
| `tests/unit/test_audit_event_emitters.py`, `test_audit_actor_target.py` | satisfied by the emitters in section 12 |
| `tests/unit/test_route_has_a_caller.py` | the SPA calls every new admin route |
| `backend/openapi.json` + `frontend/src/lib/api/generated/openapi.d.ts` | `scripts/generate-openapi.py --write`, `npm run generate:api-types`, same commit as the route or scope change (`api-types-current` push hook) |
| `models/__init__.py` | import `ServiceToken` |

## 17. Test plan

Light = a lane may run it (no database, compose, Redis or stack). Wave = only the coordinator's merged-tree run.
Every behavioural test is watched failing first: write it, run it red against the tree before the implementing
change (inside the lane for light tests; for wave tests, record the expected red and the mutation below), then green.

### 17.1 Light (lane)

- `tests/unit/test_service_token_format.py`: build/parse round trip, secret containing `_` and `-`, every malformed
  shape (wrong prefix, uppercase hex, short secret, extra segment, whitespace) is `None`; `digest` equals
  `hashlib.sha256(...).hexdigest()`; `digest_matches` calls `hmac.compare_digest` (spy); SCIM `hash_token` output is
  unchanged for a fixed input.
- `tests/unit/test_service_token_scope_declarations.py` (imports the app, no database): walks every `APIRoute`'s
  dependant tree (reuse the walker shape of `test_lifecycle_gate_coverage.py:60`), collects `dependant.oauth_scopes`
  at every `get_current_user` occurrence and asserts: (a) per route the scope sets are all empty or all the same
  non-empty set; (b) the routes with a non-empty set are exactly `SERVICE_TOKEN_ROUTES`, with matching scopes; (c)
  every scope is in `SERVICE_TOKEN_SCOPES`. Self-test on a synthetic FastAPI app: one consistent route, one
  inconsistent route (reported), one plain route (closed); without it an empty result proves nothing.
- `tests/unit/test_service_token_redaction_filter.py`: the filter masks a token in `msg` and in `args`; leaves other
  text alone.
- `tests/unit/test_service_token_schemas.py`: create/rotate validation bounds, duplicate scopes, unknown scope, 0 and
  366 days.
- Static half of `tests/unit/test_v473_migration_consistency.py` and the CHECK-body single-source assertions.
- Frontend: `serviceTokens.test.ts`, component tests for the four components (secret shown once and cleared on close,
  scopes required, revoke confirm, rotate grace field), `UserManagementTable` badge and hidden actions; `npm run check`,
  `npm run check:i18n`, `npm run build` via the hooks.

### 17.2 Wave only (coordinator)

- `tests/api/test_service_tokens_admin.py`: CRUD, paging cursor, 404 for a human UUID, 409 inactive account, 409
  rotate of a revoked token, rotate grace 0 revokes and grace 24 shortens, plaintext only in create/rotate responses,
  list never carries `token` or a digest, plain admin and user get 403, audit events with actor and target.
- `tests/api/test_service_token_auth.py`: 401 for unknown, bad secret, expired (freeze time past `expires_at`),
  revoked (revoke then the very next request), owner deactivated, cookie-borne token; only the secret holder sees
  `expired`/`revoked`; `WWW-Authenticate` headers; 403 `scope_required` with a read-only token on `POST /files`; 429
  rate with a 1/minute token and a numeric `Retry-After`; 429 concurrency with `max_concurrent_jobs=1` and one pending
  file; `last_used_at` written once inside the resolution window; a session JWT minted for a service account is 401;
  local login, password reset, invitation and LDAP/OIDC email linking cannot reach a service account; the WebSocket
  closes 4003; optional-auth routes answer exactly as anonymous; a registered fake external verifier is **never
  called** with an `otst_` token on all three seams.
- `tests/api/test_service_token_route_sweep.py`, generated from `app.routes`: a token with all three scopes and the
  maximum rate. For every `APIRoute` and method, fill path parameters with fresh `uuid4` values, no body:
  (a) `SERVICE_TOKEN_ROUTES` -> status not 401/403 (404/422 expected); (b) public and optional-auth routes
  (`KNOWN_PUBLIC` from `test_route_privilege_tiers.py:61`, and routes whose tree has `get_optional_current_user` but
  not `get_current_user`) -> same status as the anonymous request; (c) `/scim/v2/*` and `/api/auth/flower-authz`
  -> 401 (own bearer surface), each listed with a reason; (d) everything else -> 403 with
  `detail.code == "service_token_route_not_permitted"`. A second pass with `media:submit` + `media:read` only expects
  403 `service_token_scope_required` on the two delete routes. No blanket allowlist; every exception carries a reason.
- `tests/api/test_service_token_secret_never_logged.py`: create a token through the API, use it on an allowed route, a
  refused route and with a wrong secret, all under `caplog` at DEBUG for every logger and with `audit_logger.log`
  captured; assert neither the full token nor the secret appears in any record's message, args or exc text, in any
  audit `details`, or in any `service_token` column (only the digest).
- `tests/api/test_service_account_guards.py`: every refusal in section 9 (admin edit routes, share and group targets,
  directory search exclusion, SCIM invisibility, `.invalid` email skip) plus the defense-in-depth case: insert a
  collection share to the service account directly in the database and assert 404 on read.
- `tests/unit/test_service_token_query_plans.py` (uses `db_session`, so wave): EXPLAIN for `get_token_with_owner`,
  `count_in_flight_files`, `list_tokens_for_owner`, `list_service_accounts`, `token_summaries_for_owners`; fails on a
  sequential scan of `service_token`, `media_file` or `user`. Seed at scale the way
  `test_collection_permission_ranks_plan.py` does (`media_file` with many owners, the service account owning few).
- DB half of the migration consistency test; the schema drift phase; `./opentr.sh reset dev` (full chain) and a
  restart over an existing database (`app/db/CLAUDE.md` step 5).
- Integration (`-m integration`, live stack with `--with-mock-asr`): the consumer's whole sequence through a token:
  prepare, `POST /files` with `X-Skip-Summary: true`, poll until completed, captions, segments, delete, purge (202),
  and the file is gone. Deleting the service account through `DELETE /admin/users/{uuid}` removes its tokens.
- E2E `backend/tests/e2e/test_service_tokens_admin.py` (`DISPLAY=:11` for headed): super_admin creates a service
  account `e2e-svc-<uuid4>`, a read+submit token, sees the secret modal once with an `otst_` value and a copy button,
  calls `GET /api/files/<uuid4>` with it (404, not 401) and `GET /api/users/me` (403), revokes it, the next call is
  401. Teardown deletes the service account through the API (E2E must not persist changes to dev data). Then open the
  tab in light and dark mode and look at it.

### 17.3 Mutation proofs (each must turn a named test red, then be reverted)

1. Remove the empty-scope refusal in `authenticate_service_token` -> route sweep red.
2. Skip the expiry check in `verify` -> expiry test red. 3. Skip `revoked_at` -> revocation test red.
4. Log the raw token in `authenticate_service_token` -> never-logged test red.
5. Move the `otst_` short-circuit after the external seam -> verifier test red.
6. Remove the owner-only rule in `get_file_by_uuid_with_permission` -> defense-in-depth test red.
7. Change one opened route's `ctx` back to `Depends` -> declaration-consistency test red (light).

Use a `git archive HEAD` copy under `.claude/tmp/ot-redcheck.*` for any red check of committed code, never by
swapping files in a shared checkout, and delete it after.

### 17.4 Pipeline review

New tests join existing phases (unit/API, integration, e2e); no new phase, no new stack, no rebuild. Not added to
`FIPS_MODE_SUITES` (`scripts/run-integration-tests.sh:210`): SHA-256 does not depend on the app's `FIPS_MODE` flag,
so a second pass would prove nothing new.

## 18. Standing code standards: which apply and how each is checked

| Standard | How it applies | Check |
|---|---|---|
| Integer keys inside, UUIDs outside | `service_token.id` bigint identity; wire carries `uuid`; token embeds the UUID | review question; route sweep fills UUID params; schemas have no `id` |
| SQL only in the repository layer | `service_token_queries.py` | existing `orm_call_in_api` guard; review |
| No query per row | account summaries in one `ANY(:ids)` query | review; plan test exercises the grouped query |
| Cursor paging, never OFFSET | keyset on `uuid DESC` | review; API test pages with `next_cursor` |
| An index and a plan test per query | section 6 index list | `test_service_token_query_plans.py` |
| Constraints in the database | lifetime, scopes, bounds, shape CHECKs | migration consistency test; constraint-rejection API test |
| One session per request, no transaction across I/O | resolver commits before the handler; Redis outside a held transaction | review against `app/db/CLAUDE.md`; existing connection-budget tests |
| Thin handlers, services without FastAPI | admin endpoints call one service function | review; `rg "fastapi" backend/app/services/service_token_service.py` is empty |
| Bounds and 429/503 with Retry-After | per-token rate and concurrency | API tests |
| Contract generated from code, frontend types from contract | OpenAPI regen + generated types | `generate-openapi.py --check`, `api-types-current` hook |
| No duplicate of something that exists | shared `bearer_secret`, reuse limiter, fairness, SCIM UI pieces | review question: "is there an existing helper for this?" |
| Format, lint, types as gates | ruff, mypy, bandit, eslint, svelte-check, prettier | pre-commit on every commit; `scripts/safe-precommit.sh run --all-files` and `--hook-stage pre-push` in the wave |
| i18n in 12 locales | section 14 keys | `i18n-parity` hook, `npm run check:i18n` |
| Docs and libraries first | section 5 citations | review |
| Never silence a linter | the `S105`/`B105` false positive on `TOKEN_PREFIX` gets a `# noqa: S105 - <reason>  # nosec B105` comment exactly as `scim_token_service.py:37` does, nothing else | review |

## 19. Implementation steps (one commit each, conventional commits, one scope)

Each step lists its light verification; the wave covers the rest. Commit with hooks on, never `--no-verify`.

1. `refactor(auth): share one bearer secret digest helper`
   `app/auth/bearer_secret.py`; `scim_token_service.hash_token` delegates. Verify: SCIM unit tests that need no
   database, the new digest unit test.
2. `feat(db): add the service_token table and the service auth type`
   `core/auth_types.py`, `core/service_scopes.py`, constants, `models/service_token.py`, `models/user.py`
   `__table_args__`, `models/__init__.py`, `v473_add_service_tokens.py`, detection arm, `_MODERN_CHAIN`,
   single-source test pin, erasure registry, FK dispositions, migration consistency test. Verify: static migration and
   single-source tests (light); wave: reset dev + restart over existing DB, drift phase.
3. `feat(auth): resolve service tokens in get_current_user, closed by default`
   `service_token_format.py`, `service_token_queries.py`, `service_token_service.py` (verify path),
   `service_token_auth.py`, `dependencies.py` changes, optional-auth and WebSocket short-circuits, lifecycle gate
   exemptions, `hit_service_token_limit`, metrics, refusal audit event, redaction filter. No route is opened yet, so
   every route refuses a token. Verify: format, schemas, filter, declaration test (passes with an empty route table).
4. `feat(auth): keep service accounts out of sign-in, linking and identity edits`
   Section 9 guards 1-8. Verify: light unit tests for `assert_interactive_account` and the account-linking rule.
5. `feat(api): open the media submit, read and delete routes to service tokens`
   `api/service_scopes.py`, the seven routes, owner-only rule in `uuid_helpers` and `trash_access`,
   `tests/fixtures/service_token_routes.py`, the sweep test, `oauth2_scheme` scopes, OpenAPI + generated types.
   Verify: declaration-consistency test now covers seven routes; `generate-openapi.py --check`.
6. `feat(api): add super_admin routes for service accounts and tokens`
   Endpoints, schemas, issue/rotate/revoke/list in the service, router mount, admin audit events, every registry in
   section 16, OpenAPI + generated types. Verify: privilege-tier and platform-matrix tests (static), schema tests.
7. `feat(frontend): manage service accounts and tokens in authentication settings`
   API module, four components, tab and loader, `UserManagementTable` badge, audit viewer events, 12 locales,
   component tests. Verify: vitest for touched files, svelte-check, i18n parity (hooks).
8. `test(e2e): cover the service token admin flow`
   E2E test from 17.2 (pending wave run).
9. `docs(auth): document service tokens for API clients`
   docs-site page and sidebar, admin guide links, nested `CLAUDE.md` notes, CHANGELOG, downstream-changes row.
10. Wave (coordinator): merge `--no-ff`, run `./scripts/run-integration-tests.sh` (unit/API, integration, schema
    drift), `./scripts/e2e/run-e2e.sh` (or the e2e phase of `run-dev-tests.sh --full`), both pre-commit tiers,
    the mutation proofs in 17.3, and look at the tab in a browser. Reds go back to one lane.

Steps 1, 2 and 7 (once the schema names from step 6 are fixed) can run as parallel lanes in separate worktrees; 3
depends on 2; 4 and 5 depend on 3; 6 depends on 3; 8 depends on 6 and 7.

## 20. Risks and open questions

**Owner questions (each has a default the plan already follows):**

1. **Legal processing gate.** With required legal documents configured, a service account's uploads are refused
   (it has accepted nothing). Default: no bypass in this issue; the docs say so. Proposed follow-up: a super_admin
   attestation that records acceptance on the service account's behalf, audited with the admin as actor.
2. **Admin tier.** Default super_admin (SCIM precedent). Plain admins can still deactivate or delete the account from
   the Users page. Say if plain admins should also issue tokens.
3. **Release.** The issue is milestone v0.8.0 but the branch is based on `release/v0.7.0`. Confirm the target, which
   decides the CHANGELOG section, the downstream-changes file and the migration number check.

**Risks:**

- Revision number collision with a parallel lane (mitigated by 6.4 step 1).
- A future route copied from an opened one with only some paths converted refuses tokens (safe direction); the
  declaration-consistency test names it.
- Soft concurrency cap can overshoot under a burst (11, accepted and documented).
- Refusal audit is throttled, so a flood shows as a metric, not as one audit event per request (12, accepted).
- A stale `pending` row from an abandoned prepare counts toward the cap until the consumer cancels it or the orphan
  sweeper removes it; the docs tell the consumer to `DELETE` an upload it abandons.
