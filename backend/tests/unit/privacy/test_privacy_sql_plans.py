"""Every statement of the privacy modules' repository functions uses an index (BE-9a.2r).

Each public function of the listed ``*_queries`` modules is called on a seeded world, every
statement it issued is EXPLAINed as the request role with ``enable_seqscan = off``, and a plan that
still reads a named table sequentially has no usable index (``tests/app_plan.py``). Needs Postgres:
run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from types import ModuleType
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.models.speaker import SpeakerProfile
from app.services.privacy import settings_queries
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_MODULES: tuple[ModuleType, ...] = (settings_queries,)
_TABLES = ("system_settings", "speaker_profile", "user")


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "privplan")
    profile = SpeakerProfile(uuid=uuid.uuid4(), user_id=user.id, name="privplan-p")
    db_session.add(profile)
    db_session.commit()
    return {"user": user.id, "profile": profile.id}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    return {
        "settings_queries.stored_values": lambda: settings_queries.stored_values(
            db, ["privacy.a", "privacy.b"]
        ),
        "settings_queries.legal_acceptance_retention_days": lambda: (
            settings_queries.legal_acceptance_retention_days(db)
        ),
    }


def _public_functions() -> set[str]:
    return {
        f"{m.__name__.rsplit('.', 1)[-1]}.{name}"
        for m in _MODULES
        for name, fn in inspect.getmembers(m, inspect.isfunction)
        if not name.startswith("_") and fn.__module__ == m.__name__
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == _public_functions()


@pytest.mark.parametrize("name", sorted(_public_functions()))
def test_no_sequential_scan(db_session, world, name):
    statements = capture(db_session, _calls(db_session, world)[name])
    assert statements, f"{name} issued no statement"
    for statement in statements:
        if statement.statement.lstrip().upper().startswith(("INSERT", "SAVEPOINT")):
            continue
        assert_no_seq_scan(app_explain(db_session, statement, forced=True), _TABLES)
