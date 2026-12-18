"""``check_migration_safety.py`` rules R7 (explicit names) and R8 (frozen revisions).

R7: every constraint and index a revision creates carries an explicit name, so no database
invents one (Alembic 1.20.1, "The Importance of Naming Constraints": a later drop needs the
name; PostgreSQL 17, CREATE INDEX: "If the name is omitted, PostgreSQL chooses a suitable
name"). The models use no naming convention, so ``op.f()`` is not the fix here: the name is
spelled out. R8: a revision imports only ``alembic``, ``sqlalchemy`` and the standard library,
so a later change to the application cannot change what a shipped revision does.

The R1-R6 tests live in ``tests/unit/tooling/test_guard_migration_safety.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._guard_harness import load_guard

guard = load_guard("check_migration_safety.py")

PROBE = "v999_probe.py"
LOCK = "    op.execute(\"SET LOCAL lock_timeout = '30s'\")\n"


def _revision(upgrade: str, downgrade: str = "    pass\n", head: str = "") -> str:
    return f"{head}def upgrade():\n{LOCK}{upgrade}\ndef downgrade():\n{downgrade}"


def _sql(stmt: str) -> str:
    return _revision(f"    op.execute({stmt!r})\n")


def _repo(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "backend" / "alembic" / "versions" / PROBE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return tmp_path


def _hits(tmp_path: Path, text: str, rule: str) -> int:
    """How many ``rule`` findings the guard's scan reports for one planted revision."""
    found: dict[str, int] = guard.scan(_repo(tmp_path, text))
    return found.get(f"backend/alembic/versions/{PROBE}::{rule}", 0)


# --- R7: names ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad", "good", "hits"),
    [
        ("CREATE INDEX ON t (c)", "CREATE INDEX ix_t_c ON t (c)", 1),
        (
            "CREATE UNIQUE INDEX CONCURRENTLY ON t (c)",
            "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_t_c ON t (c)",
            1,
        ),
        (
            "CREATE TABLE IF NOT EXISTS t (id SERIAL PRIMARY KEY, n TEXT)",
            "CREATE TABLE IF NOT EXISTS t (id SERIAL CONSTRAINT t_pkey PRIMARY KEY, n TEXT)",
            1,
        ),
        (
            "CREATE TABLE t (id INTEGER, u UUID NOT NULL UNIQUE,"
            " p INTEGER REFERENCES parent(id) ON DELETE CASCADE, CHECK (id > 0))",
            "CREATE TABLE t (id INTEGER, u UUID NOT NULL CONSTRAINT t_u_key UNIQUE,"
            " p INTEGER CONSTRAINT t_p_fkey REFERENCES parent(id) ON DELETE CASCADE,"
            " CONSTRAINT ck_t_id CHECK (id > 0))",
            3,
        ),
        (
            'CREATE TABLE "t" (a INTEGER, b INTEGER, PRIMARY KEY (a, b))',
            'CREATE TABLE "t" (a INTEGER, b INTEGER, CONSTRAINT t_pkey PRIMARY KEY (a, b))',
            1,
        ),
        (
            "ALTER TABLE t ADD COLUMN p INTEGER REFERENCES parent(id)",
            "ALTER TABLE t ADD COLUMN p INTEGER CONSTRAINT t_p_fkey REFERENCES parent(id)",
            1,
        ),
        ("ALTER TABLE t ADD UNIQUE (c)", "ALTER TABLE t ADD CONSTRAINT uq_t_c UNIQUE (c)", 1),
        (
            "ALTER TABLE t ADD FOREIGN KEY (p) REFERENCES parent (id) NOT VALID",
            "ALTER TABLE t ADD CONSTRAINT fk_t_p FOREIGN KEY (p) REFERENCES parent (id) NOT VALID",
            1,
        ),
        (
            "ALTER TABLE t ADD COLUMN c INTEGER, ADD CHECK (c > 0) NOT VALID",
            "ALTER TABLE t ADD COLUMN c INTEGER, ADD CONSTRAINT ck_t_c CHECK (c > 0) NOT VALID",
            1,
        ),
        ("ALTER TABLE t ADD c INTEGER UNIQUE", "ALTER TABLE t ADD c INTEGER", 1),
    ],
)
def test_r7_sql_fires_on_an_unnamed_object_and_not_on_a_named_one(tmp_path, bad, good, hits):
    assert _hits(tmp_path, _sql(bad), "R7") == hits
    assert _hits(tmp_path, _sql(good), "R7") == 0


def test_r7_ignores_keywords_inside_string_literals_and_column_names(tmp_path):
    stmt = (
        "CREATE TABLE t (id INTEGER CONSTRAINT t_pkey PRIMARY KEY,"
        " unique_key TEXT DEFAULT 'unique', check_mode TEXT,"
        " CONSTRAINT ck_t_mode CHECK (check_mode IN ('primary key', 'references')))"
    )
    assert _hits(tmp_path, _sql(stmt), "R7") == 0


