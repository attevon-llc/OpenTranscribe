---
title: Upgrading
description: How to safely upgrade OpenTranscribe between versions
---

This guide covers how to safely upgrade OpenTranscribe between versions: preparation, the upgrade
itself, rollback, and what to check afterwards. What changed in a particular release, and what to
check for it, is on that release's page: [Upgrading to 0.7.0](./upgrading-to-0-7-0.md)
(the engine, removed settings, migrations v458 to v496, and a voiceprint upgrade that is one-way:
there is no rollback to 0.6.x), then [Upgrading to 0.6.x](./upgrading-to-0-6-x.md) for older
installs.

:::note[`opentranscribe.sh`, not `opentr.sh`]
`opentranscribe.sh` is the management script the installer places next to your compose files, and it
is what an installed deployment runs. `opentr.sh` is the development script and exists only in a git
clone of the repository. Commands below use `$DC` for Docker Compose run against your stack's own
files: `DC="docker compose $(./opentranscribe.sh compose-files 2>/dev/null)"`.
:::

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
   ```
3. **Read the release's upgrade page and the [changelog](https://github.com/attevon-llc/OpenTranscribe/blob/master/CHANGELOG.md)** for the target version; items marked **Action** can stop an existing install until you adjust a setting.
4. **Test in staging first** if you have a staging environment.

:::danger
Always back up your database before upgrading. The schema upgrade runs in the `migrate` step before the backend starts, and it cannot be undone without a backup.
:::

## Standard Upgrade Process

### Using opentranscribe.sh (Recommended)

```bash
# Pull the newest images for your pinned version and restart
./opentranscribe.sh update

# Move to a specific release
./opentranscribe.sh update --version v0.7.0

# Also refresh compose files, scripts and the .env template
# (set OT_IMAGE_TAG=<release> in .env first; see below)
./opentranscribe.sh update-full
```

`update-full` takes its files from the release `OT_IMAGE_TAG` names in `.env`. With the tag unset or
`latest` it reads the default branch, which publishes no signed file list, and refuses; set the tag
to the release you want first.

`update` pulls the new images before it takes the running stack down, so a failed pull
(offline registry, wrong tag) leaves the old version serving and `.env` untouched. It
then restarts in phases, polling the backend's own `/health/ready` rather than letting Compose decide when
the backend is ready. That matters on an upgrade: running the migration chain on a populated database
can take minutes, and Compose's dependency resolver would otherwise give up and terminate the backend
mid-migration.

The schema upgrade runs first, in the one-shot `migrate` service; the backend only starts once it has
finished (see [How migrations run](#how-migrations-run)). When the update is finished, the script
prints the version that is actually running.

### Signed downloads (from v0.7.0)

`update-full` (and the installer) download your compose files and scripts from the release tag. From v0.7.0
each release carries a signed list of the SHA-256 of every one of those files, and the script refuses to
use a file that does not match. The signature is checked with a public key built into
`opentranscribe.sh` / `setup-opentranscribe.sh` (needs `openssl`, present on Linux and macOS), so a
tampered mirror, a rewritten tag or a stolen repository token cannot change the **deployment files and
scripts** that run on your host without the release signing key.

This covers those files only. Container images are signed separately with cosign; see
[Verify our container images](./verify-images.md).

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
$DC pull

# Restart services with new images
$DC up -d --force-recreate
```

### Upgrading to a Specific Version

Every service image resolves `${OT_IMAGE_TAG:-latest}`, so pinning is one
setting rather than an edit to each service:

