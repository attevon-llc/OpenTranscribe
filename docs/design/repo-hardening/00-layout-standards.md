# 00 Layout standards

Requirement R17: the backend, the frontend and `scripts/` each have a written layout standard,
a guard that enforces it, and a move ledger that covers the tree completely. This file is the
standard. Topic plans cite it as L1-L6. The root layout is D1 and the compose layout is D2, both
in the [structural decisions](00-structural-decisions.md).

Numbers were measured on 2026-12-17 at commit 874949b7d with `git ls-files`.

## Sources

| Guideline | Page | Used for |
|---|---|---|
| FastAPI, "Bigger Applications - Multiple Files" | <https://fastapi.tiangolo.com/tutorial/bigger-applications/> | Routers in their own package, one module per resource, shared dependencies in one place |
| PEP 8, "Package and Module Names" | <https://peps.python.org/pep-0008/#package-and-module-names> | `snake_case` module and package names |
| pytest, "Good Integration Practices" | <https://docs.pytest.org/en/stable/explanation/goodpractices.html> | Tests outside the application package, in a tree that mirrors it; the `importlib` import mode for same-named test files |
| SvelteKit, "Project structure" and "`$lib`" | <https://svelte.dev/docs/kit/project-structure>, <https://svelte.dev/docs/kit/$lib> | `src/routes` holds routes; reusable code lives under `src/lib`; files beside a route are route-private |
| Vitest, the `include` option | <https://vitest.dev/config/#include> | Test files sit beside the code they test (`*.test.ts`) |
| Google Shell Style Guide, "File Extensions" and "Source Filenames" | <https://google.github.io/styleguide/shellguide.html> | Libraries end in `.sh` and are not executable; one naming style per tree |
| Cargo, "Package Layout" | <https://doc.rust-lang.org/cargo/guide/project-layout.html> | The engine keeps Cargo's layout (plan 10, D7) |
| Celery, "Tasks: Names" | <https://docs.celeryq.dev/en/stable/userguide/tasks.html#names> | A task's default name is its module path, so a module move renames the task unless the name is explicit |

Departures are stated where they occur.

## L1 Backend (`backend/`)

**Measured.** `backend/app` has 20 top-level entries and 1,663 Python files. Files directly in a
layer folder (counting `__init__.py` and guides): `services` 291 (beside 24 packages),
`api/endpoints` 155 (beside 5 packages), `tasks` 90 (beside 2), `core` 93, `schemas` 73,
`utils` 58, `models` 56. Without `__init__.py`, `router.py` and guides, the flat modules are
`services` 289, `api/endpoints` 154 and `tasks` 88: 531 (`services` and `tasks` hold two guide
files each, `api/endpoints` one). The nine layer folders have no `__init__.py`; the 56
sub-packages have one, and a new domain folder gets an empty one. `backend/` has 24 top-level
entries.

**Layers.** The top level of `backend/app/` is a fixed list. A new entry needs a change to this
file.

| Folder | Holds | Shape |
|---|---|---|
| `api/` | Routers and request handling only | `api/endpoints/<domain>/`; one module per resource |
| `services/` | Business rules | `services/<domain>/` |
| `tasks/` | Celery tasks | `tasks/<domain>/` |
| `models/`, `schemas/` | Tables; wire shapes | Flat, one module per aggregate, named with the domain word |
| `db/` | Session, migration runner, shared repositories | Flat |
| `core/` | Settings, constants, Celery wiring | `core/constants/` (made by BE-3) and `core/settings/` (BE-6 moves the 11 `settings_*.py` modules into it) packages; the rest flat |
| `auth/`, `middleware/`, `engine_client/`, `internal_rpc/`, `startup/` | One mechanism each | As they are |
| `utils/` | Helpers that know no domain | Flat. A helper used by one domain lives in that domain |
| `scripts/` | Modules run as `python -m app.scripts.<name>` in the image | Flat |
| `legal/`, `privacy_templates/` | Shipped data files | As they are |
| `main.py`, `initial_data.py`, `README.md` | The app entry, first-run data, the guide | Files |
| `transcription/` | To be decided by BE-1: it predates the Rust engine | Keep as a domain or fold into `services/` |

**Rules.**

