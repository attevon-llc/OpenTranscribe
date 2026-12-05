"""A tenant moves between two embedding spaces on a REAL OpenSearch (#978 SM-C).

Pending wave run, against a real cluster. Org 1 starts in the original 384-dimension family; org 2
already lives in a 768-dimension named family, which is the move's target and is therefore SHARED
by both tenants. The embedders are stand-ins that return a vector as wide as their space. What is
proved, end to end through the real indexing mixin, the real verify and sweep aggregations and the
real ``delete_by_query``:

- no gap: while org 1 moves, a reader polling every 200 ms never sees an empty page or a file
  twice, a file written before the flip is searchable after it, and so is one written after it;
- erasure and revocation mid-build: an erased file and a revoked share are in neither space after
  the flip (through ``transcript_chunks_all``), and the erasure receipt's count is 0;
- rollback: the files written since the flip come back into the source space, embedded with the
  SOURCE model (384 wide), the source survey is uniform, and org 2's documents in the shared
  target are untouched.
"""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.fixtures.space_handles import install_two_tenant_world
from tests.unit._tenant_move_world import FakeMoveDb
from tests.unit._tenant_move_world import a_run
from tests.unit._tenant_move_world import build_world

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): a move needs a real cluster.",
    ),
]

USER = 7
MOVER, NEIGHBOUR = 1, 2


@pytest.fixture
def move(monkeypatch: pytest.MonkeyPatch):
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.alias_swap import apply_alias_actions
    from app.services.search import chunk_index_topology as topology
    from app.services.search import index_admin
    from app.services.search import tenant_move_db
    from app.services.search.tenant_move_db import SpaceRow
    from app.services.search.tenant_move_queries import FileStanding

    world = build_world(monkeypatch, fake_cluster=False)  # fake Postgres seam and Redis only
    client = get_opensearch_client()
    assert client is not None, "the integration marker promised a reachable cluster"
    prefix = f"e2e-move-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", prefix)
    monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", f"{prefix}-read")
    tenants = install_two_tenant_world(monkeypatch, real_dimensions=True)
    monkeypatch.setattr(
        "app.services.search.indexing.vectors.provider_for_spec",
        lambda spec: tenants.providers[spec.model],
    )
    monkeypatch.setattr(
        "app.services.collection_visibility.org_readable_collection_ids", lambda *a, **k: []
    )
    db: FakeMoveDb = world.db
    minilm, mpnet = tenants.providers.values()
    db.spaces = {
        1: SpaceRow(1, uuid.uuid4(), tenants.minilm_key, "live", {**asdict(minilm.spec)}),
        2: SpaceRow(2, uuid.uuid4(), tenants.mpnet_key, "live", {**asdict(mpnet.spec)}),
    }
    db.tenants = {
        MOVER: db._tenant(MOVER, 1),
        NEIGHBOUR: db._tenant(NEIGHBOUR, 2),
        None: db._tenant(None, 1),
    }
    db.tenants_on_space = {1: 1, 2: 1}
    for module in ("tenant_move", "tenant_move_end"):
        monkeypatch.setattr(f"app.services.search.{module}.db", db)
    monkeypatch.setattr(tenant_move_db, "tenant", db.tenant)

    source = topology.versioned_index_name(1)
    target = topology.versioned_index_name(1, space_key=tenants.mpnet_key)
    families = {None: (source, 384), tenants.mpnet_key: (target, 768)}
    try:
        for space, (name, dimension) in families.items():
            create_test_index(client, name, index_admin._get_index_body_with_dimension(dimension))
            apply_alias_actions(client, topology.create_actions(name, space))
        run = a_run(
            SimpleNamespace(db=db, target=db.spaces[2]),
            source_index=source,
            target_index=target,
            organization_id=MOVER,
            source_space_id=1,
            target_space_id=2,
            spec=mpnet.spec,
        )
        yield SimpleNamespace(
            client=client,
            topology=topology,
            tenants=tenants,
            db=db,
            run=run,
            truth={},
            files=FileStanding,
            rows=tenants.rows,
        )
    finally:
        for name, _ in families.values():
            delete_test_index(client, name)


