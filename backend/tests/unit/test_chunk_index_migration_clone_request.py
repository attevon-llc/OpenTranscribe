"""The legacy-index clone must reach the cluster (#1232 Lane A; T1 run 2 of v0.8.0).

opensearch-py's ``Transport`` resolves the SOCKET timeout from the call's params: it pops
``request_timeout``, or, when that is absent, ``timeout``. The migration sent the server-side
wait as ``timeout="60s"`` only, so the string became the socket timeout and urllib3 refused it
(``ValueError: Timeout value connect was 60s``) before any byte left the process. Every
upgrade with a legacy concrete index therefore failed its migration.

This drives the real ``migrate_legacy_index`` through a real ``OpenSearch`` client whose
connection only records, so the assertion is about the request opensearch-py actually builds.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from opensearchpy import Connection
from opensearchpy import OpenSearch

LEGACY = "transcript_chunks"
CLONE = "transcript_chunks_v6_0001"


class _RecordingConnection(Connection):
    """Answers every request with ``{}`` and keeps what the transport handed it."""

    sent: list[dict[str, Any]] = []

    def perform_request(
        self,
        method: str,
        url: str,
        params: Mapping[str, Any] | None = None,
        body: bytes | None = None,
        timeout: int | float | None = None,
        ignore: Collection[int] = (),
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        record = {"method": method, "url": url, "params": dict(params or {}), "timeout": timeout}
        self.sent.append(record)
        return 200, {}, "{}"


@pytest.fixture
def recorded(monkeypatch) -> list[dict[str, Any]]:
    from app.services.opensearch_service import client as client_module
    from app.services.search import chunk_index_migration as migration
    from app.services.search import index_admin

    _RecordingConnection.sent = []
    client = OpenSearch(
        hosts=[{"host": "recorder", "port": 9200}], connection_class=_RecordingConnection
    )
    topology = migration.topology
    monkeypatch.setattr(client_module, "opensearch_client", client)
    monkeypatch.setattr(topology, "describe", lambda _client: SimpleNamespace(legacy=True))
    monkeypatch.setattr(topology, "write_alias", lambda *a, **k: LEGACY)
    monkeypatch.setattr(topology, "index_meta", lambda *_a, **_k: {})
    monkeypatch.setattr(topology, "list_versioned_indices", lambda _client: [])
    monkeypatch.setattr(topology, "next_index_name", lambda *_a, **_k: CLONE)
    monkeypatch.setattr(topology, "spec_to_meta", lambda _spec: {})
    monkeypatch.setattr(topology, "migration_actions", lambda *_a: [])
    monkeypatch.setattr(topology, "bump_generation", lambda: 0)
    monkeypatch.setattr(migration, "apply_alias_actions", lambda *_a: None)
    monkeypatch.setattr(index_admin, "current_target_spec", lambda: None)
    return _RecordingConnection.sent


def test_the_clone_sends_a_server_wait_and_a_numeric_socket_timeout(recorded):
    from app.services.search.chunk_index_migration import migrate_legacy_index

    assert migrate_legacy_index() == CLONE

    (clone,) = [r for r in recorded if r["url"].endswith(f"/_clone/{CLONE}")]
    assert isinstance(clone["timeout"], int | float), clone
    assert clone["params"].get("timeout") == "60s", "the server-side wait must still be sent"
    assert clone["params"].get("wait_for_active_shards") == "1"
