"""Every ``space_queries`` read uses an index, and the repository rules hold (#978 SM-A).

Needs Postgres (``db_session``); runs in the wave, never in a lane. The pattern of
``test_search_index_run_query_plans.py``: each call is captured, then EXPLAINed with
``enable_seqscan = off``. The plans cover the SELECTs and UPDATEs; the one INSERT
(``ensure_organization_row``) has no scan of its own and its guard is the unique index its
round-trip test exercises.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.organization import Organization
from app.models.search_embedding_space import SearchTenantSpace
from app.services.search import space_overview_queries as overview_q
from app.services.search import space_queries as q
from tests.query_plan import plan_of

pytestmark = pytest.mark.unit


def _spec(key: str) -> dict[str, Any]:
    return {"model": "m", "dimension": 384, "space_key": key}


def _tenant(db, org_id: int | None) -> q.TenantSpace:
    found = q.tenant_space(db, org_id)
    assert found is not None
    return found


def _key() -> str:
    return f"space-{uuid.uuid4().hex[:10]}"


@pytest.fixture
def world(db_session):
    """Two live spaces, a personal row and one organization with its own row (rolled back)."""
    a = q.insert_space(db_session, space_key=_key(), spec=_spec("a"), state="live")
    b = q.insert_space(db_session, space_key=_key(), spec=_spec("b"), state="live")
    org = Organization(name=f"spaces-{uuid.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.flush()
    personal = q.tenant_space(db_session, None)
    if personal is None:
        db_session.add(SearchTenantSpace(organization_id=None, space_id=a.id))
        db_session.flush()
    assert q.ensure_organization_row(db_session, org.id)
    return db_session, a, b, org


def test_every_read_and_update_uses_an_index(world):
    db, a, b, org = world
    q.assign_pending(db, org.id, b.id, None)
    generation = _tenant(db, org.id).generation
    calls: dict[str, Callable[[], Any]] = {
        "tenant_space_org": lambda: q.tenant_space(db, org.id),
        "tenant_space_personal": lambda: q.tenant_space(db, None),
        "spaces_live": lambda: q.spaces_live(db),
        "space_by_key": lambda: q.space_by_key(db, a.space_key),
        "update_space": lambda: q.update_space(db, a.space_key, state="live"),
        "tenant_count": lambda: q.tenant_count(db, a.id),
        "assign_pending": lambda: q.assign_pending(db, org.id, b.id, None),
        "flip": lambda: q.flip(db, org.id, generation),
        "language_mix_org": lambda: q.language_mix(db, org.id),
        "language_mix_personal": lambda: q.language_mix(db, None),
        "allowed_models": lambda: q.allowed_models(db),
        "recent_spaces": lambda: overview_q.recent_spaces(db, 50),
        "tenant_counts": lambda: overview_q.tenant_counts(db),
    }
    tables = ("search_tenant_space", "search_embedding_space", "media_file", "system_settings")
    for name, call in calls.items():
        plan = plan_of(db, call)
        for table in tables:
            assert f"Seq Scan on {table}" not in plan, f"{name}:\n{plan}"


def test_an_organization_without_a_row_uses_the_personal_space_until_it_has_its_own(db_session):
    a = q.insert_space(db_session, space_key=_key(), spec=_spec("a"), state="live")
    org = Organization(name=f"spaces-{uuid.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.flush()
    personal = q.tenant_space(db_session, None)
    if personal is None:
        db_session.add(SearchTenantSpace(organization_id=None, space_id=a.id))
        db_session.flush()
        personal = q.tenant_space(db_session, None)
    assert personal is not None

    inherited = q.tenant_space(db_session, org.id)
    assert inherited is not None
    assert (inherited.explicit, inherited.space_key) == (False, personal.space_key)
    assert q.ensure_organization_row(db_session, org.id) is True
    assert q.ensure_organization_row(db_session, org.id) is False
    own = q.tenant_space(db_session, org.id)
    assert own is not None
    assert (own.explicit, own.space_key) == (True, personal.space_key)


def test_a_move_is_claimed_once_and_flips_only_on_the_expected_generation(world):
    db, a, b, org = world
    start = q.tenant_space(db, org.id)
    assert start is not None
    assert q.flip(db, org.id, start.generation) is False, "nothing pending yet"
    assert q.assign_pending(db, org.id, b.id, None) is True
    assert q.assign_pending(db, org.id, a.id, None) is False, "a second move may not be claimed"
    assert q.flip(db, org.id, start.generation + 1) is False, "a stale or wrong generation"

    assert q.flip(db, org.id, start.generation) is True
    db.expire_all()
    after = q.tenant_space(db, org.id)
    assert after is not None
    assert (after.space_key, after.pending_space_id, after.generation) == (
        b.space_key,
        None,
        start.generation + 1,
    )
    assert q.flip(db, org.id, start.generation) is False, "the same flip cannot apply twice"


def test_a_space_may_not_be_its_own_pending_target_and_keys_are_unique(world):
    db, a, _b, org = world
    with pytest.raises(IntegrityError, match="ck_search_tenant_space_pending"):
        with db.begin_nested():
            q.assign_pending(db, org.id, _tenant(db, org.id).space_id, None)
    with pytest.raises(IntegrityError, match="uq_search_embedding_space_key"):
        with db.begin_nested():
            q.insert_space(db, space_key=a.space_key, spec=_spec("dup"))
    with pytest.raises(ValueError, match="Not mutable"):
        q.update_space(db, a.space_key, space_key="x")


def test_live_spaces_and_tenant_counts_follow_the_state(world):
    db, a, b, org = world
    keys = {s.space_key for s in q.spaces_live(db)}
    assert {a.space_key, b.space_key} <= keys
    assert q.update_space(db, b.space_key, state="retiring") == 1
    assert b.space_key not in {s.space_key for s in q.spaces_live(db)}
    assert q.tenant_count(db, b.id) == 0
    assert q.tenant_count(db, _tenant(db, org.id).space_id) >= 1


def test_the_allow_list_round_trips_and_is_unset_until_a_platform_admin_sets_it(db_session):
    assert q.allowed_models(db_session) is None
    q.set_allowed_models(db_session, ["b", "a", "a"])
    assert q.allowed_models(db_session) == ["a", "b"]
    q.set_allowed_models(db_session, ["c"])
    assert q.allowed_models(db_session) == ["c"]


def test_the_overview_reads_count_tenants_per_space_and_page_newest_first(world):
    db, a, b, org = world
    counts = overview_q.tenant_counts(db)
    assert counts[_tenant(db, org.id).space_id] >= 2, "the personal row and the organization"
    assert b.id not in counts

    recent = overview_q.recent_spaces(db, 2)
    assert [s.id for s in recent] == sorted((s.id for s in recent), reverse=True)
    assert len(recent) == 2 and recent[0].id >= b.id
