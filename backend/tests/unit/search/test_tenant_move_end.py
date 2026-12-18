"""How a tenant move ends: rollback inside the window, retention, and what is deleted (#978 SM-C).

Over the in-memory world of ``_tenant_move_world``. Pinned: a rollback re-embeds what changed
since the flip into the SOURCE space with the source model before it flips back; the copy that
leaves is the tenant's alone (the space is shared); the retained copy is deleted only when the
tenant really lives elsewhere, the delete is proven (residual 0) and audited, and a space is
deleted only when no tenant and no other retained copy is in it.
"""

from __future__ import annotations

import time

import pytest

from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move
from app.services.search import tenant_move_end as end
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.tenant_move_db import SwappedMove
from app.services.search.tenant_move_queries import FileStanding
from tests.unit.support._tenant_move_world import MINILM
from tests.unit.support._tenant_move_world import ORG
from tests.unit.support._tenant_move_world import OTHER_ORG
from tests.unit.support._tenant_move_world import SOURCE_INDEX
from tests.unit.support._tenant_move_world import TARGET_INDEX
from tests.unit.support._tenant_move_world import TARGET_KEY
from tests.unit.support._tenant_move_world import a_run
from tests.unit.support._tenant_move_world import build_world
from tests.unit.support._tenant_move_world import tenant_copier

pytestmark = pytest.mark.unit


@pytest.fixture
def move_world(monkeypatch: pytest.MonkeyPatch):
    return build_world(monkeypatch)


