---
---

# Contributing

:::note Outside code contributions are not accepted for now
OpenTranscribe is not accepting outside code contributions at this time. Issues and pull requests
are still welcome as bug reports and suggestions, and we read all of them, but the maintainer
implements accepted changes personally. We plan to open contributions later, with a contributor
agreement; this page will be updated when that happens. Thank you for your interest and your
understanding.
:::

The steps below describe the development workflow for reference only.

## Getting Started

1. Fork the repository
2. Clone your fork
3. Create a feature branch
4. Make your changes
5. Test thoroughly
6. Submit a pull request

## Development Setup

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
- Keep files under 200-300 lines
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

## Pre-Commit Hook Pipeline

OpenTranscribe enforces code quality through a multi-tool pre-commit pipeline. Each check exists for a specific reason:

| Hook (id) | Language | Purpose |
|------|----------|---------|
| **ruff**, **ruff-format** | Python | Catches common bugs, enforces consistent formatting. Replaces flake8, isort, and black with a single fast tool. |
| **mypy** | Python | Static type checking prevents runtime type errors in API contracts and database operations. |
| **bandit** | Python | Security-focused static analysis detects hardcoded secrets, SQL injection patterns, and unsafe function usage. The commit stage checks the staged files; the push stage scans all of `backend/`. |
| **import-linter** | Python | Enforces the import contract that `app` must not import cloud code. |
| **audit-tests**, **audit-session-lifetime**, **audit-error-disclosure** (each with a `-selftest`) | Python | Whole-tree auditors for tests that cannot fail, DB sessions held across slow work, and raw failure text on the wire. |
| **frontend-check** | TypeScript/Svelte | Commit stage: eslint, i18n key parity, svelte-check (`--threshold warning`), vitest and the frontend test auditor. |
| **frontend-build** | Frontend | Push stage: the same checks plus the production `vite build`. Catches import errors and build-time failures that would not surface during development. |
| **docs-build** | Docs | Push stage: `docusaurus build` of `docs-site/` (broken links and anchors fail it). |
| **eslint-typed** | Frontend | Push stage: type-aware typescript-eslint (unhandled promises, non-exhaustive switches). Split from the commit-stage eslint because building the TypeScript program takes minutes. |
| **guard-stylelint**, **guard-stylelint-staged**, **guard-unused-css**, **guard-nuia**, **guard-knip** | Frontend | Ratcheted Stylelint, unused global CSS classes, `noUncheckedIndexedAccess`, and dead files/exports/import cycles. See [Testing](./ratchet-guards.md#frontend-static-checks). |
| **guard-deptry**, **guard-doc-references** | Python, docs | Declared vs imported backend packages, and living docs that name a path that no longer exists. |
| **i18n-parity** | Frontend | Locale key parity, also on commits that touch only locale JSON. |
| **prettier** | Frontend | Consistent formatting for TypeScript, Svelte, CSS, and JSON files. |
| **shellcheck** | Bash | Validates shell scripts for common pitfalls (unquoted variables, missing error handling). |
| **hadolint** | Docker | Lints Dockerfiles for best practices, via its pinned Docker image (Docker must be available). |
| **gitleaks** | Any | Secret detection. |
| **version-consistency** | Release | `VERSION`, `pyproject.toml`, `package.json`, `package-lock.json`, the Alembic single head and blog slugs must agree. |
| **conventional-pre-commit** | Git | Commit-message stage: enforces conventional commits (`type(scope): summary`). |

The [Code Quality by Language](code-quality.md) page lists every language's formatter, linter, dead-code check and ratchet baseline (shell, Protobuf, Rust, Markdown and the Python docstring rules are covered there).

There are also housekeeping hooks (trailing whitespace, YAML/JSON/TOML validity, large files, merge
conflict markers, shebangs) and a few repository-specific guards; `.pre-commit-config.yaml` is the full inventory.

The frontend hooks only trigger when `.svelte`, `.ts`, `.js`, `.css`, or `.html` files under `frontend/src/` are staged. This avoids unnecessary build times when only backend files change. The hooks are split into two tiers: the commit stage is the fast edit loop, and the push stage carries the whole-tree jobs (`frontend-build`, `docs-build`, whole-tree bandit). CI runs both tiers, so run both before pushing (see below). Run `pre-commit install --install-hooks` once per checkout so the push and commit-message hooks are installed.

### Keeping the mypy hook honest

The mypy hook runs in an isolated environment, so a package that ships type information but is
missing from its `additional_dependencies` is treated as `Any` and the hook can pass code that
`backend/venv/bin/mypy` rejects. The hook is therefore tied to the backend requirements: its `rev`
and every dependency are exact pins equal to `backend/requirements*.txt`, so bump a package in the
requirements file and the hook in the same commit.
`backend/tests/unit/tooling/test_precommit_mypy_env_parity.py` names the package to fix, and CI runs
`scripts/guards/mypy-hook-negative-control.sh` to prove the hook still rejects mistyped code.

Run the full pipeline manually:

```bash
source backend/venv/bin/activate
scripts/dev/safe-precommit.sh run --all-files                      # commit-stage tier
scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push # push-stage tier (CI runs both)
```

## Testing Requirements

All contributions should include appropriate tests:

- **Backend changes**: Add unit tests in `backend/tests/`
- **Frontend changes**: Add E2E tests in `backend/tests/e2e/`
- **API changes**: Update API endpoint tests

### E2E Testing with Playwright

End-to-end tests use **pytest-playwright** to drive a real Chromium browser against the running development environment. This approach was chosen over mock-based testing because OpenTranscribe's authentication system (hybrid multi-method auth, MFA, session management) has complex interactions between frontend and backend that unit tests alone cannot validate.

Run the browser suite headless through the wrapper script, which is the supported entry point:

```bash
./scripts/test/e2e/run-e2e.sh        # quick subset: ./scripts/test/e2e/run-e2e-smoke.sh
```

Fixtures, markers and the `RUN_*` gates are described in the [Testing Guide](./testing.md). The
dev environment must be running (`./opentr.sh start dev`).

## Reporting Issues

Use GitHub Issues to report:
- Bugs
- Feature requests
- Documentation improvements

## Writing documentation

### Creating a New Page

1. Create a Markdown file in the matching directory under `docs/`.
2. Add frontmatter:

   ```markdown
   ---
   title: Page Title
   ---

   # Page Heading
   ```

3. **Add the page to `sidebars.ts`.** The sidebar is an explicit list, not generated from the
   file tree, so a page that is not listed there is not reachable from the navigation.
4. Run `npm run build` and fix any broken link or anchor it reports.

Describe the UI with its real labels from `frontend/src/lib/i18n/locales/en.json`, and make
claims about processing match the code, not intent.

### Markdown Features

Docusaurus admonitions, tabs and syntax-highlighted code blocks all work, as do Mermaid diagrams
(`markdown.mermaid` is enabled).

```markdown
:::tip Pro Tip
This is a helpful tip!
:::

:::warning
Be careful with this!
:::
```

**Comments and blog truncation: MDX form only.** Every `.md` file here is
compiled as MDX, which parses `{ ... }` as a JavaScript expression and rejects HTML comments.
Use the MDX forms:

```markdown
{/* an ordinary comment */}

{/* truncate */}
```

The CommonMark spellings (`<!-- comment -->`, `<!-- truncate -->`) fail the build. Custom heading
IDs are not used: link to the generated slug (see `docs-site/CLAUDE.md`).

Files whose name starts with `_` are partials, never routed; import them as MDX components.

### Adding Images

Put images under `static/img/` (screenshots under `static/img/screenshots/<area>/`) and
reference them with an absolute path:

```markdown
![Alt text](/img/screenshots/gallery/example.png)
```

### Blog Posts

Posts live in `blog/` as `YYYY-MM-DD-slug.md`:

```markdown
---
slug: v0.6.0-release
title: "Post title"
authors: [opentranscribe]
tags: [release, features]
---

Summary shown on the blog index.

{/* truncate */}

The rest of the post.
```

- `slug` must be unique across the blog.
- `authors` must be keys from `blog/authors.yml` (currently `opentranscribe` and `davidamacey`).
- Take `tags` from `blog/tags.yml`; add a tag there before using a new one.
- `draft: true` keeps a post out of the production build (it still shows in `npm start`). Remove
  it, and rename the file to the publication date, when the release goes out.

## Next Steps

- [Architecture](./architecture.md)
- [Testing Guide](./testing.md)
- [GitHub Repository](https://github.com/attevon-llc/OpenTranscribe)

## Docs site DNS records

After setup, your DNS should look like this:

```text
Domain: opentranscribe.io (Squarespace)
├── @ (root)          → Squarespace (A records)
├── www               → Squarespace (CNAME)
└── docs              → GitHub Pages (CNAME to davidamacey.github.io)
```

**Main site:** https://opentranscribe.io → Squarespace
**Documentation:** https://docs.opentranscribe.io → GitHub Pages
