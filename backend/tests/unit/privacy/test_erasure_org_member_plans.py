"""Every statement of ``erasure_org_member_queries`` reads through an index (#1355).

Each public function is called on a seeded world and every statement it issued is EXPLAINed as the
request role with ``enable_seqscan = off`` (``tests/app_plan.py``). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import app_plan
import pytest

from app.models.media import MediaFile
from app.services.privacy import erasure_org_member_queries as q
from app.services.privacy.erasure_org_member_rerun import TIMED_TABLES
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = (
    "media_file",
    "speaker_profile",
    "collection",
    "speaker_collection",
    "chat_conversation",
    "summary_prompt",
    "user_settings",
    "custom_vocabulary",
    "watch_source",
    "tag",
    "comment",
    "task",
)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    return {"user": make_user(db_session, "ompplan"), "org": make_org(db_session, "ompplan")}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    user, org = w["user"], w["org"]
    now = datetime.now(UTC)
    return {
        "ids_acquired_after": lambda: q.ids_acquired_after(
            db, MediaFile, MediaFile.id, user.id, org.id, now
        ),
        "count_member_rows": lambda: q.count_member_rows(db, TIMED_TABLES, user.id, org.id, now),
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q, not_sql=("owned_since",))


@pytest.mark.parametrize("name", sorted(public_functions(q, not_sql=("owned_since",))))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)