@pytest.fixture
def moved(move_world, monkeypatch: pytest.MonkeyPatch):
    """ORG finished moving to the target: swapped, its window open, the old copy retained."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    world = move_world
    sent: list = []
    monkeypatch.setattr(
        tenant_move.topology, "list_versioned_indices", lambda c, key=None: [TARGET_INDEX]
    )
    monkeypatch.setattr(
        tenant_move, "apply_alias_actions", lambda client, actions: sent.extend(actions)
    )
    world.sent = sent
    for number, file_uuid in enumerate(("f1", "f2"), 1):
        world.cluster.add(SOURCE_INDEX, file_uuid, ORG)
        world.cluster.add(TARGET_INDEX, file_uuid, ORG)
        world.db.files[file_uuid] = FileStanding(number, True, ORG)
    world.cluster.add(SOURCE_INDEX, "g1", OTHER_ORG)
    world.cluster.add(TARGET_INDEX, "g9", OTHER_ORG)
    run = a_run(world, state=RebuildState.SWAPPED.value)
    run.swapped_at = time.time() - 60
    runs.release_active(run.run_id)
    world.db.flip(ORG, 0, target_space_id=world.target.id)
    world.db.tenants_on_space.update({1: 2, world.target.id: 2})
    world.run = run
    return world


def _copier(world):
    return tenant_copier(world.db, world.cluster, org=ORG)


# -- rollback ---------------------------------------------------------------------------


def test_a_rollback_re_embeds_the_changes_into_the_source_before_it_flips_back(moved):
    world, run = moved, moved.run
    world.cluster.add(TARGET_INDEX, "f3", ORG)  # written after the flip, only in the target
    world.cluster.recent[TARGET_INDEX] = {"f3"}
    world.db.files["f3"] = FileStanding(3, True, ORG)
    written: list = []
    inner = _copier(world)

    def spy(target, uuids):
        written.append((target.index, target.spec, target.space_stamp, list(uuids)))
        return inner(target, uuids)

    end.begin_rollback(run, actor=2)
    assert run.state == RebuildState.ROLLING_BACK.value
    assert world.db.tenant(ORG).pending_space_id == 1
    assert end.finalize_rollback(run, spy) == "flipped"

    assert ("f3" in world.cluster.docs[SOURCE_INDEX]) is True
    index, spec, stamp, uuids = written[0]
    assert (index, spec, stamp, uuids) == (SOURCE_INDEX, MINILM, "default", ["f3"])
    assert world.db.tenant(ORG).space_id == 1 and world.db.tenant(ORG).pending_space_id is None


def test_the_second_rollback_pass_removes_only_the_tenants_copy_and_ends_the_run(moved):
    world, run = moved, moved.run
    end.begin_rollback(run, actor=2)
    end.finalize_rollback(run, _copier(world))

    assert end.finalize_rollback(run, _copier(world)) == "rolled_back"

    assert set(world.cluster.docs[TARGET_INDEX]) == {"g9"}
    assert run.state == RebuildState.ROLLED_BACK.value
    assert runs.active_run() is None
    assert any(reason == "rollback" for _, reason in world.audits)
    # The other tenant still lives in the target space, so the space and its index stay.
    assert world.sent == []


def test_a_rollback_deletes_the_target_family_when_nobody_else_uses_it(moved):
    world, run = moved, moved.run
    del world.cluster.docs[TARGET_INDEX]["g9"]
    end.begin_rollback(run, actor=2)
    end.finalize_rollback(run, _copier(world))
    world.db.tenants_on_space[world.target.id] = 0

    end.finalize_rollback(run, _copier(world))

    assert [(a.kind, a.index) for a in world.sent] == [("remove_index", TARGET_INDEX)]
    assert world.db.space_by_id(world.target.id).state == "retired"


def test_a_rollback_keeps_a_family_another_retained_move_still_needs(moved):
    world, run = moved, moved.run
    del world.cluster.docs[TARGET_INDEX]["g9"]
    end.begin_rollback(run, actor=2)
    end.finalize_rollback(run, _copier(world))
    world.db.tenants_on_space[world.target.id] = 0
    world.db.swapped = [SwappedMove("other-move", OTHER_ORG, 1, world.target.id, None)]

    end.finalize_rollback(run, _copier(world))

    assert world.sent == []
    assert world.db.space_by_id(world.target.id).state == "live"


def test_a_rollback_is_refused_outside_the_window_or_when_the_tenant_moved_on(moved):
    world, run = moved, moved.run
    world.db.tenants[ORG] = world.db._tenant(ORG, 1)  # no longer on the moved-to space
    with pytest.raises(RebuildConflictError, match="no longer on the space"):
        end.begin_rollback(run, actor=2)

    run.state = RebuildState.RETIRED.value
    with pytest.raises(RebuildConflictError, match="retention window"):
        end.begin_rollback(run, actor=2)


def test_a_rollback_waits_for_a_running_rebuild(moved):
    world, run = moved, moved.run
    assert runs.create_run(
        runs.RebuildRun(
            run_id="rebuild-1",
            state=RebuildState.BUILDING.value,
            source_index=SOURCE_INDEX,
            target_index="transcript_chunks_v6_0002",
            model_name="m",
            previous_model_name="p",
            spec=MINILM,
            ml_model_id=None,
            previous_ml_model_id=None,
            build_pipeline=None,
            triggered_by=1,
        )
    )

    with pytest.raises(RebuildConflictError, match="already in progress"):
        end.begin_rollback(run, actor=2)

    assert run.state == RebuildState.SWAPPED.value
    assert world.db.tenant(ORG).pending_space_id is None


def test_a_rollback_that_cannot_finish_returns_the_move_to_its_window(moved):
    world, run = moved, moved.run
    end.begin_rollback(run, actor=2)

    end.fail_rollback(run, "The rollback failed verification.")

    assert run.state == RebuildState.SWAPPED.value
    assert world.db.tenant(ORG).pending_space_id is None
    assert world.db.tenant(ORG).space_id == world.target.id
    assert runs.active_run() is None


# -- retention --------------------------------------------------------------------------


def test_retention_deletes_the_tenants_retained_copy_and_proves_none_is_left(moved):
    world, run = moved, moved.run

    end.retire_previous(run)

    assert set(world.cluster.docs[SOURCE_INDEX]) == {"g1"}, "the other tenant's copy stays"
    assert set(world.cluster.docs[TARGET_INDEX]) == {"f1", "f2", "g9"}
    assert run.state == RebuildState.RETIRED.value
    assert any(reason == "retention" for _, reason in world.audits)
    deletes = [c for c in world.cluster.calls if c[0] == "delete_by_query"]
    assert deletes[0][1][1]["query"]["bool"]["filter"] == tenant_move.tenant_filters(ORG)


def test_retention_never_deletes_the_space_the_tenant_lives_in(moved):
    world, run = moved, moved.run
    world.db.tenants[ORG] = world.db._tenant(ORG, 1)  # back on the source by some other path

    with pytest.raises(RebuildConflictError, match="previous space"):
        end.retire_previous(run)

    assert set(world.cluster.docs[SOURCE_INDEX]) == {"f1", "f2", "g1"}
    assert run.state == RebuildState.SWAPPED.value


def test_a_delete_that_leaves_documents_is_a_failure_not_a_pass(moved):
    world, run = moved, moved.run
    world.cluster.client.delete_by_query.side_effect = lambda **k: {"deleted": 0}

    with pytest.raises(RebuildConflictError, match="remain"):
        end.retire_previous(run)

    assert run.state == RebuildState.SWAPPED.value


def test_the_original_family_is_never_deleted_when_its_last_tenant_leaves(moved):
    world, run = moved, moved.run
    world.db.tenants_on_space[1] = 0

    end.retire_previous(run)

    assert world.sent == []
    assert world.db.space_by_id(1).state == "live"


def test_a_named_source_family_goes_when_its_last_tenant_and_copy_are_gone(moved, monkeypatch):
    world = moved
    named_source = f"transcript_chunks__{TARGET_KEY}_0001"
    run = world.run
    run.source_index = named_source
    world.cluster.docs[named_source] = {"f1": {"count": 2, "users": [1], "org": ORG}}
    world.cluster.aliases[f"transcript_chunks__{TARGET_KEY}"] = [named_source]
    world.db.tenants_on_space[run.source_space_id] = 0
    monkeypatch.setattr(
        tenant_move.topology, "list_versioned_indices", lambda c, key=None: [named_source]
    )

    end.retire_previous(run)

    assert [a.index for a in world.sent] == [named_source]
    assert world.db.space_by_id(run.source_space_id).state == "retired"


def test_the_window_ends_after_the_configured_retention(moved):
    run = moved.run
    ends = run.retention_ends_at
    assert ends is not None
    assert end.retention_over(run, now=ends - 1) is False
    assert end.retention_over(run, now=ends + 1) is True
