"""Stand-ins for the world a tenant move runs in: Postgres rows, one cluster, Redis (#978 SM-C).

``FakeMoveDb`` is the in-memory twin of ``services/search/tenant_move_db`` (the whole seam a move
uses to reach Postgres); ``FakeCluster`` answers the verify, sweep, count and delete calls over
per-index document tables and applies a tenant clause the way OpenSearch would. They model only
what the move relies on, so a test reads as a story: who owns which file, what each index holds,
what the move changed. The real SQL is exercised by ``test_tenant_move_query_plans.py`` (wave).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.services.embeddings.space import identity_for
from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move
from app.services.search import tenant_move_end
from app.services.search import tenant_move_progress
from app.services.search.space_queries import TenantSpace
from app.services.search.tenant_move_db import FlipResult
from app.services.search.tenant_move_db import SpaceRow
from app.services.search.tenant_move_db import SwappedMove
from app.services.search.tenant_move_queries import FileStanding
from tests.unit.support._fake_liveness_redis import FakeRedis
from tests.unit.support._rebuild_run_store import MemoryRunStore

MINILM = EmbeddingSpec(
    "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "remote"
)
MPNET = EmbeddingSpec(
    "sentence-transformers/all-mpnet-base-v2", None, 768, 128, "cosinesimil", "remote"
)
MPNET_IDENTITY = identity_for(MPNET)
SOURCE_KEY = "all-minilm-l6-v2-384-w128-aaaaaaaa"
TARGET_KEY = MPNET_IDENTITY.space_key()

SOURCE_INDEX = "transcript_chunks_v6_0001"
TARGET_INDEX = f"transcript_chunks__{TARGET_KEY}_0001"
ORG = 7
OTHER_ORG = 8


def _spec_dict(spec: EmbeddingSpec, key: str) -> dict[str, Any]:
    return {**topology.spec_to_meta(spec), "space_key": key}


class FakeMoveDb:
    """In-memory ``tenant_move_db``. ``files`` maps uuid -> ``(id, completed, organization_id)``."""

    def __init__(self) -> None:
        self.spaces: dict[int, SpaceRow] = {
            1: SpaceRow(1, uuid.uuid4(), SOURCE_KEY, "live", _spec_dict(MINILM, SOURCE_KEY)),
        }
        self.tenants: dict[int | None, TenantSpace] = {}
        for org in (ORG, OTHER_ORG, None):
            self.tenants[org] = self._tenant(org, 1)
        self.files: dict[str, FileStanding] = {}
        self.tenants_on_space: dict[int, int] = {1: 3}
        self.swapped: list[SwappedMove] = []
        self.pinned_calls: list[int | None] = []
        self.open_run: dict[int | None, str] = {}
        self.flips: list[tuple[int | None, int]] = []
        self.flip_fails = False
        #: Who may read a file according to Postgres (default: user 1), copied by the copier.
        self.users: dict[str, list[int]] = {}

    def _tenant(self, org: int | None, space_id: int, pending: int | None = None, gen: int = 0):
        space = self.spaces[space_id]
        return TenantSpace(
            org, True, space_id, space.uuid, space.space_key, space.spec, pending, gen
        )

    # -- the seam -------------------------------------------------------------------------
    def tenant(self, org: int | None) -> TenantSpace | None:
        return self.tenants.get(org)

    def pin_tenant(self, org: int | None) -> list[int]:
        self.pinned_calls.append(org)
        return []

    def space_by_key(self, key: str) -> SpaceRow | None:
        return next((s for s in self.spaces.values() if s.space_key == key), None)

    def space_by_id(self, space_id: int) -> SpaceRow | None:
        return self.spaces.get(space_id)

    def open_space(self, key: str, spec: dict[str, Any]) -> SpaceRow:
        found = self.space_by_key(key)
        if found is None:
            found = SpaceRow(len(self.spaces) + 1, uuid.uuid4(), key, "building", spec)
            self.spaces[found.id] = found
        elif found.state in ("retired", "retiring"):
            found = replace(found, state="building")
            self.spaces[found.id] = found
        return found

    def set_space_state(self, key: str, state: str) -> None:
        found = self.space_by_key(key)
        assert found is not None
        self.spaces[found.id] = replace(found, state=state)

    def claim_pending(self, org: int | None, space_id: int, user_id: int | None) -> bool:
        current = self.tenants[org]
        if current.pending_space_id is not None:
            return False
        self.tenants[org] = replace(current, pending_space_id=space_id)
        return True

    def clear_pending(self, org: int | None, space_id: int) -> bool:
        current = self.tenants[org]
        if current.pending_space_id != space_id:
            return False
        self.tenants[org] = replace(current, pending_space_id=None)
        return True

    def flip(
        self, org: int | None, expected_generation: int, *, target_space_id: int
    ) -> FlipResult:
        current = self.tenants[org]
        if (
            self.flip_fails
            or current.generation != expected_generation
            or current.pending_space_id is None
        ):
            return FlipResult(False, [])
        self.flips.append((org, target_space_id))
        self.tenants[org] = self._tenant(
            org, current.pending_space_id, None, current.generation + 1
        )
        self.tenants_on_space[current.space_id] = self.tenants_on_space.get(current.space_id, 1) - 1
        self.tenants_on_space[current.pending_space_id] = (
            self.tenants_on_space.get(current.pending_space_id, 0) + 1
        )
        target = self.spaces[target_space_id]
        self.spaces[target_space_id] = replace(target, state="live")
        return FlipResult(True, [])

    def tenants_on(self, space_id: int) -> int:
        return self.tenants_on_space.get(space_id, 0)

    def open_move_run_id(self, org: int | None) -> str | None:
        return self.open_run.get(org)

    def swapped_moves(self, limit: int = 200) -> list[SwappedMove]:
        return list(self.swapped)

    def corpus_bounds(self, org: int | None) -> tuple[int, int]:
        ours = [f.id for f in self.files.values() if f.completed and f.organization_id == org]
        return (max(ours, default=0), len(ours))

    def completed_ids_after(self, org, *, last_id: int, max_id: int, limit: int) -> list[int]:
        ids = sorted(
            f.id
            for f in self.files.values()
            if f.completed and f.organization_id == org and last_id < f.id <= max_id
        )
        return ids[:limit]

    def file_standing(self, file_uuids: list[str]) -> dict[str, FileStanding]:
        return {u: self.files[u] for u in file_uuids if u in self.files}


class FakeCluster:
    """Per-index document tables behind the calls a move makes; one ``MagicMock`` client."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, dict[str, Any]]] = {}
        self.recent: dict[str, set[str]] = {}
        self.aliases: dict[str, list[str]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.client = MagicMock()
        self.client.search.side_effect = self._search
        self.client.count.side_effect = self._count
        self.client.delete_by_query.side_effect = self._delete_by_query
        self.client.indices.put_settings.side_effect = lambda index, body: self.calls.append(
            ("settings", (index, body))
        )

    def add(
        self, index: str, file_uuid: str, org: int | None, *, count: int = 2, users=(1,)
    ) -> None:
        self.docs.setdefault(index, {})[file_uuid] = {
            "count": count,
            "users": list(users),
            "org": org,
        }

    def _members(self, index: str) -> list[str]:
        return self.aliases.get(index, [index])

    @staticmethod
    def _match(doc: dict[str, Any], filters: list[dict[str, Any]]) -> bool:
        for clause in filters:
            if "term" in clause and doc["org"] != clause["term"]["organization_id"]:
                return False
            if "bool" in clause and doc["org"] is not None:  # the personal clause: no org stamp
                return False
        return True

    def _selected(
        self, index: str, body: dict[str, Any] | None
    ) -> list[tuple[str, dict[str, Any]]]:
        query = (body or {}).get("query") or {}
        filters = list(query.get("bool", {}).get("filter", []))
        recent_only = "range" in query or any("range" in f for f in filters)
        filters = [f for f in filters if "range" not in f]
        found: list[tuple[str, dict[str, Any]]] = []
        for member in self._members(index):
            for file_uuid, doc in self.docs.get(member, {}).items():
                if self._match(doc, filters) and (
                    not recent_only or file_uuid in self.recent.get(member, set())
                ):
                    found.append((file_uuid, doc))
        return found

    def _search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        composite = body["aggs"]["files"]["composite"]
        buckets: list[dict[str, Any]] = []
        if "after" not in composite:
            for file_uuid, doc in self._selected(index, body):
                source = {
                    "accessible_user_ids": doc["users"],
                    "organization_id": doc["org"],
                    "availability": "available",
                }
                buckets.append(
                    {
                        "key": {"file": file_uuid},
                        "doc_count": doc["count"],
                        "sample": {"hits": {"hits": [{"_source": source}]}},
                    }
                )
        return {"aggregations": {"files": {"buckets": buckets, "after_key": None}}}

    def _count(self, index: str, body: dict[str, Any] | None = None) -> dict[str, int]:
        return {"count": sum(d["count"] for _, d in self._selected(index, body))}

    def _delete_by_query(self, index: str, body: dict[str, Any], **kwargs: Any) -> dict[str, int]:
        doomed = {u for u, _ in self._selected(index, body)}
        deleted = 0
        for member in self._members(index):
            for file_uuid in list(self.docs.get(member, {})):
                if file_uuid in doomed:
                    deleted += self.docs[member].pop(file_uuid)["count"]
        self.calls.append(("delete_by_query", (index, body)))
        return {"deleted": deleted}


def tenant_copier(db: FakeMoveDb, cluster: FakeCluster, *, org: int | None):
    """The move's ``recopy`` over the fakes: copy what Postgres says into the target index."""

    def recopy(target, file_uuids: list[str]) -> set[str]:
        gone: set[str] = set()
        for file_uuid in file_uuids:
            standing = db.files.get(file_uuid)
            if standing is None or standing.organization_id != org or not standing.completed:
                gone.add(file_uuid)
                if standing is None or standing.organization_id == org:
                    cluster.docs.get(target.index, {}).pop(file_uuid, None)
            else:
                cluster.add(target.index, file_uuid, org, users=db.users.get(file_uuid, [1]))
                cluster.recent.setdefault(target.index, set()).add(file_uuid)
        return gone

    return recopy


def build_world(monkeypatch: pytest.MonkeyPatch, *, fake_cluster: bool = True):
    """A tenant ORG on the source space, one more tenant sharing it, and an empty target."""
    from app.services.opensearch_service import client as os_client

    redis = FakeRedis()
    monkeypatch.setattr(runs, "get_request_redis", lambda: redis)
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: redis)
    monkeypatch.setattr(tenant_move_progress, "get_request_redis", lambda: redis)
    monkeypatch.setattr("app.services.chat.retrieval_cache.bump_corpus_version", lambda: None)
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    db, cluster = FakeMoveDb(), FakeCluster()
    from app.tasks.search import tenant_move_task

    for module in (tenant_move, tenant_move_end, tenant_move_task):
        monkeypatch.setattr(module, "db", db)
    if fake_cluster:
        monkeypatch.setattr(os_client, "opensearch_client", cluster.client)
    bumps: list[tuple[int | None, ...]] = []
    monkeypatch.setattr(tenant_move, "bump_tenants", lambda org, *more: bumps.append((org, *more)))
    audits: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        chunk_rebuild, "audit_retired", lambda i, a, reason: audits.append((i, reason))
    )
    monkeypatch.setattr(
        tenant_move_end,
        "_audit_documents",
        lambda space, org, deleted, reason: audits.append((space, reason)),
    )
    # The target space exists (building) with its family's one index.
    target = db.open_space(TARGET_KEY, _spec_dict(MPNET, TARGET_KEY))
    cluster.aliases[f"transcript_chunks__{TARGET_KEY}"] = [TARGET_INDEX]
    cluster.aliases["transcript_chunks"] = [SOURCE_INDEX]
    return SimpleNamespace(
        db=db, cluster=cluster, redis=redis, bumps=bumps, audits=audits, target=target
    )


