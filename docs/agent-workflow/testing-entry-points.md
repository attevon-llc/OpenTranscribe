# Testing entry points

Moved intact from the root `CLAUDE.md`. The headline commands stay there.

## Local-first testing

**Local-first.** GitHub Actions runs the unit/API suite (`backend-tests` job, fresh Postgres + `backend/requirements.txt` plus `backend/requirements-test.txt`) and vitest as a safety net; the COMPLETE suite needs the live stack and runs locally:

```bash
./scripts/test/run-integration-tests.sh        # THE pre-merge gate: unit/API suite, the
                                          # security suites re-run under FIPS_MODE=true,
                                          # integration + gpu marked tests, schema drift
                                          # flags: --coverage --e2e-smoke --cleanup (+ more: see its header)
```

**Testing from a git worktree without the dev stack:** `scripts/test/run-backend-tests.sh --throwaway-db <pytest args>` starts a throwaway Postgres on a free port, migrates it with that worktree's own alembic, and removes it on every exit (`backend/tests/notes/db-tests-without-stack.md`).

For a quick "does my current branch work" check during normal development — backend gate + e2e
+ frontend check, chained, one consolidated report — use `./scripts/test/run-dev-tests.sh --full`
(or `--fast` for a smoke-e2e variant, `--backend-only`/`--e2e-only`/`--frontend-only` for a
single phase; mode flags compose). It auto-starts/stops whatever auth/LLM test overlays the
requested phase needs (mock-LLM, Keycloak, LDAP) and reconciles the DB config it flips back on
exit — `--all-overlays`/`--with-gpu-scale`/`--no-overlays`/`--list-overlays`/`--dry-run` control
this; see `scripts/notes/dev-test-gate.md` for the full flag table. This is **not** the same job as
`scripts/test/test-matrix.sh` (the exhaustive deployment-mode rehearsal across
dev/prod/lite/PKI/GPU-scale/fresh-install/upgrade, run before cutting a release, not during
ordinary development).

MinIO/OpenSearch-backed tests **auto-enable** when the dev stack is reachable (conftest TCP-probes localhost:5178/5180) and skip otherwise. Backend coverage is **ENFORCED, not report-only**: `backend/pyproject.toml`'s `fail_under = 86` is a hard pytest-cov gate — a run below the floor exits non-zero. It is a **ratchet floor** set just below the measured value, so it fails on a *regression*, not on failing to improve. Raise it when coverage rises; never lower it to make a run pass. Frontend coverage (`npm run test:coverage`) genuinely is report-only.

## Four tools that keep the suite honest (issue #431)

A test that cannot fail is worse than no test. `python3 scripts/guards/audit-tests.py backend/tests` (21 AST detectors, exits 1 on new offenders), `cd frontend && npm run test:audit`, `python3 scripts/test/analyze-test-timing.py <junit.xml>`, and the opt-in `./scripts/test/run-mutation-tests.sh --module <m>`. Allowlists are keyed `<file>::<test>::<category>` with a written reason; never loosen a test to kill a mutant. Detail and the measured lessons: `scripts/guards/audit_tests/CLAUDE.md` (root text moved intact to its end).

## The test and release pipeline

`scripts/pipeline/ot-pipeline` runs the test-matrix legs and the release stages as one DAG with
CPU tracks, GPU slots, exclusive resources and the host-coordination gates, and writes a
per-leg `timeline.tsv`. `check` is advisory on any tree; `prep --expect-head <sha>` is the
entry for the merged-tree test (it runs the smokes 2b, 2c, 2d and 2e on their own fresh stacks); `round <version> --expect-head <sha>` adds the release checks and stops
before `tag`. `plan <mode>` prints the predicted timeline and `--dry-run` the commands. `prep` and
`round` own the checkout: do not commit in it while they run. Guide:
`docs-site/docs/developer-guide/test-pipeline.md`.
