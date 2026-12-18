# Sessions, revocation and audit conventions

Detail moved out of `backend/app/auth/CLAUDE.md`.

## Sessions

- **A session IS a `refresh_token` row.** Concurrent-session limits, rotation, revocation, the
  #324 fail-closed fallback and (since `v377`) idle/absolute timeouts all key off those rows.
  `session.py` once carried a Redis `SessionManager` doing the timeout half with zero call sites;
  it was deleted, not wired up: two owners would enforce against different session sets once Redis
  and Postgres diverged, and Redis is a cache here, not the system of record (commit `900cad2a6`).
- Refresh tokens rotate on every use via one conditional claim (`UPDATE ... WHERE revoked_at IS
  NULL`), so a token is spent once. A spent token presented again revokes its session's family
  (rows sharing `absolute_expires_at`; RFC 9700 section 4.14.2, `auth.token.reuse`).
- `absolute_expires_at` is carried forward, never recomputed: it is the only cap on a client that
  refreshes forever (`expires_at` moves with each rotation). `last_activity_at` is the half that
  moves. Both are nullable and un-backfilled: NULL means "no cap recorded", treated as valid and
  stamped on the row's first rotation, so upgrading does not sign everyone out a second time.
- Idle timeout is checked at refresh, not per request. Polling endpoints and WebSocket keepalives
  would reset a per-request clock continuously and the control would never fire. The error is
  bounded by the access-token lifetime.
- Registry (external-IdP) sessions have no row (#1106). Idle is enforced by the SPA
  (`frontend/src/lib/auth/idleGuard.ts`, fed by `/auth/methods`); absolute is enforced by
  `external_session.py` on the token's `auth_time` (never `iat`) at all three verifier call sites,
  before JIT sync. No `auth_time` from the verifier means not enforced (one warning), not refused.
- TOTP per RFC 6238/4226. MFA tokens are single-use: the JTI is blacklisted in Redis.

## Revocation

Changing a credential or a privilege must revoke sessions: go through
`services/accounts/account_security_service.py` (it also applies the password policy and writes
the audit event; these were once applied inconsistently across `users.py`, `admin.py`,
`password_reset.py`). Access tokens are stateless, so revocation reaches them via a per-user epoch
(`token_service.stamp_user_revocation_epoch`), not a JTI list.

- The WebSocket handshake (`api/websockets/handshake.py`) applies the same verdict:
  `token_service.access_token_revoked(payload, db)`, one function shared with the HTTP
  dependencies, plus the lifecycle gate `admitted_on_optional_auth`. A copy that dropped `iat`
  once let logout-all miss the handshake.
- Open sockets are closed with 4004 (`SESSION_REVOKED_CLOSE`) when the epoch is stamped
  (`ConnectionManager.close_revoked`, fed by `publish_session_revocation`), judged by the socket
  token's own `iat` so clock skew cannot keep one open. A single-session `/logout` closes the
  sockets of the token it blacklists (`publish_token_revocation` -> `close_token`). Every socket
  closes when its access token expires (`_receive_until`).
- The token store re-probes Redis after a degraded fall-back (`REDIS_REPROBE_SECONDS`, one probe
  per interval); this replica keeps the database verdict for tokens issued before recovery
  (`_predates_recovery`), and epochs it could not write are replayed into Redis on recovery
  (`auth/revocation_backlog.py`, a Lua write that never lowers a newer epoch). The backlog is in
  memory: a restart of the stamping process before Redis returns loses it.

## Audit log

- Auth events go to the audit log, which is OpenSearch-backed (`audit.py`), not a table, and never
  directly from a request: `AuditLogger.log` writes the audit line, then commits the event to
  `audit_outbox` through `async_recorder` (installed by `services/audit/audit_spool.py` `install()`
  at API startup only; workers index synchronously because a spool pool per prefork child overruns
  `max_connections`, see `test_db_connection_budget.py`; `app.auth` cannot import `app.services`)
  and the relay indexes in bulk. Class A (governance, sign-in) events are staged in the change's
  transaction; the rest commit on a pool of their own so they survive the caller's rollback. A
  failed outbox write (or `AUDIT_LOG_ASYNC_INDEXING=false`, forced in the unit suite) indexes
  synchronously. Plan: `docs/design/audit_indexing_outbox_plan.md`; reads: `audit_query.py`.
- Password sign-in: a DB failure is 503 never 401, no connection is held across the hash, and its
  login/session events are staged in the outbox in the mint's commit
  (`create_refresh_token(audit_stager=)`; call `record_successful_login(user)` BEFORE the mint);
  see the `direct_auth`, `login` and `login_completion` docstrings.
- **A resource event names its OWN tenant** (#1277): `log(..., resource_type=, resource_uuid=,
  tenant_scope="org"|"personal")` are typed top-level keywords. `build_org_scope_clause`'s legacy
  branch refuses any event carrying `tenant_scope`, so a member's personal-file event is never
  readable by their org admins. Content events go through
  `services/audit/content_audit.py:record_content_event`, not `audit_logger.log`; governance events
  (membership, visibility, holds, held-file edits) through `stage_content_event` (`audit_outbox`
  row, v459, #1329).
- **`user_id` is the ACTOR; the subject goes in `target_user_id` / `target_username`** (issue
  #443). An access-control invariant: `query_audit_logs` filters on both (the subject filter is
  #828; both `/audit-logs` endpoints expose it, org-scoped like `user_id`), and
  `build_org_scope_clause` attributes un-stamped events to an org by member user-id, so keying on
  the subject changes who can see the record. For a system actor (directory-sync sweep, IdP
  reconciliation, a SCIM token) `user_id` is `None`, never the subject. Target fields are omitted
  when unset. `tests/unit/auth/test_audit_actor_target.py` enforces it by AST over every administrative
  emitter; a subject only in `details` fails, since `details` is a dynamic mapping no single query
  can search.
- Privacy events (#1280): `ORG_POLICY_CHANGE` (`details` is `{"fields": [names]}`, NEVER a value),
  `PRIVACY_VOICEPRINT_PURGE` / `PRIVACY_GENDER_PURGE` (one per target per phase, counts only). All
  stamped with `organization_id=`; a purge of another person's data sets `target_user_id`. Emit
  purge events through `services/privacy/purge_report.py:audit_purge`.
- Audit export: `audit_export.py` is the one writer for `GET /admin/audit-logs/export` and
  `GET /org-admin/audit-logs/export` (`EXPORT_COLUMNS`, formula-neutral CSV via `utils/csv_safe.py`,
  `X-Export-Truncated`), reads through `query_audit_logs` capped at `AUDIT_EXPORT_MAX_ROWS`, writes
  `audit.export`. Don't add a third hand-rolled export.
