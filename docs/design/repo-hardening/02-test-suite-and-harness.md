# 02 Test suite and harness

- Status: planned
- Requirements: R2, R11, R12, R14, R15, R17, R18 ([list](00-requirements.md))
- Depends on: none
- Work items: TST-1, TST-3, TST-4, TST-5, TST-6, TST-7, TST-8, TST-9

Issue #1398. No structural decision of its own; every other plan leans on it.

Sources: the pytest docs on parametrize and fixtures (<https://docs.pytest.org/en/stable/how-to/parametrize.html>,
<https://docs.pytest.org/en/stable/how-to/fixtures.html>); pytest-xdist distribution modes
(<https://pytest-xdist.readthedocs.io/en/stable/distribution.html>); pytest on skipping and on
markers (<https://docs.pytest.org/en/stable/how-to/skipping.html>,
<https://docs.pytest.org/en/stable/how-to/mark.html>); pytest, "Good Integration Practices"
(<https://docs.pytest.org/en/stable/explanation/goodpractices.html>); Vitest `list`
(<https://vitest.dev/guide/cli.html#vitest-list>).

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
| CI workflows | 14 |
| Skip sites in `backend/tests` (2026-12-17) | 346 conditional (`pytest.skip(` 187, `skipif` 92, `importorskip` 67); 1 unconditional skip; 15 `xfail` mentions |
| Ignored engine tests | 85 `#[ignore]` in 39 files |
| Frontend `.skip`, `.todo`, `.only` | 0 |
| `backend/tests/unit` | 2,290 test files in one folder |
| `audit-tests` | 21 detectors, among them `no-assertion`, `conditional-skip` and `skipped-test`; allowlist 60 entries |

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
  behaviour, and each deleted test id gets a parity-ledger row in the same commit (TST-7).
  Never weaken an assertion to keep a test. Remove the unconditional skip and each `xfail`
  whose code is gone; fix the others or hand them to TST-5.
- **Checks:** `audit-tests`; the unit suite for the touched directories; sorted test ids before
  and after, with the difference equal to the list.
- **Guard:** the parity ledger; the coverage floor (a hard gate) and the mutation ratchet.
- **Done:** the list is empty; the floor holds in the full test run.

### TST-4 Merge near-identical tests; clean the test tree (R2, R15)

Runs in phase 3c, when the code under test has settled, so it meets no other work item in a
test file.

- **Owns:** `backend/tests/**` test files (not `conftest.py` and the collection plumbing, which
  are TST-5's); the `backend/tests` entries of the duplicates baseline;
  `backend/tests/audit-allowlist.txt`.
- **Steps:** merge into parametrised tests and shared fixtures, following the pytest docs on
  `parametrize` and fixtures. Keep every case id, or add a parity-ledger row. Apply SUP-1's
  verdicts in the test tree (79 `noqa`, 27 `type: ignore`). Fix each test behind an
  `audit-tests` allowlist entry, or write why the pattern is right there.
- **Checks:** case count equal before and after; `guard-duplicates`; `audit-tests`.
- **Guard:** the duplicates baseline for `backend/tests` (`--tighten`); the parity ledger.
- **Done:** no `backend/tests` entry is left in the duplicates baseline (134 today); every
  surviving allowlist entry has a reason the phase review accepted.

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
  4. Re-measure the slowest tests from `--durations` and set `--timeout` from the measurement.
  5. Skips: give every conditional skip a `reason`; turn a skip that fires on every host into a
     fix or a deletion (with a ledger row); run `check_test_skips.py --tighten`.
- **Checks:** the self-test; `check_shard_coverage.py` (every test runs exactly once); timing
  before and after.
- **Guard:** the self-test in the unit suite; the full test run records wall time per tier, and a
  rise of more than 10% is flagged.
- **Done:** backend tier wall time is at least 25% lower with equal test ids; two full test runs
  in a row with no harness-caused red.

### TST-6 Pipeline review (R12)

- **Owns:** `inventory/pipeline-review.md`.
- **Steps:** read the pre-commit config, the 14 workflows and the gate scripts as one pipeline.
  Time each hook; one that takes over about two minutes at the commit stage moves to the push
  stage, never out of the gate.
  For each step ask: what does it prove that no other step proves, and does it reuse images and
  stacks already built? List duplicate runs, rebuilds, repeated stack-ups and waits.
- **Done:** each finding is a row for one work item, or a recorded "keep, because".

### TST-7 Test-integrity guards (R13, R18)

Phase 0. A green suite can hide a deleted test, a test that never runs, or a test no gate
selects. `audit-tests` already covers "every test asserts"; this adds the three rules it lacks.

- **Owns:** new `scripts/guards/check_parity_ledger.py`, `check_test_skips.py`,
  `check_tier_matrix.py`, their baselines and tests; new `backend/tests/parity/ledger/` and
  `scripts/guards/tiers.toml`.
- **Steps:** port the three guards from the shared standards kit (its drift report lists them as
  missing, [plan 15](15-cleanup-to-zero-and-gates.md#drift-against-the-shared-standards-kit))
  onto this repo's `scripts/guards/_baseline.py`; do not write a second version.
  1. **Parity ledger.** The guard compares the test ids of every changed test file at a base
     commit with the same files at the head (Python `path::Class.test_name`, Rust
     `path::fn_name`, TypeScript `path::title`), and fails for an id that is gone and has no
     row in `backend/tests/parity/ledger/*.tsv` (`<old id><TAB><replacement id or reason>`).
     At commit it reads the staged change; the phase exit runs it from the phase's base commit
     to its head.
  2. **Skips only fall.** Count skip sites per file: `pytest.skip(`, `skipif`, `importorskip`,
     `xfail`, vitest `.skip` and `.todo`, Rust `#[ignore]`. The baseline starts at today's
     counts. Unconditional skips and `xfail` end at zero. A conditional skip stays only with a
     `reason`, and the count may only fall.
  3. **Every test has a tier.** `tiers.toml` has one tier per way of running tests (`precommit`,
     `unit`, `api`, `db`, `integration`, `e2e`, `gpu`, `engine`, `frontend`,
     `acceptance-upgrade`), each with what runs it (a leg id of `scripts/test-matrix.sh --list`
     or a CI job), what it needs, its paths and its pytest markers. The guard fails when a test
     file or a registered marker belongs to no tier, or a tier's path matches nothing. A device
     test must not pass by not running: the `gpu` tier names the leg that has the card.
  4. `audit-tests` stays the assertion guard (its `no-assertion` and `bare-return` detectors do
     the job of the kit's assertion check, with 19 more detectors), so that one is not ported.
  5. Hand the three hook stanzas to XL-W, with the kit's hook ids: `check-parity-ledger`,
     `check-test-skips`, `check-tier-matrix`.
- **Checks:** each guard's tests: a deleted test without a row fails; a new skip fails; a marker
  with no tier fails; unreadable input fails closed.
- **Guard:** hooks `check-parity-ledger`, `check-test-skips`, `check-tier-matrix`.
- **Done:** the three planted violations fail a commit; the ledger exists before TST-3 deletes
  anything.

### TST-8 Group the unit tests by domain (R17)

Phase 2, last in the serial order, after BE-6, so the folders mirror the final packages.

- **Owns:** `backend/tests/unit/**` and the loose files at the top of `backend/tests/` (paths
  only); their rows in `inventory/move-map.tsv`.
- **Steps:**
  1. Read the pytest page on test layout and import modes for the pinned version. Decide
     between unique base names and `importmode=importlib`, and say which in the commit.
  2. Write the ledger rows by rule: a test file goes to the domain of the application module
     it imports most (the domain list of [L1](00-layout-standards.md)); tests of repo tooling
     go to `unit/tooling/`. List the files the rule cannot place and place them by hand.
  3. Apply the rows with `apply-move-map.py`: pure moves, references rewritten tree-wide.
  4. Write the parity-ledger rows from the move rows, by script: a moved test keeps its name,
     so its id changes by path only.
- **Checks:** the sorted test names are equal before and after; the unit suite collects the
  same count; `guard-doc-references`.
- **Guard:** `guard-tests-layout` with an empty baseline.
- **Done:** no test file sits directly in `backend/tests/unit/` or loose in `backend/tests/`.

### TST-9 One golden-path test (R18)

Phase 0. Every phase exit needs one named proof that the app works end to end.

- **Owns:** new `backend/tests/e2e/test_golden_path.py`; one line in `scripts/e2e/run-e2e.sh`
  that selects it. XL-W registers the marker `golden_path` in both pytest tables, since PY-1
  owns those two files earlier in the phase.
- **Steps:** from RED-1's functional-proof map, cover what no test covers today, in one
  ordered test on a throwaway stack: sign in; upload one short file from the licensed public
  test corpus; it reaches the completed state with segments and speakers; search finds a word
  from it; an export downloads and is not empty; an admin page loads; sign out. Where an
  existing test already proves a step, mark that test `golden_path` and do not write a second
  one. The test cleans up what it creates and never runs against a stack with real data.
- **Checks:** the test fails when the upload is replaced by a file the engine rejects (watch it
  fail first); `audit-tests`.
- **Guard:** the marker is in `scripts/guards/tiers.toml`; the phase-exit table of plan 15 names it.
- **Done:** `pytest -m golden_path` proves every path of R18 on a fresh stack.

## Depends on

Nothing. TST-1, TST-7 and TST-9 run in phase 0. TST-9 follows RED-1's map.
