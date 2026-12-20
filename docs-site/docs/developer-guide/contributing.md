---
title: Contributing
description: The development workflow, code conventions, the pre-commit pipeline and how to write documentation and blog posts for OpenTranscribe.
---

:::note Outside code contributions are not accepted for now
OpenTranscribe is not accepting outside code contributions at this time. Issues and pull requests
are still welcome as bug reports and suggestions, and we read all of them, but the maintainer
implements accepted changes personally. We plan to open contributions later, with a contributor
agreement; this page will be updated when that happens. Thank you for your interest and your
understanding.
:::

The steps below describe the development workflow for reference only.

## Getting Started

Fork and clone the repository, create a feature branch, make focused commits with tests, and open a pull request
against the branch's upstream.

## Host prerequisites

| Tool | Needed for | Version comes from |
|---|---|---|
| Docker with Compose 2.24.0 or newer | every stack | `OT_COMPOSE_MIN_VERSION` in `opentranscribe.sh` |
| NVIDIA Container Toolkit | GPU work | the toolkit's own install guide |
| Python 3.13 or 3.12 | `backend/venv` (hooks, mypy, pytest outside Docker) | `backend/requirements-dev.txt` |
| Node | frontend and docs site | `frontend/.nvmrc` |
| Rust (rustup installs it) | `engine/` | `engine/rust-toolchain.toml` |
| `cargo-nextest` | engine tests | the header of `scripts/engine/engine-cargo-hook.sh` |
| pre-commit | every commit | `backend/venv/bin/pre-commit install --install-hooks`, once per checkout |
| k3d | the chart install tests | its release page |
| shellcheck, helm, kubeconform | shell and chart hooks | pinned hook environments or images, nothing to install |

## Development setup

```bash
git clone https://github.com/YOUR_USERNAME/OpenTranscribe.git
cd OpenTranscribe
./opentr.sh start dev
```

## Code Guidelines

- Follow existing code style and patterns
- Add tests for new features (see [Testing Guide](./testing.md))
- Update documentation
- Keep commits focused
- Keep code files under about 300 lines
- Use Google-style docstrings for Python code
- Ensure light/dark mode compliance for frontend changes

### Backend Module Conventions

When adding new backend code, follow these module patterns:

- **Enums**: Add to `app/core/enums.py` (centralized, avoids circular imports)
- **Exceptions**: Add to `app/core/exceptions.py` (inherit from `OpenTranscribeError`)
- **Redis access**: Use `from app.core.redis import get_redis` (shared singleton)
- **Notifications**: Use `app/services/notifications/notification_service.py` for WebSocket notifications
- **Service interfaces**: When a module needs a narrow seam for testing, define a small `Protocol` next to its consumer (for example `SearchClient` in `app/services/chat/aggregation_queries.py`)
- **Progress tracking**: Use `app/services/jobs/progress_tracker.py` (EWMA-based ETA)
- **Transcript formatting**: Use `app/services/transcripts/transcript_builders.py`

### Frontend Component Conventions

- Shared UI components go in `src/components/ui/` (BaseModal, Button, FormField, Toggle, Banner, Badge, EmptyState, Spinner, ProgressBar, LiveProgressCard, SkeletonLoader; the catalog is `frontend/src/components/ui/CLAUDE.md`)
- Buttons are the global `.btn` classes (`btn-primary`, `btn-sm`, `btn-ghost`, `btn-icon-only`, ...), not per-component button CSS; form fields go through `ui/FormField`, switches through `ui/Toggle`, confirm dialogs through `createConfirmDialog`
- Use the shared components instead of creating ad-hoc implementations
- Component IDs are centralized in `src/lib/utils/ids.ts`

### Database Changes

All schema changes must use Alembic migrations:

1. Create migration in `backend/alembic/versions/`
2. Use idempotent SQL (`IF NOT EXISTS`) for safety
3. Update SQLAlchemy models in `backend/app/models/`
4. Add a detection guard for the new revision in `_detect_schema_version()`'s ladder (`backend/app/db/schema_detect/`)
5. Test the full chain from scratch on a throwaway stack (`./opentr.sh start dev --fresh <name>`) and
   a rebuild-and-restart over an existing database. Avoid `./opentr.sh reset dev` unless you intend to delete
   the dev data.

