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
| `backend/tests/unit` | 2,290 files in one folder, 2,251 of them tests |
| `audit-tests` | 21 detectors, among them `no-assertion`, `conditional-skip` and `skipped-test`; allowlist 60 entries |

Harness state: the fixture and container failures seen in recent runs are already fixed, and the
host-churn guard refuses by design with its own "not measured" exit code. One harness defect is
open: the throwaway-database runner with `-n 4` and many files reports "no tests ran". Collection
time dominates the backend run (#778).

## Work items

In every card, `PY` is `backend/venv/bin/python` and commands run from the root of the work
item's worktree.

### TST-1 Measure (R11)

- **Owns:** `inventory/tests.md`.
- **Input:** the report folder of the first full run (JUnit files and the coverage data with
  contexts), taken by the coordinator before phase 0 and named in the brief. TST-1 runs no
  suite; `pytest --collect-only` is the one pytest command it runs.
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

- **Owns:** the files on TST-1's deletion list (under `backend/tests/`), less the test files of
  modules on BE-1's dead list: BE-7 deletes those with the code; its own ledger file
  `backend/tests/parity/ledger/tst-3.tsv`. Phase 3a: it starts in the first batch and merges
  before BE-4 starts, since BE-4 rewrites imports in test files across the tree.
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
  `parametrize` and fixtures. Keep every case id, or add a parity-ledger row. Apply SUP-1a's
  verdicts in the test tree (79 `noqa`, 27 `type: ignore`). Fix each test behind an
  `audit-tests` allowlist entry, or write why the pattern is right there.
- **Checks:** case count equal before and after; `guard-duplicates`; `audit-tests`.
- **Guard:** the duplicates baseline for `backend/tests` (`--tighten`); the parity ledger.
- **Done:** no `backend/tests` entry is left in the duplicates baseline (134 today); every
  surviving allowlist entry has a reason the phase review accepted.

### TST-5 Speed and an honest harness (R11, R12)

- **Owns:** `backend/tests/conftest.py` and collection plumbing, `scripts/run-backend-tests.sh`,
  `scripts/lib/throwaway-pg.sh`, shard configuration (`backend/tests/shard_manifest.py`,
  `scripts/guards/check_shard_coverage.py`). SH-1 does not touch these two scripts. The
  `--timeout` value sits in the `addopts` line of `backend/pyproject.toml`, which DEP-2 owns in
  the same phase: step 4 is the last commit, made after DEP-2 has merged.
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
  stacks already built? List duplicate runs, rebuilds, repeated stack-ups and waits. It runs
  twice: once after phase 2 (the layout has moved) and once in phase 6. In phase 6 it also
  times the release round from the rehearsal's own records (Scenario A three times, Scenario B
  in two variants from two sources, Scenario H) and states the total for the owner.
- **Done:** each finding is a row for one work item, or a recorded "keep, because".

### TST-7 Test-integrity guards (R13, R18)

Phase 0. A green suite can hide a deleted test, a test that never runs, or a test no gate
selects. `audit-tests` already covers "every test asserts"; this adds the three rules it lacks.

