---
title: Upgrading
description: How to safely upgrade OpenTranscribe between versions
---

This guide covers how to safely upgrade OpenTranscribe between versions: preparation, the upgrade
itself, rollback, and what to check afterwards. What changed in a particular release, and what to
check for it, is on that release's page: [Upgrading to 0.7.0](./upgrading-to-0-7-0.md)
(the engine, removed settings, migrations, and a one-way voiceprint upgrade), then [Upgrading to 0.6.x](./upgrading-to-0-6-x.md) for older
installs.

:::note[`opentranscribe.sh`, not `opentr.sh`]
`opentranscribe.sh` is the management script the installer places next to your compose files, and it
is what an installed deployment runs. `opentr.sh` is the development script and exists only in a git
clone of the repository. Commands below use `$DC` for Docker Compose run against your stack's own
files: `DC="docker compose $(./opentranscribe.sh compose-files 2>/dev/null)"`.
:::

## Pre-Upgrade Checklist

1. **Back up the database** (`./opentr.sh backup` in a git clone):
   ```bash
   ./opentranscribe.sh backup
   ```
   It writes the dump and a `.voiceprints.ndjson` artifact beside it; keep the two together. A bare
   `pg_dump` is not equivalent, because PostgreSQL holds no speaker voiceprints. See
   [Backup & Restore](./backup-restore.md).
2. **Note your current version:** `./opentranscribe.sh version` or `curl -s http://localhost:5174/api/version`.
3. **Read the release's upgrade page and the [changelog](https://github.com/attevon-llc/OpenTranscribe/blob/master/CHANGELOG.md).**
4. **Test in staging first** if you have one.

:::danger
The schema upgrade runs in the `migrate` step before the backend starts and cannot be undone without a backup.
:::

## Standard Upgrade Process

```bash
./opentranscribe.sh update                    # pull the newest images for your pinned version and restart
./opentranscribe.sh update --version v0.7.0   # move to a specific release (sets OT_IMAGE_TAG in .env)
./opentranscribe.sh update-full               # also refresh compose files, scripts and the .env template
```

