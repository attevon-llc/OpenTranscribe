---
title: "Ratchet guards and static checks"
description: "The Python and frontend ratchet guards, how to run every fast guard at once, and the Redis settings of the integration gate."
---

Part of [Testing](./testing.md). Before and after screenshots of a styling change: [Styling A/B screenshots](./styling-ab.md).

## Python ratchet guards

The guards in `scripts/guards/` count one class of problem and compare it with a committed file.
Debt lives in `scripts/guards/baselines/<guard>.txt` and only shrinks (`--tighten` lowers it;
never raise a value). What is legitimate forever lives in `scripts/guards/allowlists/<guard>.txt`
(same `key<TAB>value<TAB>reason` format): the reason must be a real sentence that starts with a
class tag (`applied-history`, `stub-gap <upstream issue URL>`, `extension-seam`,
`test-observation`, `bootstrap-before-settings`, `single-file-installer`, `intentional-parallel`),
a stale entry fails, and `--tighten` never edits an allowlist.

- **Broad except** is keyed `path::qualname#n` (one entry per handler), so fixing one swallow and
  adding another in the same file cannot cancel out.
- **`type: ignore`**: `check_suppressions.py` counts reasoned ignores per `path::code`
  (`baselines/type_ignore.txt`), and `check_hidden_mypy.py` (push stage, whole-tree, about three
  minutes) strips every ignore from a temporary copy of `backend/`, runs the pinned mypy and
  ratchets the errors they hide (`baselines/hidden_mypy.txt`). One ignore can hide many errors.
- **Declared vs imported dependencies**: the `guard-deptry` hook (push stage) runs
  `deptry app alembic --config deptry.toml` from `backend/` and fails on an unused, missing,
  transitive or dev-only Python dependency, comparing the imports under `backend/app` and
  `backend/alembic` with `backend/requirements.txt`. It is not a
  ratchet: there is no baseline, and every ignore and package-to-module mapping in
  `backend/deptry.toml` carries its reason.
- **Living-doc references**: `check_doc_references.py` (`guard-doc-references`) fails when a
  `CLAUDE.md`, a page under `docs-site/docs/`, a `README*` or a `docs/*.md` names a repo path or
  dotted module path that no longer exists. An intentional mention of a removed path goes in
  `scripts/guards/allowlists/doc_references.txt` with a reason. Rename a file and this hook names
  every doc that still points at the old path.
- **`scripts/` tooling** (guards, lib, audit_tests) is type-checked by `check_scripts_mypy.py`
  against `baselines/scripts_mypy.txt`.
- The mypy plugin `pydantic.mypy` is enabled in the root config.
- **Unused global CSS**: `check_unused_css.py` (push stage, about 2 s) fails on a class defined in
  `frontend/src/styles/*.css` or a component `:global(...)` selector that no non-test frontend
  source names. svelte-check only reports unused *scoped* selectors. Classes a dependency renders
  (highlight.js, the date picker, the range slider) are `third-party-dom` allowlist entries.

### SQL layer (ratchet: `scripts/guards/check_sql_layer.py`)

The **repository layer** is `app/db/**`, every `*_queries.py`, `*_query.py`, `queries.py` and
`repository.py` module, and every `repository/` package. `app/models/**` is exempt
from the `text` rule only (`server_default=text(...)`, `postgresql_where=text(...)`).

Outside the layer the guard counts, per file and rule (`path (rule)` in
`scripts/guards/baselines/sql_layer.txt`):

- `orm_query`: `.query(` and `session.get(Model, pk)`;
- `core_builder`: `sqlalchemy.select/insert/update/delete`;
- `text`: `sqlalchemy.text` and `.exec_driver_sql(`;
- `execute`: `.execute/.scalars/.scalar/.stream(arg)`, legal when the argument is a call into a
  repository module (`db.execute(user_queries.find(db))`).

Everywhere, including inside the layer: `connection` (`create_engine`, driver `connect`,
`.driver_connection` outside `db/base.py`, `migration_connection.py`, `migrations.py`,
`probe_engine.py`) and `offset` (`.offset(n)` or `OFFSET :x` in a string; `OFFSET 0` is the planner
fence and is fine). Page by keyset, never OFFSET.

The baseline only shrinks. A site leaves it by moving the statement into a layer module and calling
it; renaming a file to `*_queries.py` without moving its SQL does not count as a fix. After
moving sites run `python3 scripts/guards/check_sql_layer.py --tighten` and commit the baseline.
Never add a line to hide a new site. Handlers in `app/api` are held to the same rule.

### Query bounds (ratchet: `scripts/guards/check_query_bounds.py`)

Counted per file and rule in `scripts/guards/baselines/query_bounds.txt`, anywhere under `app/`
(`app/scripts` excluded; `query_in_loop` is not read in `app/tasks`, `app/db`, `app/startup`):

- `unordered_page`: `.limit(`, `.offset(` or `.fetch(` on a statement whose ORDER BY has no unique key
  (`id`, `uuid`, a `Keyset.order_by()` splat) last. Without it PostgreSQL may return tied rows in a
  different order per run, so a page repeats or loses rows. Probes (`select(1)`, `.exists()`) are exempt.
