# 06 Backend code structure

- Status: planned
- Requirements: R1, R2, R12, R13, R14 ([list](00-requirements.md))
- Depends on: 02
- Work items: BE-1, BE-2, BE-3, BE-4, BE-5, BE-6, BE-7, BE-8, BE-9

Issue #1401. Applies the maintainers' Python, API and database standards. Plan 07 owns
`backend/app/tasks/`; this plan owns the rest of `backend/app/`.

Sources: PEP 8 through ruff (<https://peps.python.org/pep-0008/>); FastAPI, "Bigger Applications"
(<https://fastapi.tiangolo.com/tutorial/bigger-applications/>); SQLAlchemy 2.0 session basics
(<https://docs.sqlalchemy.org/en/20/orm/session_basics.html>); import-linter contract types
(<https://import-linter.readthedocs.io/en/stable/contract_types.html>).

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
| Dead code | `guard-vulture` baseline empty |
| Complexity | 16 functions over the limit; 2 files with broad `except` |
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

## Work items

BE-1 in phase 1. BE-2 to BE-8 in phase 3; each owns different files.

### BE-1 Audit (R2)

- **Owns:** `inventory/backend.md`.
- **Steps:**
  1. Run the codebase-audit, dead-code-audit and fail-open-audit skills on a pinned commit, with
     their adversarial round.
  2. The 60 files naming the removed engine: dead adapter, live fallback, or a name only.
  3. The 105 planned layering exceptions: group by the module that must move or be inverted.
  4. `services/`: name the target package for each of the 289 flat modules, from their imports,
     and for each part of a file that is to be split. A module moves only if at least three
     others share its domain.
  5. For each of the 32 large files: one concern (leave it) or several (name the split).
  6. Endpoints with no caller or no test, for the usage guard of XL-G.
  7. The SQL-layer, query-bounds and plan-coverage baselines, grouped by module for BE-9.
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
- **Done:** "removal planned" count is 0.

### BE-3 Split `core/constants.py` (R2)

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
- **Checks:** route table and sorted test ids equal before and after; `openapi-snapshot`.
- **Guard:** `guard-file-size` soft-target report; reviewer question "one concern?".
- **Done:** each listed file is one concern.

### BE-6 Group unsplit `services/` modules by domain (R1, R2)

Runs before BE-4 and BE-5, so nothing is moved after it is split.

- **Owns:** the `services/` modules on BE-1's grouping list that are **not** on its split list
  (paths only).
- **Steps:** apply the list through the move ledger and `apply-move-map.py`; pure moves.
- **Checks:** `import-linter`; `mypy`; unit collection.
- **Guard:** a ratchet on the count of flat modules in `services/`.
- **Done:** flat modules at most half of 289.

### BE-7 Dead code, fail-open handlers, one search filter object (R2)

- **Owns:** the files on BE-1's dead and fail-open lists that no other BE work item owns; the search
  leg modules.
- **Steps:** delete dead code with the guards for decorators, string dispatch and `__all__`; fix
  each fail-open handler so an outage is not an empty result; replace the repeated search filter
  argument list with one typed object.
- **Checks:** unit tests for each fixed handler (the outage case); `guard-duplicates --tighten`.
- **Guard:** the broad-except and duplicates baselines shrink.
- **Done:** both lists empty; `backend/app` duplicates baseline at most half of 20.

### BE-8 Typing and docstrings (R12)

- **Owns:** `backend/pyproject.toml` mypy overrides; annotations across `backend/app`.
- **Steps:** turn on strict options one package at a time, smallest first; fix, never widen to
  `Any`; burn docstring findings in the packages touched.
- **Guard:** a list of strict packages that only grows; the docstring baseline shrinks.
- **Done:** `core`, `db`, `models`, `schemas` and `utils` are strict.

### BE-9 SQL placement baselines (R2, R12)

- **Owns:** the modules listed in the `sql_layer` (433 lines), `query_bounds` (57) and
  `plan_coverage` (40) baselines that no other BE work item owns at the time; the three baseline
  files.
- **Steps:** by module group from BE-1: move each statement into the repository layer; give each
  page a total order and each read a bound; add the plan test each query lacks. `--tighten`
  after each group.
- **Checks:** the unit tests of the touched repositories; `guard-sql-layer`, `guard-query-bounds`,
  `plan-coverage`. Plan tests against a real database are pending the full test run.
- **Guard:** the three baselines only shrink.
- **Done:** `query_bounds` and `plan_coverage` are empty; `sql_layer` is at most half of 433, with
  the rest listed by module for the next release.

## Depends on

Plan 02 (trusted tests). Runs beside plans 07, 08 and 10. BE-3 precedes ENV-1.
