# Integration and unit test gotchas

- **Many endpoints `db.close()` the request session** before slow work (`rg 'db\.close\(\)'
  app/api`); `client` shares `db_session`, so held ORM rows detach. Capture ids before the
  request, or re-read with `db_session.get(Model, id, populate_existing=True)`.
- **The shared `unit/_fake_liveness_redis.FakeRedis` must answer every command** the app sends
  via `get_redis()`/`get_request_redis()`: `unit/tooling/test_fake_redis_covers_app_calls.py`.
- **Patch a name where it is looked up**, not on a package re-export the route never reads
  (`unit/tooling/test_patch_targets_reach_their_lookup.py`).
- **`tests/integration/` is a directory name, not a marker.** Its contents split three ways:
  `integration`-marked (need the live stack), `gpu`-marked (boundary/diarization regression,
  lifecycle, perf gates), and three deliberately service-free tests in
  `test_metering_pipeline.py` that belong in the fast suite. The gate script runs the first two
  as separate phases (`-m integration`, then `-m gpu`); the fast suite and CI deselect both.
  Before #297 `gpu` was unregistered and silenced by a `PytestUnknownMarkWarning` filter, so
  those 17 tests ran in the fast suite *and* CPU-only CI, passing only on their own runtime skip
  guards, while the gate selected none of them.
- **`integration/test_deletion_residue_live.py` is the "does delete really delete" gate.** It
  seeds a synthetic, fully-indexed file into every store (`deletion_seed.py` — the real
  indexing task writes the OpenSearch planes), deletes it through each entry point (single,
  pending/requeued, force, bulk, retention, admin/users account delete, GDPR erasure), then
  scans Postgres/OpenSearch/MinIO/Redis GENERICALLY (`deletion_residue.py`: the FK closure
  from `pg_constraint`, every non-system index, every bucket). Before each delete it asserts
  every scan FIRES and every table depending on `media_file` was populated — a new table the
  seed does not fill fails the test by name (`content_hold_file`, `takedown_notice_file` and both
  `speaker_correction_carryover` targets are seeded, issue #1306; the hold is a RELEASED one in
  a throwaway organization, because an active hold refuses the delete). A child with a
  composite key never enters the closure, so the scan counts its survivors by foreign key
  instead; before that it was blind to `content_hold_file`. Two transports: `inprocess` (this checkout's app)
  and `live` (`DELETION_RESIDUE_BACKEND_URL`, else `E2E_BACKEND_URL`, else :5174 — it must
  share the Postgres named by `POSTGRES_PORT`, and refuses a mixed stack). The GDPR legs leave
  id-only `erasure_ledger` rows behind by design (the ledger outlives what it records).
  ⚠️ **`live` measures the code the backend at that URL serves**, which on an isolated
  `--fresh` stack is whatever checkout started it — not your branch. To run the live legs
  against a branch, serve that checkout's app on a free port with the suite's own environment
  (`TESTING=True`, so no startup task runs) and point `DELETION_RESIDUE_BACKEND_URL` at it;
  Celery work it publishes is still consumed by the stack's workers, which run the stack's
  code. `teardown_seed` attempts every step whatever an earlier one did and raises
  `TeardownIncompleteError` listing every failure (#1233) — a transient
  `search_context_missing` used to abort it and leak the `e2e-delres-*` rows of every later
  step. `test_delete_of_a_requeued_file_leaves_no_residue[live]` races the stack's own
  workers, which move a seeded PENDING file on before the precondition reads it.
- **`integration/test_orphan_sweep_storage.py` proves the storage orphan sweep (#1212) on a
  THROWAWAY bucket**, never the real media bucket: a fixture makes `e2e-orphan-sweep-<hex>`,
  points `settings.MEDIA_BUCKET_NAME` at it, and empties and removes it in `finally`. The
  "existing file" is a real committed `media_file` row named with `DELRES_PREFIX` (so
  `cleanup-test-data.py` already covers a leaked row); orphan ids are far above any real
  sequence value and asserted absent. The sweep skips objects younger than its grace period,
  so tests that expect deletion move `storage_orphan_sweep_task._now` forward (`old_clock`)
  instead of waiting an hour, and `test_recent_objects_are_skipped` is the control that
  proves the clock shift is what makes the others delete. Needs `MINIO_PORT` exported for an
  isolated stack (`SKIP_S3` otherwise skips it). The route contract (confirm gate, authz,
  audit) is `api/endpoints/test_admin_storage_integrity_routes.py`, with the task replaced.
- **The diarization GPU tests are the engine's own (cargo), not pytest.** The Python
  diarization `gpu` suites (lifecycle, perf gates, RTTM regression) were deleted with the Python
  diarizer in v0.8.0. Their replacement is one script:

  ```bash
  ./scripts/test/run-diarization-gpu-tests.sh [--gpu N] [--smoke] [--parity RUN_DIR DB_CONTAINER]
  ```

  It runs the engine's `#[ignore]`d `real_device` (ot-engine-gpu) and `models_cuda` / `models_cpu`
  (ot-engine-diar) tests with `--include-ignored` on one idle card (never GPU 0), and refuses
  (exit 3) rather than pass when the speakrs models or `nvidia-smi` are missing. `--smoke` adds
  `scripts/engine/engine-smoke.sh` against the running stack; `--parity` adds the AMI DER/JER gate for a
  finished benchmark run. No test image, no compose project, no pytest.
- **`tests/integration/test_scheduled_backup_restore_roundtrip.py` needs the backend image
  built** (`./opentr.sh build` or `./opentr.sh start dev --build`) — its Tier-1 "trustworthy
  evidence" test runs the real `backup_service.run_pg_dump` inside a throwaway container from
  `opentranscribe-backend:latest`, because `pg_dump`/`pg_restore` are not installed on the host
  (`backend/venv` has no PostgreSQL client tools; only `gpg` is present there). Named skip, not
  silent, if the image is missing. Its `encrypt=True` variant additionally skips citing issue
  #604 — the *published* image has no `gpg` on PATH either (`Dockerfile.prod` installs
  `postgresql-client` but never `gnupg`), so `backup.encrypt` fails in production today.
- `db_session` rolls back the DB, **not MinIO or OpenSearch**. Hence `upload_test_file`'s API
  delete and the forced `AUDIT_LOG_TO_OPENSEARCH=false` — savepoints can't undo index writes
  into the live dev cluster.
- `--dist loadgroup`: tests sharing mutable global state need
  `pytestmark = pytest.mark.xdist_group("<name>")` (`test_auth_config_integration.py`,
  `unit/backup/test_media_mirror_service.py`, `api/test_proxy_auth_endpoint.py`,
  and — group per overlapping `SystemSettings` key namespace, issue #389 — `"backup_system_settings"`
  on `unit/backup/test_backup_metrics.py` + `unit/backup/test_backup_service.py` + `unit/backup/test_backup_alerts.py`,
  `"engine_system_settings"` on `test_engine_settings.py` + `api/test_engine_settings_endpoints.py`)
  or they interleave across workers and can deadlock on `system_settings_key_key`
  (two workers inserting the same overlapping keys in reversed order). User fixtures
  use UUID-suffixed emails for the same reason.
- **A DDL test takes `ddl_session`, its module's clone of the migrated template database**
  (`fixtures/db_template.py`), and carries no marker. Only DDL that must hit the shared database
  (app code opening its own `SessionLocal()`) keeps `@pytest.mark.ddl_exclusive` on the TEST, never
  the module (issue #389, #431). DDL on a private scratch database the test creates takes no lock
