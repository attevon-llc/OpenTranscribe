---
title: Test CI
description: What GitHub Actions runs for the test suites, how the backend suite is sharded and proven lossless, and how to rebalance it.
---

Part of [Testing](./testing.md).

## What CI runs

GitHub Actions (`.github/workflows/pre-commit.yml`) runs the pre-commit hooks, the backend
unit/API suite (job "Backend Tests (pytest)", against a fresh Postgres with
`requirements.txt` plus `requirements-test.txt`) and the frontend suite. The frontend suite runs once per PR, as the
push-stage `frontend-build` hook in the pre-commit job's pre-push leg (svelte-check, vitest with the
coverage floors, both test auditors, the vite build); the required check "Frontend Unit Tests
(Vitest)" reports that leg's result and runs nothing itself. ESLint runs once per push, in
`guard-eslint-ratchet` (`frontend-build` passes `--no-eslint`).
The complete suite, including E2E, needs the live stack and runs locally — see
`./scripts/test/run-integration-tests.sh` and `./scripts/test/run-dev-tests.sh` ([Testing](./testing.md)).

## How the CI jobs are split

The suite is large, so CI runs it in parallel pieces. Every
test and every hook still runs; only the wall clock changes.

- **Backend tests are sharded** into 8 matrix legs ("Backend test shard N/8") with
  [pytest-split](https://jerry-git.github.io/pytest-split/) (`--splits 8 --group N`,
  `duration_based_chunks`), each leg still running pytest-xdist inside. The groups are
  balanced from `backend/tests/.test_durations` (per-test seconds). **A stale file only unbalances
  the legs; it can never drop a test.** Refresh it after large test additions, from a quiet
  checkout with a database (use `-n auto`, not a fixed count):

  ```bash
  cd backend && python -m pytest tests --store-durations --durations-path tests/.test_durations -n auto
  ```

  The command writes one compact JSON object; re-sorting the keys and putting one entry per
  line keeps the diff reviewable.
- **Sharding is proven lossless on every PR.** The "Backend full collection (shard proof)" job
  collects the whole suite once, each leg records the node ids it selected
  (`backend/tests/shard_manifest.py`), and `scripts/guards/check_shard_coverage.py` fails
  unless the legs are disjoint and their union is exactly the full collection.
  `backend/tests/unit/tooling/test_ci_sharding.py` pins the same property over a synthetic suite with
  the real library, and that the matrix lists every group.
- **The required checks keep their names.** `Backend Tests (pytest)` and `Run Pre-commit
  Hooks` are now aggregate jobs that are green only when every leg passed (plus, for the
  backend, the shard proof and the merged coverage clearing the `fail_under` floor in
  `backend/pyproject.toml`). Per-leg coverage is not enforced, because one leg executes only
  a fraction of `app/`.
- **Pre-commit runs its two hook tiers in parallel legs** (`pre-commit` and `pre-push`
  stages), each with its own cache of the hook environments keyed on the hash of
  `.pre-commit-config.yaml` ([actions/cache](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching)).
- Runs for a superseded commit are cancelled (`concurrency`), and the pip cache is keyed on
  `requirements.txt` and `requirements-test.txt`.

The fixed install and collection costs, not the tests, dominate each leg; shrinking them (a
prebuilt CI image, a collection cache) is the next lever.

Three further cuts, wired in `pre-commit.yml` and pinned by `test_ci_sharding.py`:

- **apt cache.** The two backend jobs cache the downloaded `.deb` files (`actions/cache` on
  `~/apt-archives`, installed with `-o Dir::Cache::archives`); `apt-get update` still runs.
- **mypy cache.** The pre-commit legs cache `.mypy_cache`, keyed on the backend requirements and
  the hook config (mypy's incremental cache is safe to restore stale).
- **No frontend hooks on a backend-only PR.** The `changes` job gates the pre-commit legs: when
  the frontend filter does not match, the hooks listed in the workflow's `FRONTEND_ONLY_HOOKS`
  are passed to pre-commit's `SKIP`, so npm and the vite build are not run. The filter also
  matches `.pre-commit-config.yaml` and `scripts/guards/**`, so changing a hook still runs it.

To compare timings after a change, use the PR's runs:

```bash
gh run list --workflow pre-commit.yml --limit 10 --json databaseId,conclusion,startedAt,updatedAt
gh run view <id> --json jobs   # per-job and per-step startedAt/completedAt
```

The slowest "Backend test shard N/8" sets the wall clock.

To add a shard, change `--splits`, the `group` list and the manifest names in the workflow
together; `test_ci_sharding.py` fails if they disagree.

Python ratchet guards, Frontend static checks: see [Ratchet guards and static checks](./ratchet-guards.md).
