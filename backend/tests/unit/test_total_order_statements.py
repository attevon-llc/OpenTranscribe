"""Every paged or capped statement of the DB-B6a sweep ends its ORDER BY on a unique key.

Without a unique last key PostgreSQL may return rows that tie on the sort keys in a different
order each run, so a capped batch or a page can repeat a row or lose one ("If ORDER BY is not
used ... an unpredictable subset of rows", https://www.postgresql.org/docs/17/queries-limit.html).

The statement a function builds is captured through a ``Session`` whose ``execute`` and ``scalar``
record it and stop: ORM ``Query.all()``, ``Session.scalars`` and ``Session.scalar`` all end there
(https://docs.sqlalchemy.org/en/20/orm/session_api.html#sqlalchemy.orm.Session.execute). The
statement is compiled for PostgreSQL and its last ORDER BY key is read. No database is needed.
The existence probes are asserted to be ``EXISTS`` statements with no ``LIMIT``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.legal import processing_gate
from app.legal.registry import LegalDocument
from app.services.access import permission_queries
from app.services.access import support_access_queries
from app.services.accounts import user_queries
from app.services.asr import asr_config_queries
from app.services.auth import invitation_queries
from app.services.holds import content_hold_queries
from app.services.live import checkpoint_queries
from app.services.media_collections import collection_queries
from app.services.privacy import consent_record_queries
from app.services.privacy import dsr_queries
from app.services.privacy import erasure_ledger_service
from app.services.privacy import export_queries
from app.services.search import tenant_move_queries
from app.services.system import stats_queries
from app.services.transcription import pipeline_timing_queries

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 1, tzinfo=UTC)


class _CapturedError(Exception):
    pass


class _RecordingSession(Session):
    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        self.statement = statement
        raise _CapturedError

    def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self.execute(statement)

    def scalars(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self.execute(statement)

    statement: Any = None


def _sql(call: Callable[[Session], object]) -> str:
    db = _RecordingSession()
    with pytest.raises(_CapturedError):
        call(db)
    compiled = db.statement.compile(dialect=postgresql.dialect())
    return re.sub(r"\s+", " ", str(compiled))


def _last_order_key(sql: str) -> str:
    match = re.search(r"ORDER BY (.*?)(?: LIMIT | OFFSET | FETCH |$)", sql)
    assert match, sql
    return match.group(1).split(",")[-1].strip()


_PAGED: dict[str, Callable[[Session], object]] = {
    "open_entries": lambda db: erasure_ledger_service.open_entries(db, limit=5),
    "due_grace_entries": lambda db: erasure_ledger_service.due_grace_entries(db, limit=5),
    "completed_entries": lambda db: erasure_ledger_service.completed_entries(db, limit=5),
    "list_invitations": lambda db: invitation_queries.list_invitations(db, True),
    "expired_records_batch": lambda db: consent_record_queries.expired_records_batch(db, _NOW, 5),
    "expired_closed_batch": lambda db: dsr_queries.expired_closed_batch(db, _NOW, 5),
    "due_expiry_batch": lambda db: export_queries.due_expiry_batch(db, _NOW, 5),
    "stale_running_batch": lambda db: export_queries.stale_running_batch(db, _NOW, 5),
    "swapped_moves": lambda db: tenant_move_queries.swapped_moves(db, limit=5),
    "search_active_organizations": lambda db: support_access_queries.search_active_organizations(
        db, "x", 5
    ),
    "list_recent_timing_rows": lambda db: pipeline_timing_queries.list_recent_timing_rows(db, 5),
    "collection_member_file_uuids": lambda db: permission_queries.collection_member_file_uuids(
        db, 1, 5
    ),
    "ids_named_among": lambda db: collection_queries.ids_named_among(db, {1}, "x"),
    "last_checkpoint": lambda db: checkpoint_queries.last_checkpoint(db, 1),
    "checkpoints_after": lambda db: checkpoint_queries.checkpoints_after(db, 1, 0, 5),
    "recent_tasks": lambda db: stats_queries.recent_tasks(db, 5),
    "search_directory": lambda db: user_queries.search_directory(
        db, text_query="ab", caller_user_id=1, org_id=None, is_org_context=False, limit=5
    ),
}


#: A key unique inside the one parent the statement filters on (a composite unique constraint):
#: ``live_session_checkpoint.seq`` under ``uq_live_session_checkpoint_seq``. Ending on ``id`` after
#: it would add nothing and cost an Incremental Sort over that index's own order.
_SCOPED_UNIQUE = ("live_session_checkpoint.seq",)


@pytest.mark.parametrize("name", sorted(_PAGED))
def test_the_order_by_ends_on_a_unique_key(name: str) -> None:
    key = _last_order_key(_sql(_PAGED[name]))
    unique = r"\.(?:id|uuid|task_id)|^(?:" + "|".join(map(re.escape, _SCOPED_UNIQUE)) + ")"
    assert re.search(rf"(?:{unique})(?: (?:ASC|DESC))?$", key), (name, key)


_PROBES: dict[str, Callable[[Session], object]] = {
    "user_has_asr_config": lambda db: asr_config_queries.user_has_asr_config(db, 1),
    "collection_has_active_hold": lambda db: content_hold_queries.collection_has_active_hold(db, 1),
    "user_accepted": lambda db: processing_gate._user_accepted(
        db,
        1,
        LegalDocument(
            key="terms", title="t", version="1", status="active", audience="user", content=b"x"
        ),
    ),
}


@pytest.mark.parametrize("name", sorted(_PROBES))
def test_an_existence_probe_is_an_exists_without_a_limit(name: str) -> None:
    sql = _sql(_PROBES[name])
    assert "EXISTS" in sql and "LIMIT" not in sql, sql