1. **Domain folders only** at the top of `services/`, `api/endpoints/` and `tasks/`. The only
   files allowed there are `__init__.py`, `router.py` (the route table) and a guide (`CLAUDE.md`
   or `README.md`). `tasks/` holds no `base.py`: shared task base classes live in
   `core/task_policy.py` (JOB-2). Today's 531
   flat modules are the starting baseline of the guard; it ends at zero.
2. **One domain vocabulary.** The domain names are one list, `inventory/domains.tsv`, written by
   BE-1 from the 24 existing `services/` packages and the imports of the flat modules. The same
   word names the folder in `api/endpoints/`, `services/`, `tasks/`, `backend/tests/unit/` and,
   where the concept exists there, `frontend/src/components/` and `frontend/src/lib/`. A domain
   with fewer than three modules joins the domain it depends on most.
3. **SQL lives in the repository layer** as `guard-sql-layer` defines it: `app/db/`, a
   `repository.py`, `queries.py` or `*_queries.py` module, or a `repository/` package inside the
   domain.
4. **Names.** Modules and packages are `snake_case` (PEP 8). A move never renames: the file keeps
   its base name, so every reference stays greppable. A rename is its own ledger row with a
   reason.
5. **A Celery task keeps its registered name when its module moves.** The default name is the
   module path, and queued messages, the route table and the beat schedule are keyed by it. Every
   task already has an explicit `name=` (143 of 143). BE-6 confirms it and adds a snapshot test
   of the registered task names, queues and schedule keys before any task module moves; the
   snapshot must be equal after each move. The `include=` list of `core/celery.py` moves with
   the modules.
6. **Dotted paths move with the file.** `apply-move-map.py` rewrites Python module paths as well
   as file paths: imports in every form (absolute, the parent form `from app.services import x`,
   relative imports whose depth changes), `mock.patch("app....")` and `setattr("app....")`
   targets, `caplog` logger names, `import-linter` contract entries, Celery `include` lists,
   `python -m` commands, and the path keys of baseline and allowlist files. A module that finds a file from its own
   location (`Path(__file__)`) has that path fixed in the commit that moves it
   ([L5](#l5-the-move-ledger-is-complete) item 3).
7. **`backend/` top level** is a fixed list: the app, `tests/`, `alembic/` and its config, the
   Dockerfiles and ignore file, the requirements files, `pyproject.toml`, `deptry.toml`,
   `openapi.json`, `scripts/` (only what the image runs, D4), `docker/`, `third_party/` and the
   two docs. `.test_durations` moves under `tests/`.

**Where a new file goes.**

| The file is | It goes in |
|---|---|
| An HTTP route | `app/api/endpoints/<domain>/<resource>.py` |
| A rule, a calculation, a call to another service | `app/services/<domain>/` |
| A SQL statement or query builder | The domain's repository module (rule 3) |
| Work that takes longer than a request | `app/tasks/<domain>/`, with an explicit task name |
| A table | `app/models/<aggregate>.py`, plus an Alembic revision |
| A request or response shape | `app/schemas/<aggregate>.py` |
| A setting | The settings class of its tier (D5) |
| A helper with no domain | `app/utils/` |
| A test | `backend/tests/unit/<domain>/` (L4) |

## L2 Frontend (`frontend/`)

**Measured.** `frontend/src` has 2,097 files, 919 of them tests beside their source. Flat files:
`components` 147 (beside 31 folders), `stores` 75 (no folders), `lib` 30 (beside 40 folders),
`src` 15. One component folder is kebab-case (`legal-hold`); the other 30 are camelCase.

| Folder | Holds | Shape |
|---|---|---|
| `src/routes/` | Pages: the `+page`, `+layout` and `+error` files, their tests, and parts used by that route only | SvelteKit's routing layout |
| `src/components/<domain>/` | Components shared by more than one route | `PascalCase.svelte`; folder names camelCase |
| `src/components/ui/` | Shared primitives of the design system | As it is |
| `src/lib/<domain>/` | Logic with no markup: API clients, pure helpers, services | `camelCase.ts` |
| `src/lib/api/` | Typed API clients; generated types under `generated/` | Generated files are never edited |
| `src/stores/<domain>/` | Svelte stores | `camelCase.ts` |
| `src/styles/` | Tokens and shared styles | As it is |
| `src/assets/`, `src/test-mocks/` | Static inputs; test doubles | As they are |

**Rules.**

1. **Domain folders only** at the top of `components/`, `stores/` and `lib/`. Allowed files
   there: an `index.ts` and a guide, plus Vitest's `__mocks__/` folder (a default mock loads
   only from beside the module it replaces). Today's 252 flat files are the starting baseline;
   it ends at zero.
2. **The top of `src/`** holds SvelteKit's own files (`app.html`, the `*.d.ts` files, the test
   set-up files) and folders. The build-check tests that sit there today move into one folder
   that FE-1 names.
