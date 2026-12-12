"""What a DB-backed test is handed: a savepoint session, and the users it creates first.

Shared by ``conftest.py``'s ``db_session`` (the shared test database) and
``fixtures/db_template.py``'s ``ddl_session`` (a per-module clone), so both isolate a test
the same way and a user fixture means the same row in either database.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy import event
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from app.models.user import User


@contextmanager
def savepoint_session(connection: Connection) -> Iterator[Session]:
    """A session on ``connection`` whose commits land in a savepoint, never the outer transaction.

    The caller owns ``connection`` and the outer transaction it began, and rolls it back. A
    ``commit()`` in the code under test ends the savepoint; the listener opens the next one, so
    the test can keep going. SQLAlchemy 2.0, "Joining a Session into an External Transaction".
    """
    session = Session(bind=connection, autoflush=False)
    session.begin_nested()

    def restart_savepoint(session: Session, trans) -> None:
        if trans.nested and not trans._parent.nested:
            session.begin_nested()

    event.listen(session, "after_transaction_end", restart_savepoint)
    try:
        yield session
    finally:
        event.remove(session, "after_transaction_end", restart_savepoint)
        session.close()


def add_user(session: Session, *, kind: str) -> User:
    """Create and commit a ``user`` (``kind`` = ``"user"`` or ``"admin"``) with a unique email.

    The email carries a uuid fragment so parallel workers never collide on the unique index.
    An ``admin`` is not a superuser (``is_superuser`` mirrors ``role == super_admin``).
    """
    from app.core.security import get_password_hash
    from app.models.user import User

    unique_id = str(uuid.uuid4())[:8]
    admin = kind == "admin"
    user = User(
        email=f"testadmin_{unique_id}@example.com"
        if admin
        else f"testuser_{unique_id}@example.com",
        full_name="Admin User" if admin else "Test User",
        hashed_password=get_password_hash("adminpass" if admin else "password123"),
        is_active=True,
        is_superuser=False,
        role="admin" if admin else "user",
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user
