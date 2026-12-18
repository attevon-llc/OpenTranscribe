---
title: "Upgrading to 0.7.0: your own compose files and busy servers"
description: "Upgrading to 0.7.0: your own compose files and busy servers"
---

Part of [Upgrading to 0.7.0](./upgrading-to-0-7-0.md).

## Check this if you run your own compose files or a busy server

### Migrations run in their own step

**Check this if...** you run OpenTranscribe from your own compose files, or on Kubernetes or ECS.

The compose files now contain a one-shot `migrate` service. It applies the migrations and
exits, and only then do `backend` and the Celery workers start. The backend no longer migrates
itself in the shipped production, lite and offline files (`RUN_MIGRATIONS_ON_STARTUP=false`
there). Nothing changes for you if you upgrade with `./opentranscribe.sh update-full`, as this
page asks: it installs the new compose files, so the migration runs first, in its own step.
(`update` alone keeps your current compose files; the 0.6.x files have no `migrate` service, so
the backend migrates itself when it starts.) A failed migration is now visible in
`./opentranscribe.sh logs migrate`, and the backend is not started.

- **Own compose files without a `migrate` service:** they keep working. The backend defaults to
  `RUN_MIGRATIONS_ON_STARTUP=true` and migrates when it starts.
- **Orchestrated deploys:** run `python -m app.startup.migrate` as a Job before the rollout and
  start the API with `RUN_MIGRATIONS_ON_STARTUP=false`. If your Job ran `alembic upgrade head`,
  switch it: the new command also does the post-upgrade work `alembic` alone skips (deferred
  index builds, database role grants) and seeds the initial data.
- **A migration lock that is never released** used to make every backend wait forever. A runner
  now gives up after `MIGRATION_LOCK_TIMEOUT_S` (default 900 s), names the session that holds
  the lock, and exits with code `3`.

