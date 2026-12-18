"""The migration chain on real, empty databases: fresh, round trip, and upgrade from a release.

Ported from the shared standards kit's ``templates/alembic/test_migrations.py`` and adapted:

* **Fresh database.** An empty database goes to head through the runner the release uses
  (``python -m app.startup.migrate --no-seed``, i.e. ``app.db.migrations.run_migrations``, which
  also builds the indexes no revision creates), then the model-vs-schema drift is checked with
  ``scripts/guards/check-schema-drift.py``'s own comparison, gated on the categories
  ``tests/unit/tooling/test_schema_drift.py`` gates. Not ``alembic check``: its diff is never empty here
  (about 800 naming differences; ``backend/alembic/env.py``).
* **Round trip.** From head down to the revision the last release shipped, then up again; the
  schema at the floor must equal that release's own schema, and the schema back at head must
  equal the one before. Not down to base: the plan keeps destructive downgrades free to refuse.
* **Upgrade from a release.** Each released schema dump (``fixtures/released_schemas``) is
  restored and brought to head through the runner; the result must equal a fresh head. The
  database-tier twin of the release rehearsal's Scenario B. A database with no
  ``alembic_version`` is ``test_schema_detection_untracked_legacy_db.py``'s, not repeated here.

What the kit's other tests became here: one head and one base are
``tests/unit/db/test_alembic_chain.py``; "revisions import no application code" and explicit
names are rules R8 and R7 of ``scripts/guards/check_migration_safety.py`` (a static check needs
no database); ``op.f()`` does not apply, the models use no naming convention by design.

Every database here is a private scratch database (``tests/unit/support/_migration_scratch.py``,
``ot_<tag>_<hex>_test``, dropped ``WITH (FORCE)`` afterwards, swept by ``./opentr.sh
test-cleanup`` if a run dies). Its schema changes lock nothing any other worker uses, so the
tests carry no ``ddl_exclusive`` (``tests/notes/ddl-isolation-lock.md``; the marker acts only
through ``db_session``, which these tests do not take). Run them on their own server with
``scripts/test/run-backend-tests.sh --throwaway-db tests/integration/test_migrations.py -m integration``.

The released dumps are ``pg_dump --schema-only --no-owner --no-privileges`` of a throwaway
Postgres migrated by each tag's own Alembic, plus the one ``alembic_version`` row. They are
stored as ``.sql.txt`` because they are generated data: the SQL linter reads authored SQL.
"""

from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.core.config import settings
from tests.fixtures.db_template import run_migrate_step
from tests.unit.support._migration_detection import _chain_order
from tests.unit.support._migration_scratch import scratch_database
from tests.unit.tooling._catalog_text import canonical_array_casts

pytestmark = pytest.mark.integration

_BACKEND = Path(__file__).resolve().parents[2]
_RELEASED = _BACKEND / "tests" / "fixtures" / "released_schemas"
_DRIFT_SCRIPT = _BACKEND.parent / "scripts" / "guards" / "check-schema-drift.py"
#: The categories ``tests/unit/tooling/test_schema_drift.py`` gates (a missing table or column raises at
#: runtime; index and constraint names differ by design, see ``check-schema-drift.py``).
_GATED_DRIFT = ("tables", "columns")
#: Each test runs the whole chain once or twice; the suite default of 300 s is one migrate step.
_TEST_TIMEOUT_S = 900
_STEP_TIMEOUT_S = 300
_VERSION_ROW = re.compile(r"^INSERT INTO public\.alembic_version VALUES \('([a-z0-9_]+)'\);$", re.M)
#: psql meta-commands pg_dump 17.6+ writes around a plain dump (``--restrict-key``); the only
#: backslash lines a schema-only dump holds. Anything else is a dump this loader cannot replay.
_PSQL_META = re.compile(r"^\\(?:restrict|unrestrict) [A-Za-z0-9]+$")