def _chunk(file_uuid: str, org: int, users: list[int]) -> dict[str, Any]:
    return {
        "file_uuid": file_uuid,
        "file_id": abs(hash(file_uuid)) % 10_000,
        "chunk_index": 0,
        "content": "quarterly budget review",
        "embedding_text": "quarterly budget review",
        "title": file_uuid,
        "speaker": "A",
        "speakers": ["A"],
        "user_id": USER,
        "accessible_user_ids": users,
        "organization_id": org,
        "language": "en",
        "start_time": 0.0,
        "end_time": 1.0,
    }


def _write(world, file_uuid: str, org: int, users: list[int] | None = None) -> None:
    """An ordinary write (routed by the tenant row), and Postgres learns the file too."""
    from app.services.search.indexing.bulk import BulkIndexMixin

    users = users or [USER]
    world.truth[file_uuid] = (org, users)
    world.db.files[file_uuid] = world.files(len(world.db.files) + 1, True, org)
    BulkIndexMixin()._bulk_index_chunks([_chunk(file_uuid, org, users)], use_neural_pipeline=True)


def _copier(world):
    """Copy what Postgres (``world.truth``) says into the target, like ``copy_tenant_files``."""
    from app.services.search.indexing.bulk import BulkIndexMixin

    def copy(target, file_uuids: list[str]) -> set[str]:
        gone: set[str] = set()
        for file_uuid in file_uuids:
            held = world.truth.get(file_uuid)
            if held is None or held[0] != MOVER:
                gone.add(file_uuid)
                if held is None:
                    world.client.delete_by_query(
                        index=target.index,
                        body={"query": {"term": {"file_uuid": file_uuid}}},
                        refresh=True,
                        conflicts="proceed",
                    )
                continue
            chunk = _chunk(file_uuid, MOVER, held[1])
            writer = BulkIndexMixin()
            writer.target_index = target
            writer._bulk_index_chunks([chunk], use_neural_pipeline=True)
        world.client.indices.refresh(index=target.index)
        return gone

    return copy


def _search(org: int) -> list[str]:
    from app.services.search.hybrid_search_service import HybridSearchService

    result = HybridSearchService().search(
        "budget", user_id=USER, organization_id=org, search_mode="keyword"
    )
    return [hit.file_uuid for hit in result.results]


def _refresh(world) -> None:
    world.client.indices.refresh(index=world.topology.all_alias())


def _flip_routing(world) -> None:
    """The tenant row the router reads follows the (fake) Postgres row after the flip."""
    world.rows[MOVER] = world.db.tenant(MOVER)


def _seed(world) -> None:
    for name in ("f1", "f2", "f3"):
        _write(world, name, MOVER)
    _write(world, "g1", NEIGHBOUR)
    # The batch phase already copied f1 and f3 (and nothing else) into the shared target.
    _copier(world)(world.run.target(), ["f1", "f3"])
    _refresh(world)


def test_a_reader_never_sees_a_gap_or_a_duplicate_while_the_tenant_moves(move):
    from app.services.search import tenant_move

    _seed(move)
    seen: list[list[str]] = []
    stop = threading.Event()

    def poll() -> None:
        while not stop.is_set():
            seen.append(_search(MOVER))
            stop.wait(0.2)

    reader = threading.Thread(target=poll, daemon=True)
    reader.start()
    try:
        _write(move, "f4", MOVER)  # written during the build: lands in the source
        _refresh(move)
        assert tenant_move.finalize(move.run, _copier(move)) == "flipped"
        _flip_routing(move)
        _write(move, "f5", MOVER)  # written after the flip: lands in the target
        _refresh(move)
        assert tenant_move.finalize(move.run, _copier(move)) == "swapped"
    finally:
        stop.set()
        reader.join(timeout=5)

    assert seen, "the reader never ran"
    for page in seen:
        assert page, "a reader saw an empty page during the move"
        assert len(page) == len(set(page)), f"a file appeared twice: {page}"
        assert {"f1", "f2", "f3"} <= set(page)
    assert sorted(_search(MOVER)) == ["f1", "f2", "f3", "f4", "f5"]
    assert _search(NEIGHBOUR) == ["g1"]


