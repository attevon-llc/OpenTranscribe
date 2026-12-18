"""Every custom vocabulary query uses an index (BE-10a). Needs Postgres (pending the wave run).

Each repository call is captured and EXPLAINed with ``enable_seqscan = off``: a plan that still
reads ``custom_vocabulary`` sequentially has no usable index. The uuid lookup must read the
``uq_custom_vocabulary_uuid`` index v504 adds.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from app_plan import index_scans

from app.models.custom_vocabulary import CustomVocabulary
from app.services.asr import custom_vocabulary_queries as q
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _term(db, owner_id: int | None) -> CustomVocabulary:
    row = CustomVocabulary(user_id=owner_id, term=f"t-{uuid_pkg.uuid4().hex[:8]}", domain="general")
    db.add(row)
    db.commit()
    return row


def test_a_term_is_found_by_its_uuid_through_the_unique_index(db_session):
    owner = make_user(db_session, "vocab-uuid")
    row = _term(db_session, owner.id)

    assert q.find_vocabulary_term(db_session, row.uuid) is row
    assert q.find_vocabulary_term(db_session, uuid_pkg.uuid4()) is None
    plan = explain_last(
        db_session, lambda: q.find_vocabulary_term(db_session, row.uuid), forced=True
    )
    assert ("uq_custom_vocabulary_uuid", "custom_vocabulary") in index_scans(plan)


@pytest.mark.parametrize(
    "name",
    ["list_own", "list_shared", "find_own_term", "own_term_clashes", "own_term_pairs"],
)
def test_no_sequential_scan(db_session, name):
    owner = make_user(db_session, "vocab-plan")
    row = _term(db_session, owner.id)
    _term(db_session, None)
    calls: dict[str, Callable[[], Any]] = {
        "list_own": lambda: q.list_own_vocabulary(db_session, owner.id, None),
        "list_shared": lambda: q.list_shared_vocabulary(db_session, None),
        "find_own_term": lambda: q.find_own_term(db_session, owner.id, None, row.term, "general"),
        "own_term_clashes": lambda: q.own_term_clashes(
            db_session, owner.id, None, row.term, "general", row.id
        ),
        "own_term_pairs": lambda: q.own_term_pairs(db_session, owner.id, None),
    }
    plan = explain_last(db_session, calls[name], forced=True)
    assert_no_seq_scan(plan, ("custom_vocabulary",))
