# Alembic migrations

The migration chain in `versions/` is the sole authority for the PostgreSQL schema. It starts at
`v010_baseline` and runs automatically on dev backend startup; production applies it with
`alembic upgrade head`.

- [`CLAUDE.md`](CLAUDE.md): how to write a revision (naming, constraints, value lists, round trips).
- [`../app/db/CLAUDE.md`](../app/db/CLAUDE.md): the migration runner and the schema-change procedure.
- [`env.py`](env.py) and [`script.py.mako`](script.py.mako): the environment and the revision template.
