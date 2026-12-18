"""The SCIM token and group-membership statements plan over a library-sized world.

Every statement added to ``scim_token_queries`` and ``scim_queries`` for the SCIM services (the
bearer-token lookups, the group membership read and the SCIM-owned bulk delete) is captured and
explained as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres.

Asserted per statement: the planner has an index to use for every table it reads (explained forced
off sequential scans), and the plan neither spills nor JIT-compiles (``app_plan`` refuses both).
The group listings and the user pages that page by index as RFC 7644 section 3.4.2.4 requires are
proved in ``test_user_query_plans.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED

from app.services.scim import scim_queries as sq
from app.services.scim import scim_token_queries as stq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


def _calls(db: Any, h: Any) -> dict[str, Callable[[], object]]:
    return {
        "find_token_by_hash": lambda: stq.find_token_by_hash(db, "0" * 64),
        "find_token_by_uuid": lambda: stq.find_token_by_uuid(
            db, "00000000-0000-0000-0000-000000000000"
        ),
        "list_group_memberships": lambda: sq.list_group_memberships(db, h["group_a"]),
        "delete_scim_memberships": lambda: sq.delete_scim_memberships(
            db, h["group_a"], [h["big_a"], h["small_member_a"]]
        ),
    }


CASE_NAMES = [
    "find_token_by_hash",
    "find_token_by_uuid",
    "list_group_memberships",
    "delete_scim_memberships",
]


@pytest.mark.parametrize("name", CASE_NAMES)
def test_each_scim_statement_has_an_index_to_use(seed_session, seed_handle, name):
    calls = _calls(seed_session, seed_handle)
    assert set(calls) == set(CASE_NAMES)
    captured = [
        c for c in capture(seed_session, calls[name]) if "SAVEPOINT" not in c.statement.upper()
    ]
    assert captured, "the call issued no statement"
    for statement in captured:
        assert_no_seq_scan(app_explain(seed_session, statement, forced=True))