def patch_structure_lock(monkeypatch: pytest.MonkeyPatch, task_module: Any) -> dict[str, bool]:
    """Replace a task module's structure lock; the returned dict's ``acquired`` says who wins."""
    state = {"acquired": True}

    @contextmanager
    def fake(timeout: int, wait: int) -> Iterator[bool]:
        yield state["acquired"]

    monkeypatch.setattr(task_module, "_structure_lock", fake)
    return state


def a_run(world, **overrides: Any) -> runs.RebuildRun:
    """A building tenant move of ORG from the source space to the target, recorded and leased."""
    values: dict[str, Any] = {
        "run_id": "move-1",
        "state": runs.RebuildState.BUILDING.value,
        "source_index": SOURCE_INDEX,
        "target_index": TARGET_INDEX,
        "model_name": "huggingface/sentence-transformers/all-mpnet-base-v2",
        "previous_model_name": "sentence-transformers/all-MiniLM-L6-v2",
        "spec": MPNET,
        "ml_model_id": None,
        "previous_ml_model_id": None,
        "build_pipeline": None,
        "triggered_by": 1,
        "kind": runs.RUN_KIND_TENANT_MOVE,
        "organization_id": ORG,
        "source_space_id": 1,
        "target_space_id": world.target.id,
    }
    values.update(overrides)
    run = runs.RebuildRun(**values)
    assert runs.create_run(run)
    world.db.claim_pending(run.organization_id, run.target_space_id, 1)
    world.db.open_run[run.organization_id] = run.run_id
    return run
