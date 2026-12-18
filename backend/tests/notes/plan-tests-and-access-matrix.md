# Plan tests, statement budgets and the platform access matrix

## Plan tests and statement budgets — `app_plan.py`, `query_budget.py`

A query-plan test imports `app_plan` (`from app_plan import ...`, never `tests.app_plan`: a second module object, refused at import). `capture(db, call)` records every statement the driver ran (SQLAlchemy `before_cursor_execute`, so `scalar(s)` and flushes too); `explain_last` / `app_explain` re-run one as `EXPLAIN (FORMAT JSON)` with its own parameters, as `POSTGRES_APP_USER` with `app.db.roles.APP_ROLE_SETTINGS`, in a rolled-back savepoint, refusing JIT and disk spills. `forced=True` (`enable_seqscan = off`) proves an index CAN serve; the default asserts the planner's own choice and needs a seeded, `ANALYZE`d table. Assert by name (`assert_index_used`, `assert_no_seq_scan`, `assert_no_sort`, `assert_scope_in_index_cond`, `index_scans`, `subplans`), never on costs. `--plan-coverage-out PATH` writes each explained statement to `PATH.<worker>.json`. Statement counts: `query_budget.count_at_two_sizes(call, db.connection(), budget=N, control=...)` fails when the logical or cursor count differs between two sizes or passes `budget`; `control(size)` must assert the response held `size` rows.

A plan test that needs thousands of rows declares `PLAN_SEED = Seed(recipe, ...)` (`from tests.fixtures.seed_cache import Seed`, the name conftest loads it under; never `fixtures.seed_cache`: a second `Seed` class, refused at import) and takes `seed_session` / `seed_handle` (`fixtures/seed_cache.py`): the recipe runs once per key into a cached `ot_seed_*` template, each module gets its own copy with the statistics, and the handle (JSON) carries the ids back. A recipe writes rows only (no files, no `tmp_path`); `defer_foreign_keys` re-adds every dropped foreign key validated. DDL on `seed_session` needs no `ddl_exclusive`. A natural-mode plan test of a hot family takes the shared library world, `PLAN_SEED = plan_worlds.LIBRARY_SEED` (import it as `plan_worlds`, like `app_plan`): 50,000 files over 52 owners, two organizations, a 20,000-account directory, speakers, segments, collections, shares, chat and sessions; `plan_worlds.indexes_led_by(db, table, column)` names the indexes the migrated schema really has.

## ⚠️ A gate test may not depend on the dev deployment's DATA, or on a fixed wall-clock budget

A gate test must seed what it asserts on and must not rest on a fixed wall-clock budget. The failure history and the rules: `backend/tests/notes/gate-tests-and-dev-data.md`.
## Platform access matrix (issue #1281)

`unit/auth/test_platform_access_matrix.py` compares `docs/security/platform-access-matrix.tsv` with
what `fixtures/platform_access_matrix.py` derives from the live route table and an AST scan of
`app/`; `api/test_support_access_matrix.py` drives the real routes (per-chokepoint grant quartet,
a no-grant leak sweep over every parameterless GET, an org-grant list-scope test, the metadata
audit test) on the `support_world` fixture. A new platform route, `.allows(` site or bypass
construction fails the unit test until the TSV is regenerated
(`scripts/build/generate-platform-access-matrix.py --write`) and its diff read. The leak sweep is only
as strong as what it seeds: when you add a tenant-content table a platform route could list, seed
a canary row for it in `_seed_tenant`.

The hand-written half is `fixtures/platform_access_matrix_tables.py`, and every table in it is
keyed so that a NEW item has no entry and shows `UNCLASSIFIED`: `CONTENT_GUARDS` (per content
route; the handler's CODE is checked against the claim, never a substring, so a docstring saying
"bypasses the schedule" cannot make a route look grant-gated, which it did for five routes),
`INLINE_ROLE_ROUTES` (routes that test the signed-in user's role inline, which the dependency
walk cannot see; the scan covers EVERY route, including ones that take the request context, and
follows a helper one call deep), and `SCOPE_WIDENER_SITES` / `REVEAL_WIDENER_SITES` with `TENANT_MARKERS` (a name
the widening function must still mention, so dropping the tenant predicate fails the unit test).
