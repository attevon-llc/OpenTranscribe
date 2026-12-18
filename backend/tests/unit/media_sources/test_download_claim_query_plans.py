"""The playlist download claims are single conditional UPDATEs by primary key.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.services.media_sources import download_claim_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


@pytest.mark.parametrize("restart", [True, False])
def test_the_dispatch_claim_uses_the_primary_key(db_session, restart):
    assert_indexed(
        db_session,
        lambda: q.claim_playlist_dispatch(
            db_session, 1, countdown=5, task_id="t", options={}, restart=restart
        ),
    )


def test_the_start_claim_uses_the_primary_key(db_session):
    assert_indexed(db_session, lambda: q.start_claimed_download(db_session, 1, "t"))
