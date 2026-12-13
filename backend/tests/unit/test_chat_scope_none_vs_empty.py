"""``file_uuids=None`` is every accessible file; ``[]`` is no file. Pure: no database.

The chat scope trap (``app/services/chat/CLAUDE.md``): an empty scope means "all accessible",
an explicitly resolved but empty list means "match nothing", and inverting the two leaks the
whole library. These tests pin the SQL each value builds and the short-circuits that keep an
empty pick list from reaching the database at all. The same rule against real rows is
``test_chat_query_natural_plans.py::test_none_is_every_accessible_file_and_empty_is_none``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models.media import MediaFile
from app.schemas.chat import ChatScope
from app.services.chat import aggregation_queries as aq
from app.services.chat import scope_queries as sq
from app.services.chat.context_resolver import resolve_scope_file_uuids
from app.services.chat.retrieval_cache import scope_hash

pytestmark = pytest.mark.unit

A_UUID = "00000000-0000-4000-8000-000000000001"


class _NoDatabase:
    """A session that fails the test on any use: these paths must not query."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the database was used: Session.{name}")


def _sql(file_uuids: list[str] | None) -> str:
    predicate = aq._accessible_scoped_files(cast(Any, _NoDatabase()), 7, 3, file_uuids)
    statement = select(func.count()).select_from(MediaFile).where(predicate)
    return str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


def test_no_scope_adds_no_uuid_predicate_and_an_empty_one_matches_nothing():
    everything, nothing, one = _sql(None), _sql([]), _sql([A_UUID])

    assert "media_file.uuid IN" not in everything
    assert f"media_file.uuid IN ('{A_UUID}'" in one
    assert "media_file.uuid IN" in nothing
    assert "1 != 1" in nothing  # SQLAlchemy's empty IN: false for every row
    assert "1 != 1" not in one


def test_the_cache_keys_all_and_none_apart():
    assert scope_hash(None) != scope_hash([])
    assert scope_hash([]) != scope_hash([A_UUID])


def test_an_empty_pick_list_resolves_to_nothing_without_a_query():
    db = cast(Any, _NoDatabase())
    kw = {"user_id": 7, "organization_id": 3}

    assert sq.explicit_file_uuids(db, [], owned_only=False, **kw) == set()
    assert sq.collection_file_uuids(db, [], organization_id=3) == set()
    assert sq.tag_file_uuids(db, [], **kw) == set()


def test_an_empty_scope_is_every_accessible_file_not_an_empty_list():
    ctx = cast(Any, SimpleNamespace(user=SimpleNamespace(id=7), org_id=3))

    assert resolve_scope_file_uuids(cast(Any, _NoDatabase()), ctx, ChatScope()) is None
