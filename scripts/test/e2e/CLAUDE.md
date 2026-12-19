# scripts/test/e2e — the E2E runners

Moved intact from `scripts/CLAUDE.md`. Fixtures, markers and `RUN_*` gates: `backend/tests/CLAUDE.md`.

- **E2E** — `scripts/test/e2e/run-e2e.sh`: two phases, non-visual in parallel (`E2E_WORKERS`, default 3) then
  `-m visual` serially. `scripts/test/e2e/run-e2e-smoke.sh` is a 5-file subset of it.
  **pytest exit 5 = "no tests collected" is not a failure for a marker-filtered phase.**
  `resolve_phase()` forgives 5, and *only* 5, and *only* for a caller-selected file subset:
  none of the smoke script's files holds a `visual` test, so phase 2 collected nothing,
  exited 5, and `run-e2e-smoke.sh` **always exited non-zero** — unnoticed because the gate's
  `--e2e-smoke` calls pytest directly instead of going through here. Exit 1/2/3/4 still
  propagate, so a real phase-2 failure fails the run; and on the WHOLE tree 0 collected still
  FAILS, because there it means the `visual` marker itself selects nothing (a renamed marker
  would otherwise delete the entire screenshot suite from the gate in silence).

- The v0.6.0 browser journeys (#1282) run inside the full suite, which the release `test` stage runs on its
  fresh stack. `backend/tests/unit/tooling/test_release_e2e_selection.py` lists them and fails if one is
  missing or carries a marker every `run-e2e.sh` phase deselects; add a new journey there.
- `scripts/test/e2e/run-e2e-first-run.sh` — the first-run wizard terms step (#1366, marker `first_run`). It consumes the
  wizard's one-time state, so it runs FIRST on a throwaway `--fresh` stack and `run-e2e.sh` excludes the marker.
  `scripts/release/60-test.sh` runs it (criterion `first-run-wizard-e2e`): it sets
  `FRESH_STACK_DEFER_FIRST_RUN=1` so `scripts/release/fresh-stack-lib.sh` leaves the wizard pending, runs this script,
  then completes the wizard for the gates that follow.

## styling-ab.sh and dependency changes

`styling-ab.sh` compares a BEFORE and an AFTER frontend tree. Each tree whose `package-lock.json` is byte-identical to the checkout's symlinks the checkout's `node_modules` (fast path). A tree whose lock differs (any merge that bumps or adds a package) gets its own `npm ci` from its own lockfile, logged to `<run dir>/npm-ci-<tree>.log`, and the script prints which tree got it and why. The decision lives in `styling-ab-deps.sh`; `backend/tests/unit/tooling/test_styling_ab_node_modules_provisioning.py` covers it with a stub `npm`. Do not hand-patch the script to skip the lock check.
