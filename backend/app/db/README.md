# Database layer

Engine and session setup (`base.py`, `session_utils.py`), keyset paging (`keyset.py`), the migration
runner (`migrations.py`) and the repository-layer modules that own SQL. Alembic, not this package,
is the schema authority.

- [`CLAUDE.md`](CLAUDE.md): session patterns, the migration runner and the schema-change procedure.
- [`../../alembic/CLAUDE.md`](../../alembic/CLAUDE.md): writing a revision.
- SQL-layer and query-bound ratchets (what counts, how to tighten):
  [Python ratchet guards](../../../docs-site/docs/developer-guide/ratchet-guards.md#python-ratchet-guards).
