"""The OpenSearch repair and speaker-sync statements plan over a library-sized world.

Every statement of ``search_sync_queries`` is captured and explained in natural mode as the
request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres. The speaker-sync
page is keyset (``id > after`` ordered by id) and must not scan ``speaker``; ``clustered_speakers``
is the whole-table read of the rebuild-from-index repair, run by an operator, never per request.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED

from app.services.opensearch_service import search_sync_queries as sq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "speaker")
#: Name -> why a sequential scan of a big table is accepted for it.
FULL_SCANS = {"clustered_speakers": "operator repair: rebuilds the whole speaker index"}

CASES: dict[str, Callable[[Any, int], object]] = {
    "clustered_speakers": lambda db, uid: sq.clustered_speakers(db),
    "media_file_ids_of_user": lambda db, uid: sq.media_file_ids_of_user(db, uid),
    "speaker_profile_page": lambda db, uid: sq.speaker_profile_page(db, 0, 500),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_search_sync_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    statements = capture(db, lambda: CASES[name](db, seed_handle["big_a"]))
    assert len(statements) == 1
    if name in FULL_SCANS:
        return
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
