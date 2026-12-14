# 02 Test suite and harness

- Status: planned
- Requirements: R11, R12 ([list](00-requirements.md))
- Depends on: none
- Lanes: TST-1, TST-2, TST-3, TST-4, TST-5, TST-6

Issue #1398. No structural decision of its own; every other plan leans on it.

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
| Full wave | about 2-3 hours (backend 65 min, e2e 26 min, plus engine and pre-commit tiers) |
| CI workflows | 13 |

Harness failures seen in one recent wave, none a product bug: a host-churn guard firing on other
projects' containers; an LDAP fixture seed answering 400; a stopped mock-ASR container breaking
the next start; the throwaway database with `-n 4` reporting "no tests ran"; a seed-cache module
imported under two names. Collection time dominates the backend run (#778).

## Lanes

### TST-1 Measure (Opus, high, read-only; phase 0; R11)

- **Owns:** `inventory/tests.md`.
- **Steps:**
  1. Per-file runtime from the last wave's JUnit files (`scripts/analyze-test-timing.py`).
  2. From one coverage run with contexts (the coordinator supplies it from W0): tests whose
     covered lines are a subset of another test's.
  3. The 31 files naming the removed engine: test of deleted code, or a test that only mentions
     the name.
  4. The `audit-tests` allowlist and the mutation baselines: entries that can now be removed.
  5. Collection time by directory (`pytest --collect-only -q` with durations).
- **Done:** a deletion list and a merge list, each row naming what still covers the behaviour.

### TST-2 Harness reliability (Sonnet, medium; phase 0; R11)

- **Owns:** `scripts/lib/host-churn-guard.sh`, `scripts/lib/host_churn.py`, the LDAP and mock-ASR
  fixtures, `scripts/lib/throwaway-pg.sh`, the seed-cache module; their tests.
- **Steps:** one fix per failure mode above, each with a self-test that fails first. Then make
  the gate report "product failed" and "harness failed" as separate exit codes and report lines.
- **Checks:** the self-tests; `shellcheck`; `lane-check`.
- **Guard:** the self-tests run in the unit suite.
- **Done:** two waves in a row with no harness-caused red.

### TST-3 Delete tests of deleted code (Sonnet, medium; phase 3; R2)

- **Owns:** the files on TST-1's deletion list (under `backend/tests/`).
- **Steps:** delete in groups by directory; each commit message lists what still covers the
  behaviour. Never weaken an assertion to keep a test.
- **Checks:** `audit-tests`; the unit suite for the touched directories; sorted test ids before
  and after, with the difference equal to the list.
- **Guard:** the coverage floor (a hard gate) and the mutation ratchet.
- **Done:** the list is empty; the floor holds in the wave.

### TST-4 Merge near-identical tests (Sonnet, medium; phase 3; R2)

- **Owns:** the files on TST-1's merge list. Disjoint from TST-3 by construction of the lists.
- **Steps:** merge into parametrised tests and shared fixtures, following the pytest docs on
  `parametrize` and fixtures. Keep every case id.
- **Checks:** case count equal before and after; `guard-duplicates`.
- **Guard:** the duplicates baseline for `backend/tests` shrinks (`--tighten`).
- **Done:** the `backend/tests` entries in the duplicates baseline are at most half of 134.

### TST-5 Speed (Sonnet, medium; phase 3, after TST-3 and TST-4; R11, R12)

- **Owns:** `backend/tests/conftest.py` and collection plumbing, `scripts/run-backend-tests.sh`,
  shard configuration.
- **Steps:** cut collection cost (#778) using TST-1's numbers; group by fixture scope for xdist;
  use the template database everywhere a throwaway database is made.
- **Checks:** `check_shard_coverage.py` (every test runs exactly once); timing before and after.
- **Guard:** the wave records wall time per tier; a rise of more than 10% is flagged.
- **Done:** backend tier wall time is at least 25% lower with equal test ids.

### TST-6 Pipeline review (Opus, high; after phase 2 and at the end; R12)

- **Owns:** `inventory/pipeline-review.md`.
- **Steps:** read the pre-commit config, the 13 workflows and the gate scripts as one pipeline.
  For each step ask: what does it prove that no other step proves, and does it reuse images and
  stacks already built? List duplicate runs, rebuilds, repeated stack-ups and waits.
- **Done:** each finding is a row for one lane, or a recorded "keep, because".

## Depends on

Nothing. TST-1 and TST-2 run in phase 0.