- **Owns:** new `scripts/guards/check_parity_ledger.py`, `check_test_skips.py`,
  `check_tier_matrix.py`; new `scripts/guards/baselines/test_skips.txt` (this exact name: the
  shared kit's drift report looks for it); new `scripts/guards/tiers.toml`; new
  `backend/tests/parity/ledger/README.md` (the folder must exist; ledger files are added by the
  items that delete or move tests); new `backend/tests/unit/test_guard_parity_ledger.py`,
  `test_guard_test_skips.py`, `test_guard_tier_matrix.py`.
- **Steps:** port the three guards from the shared standards kit
  (`templates/guards/check_parity_ledger.py`, `check_test_skips.py`, `check_tier_matrix.py`,
  `tiers.toml`; its drift report lists them as missing,
  [plan 15](15-cleanup-to-zero-and-gates.md#drift-against-the-shared-standards-kit)) onto this
  repo's `scripts/guards/_baseline.py`; do not write a second version. The kit copies import
  names from the kit's `_baseline.py` (`repo_root`, `Spec`, `run`, `tracked`, `read_text`); map
  each to this repo's module and change nothing else that works.
  1. **Parity ledger.** The guard compares the test ids of every changed test file at a base
     commit with the same files at the head (Python `path::Class.test_name`, Rust
     `path::fn_name`, TypeScript `path::title`), and fails for an id that is gone and has no
     row in `backend/tests/parity/ledger/*.tsv` (`<old id><TAB><replacement id or reason>`).
     One ledger file per work item (`ledger/be-7.tsv`, `ledger/tst-3.tsv`), so work items that
     run side by side never append to one file.
     At commit it reads the staged change; the phase exit runs it with `--base <the phase's
     base commit> --head HEAD`.
  2. **Skips only fall.** Count skip sites per file: `pytest.skip(`, `skipif`, `importorskip`,
     `xfail`, vitest `.skip` and `.todo`, Rust `#[ignore]`. Write `test_skips.txt` from today's
     counts with `--write-baseline --reason`. Unconditional skips and `xfail` end at zero. A
     conditional skip stays only with a `reason`, and the count may only fall.
  3. **Every test has a tier.** `tiers.toml` has one tier per way of running tests (`precommit`,
     `unit`, `api`, `db`, `integration`, `e2e`, `gpu`, `engine`, `frontend`,
     `acceptance-upgrade`), each with what runs it (a leg id printed by
     `scripts/test-matrix.sh --list`, or a CI job name), what it needs, its paths and its pytest
     markers. Markers are registered in three places and the guard reads all three: the
     `markers` lists of `pyproject.toml` and `backend/pyproject.toml`, and
     `backend/tests/e2e/pytest.ini` (the browser suite has its own configuration). The guard
     fails when a test file or a registered marker belongs to no tier, or a tier's path matches
     nothing. A device test must not pass by not running: the `gpu` tier names the leg that has
     the card. RS-1 later supplies the tier of each of the 85 ignored engine tests; until then
     they sit in the `engine` tier with the script that runs them,
     `scripts/run-diarization-gpu-tests.sh`.
  4. `audit-tests` stays the assertion guard (its `no-assertion` and `bare-return` detectors do
     the job of the kit's assertion check, with 19 more detectors), so that one is not ported.
  5. Hand the three hook stanzas to XL-W, with the kit's hook ids and the shape of the kit's
     `templates/pre-commit/20-guards.yaml`: `check-parity-ledger`, `check-test-skips`,
     `check-tier-matrix`.
- **Red, then green:** in the three test files, each on a temp git tree: a deleted test with no
  ledger row fails and the same deletion with a row passes; a new `pytest.skip(` fails; a
  marker registered in `backend/tests/e2e/pytest.ini` with no tier fails; a tier whose path
  matches nothing fails; unreadable input exits 2.
- **Checks:** `$PY -m pytest backend/tests/unit/test_guard_parity_ledger.py
  backend/tests/unit/test_guard_test_skips.py backend/tests/unit/test_guard_tier_matrix.py -n 0`;
  each guard run once on the real tree; `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** hooks `check-parity-ledger`, `check-test-skips`, `check-tier-matrix`.
- **Done:** the three planted violations fail a commit; the ledger folder exists before TST-3
  deletes anything.

### TST-8 Group the unit tests by domain (R17)

Phase 2, in two sessions. **Session 1 (the ledger), first in phase 2, before ROOT-2:** step 2
only, one commit that adds `inventory/move-map.tests.tsv` and moves nothing; ROOT-2's
`--coverage backend/tests` reads it. The domains come from the rows of
`move-map.backend.tsv` and `move-map.tasks.tsv`, which exist before BE-6 applies them.
**Session 2 (the moves), last in the serial order, after FE-2,** so the folders mirror the final
packages: steps 1 and 3 to 5.

- **Owns:** `backend/tests/unit/**` and the loose files at the top of `backend/tests/` (paths,
  the new `__init__.py` of each domain folder, and inside a moved file only the lines that find
  other files from its own location); new `inventory/move-map.tests.tsv`;
  `backend/tests/parity/ledger/tst-8-unit-moves.tsv`; `layout_tests.txt`.
- **Measured (2026-12-17):** 2,290 files directly in `backend/tests/unit/`: 2,251 `test_*.py`,
  35 helper modules (`_*.py` and four others, imported as `tests.unit.<name>`, 576 imports),
  `conftest.py`, `__init__.py` and 2 data files. 814 of the test files find the repo with
  `Path(__file__)...parents[N]` (919 sites). One domain folder exists already,
  `backend/tests/unit/auth_dependencies/`, with its own `__init__.py` and `conftest.py`: it is
  the pattern.
- **Steps:**
  1. Read the pytest page on test layout and import modes for the pinned version. The decision
     is made by what exists: `unit/` is a package, so each domain folder is a package too (an
     `__init__.py`, as in `auth_dependencies/`), module names stay unique, and the import mode
     does not change. Say so in the commit.
  2. Write the ledger rows by rule into `move-map.tests.tsv`: a test file goes to the domain
     BE-6 gives the application module it tests, read from the rows of
     `move-map.backend.tsv` and `move-map.tasks.tsv` (where it imports several, the one it
     imports most; the domain list of [L1](00-layout-standards.md)); tests of repo tooling (those that import nothing from `app`)
     go to `unit/tooling/`. A helper module used by one domain moves with it; one used by
     several goes to `unit/support/`. `conftest.py` and `__init__.py` stay. List the files the
     rule cannot place and place them by hand. Loose files at the top of `backend/tests/` follow
     L4 rule 2.
  3. Apply the rows with `apply-move-map.py`, one commit per domain folder: moves, module
     paths rewritten tree-wide (`tests.unit.<helper>` included), and the path-depth fix: the
     tool raises `parents[N]` by one in each moved file and lists any other self-relative line
     (`--self-paths`) for a fix by hand.
  4. Write the parity-ledger rows from the move rows, by script: a moved test keeps its name,
     so its id changes by path only.
  5. `backend/.test_durations` keys tests by path (CI shards by it): it has a `keep` row in the
     ledger; rewrite its keys with the same rows, in the last commit.
- **Red, then green:** before the path-depth fix, one moved tooling test fails (it looks for
  the repo one level too high); after it, it passes. `guard-tests-layout --empty` lists 2,290
  paths before and none after.
- **Checks:** sorted test names equal before and after
  (`$PY -m pytest backend/tests/unit --collect-only -q -n 0 | sed 's#.*/##' | sort` saved both
  times and compared), and the count is equal; the moved tooling tests run here, since they
  need no database (`$PY -m pytest backend/tests/unit/tooling -n 4`); `$PY
  scripts/dev/apply-move-map.py --check` and `--coverage backend/tests`; `$PY
  scripts/guards/check_parity_ledger.py --base <the commit before the lane>`;
  `scripts/lane-check.sh`. The rest of the unit suite is pending the full test run.
- **Guard:** `guard-tests-layout` with an empty baseline, on the `ZERO` list.
- **Done:** no test file sits directly in `backend/tests/unit/` or loose in `backend/tests/`.

### TST-9 One golden-path test (R18)

Phase 0. Every phase exit needs one named proof that the app works end to end.

- **Owns:** new `backend/tests/e2e/test_golden_path.py`;
  `backend/tests/e2e/test_full_pipeline_smoke.py` (only to share its fixtures);
  `backend/tests/e2e/pytest.ini` (one `markers` line, `golden_path`). The browser suite reads
  its own `pytest.ini` with `--strict-markers`, so the marker is registered there and nowhere
  else; `test_pytest_config_consistency.py` checks both directions.
- **What exists:** `test_full_pipeline_smoke.py` already uploads
  `backend/tests/fixtures/media/sample_short.wav` (10 s of real speech), waits for the
  completed state with segments, and finds a word of the transcript through search. It is
  opt-in (`RUN_PIPELINE_SMOKE=1`) because its other half needs a real language model. Do not
  use the suite's generated `sample_audio` fixture (`backend/tests/e2e/conftest.py`): it is a
  sine tone, the engine finds no speech in it and the file ends in the error state.
- **Steps:**
  1. Move the upload-and-wait fixture (`transcribed_file`) and the word picker
     (`_distinctive_word`) of `test_full_pipeline_smoke.py` into a helper both files import,
     with no language-model set-up in it. The smoke file keeps its opt-in and its model tests.
  2. Write `test_golden_path.py`, marked `golden_path`, with no opt-in variable and no model
     provider: sign in; upload `sample_short.wav`; it reaches the completed state with
     segments and at least one speaker; search finds a word from it; an export downloads and
     is not empty; an admin page loads; sign out. Cover only what RED-1's functional-proof map
     shows no default test covers; where an existing test already proves a step, mark that
     test `golden_path` and do not write a second one.
  3. The test deletes what it creates (`delete_media_file` of the suite's `conftest.py`) and
     never runs against a stack with real data: it is run with `--fresh <name>`.
  4. No change to `scripts/e2e/run-e2e.sh` is needed: its first phase runs every test that is
     not deselected, and `scripts/e2e/run-e2e.sh --fresh <name> -m golden_path` runs this one
     alone.
- **Red, then green (pending the phase-0 full run, on a `--fresh` stack):** with the upload
  replaced by the `sample_audio` sine tone the test fails at the completed-state step; with the real
  file it passes. The lane itself runs only `$PY -m pytest
  backend/tests/unit/test_pytest_config_consistency.py -n 0`, `python3 scripts/audit-tests.py
  backend/tests` and `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** the marker is in `scripts/guards/tiers.toml` (tier `e2e`; the coordinator adds the
  line when TST-7 and TST-9 have both merged); the phase-exit table of plan 15 names it.
- **Done:** `scripts/e2e/run-e2e.sh --fresh <name> -m golden_path` proves every path of R18
  that no other default test proves.

## Depends on

Nothing. TST-1, TST-7 and TST-9 run in phase 0. TST-9 follows RED-1's map.
