# 06 Backend code structure

- Status: planned
- Requirements: R1, R2, R12, R13, R14, R15, R16, R17 ([list](00-requirements.md))
- Depends on: 02
- Work items: BE-1, BE-2, BE-3, BE-4, BE-5, BE-6, BE-7, BE-8a, BE-8b, BE-8c, BE-8d, BE-9a, BE-9b,
  BE-9c, MIG-1

Issue #1401. Applies the maintainers' Python, API and database standards. Plan 07 owns
`backend/app/tasks/`; this plan owns the rest of `backend/app/`.

Sources: PEP 8 through ruff (<https://peps.python.org/pep-0008/>); FastAPI, "Bigger Applications"
(<https://fastapi.tiangolo.com/tutorial/bigger-applications/>); SQLAlchemy 2.0 session basics
(<https://docs.sqlalchemy.org/en/20/orm/session_basics.html>); import-linter contract types
(<https://import-linter.readthedocs.io/en/stable/contract_types.html>); mypy, "Using mypy with
an existing codebase" (<https://mypy.readthedocs.io/en/stable/existing_code.html>); Alembic on
constraint names and on `alembic check` (<https://alembic.sqlalchemy.org/en/latest/naming.html>,
<https://alembic.sqlalchemy.org/en/latest/autogenerate.html>). Layout:
[L1](00-layout-standards.md).

## Goal

After the modular rewrite, the removal of the Python engine and the database work, the backend
reads as one design: each module has one concern, nothing is dead, and the layering is enforced.

## Measured

| What | Count |
|---|---|
| `backend/app` | 1,663 Python files, 358K lines |
| Largest packages | `services` 775 files, 169K lines; `api` 263; `tasks` 119; `core` 92 |
| `services/` shape | 289 modules flat at the top level, 24 sub-packages |
| Files over 700 lines | 32 (largest hand-written: `core/constants.py` 989) |
| Layering | `import-linter` runs in pre-commit with 6 contracts. 145 recorded exceptions, 105 marked "removal planned" |
| SQL placement | `guard-sql-layer` baseline 433 lines; `guard-query-bounds` 57; `plan-coverage` 40 |
| Dead code | `guard-vulture` baseline empty; whitelist 105 names |
| Complexity | None over the limit in `backend/app`: the 16 baseline entries are all under `scripts/` (SCR-1). 2 broad `except` handlers, both in one provider module |
| Flat modules against the layout standard | `services` 289, `api/endpoints` 155, `tasks` 90 |
| Suppressions (2026-12-17) | `noqa` 72 in 41 files, `nosec` 53 in 32 files, no `type: ignore` |
| Typing | `check_untyped_defs` on; `disallow_untyped_defs` and `disallow_incomplete_defs` off |
| Migrations | 149 revisions; no naming convention, by design; `test_alembic_chain.py` pins one head and one base; a fresh database is upgraded by every throwaway-database run; no full downgrade and upgrade round trip |
| Duplicates | 20 `backend/app` files in the jscpd baseline |
| Files naming the removed engine | 60 |
| Docstring findings | 1,580 baseline lines |

The first draft proposed adding `import-linter`. It exists. The work is to burn its 105 planned
exceptions and the SQL-layer baseline, not to add a tool.

## How each standard is checked

| Standard | Check |
|---|---|
| SQL only in the repository layer | `guard-sql-layer` |
| No query per row; bounded pages; cursor paging | `guard-query-bounds` |
| An index and a plan test per query | `plan-coverage` |
| Thin handlers over services | `guard-api-boundary`, `import-linter` |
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
| 3a | BE-3, then BE-7, then BE-2, then BE-4 beside BE-5 | BE-3 rewrites imports everywhere; dead code goes before layering work; splits come last |
| 3b | BE-9a, BE-9b, BE-9c side by side (separate trees); then ENV-1 (plan 04) | SQL placement by tree |
| 3c | BE-8a, BE-8b, BE-8c, BE-8d side by side (separate trees) | Typing, docstrings and suppressions last, on code that will not move again |

### BE-1 Audit (R2)

- **Owns:** `inventory/backend.md`.
- **Steps:**
  1. Run the codebase-audit, dead-code-audit and fail-open-audit skills on a pinned commit, with
     their adversarial round.
  2. The 60 files naming the removed engine: dead adapter, live fallback, or a name only.
  3. The 105 planned layering exceptions: group by the module that must move or be inverted.
  4. Layout (L1): write the domain list `inventory/domains.tsv` from the 24 existing `services/`
     packages and the imports of the flat modules. Give every flat module of `services/` (289),
     `api/endpoints/` (155) and `core/` its domain package, and each part of a file that is to
     be split. A domain with fewer than three modules joins the domain it depends on most.
     Every tracked path under `backend/app` ends with a ledger row: `keep`, a new path or
     `DELETE` (L5). JOB-1 does the same for `tasks/`.
  5. For each of the 32 large files: one concern (leave it) or several (name the split).
  6. Endpoints with no caller or no test, for the usage guard of XL-G.
  7. The SQL-layer, query-bounds and plan-coverage baselines, grouped by module, and split into
     two halves of `services/` by entry count for BE-9a and BE-9b.
  8. Typing: the error count per package with `disallow_untyped_defs` and
     `disallow_incomplete_defs` on, for BE-8a to BE-8d. Split `services/` in two by that count.
  9. The route table (method, path, name, order) as a snapshot file, for the moves and splits.
- **Checks and guard:** n/a, read-only. The audit skills run their own adversarial round, so
  XL-3 only re-counts the numbers.
- **Done:** lists for dead code, layering, grouping, splits, usage and SQL placement, each row
  with evidence and an owner work item. Security findings go to the owner privately, not into the repo.

### BE-2 Layering exceptions (R2, R12)

- **Owns:** the modules named in BE-1's layering list; the contract ignore lists in
  `backend/pyproject.toml`.
- **Steps:** per group, move the shared function down a layer or invert the dependency; delete
  the ignore line in the same commit.
- **Checks:** `import-linter` (an unmatched ignore is an error); unit tests of the moved code.
- **Guard:** the ignore list only shrinks.
- **Done:** "removal planned" count is 0; each of the 40 other entries states why the edge is by
  design, and the phase review accepts or rejects each.

### BE-3 Split `core/constants.py` (R2)

First in phase 3a, alone: its import rewrite touches files across the tree.

- **Owns:** `backend/app/core/constants.py` and its importers (mechanical import updates).
- **Steps:** split by domain into `core/constants/<domain>.py`; no re-export module is left
  behind; update importers with one scripted rewrite.
- **Checks:** `mypy`; unit suite collection; `guard-vulture`.
- **Done:** no module over 400 lines in the package; ENV-1 of plan 04 can start.

### BE-4, BE-5 Splits by concern (R2)

- **Owns:** **BE-4** the API and storage group (`api/websockets.py`, `services/minio_service.py`,
  `models/media.py`, `auth/password_policy.py`); **BE-5** the privacy group
  (`services/erasure_ledger_service.py`, `services/gdpr_erasure_service.py`,
  `services/privacy/purge*.py`). Other files from BE-1's split list are assigned to one of the
  two by directory.
- **Steps:** write characterisation tests where a file has none (route table, wire output);
  split by the concerns BE-1 named, writing each part straight into the package BE-1 gave it;
  delete the old module; no shim.
- **Checks:** the route table equal before and after, **order included** (a route's position can
  come from import order, and a move can change it); sorted test ids equal; `openapi-snapshot`;
  `rg "patch\(['\"]<old.module>"` finds nothing after each move.
- **Guard:** `guard-file-size` soft-target report; reviewer question "one concern?".
- **Done:** each listed file is one concern.

### BE-6 Move every backend module to its domain (R1, R2, R17)

Phase 2, in the serial order, after RS-2 and before FE-2. It runs before the splits, so nothing
is moved after it is split; a file on BE-1's split list is moved whole now and split later.

- **Owns:** every path under `backend/app` with a move row (paths only), `tasks/` included; the
  module names in the `import-linter` contracts of `backend/pyproject.toml`.
- **Steps:**
  1. **Pin task names first.** For every Celery task whose module moves, add an explicit
     `name=` equal to its registered name today. Snapshot the registered task names, the route
     table and the beat schedule keys. This is one commit, before any move.
  2. Apply the ledger rows with `apply-move-map.py`, one layer per commit (`services`,
     `api/endpoints`, `tasks`, `core`): pure moves; file paths and module paths rewritten
     tree-wide.
  3. After each commit: the three snapshots are equal; `apply-move-map.py --check` finds no
     leftover reference.
- **Checks:** `import-linter`; `mypy`; unit collection with equal test ids; the snapshots;
  `openapi-snapshot`.
- **Guard:** `guard-backend-layout`, baseline empty and on the `ZERO` list; the task-name
  snapshot test stays in the unit suite.
- **Done:** no flat module is left in `services/`, `api/endpoints/` or `tasks/` (534 today); no
  task, route or schedule key changed.

### BE-7 Dead code, fail-open handlers, one search filter object (R2)

Phase 3a, after BE-3 and before BE-2: dead code is deleted before it is restructured.

- **Owns:** the files on BE-1's dead and fail-open lists; the search leg modules;
  `scripts/guards/vulture_whitelist.py`; `backend/tests/unit/overload_swallow_allowlist.txt`.
- **Steps:** delete dead code with the guards for decorators, string dispatch and `__all__`,
  to a fixed point (a deletion can expose more); fix each fail-open handler so an outage is not
  an empty result, one failing test first per site; replace the repeated search filter argument
  list with one typed object; merge the 20 duplicated blocks; apply SUP-1's verdict to each
  whitelist name and each swallow-allowlist entry; give each endpoint in the usage baseline a
  caller and a test, or delete it.
- **Checks:** unit tests for each fixed handler (the outage case); `guard-duplicates --tighten`;
  `guard-vulture`.
- **Guard:** the broad-except, duplicates and endpoint-usage baselines.
- **Done:** both lists empty; `broad_except.txt` empty; no `backend/app` entry in the duplicates
  baseline (20 today); the endpoint-usage baseline empty.

### BE-8a to BE-8d Typing, docstrings and suppressions, by tree (R12, R15, R16)

Phase 3c: last, so nothing is annotated that is about to move or be deleted. Four work items
with separate trees:

| Work item | Tree | Docstring entries today |
|---|---|---|
| BE-8a | `core`, `db`, `models`, `schemas`, `utils`, `middleware`, `auth`, the small packages, and `backend/alembic` | 458 |
| BE-8b | `api` | 218 |
| BE-8c, BE-8d | The two halves of `services` from BE-1 | 456 |

- **Owns:** the Python files of its tree. BE-8a also owns the `[tool.mypy]` tables of the root
  `pyproject.toml`; the others hand it the package names to add.
- **Steps:**
  1. Read the mypy page on existing codebases. Turn `disallow_untyped_defs` and
     `disallow_incomplete_defs` on for the tree and fix what is reported. Never widen to `Any`;
     an annotation that tells the checker what an untyped library returns is allowed.
  2. Write the missing docstrings (Google style); `guard-docstrings --tighten`.
  3. Apply SUP-1's verdict to every `noqa`, `nosec`, `fmt: skip` and `pragma: no cover` in the
     tree: fix the code, or keep the comment with its reason.
  4. Burn the entries of any ruff family PY-1 left as a ratchet for this tree.
  5. BE-8a: make the two options global for `backend/app` once all four trees are clean, and
     replace the blanket `ignore_errors` for Alembic revisions with a list of the shipped ones.
- **Checks:** `mypy`; the unit tests of the tree; `guard-hidden-mypy`.
- **Guard:** the docstring and suppression-count baselines; the global mypy options.
- **Done:** no entry of the tree is left in `docstrings.txt` or the suppression counts; the two
  options are on for all of `backend/app` (tests are exempt from `disallow_untyped_defs`).

### BE-9a, BE-9b, BE-9c SQL placement baselines to zero (R2, R12, R15)

Phase 3b. Three work items with separate trees: **BE-9a** and **BE-9b** the two halves of
`services` (266 `sql_layer` entries, 51 `query_bounds`, 34 `plan_coverage`), **BE-9c** the rest
of `backend/app` but tasks (94, 4 and 6). Tasks are JOB-4 (plan 07).
`services/system_settings_service.py` is ENV-1's and is left to it.

- **Owns:** the modules of its tree listed in the three baselines, and the repository modules
  they gain.
- **Steps:** by module group from BE-1: move each statement into the domain's repository module
  ([L1](00-layout-standards.md) rule 3), behaviour unchanged; give each page a total order and
  each read a bound; add the plan test each query lacks. `--tighten` after each group. A site
  that cannot move without a design change is listed for the phase review, not baselined again.
- **Checks:** the unit tests of the touched repositories; `guard-sql-layer`, `guard-query-bounds`,
  `plan-coverage`. Plan tests against a real database are pending the full test run.
- **Guard:** the three baselines.
- **Done:** the three baseline files have no entry of the tree. When JOB-4 is done too, all
  three are empty and on the `ZERO` list.

### MIG-1 Migration gate (R13, R18)

Phase 0. Sources: the Alembic pages cited above.

- **Owns:** `scripts/guards/check_migration_safety.py` and its allowlist; new
  `backend/tests/integration/test_migrations.py`, ported from the shared standards kit's
  template and adapted (no `op.f()` assertion; the round trip goes back to the last release,
  not to base, because some downgrades refuse by design); new
  `backend/tests/fixtures/released_schemas/` (schema dumps of v0.6.0 and v0.6.1, no data).
- **Steps:**
  1. **Fresh database.** A test that upgrades an empty database to head, then runs
     `alembic check` so the models and the migrated schema agree.
  2. **Round trip.** From head, downgrade to the revision the last release shipped, then
     upgrade to head again; the schema is equal. A downgrade that refuses by design (a
     destructive one) is listed with its reason and skipped by name.
  3. **Upgrade from a release.** Restore each released schema dump, upgrade to head, compare
     with a fresh head. This is the database-tier twin of Scenario B.
  4. **Names.** The models use no naming convention, so the `op.f()` rule of other projects
     does not apply. Add a rule to the guard: every constraint and index a new revision
     creates has an explicit name, so no database invents one.
  5. **Frozen revisions.** Add a rule: a revision imports nothing from `app`, so a later change
     to the application cannot change what a shipped revision does. Today's hits go to the
     `applied-history` class of the allowlist; new revisions fail.
  6. Hand the hook stanza changes to XL-W; add the tests to the `db` tier of
     `scripts/guards/tiers.toml` (TST-7).
- **Checks:** each test fails on a planted revision (an unnamed constraint; a downgrade that
  leaves a column behind); the guard's tests.
- **Guard:** `guard-migration-safety`; the three tests, marked `integration` and
  `ddl_exclusive`, run in the database tier of every full run.
- **Done:** a revision that fails on an empty database, cannot be undone, or names nothing
  explicit fails the gate.

## Depends on

Plan 02 (trusted tests). Runs beside plans 07, 08 and 10. BE-3 precedes ENV-1. BE-6 needs
ROOT-2's move tool. BE-8a to BE-8d need SUP-1's verdicts.