```bash
# Recommended — sets OT_IMAGE_TAG in .env, then pulls and restarts in phases
./opentranscribe.sh update --version v0.7.0

# Equivalent by hand
echo 'OT_IMAGE_TAG=v0.7.0' >> .env
$DC pull && $DC up -d --force-recreate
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
you are rolling back to can even read the database as it currently stands: if
it cannot, it refuses (exit 1) and tells you to restore a pre-upgrade backup
first. Override with `--force-downgrade` if you are certain.

Two refusals have no override: an image the target version does not publish (a service a
newer release added), and a data service that would start on an older version than the one
that opened its data (OpenSearch, or Postgres across a major version). Going back across
either means a fresh install of the older release with both backups restored; see
[Rolling back to 0.6.x](./upgrading-to-0-7-0.md#rolling-back-to-06x).
:::

## Skipping Versions

**You do not need to stop at every intermediate release.** The Alembic migration chain is linear and
cumulative: upgrading straight from an older release to a newer one replays every revision in between
in order, the same way a run through each intermediate version would.

"Supported in principle" and "tested" are different claims, though. **The upgrade paths the release
rehearsal exercises are jumps from the newest published release of each of the last 2 minor series
below the target** (`OT_UPGRADE_SOURCE_MINORS`, default `2`, in `scripts/release-tests/lib/versions.sh`). Every other starting version is untested: not unsupported (the migration chain
does not care where it starts), but never run by anyone before you, so it can surface a migration
ordering issue or an old schema shape nothing has looked at recently. In a git clone,
`./scripts/release-tests/test-upgrade.sh --list-sources` prints the exact sources a release
rehearsed.

If you are further back than the newest tested source in your series, **hop through the newest
release of that series first** rather than jumping straight to the target. **Back up before every
leg**, not just the first (see [Pre-Upgrade Checklist](#pre-upgrade-checklist)), so a multi-version
jump that fails partway through is recoverable from the backup taken immediately before it.

**What skipping versions does NOT carry you past:**

1. **Manual, one-time steps that ship in an intermediate release and are not themselves a
   migration.** Each release page lists its own. The `speakers_v3` to `speakers_v4` voiceprint
   embedding migration, for example, is run from **Settings > Data & Storage > Speaker Embedding
   System**, not from Alembic, so skipping past the release that introduced it still means opening
   that panel after you land (see [Upgrading to 0.6.x](./upgrading-to-0-6-x.md#older-releases)).
2. **`.env` variables added in a version you skipped.** Diff your `.env` against the **current**
   `.env.example` *after* upgrading, not before: a variable added three versions ago has a coded
   default that keeps the app running, but you may want to set it deliberately.

## Database Migrations

### How migrations run

Migrations run once per start, in a dedicated one-shot step, never in every API process:

- **The shipped compose files (0.7.0 and later)** define a `migrate` service that runs
  `python -m app.startup.migrate` with the backend image and then exits. `backend` and every
  Celery worker wait for it to **exit successfully**
  (`depends_on: condition: service_completed_successfully`), and the backend is started with
  `RUN_MIGRATIONS_ON_STARTUP=false`, so it never migrates itself. If the migration fails, the
  backend is not started at all. Read why in the step's own log:

  ```bash
  ./opentranscribe.sh logs migrate
  ```

  Its exit code says what happened: `0` done, `1` a migration failed, `3` another process
  held the migration lock for longer than `MIGRATION_LOCK_TIMEOUT_S` (default 900 s; the log
  names that process), `4` the database did not accept connections. The step also detects a database
  with no Alembic stamp (a fresh or legacy one) and stamps it before upgrading.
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

### The migration chain

The chain is linear, in [`backend/alembic/versions/`](https://github.com/attevon-llc/OpenTranscribe/tree/master/backend/alembic/versions).
What a release's revisions mean for you, including the few that change data, is on that release's
page: [Upgrading to 0.7.0](./upgrading-to-0-7-0.md#migrations-in-this-release) and
[Upgrading to 0.6.x](./upgrading-to-0-6-x.md).

### What to Do if Migrations Fail

If a migration fails:

1. **Check the migrate step's log** for the specific error (on compose files from before 0.7.0,
   and on the development stack, the backend's log has it):
   ```bash
   ./opentranscribe.sh logs migrate
   ./opentranscribe.sh logs backend
   ```
2. **Restore your backup** if the migration left the database in a broken state:
   ```bash
   ./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql
   ```
   This replaces the database entirely (drop + recreate + replay + verify) rather than
   layering the backup over the broken schema: a plain `psql < backup.sql` into an
   already-populated database fails silently (see
   [Restore Procedures](./backup-restore.md#restoring-the-database)). It stops the
   backend and Celery services, prompts for confirmation (`--yes` to skip), takes a safety
   dump of the current (broken) database first, then, **only if the backup's own
   schema version matches the version that was just running**, restarts services.
   On a mismatch it completes the restore but leaves services **stopped**, and prints
   the two next moves (roll the app back to match the backup, or explicitly opt in to
   letting the current version migrate the backup forward). This stops a restore from silently
   re-migrating an older backup forward before you get to look at it; see
   [Rolling Back](#rolling-back) below and the `--migrate-forward` / `--no-restart` flags in
   [Restore Procedures](./backup-restore.md#restoring-the-database).
   This restores **PostgreSQL only**: the object store and OpenSearch are not rolled back in
   lockstep, so reindex from Settings > Data & Storage > Search & Indexing afterwards if needed.
3. **Report the issue**: migration failures are bugs. File an issue with the error output.

:::note
All OpenTranscribe migrations use idempotent SQL (`IF NOT EXISTS`, `DO $$ ... END $$` blocks), which means they are safe to re-run. If a migration partially completed, starting the stack again (`./opentranscribe.sh start`) re-runs the migrate step, which attempts to finish it.
:::

## Rolling Back

### Reverting to a Previous Version

If an upgrade causes issues, you can roll back:

```bash
# 1. Stop all services
./opentranscribe.sh stop

