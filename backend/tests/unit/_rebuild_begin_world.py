"""Stub every seam ``chunk_rebuild.begin_rebuild`` touches, for the begin-a-run unit tests.

One live versioned index, already built with ``spec``, enough disk, no alias change, an
in-memory run store and a fake Redis. ``create_versioned_index`` records the spec it was asked
to build with, so a test can assert which vector space the new index takes.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from tests.unit.support._fake_liveness_redis import FakeRedis
from tests.unit.support._rebuild_run_store import MemoryRunStore


def stub_begin_world(
    monkeypatch: pytest.MonkeyPatch, *, live: str, spec: EmbeddingSpec
) -> dict[str, Any]:
    """Apply the stubs and return the dict ``create_versioned_index`` writes ``spec`` into."""
    import app.services.search.index_admin as admin

    created: dict[str, Any] = {}
    monkeypatch.setattr(chunk_rebuild._client, "opensearch_client", MagicMock())
    monkeypatch.setattr(
        topology,
        "describe",
        lambda c=None: topology.ChunkTopology(
            legacy=False, read_indices=(live,), write_index=live, rewrite_indices=(live,)
        ),
    )
    monkeypatch.setattr(
        topology,
        "index_meta",
        lambda index, client=None: {"embedding": topology.spec_to_meta(spec)},
    )
    monkeypatch.setattr(topology, "list_versioned_indices", lambda c=None: [live])
    monkeypatch.setattr(chunk_rebuild, "disk_refusal", lambda c, i: None)
    monkeypatch.setattr(chunk_rebuild, "apply_alias_actions", lambda c, a: None)
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    monkeypatch.setattr(runs, "get_request_redis", lambda: FakeRedis())
    monkeypatch.setattr(
        admin, "create_versioned_index", lambda index, spec, **kw: created.update(spec=spec)
    )
    return created