def test_an_erased_file_and_a_revoked_share_are_in_neither_space_after_the_flip(move):
    from app.services.erasure_receipt.stores_external import _os_chunks
    from app.services.search import tenant_move
    from app.services.search.indexing_service import TranscriptIndexingService

    _seed(move)
    # f2 is erased while the build runs; f1's access is revoked in Postgres and in every copy.
    TranscriptIndexingService().delete_transcript_chunks("f2")
    del move.truth["f2"], move.db.files["f2"]
    move.truth["f1"] = (MOVER, [99])
    move.client.update_by_query(
        index=move.topology.all_alias(),
        body={
            "query": {"term": {"file_uuid": "f1"}},
            "script": {"source": "ctx._source.accessible_user_ids = [99]"},
        },
        refresh=True,
        conflicts="proceed",
    )
    # A batch that had loaded f2 before the erasure indexes it into the target afterwards.
    move.truth["f2"] = (MOVER, [USER])
    _copier(move)(move.run.target(), ["f2"])
    del move.truth["f2"]
    _refresh(move)

    assert tenant_move.finalize(move.run, _copier(move)) == "flipped"
    assert tenant_move.finalize(move.run, _copier(move)) == "swapped"

    _refresh(move)
    for index in (move.run.source_index, move.run.target_index):
        docs = move.client.search(
            index=index, body={"size": 50, "query": {"term": {"file_uuid": "f2"}}}
        )["hits"]["hits"]
        assert docs == [], f"f2 survives in {index}"
        f1 = move.client.search(index=index, body={"query": {"term": {"file_uuid": "f1"}}})
        users = {tuple(h["_source"]["accessible_user_ids"]) for h in f1["hits"]["hits"]}
        assert users <= {(99,)}, f"the revoked share survives in {index}"
    scope: Any = SimpleNamespace()
    receipt: Any = SimpleNamespace(file_uuids=["f2"])
    assert _os_chunks(scope, receipt) == 0


def test_a_rollback_restores_the_source_with_the_source_model_and_spares_the_neighbour(move):
    from app.services.search import tenant_move
    from app.services.search import tenant_move_end as end

    _seed(move)
    assert tenant_move.finalize(move.run, _copier(move)) == "flipped"
    _flip_routing(move)
    assert tenant_move.finalize(move.run, _copier(move)) == "swapped"
    _write(move, "f6", MOVER)  # indexed after the flip, only in the target (768 wide)
    _refresh(move)

    end.begin_rollback(move.run, actor=1)
    assert end.finalize_rollback(move.run, _copier(move)) == "flipped"
    assert end.finalize_rollback(move.run, _copier(move)) == "rolled_back"

    _refresh(move)
    source = move.client.search(
        index=move.run.source_index,
        body={
            "size": 50,
            "query": {"term": {"organization_id": MOVER}},
            "_source": ["file_uuid", "embedding"],
        },
    )["hits"]["hits"]
    assert {h["_source"]["file_uuid"] for h in source} >= {"f1", "f2", "f3", "f6"}
    assert {len(h["_source"]["embedding"]) for h in source} == {384}, "one uniform space"
    target = move.client.search(
        index=move.run.target_index,
        body={"size": 50, "query": {"term": {"organization_id": MOVER}}},
    )["hits"]["hits"]
    assert target == [], "the tenant's copy in the moved-to space is gone"
    neighbour = move.client.search(
        index=move.run.target_index, body={"query": {"term": {"organization_id": NEIGHBOUR}}}
    )["hits"]["hits"]
    assert [h["_source"]["file_uuid"] for h in neighbour] == ["g1"]