# 2. Restore the database backup you made before upgrading (drops + recreates + replays +
#    verifies; see Restore Procedures in Backup & Restore). Because this backup predates the
#    upgrade, its schema head will not match whichever image is still pinned in .env: restore
#    detects that and leaves services STOPPED for you rather than restarting the (still-newer)
#    image over it.
$DC up -d postgres
./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql

# 3. Re-pin the image tag to the previous version BEFORE starting anything. This is what
#    `update --rollback` does; it also refuses if the target version cannot read the current schema.
./opentranscribe.sh update --rollback
```

Re-pin the image **before** anything starts: a still-pinned newer image would run its own migrations
and silently migrate the just-restored, deliberately older backup straight back to the newer schema.
For a version `update --rollback` has no recorded target for, pin it with
`./opentranscribe.sh update --version vPREVIOUS`.

:::warning
You must restore the database backup when rolling back. Newer migrations may have altered the schema in ways incompatible with older code.
:::

## Verifying the Upgrade

After upgrading, verify everything is working:

### 1. Check Service Health

```bash
# All containers should be running and healthy
./opentranscribe.sh status
```

### 2. Check Logs

```bash
# The migrate step should have exited 0; the backend should show a normal startup
./opentranscribe.sh logs migrate
./opentranscribe.sh logs backend
```

### 3. Verify API Health

```bash
curl -s http://localhost:5174/health/ready | python3 -m json.tool
```

### 4. Test Core Functionality

- Log in to the web UI at `http://localhost:5173`
- Verify existing transcripts are accessible
- Search for a known transcript to confirm OpenSearch is working
- Upload a short test file to verify the transcription pipeline

### 5. Check Version

Confirm the UI footer or API response shows the expected version number.

## Common Upgrade Issues

### A 0.6.x `update-full` stopped with an error

Your data is intact. Fetch the new release's `opentranscribe.sh` (see
[Upgrading to 0.7.0](./upgrading-to-0-7-0.md#upgrade-from-06x-with-the-070-manager)), set `OT_IMAGE_TAG` in
`.env` to that release, and run `./opentranscribe.sh update-full` once more. The new manager needs
Docker Compose 2.24.0 or newer and stops before changing anything if yours is older.

### Container Fails to Start

```bash
# Check logs for the failing service
./opentranscribe.sh logs <service-name>

# Common fix: recreate the container
$DC up -d --force-recreate <service-name>
```

### Migration Lock Timeout

If the `migrate` step exits with code `3` (or, on compose files from before 0.7.0, the backend hangs
on startup), another session held the migration lock past `MIGRATION_LOCK_TIMEOUT_S` and its log
names that process:

```bash
./opentranscribe.sh logs migrate

# Check for stuck advisory locks in PostgreSQL
$DC exec postgres psql -U postgres opentranscribe -c "SELECT * FROM pg_locks WHERE locktype = 'advisory';"

# Re-run the migrate step, then start the stack again
./opentranscribe.sh start
```

### Model Compatibility

New versions may require updated AI models. If transcription fails after upgrading:

```bash
# Clear the model cache to force re-download
rm -rf ${MODEL_CACHE_DIR:-./models}/huggingface/hub/
$DC restart celery-worker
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

After upgrading, the container user (UID 1000, GID 999: `appuser` is created with
`useradd -u 1000` but `groupadd -r`) may not have access to cached models:

```bash
# Fix permissions
./scripts/ops/fix-model-permissions.sh

# Or manually
sudo chown -R 1000:999 ${MODEL_CACHE_DIR:-./models}/
```