#: Revisions above the last release whose downgrade refuses by design on an EMPTY database,
#: with the reason; the round trip then stops above the highest one. None today: v498 and v499
#: refuse only while consent records or data subject requests exist, and the round trip's
#: database holds none.
REFUSING_DOWNGRADES: dict[str, str] = {}

#: One catalog query per kind of schema object, each row one comparable line. ``alembic_version``
#: is bookkeeping (``check-schema-drift.py`` excludes it too); its row is compared on its own.
_SNAPSHOT_SQL = {
    "columns": """
        SELECT table_name || '.' || column_name || ' ' || udt_name
            || ' nullable=' || is_nullable || ' default=' || coalesce(column_default, '-')
            || ' len=' || coalesce(character_maximum_length::text, '-')
            || ' num=' || coalesce(numeric_precision::text, '-') || ','
            || coalesce(numeric_scale::text, '-')
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name <> 'alembic_version'
    """,
    "constraints": """
        SELECT conrelid::regclass::text || ' ' || conname || ' ' || pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace
          AND conrelid::regclass::text <> 'alembic_version'
    """,
    "indexes": """
        SELECT indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'
    """,
    "triggers": """
        SELECT tgrelid::regclass::text || ' ' || pg_get_triggerdef(oid)
        FROM pg_trigger WHERE NOT tgisinternal
    """,
    "function_signatures": """
        SELECT oid::regprocedure::text FROM pg_proc
        WHERE pronamespace = 'public'::regnamespace AND prokind IN ('f', 'p')
    """,
    "function_bodies": """
        SELECT pg_get_functiondef(oid) FROM pg_proc
        WHERE pronamespace = 'public'::regnamespace AND prokind IN ('f', 'p')
    """,
    "views": "SELECT viewname || ' ' || definition FROM pg_views WHERE schemaname = 'public'",
    "sequences": """
        SELECT sequencename || ' ' || data_type::text || ' ' || increment_by
        FROM pg_sequences WHERE schemaname = 'public'
    """,
    "enums": """
        SELECT t.typname || ' ' || string_agg(e.enumlabel, ',' ORDER BY e.enumsortorder)
        FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
        WHERE t.typnamespace = 'public'::regnamespace GROUP BY t.typname
    """,
    "extensions": "SELECT extname FROM pg_extension",
}
Snapshot = dict[str, frozenset[str]]
#: Kinds whose text Postgres decompiles from a stored parse tree (defaults, CHECK expressions,
#: index predicates, trigger conditions, view queries), so a dump and restore can re-spell it.
_DECOMPILED = frozenset(("columns", "constraints", "indexes", "triggers", "views"))

#: Kinds compared at the round trip's floor against the release's own dump. ``indexes`` is a
#: subset check there: the runner builds indexes no revision owns (``_retry_concurrent_indexes``)
#: and no downgrade removes, and the dump was made by bare ``alembic upgrade``, without them.
#: Function bodies are source text a downgrade may re-spell; their signatures are compared.
_FLOOR_KINDS = tuple(k for k in _SNAPSHOT_SQL if k not in ("indexes", "function_bodies"))


@functools.cache
def _releases() -> tuple[tuple[str, Path, str], ...]:
    """``(version, dump, revision it shipped)`` for every released dump, oldest first."""
    found = []
    for dump in _RELEASED.glob("v*.sql.txt"):
        version = dump.name.removesuffix(".sql.txt")
        rows = _VERSION_ROW.findall(dump.read_text(encoding="utf-8"))
        assert len(rows) == 1, f"{dump.name}: expected one alembic_version row, found {rows}"
        found.append((version, dump, rows[0]))
    found.sort(key=lambda r: tuple(int(p) for p in r[0].lstrip("v").split(".")))
    assert found, f"no released schema dumps in {_RELEASED}"
    return tuple(found)


