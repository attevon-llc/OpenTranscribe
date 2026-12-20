"""The tenant-move database seam: scoped to one tenant, the flip is compare-and-set, reruns are no-ops."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services.search import space_queries as spaces
from app.services.search import tenant_move_db as db_seam
from app.services.search import tenant_move_queries as queries

pytestmark = pytest.mark.unit


@pytest.fixture
def seam(monkeypatch):
    s = SimpleNamespace(
        db=SimpleNamespace(rollbacks=0, refreshed=[]),
        calls=[],
        applied=True,
        tenant=SimpleNamespace(space_id=1),
        target=SimpleNamespace(space_key="target", state="building"),
        found_space=None,
        pinned=[41, 42],
    )
    s.db.rollback = lambda: setattr(s.db, "rollbacks", s.db.rollbacks + 1)
    s.db.refresh = s.db.refreshed.append

    @contextmanager
    def scope():
        yield s.db

    def rec(name, result):
        def fn(*args, **kwargs):
            s.calls.append((name, args[1:], kwargs))
            return result(*args, **kwargs) if callable(result) else result

        return fn

    monkeypatch.setattr(db_seam, "session_scope", scope)
    monkeypatch.setattr(spaces, "tenant_space", rec("tenant_space", lambda *_a: s.tenant))
    monkeypatch.setattr(spaces, "flip", rec("flip", lambda *_a: s.applied))
    monkeypatch.setattr(spaces, "update_space", rec("update_space", None))
    monkeypatch.setattr(spaces, "space_by_key", rec("space_by_key", lambda *_a: s.found_space))
    monkeypatch.setattr(spaces, "ensure_organization_row", rec("ensure", True))
    monkeypatch.setattr(spaces, "tenant_count", rec("tenant_count", 3))
    monkeypatch.setattr(queries, "pin_unassigned_organizations", rec("pin", lambda *_a: s.pinned))
    monkeypatch.setattr(queries, "space_by_id", rec("space_by_id", lambda *_a: s.target))
    return s


def _names(s):
    return [c[0] for c in s.calls]


def test_a_flip_makes_the_target_live_in_the_same_session(seam):
    result = db_seam.flip(7, 4, target_space_id=2)

    assert result == db_seam.FlipResult(True, [])
    flip_call = next(c for c in seam.calls if c[0] == "flip")
    assert flip_call[1] == (7, 4), "compare-and-set on the generation the move started from"
    update = next(c for c in seam.calls if c[0] == "update_space")
    assert update[1] == ("target",) and update[2] == {"state": "live"}


def test_a_stale_generation_rolls_back_and_changes_nothing_else(seam):
    seam.applied = False

    result = db_seam.flip(7, 4, target_space_id=2)

    assert result == db_seam.FlipResult(False, [])
    assert seam.db.rollbacks == 1
    assert "update_space" not in _names(seam) and "space_by_id" not in _names(seam)


def test_the_personal_flip_pins_dependent_organizations_first(seam):
    result = db_seam.flip(None, 1, target_space_id=2)

    assert result.pinned_organizations == [41, 42]
    assert _names(seam).index("pin") < _names(seam).index("flip")


def test_an_organization_flip_pins_nobody(seam):
    db_seam.flip(7, 1, target_space_id=2)

    assert "pin" not in _names(seam)


def test_a_flip_to_an_already_live_space_does_not_rewrite_it(seam):
    seam.target.state = "live"

    db_seam.flip(7, 1, target_space_id=2)

    assert "update_space" not in _names(seam)


def test_pinning_an_organization_returns_it_only_when_a_row_was_created(seam, monkeypatch):
    assert db_seam.pin_tenant(7) == [7]
    monkeypatch.setattr(spaces, "ensure_organization_row", lambda _db, _org: False)
    assert db_seam.pin_tenant(7) == [], "a rerun pins nothing new"


def test_pinning_the_personal_scope_needs_its_row(seam):
    seam.tenant = None

    with pytest.raises(LookupError):
        db_seam.pin_tenant(None)


def test_opening_a_new_space_inserts_it_building(seam, monkeypatch):
    row = SimpleNamespace(id=5, uuid=uuid.uuid4(), space_key="k", state="building", spec={"d": 1})
    inserted: list[dict] = []

    def insert(_db, **kw):
        inserted.append(kw)
        return row

    monkeypatch.setattr(spaces, "insert_space", insert)

    opened = db_seam.open_space("k", {"d": 1})

    assert inserted == [{"space_key": "k", "spec": {"d": 1}, "state": "building"}]
    assert (opened.id, opened.state) == (5, "building")


@pytest.mark.parametrize("state", ["retired", "retiring"])
def test_a_retired_space_is_taken_back_not_duplicated(seam, monkeypatch, state):
    seam.found_space = SimpleNamespace(id=5, uuid=uuid.uuid4(), space_key="k", state=state, spec={})
    monkeypatch.setattr(spaces, "insert_space", lambda *_a, **_k: pytest.fail("no second row"))

    db_seam.open_space("k", {})

    assert seam.calls[-1][0] == "update_space"
    assert seam.calls[-1][2] == {"state": "building", "retired_at": None}
    assert seam.db.refreshed == [seam.found_space]


def test_a_live_space_is_returned_untouched(seam):
    seam.found_space = SimpleNamespace(
        id=5, uuid=uuid.uuid4(), space_key="k", state="live", spec={}
    )

    assert db_seam.open_space("k", {}).state == "live"
    assert "update_space" not in _names(seam)


def test_retiring_stamps_the_time_and_other_states_do_not(seam):
    db_seam.set_space_state("k", "retired")
    db_seam.set_space_state("k", "live")

    first, second = (c[2] for c in seam.calls if c[0] == "update_space")
    assert first["retired_at"] is not None and second["retired_at"] is None


def test_counts_and_corpus_reads_pass_the_tenant_scope_through(seam, monkeypatch):
    seen: list[tuple] = []

    def bounds(_db, org):
        seen.append(("bounds", org))
        return (9, 4)

    def ids_after(_db, org, **kw):
        seen.append(("ids", org, kw))
        return [1, 2]

    monkeypatch.setattr(queries, "corpus_bounds", bounds)
    monkeypatch.setattr(queries, "completed_ids_after", ids_after)

    assert db_seam.corpus_bounds(7) == (9, 4)
    assert db_seam.completed_ids_after(7, last_id=0, max_id=9, limit=2) == [1, 2]
    assert db_seam.tenants_on(1) == 3
    assert seen == [("bounds", 7), ("ids", 7, {"last_id": 0, "max_id": 9, "limit": 2})]


def test_an_open_run_is_reported_by_its_public_uuid(seam, monkeypatch):
    run_uuid = uuid.uuid4()
    monkeypatch.setattr(queries, "open_move", lambda _db, org: SimpleNamespace(uuid=run_uuid))
    assert db_seam.open_move_run_id(7) == str(run_uuid)

    monkeypatch.setattr(queries, "open_move", lambda _db, org: None)
    assert db_seam.open_move_run_id(7) is None
