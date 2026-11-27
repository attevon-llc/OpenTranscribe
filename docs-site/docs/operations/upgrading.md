---
sidebar_position: 3
title: Upgrading
description: How to safely upgrade OpenTranscribe between versions
---

# Upgrading

This guide covers how to safely upgrade OpenTranscribe between versions, including pre-upgrade preparation, the upgrade process, and rollback procedures.

## Pre-Upgrade Checklist

Before upgrading, complete these steps:

1. **Back up the database** -- this is non-negotiable
   ```bash
   ./opentranscribe.sh backup
   ```
   The command writes the dump and a `.voiceprints.ndjson` artifact beside it; keep the two together.
   A bare `pg_dump` is **not** an equivalent: PostgreSQL holds no speaker voiceprints, so a dump on
   its own cannot restore them (see [Backup & Restore](./backup-restore.md)).
   (In a git clone of the repo, `./opentr.sh backup` does the same thing.)
2. **Note your current version**
   ```bash
   ./opentranscribe.sh version
   # or, without the script:
   curl -s http://localhost:5174/api/version
   curl -s http://localhost:5174/health | python3 -m json.tool
   ```
3. **Read the changelog** for the target version at [CHANGELOG.md](https://github.com/attevon-llc/OpenTranscribe/blob/master/CHANGELOG.md)
4. **Check for breaking changes** -- major version bumps or migration notes
5. **Test in staging first** if you have a staging environment

:::danger
Always back up your database before upgrading. Database migrations run automatically on startup and cannot be undone without a backup.
:::

## Object store: MinIO to Silo

:::warning[Everyone upgrading is affected]
The bundled S3 object store, the `minio` service, now runs **Silo** (a maintained fork of MinIO)
instead of MinIO. MinIO's images can no longer be pulled, and its last community release line has
published HIGH-severity advisories with no community fix. Your settings, ports, bucket names and
data volume do not change. Read this section before you upgrade. Background:
[Object storage](./object-storage.md).
:::

**What happens automatically.** `./opentranscribe.sh update` fetches the new compose file, pulls
the Silo image (`docker.io/pgsty/silo`, pinned by digest) and recreates the `minio` service on the
**same data volume**. No data is copied or converted, and your `.env` needs no change.

**Before you upgrade**

1. Back up the database (`./opentranscribe.sh backup`).
2. Confirm your media backups. If you use the [Media Mirror](./backup-restore.md#media-mirror-in-app-incremental),
   check that its last run succeeded.
3. The media volume is reused in place. If you can, snapshot it first (a filesystem or LVM/ZFS
   snapshot, or a copy of the NAS directory). This is the only reliable way back, see Rollback.

**Verify after the upgrade**

- `./opentranscribe.sh status` (or `docker compose ps`) shows `minio` healthy.
- `docker compose exec minio silo --version` prints a Silo release.
- Open an existing recording: it plays, and its download and export work.
- Upload a new file and let it process. Try one larger than `MULTIPART_THRESHOLD_MB` (default 512)
  if you can.
- If you use quarantine, quarantine a test file and confirm an already-open media URL stops
  working.

**Troubleshooting**

- *Image pull fails:* check that the host can reach `registry-1.docker.io`, and that the compose
  file is the 0.6.0 one (`image:` should name `pgsty/silo`, not `quay.io/minio/minio`). Do not
  point it back at a MinIO registry: those pulls are refused.
- *`minio` stays unhealthy:* read `docker compose logs minio`. The health check is
  `curl -f http://localhost:9000/minio/health/live` and the first start has a 60 second grace
  period. A very large data volume can need longer.
- *Permission errors on the data directory:* the container runs as the same user as before, so
  this normally means the volume or NAS path changed ownership outside the upgrade. Restore the
  previous ownership.
- *Offline or air-gapped:* the image to save and load is now the Silo reference, see
  [Offline installation](../installation/offline-installation.md).

**Rollback.** Re-pinning the previous compose file and MinIO image does not make the data safe by
itself. Silo's documentation does not promise that a volume it has used can be read by old MinIO,
so a downgrade is not guaranteed safe. If you need to go back, stop the stack,
restore the volume snapshot you took before upgrading, then follow [Rolling Back](#rolling-back). The old MinIO
image is only still available on hosts that have it cached, and it carries the unpatched
advisories, so treat it as a short-term emergency measure.

## Standard Upgrade Process

### Using opentranscribe.sh (Recommended)

```bash
# Pull the newest images for your pinned version and restart
./opentranscribe.sh update

# Move to a specific release
./opentranscribe.sh update --version v0.5.0

# Also refresh compose files, scripts and the .env template
./opentranscribe.sh update-full
```

:::note[`opentranscribe.sh`, not `opentr.sh`]
`opentranscribe.sh` is the management script the installer places next to your
compose files — it is what you have. `opentr.sh` is the *development* script and
only exists in a git clone of the repository. This page previously said
`./opentr.sh update`, which no installed deployment can run.
:::

`update` pulls the new images before it takes the running stack down, so a failed pull
(offline registry, wrong tag) leaves the old version serving and `.env` untouched. It
then restarts in phases, polling the backend's own `/health`
rather than letting Compose decide when the backend is ready. That matters on an
upgrade: running the migration chain on a populated database can take minutes,
and Compose's dependency resolver would otherwise give up and terminate the
backend mid-migration.

Migrations run automatically before the backend starts: from 0.7.0 the compose files
run a one-shot `migrate` service first, and the backend only starts once it has
finished (see [How migrations run](#how-migrations-run)). When it is finished, the
script prints the version that is actually running.

### Signed downloads (from v0.7.0)

`update-full` (and the installer) download your compose files and scripts from the release tag. From v0.7.0
each release carries a signed list of the SHA-256 of every one of those files, and the script refuses to
use a file that does not match. The signature is checked with a public key built into
`opentranscribe.sh` / `setup-opentranscribe.sh` (needs `openssl`, present on Linux and macOS), so a
tampered mirror, a rewritten tag or a stolen repository token cannot change the **deployment files and
scripts** that run on your host without the release signing key.

This covers those files only. The container images are pulled by tag and are protected by their own
signatures, handled by the image-signing work (cosign, the same key pair); this page does not verify them.

Every file is downloaded and checked first, and all of them are installed together only when every one
passed. If anything fails (no signed metadata for the ref, an invalid or missing signature, a file whose
hash differs, a file missing from the signed list, a server error), `update-full` stops with the previous
files untouched. An *invalid* signature or a hash mismatch is never accepted, not even with the override
below: do not work around it, report it.

**Rollback protection.** A valid signature proves who signed a release, not that it is the newest. After a
verified `update-full` the release is recorded in `.opentranscribe-release`, and a later `update-full`
refuses a signed release older than that one unless you add `--allow-downgrade` (for a deliberate
rollback, together with the database advice under [Rolling Back](#rolling-back)). A fresh install has no
earlier version to compare with: someone who can change which release GitHub marks as latest could point
the installer at an older, genuinely signed release. Pin the version you want with `--version`.

Releases older than v0.7.0 and branch installs publish no signed metadata. To install or move to one
anyway, accept the risk for that one run:

```bash
./opentranscribe.sh update-full --allow-unsigned          # existing install
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash -s -- --version v0.6.1 --allow-unsigned
```

The override is a command-line flag only: it is never remembered and is not read from the environment, and
it only covers a ref that publishes no signed metadata at all. What this does not cover: the first download
of `setup-opentranscribe.sh` itself (protected only by HTTPS to GitHub), and the very first upgrade from a
version before 0.7.0, whose `opentranscribe.sh` cannot verify anything. After that one upgrade, every
`update-full` verifies.

### Manual Upgrade

```bash
# Pull new images
docker compose pull

# Restart services with new images
docker compose up -d --force-recreate
```

### Upgrading to a Specific Version

Every service image resolves `${OT_IMAGE_TAG:-latest}`, so pinning is one
setting rather than an edit to each service:

```bash
# Recommended — sets OT_IMAGE_TAG in .env, then pulls and restarts in phases
./opentranscribe.sh update --version v0.5.0

# Equivalent by hand
echo 'OT_IMAGE_TAG=v0.5.0' >> .env
docker compose pull && docker compose up -d --force-recreate
```

A fresh install pins itself to the release it installed, so a deployment tracks a
known version rather than whatever `:latest` happens to be. See the
[releases page](https://github.com/attevon-llc/OpenTranscribe/releases) for
available versions.

### Returning to the previous version

```bash
./opentranscribe.sh update --rollback
```

This re-pins the image tag recorded by the last `update --version`.

:::danger[Images roll back; the database does not]
The migration chain is one-way. Rolling images back does **not** revert schema
changes, and an older image may not be able to read the newer schema. A real
rollback means restoring the backup you took before upgrading. `update` refuses a
downgrade unless you pass `--rollback` or `--force-downgrade`.

`update --rollback` also checks, before touching anything, whether the version
you are rolling back to can even read the database as it currently stands — if
it cannot, it refuses (exit 1) and tells you to restore a pre-upgrade backup
first. Override with `--force-downgrade` if you are certain.
:::

## Skipping Versions

**You do not need to stop at every intermediate release.** The Alembic migration
chain is linear and cumulative — upgrading straight from an older release to a
newer one replays every revision in between in order, the same way a run
through each intermediate version would. No intermediate stop is required.

That said, "supported in principle" and "tested" are different claims, and this
project is explicit about which is which: **the only upgrade paths exercised by
the release rehearsal are jumps from the newest published release of each of the
last 2 minor series below the target** (`OT_UPGRADE_SOURCE_MINORS`, default `2`,
in `scripts/release-tests/lib/versions.sh`). For a v0.5.0 release that means
v0.4.1 → v0.5.0 and v0.3.3 → v0.5.0 are both rehearsed before the release ships.
**Every other starting version is untested** — not unsupported in principle
(the migration chain does not care where it starts), but genuinely never run by
anyone before you. Treat that distinction as real: a jump through an untested
source can surface a migration ordering issue, a stale bootstrap assumption, or
an old schema shape that nothing has looked at recently. `./scripts/release-tests/
test-upgrade.sh --list-sources` prints the exact pair a given release rehearsed.

If you are further back than the newest tested source in your series, **hop
through the newest release of that series first** rather than jumping straight
to the target from further back — e.g. from v0.4.0, upgrade to v0.4.1 (or
straight to the target, if v0.4.0's own series was one of the tested sources),
not from three minors back in one leap. This keeps your upgrade inside the set
that was actually rehearsed, rather than outside it.

**Back up before every leg**, not just the first — see
[Pre-Upgrade Checklist](#pre-upgrade-checklist) and
[Backup & Restore](./backup-restore.md). A multi-version jump that fails partway
through should be recoverable from the backup taken immediately before it, not
from one taken several versions ago.

**What skipping versions does NOT carry you past:**

1. **Manual, one-time steps that ship in an intermediate release and are not
   themselves a migration.** The clearest example is the `speakers_v3` →
   `speakers_v4` voiceprint embedding migration (see
   [Embedding Migration (v3 to v4)](#embedding-migration-v3-to-v4) below) — it is
   run **from the settings UI** (Settings → Data & Storage → Speaker Embedding System), not from Alembic, so skipping past the
   release that introduced it means you still need to open that panel and run
   it after you land, exactly as if you had stopped there.
2. **`.env` variables added in a version you skipped.** Diff your `.env` against
   the **current** `.env.example` *after* upgrading, not before — a variable
   added three versions ago has a coded default that keeps the app running, but
   you may want to set it deliberately rather than silently inherit the default.

## Database Migrations

### How Migrations Work

OpenTranscribe uses Alembic for database schema migrations. Each time the stack starts, the migration step automatically:

1. Detects the current database schema version
2. Stamps untracked databases with the appropriate version
3. Runs any pending migrations to bring the database up to date

You do not need to run migrations manually -- they execute automatically.

### How migrations run

Migrations run once per start, in a dedicated one-shot step, never in every API process:

- **The shipped compose files (0.7.0 and later)** define a `migrate` service that runs
  `python -m app.startup.migrate` with the backend image and then exits. `backend` and every
  Celery worker wait for it to **exit successfully**
  (`depends_on: condition: service_completed_successfully`), and the backend is started with
  `RUN_MIGRATIONS_ON_STARTUP=false`, so it never migrates itself. If the migration fails, the
  backend is not started at all. Read why in the step's own log:

  ```bash
  ./opentranscribe.sh logs migrate          # or: docker compose logs migrate
  ```

  Its exit code says what happened: `0` done, `1` a migration failed, `3` another process
  held the migration lock for longer than `MIGRATION_LOCK_TIMEOUT_S` (default 900 s; the log
  names that process), `4` the database did not accept connections.
- **Compose files from before 0.7.0** have no `migrate` service. Their backend keeps the
  default `RUN_MIGRATIONS_ON_STARTUP=true` and migrates on startup, as before. Upgrading the
  images without replacing the compose files therefore still migrates.
- **The development stack** (`./opentr.sh start dev`) runs the `migrate` service *and* keeps
  migrating in the backend, so a hot reload or `./opentr.sh restart-backend` applies a revision
  you just added. The second run finds the schema up to date. With the database role split
  (`POSTGRES_APP_USER`) the backend holds no owner credentials and does not migrate: re-run
  `./opentr.sh start dev` after adding a revision.
- **Kubernetes / ECS / any orchestrator**: run `python -m app.startup.migrate` as a Job (or a
  Helm pre-upgrade hook) with the backend image and the backend's database settings, and start
  the API with `RUN_MIGRATIONS_ON_STARTUP=false`. Use a Job rather than an init container: an
  init container runs once per pod. A pod that starts before the Job finishes answers 503 on
  `/health/ready` until the schema is at head, so it never receives traffic against an old
  schema.

Two migration runners at once are safe: they take turns on a PostgreSQL advisory lock, and the
second finds the schema up to date.

### Current Migration Chain

The migration chain progresses through these versions:

| Migration | Description |
|-----------|-------------|
| `v010` | Baseline schema |
| `v020` | System settings |
| `v030` | LDAP authentication |
| `v031` | Keycloak and PKI auth |
| `v040` | FedRAMP compliance fields |
| `v050` | Search settings |
| `v060` | Transcript overlap |
| `v070-v073` | PKI security, segment constraints, status enum |
| `v080` | Auth configuration |
| `v090-v091` | Error categories, speaker suggestion source |
| `v100-v120` | Query performance indexes |
| `v130-v140` | Processing model tracking, word timestamps |
| `v150-v170` | File retention, local fallback, Keycloak refresh tokens |
| `v180-v190` | Speaker attributes, collection default prompts |
| `v200-v211` | Schema reconciliation, groups and sharing |
| `v220-v270` | Speaker clusters, auto labeling, quality metrics, ASR providers, avatars |
| `v280-v320` | Upload sessions, gender fields, speaker constraints, cluster names |
| `v330` | Shared configs and prompts |
| `v340` | User media sources |
| `v350` | Diarization disabled flag |
| `v351` | AI summary settings |
| `v352` | Requested Whisper model per-transcription |
| `v353` | Segment unique index fix |
| `v355` | Independent diarization provider settings |
| `v360-v362` | Pipeline timing instrumentation (durable wall-clock metrics, imohash fingerprinting) |
| `v363` | AWS Transcribe dual-credential support (access key ID column) |
| `v364` | Content redaction columns (PII / profanity / toxicity) |
| `v365` | Prompt sharing attribution |
| `v366` | Watch Sources auto-import tables (issue #26) |
| `v367`, `v371` | Cloud-edition multitenancy seams + a schema-shape repair for pre-release deployments |
| `v368` | Defensive guard: native `uuid` column type on every identifier |
| `v369`, `v377` | Superuser/role invariant hardening — see [Breaking Changes (v0.5.0)](#breaking-changes-v050) |
| `v370` | Media file quarantine / takedown columns |
| `v372-v373` | Organization-scoped audit events and speaker clusters (issue #262) |
| `v374` | Per-user tag ownership (security fix for cross-user tag-name disclosure) |
| `v375-v376` | RAG chat tables and chat projects (issues #52, #360) |
| `v378` | Directory (LDAP/OIDC) group-to-in-app-group mapping |
| `v379-v380` | OIDC config/identity rename — see [The OIDC surface is renamed](#the-oidc-surface-is-renamed--configuration-keys-routes-and-the-admin-tab) |
| `v381` | Administrator approval state for newly provisioned accounts |
| `v382` | SCIM 2.0 bearer tokens |
| `v383` | SAML auth type and identity column (issue #35) |
| `v384` | Chat reasoning-content column (collapsible "thinking" display) |
| `v385` | Drop orphaned tables left by removed features (issue #398) |
| `v386-v387` | Tag sharing with users/groups, plus actor-FK and CHECK-constraint repairs |
| `v388` | Tenant scope for `user_group` (issue #262) |
| `v389` | Erasure ledger — durable record of GDPR Art. 17 erasure requests (#442) |
| `v390` | Deterministic ingest artifacts for the no-LLM summary tier (#383/#403) |
| `v391` | `media_file.recorded_date` and its provenance (#403) |
| `v392` | `media_file.redaction_coverage` — which detectors a scan actually ran (#403) |
| `v393` | Timing columns for transcribe-diarize overlap and progressive presentation |
| `v397` | `user.platform_super_admin_link_authorized` (defaults to false, no behaviour change) (#993) |
| `v420`, `v422` | Tags and collections belong to one tenant (organization or personal) (#1050, #1051) |
| `v421` | `media_file.playback_path`: a browser-playable rendition for formats browsers cannot play |
| `v430` | Per-tenant unique names for speaker profiles, speaker collections and vocabulary (#1110) |
| `v431` | `media_file.duration_source`: where a file's duration came from (#969) |
| `v432` | Support-access grants and their use log (#1122) |
| `v433` | Per-file transcription request (speaker range, skip-diarization); watch-source 1/20 default dropped (#1198, #1202, #1203) |
| `v434`, `v436` | Settings-only data fixes for speaker-detection choices that could no longer run (#1225, #1228) |
| `v437` | `media_file.processing_provenance`: which provider and model completed each step (#1229) |
| `v438` | `speaker_correction_carryover`: speaker corrections survive a re-run of the file (#1233) |
| `v439` | `suggestion_source` stamped on provably voiceprint-matched legacy speaker suggestions (#1233) |
| `v440` | `user.password_last_self_changed_at`: the minimum password age counts from the holder's own change, so the first change is allowed at once |
| `v441` | `legal_acceptance`: records which administrator acknowledged which version of a legal document |
| `v442` | `media_file.takedown_origin`: which authority (operator or organization) holds a taken-down file (#1253) |
| `v443` | `takedown_notice` and `takedown_notice_file`: a durable record of each legal notice and the files it covers (#1254) |
| `v444` | `takedown_notification`: a log of who was told about a takedown (#1254) |
| `v445` | `organization_policy`: per-organization voiceprint and gender switches and redaction floor (#1280) |
| `v446` | `collection.visibility`: an organization collection can be restricted to its named people (#1275) |
| `v447` | `content_hold` and `content_hold_file`: organization legal holds on files and collections (#1276) |
| `v448` | `uq_task_active_per_file_type`: at most one active task row per file and step; marks superseded stale rows failed first and briefly locks the `task` table (writers wait) while it builds (#1185) |
| `v449` | `speaker.identity_source` (whether a speaker's name and profile link came from a person or a voiceprint match) and its record: `identity_source_at`, `identity_source_user_id`, `identity_source_detail`, `suggestion_detail`; marks existing identities a voiceprint demonstrably wrote (#1280) |
| `v450`-`v451` | `legal_acceptance`: acceptance context and profile interaction; records survive account deletion (pseudonymised) |
| `v452` | `erasure_receipt`: a receipt for each completed erasure |
| `v453`, `v457` | Audit-record immutability triggers and their follow-ups, see [Audit record integrity](./audit-integrity.md) |
| `v454` | Per-file voiceprint consent on `media_file` |
| `v455` | Self-service erasure requests |
| `v456` | Unique object-key indexes (built without blocking startup) |
| `v458` | Index on machine-assigned speaker identity |
| `v459` | Audit outbox |
| `v460` | LLM token budget |
| `v461` | Pending privacy purge |
| `v462` | Speaker identity event log |
| `v463` | `media_file` trash |
| `v464` | Erasure grace-period index generalised |
| `v465` | Per-user hidden media |
| `v467` | Content-hold authority |
| `v468` | Organization owner |
| `v469` | `media_file` audio streams (see [Upgrading to 0.7.0](./upgrading-to-0-7-0.md)) |
| `v470` | `media_file.requested_source_language` (see [Upgrading to 0.7.0](./upgrading-to-0-7-0.md)) |
| `v471` | `owner_since` on the tables an organization content transfer re-owns |
| `v472` | `audit_outbox.line_written` (a flag on each outbox row; see [Upgrading to 0.7.0](./upgrading-to-0-7-0.md)) |

What `v397` to `v449` mean for an existing install, including the few that change data, is
spelled out in [Upgrading to 0.6.0](./upgrading-to-0-6-0.md). For the later releases, see
[Upgrading to 0.6.1](./upgrading-to-0-6-1.md) and [Upgrading to 0.7.0](./upgrading-to-0-7-0.md).

### What to Do if Migrations Fail

If a migration fails on startup:

1. **Check the migrate step's log** for the specific error (on compose files from before 0.7.0,
   and on the development stack, the backend's log has it):
   ```bash
   docker compose logs migrate
   docker compose logs backend | grep -i "alembic\|migration\|error"
   ```
2. **Restore your backup** if the migration left the database in a broken state:
   ```bash
   ./opentranscribe.sh restore backups/opentranscribe-backup-YYYYMMDD-HHMMSS.sql
   ```
   This replaces the database entirely (drop + recreate + replay + verify) rather than
   layering the backup over the broken schema — a plain `psql < backup.sql` into an
   already-populated database fails silently (see
   [Restore Procedures](./backup-restore.md#restoring-the-database)). It stops the
   backend/Celery services, prompts for confirmation (`--yes` to skip), takes a safety
   dump of the current (broken) database first, then — **only if the backup's own
   schema version matches the version that was just running** — restarts services.
   On a mismatch it completes the restore but leaves services **stopped**, and prints
   the two next moves (roll the app back to match the backup, or explicitly opt in to
   letting the current version migrate the backup forward). This is what stops a
   restore from silently re-migrating an older backup forward before you get to look
   at it — see [Rolling Back](#rolling-back) below, and
   [Restore Procedures](./backup-restore.md#restoring-the-database) for the
   `--migrate-forward` / `--no-restart` flags.
   Note this restores **PostgreSQL only** — MinIO and OpenSearch are not rolled back in
   lockstep, so reindex from Settings → Data & Storage → Search & Indexing afterwards if needed.
3. **Report the issue** -- migration failures are bugs. File an issue with the error output.

:::note
All OpenTranscribe migrations use idempotent SQL (`IF NOT EXISTS`, `DO $$ ... END $$` blocks), which means they are safe to re-run. If a migration partially completed, starting the stack again (`./opentranscribe.sh start`) re-runs the migrate step, which attempts to finish it.
:::

## Rolling Back

### Reverting to a Previous Version

If an upgrade causes issues, you can roll back:

```bash
# 1. Stop all services
docker compose down

# 2. Restore the database backup you made before upgrading (drops + recreates + replays +
#    verifies — see Restore Procedures in Backup & Restore for what this does). Because
#    this backup predates the upgrade, its schema head will not match whichever image is
#    still pinned in .env — restore detects that and leaves services STOPPED for you
#    rather than restarting the (still-newer) image over it.
docker compose up -d postgres
./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql

# 3. Re-pin the image tag to the previous version BEFORE starting anything — this is
#    what `update --rollback` does (recommended over the manual pull/tag/up sequence
#    below): it also refuses if the target version cannot read the current schema.
./opentranscribe.sh update --rollback
#    or, for a version not tracked by --rollback's recorded target:
#      docker pull davidamacey/opentranscribe-frontend:vPREVIOUS
#      docker pull davidamacey/opentranscribe-backend:vPREVIOUS
#      docker tag davidamacey/opentranscribe-frontend:vPREVIOUS davidamacey/opentranscribe-frontend:latest
#      docker tag davidamacey/opentranscribe-backend:vPREVIOUS davidamacey/opentranscribe-backend:latest
#      docker compose up -d
```

:::warning
You must restore the database backup when rolling back. Newer migrations may have altered the schema in ways incompatible with older code.
:::

:::danger[The old order corrupted the restore (issue #610)]
This recipe used to restore the database, THEN re-pin the image — steps 3-5 pulled and
tagged the previous version only *after* `./opentranscribe.sh restore` had already restarted
whatever was running. Because the `.env` image tag hadn't moved yet at that point, the
service that restarted was the **newer, still-pinned** image — which runs its own
migrations on startup, and silently migrated the just-restored, deliberately-older
backup straight back to the newer schema before you ever got to step 3. Every operator
who followed the old recipe got the corruption. Re-pinning the image **before** starting
anything (`update --rollback`, step 3 above) is what fixes it; `opentranscribe.sh restore` itself
now also refuses to restart into that trap on its own (see the note in
[What to Do if Migrations Fail](#what-to-do-if-migrations-fail) above).
:::

## Major Version Upgrades

Major version upgrades (e.g., 0.x to 1.x) may include breaking changes that require extra steps.

### Embedding Migration (v3 to v4)

When upgrading across the speaker embedding architecture change:

- **speakers_v3** uses 512-dimensional pyannote embeddings
- **speakers_v4** uses 256-dimensional WeSpeaker embeddings
- The `speakers` alias automatically points to the active index

The migration runs through the Admin UI:

1. Navigate to **Settings → Data & Storage → Speaker Embedding System** (super admin)
2. Start the embedding migration -- this re-extracts embeddings for all speakers
3. Monitor progress in the migration panel
4. Once complete, the alias swaps atomically to the new index

:::tip
Embedding migration can take significant time depending on the number of speakers and media files. Plan accordingly and run during a maintenance window.
:::

### Breaking Changes (v0.5.0)

These affect operators upgrading to v0.5.0 regardless of whether you call the REST API
directly.

#### Six deployment-configuration panels now require `super_admin`, not `admin`

**ASR provider**, **Speech processing**, **Backups**, **Media Mirror**, **Watch sources**,
and the **Redaction policy** floor now require the `super_admin` role instead of `admin`. They
configure how the deployment runs, and several store infrastructure credentials (S3 keys, SMB
passwords, SMTP passwords) that a team-level admin has no reason to read or replace.

:::danger[ACTION REQUIRED if a plain `admin` manages any of those six panels]
Promote that account to `super_admin` (Settings → User Management → Role → Super Admin) **before
upgrading**, or hand the work to an existing super admin. Nothing else changes tier: user
accounts, tasks, search, and speaker maintenance stay at `admin`. Creating additional super
admins from the UI is new in this release — the role selector previously offered only `user`
and `admin`.
:::

#### The OIDC surface is renamed — configuration keys, routes, and the admin tab

Config keys are now `oidc_*`, the admin tab is **OIDC**, and the routes are
`/api/auth/oidc/login` and `/api/auth/oidc/callback`. No identity provider needs
reconfiguring (the registered redirect URI still points at the SPA's `/login` page), and every
`KEYCLOAK_*` environment variable keeps working permanently — the legacy spelling even wins
when both are set. Stored database configuration is renamed automatically by migration `v379`.

What does break: a script that writes `PUT /api/admin/auth-config/keycloak`, reads a
`keycloak_*` key out of `GET /api/admin/auth-config`, or calls
`/api/auth/keycloak/{login,callback}` directly. `GET /api/auth/methods` now reports `"oidc"`
in `methods`; its `keycloak_enabled` field is retained for one minor release so a cached SPA
bundle keeps rendering the SSO button, then removed.

#### `POST /api/auth/token/refresh` now requires the CSRF header for cookie-authenticated clients

Minting a new session from the refresh cookie alone is no longer CSRF-exempt — that's exactly
what a forged cross-site request would target. Browsers are unaffected; the SPA already
double-submits the token, and the CSRF cookie's lifetime was extended to match the refresh
cookie's. **A non-browser API client that sends cookies must now also send `X-CSRF-Token`**;
clients using `Authorization: Bearer` are exempt as before.

#### `PKI_TRUSTED_PROXIES` is now required whenever PKI is enabled

Header-sourced PKI authentication is refused when no trusted proxy is allow-listed, instead of
being accepted with a warning. Hardened deployments already refused to *start* in that
configuration, so this only changes development and evaluation stacks that enabled PKI through
the admin UI. Set it to the address the backend sees the reverse proxy arrive from.

#### `GET /api/auth/methods` no longer always advertises `local`

`methods` previously contained `"local"` unconditionally. It now reflects `local_enabled`, so a
deployment whose identity lives entirely in an external IdP reports only the methods it
actually accepts. The response also gained `local_enabled` and `allow_registration` fields.

### Breaking API Changes

These only affect you if you call the OpenTranscribe REST API directly — from a script,
an integration, or another service. The web UI ships with each release and is always in sync.

The authoritative, always-current schema is the deployment's own OpenAPI document at
`/api/openapi.json` (browsable at `/api/docs`). Check it against your client after any upgrade.

#### `GET /api/files/{uuid}` — `tags` is now an array of objects

`tags` on the **file-detail** response used to be an array of tag name strings. It is now an array
of tag objects, matching what `GET /api/tags` has always returned:

```json
// Before
"tags": ["Important", "Meeting"]

// After
"tags": [
  { "uuid": "019ec90a-3f41-7aaa-8000-0000000000a1", "name": "Important", "source": "manual" },
  { "uuid": "019ec90a-3f41-7aaa-8000-0000000000a2", "name": "Meeting",   "source": "auto_ai" }
]
```

**If you were reading `tags` as strings, read `tag.name` instead** — `file.tags.map(t => t.name)`
in JavaScript, `[t["name"] for t in file["tags"]]` in Python. The two patterns that break are
`", ".join(file["tags"])` and `"Important" in file["tags"]`.

`uuid` and `name` are always present. `source` is nullable: `"manual"` for a tag a user applied,
`"auto_ai"` for one applied by auto-labeling, `null` for tags predating the field.

What did **not** change:

- `GET /api/files` (the list endpoint) has **no** `tags` field, before or after.
- `GET /api/tags`, `POST /api/tags`, `GET /api/tags/unused`,
  `POST /api/tags/files/{uuid}/tags` and `DELETE /api/tags/files/{uuid}/tags/{tag_name}` are
  unchanged — they already returned objects, and the delete route is still keyed by tag **name**.
- Search results still carry `tags` as plain strings (the search index stores tag names).
- No routes, permissions, or tag-visibility rules changed. No database migration is involved.

### Other Major Upgrade Considerations

- **OpenSearch version changes**: a minor upgrade inside 3.x opens the existing indices as they are (see [Upgrading to 0.7.0](./upgrading-to-0-7-0.md#opensearch-moves-from-340-to-3101)); a major version may require reindexing all data
- **Model format changes**: New AI models download automatically on first use
- **Authentication changes**: Review auth settings after upgrading, especially for LDAP/Keycloak configurations
- **Configuration changes**: Compare your `.env` with `.env.example` to identify new required variables

## Verifying the Upgrade

After upgrading, verify everything is working:

### 1. Check Service Health

```bash
# All containers should be running and healthy
./opentranscribe.sh status

# Or check directly
docker compose ps
```

### 2. Check Backend Logs

```bash
# Look for successful startup and migration messages
docker compose logs backend --tail=50

# Verify no migration errors
docker compose logs backend | grep -i "error\|failed\|exception" | head -20
```

### 3. Verify API Health

```bash
curl -s http://localhost:5174/health | python3 -m json.tool
```

### 4. Test Core Functionality

- Log in to the web UI at `http://localhost:5173`
- Verify existing transcripts are accessible
- Search for a known transcript to confirm OpenSearch is working
- Upload a short test file to verify the transcription pipeline

### 5. Check Version

Confirm the UI footer or API response shows the expected version number.

## Common Upgrade Issues

### Container Fails to Start

```bash
# Check logs for the failing service
docker compose logs <service-name> --tail=100

# Common fix: recreate the container
docker compose up -d --force-recreate <service-name>
```

### Migration Lock Timeout

If the `migrate` step exits with code `3` (or, on compose files from before 0.7.0, the backend hangs
on startup), another session held the migration lock past `MIGRATION_LOCK_TIMEOUT_S` and its log
names that process:

```bash
docker compose logs migrate

# Check for stuck advisory locks in PostgreSQL
docker compose exec postgres psql -U postgres opentranscribe -c "SELECT * FROM pg_locks WHERE locktype = 'advisory';"

# Re-run the migrate step, then start the stack again
./opentranscribe.sh start
```

### Model Compatibility

New versions may require updated AI models. If transcription fails after upgrading:

```bash
# Clear the model cache to force re-download
rm -rf ${MODEL_CACHE_DIR:-./models}/huggingface/hub/
docker compose restart celery-worker
```

### New Environment Variables

If the backend logs show warnings about missing configuration:

```bash
# Compare your .env with the latest template
diff .env .env.example

# Add any missing variables from .env.example to your .env
```

### OpenSearch Index Incompatibility

If search stops working after an upgrade:

```bash
# Check OpenSearch health
curl -s http://localhost:5180/_cluster/health | python3 -m json.tool

# If indices need rebuilding, use Settings > Data & Storage > Search & Indexing >
# "Re-index All Transcripts", or via API (admin access token):
curl -X POST http://localhost:5174/api/search/reindex -H "Authorization: Bearer <token>"
```

### Permission Errors on Model Cache

After upgrading, the container user (UID 1000, GID 999 — `appuser` is created with
`useradd -u 1000` but `groupadd -r`, issue #580) may not have access to cached models:

```bash
# Fix permissions
./scripts/fix-model-permissions.sh

# Or manually
sudo chown -R 1000:999 ${MODEL_CACHE_DIR:-./models}/
```