def _round_trip_floor() -> str:
    """The revision of the last release, or above the highest refusing downgrade over it."""
    order = _chain_order()
    floor = _releases()[-1][2]
    assert floor in order, f"the last release's revision {floor} is not in the chain"
    above = order[order.index(floor) + 1 :]
    stale = sorted(set(REFUSING_DOWNGRADES) - set(above))
    assert not stale, f"REFUSING_DOWNGRADES names revisions not above {floor}: {stale}"
    refusing = [rev for rev in above if rev in REFUSING_DOWNGRADES]
    return refusing[-1] if refusing else floor


def _child_env(engine: Engine) -> dict[str, str]:
    """This process's environment with every database URL pointed at ``engine``'s database."""
    name = engine.url.database
    assert name, "a scratch engine always names its database"

    def on(url: str) -> str:
        return make_url(url).set(database=name).render_as_string(hide_password=False)

    return {
        **os.environ,
        "POSTGRES_DB": name,
        "DATABASE_URL": on(settings.DATABASE_URL),
        "MIGRATION_DATABASE_URL": on(settings.MIGRATION_DATABASE_URL),
    }


def _migrate(engine: Engine) -> None:
    """The release's migrate step on ``engine``'s database (schema only, no seed)."""
    run_migrate_step(
        engine.url.database or "", settings.DATABASE_URL, settings.MIGRATION_DATABASE_URL
    )


def _alembic(engine: Engine, *args: str) -> None:
    """``python -m alembic <args>`` on ``engine``'s database, in a child process as production runs
    it: ``env.py`` resolves the URL from the environment, not from this process's settings."""
    done = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=_BACKEND,
        env=_child_env(engine),
        capture_output=True,
        text=True,
        timeout=_STEP_TIMEOUT_S,
        check=False,
    )
    assert done.returncode == 0, f"alembic {' '.join(args)} failed:\n{done.stderr[-4000:]}"


def _restore(engine: Engine, dump: Path) -> None:
    """Replay a plain schema dump (minus its psql meta-commands) into ``engine``'s database.

    On a private ``NullPool`` connection: the dump sets ``search_path`` to empty for its session,
    which must not leak into the connections the snapshot reads with.
    """
    lines = dump.read_text(encoding="utf-8").splitlines()
    meta = [line for line in lines if line.startswith("\\")]
    assert meta, f"{dump.name}: no \\restrict line; not a pg_dump 17 plain dump"
    unknown = [line for line in meta if not _PSQL_META.match(line)]
    assert not unknown, f"{dump.name}: psql meta-commands this loader cannot replay: {unknown}"
    sql = "\n".join(line for line in lines if not line.startswith("\\"))
    restore = create_engine(engine.url, poolclass=NullPool)
    try:
        raw = restore.raw_connection()
        try:
            cursor = raw.cursor()
            try:
                # No parameters: the driver sends the text as is, ``%`` included.
                cursor.execute(sql)
            finally:
                cursor.close()
            raw.commit()
        finally:
            raw.close()
    finally:
        restore.dispose()


def _snapshot(engine: Engine) -> Snapshot:
    """Every comparable schema fact of ``engine``'s database, by kind.

    Decompiled expressions are read in their created form: a database restored from a dump
    spells a literal ``IN`` list differently (``tests/unit/tooling/_catalog_text.py``).
    """
    with engine.connect() as conn:
        snap = {
            kind: frozenset(
                canonical_array_casts(line) if kind in _DECOMPILED else line
                for line in conn.execute(text(sql)).scalars()
            )
            for kind, sql in _SNAPSHOT_SQL.items()
        }
    assert snap["columns"], "the snapshot read no columns: wrong database or wrong schema"
    return snap


def _version(engine: Engine) -> str:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    assert len(rows) == 1, f"alembic_version holds {rows}"
    return str(rows[0])


