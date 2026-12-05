"""Every service-token query uses its named index (issue #1393, design 6.3). Needs Postgres.

Each repository call is captured as it runs, then EXPLAINed with ``enable_seqscan = off`` (the
``test_collection_permission_ranks_plan.py`` precedent): a plan that still reads ``service_token``,
``media_file`` or ``user`` sequentially has no usable index for that query.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text

from app.services import service_token_queries as q
from tests.fixtures.service_tokens import make_service_account
from tests.fixtures.service_tokens import make_token

pytestmark = pytest.mark.unit

_TABLES = ("service_token", "media_file", '"user"')


def _plan_of(db: Any, call: Callable[[], Any]) -> str:
    captured: list[Any] = []
    real_execute = db.execute

    def spy(stmt, *a, **k):
        captured.append(stmt)
        return real_execute(stmt, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    assert captured, "the repository function issued no statement"
    db.execute(text("SET LOCAL enable_seqscan = off"))
    sql = str(captured[-1].compile(db.get_bind(), compile_kwargs={"literal_binds": True}))
    return "\n".join(r[0] for r in db.execute(text("EXPLAIN " + sql)))


@pytest.mark.parametrize(
    "name",
    [
        "get_token_with_owner",
        "count_in_flight_files",
        "list_tokens_for_owner",
        "list_service_accounts",
        "token_summaries_for_owners",
    ],
)
def test_no_sequential_scan(db_session, name):
    account = make_service_account(db_session)
    row, _raw = make_token(db_session, account)
    calls: dict[str, Callable[[], Any]] = {
        "get_token_with_owner": lambda: q.get_token_with_owner(db_session, row.uuid),
        "count_in_flight_files": lambda: q.count_in_flight_files(db_session, account.id),
        "list_tokens_for_owner": lambda: q.list_tokens_for_owner(
            db_session, account.id, before_uuid=None, limit=50
        ),
        "list_service_accounts": lambda: q.list_service_accounts(
            db_session, before_uuid=None, limit=50
        ),
        "token_summaries_for_owners": lambda: q.token_summaries_for_owners(
            db_session, [account.id]
        ),
    }
    plan = _plan_of(db_session, calls[name])
    for table in _TABLES:
        assert f"Seq Scan on {table}" not in plan, plan