3. **Imports use the `$lib`, `$components` and `$stores` aliases**, never `../../`.
4. **A test sits beside its source** as `<name>.test.ts`. It moves with the file in the same
   ledger row.
5. **One home for each helper.** Formatting, fetch wrapping, polling and dialog behaviour each
   have one module. A source-scan test with a negative control fails on a second copy (FE-9).
6. **`frontend/` top level** is a fixed list: the config files the tools find by path, the two
   Dockerfiles and the nginx files, `scripts/`, `src/`, `static/`, and the two docs.

**Where a new file goes.**

| The file is | It goes in |
|---|---|
| A page | `src/routes/<path>/+page.svelte` |
| A part of one page | Beside that page |
| A part shared by pages of one domain | `src/components/<domain>/` |
| A primitive (button, input, modal, table) | `src/components/ui/` |
| A call to the API | `src/lib/api/`, typed from the generated contract |
| Logic with no markup | `src/lib/<domain>/` |
| Shared state | `src/stores/<domain>/` |
| User-facing text | The 12 locale files |

**Hold.** Moving a file is not a change to a screen. FE-2 applies the moves now. Anything that
changes layout, navigation or wording waits for the owner's UX audit (plan 08).

## L3 `scripts/`

The folders are D4. This standard adds what D4 does not say.

**Measured.** 882 tracked files; 179 loose files and 37 directories at the top level. 229
multi-word shell file names: 218 kebab-case, 11 snake_case. 49 Python files have kebab-case
names.

1. **The top level holds directories, `README.md` and `CLAUDE.md` only** (D4).
2. **Names.** An executable entry point is kebab-case (`run-backend-tests.sh`,
   `dependency-audit.py`). A sourced shell library is kebab-case, ends in `.sh` and is not
   executable. An importable Python module or package is `snake_case`. *Departure:* the Google
   guide prefers underscores for shell file names; this repo keeps kebab-case because 218 of 229
   names and all three user-facing CLIs already use it, and the CLI names are a user contract
   (C1). The guard fails on a third style and on an importable module with a hyphen.
3. **Every script states its job.** A header comment, a `--help` that exits 0, and a row in the
   generated index in `scripts/README.md`. A script that gates anything has a test.
4. **A script with no caller is deleted, not moved** (D4). Callers are CI, a hook, another
   script, a doc or the manifest.
5. **Anything an install runs ships.** Every file the installed manager sources or runs is a row
   in `release-manifest.txt`; every file a container command, entry point or health check runs
   is copied into its image. Two tests check it (UPG-1, CTR-3).
6. **A script finds the repo root and its libraries from its own location, and a move changes
   that.** 81 of the 87 loose shell scripts and 50 of the 83 loose Python scripts do so today. The
   commit that moves a script fixes those lines and nothing else in it (L5 item 3). A shipped
   script that a docs page tells a user to run by path is a contract (C19).

## L4 Tests

**Measured.** `backend/tests/unit` holds 2,290 files in one folder: 2,251 tests, 35 helper
modules, `conftest.py`, `__init__.py` and 2 data files. `backend/tests` has 82 loose files at its
top. Frontend tests sit beside their source.

1. `backend/tests/unit/<domain>/` uses the domain list of L1. Tests of repo tooling (hooks, the
   CLIs, the release scripts) go in `backend/tests/unit/tooling/`. A helper module used by one
   domain sits in that domain's folder; one used by several sits in
   `backend/tests/unit/support/`. The top of `unit/` keeps `conftest.py`, `__init__.py` and a
   guide.
2. The other tiers keep their folders: `api/`, `integration/`, `e2e/`, `eval/`, `fixtures/`.
   A loose file at the top of `backend/tests/` moves into its tier, except `conftest.py` and
   the plugin modules pytest loads by name.
