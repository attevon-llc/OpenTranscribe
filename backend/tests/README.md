# Backend Tests

The pytest suite for the OpenTranscribe backend; `e2e/` holds the Playwright browser tests.
[`CLAUDE.md`](CLAUDE.md) in this directory has the rules, markers, gates and traps. The
[testing guide](../../docs-site/docs/developer-guide/testing.md) is the long-form reference.

## Quick start

Run `pytest` from `backend/` so `pyproject.toml` is the rootdir config. The dev stack
(`./opentr.sh start dev`) supplies Postgres and the services some tests use.

```bash
cd backend
source venv/bin/activate
pytest                                           # fast suite (integration and gpu deselected)
../scripts/test/run-backend-tests.sh             # full suite, captured once
../scripts/test/run-backend-tests.sh --summary   # re-report the last run; runs no tests
```

From a worktree without the stack, `../scripts/test/run-backend-tests.sh --throwaway-db <args>`
starts a throwaway Postgres.

## Gates

| Command | Purpose |
|---|---|
| `./scripts/test/run-integration-tests.sh` | The pre-merge gate against the live stack |
| `./scripts/test/run-dev-tests.sh --full` | Quick branch check: backend, e2e, frontend |
| `./scripts/test/e2e/run-e2e.sh` | The Playwright suite (see [`e2e/README.md`](e2e/README.md)) |

## Layout

`unit/` (the bulk, including guard tests), `api/`, `services/`, `integration/` (live stack or
GPU), `eval/` ([`eval/CLAUDE.md`](eval/CLAUDE.md)), `e2e/`, and `fixtures/` (shared golden data).
The `pyproject.toml` markers list is authoritative.
