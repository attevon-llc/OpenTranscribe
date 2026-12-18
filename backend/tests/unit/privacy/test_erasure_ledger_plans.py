"""``erasure_ledger_queries`` reads the journalled uuids through the primary key's index (#442).

``restore_from_journal`` read every ledger uuid with ``.all()``; it streams them now. The case is
EXPLAINed as the request role with ``enable_seqscan = off`` (``tests/app_plan.py``), and the stream
is proved to hand back the same set whatever the page size. Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import app_plan
import pytest

from app.core.config import settings
from app.services.privacy import erasure_ledger_queries as q
from app.services.privacy import ledger
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = ("erasure_ledger",)


@pytest.fixture
def world(db_session, tmp_path, monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    uuids = []
    for i in range(3):
        user = make_user(db_session, f"ledplan{i}")
        entry = ledger.record_request(
            db_session, subject_type="user", subject_user_id=user.id, subject_user_uuid=user.uuid
        )
        assert entry is not None
        uuids.append(str(entry.uuid))
    return {"uuids": uuids}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    return {"journalled_uuids": lambda: list(q.journalled_uuids(db))}


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q)


@pytest.mark.parametrize("name", sorted(public_functions(q)))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)


def test_the_stream_returns_every_uuid_across_pages(db_session, world, monkeypatch):
    monkeypatch.setattr(q, "_UUID_PAGE", 1)
    assert set(q.journalled_uuids(db_session)) == set(world["uuids"])