`update-full` takes its files from the release `OT_IMAGE_TAG` names in `.env`; with the tag unset or
`latest` it refuses, because the default branch publishes no signed file list. Set the tag first.
Versions are on the [releases page](https://github.com/attevon-llc/OpenTranscribe/releases).

`update` pulls images before it takes the running stack down, so a failed pull leaves the old version
serving. It then restarts in phases, polling `/health/ready` so a long migration is not cut short.
The schema upgrade runs first in the one-shot `migrate` service ([How migrations run](#how-migrations-run)).
By hand, run `$DC pull && $DC up -d --force-recreate`, with the `migrate` service first on a new revision.
`./opentranscribe.sh doctor` checks the install.

### Signed downloads (from v0.7.0)

`update-full` and the installer download compose files and scripts from the release tag. Each release
carries a signed list of the SHA-256 of every file, checked with a public key built into
`opentranscribe.sh` and `setup-opentranscribe.sh` (needs `openssl`). Every file is verified before any
is installed; on any failure (no signed metadata, bad signature, hash mismatch, a file missing from the
list) `update-full` stops with the previous files untouched. An invalid signature or hash mismatch is
never accepted: report it. Container images are signed separately; see
[Verify our container images](./verify-images.md).

Releases older than v0.7.0 and branch installs publish no signed metadata. To use one anyway, accept
the risk for that one run with `./opentranscribe.sh update-full --allow-unsigned`. The flag is never
remembered and is not read from the environment. It does not cover the first download of
`setup-opentranscribe.sh` (HTTPS only) or the first upgrade from a version before 0.7.0, whose script
cannot verify anything.

**Rollback protection.** After a verified `update-full` the release is recorded in
`.opentranscribe-release`, and a later `update-full` refuses an older signed release unless you add
`--allow-downgrade` (together with the database advice under [Rolling Back](#rolling-back)). Pin the
version you want with `--version`.

## Skipping Versions

You do not need to stop at every release: the Alembic chain is linear and replays every revision in
between. The rehearsed paths are jumps from the newest release of each of the last 2 minor series
below the target (`OT_UPGRADE_SOURCE_MINORS` in `scripts/release-tests/lib/versions.sh`;
`./scripts/release-tests/test-upgrade.sh --list-sources` prints them). Other starting versions are
untested, not unsupported: if you are further back, hop through the newest release of your series
first, and back up before every leg.

Skipping does not carry you past manual one-time steps in an intermediate release (each release page
lists its own, for example the speaker embedding migration in
[Upgrading to 0.6.x](./upgrading-to-0-6-x.md#older-releases)) or new `.env` variables: diff your `.env`
against the current `.env.example` after upgrading.

## Database Migrations

### How migrations run

Migrations run once per start in a one-shot step, never in every API process:

- **Shipped compose files (0.7.0 and later)** define a `migrate` service that runs
  `python -m app.startup.migrate` and exits. `backend` and every Celery worker wait for it to succeed
  and run with `RUN_MIGRATIONS_ON_STARTUP=false`; if it fails the backend does not start. Read its log
  with `./opentranscribe.sh logs migrate`. Exit codes: `0` done, `1` a migration failed, `3` another
  process held the lock longer than `MIGRATION_LOCK_TIMEOUT_S` (default 900 s; the log names it), `4`
  the database did not accept connections. A database with no Alembic stamp is stamped first.
- **Compose files from before 0.7.0** have no `migrate` service; the backend migrates on startup.
- **The development stack** runs `migrate` and also migrates in the backend, so a hot reload applies a
  new revision. With the database role split (`POSTGRES_APP_USER`) the backend does not migrate:
  re-run `./opentr.sh start dev` after adding a revision.
- **Kubernetes, ECS or any orchestrator:** run `python -m app.startup.migrate` as a Job (or Helm
  pre-upgrade hook), not an init container, and start the API with `RUN_MIGRATIONS_ON_STARTUP=false`.
  A pod that starts early answers 503 on `/health/ready` until the schema is at head.

Two runners at once are safe: they take turns on a PostgreSQL advisory lock. The revisions are in
[`backend/alembic/versions/`](https://github.com/attevon-llc/OpenTranscribe/tree/master/backend/alembic/versions);
what a release's revisions mean for you is on its page ([0.7.0](./upgrading-to-0-7-0.md#migrations-in-this-release),
[0.6.x](./upgrading-to-0-6-x.md)).

### What to Do if Migrations Fail

1. Read the log: `./opentranscribe.sh logs migrate` (and `logs backend` on older compose files or dev).
2. If the database is left broken, restore your backup
   (`./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql`); see
   [Restore](./restore.md#restoring-the-database). Restore replaces PostgreSQL only, so reindex from
   **Settings > Data & Storage > Search & Indexing** afterwards if needed.
3. File an issue with the error output.

Migrations use idempotent SQL, so starting the stack again re-runs the `migrate` step and attempts
to finish a partial one.

## Rolling Back

Images roll back; the database does not. The migration chain is one-way, and an older image may not
read the newer schema. A real rollback restores the backup you took before upgrading:

```bash
./opentranscribe.sh stop
$DC up -d postgres
./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql
./opentranscribe.sh update --rollback       # or: update --version vPREVIOUS
```

The restore leaves services stopped when the backup's schema does not match the pinned image. Re-pin
the older image **before** starting anything, or the newer image migrates the restored backup forward
again. `update --rollback` re-pins the tag recorded by the last `update --version`, and first checks
that the target can read the current schema; if not it refuses (exit 1). `--force-downgrade`
overrides that check. Two refusals have no override: an image the target version does not publish, and
a data service (OpenSearch, or Postgres across a major version) that would start older than the
version that opened its data. See [Rolling back to 0.6.x](./upgrading-to-0-7-0.md#rolling-back-to-06x).

## Verifying the Upgrade

- `./opentranscribe.sh status` shows every container healthy; `./opentranscribe.sh doctor` checks the rest.
- `logs migrate` exited 0 and `logs backend` shows a normal startup.
- `curl -s http://localhost:5174/health/ready` answers ready.
- Sign in, open a transcript, search, upload a short file, and confirm the version in the footer.

## Common Upgrade Issues

- **A 0.6.x `update-full` stopped with an error.** Your data is intact. Follow
  [Upgrading to 0.7.0](./upgrading-to-0-7-0.md#upgrade-from-06x-with-the-070-manager): set
  `OT_IMAGE_TAG` and run `update-full` once more. It needs Docker Compose 2.24.0 or newer.
- **A container fails to start.** `./opentranscribe.sh logs <service>`, then
  `$DC up -d --force-recreate <service>`.
- **Migration lock timeout** (`migrate` exits `3`). Another session held the lock; the log names it.
  Check `$DC exec postgres psql -U postgres opentranscribe -c "SELECT * FROM pg_locks WHERE locktype = 'advisory';"`,
  then `./opentranscribe.sh start`.
- **Transcription fails after an upgrade.** The engine's models live in `${MODEL_CACHE_DIR:-./models}/engine`.
  Run `./opentr.sh engine healthcheck --ready` and re-provision with `./opentranscribe.sh download-models`
  (`./scripts/ops/download-models.sh` in a clone).
- **Warnings about missing configuration.** `diff .env .env.example` and add the missing variables.
- **Search stops working.** Check `curl -s http://localhost:5180/_cluster/health`, then reindex from
  **Settings > Data & Storage > Search & Indexing** or `POST /api/search/reindex` as an administrator.
- **Permission errors on the model cache.** The container user is UID 1000, GID 999. Run
  `./scripts/ops/fix-model-permissions.sh` or `sudo chown -R 1000:999 ${MODEL_CACHE_DIR:-./models}/`.
