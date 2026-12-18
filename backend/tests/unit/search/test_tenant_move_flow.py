"""A tenant move: begin, copy, catch up, verify, flip, abort (#978 SM-C).

Runs over the in-memory stand-ins of ``_tenant_move_world`` (no Postgres, no cluster). What is
pinned, each against a way it has gone or could go wrong:

- the flip happens only after the TENANT's documents verify, and only for the tenant;
- another tenant sharing the source or the target index is never copied, compared or deleted;
- the flip is re-entrant: the second pass collects in-flight writes and completes the move;
- a rebuild and a move exclude each other, but a finished move's window does not block a rebuild;
- a cancel stops the batches first and removes only what the move put in the target.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move
from app.services.search import tenant_move_progress as progress
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.tenant_move_queries import FileStanding
from tests.unit.support._tenant_move_world import MPNET_IDENTITY
from tests.unit.support._tenant_move_world import ORG
from tests.unit.support._tenant_move_world import OTHER_ORG
from tests.unit.support._tenant_move_world import SOURCE_INDEX
from tests.unit.support._tenant_move_world import SOURCE_KEY
from tests.unit.support._tenant_move_world import TARGET_INDEX
from tests.unit.support._tenant_move_world import TARGET_KEY
from tests.unit.support._tenant_move_world import a_run
from tests.unit.support._tenant_move_world import build_world
from tests.unit.support._tenant_move_world import tenant_copier

pytestmark = pytest.mark.unit


@pytest.fixture
def move_world(monkeypatch: pytest.MonkeyPatch):
    return build_world(monkeypatch)


def _seed(world) -> None:
    """ORG has f1, f2 (f2 written during the move); another tenant shares source and target."""
    for index in (SOURCE_INDEX,):
        world.cluster.add(index, "f1", ORG)
        world.cluster.add(index, "f2", ORG)
        world.cluster.add(index, "g1", OTHER_ORG)
    world.cluster.add(TARGET_INDEX, "f1", ORG)
    world.cluster.add(TARGET_INDEX, "g9", OTHER_ORG)  # lives in the target space already
    world.cluster.recent[SOURCE_INDEX] = {"f2"}
    for number, (file_uuid, org) in enumerate([("f1", ORG), ("f2", ORG), ("g1", OTHER_ORG)], 1):
        world.db.files[file_uuid] = FileStanding(number, True, org)


def _finalize(world, run, **kwargs):
    return tenant_move.finalize(run, tenant_copier(world.db, world.cluster, org=ORG), **kwargs)


def test_the_flip_follows_a_verified_tenant_copy_and_leaves_the_other_tenants_alone(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)
    world.db.files["g1"] = FileStanding(3, True, OTHER_ORG)
    runs.mark_files_dirty(run.run_id, {"g1"})  # another tenant's write sits in the shared set

    outcome = _finalize(world, run)

    assert outcome == "flipped"
    assert world.db.flips == [(ORG, world.target.id)]
    tenant = world.db.tenant(ORG)
    assert (tenant.space_id, tenant.pending_space_id) == (world.target.id, None)
    assert set(world.cluster.docs[TARGET_INDEX]) == {"f1", "f2", "g9"}, "g1 must not be copied"
    assert world.cluster.docs[TARGET_INDEX]["g9"]["org"] == OTHER_ORG
    # The sibling tenant still reads where it did.
    assert world.db.tenant(OTHER_ORG).space_id == 1
    assert run.state == RebuildState.SWAPPING.value and run.swapped_at is not None
    assert runs.active_run_id() == run.run_id, "the lease stays until the post-flip pass"


def test_nothing_flips_when_the_tenants_documents_still_differ_after_a_recopy(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)

    def lossy(target, file_uuids):  # cannot reproduce f2 in the target
        return set()

    with pytest.raises(chunk_rebuild.RebuildVerificationError):
        tenant_move.finalize(run, lossy)

    assert world.db.flips == []
    assert world.db.tenant(ORG).space_id == 1
    assert world.db.tenant(ORG).pending_space_id == world.target.id


def test_a_tenant_that_changed_space_under_the_move_is_refused_not_flipped(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)
    world.db.flip_fails = True

    with pytest.raises(RebuildConflictError):
        _finalize(world, run)

    assert world.db.tenant(ORG).space_id == 1


def test_the_second_pass_collects_writes_in_flight_at_the_flip_and_completes_the_move(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)
    assert _finalize(world, run) == "flipped"
    # A writer that resolved the old space before the flip lands one more file in the source,
    # and the retained source goes stale for a file the target already re-embedded.
    world.cluster.add(SOURCE_INDEX, "f3", ORG)
    world.cluster.recent[SOURCE_INDEX].add("f3")
    world.db.files["f3"] = FileStanding(4, True, ORG)
    world.cluster.docs[SOURCE_INDEX]["f1"]["users"] = [99]

    assert _finalize(world, run) == "swapped"

    assert "f3" in world.cluster.docs[TARGET_INDEX]
    assert run.state == RebuildState.SWAPPED.value
    assert runs.active_run() is None, "a move inside its window leaves the slot free"
    assert runs.active_run_id() is None


def test_a_rebuild_may_start_inside_a_moves_window_but_not_while_it_runs(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)
    rebuild = runs.RebuildRun(
        run_id="rebuild-1",
        state=RebuildState.BUILDING.value,
        source_index=SOURCE_INDEX,
        target_index="transcript_chunks_v6_0002",
        model_name="m",
        previous_model_name="p",
        spec=run.spec,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=1,
    )

    assert runs.create_run(rebuild) is False, "a running move holds the slot"
    _finalize(world, run)
    _finalize(world, run)
    assert runs.create_run(rebuild) is True, "a swapped move's window does not"


def test_a_finished_move_cannot_be_reacquired_while_a_rebuild_holds_the_slot(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)
    _finalize(world, run)
    _finalize(world, run)
    rebuild = runs.RebuildRun(
        run_id="rebuild-1",
        state=RebuildState.BUILDING.value,
        source_index=SOURCE_INDEX,
        target_index="transcript_chunks_v6_0002",
        model_name="m",
        previous_model_name="p",
        spec=run.spec,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=1,
    )
    assert runs.create_run(rebuild)

    assert runs.reacquire(run, RebuildState.ROLLING_BACK) is False
    assert run.state == RebuildState.SWAPPED.value


# -- begin ------------------------------------------------------------------------------


@pytest.fixture
def begin(move_world, monkeypatch: pytest.MonkeyPatch):
    world = move_world
    monkeypatch.setattr(tenant_move, "resolve", lambda org: SimpleNamespace(family=None))
    monkeypatch.setattr(
        tenant_move.topology, "live_index", lambda client=None, space_key=None: SOURCE_INDEX
    )
    monkeypatch.setattr(
        tenant_move.topology,
        "describe",
        lambda client=None, space_key=None: SimpleNamespace(live_index=TARGET_INDEX),
    )
    monkeypatch.setattr(tenant_move, "target_family", lambda org, key, spec: TARGET_KEY)
    request = tenant_move.MoveRequest(
        ORG, "huggingface/sentence-transformers/all-mpnet-base-v2", MPNET_IDENTITY, 5
    )
    return world, request


def test_begin_records_a_move_and_leaves_the_tenant_reading_its_source(begin):
    world, request = begin

    run = tenant_move.begin_move(request)

    assert run.kind == runs.RUN_KIND_TENANT_MOVE and run.state == RebuildState.BUILDING.value
    assert (run.source_index, run.target_index) == (SOURCE_INDEX, TARGET_INDEX)
    assert (run.organization_id, run.source_space_id, run.target_space_id) == (
        ORG,
        1,
        world.target.id,
    )
    tenant = world.db.tenant(ORG)
    assert (tenant.space_id, tenant.pending_space_id) == (1, world.target.id)
    assert runs.active_run_id() == run.run_id
    assert progress.alive(run.run_id)
    assert world.db.pinned_calls == [ORG]


def test_begin_refuses_while_a_rebuild_holds_the_slot_and_claims_nothing(begin):
    world, request = begin
    assert runs.create_run(
        runs.RebuildRun(
            run_id="rebuild-1",
            state=RebuildState.SWAPPED.value,
            source_index=SOURCE_INDEX,
            target_index="transcript_chunks_v6_0002",
            model_name="m",
            previous_model_name="p",
            spec=request.spec,
            ml_model_id=None,
            previous_ml_model_id=None,
            build_pipeline=None,
            triggered_by=1,
        )
    )

    with pytest.raises(RebuildConflictError, match="already in progress"):
        tenant_move.begin_move(request)

    assert world.db.tenant(ORG).pending_space_id is None


def test_begin_refuses_the_space_the_tenant_already_uses_and_a_second_open_move(begin):
    world, request = begin
    same = tenant_move.MoveRequest(ORG, request.model_name, request.space_identity, 5)
    world.db.tenants[ORG] = world.db._tenant(ORG, world.target.id)
    with pytest.raises(RebuildConflictError, match="already uses"):
        tenant_move.begin_move(same)

    world.db.tenants[ORG] = world.db._tenant(ORG, 1)
    world.db.open_run[ORG] = "earlier-move"
    with pytest.raises(RebuildConflictError, match="already in progress or retained"):
        tenant_move.begin_move(request)


# -- cancel and fail --------------------------------------------------------------------


def test_cancel_stops_the_batches_removes_only_the_tenants_copy_and_frees_the_tenant(move_world):
    world = move_world
    _seed(world)
    world.cluster.add(TARGET_INDEX, "f2", ORG)
    world.db.tenants_on_space[world.target.id] = 1  # another tenant already uses the space
    world.db.set_space_state(TARGET_KEY, "live")
    run = a_run(world)

    tenant_move.cancel(run)

    assert progress.stop_requested(run.run_id)
    assert set(world.cluster.docs[TARGET_INDEX]) == {"g9"}, "the other tenant's document stays"
    assert world.db.tenant(ORG).pending_space_id is None
    assert run.state == RebuildState.CANCELLED.value
    assert runs.active_run() is None


def test_cancel_deletes_a_family_no_tenant_ever_used(move_world, monkeypatch):
    world = move_world
    _seed(world)
    sent: list = []
    monkeypatch.setattr(
        tenant_move.topology, "list_versioned_indices", lambda c, key=None: [TARGET_INDEX]
    )
    monkeypatch.setattr(
        tenant_move, "apply_alias_actions", lambda client, actions: sent.extend(actions)
    )
    run = a_run(world)

    tenant_move.cancel(run)

    assert [(a.kind, a.index) for a in sent] == [("remove_index", TARGET_INDEX)]
    assert world.db.space_by_id(world.target.id).state == "retired"


def test_cancel_never_deletes_the_original_family_a_move_targets(move_world, monkeypatch):
    world = move_world
    sent: list = []
    monkeypatch.setattr(
        tenant_move, "apply_alias_actions", lambda client, actions: sent.extend(actions)
    )
    world.cluster.add(SOURCE_INDEX, "f1", ORG)
    world.cluster.add(SOURCE_INDEX, "g1", OTHER_ORG)
    run = a_run(world, target_index=SOURCE_INDEX, source_index=TARGET_INDEX)

    tenant_move.cancel(run)

    assert sent == [], "the original family's index must survive any abort"
    assert set(world.cluster.docs[SOURCE_INDEX]) == {"g1"}


def test_only_a_building_move_can_be_cancelled(move_world):
    run = a_run(move_world, state=RebuildState.SWAPPING.value)

    with pytest.raises(RebuildConflictError, match="still building"):
        tenant_move.cancel(run)

    assert not progress.stop_requested(run.run_id)


def test_a_failure_after_the_flip_keeps_the_move_and_its_window(move_world):
    world = move_world
    _seed(world)
    run = a_run(world)
    _finalize(world, run)

    tenant_move.fail(run, "The move failed verification.")

    assert run.state == RebuildState.SWAPPED.value
    assert world.db.tenant(ORG).space_id == world.target.id
    assert runs.active_run() is None


def test_a_failure_before_the_flip_returns_the_tenant_to_a_clean_source(move_world):
    world = move_world
    _seed(world)
    world.db.tenants_on_space[world.target.id] = 1
    world.db.set_space_state(TARGET_KEY, "live")
    run = a_run(world)

    tenant_move.fail(run, "The move failed verification.")

    assert run.state == RebuildState.FAILED.value
    assert world.db.tenant(ORG).pending_space_id is None
    assert world.db.tenant(ORG).space_id == 1
    assert SOURCE_KEY and SOURCE_INDEX in world.cluster.docs


# -- erasure and revocation while the copy runs -----------------------------------------


def test_a_file_erased_and_a_share_revoked_mid_build_are_in_neither_space_after_the_flip(
    move_world,
):
    world = move_world
    _seed(world)
    # f2 was erased: Postgres and the source (through transcript_chunks_all) lost it, but a batch
    # that had already loaded it indexed it into the target afterwards.
    del world.db.files["f2"]
    del world.cluster.docs[SOURCE_INDEX]["f2"]
    world.cluster.add(TARGET_INDEX, "f2", ORG)
    # f1's share was revoked: Postgres and the source say user 2 only, the target copy is stale.
    world.db.users["f1"] = [2]
    world.cluster.docs[SOURCE_INDEX]["f1"]["users"] = [2]
    world.cluster.docs[TARGET_INDEX]["f1"]["users"] = [1]
    run = a_run(world)

    assert _finalize(world, run) == "flipped"
    assert _finalize(world, run) == "swapped"

    assert "f2" not in world.cluster.docs[SOURCE_INDEX]
    assert "f2" not in world.cluster.docs[TARGET_INDEX]
    assert world.cluster.docs[TARGET_INDEX]["f1"]["users"] == [2]
    assert world.cluster.docs[SOURCE_INDEX]["f1"]["users"] == [2]
