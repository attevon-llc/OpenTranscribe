<div align="center">
  <img src="../../.github/assets/logo-banner.png" alt="OpenTranscribe Logo" width="250">

  # Backend Utility Scripts
</div>

Utility scripts that live inside the backend image (`/app/scripts/`) and import the application
code. Repo-level scripts (test gates, release, builds, benchmarks that drive the stack from outside)
are in the top-level [`scripts/`](../../scripts/README.md) directory instead.

Each script's module docstring is the authority for its arguments; this file only says what
exists and what it is for. Many of these are one-off experiments from specific issues.

## Running these scripts

They import `app.*`, so run them from the backend root (`/app` in a container) with the
application's environment. In a Docker deployment use the project script for the shell:

```bash
./opentr.sh shell backend                 # or: ./opentr.sh shell celery-worker for GPU scripts
python scripts/<name>.py [args]           # or: python -m scripts.<name> [args]
```

GPU scripts (anything that runs the engine) need the GPU worker container and a visible CUDA
device. Several docstrings show `docker exec opentranscribe-<service> python ...`; prefer
`./opentr.sh shell <service>` so you land in the right stack.
Check `nvidia-smi` before starting anything GPU-bound.

## Database and data repair

| Script | Purpose |
|--------|---------|
| `db_inspect.py` | Direct database inspection of the tag tables. Uses `settings.DATABASE_URL`. |
| `fix_error_status.py` | Reclassifies files marked ERROR: files with transcripts become COMPLETED, retriable system errors reset to PENDING, permanent errors get an `error_category`. **Writes to the database.** |
| `retry_youtube_auth_errors_staggered.py` | Resets false-positive YouTube auth-error files in small batches with delays (`--dry-run` available). **Writes to the database.** |

## Infrastructure setup

Normally unnecessary: backend startup creates the bucket and indexes.

| Script | Purpose |
|--------|---------|
| `create_opensearch_indexes.py` | Calls the same bootstrap as backend startup (`ensure_indices_exist`, `ensure_chunks_index_exists`), so it creates `transcripts`, `speakers_v5` with its `speakers` alias, and `transcript_chunks`. Run inside the backend container. |
| `celery_pool_healthcheck.py` | Docker healthcheck for every Celery worker (wired in `docker-compose.yml`, `deploy/compose/docker-compose.gpu-scale.yml`): asks the node for `inspect stats` in-process (no app import) and fails when it does not answer, or its prefork pool is dead or in a respawn storm. |

## Tests run from inside the stack

| Script | Purpose |
|--------|---------|
| `e2e_watch_sources.py` | End-to-end runner for Watch Sources (issue #26); run it through `../scripts/test/test-watch-e2e.sh`. |
| `test_cloud_asr.py` | One-off test of a cloud ASR provider using its DB-configured key (`python -m scripts.test_cloud_asr`). Not a pytest test. |

## Performance benchmarks

| Script | Purpose |
|--------|---------|

## Diarization-boundary tooling (issue #193)

The diarization-boundary smoothing work and its benchmark live in
[`backend/tests/eval/diarization_boundary_corpus/`](../tests/eval/diarization_boundary_corpus/README.md); these are its
backend-side harnesses. Most need the GPU worker; `PYTHONPATH=. python -m scripts.<name>` is the form several docstrings use.

| Script | Purpose |
|--------|---------|
| `build_regression_fixture.py` | Builds the committed boundary-regression fixture trio; see `backend/tests/fixtures/boundary/README.md`. |
| `benchmark_boundary.py` | Boundary smoothing benchmark over a corpus (smoothing off/on/sweep, bootstrap CIs). |
| `measure_dataset_boundaries.py` | Per-file WSER and bleed-island measurement against a ground-truth RTTM. |
| `make_seam_labels.py` | `emit` writes Audacity seam-label tracks from a transcript; `to-rttm` converts the corrected labels into a reference RTTM. |
| `nlp_to_rttm.py` | Converts an Earnings-21 `.nlp` reference to RTTM. |
| `score_earnings21_cpwer.py` | Earnings-21 reference reader and token normalizer for cpWER scoring (the parity harness loads it). |