3. Each domain folder is a package: it has an `__init__.py`, like the one folder that exists
   today, `backend/tests/unit/auth_dependencies/`. `unit/` is a package already and helpers are
   imported as `tests.unit.<name>`, so module names stay unique and pytest's import mode does
   not change (the pytest page above: test folders that are packages may hold test modules of
   the same name).
4. A test is moved with a ledger row and is never deleted or renamed without a parity-ledger row
   (TST-7).

## L5 The move ledger is complete

The move ledger (README, "How a file is never moved twice") gains three things.

1. **One file per tree, one writer per file.** The inventories run side by side, so each writes
   its own ledger file, with the same columns. The move tool reads every
   `inventory/move-map*.tsv` as one ledger, and the rules (a path once as `old`; no `new` equal
   to another row's `old`) hold across all of them.

   | File | Tree | Written by | Phase |
   |---|---|---|---|
   | `inventory/move-map.tsv` | The root, `scripts/`, `backend/scripts/`, compose files, Dockerfiles | ROOT-1 | 1 |
   | `inventory/move-map.backend.tsv` | `backend/app` except `tasks` | BE-1 | 1 |
   | `inventory/move-map.tasks.tsv` | `backend/app/tasks` | JOB-1 | 1 |
   | `inventory/move-map.frontend.tsv` | `frontend/src` | FE-1 | 1 |
   | `inventory/move-map.docs.tsv` | `docs/` | DOC-2 | 2 |
   | `inventory/move-map.tests.tsv` | `backend/tests` | TST-8, from a rule | 2 |

2. **A `keep` row and a coverage check.** Every tracked path under `backend/app`,
   `backend/tests`, `frontend/src` and `scripts` has exactly one row: `keep`, a new path, or
   `DELETE`. Each writer starts its file from `git ls-files <tree>` with a `keep` row for every
   path and changes the rows that move. No row names a path that does not exist, and no `keep`
   row breaks the layout guard. XL-3 checks it before phase 2 by comparing the first columns
   with `git ls-files`; `apply-move-map.py --coverage <tree>` (ROOT-2) repeats it before and
   after each move.
3. **Self-relative paths are fixed in the move commit.** A file that finds other files from
   its own location breaks when its depth changes: `Path(__file__)...parents[N]` in Python (814
   of the unit test files, 79 files under `scripts/`), `BASH_SOURCE` or `dirname "$0"` with
   `/..` in shell. The ledger marks such files (`self-paths` column).
   `apply-move-map.py --self-paths` rewrites the two unambiguous Python forms and lists the
   rest; the work item fixes each listed line by hand in the same commit and changes nothing
   else in the file. This is the one content change a move commit may hold.

## L6 The layout guard

One script, `scripts/guards/check_layout.py`, written by LAY-1 in phase 0. Each rule has its own
hook id and its own baseline, which only shrinks and ends empty. A baseline entry is a path; the
value is 1.

| Hook id | Rule | Baseline at the start | Emptied by |
|---|---|---|---|
| `guard-root-entries` (`layout_root.txt`) | Tracked root entries are in the D1 allowlist | 50 entries beyond the 33 allowed | ROOT-2 and ROOT-3 in phase 2. Two entries outlast it, each with its reason: the offline README, removed by AUD-2 in phase 5; and `tools/`, removed by RS-2, which is held until the paper benchmark has run. The file joins the `ZERO` list when both are gone |
| `guard-scripts-layout` (`layout_scripts.txt`) | L3 rules 1 and 2 | 177 loose files; the mixed-style names | ROOT-3 |
| `guard-backend-layout` (`layout_backend.txt`) | L1 rules 1, 4 and 7 | 531 flat modules (`services` 289, `api/endpoints` 154, `tasks` 88) | BE-6, all three folders, in phase 2. The `core/settings/` package (BE-6) and the `core/constants/` package (BE-3, phase 3a) are not part of this baseline |
| `guard-frontend-layout` (`layout_frontend.txt`) | L2 rules 1, 2 and 6 | 252 flat files; 1 kebab-case folder | FE-2 |
| `guard-tests-layout` (`layout_tests.txt`) | L4 rules 1 and 2 | 2,290 flat files in `unit/`; 82 loose files | TST-8 |

The guard reads `git ls-files`, fails closed on an unreadable baseline, and has the same tests as
every guard here: a planted violation fails, a stale entry fails, `--tighten` repairs.
