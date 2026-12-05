"""v473 migration + detection-arm consistency (service accounts and ``service_token``, #1393).

The static half (chain, vendor neutrality, CHECK bodies rendered from the single sources, the
downgrade refusal) needs no database. The DB half runs the revision's real SQL in a private
scratch database (precedent: ``test_v472_migration_consistency.py``) under the suite DDL lock.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import CheckConstraint
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.auth_types import auth_type_check_sql
from app.core.auth_types import service_account_shape_check_sql
from app.core.service_scopes import service_token_scopes_check_sql
from app.models import service_token as service_token_model
from app.models.service_token import ServiceToken
from app.models.user import User
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module

REVISION = "v473_add_service_tokens"
DOWN_REVISION = "v472_add_audit_outbox_line_written"


def _check(model, name: str) -> str:
    found = [
        c for c in model.__table__.constraints if isinstance(c, CheckConstraint) and c.name == name
    ]
    assert len(found) == 1, name
    return str(found[0].sqltext)


def _norm(sql: str) -> str:
    return " ".join(sql.split())


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_revision_is_vendor_neutral():
    module = load_revision_module(REVISION)
    assert module.__file__ is not None
    source = Path(module.__file__).read_text().lower()
    for vendor_noun in ("cl" + "erk", "str" + "ipe"):
        assert vendor_noun not in source


def test_the_upgrade_renders_every_check_from_its_single_source():
    module = load_revision_module(REVISION)
    sql = _norm(module.UPGRADE_SQL)
    assert _norm(f"CHECK ({auth_type_check_sql()})") in sql
    assert _norm(f"CHECK ({service_account_shape_check_sql()})") in sql
    assert _norm(f"CHECK ({service_token_scopes_check_sql()})") in sql
    for body in (
        service_token_model.DIGEST_SHAPE_CHECK_SQL,
        service_token_model.RATE_LIMIT_CHECK_SQL,
        service_token_model.CONCURRENCY_CHECK_SQL,
        service_token_model.LIFETIME_CHECK_SQL,
    ):
        assert _norm(f"CHECK ({body})") in sql, body


def test_the_models_declare_the_same_checks():
    assert _check(User, "ck_user_service_account_shape") == service_account_shape_check_sql()
    assert _check(ServiceToken, "ck_service_token_scopes") == service_token_scopes_check_sql()
    assert _check(ServiceToken, "ck_service_token_lifetime") == (
        service_token_model.LIFETIME_CHECK_SQL
    )


def test_the_downgrade_refuses_while_service_accounts_exist():
    module = load_revision_module(REVISION)
    sql = _norm(module.DOWNGRADE_SQL)
    guard = sql.index("RAISE EXCEPTION")
    assert "auth_type = 'service'" in sql[:guard]
    assert sql.index("DROP TABLE IF EXISTS service_token") > guard


def test_the_user_index_is_built_concurrently_by_the_runner_not_the_revision():
    from app.db.service_account_indexes import SERVICE_ACCOUNT_UUID

    assert (
        "ix_user_service_account_uuid"
        not in load_revision_module(REVISION).UPGRADE_SQL.split("-- ix_user_service_account_uuid")[
            0
        ]
    )
    assert SERVICE_ACCOUNT_UUID.create_sql() == (
        'CREATE INDEX CONCURRENTLY ix_user_service_account_uuid ON "user" (uuid DESC) '
        "WHERE auth_type = 'service'"
    )
    table = cast(Table, User.__table__)
    (declared,) = [i for i in table.indexes if i.name == "ix_user_service_account_uuid"]
    assert str(declared.dialect_options["postgresql"]["where"]) == SERVICE_ACCOUNT_UUID.where


def test_the_migration_has_no_dynamic_upgrade_sql_and_the_set_matches_the_literal():
    module = load_revision_module(REVISION)
    assert f"auth_type IN ({module.VALID_AUTH_TYPES_SQL})" in module.UPGRADE_SQL


# ----------------------------------------------------------------- database half (wave)


def test_detection_arm_returns_v473_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


_BASE = """
CREATE TABLE "user" (
    id serial PRIMARY KEY, uuid uuid NOT NULL DEFAULT gen_random_uuid(),
    role varchar NOT NULL DEFAULT 'user', auth_type varchar NOT NULL DEFAULT 'local',
    hashed_password varchar NOT NULL DEFAULT 'x', allow_local_fallback boolean NOT NULL
    DEFAULT false, ldap_uid varchar, oidc_subject varchar, saml_subject varchar,
    pki_subject_dn varchar, external_id varchar, external_org_id varchar,
    CONSTRAINT ck_user_auth_type_valid CHECK (auth_type IN ('local'))
);
CREATE TABLE user_invitation (
    id serial PRIMARY KEY, auth_type varchar NOT NULL DEFAULT 'local',
    CONSTRAINT ck_user_invitation_auth_type_valid CHECK (auth_type IN ('local'))
);
"""


def test_upgrade_is_idempotent_and_the_checks_bite():
    from app.db.base import engine as shared_engine
    from tests.db_locks import acquire_ddl_lock_exclusive
    from tests.unit._migration_detection import scratch_connection

    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v473") as conn:
            conn.execute(text(_BASE))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            assert "service_token" in inspect(conn).get_table_names()
            with pytest.raises(DBAPIError), conn.begin_nested():
                conn.execute(
                    text("INSERT INTO \"user\" (auth_type, role) VALUES ('service', 'admin')")
                )


def test_the_downgrade_refuses_with_a_service_account_and_runs_without_one():
    from app.db.base import engine as shared_engine
    from tests.db_locks import acquire_ddl_lock_exclusive
    from tests.unit._migration_detection import scratch_connection

    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v473") as conn:
            conn.execute(text(_BASE))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(
                text(
                    'INSERT INTO "user" (auth_type, hashed_password) VALUES '
                    "('service', '!EXTERNAL_AUTH_NO_LOCAL_PASSWORD!')"
                )
            )
            with pytest.raises(DBAPIError), conn.begin_nested():
                conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text("DELETE FROM \"user\" WHERE auth_type = 'service'"))
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            assert "service_token" not in inspect(conn).get_table_names()
