# 06 Backend code structure

- Status: in progress. Phase 1 done: BE-1 (`inventory/backend.md`, `inventory/domains.tsv`,
  `inventory/route-table.json`, `inventory/move-map.backend.tsv`), verified by XL-3
- Requirements: R1, R2, R12, R13, R14, R15, R16, R17 ([list](00-requirements.md))
- Depends on: 02
- Work items: BE-1, BE-2, BE-3, BE-4, BE-5, BE-6, BE-7, BE-8a, BE-8b, BE-8c, BE-8d, BE-9a, BE-9b,
  BE-9c, BE-10, MIG-1

Issue #1401. Applies the maintainers' Python, API and database standards. Plan 07 owns
`backend/app/tasks/` and the five Celery wiring modules under `backend/app/core/`
(`celery.py`, `celery_beat.py`, `celery_routing.py`, `queues.py`, `task_config.py`); this plan
owns the rest of `backend/app/`.

Sources: PEP 8 through ruff (<https://peps.python.org/pep-0008/>); FastAPI, "Bigger Applications"
(<https://fastapi.tiangolo.com/tutorial/bigger-applications/>) and "Path Parameters: Order
matters" (<https://fastapi.tiangolo.com/tutorial/path-params/#order-matters>); SQLAlchemy 2.0
session basics (<https://docs.sqlalchemy.org/en/20/orm/session_basics.html>); import-linter
contract types (<https://import-linter.readthedocs.io/en/stable/contract_types.html>); mypy,
"Using mypy with an existing codebase" and "Missing imports"
(<https://mypy.readthedocs.io/en/stable/existing_code.html>,
<https://mypy.readthedocs.io/en/stable/running_mypy.html#missing-imports>); Alembic on
constraint names (<https://alembic.sqlalchemy.org/en/latest/naming.html>); the Celery task guide
on names (<https://docs.celeryq.dev/en/stable/userguide/tasks.html#names>); LibCST codemods
(<https://libcst.readthedocs.io/en/latest/codemods.html>). Layout:
[L1](00-layout-standards.md).

## Goal

After the modular rewrite, the removal of the Python engine and the database work, the backend
reads as one design: each module has one concern, nothing is dead, and the layering is enforced.

## Measured

Re-measured 2026-12-17 at 874949b7d with `git ls-files`, `rg` and `ast`. No suite was run.

| What | Count |
|---|---|
| `backend/app` | 1,663 Python files, 358K lines |
| Largest packages | `services` 775 files, 169K lines; `api` 263; `tasks` 119; `core` 92 |
| `services/` shape | 289 modules flat at the top level, 24 sub-packages |
| Files over 700 lines | 32 (largest hand-written: `core/constants.py` 989; one is generated) |
| Layering | `import-linter` runs in pre-commit with 6 contracts. 145 recorded exceptions, 105 marked "removal planned": `utils -> services` 30, `utils -> models` 20, `core -> services` 11, `tasks -> api` 8, `services -> tasks` 8, `auth -> services` 7, `services -> api` 6, `core -> models` 6, others 9. 16 of them name `app.tasks`. Of the 40 kept, 33 are a function-level import of a task module in order to send it |
| SQL placement | `guard-sql-layer` baseline 433 entries, 1,409 sites, 309 files (`orm_query` 816 sites, `core_builder` 275, `execute` 257, `text` 55, `connection` 4, `offset` 2); `guard-query-bounds` 57 entries, 97 sites (`query_in_loop` 84, `unbounded_read` 12, `unordered_page` 1); `plan-coverage` 40 entries, 201 sites |
| Repository layer today | 88 repository modules outside `app/db`, 34 modules in `app/db`; 52 test files import the plan helper `app_plan` |
| Dead code | `guard-vulture` baseline empty; whitelist 105 names |
| Complexity | None over the limit in `backend/app`: the 16 baseline entries are all under `scripts/` (SCR-1). 2 broad `except` handlers, both in `services/diarization/pyannote_provider.py` |
| Flat modules against the layout standard | 531 modules: `services` 289, `api/endpoints` 154, `tasks` 88. (The count 534 used elsewhere adds three guide files, which the standard allows) |
| Package files | The nine layer folders (`app`, `api`, `api/endpoints`, `auth`, `core`, `db`, `scripts`, `services`, `tasks`) have no `__init__.py`; the 56 sub-packages have one |
| Import forms a move must rewrite | 13,776 import lines of the three layers in 2,616 files; of these 1,533 are the parent form (`from app.services import x`: 994, `from app.tasks import x`: 348, `from app.api.endpoints import x`: 191); 778 relative imports in 82 files, none in a flat module |
| String references a move must rewrite | `patch("app....")` 795 in 182 test files; `setattr("app....")` 684 in 319; `caplog` logger names 82 in 36; file paths of app modules read by tests 83 in 20; Markdown 228 in 66 files; 1,633 path-keyed baseline lines (`docstrings` 1,061, `sql_layer` 433, `query_bounds` 57, `plan_coverage` 40, `duplicates` 20, `markdown_lint` 19, `broad_except` 2, vulture whitelist 1); 113 lines of `backend/pyproject.toml` |
| Entry points named outside Python | `celery -A app.core.celery` (12 compose and script lines), `python -m app.startup.migrate`, `python -m app.internal_rpc`, `python -m app.scripts.<name>`, `python -m app.db.roles`. None is in a layer that moves. Alembic imports only `app.db` |
| Celery task names | All 143 task functions already carry an explicit `name=`; none is derived from its module path |
| Suppressions (2026-12-17) | `noqa` 72 in 41 files, `nosec` 53 in 32 files, no `type: ignore` |
| Typing | `check_untyped_defs` on; `disallow_untyped_defs` and `disallow_incomplete_defs` off. About 110 function definitions in `backend/app` lack an annotation (`services` 44, `core` 17, `api` 15, `tasks` 15, `app/scripts` 12, others 5); `backend/scripts` 19; `backend/alembic` 237, all in revisions. `ignore_missing_imports = true` is set globally, so mypy does not report an import of an `app` module that does not exist |
| Migrations | 149 revisions; no naming convention, by design; `test_alembic_chain.py` pins one head and one base; a fresh database is upgraded by every throwaway-database run; model-against-schema drift is gated by `scripts/check-schema-drift.py` and `test_schema_drift.py`, not by `alembic check` (about 800 naming differences make an empty autogenerate diff unusable, `backend/alembic/env.py`); no full downgrade and upgrade round trip |
| Duplicates | 20 `backend/app` files in the jscpd baseline |
| Files naming the removed engine | 60 |
| Docstring findings | 1,580 baseline entries, 3,244 findings. Missing docstrings (`D100` to `D107`) 1,722; `D212` 672, `D415` 239, `D205` 194, `D417` 165, `D209` 98, `D301` 57, `D200` 50, `D202` 38, others 9. Ruff fixes `D212`, `D209`, `D202` and `D403` (814 findings) |
| Integer ids on the wire | 2 path parameters (`PUT` and `DELETE /api/custom-vocabulary/{term_id}`) and 5 `id: int` schema fields (`auth_config` 2, `custom_vocabulary`, `chat`, `asr_settings`) |

The first draft proposed adding `import-linter`. It exists. The work is to burn its 105 planned
exceptions and the SQL-layer baseline, not to add a tool.

## How each standard is checked

| Standard | Check |
|---|---|
| SQL only in the repository layer | `guard-sql-layer` |
| No query per row; bounded pages; cursor paging | `guard-query-bounds`; `guard-sql-layer` rule `offset` |
| An index and a plan test per query | `plan-coverage` |
| Thin handlers over services | `guard-api-boundary`, `import-linter` |
| Integer keys inside, public ids outside | No guard today. BE-1 lists every integer id in a path parameter or response schema of `backend/openapi.json` (7 known, above). Decided: fixed in v0.7.0 by BE-10, which also adds the check so a new one fails |
| Handlers never block; long work goes to the job queue | No guard today. BE-1 lists `async def` handlers that do blocking I/O; each row gets a fixing work item |
| The contract is generated from code | `openapi-snapshot`, `api-types-current` |
| One session per request; bounded pool | `test_request_paths_use_one_session.py`, `audit-session-lifetime` |
| No dead code | `guard-vulture` |
| No silenced finding | `guard-suppressions`, `guard-hidden-mypy` |
| Format, lint, types | `ruff`, `ruff-format`, `mypy` hooks |
| Layout | `guard-backend-layout` (LAY-1) |
| Safe, reversible migrations | `guard-migration-safety`, `test_alembic_chain.py`, MIG-1's tests |

## Work items and their order

Two work items never hold one file at the same time ([owned files](15-cleanup-to-zero-and-gates.md#owned-files-per-phase)).
Inside `backend/app` (tasks are plan 07) the order is a chain:

| Phase | Order | Why |
|---|---|---|
| 0 | MIG-1 | A guard and tests, before anything moves |
| 1 | BE-1 | Read-only |
| 2 | BE-6 | Moves rewrite references across the tree, so they run alone |
| 3a | BE-3 alone; then BE-7 (beside JOB-2 of plan 07); then BE-2, when BE-7 and JOB-2 have both merged; then BE-4, alone among the backend, tasks and test work items, when BE-2, TST-3 (plan 02) and SCR-1 (plan 15) have merged; then BE-5; then JOB-3 of plan 07 | BE-3 rewrites imports everywhere; dead code goes before layering work; 16 planned layering edges touch task modules, so BE-2 and the tasks chain take turns; BE-4 splits two modules that 309 and 82 application files import, a tree-wide rewrite that reaches test files and two scripts, so it runs alone and after the work items that own those; BE-5's modules have few importers, four of them task modules, so JOB-3 follows it |
| 3b | BE-9a, BE-9b, BE-9c side by side (separate trees, separate repository files); then ENV-1 (plan 04); BE-10 after ENV-2b (plan 04), beside ENV-3 | SQL placement by tree. BE-10 adds a revision and changes the contract and one settings page, so it follows ENV-1 (one Alembic head at a time) and ENV-2b (the settings pages) |
| 3c | BE-8a, BE-8b, BE-8c, BE-8d side by side (separate trees) | Typing, docstrings and suppressions last, on code that will not move again |

**Paths in this file are today's.** After BE-6 a module keeps its base name and sits in a domain
folder; find it in `inventory/move-map.backend.tsv`.

**Contracts no work item of this plan may change**, and what catches a change:

| Contract | Guard |
|---|---|
| HTTP routes and shapes | `openapi-snapshot` (push stage; a lane runs `TESTING=True backend/venv/bin/python scripts/generate-openapi.py --check`) |
| Route order (the first matching route wins) | The route-table snapshot test of BE-6 step 1 |
| Celery task names, queues and schedule keys | The task snapshot test of BE-6 step 1; `test_task_routes_complete.py` |
| Websocket frames | The websocket unit tests; BE-4 adds a frame-shape test before it splits `api/websockets.py` |
| Object keys and bucket names in storage | The key-builder tests; BE-4 adds one before it splits the storage service |
| The schema | `test_schema_drift.py`; MIG-1's tests |

BE-7 is the one exception: it deletes endpoints with no caller, and regenerates the contract in
the same commit.

**Two kinds of file are shared line by line**, the one exception to "one owner per file". A
ratchet baseline: each work item removes only the lines of its tree, with `--tighten`. The
`ignore_imports` lists of `backend/pyproject.toml`: `import-linter` fails on an ignore that
matches no import, so a work item whose change removes or renames an ignored edge (a deleted
module, a split) deletes or renames that one line in the same commit and touches no other.
BE-2 owns the rest of those lists.

### BE-1 Audit (R2)

- **Owns:** `inventory/backend.md`, `inventory/domains.tsv`, `inventory/route-table.json`, and
  its own ledger file `inventory/move-map.backend.tsv` (columns as in ROOT-1's file, with
  `self-paths`). It does not write `inventory/move-map.tsv`.
- **Steps:**
  1. Run the codebase-audit, dead-code-audit and fail-open-audit skills on a pinned commit, with
     their adversarial round.
  2. The 60 files naming the removed engine: dead adapter, live fallback, or a name only.
  3. The 105 planned layering exceptions, grouped by edge kind (table above). For each say
     which fix applies: (a) the importing module belongs to one domain and **moves** there (a
     ledger row, applied by BE-6, which deletes the ignore line in the move commit); (b) the
     shared function moves down a layer (BE-2); (c) the import of a task module is replaced by
     a dispatch by registered name (BE-2). For each of the 40 others, the reason the edge is
     by design.
  4. Layout (L1): write the domain list `inventory/domains.tsv` from the 24 existing `services/`
     packages and the imports of the flat modules. Give every flat module of `services/` (289)
     and `api/endpoints/` (154) its domain package, and each part of a file that is to be
     split. A domain with fewer than three modules joins the domain it depends on most. A
     module of `core/` or `utils/` gets a move row only when exactly one domain imports it;
     otherwise it is `keep`. The 11 `core/settings_*.py` modules move into `core/settings/`
     with their base names (L1). The entry points in the "Measured" table are `keep`. An existing
     sub-package that moves is moved whole. Every tracked path under `backend/app` ends with a
     ledger row: `keep`, a new path or `DELETE` (L5). JOB-1 does the same for `tasks/`.
  5. For each of the 32 large files: one concern (leave it) or several (name the split, the
     new module names and which symbols go where).
  6. Endpoints with no caller or no test, for the usage guard of XL-G. Add the endpoints that
     JOB-1 reports as the only caller of a task classed `delete`.
  7. The SQL-layer, query-bounds and plan-coverage baselines, one row per entry: the target
     repository module (existing or new, by its final path) and the batch it belongs to. Cut
     `services/` into two sets of **domains** (not files) of about equal site count, for BE-9a
     and BE-9b, so no repository module has two writers. Cut each lane into batches of at most
     about 120 sites. List every site whose fix changes behaviour (step 3 of BE-9).
  8. Typing: the error count per package with `disallow_untyped_defs` and
     `disallow_incomplete_defs` on, for BE-8a to BE-8d (one read-only `mypy` run with the two
     flags on the command line). The same two sets of domains as step 7 serve BE-8c and BE-8d.
  9. The route table (method, path, name, in registration order) as
     `inventory/route-table.json`, for BE-6's snapshot test.
  10. Standing rules with no guard: integer ids on the wire, blocking calls in `async def`
      handlers, routes with no response model (81 operations answer 2xx with no JSON schema).
      Each row gets a fixing work item or goes to the owner's list.
  11. Names a move changes without a rename: logger names read outside Python (none found in
      dashboards or log config on 2026-12-17; confirm), and modules loaded by a string that is
      built at run time (`import_module`, 14 sites).
- **Checks and guard:** n/a, read-only. The audit skills run their own adversarial round, so
  XL-3 only re-counts the numbers.
- **Done:** lists for dead code, layering, grouping, splits, usage and SQL placement, each row
  with evidence and an owner work item. Security findings go to the owner privately, not into the repo.

### BE-2 Layering exceptions (R2, R12)

Phase 3a, after BE-7 **and** after JOB-2 has merged. BE-4 follows it; JOB-3 waits for BE-4 and BE-5.

- **Owns:** the modules named in BE-1's layering list, including the import lines and the
  functions that move out of `backend/app/tasks` for the edges that name `app.tasks`; the
  contract ignore lists in `backend/pyproject.toml`. Not the five Celery wiring modules.
- **Steps:** one commit per group of BE-1's list, the ignore line deleted in the same commit.
  1. An import of `app.api` from a lower layer (14 edges: `tasks -> api` 8, `services -> api`
     6): move the shared function from the endpoint module into the domain's service module;
     the endpoint and the task import it from there.
  2. An import of a task module from `services` (8 planned edges): if it is there for a
     helper, move the helper into the service; if it is there to send the task, send it by its
     registered name (`celery_app.send_task("<name>", ...)` or `celery_app.signature("<name>")`),
     which needs no import.
  3. A foundation module that imports a service, a model or `auth` (83 edges from `utils`,
     `core`, `schemas`, `models` and `auth`): move the function to the layer that owns the
     thing it uses, or pass the value in as an argument. A whole-module move was done by BE-6
     in phase 2, so what is left here is a function, not a file.
  4. Re-point `patch("...")` targets of every moved symbol in the same commit.
- **Checks:** `import-linter` (an unmatched ignore is an error); unit tests of the moved code;
  the task snapshot test (a task sent by name must exist).
- **Guard:** the ignore list only shrinks.
- **Done:** "removal planned" count is 0; each of the 40 other entries states why the edge is by
  design, and the phase review accepts or rejects each.

### BE-3 Split `core/constants.py` (R2)

First in phase 3a, alone: its import rewrite touches 252 files (493 references).

- **Owns:** `backend/app/core/constants.py`, the new `backend/app/core/constants/` package, the
  import lines of its importers anywhere in the tree, new
  `scripts/dev/split-module-imports.py` with its test, and `scripts/guards/check_vulture.py`
  with its test (step 5).
- **Steps:**
  1. Write the map `name -> new module` for all top-level names (about 365), by domain, using
     the domain words of `inventory/domains.tsv`.
  2. Create `core/constants/<domain>.py` with the code moved verbatim; `core/constants/__init__.py`
     is empty, so an import through the old path fails instead of resolving.
  3. Rewrite importers with one script built on LibCST (in the backend venv): each
     `from app.core.constants import A, B` becomes one import per new module. Also rewrite
     `import app.core.constants`, attribute use through an alias, and
     `patch("app.core.constants.<NAME>")` strings. Write it as a general tool,
     `scripts/dev/split-module-imports.py` (old module, a `name -> new module` map, `--check`),
     with a header, `--help` and a unit test: BE-4 and BE-5 use it for their splits.
  4. Delete `core/constants.py`.
  5. The vulture gate (SUP-1b row `vulture-gate`): `check_vulture.py` never checks that a
     whitelisted name is still needed (28 of 89 were not). Add a second run without the
     whitelist and fail on a whitelisted name vulture does not report. Red first: a planted
     stale whitelist name passes today and fails after. BE-7 then deletes the stale names.
- **Checks:** `rg "app\.core\.constants import|app\.core\.constants\.[A-Z]"` finds nothing;
  `mypy`; unit suite collection (`pytest --collect-only -q`, test ids equal before and after);
  `guard-vulture` (a constant nothing imports is deleted, not moved).
- **Done:** no module over 400 lines in the package; no re-export; ENV-1 of plan 04 can start.

### BE-4, BE-5 Splits by concern (R2)

Phase 3a, after BE-2: BE-4 alone, then BE-5, then JOB-3. BE-4 runs alone because two of its
modules are imported across the tree: `models/media.py` by 309 application files and 549 test
files, `services/minio_service.py` by 82 and 113; two files under `scripts/` import them too.
So BE-4 starts only when TST-3 (it deletes test files) and SCR-1 (it owns the Python files
under `scripts/`) have merged. BE-5's modules have 3 to 15 importers; four are task modules
(`erasure_reconciliation.py`, `erasure_receipt_reverify.py`, `voiceprint_retention.py`,
`privacy_purge_task.py`), so JOB-3, which owns `tasks/` next, starts after BE-5.

- **Owns:** **BE-4** the API and storage group (`api/websockets.py`, `services/minio_service.py`,
  `models/media.py`, `auth/password_policy.py`), `api/router.py` and `models/__init__.py`;
  **BE-5** the privacy group (`services/erasure_ledger_service.py`,
  `services/gdpr_erasure_service.py`, `services/privacy/purge*.py`). Other files from BE-1's
  split list are assigned to one of the two by directory; each also owns the test files of
  its modules.
- **Steps:**
  1. Write characterisation tests where a file has none: the websocket frame shapes (type and
     keys per notification), the storage key builders, the password rules table, the erasure
     ledger lines.
  2. Split by the concerns BE-1 named, code moved verbatim, each part written straight into
     the package BE-1 gave it; delete the old module; no shim and no re-export.
  3. Re-point callers and `patch("...")` targets in the same commit, with BE-3's
     `split-module-imports.py`; `--check` finds no import of the old module.
  4. `models/media.py`: table and column definitions do not change. Every new model module is
     imported by `app/models/__init__.py`, or its table is missing from the metadata.
  5. BE-4: delete the dead configuration of `backend/pyproject.toml` SUP-1a lists (the coverage
     `omit` pattern `app/alembic/*`: that folder does not exist, so it omits nothing).
- **Checks:** the route-table snapshot test (order included: the first matching route wins, and
  a route's position can come from import order); sorted test ids equal; the OpenAPI check
  command above; `rg "patch\(['\"]<old.module>"` finds nothing after each move. For
  `models/media.py`: `test_schema_drift.py` is pending the full test run.
- **Guard:** `guard-file-size` soft-target report; reviewer question "one concern?".
- **Done:** each listed file is one concern. Both change auth, storage or erasure code, so an
  independent review reads each before it merges.

### BE-6 Move every backend module to its domain (R1, R2, R17)

Phase 2, in the serial order, after DOC-2 (and RS-2, if it has run) and before FE-2. It runs before the splits, so nothing
is moved after it is split; a file on BE-1's split list is moved whole now and split later.

- **Owns:** every path under `backend/app` with a move row, `tasks/` included; the `include=`
  list of `core/celery.py`; and every reference to a moved path, anywhere in the tree (it runs
  alone): imports and strings in `backend/` and `scripts/`, the path-keyed baseline and
  allowlist files, `backend/pyproject.toml` (contract module names, per-file ignores, coverage
  paths), the vulture whitelist, comments and docs that name a path, and one `[[tool.mypy.overrides]]`
  stanza in the root `pyproject.toml` (step 1).
- **Steps:**
  1. **Safety commit, before any move.**
     - Add `backend/tests/unit/test_contract_snapshots.py` with three committed snapshot files
       beside it: the registered task table (name, queue from `TASK_ROUTES`, after
       `celery_app.loader.import_default_modules()`), the route table in registration order
       (from BE-1's `route-table.json`), and the beat schedule keys with the task each names.
       Watch each fail on a planted change.
     - Confirm every task function has an explicit `name=` (143 of 143 today), so no name is
       derived from a module path. Add one to any that lacks it, equal to its registered name.
     - Add a mypy override so a missing first-party module is an error:
       `module = "app.*"`, `ignore_missing_imports = false`. Fix what it reports first; if it
       reports more than 20, stop and report.
  2. **Apply the ledger rows** of `inventory/move-map.backend.tsv` and
     `inventory/move-map.tasks.tsv` with `apply-move-map.py --rows BE-6`, then `--self-paths`
     (few hits: one flat module uses `__file__`), one layer per commit: `services`, then
     `api/endpoints`, then `tasks`, then the `core` and `utils` rows. Each commit is `git mv`
     plus reference rewrites only. Every new domain folder gets an empty `__init__.py`. An
     ignore line of `import-linter` whose edge the move removes is deleted in that commit.
  3. **After each commit**, all of these hold:
     - `apply-move-map.py --check` finds no old file path and no old dotted path in any
       tracked file;
     - no import of the parent form names a moved module (`from app.services import <moved>`),
       checked on the syntax tree, since a text search for the dotted path misses it;
     - every import of `app.*` in `backend/` and `scripts/`, function-level imports included,
       resolves to a module that exists (a new unit test, `test_first_party_imports_resolve.py`,
       kept afterwards);
     - the three snapshots are equal;
     - `backend/venv/bin/pytest --collect-only -q backend/tests`: the sorted test ids are equal
       to the list taken before the first move;
     - each path-keyed baseline has the same number of entries and the same total as before,
       and `--tighten` changes nothing: a pure move adds and removes no finding.
  4. **Paths read from the old release.** `scripts/release-tests/test-upgrade.sh` probes
     `backend/app/api/endpoints/version.py` in the FROM tree (the release being upgraded from).
     After the move that path exists only in the old tree, so the probe must accept the old
     path and the new one; otherwise the B-5 check skips silently. Change it in the commit
     that moves `version.py`, with a self-test case for each layout.
- **Checks:** `import-linter`; `mypy`; the OpenAPI check command; the unit tests of the tool.
  The full suites are pending the full test run.
- **Guard:** `guard-backend-layout`, its baseline `layout_backend.txt` empty and on the `ZERO`
  list (BE-6 owns that file: all three folders, `tasks` included); the snapshot test and the
  import test stay in the unit suite.
- **Done:** no flat module is left in `services/`, `api/endpoints/` or `tasks/` (531 today); no
  task, route or schedule key changed; an independent review has read the diff of each commit
  for anything that is not a move or a reference rewrite.

What the move tool must handle for Python (ROOT-2 writes it; BE-6 reports a gap to ROOT-2's
owner, it does not patch around it): absolute imports, the parent form, relative imports whose
depth changes, `import a.b.c as d`, dotted strings in `patch`, `setattr`, `import_module`,
`caplog` logger names and the Celery `include=` list, and file paths in text files. LibCST is
in the backend venv (`python -m libcst.tool list` shows `rename.RenameCommand`); the tool
builds on it for the import forms instead of regular expressions.

### BE-7 Dead code, fail-open handlers, one search filter object (R2)

Phase 3a, after BE-3 and before BE-2: dead code is deleted before it is restructured.

- **Owns:** the files on BE-1's dead and fail-open lists; the search and chat retrieval modules
  BE-1 names for the filter object; `scripts/guards/vulture_whitelist.py`;
  `backend/tests/unit/overload_swallow_allowlist.txt`; `api/router.py`; for endpoint deletions
  also `backend/openapi.json` and `frontend/src/lib/api/generated/`; its lines of
  `scripts/guards/baselines/suppression_counts.txt` (the eight code-fix sites of SUP-1a). Not
  `backend/app/tasks` and not the five Celery wiring modules.
- **Steps:**
  1. Delete dead code with the guards for decorators, string dispatch and `__all__`, to a
     fixed point (a deletion can expose more). Each deleted test id gets a parity-ledger row.
  2. Fix each fail-open handler so an outage is not an empty result, one failing test first
     per site; the two handlers in `broad_except.txt` are the first two.
  3. Replace the repeated search filter argument list with one typed object.
  4. Merge the 20 duplicated blocks; compare behaviour first.
  5. Apply SUP-1b's verdict to each whitelist name and SUP-1a's to each swallow-allowlist entry.
  6. Give each endpoint in the usage baseline a caller and a test, or delete it. A deleted
     endpoint has no caller in `frontend/src` and no documented external use; regenerate the
     contract in the same commit (`scripts/generate-openapi.py --write`, then
     `npm run generate:api-types` in `frontend/`) and add the route to the list of removed
     endpoints for the release notes. Update the route-table snapshot in that commit only.
     A route that BE-1's table marks `delete` but that a docs-site page documents or a test
     exercises is not deleted blind: it is kept (documented operator routes, `inventory/backend.md`
     A2) or its caller is re-pointed first. Known cases: `GET /api/files/{uuid}/thumbnail` (the
     URL the server hands out in `SKIP_S3` mode, which CI uses), `POST
     /api/files/{uuid}/analytics/refresh` (tested; the route tables of the permission tests
     change with it), `POST .../cleanup-orphaned` (runbooks call it), `POST
     /api/search/repair-indices` and `GET /api/embeddings/migration/status` (documented: keep),
     `POST /api/speakers/cleanup-orphaned-embeddings` (named in two access tables). Each kept
     route leaves the usage baseline with a test.
  7. Apply SUP-1a's code-fix rows for `backend/app` (eight sites) and `--tighten`
     `suppression_counts.txt`.
- **Checks:** unit tests for each fixed handler (the outage case); `guard-duplicates --tighten`;
  `guard-vulture`; `npm run check` after a contract change.
- **Guard:** the broad-except, duplicates and endpoint-usage baselines.
- **Done:** both lists empty; `broad_except.txt` empty; no `backend/app` entry in the duplicates
  baseline (20 today); the endpoint-usage baseline empty.

### BE-8a to BE-8d Typing, docstrings and suppressions, by tree (R12, R15, R16)

Phase 3c: last, so nothing is annotated that is about to move or be deleted. Four work items
with separate trees:

| Work item | Tree | Docstring entries today |
|---|---|---|
| BE-8a | In `backend/app`: `core`, `db`, `models`, `schemas`, `utils`, `middleware`, `auth`, `scripts`, `startup`, `legal`, `transcription`, `engine_client`, `main.py`, `initial_data.py` (299); `backend/scripts` (23); `backend/alembic` (136) | 458 |
| BE-8b | `api` | 218 |
| BE-8c | `services/<domain>` for the domains that sort before `o`: `access` to `notifications`, 25 domains, 382 files (set A) | 456 with BE-8d |
| BE-8d | `services/<domain>` from `opensearch_service` to `watch_sources`, 19 domains, 422 files (set B) | |

The weight is docstrings (1,722 are missing outright), not typing (about 110 definitions).

- **Owns:** the Python files of its tree. BE-8a also owns the root `pyproject.toml` in its
  second session (the `[tool.mypy]` tables and the bandit table), and
  `scripts/guards/check_suppressions.py` with its test (step 7). The other three do not edit
  `pyproject.toml`. The sets of BE-8c and BE-8d are cut by domain name after BE-6's moves, not
  by file, so no file has two owners.
- **Steps:**
  1. Typing. Read the mypy page on existing codebases. Run
     `backend/venv/bin/mypy --disallow-untyped-defs --disallow-incomplete-defs <tree paths>`
     and fix what is reported **for files of the tree** (mypy also prints errors of modules it
     follows; those belong to their tree). The flags go on the command line so four work
     items do not edit one config file. Never widen to `Any`; an annotation that tells the
     checker what an untyped library returns is allowed.
  2. Docstrings. List a file's findings with
     `ruff check --isolated --select D --config 'lint.pydocstyle.convention="google"' <path>`.
     First `--fix` for the rules ruff repairs (`D212`, `D209`, `D202`, `D403`), in one commit
     with no hand edit. Then write the missing ones (Google style): what the function is for
     and what a caller must know, not its name again. `guard-docstrings --tighten` after each
     package.
  3. Apply SUP-1a's verdict to every `noqa`, `nosec`, `fmt: skip` and `pragma: no cover` in the
     tree: fix the code, or keep the comment with its reason.
  4. Burn the entries of any ruff family PY-1b left as a ratchet for this tree.
  5. BE-8a, **shipped revisions: the docstring only, never the code.** "Revisions are never
     edited once applied" is this repo's rule (`allowlists/migration_safety.txt`), so the 136
     entries under `backend/alembic/versions` (192 of the findings are a missing docstring on
     `upgrade` or `downgrade`) get docstrings and nothing else, in commits that touch no other
     tree. Proof per commit: a script compares `ast.dump` of every touched revision with its
     docstrings removed, before and after, and they are equal. No typing work is done in a
     shipped revision.
  6. BE-8a, last, when the other three have merged: turn the two options on in `[tool.mypy]`
     for all of `backend/app`, with an override that keeps tests exempt; replace the blanket
     `ignore_errors` for Alembic revisions with the list of shipped ones; replace the global
     `ignore_missing_imports = true` with per-module entries for the libraries that ship no
     types (mypy: "We recommend avoiding `--ignore-missing-imports` if possible"). Delete the
     dead `[tool.bandit.assert_used]` table (B101 is in `skips`, so it is never read).
  7. BE-8a, second session, after TST-4 has merged too: the suppression guard follow-up
     (SUP-1a rows `guard-gap`). Teach `check_suppressions.py` two things, each with a planted
     case seen failing first: count `# mypy: disable-error-code=...` file pragmas as a kind of
     their own; and report as dead a `# nosec` bandit would never have run (its id is in
     `[tool.bandit]` `skips`, or its path is excluded by `exclude_dirs`). By then TST-4 has
     removed the file pragmas of `backend/tests` and each tree's lane the dead `nosec` sites
     SUP-1a lists, so both start at zero; a site left over is fixed in this session.
- **Checks:** `mypy`; the unit tests of the tree; `guard-hidden-mypy`.
- **Guard:** the docstring and suppression-count baselines; the global mypy options.
- **Done:** no entry of the tree is left in `docstrings.txt` or the suppression counts; the two
  options are on for all of `backend/app` (tests are exempt from `disallow_untyped_defs`).

### BE-9a, BE-9b, BE-9c SQL placement baselines to zero (R2, R12, R15)

Phase 3b. Three work items with separate trees. Tasks are JOB-4 (plan 07).

| Work item | Tree | `sql_layer` entries, sites | `query_bounds` | `plan_coverage` |
|---|---|---|---|---|
| BE-9a, BE-9b | The two sets of domains of `services` from BE-1 (`inventory/backend.md` 7.2: governance and operations for BE-9a, content and processing for BE-9b) | 266 entries, 964 sites, 182 files | 51 | 34 |
| BE-9c | The rest of `backend/app` but tasks: `app/scripts` 40 entries (104 sites), `utils` 18 (47), `auth` 17 (54), `legal` 5, `api` 5, `core` 4, five single entries | 94 entries, 245 sites | 4 | 6 (`db`) |

`services/system_settings_service.py` (3 entries, 12 sites) is ENV-1's and is left to it; ENV-1
removes those three lines.

- **Size.** This is the largest work of the plan. Each work item is a chain of batches from
  BE-1 (one domain or one package, at most about 120 sites), each batch done by a fresh
  agent on the same branch, one commit per module. About eight batches for the two `services`
  work items together, three for BE-9c.
- **Owns:** the modules of its tree listed in the three baselines, their unit tests, the
  **new** repository modules it creates inside its own tree, and new plan tests under
  `backend/tests`. A work item may call any existing repository function, but it writes no
  repository module of another tree and none that existed before 3b outside its tree, so two
  work items never write one file.
- **Steps**, per batch:
  1. Read `backend/app/db/README.md` (the SQL layer rules) and the SQLAlchemy session page.
     List the sites with `python3 scripts/guards/check_sql_layer.py` and
     `check_query_bounds.py --sites`.
  2. Move each statement into the repository module BE-1 named ([L1](00-layout-standards.md)
     rule 3): a function that takes the session as an argument and never commits; the caller
     keeps the transaction. Before writing a function, search the repository layer for one
     that already reads the same table by the same predicate, and call it. The statement and
     its result are unchanged. Re-point `patch("...")` targets in the same commit.
  3. Query bounds. A query per row becomes one set-based query (`IN`, `ANY`, `selectinload`)
     with the same result. An unbounded read or an `OFFSET` page whose fix changes what a
     caller receives (a limit, a cursor in place of a page number) is **not** made here: it
     changes a wire contract. List it for the phase review with the endpoint and the proposed
     change. Internal reads (sweeps, tasks) are bounded with `yield_per` or a keyset loop
     through `app/db/keyset.py`. Known case: the two `offset` sites in `scim_queries.py` serve
     SCIM's index-based paging (`startIndex` and `count`, RFC 7644 section 3.4.2.4), which the
     protocol fixes; they need a reasoned exemption in the guard, decided by the phase review,
     not a rewrite.
  4. Plan tests. Every public function of a repository module is a `plan-coverage` site, so
     each function added in step 2 needs a plan test that imports `app_plan` and names it,
     beside the 201 sites uncovered today. Write them in the lane; they need a database, so
     they run in the full test run.
  5. `--tighten` the three baselines after each module. A site that cannot move without a
     design change is listed for the phase review, not baselined again.
- **Checks:** the unit tests of the touched modules and repositories; `guard-sql-layer`,
  `guard-query-bounds`, `plan-coverage`; `import-linter`. Plan tests against a real database
  are pending the full test run.
- **Guard:** the three baselines.
- **Done:** the three baseline files have no entry of the tree. When JOB-4 and ENV-1 are done
  too, all three are empty and on the `ZERO` list. An independent review reads each work item
  before it merges, `auth` and the privacy domains first.

### BE-10 Public ids on the wire (R12)

Phase 3b, after ENV-2b has merged, beside ENV-3. Decided 2026-12-17: fixed in v0.7.0, which
already carries breaking changes. The standing rule is integer keys inside, public UUIDs
outside.

- **Owns:** `backend/app/api/endpoints/custom_vocabulary.py`; the schema classes
  `CustomVocabularyResponse`, `Citation`, `AuthConfigResponse`, `AuthConfigAuditResponse` and
  `UserASRSettingsResponse` (in `schemas/custom_vocabulary.py`, `chat.py`, `auth_config.py`,
  `asr_settings.py`), plus any other row of BE-1's integer-id list; the models and repository
  functions behind them; one Alembic revision; `backend/openapi.json` and
  `frontend/src/lib/api/generated/`; the frontend callers of those fields (the custom
  vocabulary settings page, `frontend/src/lib/api/asrSettings.ts`, the auth-config page, the
  chat citation component) and their tests; for step 7, the endpoints and schemas of the six
  API fields, their services, and the frontend code that holds the copy of each rule; new
  `backend/tests/unit/tooling/test_no_integer_ids_on_wire.py`; one line in `CHANGELOG.md`
  under v0.7.0. Paths are those of 874949b7d: resolve each through the move ledger first.
- **Steps:**
  1. Start from BE-1's list (step 10 of BE-1): 2 path parameters (`PUT` and
     `DELETE /api/custom-vocabulary/{term_id}`) and 5 `id: int` response fields. For each, find
     whether the table already has a public UUID column; where it has none, add one in a single
     revision (explicit constraint and index names, a backfill, a downgrade), by
     `backend/alembic/CLAUDE.md`.
  2. A field nothing outside the server reads is removed from the response instead of being
     replaced. A field a client uses becomes the UUID, under the name the other schemas use
     for a public id.
  3. Change the two routes to take the UUID. The lookup stays tenant-scoped
     (`_get_term_in_tenant`), and a foreign or unknown id answers 404 as today.
  4. Regenerate the contract and the frontend types in the same commit as each API change
     (`TESTING=True backend/venv/bin/python scripts/generate-openapi.py`, then the types
     generator), and re-point the frontend callers.
  5. Add the check: a unit test over `backend/openapi.json` that fails on a path parameter or
     a response property named `id` or ending in `_id` with type `integer`, with an exemption
     table that carries a reason per entry and starts empty.
  6. Record the changed routes and fields for the release notes (one `CHANGELOG.md` line under
     "Changed").
  7. **API fields that carry a backend rule** (`inventory/frontend.md` list 3; plan 08 sends
     them here). Add each field, with a route test, and delete the frontend copy of the rule in
     the same commit:
     - `tier_presets` (the effective password rules per tier) on the admin auth-config read,
       `schemas/auth_config.py`, from `auth/password_policy.py`; the frontend copy is
       `lib/passwordPolicyTiers.ts`;
     - `q` on `GET /admin/users` (cursor-paged, indexed); the frontend copy is the capped
       client-side search of `UserManagementTable.svelte` (`fetchAdminUsers` stops at
       `ADMIN_USERS_MAX_PAGES`);
     - `allowed_actions: list[str]` per item of `UserPage`, from the gates in
       `admin_accounts.py`, `users_admin_edit.py` and `auth.utils.local_password_allowed`; the
       frontend copy is `lib/users/rowPermissions.ts`;
     - `sort=usage` on `GET /collections` (indexed); the frontend copies are the two `.sort` by
       `media_count` in `CollectionsFilter.svelte` and `CollectionsEditor.svelte`;
     - `removable_docs` and `held_docs` on the orphan-sweep preview response
       (`admin_maintenance.py`); the frontend copy is the `.reduce` in
       `OrphanedDataPanel.svelte`;
     - `talk_time.by_speaker` as an ordered list with every key present, from the analytics
       service; the frontend copy is `normalizedAnalytics` and the talk-time sort in
       `SpeakerStats.svelte`.
     A new query parameter is cursor-paged and indexed, with a plan test (pending the full
     test run).
- **Red, then green:** the new test fails on today's `backend/openapi.json` (it names the 7
  sites) and passes after; a route test per changed endpoint: the integer id answers 404 or
  422, the UUID answers as before; for step 7, each field's route test fails before the field
  exists.
- **Checks:** the unit tests of the touched endpoints and schemas; the OpenAPI check command;
  `npm run check` and the vitest files of the touched frontend modules; `guard-migration-safety`;
  `scripts/safe-precommit.sh run --files <touched>`. The revision on a real database and the
  browser run of the vocabulary page are pending the full test run.
- **Guard:** `test_no_integer_ids_on_wire.py`; `openapi-snapshot`; `api-types-current`.
- **Done:** no integer id is a path parameter or a response field; the six rule fields of step
  7 exist and the frontend holds no copy of their rules; the revision upgrades and downgrades;
  an independent review has read the revision and the route changes.

### MIG-1 Migration gate (R13, R18)

Phase 0. Sources: the Alembic pages cited above.

- **Owns:** `scripts/guards/check_migration_safety.py` and its allowlist; new
  `backend/tests/integration/test_migrations.py`, ported from the shared standards kit's
  template and adapted (no `op.f()` assertion; the round trip goes back to the last release,
  not to base, because some downgrades refuse by design); new
  `backend/tests/fixtures/released_schemas/` (schema dumps of v0.6.0 and v0.6.1, no data).
- **Before the lane starts**, the coordinator makes the two dumps, since a lane runs no
  database: a throwaway Postgres, the tagged release's own migrations from `git archive`,
  then `pg_dump --schema-only --no-owner` plus the one row of `alembic_version`.
- **Steps:**
  1. **Fresh database.** A test that upgrades an empty database to head through the runner the
     release uses (`app.db.migrations.run_migrations`, which also builds the indexes that no
     revision creates), then asserts no drift with the existing gate
     (`scripts/check-schema-drift.py`, as `test_schema_drift.py` does). Not `alembic check`:
     its diff is never empty here (see "Measured").
  2. **Round trip.** From head, downgrade to the revision the last release shipped, then
     upgrade to head again; the schema is equal. A downgrade that refuses by design (a
     destructive one) is listed with its reason and skipped by name.
  3. **Upgrade from a release.** Restore each released schema dump, upgrade to head through
     the runner, compare with a fresh head. This is the database-tier twin of Scenario B.
     `test_schema_detection_untracked_legacy_db.py` already covers a database with no
     `alembic_version`; do not repeat it.
  4. **Names.** The models use no naming convention, so the `op.f()` rule of other projects
     does not apply. Add a rule to the guard: every constraint and index a new revision
     creates has an explicit name, so no database invents one.
  5. **Frozen revisions.** Add a rule: a revision imports nothing from `app`, so a later
     change to the application cannot change what a shipped revision does. Today's hit
     (`v456_unique_object_keys.py`) goes to the `applied-history` class of the allowlist; new
     revisions fail.
  6. Hand the hook stanza changes to XL-W. The file name must end in `test_migrations.py`:
     the shared kit's drift report looks for it. The `db` tier line for these tests in
     `scripts/guards/tiers.toml` is added by the coordinator after TST-7 has merged (TST-7
     creates the file in the same batch). REL-1 runs the tests as leg `1.10` of the test
     matrix:
     `scripts/run-backend-tests.sh --throwaway-db tests/integration/test_migrations.py -m integration`.
- **Checks:** each test fails on a planted revision (an unnamed constraint; a downgrade that
  leaves a column behind); the guard's tests.
- **Guard:** `guard-migration-safety`; the three tests, marked `integration` and
  `ddl_exclusive`, run in the database tier of every full run.
- **Done:** a revision that fails on an empty database, cannot be undone, or names nothing
  explicit fails the gate.

## Depends on

Plan 02 (trusted tests). Runs beside plans 07, 08 and 10. BE-3 precedes ENV-1. BE-6 needs
ROOT-2's move tool. BE-2 needs JOB-2 merged. BE-4 waits for TST-3 and SCR-1. JOB-3 waits for BE-4 and BE-5. BE-10 follows ENV-1 and
ENV-2b. BE-8a to BE-8d need SUP-1a's
verdicts.
