"""The playlist download claims are single conditional UPDATEs by primary key.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.media_sources import download_claim_queries as q
from tests.fixtures.plan_asserts import assert_indexed

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("restart", [True, False])
def test_the_dispatch_claim_uses_the_primary_key(db_session, restart):
    assert_indexed(
        db_session,
        capture(
            db_session,
            lambda: q.claim_playlist_dispatch(
                db_session, 1, countdown=5, task_id="t", options={}, restart=restart
            ),
        ),
    )


def test_the_start_claim_uses_the_primary_key(db_session):
    assert_indexed(
        db_session, capture(db_session, lambda: q.start_claimed_download(db_session, 1, "t"))
    )
