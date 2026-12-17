"""Every identity lookup picks the same account when legacy accounts differ only in case.

Revision v502 leaves ``Ann@x.org`` (id 1) and ``ann@x.org`` (id 2) as they are. The single
lookup used to order by the spelling the caller typed, the batch lookup by the normalised row,
so ``ANN@x.org`` signed in to id 1 through one and resolved to id 2 through the other. One
order (``app.utils.identity_email.identity_email_order``) now serves all of them. The twins need
the case-insensitive unique index gone, so this runs on the module's database clone
(``ddl_session``); everything is rolled back.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.auth import identity_email_queries as ieq
from app.models.user import User


def _user(session, email: str) -> int:
    row = User(email=email, full_name="twin", hashed_password="x", role="user")
    session.add(row)
    session.flush()
    return int(row.id)


@pytest.fixture
def twins(ddl_session):
    ddl_session.connection().execute(text("DROP INDEX IF EXISTS uq_user_lower_email"))
    tag = uuid.uuid4().hex[:8]
    mixed = _user(ddl_session, f"Ann.{tag}@Example.org")  # the older, mixed-case twin
    lower = _user(ddl_session, f"ann.{tag}@example.org")
    return ddl_session, tag, mixed, lower


@pytest.mark.parametrize("typed", ["{lower}", "{mixed}", "{upper}"])
def test_every_lookup_resolves_the_twins_to_the_lower_case_account(twins, typed):
    db, tag, mixed, lower = twins
    address = typed.format(
        lower=f"ann.{tag}@example.org",
        mixed=f"Ann.{tag}@Example.org",
        upper=f"ANN.{tag}@EXAMPLE.ORG",
    )

    single = ieq.find_user_by_identity_email(db, address)
    batch = ieq.find_users_by_identity_emails(db, [address])
    sign_in = ieq.find_user_by_sign_in_name(db, address)
    login = db.execute(ieq.login_row_statement(address)).first()

    assert single is not None and single.id == lower
    assert [u.id for u in batch.values()] == [lower]
    assert sign_in is not None and sign_in.id == lower
    assert login is not None and login.id == lower


def test_without_a_lower_case_twin_the_oldest_account_wins_everywhere(ddl_session):
    ddl_session.connection().execute(text("DROP INDEX IF EXISTS uq_user_lower_email"))
    tag = uuid.uuid4().hex[:8]
    older = _user(ddl_session, f"Bo.{tag}@Example.org")
    _user(ddl_session, f"BO.{tag}@Example.org")
    address = f"bo.{tag}@example.org"

    single = ieq.find_user_by_identity_email(ddl_session, address)
    batch = ieq.find_users_by_identity_emails(ddl_session, [address])

    assert single is not None and single.id == older
    assert [u.id for u in batch.values()] == [older]
