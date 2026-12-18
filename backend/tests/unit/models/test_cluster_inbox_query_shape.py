"""Cluster inbox: the main SELECT joins media_file and speaker_cluster once, not twice (#1337 P8).

``joinedload`` on top of the explicit filter/sort joins read every unverified speaker through
a second, aliased copy of both joins before the top-N sort. ``contains_eager`` reuses them.
"""

from __future__ import annotations

import pytest

from tests.fixtures.media_rows import seed_speaker_files
from tests.fixtures.query_budget import count_statements

pytestmark = pytest.mark.unit


def _seed(db, user, n, offset=0):
    seed_speaker_files(db, user, n, offset, verified=False, named=False)


def test_inbox_joins_each_table_once_and_statements_stay_flat(
    client, db_session, normal_user, user_token_headers
):
    url = "/api/speaker-clusters/unverified/inbox"
    _seed(db_session, normal_user, 2)
    with count_statements(db_session.connection()) as small:
        r2 = client.get(url, headers=user_token_headers)
    _seed(db_session, normal_user, 10, offset=2)
    with count_statements(db_session.connection()) as large:
        r12 = client.get(url, headers=user_token_headers)

    assert r2.status_code == r12.status_code == 200
    assert (len(r2.json()["items"]), len(r12.json()["items"])) == (2, 12)  # control
    assert large.count == small.count, large.describe()

    mains = [s for s in large.statements if "FROM speaker" in s and "LIMIT" in s]
    assert mains, large.describe()
    for statement in mains:
        assert statement.count("JOIN speaker_cluster") == 1, statement
        assert statement.count("JOIN media_file") == 1, statement
