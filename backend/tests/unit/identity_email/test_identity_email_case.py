"""An identity email is one account whatever its case (audit D9), without a database.

Registration stored an address as typed (``Mixed@Example.com``; pydantic's ``EmailStr`` lowers
only the domain) while password login lower-cased the input and compared it exactly, so the
account could never log in. These tests pin the two halves: every write stores the normalised
form, and no identity lookup compares ``email`` exactly. The database half (register, log in in
either case, reset, invite, the v502 upgrade) is ``tests/api/test_identity_email_case_api.py``
and ``tests/unit/identity_email/test_v502_migration_consistency.py``.
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.auth.user_create import UserCreate
from app.schemas.user import UserUpdate
from app.utils.identity_email import normalize_identity_email

APP = Path(__file__).resolve().parents[3] / "app"
STRONG_PASSWORD = "Correct-Horse-9Battery!"  # test fixture, not a credential

#: The one module allowed to compare the ``email`` column of an account table directly.
LOOKUP_HOME = APP / "auth" / "identity_email_queries.py"


def test_the_normaliser_strips_and_lowers():
    assert normalize_identity_email("  Mixed@Example.COM ") == "mixed@example.com"
    assert normalize_identity_email("mixed@example.com") == "mixed@example.com"


def test_registration_and_admin_create_store_the_lowercase_address():
    created = UserCreate(email="Mixed@Example.com", full_name="M", password=STRONG_PASSWORD)
    assert created.email == "mixed@example.com"


def test_an_email_change_stores_the_lowercase_address():
    assert UserUpdate(email="New.Name@Example.com").email == "new.name@example.com"
    assert UserUpdate().email is None


def _compiled(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_the_direct_sql_login_matches_lower_email_and_prefers_the_exact_spelling(monkeypatch):
    """The fast login path read ``WHERE email = :email`` with the input lower-cased, so a row
    stored as ``Mixed@example.com`` was never found. (The name is kept for the parity ledger:
    the order is now the lower-case row first, whatever spelling was typed.)"""
    from app.auth import direct_auth

    executed: list = []

    class Conn:
        def execute(self, statement, params=None):
            executed.append((statement, params))
            return self

        def first(self):
            return None

    @contextmanager
    def fake_connection():
        yield Conn()

    monkeypatch.setattr(direct_auth, "get_db_connection", fake_connection)

    assert direct_auth._fetch_user_by_email("Mixed@Example.com") is None

    ((statement, _params),) = executed
    sql = _compiled(statement)
    assert 'lower("user".email) = ' in sql
    assert "ORDER BY" in sql and "LIMIT" in sql
    bound = statement.compile(dialect=postgresql.dialect()).params
    assert "mixed@example.com" in bound.values()
    assert "Mixed@Example.com" not in bound.values(), "the typed spelling never picks the row"
    assert 'ORDER BY "user".email = lower("user".email) DESC, "user".id' in sql


def _exact_email_comparisons(path: Path, root: Path = APP) -> list[str]:
    """``<Model>.email == x`` / ``x == <Model>.email`` comparisons in one module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        if not any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
            continue
        for side in (node.left, *node.comparators):
            if (
                isinstance(side, ast.Attribute)
                and side.attr == "email"
                and isinstance(side.value, ast.Name)
                and side.value.id in {"User", "UserInvitation"}
            ):
                hits.append(f"{path.relative_to(root)}:{node.lineno}")
    return hits


def test_no_identity_lookup_compares_the_stored_email_exactly():
    """Every lookup goes through ``app.auth.identity_email_queries`` (``lower(email)``)."""
    offenders = [
        hit
        for path in sorted(APP.rglob("*.py"))
        if path != LOOKUP_HOME
        for hit in _exact_email_comparisons(path)
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("db.query(User).filter(User.email == e)", 1),
        ("db.query(UserInvitation).filter(UserInvitation.email == e)", 1),
        ("db.query(User).filter(e != User.email)", 1),
        ("select(User).where(func.lower(User.email) == e)", 0),
        ("x.email == y", 0),
    ],
)
def test_the_scan_finds_a_planted_exact_comparison(tmp_path, source, expected):
    planted = tmp_path / "probe.py"
    planted.write_text(source + "\n", encoding="utf-8")
    assert len(_exact_email_comparisons(planted, tmp_path)) == expected