See [How migrations run](./upgrading.md#how-migrations-run).

### Celery worker database pools are sized per process

**Check this if...** your `.env` sets `WORKER_DB_MAX_OVERFLOW`, or you raised a worker's
concurrency (for example `CLOUD_ASR_CONCURRENCY`) or `PG_MAX_CONNECTIONS`.

A database pool belongs to one process, not one container. A prefork Celery worker (download,
cpu, cloud-asr, nlp, embedding) is a main process plus one child per `--concurrency`, and each
builds its own pool, so with the old defaults the services could open up to 285 connections
against PostgreSQL's 200. The last process to connect, the API included, then failed with
"sorry, too many clients already".

In 0.7.0:

- `WORKER_DB_MAX_OVERFLOW` now defaults to `0` (was `3`). It applies to every process of the
  prefork workers and to beat; each keeps `WORKER_DB_POOL_SIZE` (2) connections.
- The new `THREADED_WORKER_DB_MAX_OVERFLOW` (default `3`) applies to the threads-pool workers
  (the GPU workers and redaction), whose task threads share one process's pool.

The worst case with the defaults is now about 165 of the 197 connections PostgreSQL allows
ordinary roles. If your `.env` was copied from an older `.env.example`, it still says
`WORKER_DB_MAX_OVERFLOW=3`, which overrides the new default: change it to `0`, and add
`THREADED_WORKER_DB_MAX_OVERFLOW=3`. Each extra prefork child costs two connections, so raise
`PG_MAX_CONNECTIONS` with any concurrency you raise. See
[Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget).

### API capacity and overload limits

**Check this if...** your host has less than 8 GB of memory, or you saw 503 answers under load.

The API now runs `UVICORN_WORKERS` processes (default 2; each loads its own models, roughly
1 to 1.8 GB). Set `UVICORN_WORKERS=1` on a small host. An overloaded API answers 503 rather than
stalling: it waits at most 5 s for a database connection (`DB_POOL_TIMEOUT_SECONDS`), bounds each
statement to 30 s (`DB_STATEMENT_TIMEOUT_MS`), gives up on a request after 55 s of work
(`REQUEST_DEADLINE_SECONDS`, 0 turns it off), and accepts at most `UVICORN_LIMIT_CONCURRENCY`
open connections per process (512). Chat has a deployment-wide cap on replies streaming at once
(`CHAT_MAX_CONCURRENT_STREAMS_GLOBAL`, 64). See [Scaling and Sizing](./scaling-and-sizing.md).

### Chat reranking is off unless you set it

**Check this if...** your chats relied on the cross-encoder reranker.

**Rerank excerpts** now defaults to off. The default applies wherever no value was ever saved: new
installs, and upgraded installs whose administrator never changed the setting. A value saved in
Settings, Chat, Advanced features is kept as it is; nothing is rewritten. The evaluation behind the
change is in [RAG evaluation](../developer-guide/rag-evaluation.md). To turn it back on, tick **Rerank
excerpts** there.

### Settings that moved into the admin UI

Some settings moved from `.env` to the admin UI (**Settings**), so an administrator can change
them without editing a file or restarting. Nothing you configured changes on upgrade.

#### What happens to your existing `.env` value

The first time 0.7.0 starts, each variable below that is **set** in your environment is copied
into the database once, and a warning naming the variable appears in the backend log
("`<NAME>` is deprecated"). After that the stored value is the one in use and the variable is
ignored: change it in the UI, not in `.env`. A variable that is not set keeps the built-in
default. A later release stops reading these variables, so delete these lines from
`.env` at your convenience.

| Variable (deprecated) | Now set in | Default |
|---|---|---|
| `YOUTUBE_USER_RATE_LIMIT_ENABLED` | Settings > File status > Recovery > YouTube downloads | on |
| `YOUTUBE_USER_RATE_LIMIT_PER_HOUR` | same | 50 |
| `YOUTUBE_USER_RATE_LIMIT_PER_DAY` | same | 500 |
| `YOUTUBE_AUTO_RETRY_ENABLED` | same | on |
| `YOUTUBE_RECOVERY_BATCH_SIZE` | same | 3 |

Transcript chunk sizing moved too. `SEARCH_CHUNK_TARGET_WORDS` and `SEARCH_CHUNK_OVERLAP_WORDS`
are no longer environment variables. They are admin settings under Search settings: chunk size
from 50 to 1000 words (default 200) and overlap from 0 to 200 words (default 40, always below
the size). Migration `v497` copies a value you had set in `.env` into the database once, so
search behaves as before, and after that the variables are ignored. Changing either setting
offers **Save and reindex all**, because it changes the chunks of every transcript. Other search
tuning variables stay in the environment: they are measurement settings or are read only when
the index is created.

#### Variables removed because they never had any effect

These were read, then replaced by the per-user or per-deployment value on every transcription,
so setting them did nothing. They are gone from `.env.example` and the compose files; delete
them from your `.env`.

- `VAD_THRESHOLD`, `VAD_MIN_SILENCE_MS`, `VAD_MIN_SPEECH_MS`, `VAD_SPEECH_PAD_MS`: speech
  detection is set per user under Settings > Transcription, and the deployment-wide defaults
  an administrator can change in the same panel (new in 0.7.0).
- `WHISPER_HALLUCINATION_THRESHOLD`, `WHISPER_REPETITION_PENALTY`: same panel.
- `SOURCE_LANGUAGE`: the language is chosen per user and per file.
- `MODELS_DIRECTORY`: no code read it (the model cache is `MODEL_CACHE_DIR`).
- The `FLOWER_USER` and `REDACTION_CONCURRENCY` lines inside the compose `environment:` blocks.
  Both variables still work: they are read by the compose file itself (Flower's login and the
  redaction worker's concurrency).
- The `engine.gpu_split`, `engine.precompute_vad` and `engine.shared_volume_path` database keys
  were never writable from the UI and are no longer read. The split-GPU layout itself is gone:
  one engine on one card does both stages (see [Removed settings](./upgrading-to-0-7-0.md#removed-settings-and-flags)).

#### Boolean variables now accept one set of spellings

Every on/off environment variable accepts `true`, `1`, `yes`, `on` and `false`, `0`, `no`,
`off` (any case). Before, about twenty-five of them (for example `ENABLE_OVERLAP_DETECTION`,
`USE_NATIVE_SPEAKER_EMBEDDINGS`, `PIPELINE_SCRATCH_SHARED`, `PRELOAD_GPU_MODELS`,
`ENABLE_API_DOCS`) accepted only the exact word `true` or `false`, so `1` or `no` silently did
the opposite of what was meant. An unrecognised value now logs a warning that names the variable
and uses the documented default. One keeps a deliberately strict reading:
`MEDIACMS_VERIFY_SSL` turns certificate verification off only for `false`, `0` or `no`.

#### Offline installs: documentation port

`deploy/compose/docker-compose.offline.yml` now publishes the documentation on `DOCS_PORT` with default
`5183`, like every other deployment (it was `3030`). Set `DOCS_PORT=3030` to keep the old port.

#### Media sources on a private network

A MediaCMS server on a private address (for example `http://10.0.0.5:8080`) is refused by
default, so a user cannot use the server to probe your network. A **super administrator** can
list the exact origins to allow under Settings > Media Sources > Private media hosts. The list
is empty after upgrade, and the cloud-metadata addresses stay blocked whatever it contains. The
old `MEDIACMS_ALLOWED_HOSTS` environment variable only chose which hosts count as MediaCMS
sources (a value without a scheme means `https`); it never permitted a private address and still
does not.

### Scripts you run by path have new paths

**Check this if...** a cron job, a systemd unit, a runbook or your own script calls a file under
`scripts/` by its path.

The scripts keep their names and their options; only the folder changed. The 0.7.0 manager calls
the new paths itself, and `update-full` archives the old copies in `backups/layout-<UTC time>/`.
Change the path wherever you call one directly:

| 0.6.x path | 0.7.0 path |
|---|---|
| `scripts/common.sh` {/*move-map: keep*/} | `scripts/lib/common.sh` |
| `scripts/offline-common.sh` {/*move-map: keep*/} | `scripts/lib/offline-common.sh` |
| `scripts/download-models.sh` {/*move-map: keep*/} | `scripts/ops/download-models.sh` |
| `scripts/download-models.py` {/*move-map: keep*/} | `scripts/ops/download-models.py` |
| `scripts/download-password-blocklist.sh` {/*move-map: keep*/} | `scripts/ops/download-password-blocklist.sh` |
| `scripts/fix-model-permissions.sh` {/*move-map: keep*/} | `scripts/ops/fix-model-permissions.sh` |
| `scripts/fix-shared-volume-perms.sh` {/*move-map: keep*/} | `scripts/ops/fix-shared-volume-perms.sh` |
| `scripts/generate-ssl-cert.sh` {/*move-map: keep*/} | `scripts/ops/generate-ssl-cert.sh` |
| `scripts/install-cosign.sh` {/*move-map: keep*/} | `scripts/ops/install-cosign.sh` |
| `scripts/install-offline-package.sh` {/*move-map: keep*/} | `scripts/ops/install-offline-package.sh` |
| `scripts/uninstall-offline-package.sh` {/*move-map: keep*/} | `scripts/ops/uninstall-offline-package.sh` |
| `scripts/opentr-offline.sh` {/*move-map: keep*/} | `scripts/ops/opentr-offline.sh` |
| `scripts/models-backup.py` {/*move-map: keep*/} | `scripts/ops/models-backup.py` |
| `scripts/speaker-profiles-backup.sh` {/*move-map: keep*/} | `scripts/ops/speaker-profiles-backup.sh` |
| `scripts/voiceprint-backup.py` {/*move-map: keep*/} | `scripts/ops/voiceprint-backup.py` |
| `scripts/model_download/` {/*move-map: keep*/} | `scripts/ops/model_download/` |
| `scripts/demo/` {/*move-map: keep*/} | `scripts/ops/demo/` |
| `scripts/pki/` {/*move-map: keep*/} | `scripts/ops/pki/` |

In an offline package, `install.sh`, `uninstall.sh` and `opentr-offline.sh` stay at the package
root. The installed helper is now `scripts/ops/fix-model-permissions.sh`, with
`scripts/lib/common.sh` beside it.

### Updates are signed and verified

**Check this if...** you update with `./opentranscribe.sh update-full`, install with
`setup-opentranscribe.sh`, or script either one.

Each release carries a signed list of every file the installer and `update-full` download, and
both scripts refuse any file that is missing from the list or differs from it. Releases before
0.7.0 and branch installs have no signed list: add `--allow-unsigned` for that single run. To go
back to an older signed release on purpose, add `--allow-downgrade`. Neither flag overrides an
invalid signature or a changed file. The full rules are in
[Upgrading](./upgrading.md#signed-downloads-from-v070). Restoring an older release also means
restoring a backup taken before the upgrade: the search engine and the database do not downgrade.

Published images are signed with cosign too; see [Verify our container images](./verify-images.md).

### Optional: anonymous usage report, demo mode

Both are off after the upgrade and need nothing from you. The images ship `DO_NOT_TRACK=1`; see
[Telemetry](./telemetry.md) to opt in. `DEMO_MODE=true` turns an install into a public read-only
demo (writes are refused with `403 demo_read_only`); see [Public demo](./public-demo.md). Do not set
it on an install people use.
