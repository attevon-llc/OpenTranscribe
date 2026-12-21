---
title: "Watch sources: deduplication and filesystem events"
description: Developer notes for watch sources on content deduplication with imohash and on filesystem event watching (observer choice, debounce, locking, reconciliation).
---

Part of [Watch Sources (Developer Guide)](./watch-sources.md).

## Deduplication & imohash

Dedup is three layers, all on the imohash content fingerprint:

1. **Same path** — the `(watch_source_id, remote_path)` unique constraint.
2. **Same content, any source** — match `watch_source_file.imohash` against every imported
   tracking row, recording `duplicate_same_source` or `duplicate_other_source` by where the
   match landed.
3. **Cross-pipeline** — `utils/file_hash.check_duplicate_by_imohash` against `media_file.imohash`
   (manual uploads, URL imports, prior watch imports).

:::warning[Fixed in v0.6.0]
Layer 2 filtered `watch_source_id != source.id`, excluding the source being scanned — so one
source holding the same recording under two names imported it twice, and
`SkipReason.DUPLICATE_SAME_SOURCE` was defined but produced by no code path. Regression:
`backend/tests/unit/watch_sources/test_watch_source_dedup.py`.
:::

:::note[Documents are not covered by layer 3]
`Document` carries a `file_hash` (an imohash, written by both ingest paths) that nothing reads,
so a watch-imported document is deduplicated against nothing outside its own source. Tracked in
[#546](https://github.com/attevon-llc/OpenTranscribe/issues/546) for the document-ingestion
branch — the column exists, so no migration is needed.
:::

`services/imohash_service.py` wraps the real **`imohash`** package (`hashfile` / `hashfileobject`)
plus a seekable object-store ranged-read shim, so a fingerprint is computed from ~3 small windows
regardless of file size and is identical whether the file is local, a stream, or a stored object.

:::note[Breaking change]
Switching from the previous hand-rolled blake2b stand-in to the `imohash` package changes every
existing `media_file.imohash`. `tasks/files/imohash_recompute.py` runs once on first startup (gated by
the `imohash_package_recompute_complete` system-settings flag, dispatched from `main.py` lifespan)
to regenerate all rows; an admin button can re-trigger it.
:::


## Filesystem events (issue #294)

`watch.fs_events_enabled` used to be a setting with no consumer — the admin could enable it and
still wait a full `polling_interval_minutes` (15 by default). `services/watch_sources/fs_events/`
is the consumer. It is an **accelerator, not a mechanism**: it never imports anything, it only
makes the existing `watch_source.scan_single` fire sooner, and the every-minute `scan_all` poll
is untouched and remains the safety net.

### Where it runs

In **celery-beat**, started from Celery's `beat_init` signal (`core/celery.py`). Beat is the one
service that is single-instance by design, so exactly one observer set exists per deployment.
`deploy/compose/docker-compose.watch.yml` therefore mounts the watch folder into `celery-beat` as well as the
backend and the download/cpu workers.

### Choosing an observer — and why `auto` is not just `Observer()`

The backend always runs in a **Linux container**, so watchdog will always offer
`InotifyObserver` for any path. That is exactly the trap: inotify is a kernel-local mechanism
and does not see

- host-side writes through a **macOS** Docker bind mount (VirtioFS / gRPC-FUSE),
- writes to a **Windows** drive under Docker Desktop/WSL2 (9p / drvfs),
- a **remote writer** on any network mount — NFS, SMB/CIFS, a NAS — on any host OS.

A naive observer would look correct on a Linux dev box and silently do nothing for everyone
else. `fs_events/detection.py` answers the question twice, cheapest first:

1. `classify_path` reads the filesystem type backing the directory from `/proc/self/mountinfo`
   and rejects the network/passthrough families outright.
2. `probe_delivery` is authoritative: with the observer already running, it creates a
   dot-prefixed `.opentranscribe-fsprobe-*` file in the watched directory and waits to be told
   about it. The file is deleted immediately (and any orphan from a crashed process is swept on
   the next start); the scanner's file-stability window means a scan can never see it. A
   directory that cannot be written to counts as "undecidable" → treated as unsupported.

Either negative answer falls back to watchdog's `PollingObserver`, which works on every
filesystem at the cost of a stat sweep every `watch.fs_events_poll_seconds` (15 s default).
`watch.fs_events_mode` overrides the policy globally: `auto` (default), `native`, `polling`, or
`off`.

### Debounce, locking, reconciliation

- **Debounce** — writing one large recording produces hundreds of events, so events fold into a
  per-source timer that fires once the source has been *quiet* for
  `file_stability_seconds + 5 s`. That margin is load-bearing: `LocalWatchClient.list_files`
  skips files younger than the stability window, so an earlier dispatch would scan and find
  nothing. A `max_defer` cap (5 min) still fires under continuous churn, and a cooldown floors
  the interval between event-driven dispatches.
- **Locking** — each dispatch is taken under the shared Redis task lock
  (`watch_source:fs_dispatch:{id}`), and `scan_single` keeps its own per-source lock, so no
  duplicate scans even with multiple supervisors.
- **Reconciliation** — the watched set is re-read from the database every 30 s (sources are
  added, edited, and disabled at runtime); a changed path/recursion/filter restarts that watch.
- **Failure** — every failure path publishes a status and degrades to polling. Nothing here can
  raise into the beat process.

### Surfacing the actual mode

The observer runs in beat while the API runs in the backend container, so the supervisor
publishes a small JSON blob per source to Redis (`watch_source:fs_status:{id}`) with a 120 s TTL
refreshed on every reconcile. `GET /watch-sources` reads them in one `MGET` and returns
`fs_events` on each source (`mode` = `native` / `polling` / `error` / `unavailable`, plus the
human-readable `detail`, `fs_type`, counters, and timestamps). A missing key means nothing is
watching, and the UI says "every N min" instead of guessing — which is also what happens on its
own if the beat container stops.
