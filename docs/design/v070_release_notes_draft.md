# v0.7.0 release notes (draft for owner approval)

Internal draft. Source of truth is the Unreleased section of `CHANGELOG.md`; this is a
condensed, neutral summary. Upgrade steps: `docs-site/docs/operations/upgrading-to-0-7-0.md`.

## Highlights

- **Trash for deleted files.** Deleting a file moves it to a trash page where it can be
  restored; the retention period is 30 days by default and an administrator can set 1 to 90.
  `DELETE /api/files/{uuid}` keeps its route and 204 answer.
- **Legal holds.** Administrators can freeze a file or collection without taking it down.
  A held file's content cannot be edited; the gallery has a Legal hold filter and badge.
- **Organization ownership and scheduled erasure.** An organization has an owner; erasures
  requested by an organization administrator are scheduled and can be cancelled before they run.
- **Multi-track audio.** Choose which audio track of a file is transcribed, see a language
  mismatch notice, and force the transcription language when reprocessing.
- **AI usage limits.** Per-user daily and per-instance monthly LLM token caps in admin settings.
- **Scale and reliability.** Multiple API worker processes with aggregated `/metrics`, bounded
  database waits (503 with `Retry-After` under overload), fair sharing of transcription queues
  between users, many query and startup performance fixes, and a concurrent-user load test.
- **Public read-only demo mode** (`DEMO_MODE=true`).
- **Video.js 10 player** replaces Plyr; SvelteKit 3 and TypeScript 6 on the frontend.
- **Interface.** Right-to-left layout fixes, plural forms in all 12 languages, and a notice that
  non-English translations are machine-generated.

## Fixed

- Outages of Redis, OpenSearch, object storage or the broker no longer read as empty results or
  success in many API, task and service paths; they surface as errors (see upgrade notes for the
  status-code changes).
- LDAP logins with StartTLS were always refused; StartTLS now runs.
- LDAP sign-in tells a directory outage from a wrong password. An outage answers 503 with
  `Retry-After` and does not count toward lockout, so people who retry are no longer locked out.
  **Operator note:** monitoring that watched for 401 during a directory outage will now see 503.
- A failed nested-group lookup no longer deactivates a user during directory sync.
- A username containing braces no longer breaks LDAP sign-in.
- The sign-in speed target is 800 ms at the 95th percentile, which matches the measured cost of the
  FIPS password hash.
- Migrations work through connection proxies that reject startup parameters.
- Tags stay inside the file's organization.
- Amazon Transcribe medical model job parameters.
- Expired refresh tokens are now deleted.

## Security

- Production API and docs ports bind to loopback by default.
- LDAP certificate verification and stricter startup checks.
- Undecryptable stored secrets raise an error rather than reading as "no secret".
- Governance audit events are written in the same transaction as the change, through an outbox.
- **Signed update downloads.** `setup-opentranscribe.sh` and `./opentranscribe.sh update-full`
  verify a signed file list and refuse unsigned, tampered or older releases. **Operator action:**
  `--allow-unsigned` is needed only for releases before 0.7.0 and branch installs;
  `--allow-downgrade` is needed to go back to an older signed release on purpose.
- **Signed container images.** Every published image is signed with cosign and recorded in the public
  Rekor log. **Operator option:** check an image with `cosign verify --key security/keys/cosign.pub`
  (see "Verify our container images" in the docs).
- All audit events are stored durably first and indexed into OpenSearch off the request thread, so a
  slow search engine no longer slows requests. Migration v472 runs automatically. New alert
  `AuditSpoolDegraded` fires when events fall back to indexing on the request.
- Builds install npm packages with `--ignore-scripts`.
- Dependency updates (Celery 5.7, SQLAlchemy 2.0.58, Pydantic 2.14.3, SvelteKit 3.4 and others), base
  images PostgreSQL 17.12, Redis 8.2.11 and nginx 1.31.10, pinned GitHub Actions, and a licence
  inventory.

## Search engine

- **Operator action: back up first.** The bundled OpenSearch is now 3.10.1 (was 3.4.0). The upgrade
  happens in place and needs no reindex. OpenSearch cannot be downgraded, so a rollback means
  restoring from the backup.

## Internal

- Internal refactoring for maintainability.

## Changed defaults and operator actions

See the upgrade page: OpenSearch backup, signed updates, LDAP 503 for monitoring, separate `migrate` service, loopback port binding, API/DB timeouts,
settings that moved into the admin UI, paged speaker list API, extension import paths
(seam version 14).

## Optional anonymous usage report

Off by default and a double opt-in (`DO_NOT_TRACK=0` plus configuration).

## Open points for the owner

- Confirm the headline order and whether the public demo belongs in the notes.
- Confirm no further migrations land before tagging (latest: v472).