The database is bootstrapped entirely through Alembic migrations; there is no SQL bootstrap
file. Details: `backend/app/db/CLAUDE.md` and `backend/alembic/CLAUDE.md`.

## Pre-commit hook pipeline

Every commit must pass the hooks in `.pre-commit-config.yaml`, which is the full inventory; CI runs the same hooks.
They are grouped by what they protect:

- **Python**: `ruff` and `ruff-format` (lint and format), `mypy` (types), `bandit` (security: staged files at commit,
  all of `backend/` at push), `import-linter` (the import contract: `app` must not import cloud code), `guard-deptry`
  (declared against imported packages), and the whole-tree auditors `audit-tests`, `audit-session-lifetime` and
  `audit-error-disclosure`.
- **Frontend**: `frontend-check` (eslint, svelte-check, vitest, the test auditor) at commit; `frontend-build` (the same
  plus the production `vite build`) and `eslint-typed` at push; the `guard-stylelint*`, `guard-unused-css`,
  `guard-nuia` and `guard-knip` ratchets ([Ratchet guards](./ratchet-guards.md#frontend-static-checks)); `i18n-parity`
  (locale key parity, also for commits that touch only locale JSON); `prettier`.
- **Docs and repository**: `docs-build` at push (`docusaurus build`; broken links and anchors fail it),
  `guard-doc-references` (living docs that name a path that no longer exists), `version-consistency` (`VERSION`,
  `pyproject.toml`, `package.json`, `package-lock.json`, the Alembic single head and blog slugs agree), `gitleaks`,
  `shellcheck`, `shfmt`, `hadolint` (through its pinned image, so Docker must be available) and the commit-message
  check `conventional-pre-commit` (`type(scope): summary`).

[Code Quality by Language](code-quality.md) lists each language's formatter, linter, dead-code check and ratchet
baseline. Frontend hooks run only when frontend files are staged. The gate has two tiers: commit is the fast edit loop,
push carries the whole-tree jobs. CI runs both, so run both before pushing. Run
`pre-commit install --install-hooks` once per checkout (never from a git worktree: it rewrites the shared hooks).

### Keeping the mypy hook honest

The mypy hook runs in an isolated environment, so a package that ships type information but is
missing from its `additional_dependencies` is treated as `Any` and the hook can pass code that
`backend/venv/bin/mypy` rejects. The hook is therefore tied to the backend requirements: its `rev`
and every dependency are exact pins equal to `backend/requirements*.txt`, so bump a package in the
requirements file and the hook in the same commit.
`backend/tests/unit/tooling/test_precommit_mypy_env_parity.py` names the package to fix, and CI runs
`scripts/guards/mypy-hook-negative-control.sh` to prove the hook still rejects mistyped code.

Run the full pipeline manually, through the concurrency-guarded wrapper (never bare `pre-commit`):

```bash
scripts/dev/safe-precommit.sh run --all-files                      # commit-stage tier
scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push # push-stage tier (CI runs both)
```

## Testing Requirements

All contributions should include appropriate tests:

- **Backend changes**: add unit tests under `backend/tests/unit/<domain>/`
- **Frontend changes**: Add E2E tests in `backend/tests/e2e/`
- **API changes**: Update API endpoint tests

### E2E Testing with Playwright

End-to-end tests use **pytest-playwright** to drive a real Chromium browser against the running development stack,
because the hybrid authentication, MFA and session interactions cannot be validated by unit tests alone. Run the
suite headless through the wrapper, the supported entry point:

```bash
./scripts/test/e2e/run-e2e.sh        # quick subset: ./scripts/test/e2e/run-e2e-smoke.sh
```

Fixtures, markers and the `RUN_*` gates: [Testing](./testing.md) and `backend/tests/e2e/CLAUDE.md`. The dev stack
must be running (`./opentr.sh start dev`).

## Writing documentation

See [Writing documentation](./writing-docs.md): pages, the sidebar, MDX rules, images and blog posts.

## Reporting Issues

Use GitHub Issues to report:
- Bugs
- Feature requests
- Documentation improvements

## Next Steps

- [Architecture](./architecture.md)
- [Testing Guide](./testing.md)
- [GitHub Repository](https://github.com/attevon-llc/OpenTranscribe)