@pytest.mark.parametrize(
    ("bad", "good"),
    [
        ("op.create_index(None, 't', ['c'])", "op.create_index('ix_t_c', 't', ['c'])"),
        ("op.create_index(None, 't', ['c'])", "op.create_index(op.f('ix_t_c'), 't', ['c'])"),
        (
            "op.create_unique_constraint(None, 't', ['c'])",
            "op.create_unique_constraint('uq_t_c', 't', ['c'])",
        ),
        (
            "op.create_foreign_key(None, 't', 'parent', ['p'], ['id'])",
            "op.create_foreign_key('fk_t_p', 't', 'parent', ['p'], ['id'])",
        ),
        (
            "op.create_check_constraint(constraint_name=None, table_name='t', condition='c > 0')",
            "op.create_check_constraint('ck_t_c', 't', 'c > 0')",
        ),
        (
            "op.add_column('t', sa.Column('u', sa.String(), unique=True))",
            "op.add_column('t', sa.Column('u', sa.String(), unique=True, index=True))",
        ),
        (
            "op.add_column('t', sa.Column('p', sa.Integer(), sa.ForeignKey('parent.id')))",
            "op.add_column('t', sa.Column('p', sa.Integer(), sa.ForeignKey('parent.id', name='fk_t_p')))",
        ),
        (
            "op.create_table('t', sa.Column('id', sa.Integer(), primary_key=True))",
            "op.create_table('t', sa.Column('id', sa.Integer(), primary_key=True),"
            " sa.PrimaryKeyConstraint('id', name='t_pkey'))",
        ),
        (
            "op.create_table('t', sa.Column('u', sa.Integer()), sa.UniqueConstraint('u'))",
            "op.create_table('t', sa.Column('u', sa.Integer()), sa.UniqueConstraint('u', name='uq'),"
            " sa.CheckConstraint('u > 0', 'ck_t_u'), sa.Index('ix_t_u', 'u'))",
        ),
    ],
)
def test_r7_op_and_sqlalchemy_forms(tmp_path, bad, good):
    assert _hits(tmp_path, _revision(f"    {bad}\n"), "R7") == 1
    assert _hits(tmp_path, _revision(f"    {good}\n"), "R7") == 0


def test_r7_an_index_named_by_sqlalchemy_is_named(tmp_path):
    """``index=True`` gets SQLAlchemy's own ``ix_<table>_<column>``, not a database's choice."""
    src = _revision("    op.add_column('t', sa.Column('c', sa.Integer(), index=True))\n")
    assert _hits(tmp_path, src, "R7") == 0


def test_r7_counts_the_downgrade_too(tmp_path):
    """A downgrade that re-creates a dropped constraint must name it as well."""
    src = _revision("    pass\n", downgrade="    op.execute('CREATE INDEX ON t (c)')\n")
    assert _hits(tmp_path, src, "R7") == 1


# --- R8: frozen revisions ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "from app.db import object_key_indexes\n",
        "import app.core.config\n",
        "import psycopg2\n",
        "from . import sibling\n",
    ],
)
def test_r8_fires_on_an_import_outside_alembic_sqlalchemy_and_the_stdlib(tmp_path, line):
    assert _hits(tmp_path, _revision("    pass\n", head=line), "R8") == 1


def test_r8_fires_on_an_import_inside_a_function_and_a_dynamic_import(tmp_path):
    inside = _revision("    from app.models import user\n")
    dynamic = _revision("    importlib.import_module('app.models')\n", head="import importlib\n")
    assert _hits(tmp_path, inside, "R8") == 1
    assert _hits(tmp_path, dynamic, "R8") == 1


def test_r8_allows_alembic_sqlalchemy_and_the_standard_library(tmp_path):
    head = (
        "from __future__ import annotations\n"
        "import json\nimport os.path\n"
        "import sqlalchemy as sa\nfrom sqlalchemy.dialects import postgresql\n"
        "from alembic import op\n"
    )
    assert _hits(tmp_path, _revision("    pass\n", head=head), "R8") == 0


# --- command line ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "planted",
    [_sql("ALTER TABLE t ADD UNIQUE (c)"), _revision("    pass\n", head="from app import x\n")],
)
def test_a_planted_revision_fails_the_guard_and_its_fix_passes(tmp_path, planted, capsys):
    root = _repo(tmp_path, planted)
    (root / "baseline.txt").write_text("")
    argv = ["--root", str(root), "--baseline", str(root / "baseline.txt")]
    assert guard.main(argv) == 1
    assert f"versions/{PROBE}::R" in capsys.readouterr().err
    _repo(tmp_path, _revision("    pass\n"))
    assert guard.main(argv) == 0
