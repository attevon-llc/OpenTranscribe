"""Add the columns directory (LDAP / Active Directory) sign-in needs on ``user``.

* ``auth_type``: which method authenticates the account; existing rows stay ``local``
  (later revisions widen and constrain it).
* ``ldap_uid``: the directory username (the value of the configured username attribute),
  unique when present, with a lookup index.

Idempotent: the startup runner stamps databases by schema fingerprint, so this revision can
run against a table that already has some of these objects (for example one built from the
old init script, where ``ldap_uid`` is already UNIQUE under an auto-generated constraint
name). Each step asks the catalog first and a second run is a no-op. The catalog probes
filter on the table name only, not the schema, as they always have.

Revision ID: v030_add_ldap_auth
Revises: v020_add_system_settings
"""

import sqlalchemy as sa

from alembic import op

revision = "v030_add_ldap_auth"
down_revision = "v020_add_system_settings"
branch_labels = None
depends_on = None

TABLE = "user"
INDEX = "idx_user_ldap_uid"
UNIQUE = "uq_user_ldap_uid"


def _exists(sql: str, **params: str) -> bool:
    """Whether the catalog query (bound parameters only) returns a row."""
    return op.get_bind().execute(sa.text(sql), params).first() is not None


def _has_column(column: str) -> bool:
    return _exists(
        "SELECT 1 FROM information_schema.columns WHERE table_name = :t AND column_name = :c",
        t=TABLE,
        c=column,
    )


def _has_index(index: str) -> bool:
    return _exists(
        "SELECT 1 FROM pg_indexes WHERE tablename = :t AND indexname = :i", t=TABLE, i=index
    )


def _has_constraint(constraint: str) -> bool:
    return _exists(
        "SELECT 1 FROM information_schema.table_constraints "
        "WHERE table_name = :t AND constraint_name = :c",
        t=TABLE,
        c=constraint,
    )


def upgrade() -> None:
    """Apply this revision."""
    if not _has_column("auth_type"):
        op.add_column(
            TABLE,
            sa.Column("auth_type", sa.String(10), nullable=False, server_default="local"),
        )

    created_ldap_uid = not _has_column("ldap_uid")
    if created_ldap_uid:
        op.add_column(TABLE, sa.Column("ldap_uid", sa.String(255), nullable=True))

    if not _has_index(INDEX):
        op.create_index(INDEX, TABLE, ["ldap_uid"])

    # Only a column this revision created gets the constraint: an existing UNIQUE one
    # (any name) must not gain a second.
    if created_ldap_uid and not _has_constraint(UNIQUE):
        op.create_unique_constraint(UNIQUE, TABLE, ["ldap_uid"])


def downgrade() -> None:
    """Revert this revision."""
    if _has_constraint(UNIQUE):
        op.drop_constraint(UNIQUE, TABLE, type_="unique")
    if _has_index(INDEX):
        op.drop_index(INDEX, table_name=TABLE)
    if _has_column("ldap_uid"):
        op.drop_column(TABLE, "ldap_uid")
    if _has_column("auth_type"):
        op.drop_column(TABLE, "auth_type")
