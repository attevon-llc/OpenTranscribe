"""``GET /speakers?for_filter=true`` roster: no ``NOT IN (SELECT ...)`` and a flat statement count (#1337 P2)."""

from __future__ import annotations

import pytest

from tests.fixtures.media_rows import seed_speaker_files
from tests.fixtures.query_budget import count_statements

pytestmark = pytest.mark.unit


def _seed(db, user, n, offset=0):
    seed_speaker_files(db, user, n, offset, verified=True, named=True)


def test_roster_uses_anti_join_and_flat_statement_count(
    client, db_session, normal_user, user_token_headers
):
    _seed(db_session, normal_user, 2)
    with count_statements(db_session.connection()) as small:
        r2 = client.get("/api/speakers", params={"for_filter": True}, headers=user_token_headers)
    _seed(db_session, normal_user, 10, offset=2)
    with count_statements(db_session.connection()) as large:
        r12 = client.get("/api/speakers", params={"for_filter": True}, headers=user_token_headers)

    assert (len(r2.json()), len(r12.json())) == (2, 12)  # control: the rows came back
    assert large.count == small.count, large.describe()
    assert not large.matching(r"NOT IN \(SELECT"), large.describe()
