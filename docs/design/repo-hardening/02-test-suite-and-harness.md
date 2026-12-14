# 02 Test suite and harness

- Status: planned
- Requirements: R2, R11, R12, R14 ([list](00-requirements.md))
- Depends on: none
- Work items: TST-1, TST-3, TST-4, TST-5, TST-6

Issue #1398. No structural decision of its own; every other plan leans on it.

Sources: the pytest docs on parametrize and fixtures (<https://docs.pytest.org/en/stable/how-to/parametrize.html>,
<https://docs.pytest.org/en/stable/how-to/fixtures.html>); pytest-xdist distribution modes
(<https://pytest-xdist.readthedocs.io/en/stable/distribution.html>).

## Goal

A suite that is smaller, faster and trusted. Every test can fail for a real reason, and the
harness never fails a run for its own reasons.

## Measured

| What | Count |
|---|---|
| Backend tests | 3,008 test files, 714K lines, against 358K lines of app code |
| Largest groups | `unit` 2,301 files, `api` 446, `eval` 215, `e2e` 149, `integration` 113 |
| Backend test files naming the removed Python engine | 31 |
| Frontend tests | 919 files |
| Engine tests | 306 files under `tests/` |
| jscpd clones in `backend/tests` | 134 files in the baseline (half of the whole baseline) |
| Full full test run | about 2-3 hours (backend 65 min, e2e 26 min, plus engine and pre-commit tiers) |
| CI workflows | 13 |

Harness state: the fixture and container failures seen in recent runs are already fixed, and the
host-churn guard refuses by design with its own "not measured" exit code. One harness defect is
open: the throwaway-database runner with `-n 4` and many files reports "no tests ran". Collection
time dominates the backend run (#778).

## Work items

### TST-1 Measure (R11)

- **Owns:** `inventory/tests.md`.
- **Steps:**
  1. Per-file runtime from the last full test run's JUnit files (`scripts/analyze-test-timing.py`).
  2. From one coverage run with contexts (taken from the first full test run): tests whose
     covered lines are a subset of another test's.
  3. The 31 files naming the removed engine: test of deleted code, or a test that only mentions
     the name.
  4. The `audit-tests` allowlist and the mutation baselines: entries that can now be removed.
  5. Collection time by directory (`pytest --collect-only -q` with durations).
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** a deletion list and a merge list, each row naming what still covers the behaviour.

### TST-3 Delete tests of deleted code (R2)

- **Owns:** the files on TST-1's deletion list (under `backend/tests/`).
- **Steps:** delete in groups by directory; each commit message lists what still covers the
  behaviour. Never weaken an assertion to keep a test.
- **Checks:** `audit-tests`; the unit suite for the touched directories; sorted test ids before
  and after, with the difference equal to the list.
- **Guard:** the coverage floor (a hard gate) and the mutation ratchet.
- **Done:** the list is empty; the floor holds in the full test run.

### TST-4 Merge near-identical tests (R2)

- **Owns:** the files on TST-1's merge list. Disjoint from TST-3 by construction of the lists.
- **Steps:** merge into parametrised tests and shared fixtures, following the pytest docs on
  `parametrize` and fixtures. Keep every case id.
- **Checks:** case count equal before and after; `guard-duplicates`.
- **Guard:** the duplicates baseline for `backend/tests` shrinks (`--tighten`).
- **Done:** the `backend/tests` entries in the duplicates baseline are at most half of 134.

### TST-5 Speed and an honest harness (R11, R12)

- **Owns:** `backend/tests/conftest.py` and collection plumbing, `scripts/run-backend-tests.sh`,
  `scripts/lib/throwaway-pg.sh`, shard configuration. SH-1 does not touch these two scripts.
- **Steps:**
  1. Fix the open defect: the throwaway-database runner with `-n 4` must run the tests it was
     given. Write the failing self-test first.
  2. One exit code and one report line for "the harness failed", distinct from "the product
     failed", in every gate script.
  3. Cut collection cost (#778) using TST-1's numbers; group by fixture scope for xdist; use the
     template database wherever a throwaway database is made.
- **Checks:** the self-test; `check_shard_coverage.py` (every test runs exactly once); timing
  before and after.
- **Guard:** the self-test in the unit suite; the full test run records wall time per tier, and a
  rise of more than 10% is flagged.
- **Done:** backend tier wall time is at least 25% lower with equal test ids; two full test runs
  in a row with no harness-caused red.

### TST-6 Pipeline review (R12)

- **Owns:** `inventory/pipeline-review.md`.
- **Steps:** read the pre-commit config, the 13 workflows and the gate scripts as one pipeline.
  For each step ask: what does it prove that no other step proves, and does it reuse images and
  stacks already built? List duplicate runs, rebuilds, repeated stack-ups and waits.
- **Done:** each finding is a row for one work item, or a recorded "keep, because".

## Depends on

Nothing. TST-1 runs in phase 0.
