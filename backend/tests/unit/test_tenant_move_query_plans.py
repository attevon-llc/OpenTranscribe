"""Every ``tenant_move_queries`` read uses an index, and the rules the SQL carries hold (#978 SM-C).

Needs Postgres (``db_session``); runs in the wave, never in a lane. The pattern of
``test_space_query_plans.py``: each call is captured, then EXPLAINed with ``enable_seqscan =
off``. A tenant is ``organization_id`` (``None`` = personal); the tests seed a throwaway
organization and files, and everything rolls back.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.search_embedding_space import SearchTenantSpace
from app.services.search import rebuild_run_queries as runs
from app.services.search import space_queries as spaces
from app.services.search import tenant_move_queries as q
from tests.fixtures.governance_world import new_user
from tests.fixtures.media_rows import add_media_file
from tests.query_plan import plan_of

pytestmark = pytest.mark.unit


def _key() -> str:
    return f"space-{uuid.uuid4().hex[:10]}"


def _run(state: str, kind: str = "tenant_move", **extra: Any) -> dict[str, Any]:
    return {
        "uuid": uuid.uuid4(),
        "kind": kind,
        "state": state,
        "source_index": "a",
        "target_index": "b",
        "model_name": "m",
        "previous_model_name": "p",
        "spec": {"model": "m", "dimension": 384},
        **extra,
    }


@pytest.fixture
def world(db_session):
    """Two spaces, a personal row, an organization with files and its own row (rolled back)."""
    a = spaces.insert_space(db_session, space_key=_key(), spec={"model": "a"}, state="live")
    b = spaces.insert_space(db_session, space_key=_key(), spec={"model": "b"}, state="live")
    org = Organization(name=f"moves-{uuid.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.flush()
    if spaces.tenant_space(db_session, None) is None:
        db_session.add(SearchTenantSpace(organization_id=None, space_id=a.id))
        db_session.flush()
    assert spaces.ensure_organization_row(db_session, org.id)
    return db_session, a, b, org


def test_every_read_and_write_uses_an_index(world):
    db, a, b, org = world
    row = runs.insert_run(
        db, **_run("swapped", organization_id=org.id, source_space_id=a.id, target_space_id=b.id)
    )
    spaces.assign_pending(db, org.id, b.id, None)
    calls: dict[str, Callable[[], Any]] = {
        "corpus_bounds_org": lambda: q.corpus_bounds(db, org.id),
        "corpus_bounds_personal": lambda: q.corpus_bounds(db, None),
        "completed_ids_after": lambda: q.completed_ids_after(
            db, org.id, last_id=0, max_id=10**9, limit=25
        ),
        "file_standing": lambda: q.file_standing(db, [str(uuid.uuid4())]),
        "open_move_org": lambda: q.open_move(db, org.id),
        "open_move_personal": lambda: q.open_move(db, None),
        "tenant_runs": lambda: q.tenant_runs(db, org.id, before=None, limit=10),
        "tenant_runs_personal": lambda: q.tenant_runs(db, None, before=None, limit=10),
        "swapped_moves": lambda: q.swapped_moves(db, limit=10),
        "space_by_id": lambda: q.space_by_id(db, a.id),
        "spaces_by_ids": lambda: q.spaces_by_ids(db, {a.id, b.id}),
        "organization_uuids": lambda: q.organization_uuids(db, {org.id}),
        "clear_pending": lambda: q.clear_pending(db, org.id, b.id),
        "pin_unassigned": lambda: q.pin_unassigned_organizations(db, a.id),
        "active_run": lambda: runs.active_run(db),
    }
    assert row is not None
    add_media_file(db, new_user(db, "mover").id, organization_id=org.id, commit=False)
    tables = (
        "search_tenant_space",
        "search_embedding_space",
        "media_file",
        "search_index_run",
        "organization",
    )
    for name, call in calls.items():
        plan = plan_of(db, call)
        for table in tables:
            assert f"Seq Scan on {table}" not in plan, f"{name}:\n{plan}"


def test_a_tenants_files_are_paged_by_id_and_only_its_completed_ones_count(world):
    db, a, b, org = world
    other = Organization(name=f"moves-{uuid.uuid4().hex[:8]}")
    db.add(other)
    db.flush()
    owner_id = new_user(db, "mover").id
    made: list[MediaFile] = []
    for org_of_file, status in [
        (org.id, FileStatus.COMPLETED),
        (org.id, FileStatus.COMPLETED),
        (org.id, FileStatus.PROCESSING),
        (other.id, FileStatus.COMPLETED),
    ]:
        made.append(
            add_media_file(db, owner_id, organization_id=org_of_file, status=status, commit=False)
        )
    ours = [f.id for f in made[:2]]

    max_id, count = q.corpus_bounds(db, org.id)
    first = q.completed_ids_after(db, org.id, last_id=0, max_id=max_id, limit=1)
    second = q.completed_ids_after(db, org.id, last_id=first[-1], max_id=max_id, limit=1)
    third = q.completed_ids_after(db, org.id, last_id=second[-1], max_id=max_id, limit=1)

    assert (count, max_id) == (2, max(ours))
    assert first + second == sorted(ours) and third == []
    standing = q.file_standing(db, [str(made[2].uuid), str(made[3].uuid), str(uuid.uuid4())])
    assert standing[str(made[2].uuid)].completed is False
    assert standing[str(made[3].uuid)].organization_id == other.id
    assert len(standing) == 2


def test_one_open_move_per_tenant_and_the_history_pages_by_cursor(world):
    db, a, b, org = world
    values = {"organization_id": org.id, "source_space_id": a.id, "target_space_id": b.id}
    first = runs.insert_run(db, **_run("retired", **values))
    open_one = runs.insert_run(db, **_run("swapped", **values))
    with pytest.raises(IntegrityError, match="uq_search_index_run_open_move_org"):
        with db.begin_nested():
            runs.insert_run(db, **_run("building", **values))

    assert q.open_move(db, org.id) is open_one
    assert q.open_move(db, None) is None
    page = q.tenant_runs(db, org.id, before=None, limit=1)
    older = q.tenant_runs(db, org.id, before=(page[0].created_at, page[0].id), limit=5)
    assert {page[0].uuid, *(r.uuid for r in older)} == {first.uuid, open_one.uuid}
    assert [r.uuid for r in q.swapped_moves(db, limit=5) if r.organization_id == org.id] == [
        open_one.uuid
    ]


def test_pinning_gives_every_unassigned_organization_a_row_once(world):
    db, a, b, org = world
    loose = Organization(name=f"moves-{uuid.uuid4().hex[:8]}")
    db.add(loose)
    db.flush()

    pinned = q.pin_unassigned_organizations(db, a.id)

    assert loose.id in pinned and org.id not in pinned
    assert q.pin_unassigned_organizations(db, a.id) == []
    own = spaces.tenant_space(db, loose.id)
    assert own is not None and own.explicit and own.space_id == a.id


def test_clearing_a_pending_space_only_clears_the_one_named(world):
    db, a, b, org = world
    spaces.assign_pending(db, org.id, b.id, None)

    assert q.clear_pending(db, org.id, a.id) is False
    assert q.clear_pending(db, org.id, b.id) is True
    assert q.clear_pending(db, org.id, b.id) is False
