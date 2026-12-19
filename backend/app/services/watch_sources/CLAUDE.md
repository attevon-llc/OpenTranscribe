# app/services/watch_sources — auto-import from local / S3 / SMB (issue #26)

## Purpose

Poll a local mounted folder, an S3-compatible bucket (boto3), or an SMB/CIFS share
(smbprotocol) and auto-import + transcribe new media through the same tail a manual upload
uses. Run with `./opentr.sh start dev --with-watch` (mounts `WATCH_HOST_PATH`, default
`./watch`, at `/watch`; sets container `WATCH_FOLDER_PATH=/watch`); `--with-smb-test` starts a
Samba test share. Seed data: `bash scripts/test/setup-watch-source-test-data.sh ./watch`.

## Key files

- `base.py` — `BaseWatchSourceClient` ABC (`test_connection`/`list_files`/`download_file`/
  `upload_file`) — adding a source type is purely additive, tasks talk only to this. Plus
  `RemoteFileInfo`, `parse_extensions`, and `create_client(source)`, the **only** place stored
  secrets are decrypted (`utils.encryption.decrypt_api_key`).
- `local_client.py` / `s3_client.py` / `smb_client.py` — the three backends.
- `processing.py` — `import_single_file` (materialize + delegate) and `ingest_prepared_file`
  (validate → fingerprint → dedup → MinIO → `MediaFile` → collections/tags → dispatch).
