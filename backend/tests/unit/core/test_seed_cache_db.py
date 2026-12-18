"""A seeded module's copy comes from a cached template, built once, with its constraints and
statistics intact.

``fixtures/seed_cache.py`` is unit-tested against fakes (``test_seed_cache.py``); this is the
real-server half. It needs Postgres with CREATE DATABASE rights, as every DB-backed test here
does (the dev stack, a ``--fresh`` stack or ``run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tests.fixtures import seed_cache as sc
from tests.fixtures.db_locks import register_private_engine
from tests.fixtures.db_session_support import add_user
from tests.fixtures.db_template import ConnectionAdmin
from tests.fixtures.db_template import _admin_engine
from tests.fixtures.db_template import clone

pytestmark = pytest.mark.unit

_FILES = 3
_SPEAKERS_PER_FILE = 10
#: Made at import time: the recipe hands it back through the handle (the hazard the handle is for).
_SALT = uuid.uuid4().hex[:8]


def _seed(conn: Connection) -> dict[str, Any]:
    with Session(bind=conn) as session:
        user_id = add_user(session, kind="user").id
    files = [
        row[0]
        for row in conn.execute(
            text(
                "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
                "content_type) SELECT gen_random_uuid(), :u, 'seed' || n, 'seed/' || :salt || "
                "'/' || n, 1, 'audio/wav' FROM generate_series(1, :n) n RETURNING id"
            ),
            {"u": user_id, "salt": _SALT, "n": _FILES},
        )
    ]
    conn.execute(
        text(
            "INSERT INTO speaker (user_id, media_file_id, name) "
            "SELECT :u, f, 'S' || s FROM unnest(CAST(:files AS integer[])) f, "
            "generate_series(1, :per) s"
        ),
        {"u": user_id, "files": files, "per": _SPEAKERS_PER_FILE},
    )
    return {"user": user_id, "files": sorted(files), "salt": _SALT}


PLAN_SEED = sc.Seed(_seed, defer_foreign_keys=("speaker",), sources=(add_user,))

_SPEAKER_FKS = text(
    "SELECT conname, pg_get_constraintdef(oid), convalidated FROM pg_constraint "
    "WHERE contype = 'f' AND (conrelid = 'speaker'::regclass OR confrelid = 'speaker'::regclass) "
    "ORDER BY conname"
)


def _ready(ddl_template: str) -> sc.SeedTemplate:
    """``ensure_seed`` once more, as a second module with the same recipe would call it."""
    from app.core.config import settings

    admin = _admin_engine(settings.MIGRATION_DATABASE_URL)
    try:
        with admin.connect() as conn:

            def must_not_build(database: str) -> dict[str, Any]:
                raise AssertionError(f"rebuilt {database}: the cached template was not used")

            return sc.ensure_seed(
                ConnectionAdmin(conn),
                PLAN_SEED,
                sc.key_for(PLAN_SEED, ddl_template),
                ddl_template,
                must_not_build,
            )
    finally:
        admin.dispose()


def test_the_copy_holds_the_recipes_rows_and_the_handle(seed_session, seed_handle):
    # The salt is the BUILDER's import-time value: another xdist worker, or an earlier run whose
    # template is still cached, may have built it, so compare it with the rows, not with _SALT.
    paths = seed_session.execute(
        text("SELECT storage_path FROM media_file WHERE id = ANY(:ids)"),
        {"ids": seed_handle["files"]},
    ).scalars()
    assert (
        sorted(path.rsplit("/", 1)[0] for path in paths) == [f"seed/{seed_handle['salt']}"] * _FILES
    )
    speakers = seed_session.execute(
        text("SELECT count(*) FROM speaker WHERE user_id = :u"), {"u": seed_handle["user"]}
    ).scalar_one()
    assert speakers == _FILES * _SPEAKERS_PER_FILE
    database = seed_session.execute(text("SELECT current_database()")).scalar_one()
    assert database.startswith("ot_t_")


def test_a_second_module_with_the_same_recipe_reuses_the_template(
    ddl_template, seeded_db, db_session
):
    ready = _ready(ddl_template)

    assert ready.built is False
    assert ready.handle == dict(seeded_db[1])
    frozen = db_session.execute(
        text(
            "SELECT datistemplate, datallowconn, shobj_description(oid, 'pg_database') "
            "FROM pg_database WHERE datname = :n"
        ),
        {"n": ready.name},
    ).one()
    assert (frozen[0], frozen[1]) == (True, False)
    note = sc.read_note(frozen[2])
    assert note is not None and note["recipe"] == PLAN_SEED.recipe_id
    assert note["handle"] == ready.handle


def test_a_write_in_one_copy_is_invisible_in_another(ddl_template, seed_session, seed_handle):
    from app.core.config import settings

    marker = f"seed-iso-{uuid.uuid4().hex[:8]}"
    ready = _ready(ddl_template)
    admin = _admin_engine(settings.MIGRATION_DATABASE_URL)
    try:
        with (
            admin.connect() as conn,
            clone(ConnectionAdmin(conn), ready.name, worker="iso", now=time.time()) as name,
        ):
            other = create_engine(
                make_url(settings.DATABASE_URL).set(database=name), poolclass=NullPool
            )
            register_private_engine(other)
            try:
                with other.begin() as write:
                    # (user_id, media_file_id, name) is unique: one marked name per speaker.
                    write.execute(
                        text("UPDATE speaker SET name = :m || '-' || id WHERE user_id = :u"),
                        {"m": marker, "u": seed_handle["user"]},
                    )
                with other.connect() as read:
                    changed = read.execute(
                        text("SELECT count(*) FROM speaker WHERE name LIKE :m"),
                        {"m": f"{marker}-%"},
                    ).scalar_one()
            finally:
                other.dispose()
    finally:
        admin.dispose()

    assert changed == _FILES * _SPEAKERS_PER_FILE, "control: the write landed in its own copy"
    seen = seed_session.execute(
        text("SELECT count(*) FROM speaker WHERE name LIKE :m"), {"m": f"{marker}-%"}
    ).scalar_one()
    assert seen == 0


def test_the_deferred_foreign_keys_are_back_with_the_same_names_and_valid(seed_session, ddl_engine):
    with ddl_engine.connect() as bare:
        expected = [tuple(row) for row in bare.execute(_SPEAKER_FKS)]
    seeded = [tuple(row) for row in seed_session.execute(_SPEAKER_FKS)]

    referencing = [name for name, definition, _ in expected if "REFERENCES speaker(" in definition]
    assert referencing and len(referencing) < len(expected), "control: both directions exist"
    assert seeded == expected
    assert all(valid for _, _, valid in seeded)


def test_the_statistics_are_copied_with_the_template(seed_session):
    stats = seed_session.execute(
        text("SELECT count(*) FROM pg_stats WHERE schemaname = 'public' AND tablename = 'speaker'")
    ).scalar_one()
    analysed = seed_session.execute(
        text("SELECT reltuples FROM pg_class WHERE oid = 'speaker'::regclass")
    ).scalar_one()
    assert stats > 0
    assert analysed == _FILES * _SPEAKERS_PER_FILE
