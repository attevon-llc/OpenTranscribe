---
title: Search, data and retention settings
description: Admin settings for the search index, data integrity, speaker embeddings, file retention and task recovery
---

These sections of the [Admin Panel](./admin-panel.md) live under **Settings > Data & Storage** and **File status**.

## Search Settings

The **Search & Indexing** tab of **Settings → Data & Storage** manages OpenSearch neural search and the document index.

![/settings > Data & Storage > Search & Indexing: Health, model chips, re-index and repair](/img/screenshots/settings/admin-search-indexing.png)

### Status Dashboard

Status chips display at-a-glance metrics:

- **Indexed** -- Files indexed vs total (e.g., `142/142`)
- **Model** -- Current embedding model name
- **Health** -- Overall index health (OK or Needs Repair)
- **Pending** -- Files awaiting indexing (if any)

### Embedding Model Selection

The models are listed with their dimensions and languages in [Neural search setup](../configuration/neural-search-setup.md#available-models). Only those can be selected.

Under **Search & Indexing**, the embedding model screens show the **Served models**, the **Spaces** that hold their vectors, a **Personal scope model** control, the **Models organizations may choose** allow-list and the **Runs** list. Changing a model is a *move*: the documents of the personal scope or of one organization are re-embedded into the new model's space while search keeps using the current one, and the move can be cancelled while it builds and rolled back during its retention window. Moves need `SEARCH_EMBEDDING_PROVIDER=remote`; the page shows a banner when it is not. The whole procedure is in [Embedding spaces and model moves](../operations/embedding-spaces.md).

### Re-indexing Operations

| Button | Description |
|--------|-------------|
| **Re-index All** | Rebuilds the entire search index from scratch |
| **Re-index Pending** | Only indexes files that are not yet indexed |
| **Stop** | Cancels a running re-index operation |

Re-indexing progress is tracked in real time via WebSocket with a progress bar, file count, percentage, and ETA.

## Data Integrity

The **Data Integrity** tab of **Settings → Data & Storage** verifies consistency between the PostgreSQL database and OpenSearch indices.

### Index Overview

Displays a card grid showing each OpenSearch index with:

- Index name and label
- Document count breakdown (speakers, profiles, clusters, metadata, chunks)
- Total document count
- PostgreSQL reference counts (active files, completed files, speakers)

![Data integrity panel showing OpenSearch index health](/img/screenshots/settings/admin-data-integrity.png)

### Integrity Check

Click **Run Check** to scan all indices for orphaned documents -- records in OpenSearch that no longer have a corresponding database entry. The check:

1. Scans each index sequentially with progress tracking
2. Identifies orphaned documents
3. Automatically cleans up (deletes) orphaned records
4. Reports results in a summary table

Results show per-index totals: documents scanned, orphans found, and orphans cleaned.

#### Reconciling a large orphan set

A sweep refuses to delete more than **10%** of an index in one run (`refused: ratio_guard`), which
is what a database restored empty looks like. When the orphans are real, use the API:
`GET /api/admin/data-integrity/counts` is a dry run (per index `orphaned_docs`, `refused` and the
first 200 `orphan_keys`); check those are really gone, then
`POST /api/admin/data-integrity?force=true&confirm=true` (audited as `admin.data_integrity.purge`).
Every candidate is re-checked against PostgreSQL before the delete, and a sweep with an empty
PostgreSQL side is refused even with `force`. Index documents are derived data: a mistaken purge is
repaired by a reindex.

### Orphaned data panel and storage sweep

The top of the Data Integrity tab shows an **Orphaned data** panel: a read-only scan of
what has been left behind for files that no longer exist, for both the **search index**
(orphaned documents per index) and **stored media files** (files, objects and the space they
take, with the first few file IDs). **Scan again** refreshes it.

**Remove orphaned data** deletes what the scan found after a confirmation stating how many search
documents and stored files will go. It is disabled when nothing is orphaned or everything found is
held back by a safety limit; then **I understand, remove anyway** asks a second confirmation and sends
`force=true`. An empty database is never overridable.

Storage objects are orphaned when their `media_file` row is gone (restore or reset against a
persisted object store, or raw SQL); the app's own deletes already remove objects. API:
`GET /api/admin/data-integrity/storage/counts` (dry run: `orphan_files`, `orphan_objects`,
`orphan_bytes`, first 200 `orphans`, `refused` as `ratio_guard` or `empty_valid_set`),
`POST /api/admin/data-integrity/storage?confirm=true` (background task; add `force=true` to
override the ratio guard only) and `GET .../storage/status`.

Only keys shaped `user_<id>/file_<id>/...` count (original, thumbnails, playback copy, derived and
masked caches, waveform); exports, avatars, `media/` objects and other buckets are never touched.
The sweep refuses when PostgreSQL holds no files, refuses more than **10%** of file objects per run
without `force` (above a floor of 25), re-checks each file ID before removing, and skips files with
an object newer than one hour. Each sweep is audited as `admin.data_integrity.storage_purge`
(counters only). Deleted objects cannot be recovered; restore from backup.

## Embedding Consistency

The **Speaker Embedding System** tab of **Settings → Data & Storage** shows **Embedding Consistency** first. It ensures all speakers in the PostgreSQL database have corresponding embeddings in the OpenSearch speaker indices.

### Consistency Counts

When you click **Check**, the system reports:

- **Total PG Speakers** -- Speakers in the database
- **v3 Indexed / Missing** -- Speaker embeddings in the v3 index (legacy, 512-dim)
- **v4 Indexed / Missing** -- Speaker embeddings in the v4 index (256-dim, WeSpeaker), if it exists
- **Unrepairable** -- Speakers that cannot be repaired (no audio segments available)
- **Orphans** -- Embeddings in OpenSearch with no matching database speaker

### Repair Operation

Click **Repair** to re-extract missing embeddings. The system processes each file with missing speakers, extracts new embeddings from the audio, and indexes them. Progress is tracked in real time with a progress bar and ETA. You can **Stop** a running repair at any time.

The same check also runs on its own every 10 minutes. A file whose repair fails (for example, unreadable audio) is skipped by those scheduled checks for 24 hours so it does not keep the GPU busy; clicking **Repair** retries every file, including those. The repair result shows how many files failed and lists up to 50 of them.

## Embedding Migration (v3 to v4)

Below it, **Embedding Migration** manages the upgrade from v3 speaker embeddings (legacy, 512-dim) to v4 (256-dim WeSpeaker).

### Migration Workflow

Start Migration extracts v4 embeddings for every file; when all are processed, Finalize Migration
swaps the `speakers` alias to v4 atomically; stalled runs use Retry Failed or Force Complete.

### Status and operations

Chips show the **Mode** (V3 or V4), the **V3 Docs** and **V4 Docs** counts and a migrating indicator.

| Action | Description |
|--------|-------------|
| **Start Migration** | Begins extracting v4 embeddings for all files. Progress tracked via WebSocket. |
| **Stop Migration** | Pauses the migration. Can be resumed later. |
| **Finalize Migration** | Performs an atomic OpenSearch alias swap from v3 to v4. Only available after all files are processed. |
| **Retry Failed** | Re-processes files that failed during migration (available when migration is stalled). |
| **Force Complete** | Skips remaining failed files and finalizes anyway (use with caution). |
| **Force Re-extract** | Re-runs v4 extraction for all files, even those already migrated. |

:::warning
Finalization performs an atomic alias swap. Once finalized, the system uses v4 embeddings for all speaker operations. This is not easily reversible.
:::

## File retention

The **File Retention** tab of **Settings → Data & Storage** configures automatic deletion of old transcription files. It is off by default.

![File Retention tab with automatic deletion switched off and the Trash setting below it](/img/screenshots/settings/admin-file-retention.png)

| Setting | Description | Default |
|---------|-------------|---------|
| **Enable automatic file deletion** | Master toggle | Off |
| **Retention period (days)** | Files older than this are eligible for deletion | 90 |
| **Scheduled run time (HH:MM)** | Daily time of the run | 02:00 |
| **Timezone** | Timezone for the scheduled run | UTC |
| **Also delete files with processing errors** | Include files stuck in error status | Off |

### Safety, preview and manual run

Enabling asks you to tick **I understand this will permanently delete files** and
**Confirm and Enable**. Files under a [legal hold](./legal-holds.md) are never deleted.
**Preview files to be deleted** lists title, owner, age, size and status; **Run cleanup now** queues
a pass after a second confirmation. **Last run** and **Next scheduled run** are shown.

### Trash window

The **Trash** block at the bottom of the same tab sets how many days a deleted file stays in
the [Trash](./trash.md) before it is deleted forever: 1 to 90, default 30. It has
its own **Save** and applies whether or not retention is enabled. A new length applies to files
deleted from then on. Storage is freed when a file is deleted forever, not when it is moved to the
trash. Retention expiry itself does not use the trash: files that reach the retention age are
deleted permanently.

## Retry Settings

The **Failed Task Retries** panel, in the same **Recovery** tab, controls how failed transcription tasks are retried.

| Setting | Description | Default |
|---------|-------------|---------|
| **Limit retries** | Toggle to cap the number of retry attempts | On |
| **Max** | Maximum number of retry attempts per task (1-10) | 3 |

When retry limits are disabled, failed tasks will continue retrying indefinitely. Click **Save** to apply changes or **Reset** to restore the default values.

## Task Health

![/settings > File status > Recovery: Engine roles card and Recover Stuck Tasks](/img/screenshots/settings/admin-task-health.png)

**Settings → System → File status → Recovery** (admins) is the **Task Health Monitor**: it finds stuck work and restarts it. After **Refresh Health Data** it lists stuck tasks and inconsistent files and offers system-wide recovery actions, each behind a confirmation: **Recover Stuck Tasks**, **Fix Inconsistent Files**, **Startup Recovery** and **Recover All User Files**. These affect every user's files and tasks, not only yours.

For an operational overview of the pipeline, **System Statistics** shows pending, running, completed and failed task counts, the success rate, average processing time, queue depths, throughput and a **Recent Tasks** list, without needing the Flower dashboard.