- `multipart.py` — `parse_part` / `detect_groups` / `stitch_files` (engine `Media.Stitch`).
- `folder_browser.py` — backs the UI local-folder picker.
- `fs_events/` — the **watchdog layer** (issue #294) that makes `watch.fs_events_enabled` real:
  `supervisor.py` (reconciling watcher, runs in **celery-beat** via Celery's `beat_init`),
  `detection.py` (can this mount deliver native events?), `observers.py` (lazy watchdog
  imports), `handler.py` (event filtering + probe answer), `dispatcher.py` (debounce +
  locked dispatch), `status.py` (Redis blob the API reads).

## Conventions / patterns

- **DB-backed, no-restart config.** The only env vars are the physical mount
  (`WATCH_FOLDER_PATH`, `WATCH_TEMP_DIR`). Per-source connection/credentials/schedule live on the
  `watch_source` row; the six global knobs (`watch.enabled`, `watch.file_stability_seconds`,
  `watch.max_imports_per_scan`, `watch.fs_events_enabled`, `watch.fs_events_mode`,
  `watch.fs_events_poll_seconds`) are `SystemSettings` read via
  `watch_settings_service.py` (this package), defaults `DEFAULT_WATCH_*` in `core/constants/`.
  Secrets are AES-256-GCM (`encrypted_s3_secret_key`, `encrypted_smb_password`), never returned.
- **Dedup is 3-layer on the imohash fingerprint**: within-source `remote_path` tracking row →
  cross-source `WatchSourceFile.imohash` → cross-pipeline `check_duplicate_by_imohash` against
  `media_file.imohash`. Fingerprints come from `services/files/imohash_service.py` (the real `imohash`
  package; the one-time `tasks/files/imohash_recompute.py` backfill, gated by
  `imohash_package_recompute_complete`, regenerated all rows — **breaking** vs the old blake2b).
  Layers 2-3 match **only inside the source's tenant** (`utils/file_hash.import_tenant_predicate`):
  an org source matches that org's rows; a personal source matches org-less rows of owners with
  no org membership (so community installs dedup instance-wide), or only its own owner's
  org-less rows when that owner belongs to an org.
- An org source whose owner is no longer a member of that org is disabled
  (`disable_if_owner_left_org`, checked at scan planning and again per ingest).
- One bad file never aborts a scan: `import_single_file` catches, rolls back, then writes the
  error status in a **fresh session** (`_record_error`) so the rollback can't eat it.
- **No DB session is open during a transfer.** `scan_single` is three phases —
  `_load_scan_plan` (short read; it `expunge`s the `WatchSource` because `LocalWatchClient`
  keeps a reference to it, so a stray lazy load raises `DetachedInstanceError` instead of
  quietly opening a second transaction mid-scan) → `_perform_scan` with **nothing** held
  across `list_files()` or the per-file downloads → `_record_scan_result`. `import_single_file`
  takes a `source_id`, not a `db`, for the same reason. Before this, one transaction spanned
  the remote listing plus a download **and** a MinIO upload for every file up to
  `watch.max_imports_per_scan`. ⚠️ **Residual**: `ingest_prepared_file` still holds a short
  session across its MinIO upload — the object key derives from the `MediaFile` primary key,
  so the upload cannot precede the row. It is now one *file* wide, not one *scan* wide, and is
  an allowlisted `BACKLOG` entry in `scripts/guards/allowlists/session-lifetime-allowlist.txt`.
- Local paths are validated with `os.path.realpath` against `WatchSource.resolved_local_path`;
  symlinks are never followed.

## How it connects

- `tasks/watch_sources/watch_source_tasks.py`: beat `watch_source.scan_all` (every minute, utility queue,
  due-check vs `polling_interval_minutes`) → `watch_source.scan_single` (**download** queue,
  per-source lock) → `watch_source.stitch_and_import` (**cpu** queue) /
  `watch_source.send_notification` + hourly `watch_source.cleanup_temp` (utility).
- `fs_events/` is a **second, optional trigger for the same `scan_single`** — it never imports
  anything itself. `core/celery.py`'s `beat_init` handler calls `start_supervisor()`; the
  supervisor reconciles the watched set from the DB every 30 s, debounces bursts for
  `file_stability_seconds + 5`, and dispatches under `watch_source:fs_dispatch:{id}`.
  `deploy/compose/docker-compose.watch.yml` mounts the watch folder into **celery-beat** for it.
- Import tail is `services/files/upload_dispatch.py::dispatch_upload_pipeline` — identical to manual
  upload. Gallery gets `file_created`; scans emit `watch_source_scan` over WS.
- `models/`, `schemas/`, `api/endpoints/watch_sources*.py` (tenant gate: `watch_sources_access.py`); migration `v366_add_watch_sources`
  (4 tables). Frontend: `components/settings/{WatchSourcesSettings,WatchSourceModal,EmailConfigModal}.svelte`
  (stepper modal; `svelte-multiselect` for tags/collections), `lib/api/watchSourcesApi.ts`.
- `watch_email_service.py` (this package) (SMTP / M365 Graph / Exchange) is **separate** from the
  password-reset `email_service.py`; delivery is **experimental**, unverified against a live provider.
- Tests: `tests/unit/watch_sources/test_watch_multipart_detection.py`,
  `tests/unit/watch_sources/test_watch_fs_event_detection.py`, `tests/unit/watch_sources/test_watch_fs_event_supervisor.py`,
  `tests/api/test_watch_sources_endpoints.py`, `tests/e2e/test_watch_sources_e2e.py`; live
  in-container run `./scripts/test/test-watch-e2e.sh`.

## Gotchas

- **The stability check is local-only.** `LocalWatchClient.list_files` skips files modified within
  `watch.file_stability_seconds` (30 s) as "still writing"; S3 and SMB have no equivalent. Symptom:
  a just-landed local file misses the first scan.
- **`watch.max_imports_per_scan` is a per-scan cap, not concurrency** — `standalone[:max_imports]`
  in `_perform_scan`, and imports run **serially inline** inside `scan_single`. Raising it
  lengthens one task; it does not parallelize. Renamed from `watch.max_concurrent_imports` in
  #295; `watch_settings_service.LEGACY_KEY_MAX_CONCURRENT_IMPORTS` is still **read** as a
  fallback (writes only go to the new key) and the PUT endpoint still accepts the old field
  name, so don't delete either until the next major.
- **`min_modified` is never passed by the scanner.** `_perform_scan` calls `list_files` without it
  and age-filters in Python so each too-old file gets a persisted `skipped_old` row. Don't "optimize"
  it into the client call — you'd lose the user-visible skip record.
- **`smb_client.download_file` verifies size against the remote `stat` (issue #293)**: the `try` covers
  ONLY the `stat` call (a server where `stat()` fails logs a warning and skips verification, so a
  truncated download cannot be detected for that file); a real mismatch raises `RuntimeError` from the
  `else` branch and propagates.
- **FS events are an accelerator, never the mechanism.** The every-minute `scan_all` poll is
  untouched and remains the safety net; the observer only makes `scan_single` fire *sooner*.
  Anything that fails in `fs_events/` logs, publishes a status, and degrades to polling —
  never raises into beat. Consequence: a bug there costs latency, not imports.
- **Native inotify is NOT trustworthy in a container** — that is the whole reason `auto` exists.
  The backend always runs on Linux so watchdog always *offers* `InotifyObserver`, but host-side
  writes do not propagate through macOS Docker (VirtioFS/gRPC-FUSE) or a WSL2 Windows drive, and
  inotify never sees a remote writer on NFS/SMB/a NAS. `detection.classify_path` rejects those
  mount families from `/proc/self/mountinfo`, then a live probe (a dot-prefixed
  `.opentranscribe-fsprobe-*` file, deleted immediately) confirms delivery before native is kept.
  Either negative → `PollingObserver` at `watch.fs_events_poll_seconds`. Force a mode with
  `watch.fs_events_mode` (`auto|native|polling|off`).
- **The debounce must outlast `file_stability_seconds`.** `LocalWatchClient.list_files` skips
  files younger than that window, so a scan dispatched immediately on the first event would find
  nothing and nothing would retrigger it until the next poll. `build_plan` sets the debounce to
  `stability + 5 s`; don't "optimize" it down.
- **Mode is reported through Redis, not the DB** (`watch_source:fs_status:{id}`, 120 s TTL,
  refreshed each reconcile) because the observer lives in beat and the API lives in the backend
  container. A dead beat expires the key and the UI correctly falls back to "polling every N min"
  — never add a DB column mirroring it, or a crashed beat will leave the UI lying.
- Terminal `WatchSourceFile` statuses (`imported`, `skipped_*`, `stitched_part`) permanently exclude
  that `remote_path`. Fixing a rejected file in place will NOT re-import it.
- `delete_after_import` applies to `local` only; remote originals are never deleted.
  `LocalWatchClient.download_file` is a no-op returning the size (read in place).
- Multipart: a lone `_P###` part imports standalone; a group spanning more than
  `multipart_time_window_hours` splits back to standalone; an **incomplete** group still stitches
  once `multipart_wait_scans` elapse. The stitch is an engine `Media.Stitch`: the engine reads the
  parts only from the shared scratch volume, so `stitch_and_import` stages every part (local ones
  copied, remote ones downloaded) in the `stitch` scratch namespace and removes them afterwards;
  it stream-copies only when the first video and audio streams match, else it re-encodes to
  H.264/AAC. The tenant ceiling (`TransferBudget.check_declared` on the summed sizes) and
  `download_file(max_bytes=)` stay on the Python side.
- `organization_id` is copied from the `watch_source` row (captured at creation), never inferred
  from the owner's memberships — keep it that way (issue #262c).
- **Remote targets are address-pinned** (DNS rebinding): `base.resolve_watch_target` validates the
  S3 endpoint / SMB server and returns the checked IP. SMB dials that IPv4 address
  (`SMBWatchClient._host`) while stored paths keep the configured name (they are the dedup key).
  S3 re-validates every request in a botocore `before-send` hook and, for plain HTTP, sends it to the
  checked IP with the signed `Host` header kept; HTTPS is re-validated only (botocore verifies the
  certificate against the URL host, and metadata services speak no TLS). Tests:
  `tests/unit/watch_sources/test_address_pinning.py`.