def _differences(
    left: Snapshot, right: Snapshot, kinds: tuple[str, ...], names: tuple[str, str]
) -> list[str]:
    """Readable lines for every fact one side has and the other lacks, ten per kind and side."""
    out: list[str] = []
    for kind in kinds:
        for name, extra in (
            (names[0], left[kind] - right[kind]),
            (names[1], right[kind] - left[kind]),
        ):
            listed = sorted(extra)
            out.extend(f"{kind}: only in {name}: {line}" for line in listed[:10])
            if len(listed) > 10:
                out.append(f"{kind}: only in {name}: ... and {len(listed) - 10} more")
    return out


@pytest.fixture(scope="module")
def fresh_head() -> Iterator[tuple[Engine, Snapshot]]:
    """An empty database brought to head by the release's migrate step, and its snapshot."""
    with scratch_database("migfresh") as engine:
        _migrate(engine)
        yield engine, _snapshot(engine)


@pytest.mark.timeout(_TEST_TIMEOUT_S)
def test_an_empty_database_reaches_head_with_no_drift(fresh_head):
    engine, snap = fresh_head
    assert _version(engine) == _chain_order()[-1]
    assert snap["indexes"], "the fresh head has no index at all"

    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location('schema_drift', sys.argv[1])\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "print(json.dumps(mod.classify(mod.collect_diffs())))\n",
            str(_DRIFT_SCRIPT),
        ],
        cwd=_BACKEND,
        env=_child_env(engine),
        capture_output=True,
        text=True,
        timeout=_STEP_TIMEOUT_S,
        check=False,
    )
    assert done.returncode == 0, f"the drift comparison failed:\n{done.stderr[-4000:]}"
    grouped: dict[str, list[str]] = json.loads(done.stdout.strip().splitlines()[-1])
    gated = {key: items for key, items in grouped.items() if key.split(":")[0] in _GATED_DRIFT}
    assert gated == {}, f"models and the migrated schema disagree: {json.dumps(gated, indent=2)}"


@pytest.mark.timeout(_TEST_TIMEOUT_S)
def test_head_down_to_the_last_release_and_back_is_the_same_schema():
    floor = _round_trip_floor()
    release_version, release_dump, release_revision = _releases()[-1]
    with scratch_database("migtrip") as engine, scratch_database("migtripref") as reference:
        _migrate(engine)
        before = _snapshot(engine)

        _alembic(engine, "downgrade", floor)
        assert _version(engine) == floor
        if floor == release_revision:
            _restore(reference, release_dump)
            released = _snapshot(reference)
            at_floor = _snapshot(engine)
            problems = _differences(
                at_floor, released, _FLOOR_KINDS, ("downgraded", release_version)
            )
            problems += [
                f"indexes: {release_version} has it, the downgrade lost it: {line}"
                for line in sorted(released["indexes"] - at_floor["indexes"])
            ]
            assert not problems, (
                f"downgrading to {floor} does not give {release_version}'s schema:\n"
                + "\n".join(problems)
            )

        _migrate(engine)
        after = _snapshot(engine)
        assert _version(engine) == _chain_order()[-1]
    problems = _differences(before, after, tuple(_SNAPSHOT_SQL), ("first head", "head again"))
    assert not problems, f"down to {floor} and back changed the schema:\n" + "\n".join(problems)


@pytest.mark.timeout(_TEST_TIMEOUT_S)
@pytest.mark.parametrize("release", [r[0] for r in _releases()])
def test_a_released_schema_upgrades_to_the_fresh_head(fresh_head, release):
    _engine, fresh = fresh_head
    _version_name, dump, revision = next(r for r in _releases() if r[0] == release)
    with scratch_database("migrel") as engine:
        _restore(engine, dump)
        assert _version(engine) == revision
        _migrate(engine)
        assert _version(engine) == _chain_order()[-1]
        upgraded = _snapshot(engine)
    problems = _differences(
        upgraded, fresh, tuple(_SNAPSHOT_SQL), (f"upgraded {release}", "fresh head")
    )
    assert not problems, f"{release} upgraded to head differs from a fresh head:\n" + "\n".join(
        problems
    )
