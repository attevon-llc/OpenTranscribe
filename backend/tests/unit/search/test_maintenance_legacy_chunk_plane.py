"""The first maintenance pass after an upgrade must see the chunks a 0.6.x index already holds.

0.6.x wrote every chunk to a concrete ``transcript_chunks`` index. The rewrite alias
``transcript_chunks_all`` came later (#978), and only ``ensure_chunks_index_exists`` adds an
existing index to it. The boot maintenance pass probes that alias, found none, read "nothing is
indexed" and queued a reindex of every completed file of every user (pre-release review F6).

The fake cluster below holds that 0.6.x layout: a concrete index with chunks, the read alias,
and no ``transcript_chunks_all``. It answers the composite aggregation one page at a time, so the
probe must page to the end to see every file.
"""

from __future__ import annotations

from typing import Any

import pytest
from opensearchpy.exceptions import NotFoundError

from app.tasks.search import search_maintenance_task as maint

pytestmark = pytest.mark.unit

LEGACY = "transcript_chunks"
READ_ALIAS = "transcript_search"
ALL_ALIAS = "transcript_chunks_all"


class _Indices:
    def __init__(self, cluster: _LegacyCluster) -> None:
        self._c = cluster

    def exists(self, index: str) -> bool:
        return index in self._c.aliases or bool(self._c.bound(index))

    def exists_alias(self, name: str) -> bool:
        return bool(self._c.bound(name))

    def get_alias(self, name: str) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for alias in name.split(","):
            for index in self._c.bound(alias):
                found.setdefault(index, {"aliases": {}})["aliases"][alias] = {}
        if not found:
            raise NotFoundError(404, "aliases_not_found_exception", {})
        return found

    def update_aliases(self, body: dict[str, Any]) -> dict[str, Any]:
        self._c.alias_requests.append(body)
        for action in body["actions"]:
            ((kind, params),) = action.items()
            assert kind == "add", f"unexpected alias action {kind}"
            self._c.aliases[params["index"]].add(params["alias"])
        return {"acknowledged": True}

    def refresh(self, index: str) -> dict[str, Any]:
        return {}


class _LegacyCluster:
    """A 0.6.x chunk plane: one concrete index with chunks, never in the all alias."""

    def __init__(self, file_uuids: list[str]) -> None:
        self.aliases: dict[str, set[str]] = {LEGACY: {READ_ALIAS}}
        self.file_uuids = sorted(file_uuids)
        self.alias_requests: list[dict[str, Any]] = []
        self.searched: list[str] = []
        self.indices = _Indices(self)

    def bound(self, alias: str) -> list[str]:
        return sorted(i for i, names in self.aliases.items() if alias in names)

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.searched.append(index)
        if not self.exists(index):
            raise NotFoundError(404, "index_not_found_exception", {})
        composite = body["aggs"]["file_uuids"]["composite"]
        after = (composite.get("after") or {}).get("file_uuid")
        rest = [u for u in self.file_uuids if after is None or u > after]
        page = rest[: composite["size"]]
        agg: dict[str, Any] = {"buckets": [{"key": {"file_uuid": u}} for u in page]}
        if page:
            agg["after_key"] = {"file_uuid": page[-1]}
        return {"aggregations": {"file_uuids": agg}}

    def exists(self, index: str) -> bool:
        return index in self.aliases or bool(self.bound(index))


@pytest.fixture
def legacy_cluster(monkeypatch) -> _LegacyCluster:
    from app.services import opensearch_service
    from app.services.opensearch_service import client as _client

    cluster = _LegacyCluster([f"file-{n:03d}" for n in range(7)])
    monkeypatch.setattr(_client, "opensearch_client", cluster)
    monkeypatch.setattr(opensearch_service, "opensearch_client", cluster)
    return cluster


def test_a_legacy_plane_is_aliased_and_its_files_count_as_indexed(legacy_cluster):
    found = maint._get_indexed_uuids(page_size=3)

    assert found == set(legacy_cluster.file_uuids)
    assert legacy_cluster.bound(ALL_ALIAS) == [LEGACY]
    assert legacy_cluster.searched and set(legacy_cluster.searched) == {ALL_ALIAS}


@pytest.fixture
def dispatched(legacy_cluster, monkeypatch) -> list[dict[str, Any]]:
    """A maintenance pass over the legacy plane, every arm but the reindex probe stubbed."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.services.search import search_task_queries
    from app.services.speakers import speaker_label_backfill
    from app.tasks.search import reindex_task

    @contextmanager
    def fake_scope():
        yield object()

    sent: list[dict[str, Any]] = []
    completed = [SimpleNamespace(uuid=u, user_id=1) for u in legacy_cluster.file_uuids]
    monkeypatch.setattr("app.db.session_utils.session_scope", fake_scope)
    monkeypatch.setattr(maint, "_dispatch_facts_backfill", lambda _db, _s: None)
    monkeypatch.setattr(maint, "_run_label_resync_arm", lambda _db, _s: None)
    monkeypatch.setattr(speaker_label_backfill, "backfill_llm_suggested_labels", lambda *_: None)
    monkeypatch.setattr(maint, "_is_reindex_running", lambda: False)
    monkeypatch.setattr(search_task_queries, "completed_files_with_segments", lambda _db: completed)
    monkeypatch.setattr(maint, "_report_embedding_provenance", lambda _s: None)
    monkeypatch.setattr(maint, "_report_neural_bootstrap_state", lambda _s: None)
    monkeypatch.setattr(
        reindex_task.reindex_transcripts_task, "delay", lambda **kw: sent.append(kw)
    )
    return sent


def test_the_first_pass_after_an_upgrade_queues_no_reindex(dispatched):
    stats = maint._run_search_maintenance()

    assert dispatched == []
    assert (stats["indexed_files"], stats["unindexed_files"]) == (7, 0)


def test_no_plane_at_all_means_nothing_is_indexed(monkeypatch):
    from app.services import opensearch_service
    from app.services.opensearch_service import client as _client

    cluster = _LegacyCluster([])
    cluster.aliases.clear()
    monkeypatch.setattr(_client, "opensearch_client", cluster)
    monkeypatch.setattr(opensearch_service, "opensearch_client", cluster)

    assert maint._get_indexed_uuids() == set()
    assert cluster.alias_requests == [] and cluster.searched == []


def test_the_api_lifespan_aliases_the_chunk_plane_after_writing_the_rule_file():
    """Erasure, ACL rewrites and availability stamps address chunks through the all alias too.

    So the API aliases an upgraded plane at boot, after the synonym rule file exists (a fresh
    install creates its first chunk index in this call, and OpenSearch refuses that index
    without the file).
    """
    import ast
    import inspect
    import textwrap

    from app.main import _lifespan_body

    tree = ast.parse(textwrap.dedent(inspect.getsource(inspect.unwrap(_lifespan_body))))
    calls = sorted(
        (n for n in ast.walk(tree) if isinstance(n, ast.Call)),
        key=lambda n: (n.lineno, n.col_offset),
    )
    names = [n.func.id for n in calls if isinstance(n.func, ast.Name)]

    assert names.index("ensure_synonym_file") < names.index("ensure_chunks_index_exists")
