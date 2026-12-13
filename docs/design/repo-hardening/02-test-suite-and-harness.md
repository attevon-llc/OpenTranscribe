# 02 Test suite and harness

## Goal
A suite that is smaller, faster and trusted: every test can fail for a real reason, and the
harness never fails a run for its own reasons.

## Evidence
- About 892K lines of tests against 372K lines of app code. Both are raw line counts that include
  fixtures and generated files. The tests for code removed by the rewrites (the Python ML pipeline,
  `OFFSET` paging, old response shapes) need checking.
- A full wave takes about 2-3 hours.
- The Dec-13 wave lost time to the harness rather than to product bugs:
  - the host-churn guard fired on other projects' containers;
  - the LDAP fixture seeding got a 400 error;
  - a stopped mock-ASR container broke the next start;
  - the throwaway DB with `-n 4` and many files reported "no tests ran";
  - a seed-cache module was imported under two names.
- Pytest collection dominates the backend run (#778).

## Scope
The backend (pytest), the frontend (vitest), e2e (Playwright), the engine (cargo), the gate
scripts (`run-dev-tests.sh`, `run-integration-tests.sh`, `run-e2e.sh`, throwaway DB), and the mutation ratchet.

## Approach
1. **Measure.**
   - Per-file runtime from JUnit, using `scripts/analyze-test-timing.py`.
   - Per-test coverage contexts (`coverage --contexts`) to find tests that cover nothing unique.
   - The `audit-tests.py` findings.
2. **Delete** tests for code that no longer exists, and duplicates proven by coverage contexts.
   Each deletion lists what still covers that behaviour.
3. **Merge** near-identical tests into parametrized ones, following pytest's documented parametrize and fixture patterns.
4. **Harness reliability.**
   - One fix per failure mode above, each with a self-test.
   - The gate must tell "the product failed" apart from "the harness failed" and report them separately.
5. **Speed.**
   - Address collection cost (#778).
   - xdist grouping.
   - Testcontainers or the template DB everywhere.
   - Tiers: commit, push, wave.
6. **Guard:** the test-to-code ratio and the wave wall time are tracked per wave, and a regression is flagged.

## Lanes
- TST-1: measure and write the deletion list (read-only).
- TST-2: harness failure modes.
- TST-3/4: deletions and merges, split by directory.
- TST-5: speed.

## Done when
- The wave wall time is measurably lower, with the same or better mutation scores.
- No harness-caused red in two waves running.
- The coverage floor holds.

## Depends on
Nothing. It goes first because every later plan leans on it.