- `unbounded_read`: `.all()` of a statement with no WHERE, LIMIT or `yield_per`.
- `query_in_loop`: a session call or a repository call handed the session, inside a `for` body or a
  comprehension. Fetch once (`IN`, `ANY`, `selectinload`, one aggregate).

`check_query_bounds.py --sites` lists each finding as `path:line (rule)`. The baseline only shrinks
(`--tighten`); never add a line to hide a new site. It reads one statement through the variables of
its function, but not one built in another function: a filtered `.all()` over a growing table is
still a review question (cap it, page it, or aggregate it).

### Running every fast guard at once

`scripts/dev/lane-check.sh` runs the fast whole-tree guards (the ratchets above, `guard-hidden-mypy`,
`guard-svelte-unused`, `guard-duplicates`, `i18n-parity`, `audit-tests` and the frontend
`test:audit`) in parallel and prints one `PASS`/`FAIL` line per guard, exiting 1 on any failure.
Each guard runs its pre-commit hook's own `entry`, read from `.pre-commit-config.yaml`, so the two
cannot drift; a renamed hook makes it exit 2. It is not pre-commit, so it never stashes the
working tree. `--only`, `--skip` and `--list` select guards.
It runs no build, no `bandit -r` and no test suite: it is the pre-report check, not the gate.

### Redis in the integration gate

`scripts/test/run-integration-tests.sh` resolves the live stack's Redis host port and password from the
stack's own containers and hands `REDIS_HOST`, `REDIS_PORT` and `REDIS_PASSWORD` to the
integration, GPU and e2e-smoke phases. A variable you exported yourself wins, and only the missing
ones are filled in, so a shell that exported just `REDIS_PORT` for a `--fresh` stack still gets the
password. The unit and FIPS phases run with every `REDIS_*` variable and `CELERY_BROKER_URL`
unset, even if your shell exported them: with them set, about ten memory-path unit tests switch to
the Redis path and fail. A bare `pytest tests/integration` outside the gate still needs the three
variables set by hand.

## Frontend static checks

Run in `frontend/`. Each one fails the gate; none of them is report-only.

| Command | What it checks | Where it runs |
|---|---|---|
| `npm run lint` | ESLint, untyped (`eslint.config.js`) | commit stage (`frontend-check`); at push stage and in CI the same lint runs once inside `guard-eslint-ratchet` |
| `npm run lint:types` | type-aware typescript-eslint: unhandled promises, async callbacks in void slots, non-exhaustive switches (`eslint.typed.config.js`) | push stage (`eslint-typed`), CI |
| `npm run lint:css` | Stylelint over `src/**/*.css` and Svelte `<style>` blocks, ratcheted per file (`scripts/guards/baselines/stylelint.txt`) | commit stage on staged files, push stage whole tree, CI |
| `npm run check` | svelte-check (types) | commit stage, CI |
| `npm run test:coverage` | vitest plus the coverage floors in `vitest.config.ts` | push stage (`frontend-build`), CI's pre-push leg; the commit stage runs `vitest related` |
| `python3 scripts/guards/check_nuia_ratchet.py` | `noUncheckedIndexedAccess` (`frontend/tsconfig.ratchets.json`, one svelte-check run shared with `guard-svelte-unused`): array and record lookups must handle the missing case; production code at zero, test files baselined per file (`scripts/guards/baselines/nuia.txt`) | push stage (`guard-nuia`), CI |
| `python3 scripts/guards/check_knip.py` | knip (dead files, exports, dependencies) and madge (import cycles), ratcheted | push stage (`guard-knip`), CI |

Two frontend conventions are enforced by tests rather than by a linter:

- **No interactive control inside another one.** `components/nestedInteractive.convention.test.ts`
  walks the compiled AST of every component and fails when an element whose role presents its
  children as flat text (`button`, `link`, `tab`, `checkbox`, `switch`, `radio`, `option`, the
  `menuitem` roles) contains a focusable control (axe rule `nested-interactive`). The fix is the
  stretched-link pattern: the card is a plain element, its real `<button>` has an `::after` that
  covers the card, and the inner controls sit above it. A component that renders a button
  internally is not resolved by the walk; the e2e axe scan (`backend/tests/e2e/test_a11y.py`,
  accepted findings in `backend/tests/e2e/a11y-allowlist.txt`) catches that case.
- **Colours come from role tokens.** `check_style_literals.py` (`guard-style-literals`) ratchets
  colour and length literals that belong in design tokens, per file against
  `scripts/guards/baselines/style_literals.txt`; the token roles (text, surface, status, focus
  ring, highlight, media scrim, on-solid wash) are listed in `frontend/src/styles/CLAUDE.md`.
  Field borders use `--control-border` and focus rings `--focus-ring-color`, so both meet 3:1
  against their surface in each theme.

The typed lint is split from `npm run lint` because building the TypeScript program takes
minutes; editors and the commit stage keep the fast config. The coverage floors only go up:
raise them when coverage rises, with `FLOOR_TABLE` in `backend/tests/unit/tooling/test_frontend_coverage_gate.py`.
